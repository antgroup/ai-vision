"""Bounded, read-only evidence for one server-selected native Trace."""

import json
import re

from django.core.exceptions import PermissionDenied
from requests.exceptions import RequestException

from apps.core.permissions import SpaceAuthorizationError
from apps.core.permissions.constants import TELEMETRY_TRACE_READ_SENSITIVE
from apps.core.trace_query.media_visibility import redact_trace_media
from apps.core.trace_query.memory_budget import query_memory_scope
from apps.core.trace_query.semantics.observations import timestamp_ns

from .diagnosis_authorization import authorize_diagnosis_agent
from .insight_analysis import _HIDDEN, _PRIVATE
from .insight_content import visible_text
from .insight_source import InsightSourceError
from .observation_subject_service import ObservationSubjectError
from .trace_query_service import TraceQueryServiceError, get_default_trace_query_service

MAX_SPANS = 8
MAX_OUTPUT = 180
MAX_CHARS = 3072
_MODELS = {"chat", "generate_content", "text_completion", "realtime_inference"}
_OPERATIONS = _MODELS | {
    "execute_tool",
    "invoke_agent",
    "retrieval",
    "embedding",
    "embeddings",
}
_STATUS = {
    "2": "ERROR",
    "1": "OK",
    "ERROR": "ERROR",
    "OK": "OK",
    "STATUS_CODE_ERROR": "ERROR",
    "STATUS_CODE_OK": "OK",
}
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_NAME = re.compile(r"[\w./:-]{1,64}")
_INTERNAL = re.compile(
    r"(?i)\b(?:traceback|stacktrace|stack trace|exception)\b|\b\w*(?:Error|Exception)\s*:"
    r"""|(?a:\b)(?:input|prompt)["']?\s*[:=：]"""
)


def _excerpt(value):
    text = visible_text(value)
    if not text or _HIDDEN.search(text) or _INTERNAL.search(text):
        return ""
    text = redact_trace_media(text)
    text = _PRIVATE.sub("[redacted]", text)
    return " ".join(text.split())[:MAX_OUTPUT]


def _duration(span):
    value = span.get("duration_nano")
    if value is None:
        start = timestamp_ns(span.get("start_time_unix_nano"))
        end = timestamp_ns(span.get("end_time_unix_nano"))
        if start is None or end is None:
            return None
        value = end - start
    if re.fullmatch(r"[0-9]{1,20}", str(value)):
        return round(int(value) / 1_000_000, 3)
    return None


def _node(span, operation, status):
    attrs = span["attributes"]
    node = {
        "span_id": span["span_id"],
        "operation": operation,
        "status": status,
        "duration_ms": _duration(span),
    }
    if operation == "execute_tool":
        name = attrs.get("gen_ai.tool.name") or attrs.get("gen_ai.tool.call.name")
        output = attrs.get("gen_ai.tool.call.result")
    elif operation in _MODELS:
        name = attrs.get("gen_ai.response.model") or attrs.get("gen_ai.request.model")
        output = attrs.get("gen_ai.output.messages")
    else:
        return node
    if isinstance(name, str) and _NAME.fullmatch(name) and not _PRIVATE.search(name):
        node["name"] = name
    excerpt = _excerpt(output)
    if excerpt:
        node["output"] = excerpt
    return node


def _select(detail, trace_id):
    meta = detail.get("meta") or {}
    spans = detail.get("spans")
    if (
        detail.get("traceId") != trace_id
        or detail.get("view") in ("preview", "outline")
        or meta.get("complete") is not True
        or not isinstance(spans, list)
        or not spans
        or type(meta.get("expectedSpanCount")) is not int
        or meta["expectedSpanCount"] != len(spans)
    ):
        raise InsightSourceError()

    # Validate every identity, including spans that will not reach the model.
    seen = set()
    groups = [[], [], [], []]
    legacy_operations = {
        "LLM": "chat",
        "GENERATION": "chat",
        "TOOL": "execute_tool",
        "AGENT": "invoke_agent",
        "CHAT": "invoke_agent",
        "RETRIEVER": "retrieval",
        "EMBEDDING": "embedding",
    }
    for position, span in enumerate(spans):
        span_id = span.get("span_id")
        if (
            span.get("trace_id") != trace_id
            or not isinstance(span_id, str)
            or not _ID.fullmatch(span_id)
            or _PRIVATE.search(span_id)
            or span_id in seen
        ):
            raise InsightSourceError()
        seen.add(span_id)
        attrs = span.get("attributes") or {}
        operation = attrs.get("gen_ai.operation.name")
        kind = (
            attrs.get("langfuse.observation.type")
            or attrs.get("gen_ai.span.kind")
            or attrs.get("openinference.span.kind")
        )
        if kind:
            # As in project_observation, explicit OTel takes precedence over
            # older conventions, but a gateway-derived operation does not.
            sources = attrs.get("aivision.normalization.sources")
            if isinstance(sources, str):
                try:
                    sources = json.loads(sources)
                except ValueError:
                    sources = None
            if operation not in _OPERATIONS or (
                isinstance(sources, dict) and "gen_ai.operation.name" in sources
            ):
                operation = legacy_operations.get(str(kind).upper())
        if operation not in _OPERATIONS:
            continue
        code = span.get("status") or {}
        if isinstance(code, dict):
            code = code.get("code", span.get("status_code"))
        status = _STATUS.get(str(code).upper(), "UNSET")
        if operation == "execute_tool":
            priority = 0 if status == "ERROR" else 1
        else:
            priority = 2 if operation in _MODELS else 3
        if len(groups[priority]) < MAX_SPANS:
            groups[priority].append((position, span, operation, status))

    # Reserve representatives for retries and the model even on long traces.
    candidates = [group[0] for group in groups[:3] if group]
    for i, group in enumerate(groups):
        candidates.extend(group[1:] if i < 3 else group)
    if not candidates:
        return []

    # Priority determines inclusion only. Return the actual order of execution.
    selected = []
    used = 0
    for pos, span, operation, status in candidates[:MAX_SPANS]:
        node = _node(span, operation, status)
        used += len(json.dumps(node, ensure_ascii=False)) + 2
        if used > MAX_CHARS:
            break
        start = timestamp_ns(span.get("start_time_unix_nano"))
        selected.append((start, pos, node))
    if all(start is not None for start, _, _ in selected):
        selected.sort()
    else:
        selected.sort(key=lambda row: row[1])
    return [node for _, _, node in selected]


def read_trace_evidence(*, space, user, agent, sample) -> list[dict]:
    """Use the existing Agent-scoped provider and its verified full-detail read."""
    try:
        trace_id = sample["trace_id"]
        start, end = sample["start_ms"], sample["end_ms"]
        if (
            not isinstance(trace_id, str)
            or not _ID.fullmatch(trace_id)
            or type(start) is not int
            or type(end) is not int
            or not 0 < start <= end
            or not agent.uuid
            or not agent.agent_product
            or agent.space_id != space.pk
        ):
            raise InsightSourceError()
        # Resolve the live binding. A sampled Agent may have been reassigned
        # while the model decided whether more evidence was needed.
        _, current = authorize_diagnosis_agent(
            user,
            space.uuid,
            agent.uuid,
            permission=TELEMETRY_TRACE_READ_SENSITIVE,
            error_type=lambda *_: InsightSourceError(),
            prefix="INSIGHT",
        )
        if current.pk != agent.pk or current.agent_product != agent.agent_product:
            raise InsightSourceError()
        with query_memory_scope():
            detail = get_default_trace_query_service().get_trace_detail(
                space=space,
                user=user,
                trace_id=trace_id,
                query_params={
                    "agent_product": agent.agent_product,
                    "agent_uuid": str(agent.uuid),
                    "from": start,
                    "to": end + 1,
                },
                source_system_override="signoz",
            )
            return _select(detail, trace_id)
    except (
        TraceQueryServiceError,
        RequestException,
        ObservationSubjectError,
        SpaceAuthorizationError,
        PermissionDenied,
        PermissionError,
        KeyError,
        AttributeError,
        ValueError,
        TypeError,
        RecursionError,
        OverflowError,
    ):
        raise InsightSourceError() from None
