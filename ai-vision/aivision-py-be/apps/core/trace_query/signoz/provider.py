from __future__ import annotations

import json
import logging
import io
import re
import tempfile
from contextvars import copy_context
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

import requests
from apps.core.services.model_pricing import get_space_model_prices

from apps.core.metrics import external_call_timer
from apps.core.trace_query.rate_limit import upstream_rate_limit_error
from apps.core.trace_query.memory_budget import (
    admit_query,
    consume_bytes,
    positive_setting,
    request_byte_budget_exhausted,
)
from apps.core.trace_query.routing import resolve_signoz_runtime_config
from apps.core.services.agent_routing import resolve_space_agent_for_query
from apps.core.services.observation_subject_service import (
    ObservationSubjectError,
    require_agent_subject,
    require_default_subject,
)
from apps.core.trace_query.config import resolve_configured_agent_product
from apps.core.trace_query.semantics.codex_exec import COMMAND_OUTCOME
from apps.core.trace_query.semantics.observations import (
    _pilot_has_envelope,
    _value_state,
    io_attribute,
    observation_source,
    project_observation,
    pilot_terminal_text,
    reported_observation_kinds,
    span_resource,
    trace_output_state,
)
from apps.core.trace_query.native_projection import ProjectedNativeDetail, canonical_trace, io_preview, user_id_text
from apps.core.trace_query.semantics.usage import BILLING_OBJECTS, STANDARD
from apps.core.trace_query.media_visibility import redact_trace_media
from apps.core.trace_query.signoz.outline_cache import (
    TraceRevisionProof,
    build_cached_outline_snapshot,
    clear_direct_outline_cache,
    direct_outline_cache_key,
    direct_outline_trace_scope,
    get_direct_outline_cache,
    has_extra_outline_filters,
    trace_list_metadata_request,
    validate_trace_list_metadata_proof,
)
from apps.core.trace_query.types import (
    BaseTraceQuery,
    ObservationDetailQuery,
    SessionDetailQuery,
    SessionIOBatchQuery,
    SessionIOQuery,
    SessionListQuery,
    SessionUsageBatchQuery,
    SpanBatchQuery,
    TraceDetailQuery,
    TraceIOBatchQuery,
    TraceListQuery,
    TraceQueryServiceError,
    TraceUsageBatchQuery,
)


logger = logging.getLogger(__name__)
_TRACE_PROOF_UNSET = object()
TRACE_REVISION_PROOF_TIMEOUT_SECONDS = 3


def _epoch_millis(value: Any) -> Any:
    """Translate the ISO timestamps used by the AI Vision UI to epoch ms."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _span_snapshot_identity(span):
    # Full and outline reads share structural fields, but only full reads carry bodies.
    status = span.get("status")
    attributes = span.get("attributes")
    level = attributes.get("langfuse.observation.level") if isinstance(attributes, dict) else None
    return (
        span.get("trace_id"), span.get("span_id"), span.get("parent_span_id"),
        span.get("name"), span.get("kind"), span.get("start_time_unix_nano"),
        span.get("end_time_unix_nano"), span.get("duration_nano"),
        status.get("code") if isinstance(status, dict) else span.get("status_code"),
        isinstance(level, str) and level.upper() == "ERROR",
    )


def _span_source_revision(span):
    revision = span.get("source_row_revision")
    return revision if isinstance(revision, str) and revision.strip() else None


def _reconciled_pilot_tool_status(outline_span, span):
    """Allow a late OK/ERROR tool outcome on a verified Pilot tool row.

    The outline keeps the stored status, while the data plane can resolve the
    final outcome from the uniquely matched Pilot evidence on a direct read.
    Everything else must match, including the storage revision.
    """
    _, attributes = observation_source(span)
    resource = span_resource(span)
    if (
        resource.get("service.namespace") != "loongsuite-pilot"
        or attributes.get("gen_ai.operation.name") != "execute_tool"
        or not attributes.get("gen_ai.tool.call.id")
    ):
        return None
    outline_status = (outline_span.get("status") or {}).get("code")
    direct_status = (span.get("status") or {}).get("code")
    if outline_status != "UNSET" or direct_status not in ("OK", "ERROR"):
        return None
    return direct_status


_PREVIEW_BATCH_LIMIT = 24
_PREVIEW_TEXT_LIMIT = 16384
_SPAN_SCOPE_KEYS = ("from", "to", "space_id", "user", "agent_product")
_BILLING_SUPPLEMENT = (*BILLING_OBJECTS, *STANDARD["reasoning"])


def _may_charge_legacy_call(attrs):
    # Without a mode, an omitted billing object can make a legacy charge
    # look attributable. Plain spans and unpriceable usage need no body read.
    if not any(key in attrs for key in (
        "gen_ai.usage.total_cost", "gen_ai.usage.input_cost", "gen_ai.usage.output_cost",
        "langfuse.observation.cost_details", "gen_ai.provider.name", "gen_ai.system",
    )):
        return False
    kind, _ = reported_observation_kinds(attrs)
    return kind in ("GENERATION", "LLM", "EMBEDDING") or (
        kind in ("SPAN", "DECISION") and attrs.get("agentic.decision.type") in ("model_routing", "tool_approval")
    )


def _span_batch_scope(params):
    payload = {key: params[key] for key in _SPAN_SCOPE_KEYS if key in params}
    if "filters" in params:
        try:
            filters = json.loads(params["filters"])
        except (TypeError, ValueError) as exc:
            raise TraceQueryServiceError("Invalid trace filters", 3027) from exc
        if not isinstance(filters, list):
            raise TraceQueryServiceError("filters must be an array", 3027)
        payload["filters"] = filters
    return payload


def _pilot_direct_agent_span(span):
    attributes = span.get("attributes") or {}
    if str(attributes.get("agentic.tool.type") or "").strip().lower() == "subagent":
        return False
    if any(str(key).startswith("agentic.subagent.") for key in attributes):
        return False
    name = span.get("name") if isinstance(span.get("name"), str) else ""
    return (
        attributes.get("gen_ai.span.kind") in ("AGENT", "CHAIN")
        or attributes.get("gen_ai.operation.name") == "invoke_agent"
        or name.startswith("invoke_agent ")
    )


def _preview_is_tool_span(attributes):
    kind = str(attributes.get("gen_ai.span.kind") or "").upper()
    return (
        attributes.get("gen_ai.operation.name") == "execute_tool"
        or kind in ("TOOL", "MCP")
        or str(attributes.get("agentic.tool.type") or "").lower() in ("mcp", "skill")
    )


def _preview_is_mcp(attributes):
    if str(attributes.get("agentic.tool.type") or "").strip().lower() == "mcp":
        return True
    if str(attributes.get("gen_ai.span.kind") or "").upper() == "MCP":
        return True
    for key in (
        "agentic.tool.raw_name",
        "gen_ai.tool.name",
        "gen_ai.tool.call.name",
        "gen_ai.tool.namespace",
    ):
        value = attributes.get(key)
        if isinstance(value, str) and value.startswith("mcp__"):
            return True
    return any(
        isinstance(attributes.get(key), str) and attributes[key].strip()
        for key in ("mcp.server_id", "mcp.server_name", "gen_ai.mcp.server.name", "mcp.server.name")
    )


def _preview_is_skill(attributes):
    if str(attributes.get("agentic.tool.type") or "").strip().lower() == "skill":
        return True
    if any(
        isinstance(attributes.get(key), str) and attributes[key].strip()
        for key in ("gen_ai.skill.name", "agentic.skill.name")
    ):
        return True
    tool = str(
        attributes.get("gen_ai.tool.name")
        or attributes.get("agentic.tool.raw_name")
        or ""
    ).lower()
    return tool in ("load_skill", "skill", "read_skill")


def _preview_is_failed(span, attributes):
    status = span.get("status") if isinstance(span.get("status"), dict) else {}
    if str(status.get("code") or "").upper() in ("2", "ERROR", "STATUS_CODE_ERROR"):
        return True
    if str(attributes.get("pilot.tool.outcome") or "").lower() in ("error", "cancelled", "blocked"):
        return True
    return bool(
        attributes.get("error.type")
        or attributes.get("gen_ai.tool.call.error")
        or attributes.get(COMMAND_OUTCOME) == "error"
    )


def _preview_evidence_ids(spans):
    entries = []
    tools = []
    agent_fallback = []
    for span in spans:
        if span.get("contentUnavailableReason"):
            continue
        attributes = span.get("attributes") or {}
        if attributes.get("gen_ai.span.kind") == "ENTRY":
            entries.append(span)
        elif _preview_is_tool_span(attributes):
            tools.append(span)
    if not entries or len(entries) > _PREVIEW_BATCH_LIMIT:
        return []
    for entry in entries:
        if _preview_reply(_preview_messages(entry.get("attributes", {}).get("gen_ai.output.messages"))) is not None:
            continue
        if _pilot_has_envelope(
            (entry.get("attributes") or {}).get("gen_ai.output.messages")
        ):
            continue
        children = [
            span for span in spans
            if span.get("parent_span_id") == entry["span_id"]
            and _pilot_direct_agent_span(span)
        ]
        if len(children) == 1:
            agent_fallback.append(children[0])
    candidates = list(entries) + agent_fallback
    if len(candidates) + len(tools) <= _PREVIEW_BATCH_LIMIT:
        candidates += tools
    else:
        seen = {span["span_id"] for span in candidates}
        for priority in (
            lambda span: _preview_is_mcp(span.get("attributes") or {}),
            lambda span: _preview_is_skill(span.get("attributes") or {}),
            lambda span: _preview_is_failed(span, span.get("attributes") or {}),
        ):
            for span in tools:
                if len(candidates) >= _PREVIEW_BATCH_LIMIT:
                    break
                if span["span_id"] in seen or not priority(span):
                    continue
                candidates.append(span)
                seen.add(span["span_id"])
        for span in tools:
            if len(candidates) >= _PREVIEW_BATCH_LIMIT:
                break
            if span["span_id"] in seen:
                continue
            candidates.append(span)
            seen.add(span["span_id"])
    candidates = candidates[:_PREVIEW_BATCH_LIMIT]
    if not all(_span_source_revision(span) for span in candidates):
        return []
    return [span["span_id"] for span in candidates]


def _preview_messages(value):
    if isinstance(value, str) and len(value) <= 65536:
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return []
    return value if isinstance(value, list) else []


def _preview_reply(messages):
    return pilot_terminal_text(messages, "assistant")


def _preview_evidence(span):
    from apps.core.trace_query.semantics.skill_recognition import project_preview_skill

    fields = {}
    projected = {
        **{key: span[key] for key in (
            "trace_id", "span_id", "parent_span_id",
            "source_row_revision", "contentUnavailableReason",
        ) if key in span},
        "attributes": fields,
    }
    source_resource = span_resource(span)
    resource = {
        key: source_resource[key]
        for key in (
            "service.namespace",
            "aivision.agent.product",
            "ant.agent.product",
            "gen_ai.agent.type",
        )
        if isinstance(source_resource.get(key), str) and source_resource[key]
    }
    if resource:
        projected["resource"] = resource
    events = span.get("events")
    if isinstance(events, list):
        relevant_events = [
            event for event in events
            if isinstance(event, dict)
            and (
                event.get("name") in ("compaction", "compaction.attempt")
                or any(
                    str(key).startswith("nemo_relay.mark.")
                    for key in (event.get("attributes") or {})
                )
            )
        ]
        if relevant_events and len(json.dumps(relevant_events, ensure_ascii=False)) <= 16384:
            projected["events"] = relevant_events
    attributes = span.get("attributes") or {}
    if _preview_is_tool_span(attributes):
        status = span.get("status") or {}
        if status.get("code") in ("OK", "ERROR"):
            projected["status"] = {"code": status["code"]}
        for key in (
            "agentic.tool.name",
            "pilot.tool.outcome",
            "gen_ai.tool.name",
            "gen_ai.skill.name",
            "agentic.tool.type",
            "agentic.skill.name",
            "gen_ai.mcp.server.name",
            "mcp.server.name",
            "gen_ai.operation.name",
            "gen_ai.span.kind",
            "mcp.server_id",
            "mcp.tool_name",
            "gen_ai.tool.namespace",
            "agentic.tool.raw_name",
            "gen_ai.tool.call.id",
            "pilot.mcp.source",
            "error.type",
        ):
            value = attributes.get(key)
            if isinstance(value, str) and len(value) <= 512:
                fields[key] = value
        if attributes.get(COMMAND_OUTCOME) in ("error", "unknown"):
            fields[COMMAND_OUTCOME] = attributes[COMMAND_OUTCOME]
        if skill := project_preview_skill(span):
            projected["previewSkill"] = skill
    elif attributes.get("gen_ai.span.kind") == "ENTRY":
        reply = _preview_reply(_preview_messages(attributes.get("gen_ai.output.messages")))
        if reply and len(json.dumps(reply)) <= _PREVIEW_TEXT_LIMIT:
            fields["gen_ai.output.messages"] = [{"role": "assistant", "content": reply}]
        if messages := _preview_messages(attributes.get("gen_ai.input.messages")):
            users = [
                {key: message[key] for key in ("role", "content", "parts") if key in message}
                for message in messages if isinstance(message, dict) and message.get("role") == "user"
            ]
            if users and len(json.dumps(users)) <= _PREVIEW_TEXT_LIMIT:
                fields["gen_ai.input.messages"] = users
    elif _pilot_direct_agent_span(span):
        # The bounded fallback to the unique direct agent. Its terminal reply
        # stays absent when the ENTRY itself recorded one, so it never wins.
        reply = _preview_reply(_preview_messages(attributes.get("gen_ai.output.messages")))
        if reply and len(json.dumps(reply)) <= _PREVIEW_TEXT_LIMIT:
            fields["gen_ai.output.messages"] = [{"role": "assistant", "content": reply}]
    return projected


def _preview_output_semantics(spans):
    """Carry the confirmed Pilot terminal reply into outline preview evidence."""
    entries = [
        span for span in spans
        if not span.get("contentUnavailableReason")
        and observation_source(span)[1].get("gen_ai.span.kind") == "ENTRY"
    ]
    if len(entries) != 1:
        return None
    root_span = entries[0]
    root_resource = span_resource(root_span)
    if (
        root_span.get("name") != "enter_ai_application_system"
        or root_resource.get("service.namespace") != "loongsuite-pilot"
    ):
        return None
    if any("langfuse.trace.output" in observation_source(span)[1] for span in spans):
        return None
    try:
        root = project_observation(root_span, project_id="")
    except ValueError:
        return None
    text = pilot_terminal_text(root["output"], "assistant")
    source = root
    if text is not None and len(json.dumps(text)) > _PREVIEW_TEXT_LIMIT:
        return None
    if text is None and _pilot_has_envelope(root["output"]):
        return {
            "output": None,
            "outputState": trace_output_state(None, root),
            "ioSources": {"output": None},
        }
    if text is None and trace_output_state(None, root) == "cancelled":
        return {
            "output": None,
            "outputState": "cancelled",
            "ioSources": {"output": None},
        }
    if text is None:
        agents = []
        for span in spans:
            if (
                span.get("contentUnavailableReason")
                or span.get("parent_span_id") != root["id"]
            ):
                continue
            _, attributes = observation_source(span)
            if _pilot_direct_agent_span({**span, "attributes": attributes}):
                agents.append(span)
        if len(agents) != 1:
            return None
        try:
            agent = project_observation(agents[0], project_id="")
        except ValueError:
            return None
        text = pilot_terminal_text(agent["output"], "assistant")
        if text is None or len(json.dumps(text)) > _PREVIEW_TEXT_LIMIT:
            return None
        source = agent
    return {
        "output": text,
        "outputState": trace_output_state(text, root),
        "ioSources": {
            "output": {"spanId": source["id"], "rule": "pilot_assistant_message"},
        },
    }


_ERROR_BODY_MAX_BYTES = 8192
_DEFAULT_CAPACITY_ERROR_MESSAGE = (
    "Trace query exceeds capacity; narrow the time range/page size or retry shortly"
)
_CAPACITY_ERROR_MESSAGES = {
    "page_encoded_limit": (
        "Trace query page exceeds the encoded size budget; "
        "reduce the page size or narrow the time range"
    ),
    "window_source_limit": (
        "Trace query window exceeds the source data budget; narrow the time range"
    ),
    "single_trace_limit": (
        "A Trace in this query exceeds the single-Trace payload budget"
    ),
    "single_span_limit": (
        "A Span in this query exceeds the single-Span payload budget"
    ),
}
_CAPACITY_REASON_ALIASES = {
    "page_encoded_limit": "page_encoded_limit",
    "page_byte_limit": "page_encoded_limit",
    "page_size_limit": "page_encoded_limit",
    "page_budget_exceeded": "page_encoded_limit",
    "window_source_limit": "window_source_limit",
    "window_budget_exceeded": "window_source_limit",
    "recovery_window_limit": "window_source_limit",
    "window_resource_limit": "window_source_limit",
    "single_trace_limit": "single_trace_limit",
    "source_trace_payload_limit": "single_trace_limit",
    "trace_payload_limit": "single_trace_limit",
    "trace_size_limit": "single_trace_limit",
    "single_span_limit": "single_span_limit",
    "span_payload_limit": "single_span_limit",
    "span_size_limit": "single_span_limit",
}
_BUSY_REASON_ALIASES = {
    "query_capacity_busy": "query_capacity_busy",
    "concurrency_limit": "query_capacity_busy",
    "query_concurrency_limit": "query_capacity_busy",
    "rate_limited": "query_capacity_busy",
    "upstream_busy": "query_capacity_busy",
}
_SAFE_BUDGET_DETAIL_KEYS = (
    "limit_bytes",
    "max_bytes",
    "limit_traces",
    "limit_spans",
    "limit_span_bytes",
    "source_bytes",
    "encoded_bytes",
)
_BYTE_UNITS = {
    "b": 1,
    "byte": 1,
    "bytes": 1,
    "kb": 1000,
    "kib": 1024,
    "mb": 1000 * 1000,
    "mib": 1024 * 1024,
    "gb": 1000 * 1000 * 1000,
    "gib": 1024 * 1024 * 1024,
}
_NON_TRACE_DETAIL_SEGMENTS = frozenset(
    {
        "page",
        "window",
        "metrics-window",
        "read-model",
        "session-recovery",
        "batch",
        "io",
        "usage",
        "facets",
        "metrics",
    }
)
_WINDOW_SOURCE_LIMIT_PATTERNS = (
    re.compile(
        r"\b(?:complete\s+)?(?:recovery\s+|metrics\s+|source\s+|metadata\s+)?window\b.{0,80}\b(?:exceeds?|over)\b.{0,80}\b(?:resource\s+bound|source|metadata|spans?|traces?|budget|limit|capacity|envelope)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bwindow[_\s]+source[_\s]+(?:limit|budget|bound)\b", re.IGNORECASE),
    re.compile(r"\bwhole[- ]window\b.{0,60}\b(?:budget|limit|bound)\b", re.IGNORECASE),
)
_PAGE_ENCODED_LIMIT_PATTERNS = (
    re.compile(
        r"\b(?:decoded\s+)?page(?:\s+and\s+facets)?\b.{0,40}\b(?:exceeds?|over)\b.{0,40}\b(?:encoded|byte|size)\s*(?:budget|limit|bound)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bencoded\s+(?:page|response)\b.{0,60}\b(?:exceeds?|budget|limit)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bpage[_\s]+encoded[_\s]+(?:limit|budget)\b", re.IGNORECASE),
    re.compile(
        r"\btrace\s+page\s+exceeds\s+(?:the\s+)?(?:encoded|byte|size|resource)\s+(?:budget|limit|bound)(?:\s*;|\s*$)",
        re.IGNORECASE,
    ),
)
_SINGLE_SPAN_LIMIT_PATTERNS = (
    re.compile(
        r"\b(?:single\s+)?span(?:\s+(?:payload|body|row|size))?\b.{0,60}\b(?:exceeds?|over)\b.{0,60}\b(?:payload|byte|size|resource)?\s*(?:budget|limit|bound)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bper[- ]span\b.{0,40}\b(?:budget|limit|bound)\b.{0,30}\bexceeded\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:single_span_limit|span_payload_limit)\b", re.IGNORECASE),
)
_SINGLE_TRACE_LIMIT_PATTERNS = (
    re.compile(
        r"\b(?:single\s+|source\s+)?trace(?:\s+(?:payload|body|source|size))?\b.{0,60}\b(?:exceeds?|over)\b.{0,60}\b(?:payload|byte|size|span|resource)?\s*(?:budget|limit|bound)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bper[- ]trace\b.{0,40}\b(?:budget|limit|bound)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:single_trace_limit|source_trace_payload_limit|trace_payload_limit)\b",
        re.IGNORECASE,
    ),
)
_BUSY_MESSAGE_PATTERN = re.compile(
    r"\b(?:concurrency\s+limit|capacity\s+is\s+busy|too\s+many\s+concurrent)\b",
    re.IGNORECASE,
)


def _positive_int(value: Any) -> int | None:
    if type(value) is int and 0 < value < 2**63:
        return value
    return None


def _parse_byte_bound(amount: str, unit: str) -> int | None:
    factor = _BYTE_UNITS.get(unit.lower())
    if factor is None or not amount.isdigit():
        return None
    value = int(amount) * factor
    return value if 0 < value < 2**63 else None


def _is_single_trace_detail_request(
    path: str | None, view: str | None
) -> bool:
    if isinstance(view, str) and view.strip().lower() in ("outline", "preview", "count"):
        return True
    if not isinstance(path, str):
        return False
    clean_path = path.split("?", 1)[0].rstrip("/")
    prefix = "/api/v1/ai-vision/traces/"
    if not clean_path.startswith(prefix):
        return False
    suffix = clean_path[len(prefix):]
    return bool(suffix) and "/" not in suffix and suffix not in _NON_TRACE_DETAIL_SEGMENTS


def _read_bounded_error_json(
    response: requests.Response, *, max_bytes: int = _ERROR_BODY_MAX_BYTES
) -> dict[str, Any]:
    """Read at most ``max_bytes`` of an upstream error JSON object without buffering large bodies."""
    if max_bytes <= 0:
        return {}
    headers = getattr(response, "headers", None)
    if headers and not headers.get("Content-Encoding"):
        try:
            declared = int(headers.get("Content-Length", "0"))
        except (ValueError, TypeError):
            declared = 0
        if declared > max_bytes:
            return {}
    if getattr(response, "_content_consumed", False):
        content = getattr(response, "_content", b"")
        if not isinstance(content, (bytes, bytearray)) or not content or len(content) > max_bytes:
            return {}
        error_body = bytes(content)
    else:
        error_body = bytearray()
        chunk_size = min(1024, max_bytes)
        try:
            for chunk in response.iter_content(chunk_size=chunk_size):
                if len(error_body) + len(chunk) > max_bytes:
                    return {}
                error_body.extend(chunk)
                if len(error_body) >= max_bytes:
                    break
        except (requests.RequestException, OSError):
            return {}
        if not error_body:
            return {}
    try:
        parsed = json.loads(error_body)
    except (ValueError, AttributeError, RecursionError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _iter_error_containers(payload: dict[str, Any]) -> list[dict[str, Any]]:
    containers: list[dict[str, Any]] = []
    if not isinstance(payload, dict):
        return containers
    error = payload.get("error")
    if isinstance(error, dict):
        containers.append(error)
        if isinstance(error.get("details"), dict):
            containers.append(error["details"])
    data = payload.get("data")
    if isinstance(data, dict):
        containers.append(data)
    details = payload.get("details")
    if isinstance(details, dict):
        containers.append(details)
    containers.append(payload)
    return containers


def _extract_safe_budget_details(
    containers: list[dict[str, Any]], *, reason: str, message: str | None
) -> dict[str, int]:
    details: dict[str, int] = {}
    for container in containers:
        for key in _SAFE_BUDGET_DETAIL_KEYS:
            if key not in details:
                parsed = _positive_int(container.get(key))
                if parsed is not None:
                    details[key] = parsed
    if not message:
        return details
    if reason == "page_encoded_limit" and "limit_bytes" not in details:
        match = re.search(
            r"\b(\d+)\s*(KiB|MiB|GiB|KB|MB|GB|bytes?)\s+encoded\s+(?:budget|limit)\b",
            message,
            re.IGNORECASE,
        )
        if match:
            bound = _parse_byte_bound(match.group(1), match.group(2))
            if bound is not None:
                details["limit_bytes"] = bound
    elif reason == "window_source_limit":
        if "limit_bytes" not in details:
            match = re.search(
                r"\b(\d+)\s*(KiB|MiB|GiB|KB|MB|GB)\s+(?:source|metadata)\b",
                message,
                re.IGNORECASE,
            )
            if match:
                bound = _parse_byte_bound(match.group(1), match.group(2))
                if bound is not None:
                    details["limit_bytes"] = bound
        if "limit_traces" not in details:
            match = re.search(r"\b(\d+)\s+traces?\b", message, re.IGNORECASE)
            if match:
                bound = _positive_int(int(match.group(1)))
                if bound is not None:
                    details["limit_traces"] = bound
        if "limit_spans" not in details:
            match = re.search(r"\b(\d+)\s+spans?\b", message, re.IGNORECASE)
            if match:
                bound = _positive_int(int(match.group(1)))
                if bound is not None:
                    details["limit_spans"] = bound
        if "limit_span_bytes" not in details:
            match = re.search(
                r"\b(\d+)\s*(KiB|MiB|GiB|KB|MB|GB)\s+per\s+span\b",
                message,
                re.IGNORECASE,
            )
            if match:
                bound = _parse_byte_bound(match.group(1), match.group(2))
                if bound is not None:
                    details["limit_span_bytes"] = bound
    elif reason in ("single_trace_limit", "single_span_limit") and "limit_bytes" not in details:
        match = re.search(r"\b(\d+)\s*(KiB|MiB|GiB|KB|MB|GB)\b", message, re.IGNORECASE)
        if match:
            bound = _parse_byte_bound(match.group(1), match.group(2))
            if bound is not None:
                details["limit_bytes"] = bound
    return details


def _classify_capacity_error(
    payload: dict[str, Any],
    *,
    path: str | None = None,
    view: str | None = None,
) -> tuple[str | None, dict[str, int]]:
    """Map a bounded upstream 413 JSON body to a closed allowlist of safe reasons."""
    containers = _iter_error_containers(payload)
    messages: list[str] = []
    for container in containers:
        for key in ("reason", "code", "errorType", "type"):
            raw = container.get(key)
            if isinstance(raw, str):
                mapped = _CAPACITY_REASON_ALIASES.get(raw.strip().lower())
                if mapped is not None:
                    msg = next(
                        (
                            c[k][:1024]
                            for c in containers
                            for k in ("message", "error")
                            if isinstance(c.get(k), str) and c[k].strip()
                        ),
                        None,
                    )
                    return mapped, _extract_safe_budget_details(
                        containers, reason=mapped, message=msg
                    )
        for key in ("message", "error"):
            raw = container.get(key)
            if isinstance(raw, str) and raw.strip():
                messages.append(raw[:1024])
    # Single-trace detail endpoints (including view=outline/preview) reuse
    # SigNoz's recovery-window payload budget error when one trace exceeds its
    # outline/preview/response budget. Attribute that to the single trace
    # unless a more specific per-span limit is reported.
    if _is_single_trace_detail_request(path, view):
        pattern_groups = (
            ("single_span_limit", _SINGLE_SPAN_LIMIT_PATTERNS),
            ("single_trace_limit", _SINGLE_TRACE_LIMIT_PATTERNS),
            ("single_trace_limit", _WINDOW_SOURCE_LIMIT_PATTERNS),
            ("page_encoded_limit", _PAGE_ENCODED_LIMIT_PATTERNS),
        )
    else:
        # Check window limits (including compatibility trace-page metadata
        # windows) before page and per-trace/per-span patterns because window
        # bound messages can include a page prefix or per-span figures.
        pattern_groups = (
            ("window_source_limit", _WINDOW_SOURCE_LIMIT_PATTERNS),
            ("page_encoded_limit", _PAGE_ENCODED_LIMIT_PATTERNS),
            ("single_span_limit", _SINGLE_SPAN_LIMIT_PATTERNS),
            ("single_trace_limit", _SINGLE_TRACE_LIMIT_PATTERNS),
        )
    for message in messages:
        for reason, patterns in pattern_groups:
            if any(pattern.search(message) for pattern in patterns):
                return reason, _extract_safe_budget_details(
                    containers, reason=reason, message=message
                )
    return None, {}


def _classify_busy_error(payload: dict[str, Any]) -> str | None:
    containers = _iter_error_containers(payload)
    for container in containers:
        for key in ("reason", "code", "errorType", "type"):
            raw = container.get(key)
            if isinstance(raw, str):
                mapped = _BUSY_REASON_ALIASES.get(raw.strip().lower())
                if mapped is not None:
                    return mapped
    for container in containers:
        for key in ("message", "error"):
            raw = container.get(key)
            if isinstance(raw, str) and _BUSY_MESSAGE_PATTERN.search(raw[:1024]):
                return "query_capacity_busy"
    return None


class _SigNozClient:
    def __init__(self, config: dict[str, Any]) -> None:
        endpoint = config.get("endpoint") or config.get("signoz_endpoint")
        if not endpoint:
            raise TraceQueryServiceError("SigNoz endpoint is not configured", 3011)
        self.endpoint = str(endpoint).rstrip("/")
        self.api_key = str(
            config.get("api_key")
            or config.get("access_token")
            or config.get("signoz_api_key")
            or ""
        )

    @property
    def headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["SIGNOZ-API-KEY"] = self.api_key
        return headers

    @staticmethod
    def _decode(
        response: requests.Response,
        *,
        bounded_content=False,
        path: str | None = None,
        view: str | None = None,
    ) -> dict[str, Any]:
        limit = positive_setting("AIVISION_TRACE_RESPONSE_MAX_BYTES", 32 * 1024 * 1024)
        try:
            if response.status_code == 404:
                raise TraceQueryServiceError("Telemetry record not found", 3019)
            if response.status_code == 413:
                error_payload = _read_bounded_error_json(response)
                reason, details = _classify_capacity_error(
                    error_payload, path=path, view=view
                )
                raise TraceQueryServiceError(
                    _CAPACITY_ERROR_MESSAGES.get(reason, _DEFAULT_CAPACITY_ERROR_MESSAGE),
                    3036,
                    reason=reason,
                    details=details or None,
                )
            busy = upstream_rate_limit_error(response)
            if busy is not None:
                error_payload = _read_bounded_error_json(response)
                busy_reason = _classify_busy_error(error_payload)
                if busy_reason is not None:
                    busy.reason = busy_reason
                raise busy
            if response.status_code == 400:
                # Older SigNoz uses invalid_input/400 for bounded recovery.
                # Inspect only a small error body; never turn arbitrary 400s
                # (or authorization/transport errors) into capacity failures.
                error_payload = _read_bounded_error_json(response)
                error = error_payload.get("error", {}) if isinstance(error_payload, dict) else {}
                # Older stores ignore bounded_content and fail in the generic
                # row reader. Only a list's exact body read may recover this way.
                if (bounded_content and isinstance(error, dict) and error.get("code") == "invalid_input"
                        and isinstance(error.get("message"), str)
                        and re.fullmatch(r"query exceeds the [1-9][0-9]* row result limit; narrow the time range or filters",
                                         error["message"])):
                    raise TraceQueryServiceError("Trace exceeds the content-filter Span limit", 3036)
                if (isinstance(error, dict) and error.get("code") == "invalid_input"
                        and isinstance(error.get("message"), str)
                        and error["message"].startswith("complete recovery window exceeds ")):
                    reason = (
                        "single_trace_limit"
                        if _is_single_trace_detail_request(path, view)
                        else "window_source_limit"
                    )
                    details = _extract_safe_budget_details(
                        _iter_error_containers(error_payload),
                        reason=reason,
                        message=error["message"][:1024],
                    )
                    message = (
                        _CAPACITY_ERROR_MESSAGES["single_trace_limit"]
                        if reason == "single_trace_limit"
                        else (
                            "Trace recovery exceeds the data-size budget; narrow the time range. "
                            "Reducing page size may not reduce whole-window recovery."
                        )
                    )
                    raise TraceQueryServiceError(
                        message, 3036,
                        reason=reason,
                        details=details or None,
                    )
                if (path in ("/api/v1/ai-vision/traces/read-model/batch-publish",
                             "/api/v1/ai-vision/traces/read-model/publish")
                        and isinstance(error, dict) and error.get("code") == "invalid_input"
                        and error.get("message") in ("invalid projection operation preview",
                                                     "invalid projection operation previews")):
                    raise TraceQueryServiceError(
                        "Invalid projection operation preview", 3035,
                        reason="invalid_projection_operation_preview",
                    )
            response.raise_for_status()
            try:
                declared = int(response.headers.get("Content-Length", "0"))
            except (ValueError, TypeError):
                declared = 0
            if declared > limit:
                raise TraceQueryServiceError("Trace response exceeds the byte budget; narrow the time range or page size", 3036)
            # Spill to disk instead of retaining requests' bytes cache plus a
            # second Unicode copy. Count decoded bytes, including gzip bodies.
            with tempfile.TemporaryFile(mode="w+b") as body:
                total = 0
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    total += len(chunk)
                    if total > limit:
                        raise TraceQueryServiceError("Trace response exceeds the byte budget; narrow the time range or page size", 3036)
                    consume_bytes(len(chunk))
                    body.write(chunk)
                body.seek(0)
                with io.TextIOWrapper(body, encoding="utf-8-sig") as text:
                    try:
                        payload = json.load(text)
                    except (ValueError, RecursionError) as exc:
                        raise TraceQueryServiceError("Invalid SigNoz response", 3035) from exc
        finally:
            response.close()
        if (
            isinstance(payload, dict)
            and payload.get("status") == "success"
            and "data" in payload
        ):
            payload = payload["data"]
        if not isinstance(payload, dict):
            raise TraceQueryServiceError("Invalid SigNoz response", 3035)
        return payload

    def get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        pricing_inventory=False,
        pricing_context=False,
        timeout: int | float = 30,
    ) -> dict[str, Any]:
        admit_query()
        headers = self.headers
        if path == "/api/v1/ai-vision/traces/read-model/dirty":
            from .read_model import SUMMARY_SEMANTICS
            headers["X-AIVision-Projection-Semantics"] = SUMMARY_SEMANTICS
        if pricing_inventory:
            headers = {**headers, 'X-AIVision-Pricing-Inventory': '1'}
            if pricing_inventory == 'observations':
                headers['X-AIVision-Pricing-Inventory'] = 'observations'
            else:
                # Older data planes still recognize the original grouped contract.
                headers['X-AIVision-Pricing-Representation'] = 'mixed-v1'
        if pricing_context:
            headers = {**headers, 'X-AIVision-Pricing-Context': '1'}
        with external_call_timer("signoz", path):
            response = requests.get(
                f"{self.endpoint}{path}",
                params=params,
                headers=headers,
                timeout=timeout,
                stream=True,
            )
            return self._decode(
                response,
                bounded_content=(params or {}).get("bounded_content") == "1",
                path=path,
                view=(params or {}).get("view"),
            )

    def session_recovery(self, *, params):
        from .session_recovery import (
            CONTENT_TYPE,
            RECOVERY_PATH,
            SessionRecoveryUnavailable,
            decode_frames,
            invalid,
        )

        with requests.get(
            f"{self.endpoint}{RECOVERY_PATH}", params=params, headers={**self.headers, "Accept": CONTENT_TYPE},
            timeout=30, stream=True,
        ) as response:
            if response.status_code == 404:
                raise SessionRecoveryUnavailable
            media_type = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if response.status_code != 200 or media_type != CONTENT_TYPE:
                result = self._decode(response, path=RECOVERY_PATH)
                if result.get("supported") is False and isinstance(result.get("reason"), str) and result["reason"]:
                    raise SessionRecoveryUnavailable
                invalid("unexpected response media type")
            yield from decode_frames(response)

    def post(self, path: str, *, payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
        # Explicit operator cleanup has a bounded four-minute maintenance budget.
        # Keep ordinary query/projector requests at their existing deadline.
        operator_recovery = path == "/api/v1/ai-vision/traces/read-model/maintenance/resume"
        timeout = 245 if operator_recovery else 30
        request_headers = {**self.headers, **(headers or {})}
        if path in ("/api/v1/ai-vision/traces/read-model/publish",
                    "/api/v1/ai-vision/traces/read-model/batch-publish"):
            from .read_model import SUMMARY_SEMANTICS
            request_headers["X-AIVision-Projection-Semantics"] = SUMMARY_SEMANTICS
        if operator_recovery:
            # The normal API middleware defaults to 60 seconds. Use its existing
            # seconds-valued override only for the bounded maintenance action.
            request_headers["timeout"] = "240"
        body = {"json": payload}
        if path == "/api/v1/ai-vision/traces/read-model/list-publish":
            # Go retains the raw JSON of each published row. Default ASCII
            # escapes would inflate multilingual previews beyond the byte check.
            request_headers["Content-Type"] = "application/json"
            body = {"data": json.dumps(payload, ensure_ascii=False, allow_nan=False,
                                       separators=(",", ":")).encode("utf-8")}
        admit_query()
        with external_call_timer("signoz", path):
            response = requests.post(
                f"{self.endpoint}{path}",
                headers=request_headers,
                timeout=timeout,
                stream=True,
                **body,
            )
            return self._decode(response, path=path)


class SignozTraceProvider:
    """Read OTel spans from the OceanBase-backed SigNoz query profile.

    The provider intentionally depends on a small, explicit API contract instead
    of translating SigNoz SQL. OceanBase remains private behind SigNoz.
    """

    @staticmethod
    def _context(query: BaseTraceQuery) -> tuple[_SigNozClient, dict[str, Any]]:
        config = resolve_signoz_runtime_config(query)
        return _SigNozClient(config), config

    @staticmethod
    def _params(
        query: BaseTraceQuery, config: dict[str, Any], *, agent_filter: bool = True
    ) -> dict[str, Any]:
        space_id = str(getattr(query.space, "uuid", "") or "").strip()
        if not space_id:
            raise TraceQueryServiceError(
                "space_id is required for SigNoz queries", 3027
            )

        params: dict[str, Any] = {"space_id": space_id}
        for source, target in (
            ("from", "from"),
            ("fromTimestamp", "from"),
            ("to", "to"),
            ("toTimestamp", "to"),
            ("page", "page"),
            ("limit", "limit"),
            ("trace_id", "trace_id"),
            ("traceId", "trace_id"),
            ("session_id", "session_id"),
            ("sessionId", "session_id"),
            ("fields", "fields"),
            ("filters", "filters"),
            ("orderBy", "orderBy"),
            ("order_by", "orderBy"),
            ("searchType", "searchType"),
            ("search_type", "searchType"),
            ("keyword", "keyword"),
            ("input_keyword", "input_keyword"),
            ("tags", "tags"),
            ("tag", "tags"),
            ("env", "env"),
            ("scene", "scene"),
            ("username", "username"),
            ("include_spans", "include_spans"),
        ):
            value = query.get_param(source)
            if value not in (None, "") and target not in params:
                if target in {"from", "to"}:
                    value = _epoch_millis(value)
                elif target in {"fields", "filters", "tags"} and isinstance(
                    value, (list, tuple, dict)
                ):
                    value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                params[target] = value

        agent_product = resolve_configured_agent_product(config) or query.get_param(
            "agent_product"
        )
        if agent_product:
            params["agent_product"] = str(agent_product).strip()

        agent_uuid = query.get_param("agent_uuid")
        if agent_uuid and agent_filter:
            filters = params.get("filters", "[]")
            try:
                filters = json.loads(filters) if isinstance(filters, str) else filters
            except (ValueError, TypeError) as exc:
                raise TraceQueryServiceError("Invalid trace filters", 3027) from exc
            if not isinstance(filters, list):
                raise TraceQueryServiceError("filters must be an array", 3027)
            params["filters"] = json.dumps([*filters, {
                "field": "resource.attributes.aivision.agent.id", "op": "=", "value": str(agent_uuid),
            }])

        if getattr(query.space, "type", None) != 2:
            agent = (
                resolve_space_agent_for_query(
                    query.space,
                    query.agent_product,
                    agent_uuid=query.get_param("agent_uuid"),
                    active_statuses=(1, 2),
                )
                if getattr(query.space, "pk", None) and query.agent_product
                else None
            )
            # Market registration binds a collector subject to the Agent. Read
            # exactly that identity instead of requiring a second SigNoz binding.
            if agent is not None:
                params["user"] = require_agent_subject(agent)
            else:
                try:
                    params["user"] = require_default_subject(
                        space=query.space,
                        user=query.user,
                        source_system="signoz",
                    )
                except ObservationSubjectError:
                    # Spaces whose Agents came from the market only carry
                    # collector bindings; reuse that identity space-wide.
                    params["user"] = require_default_subject(
                        space=query.space,
                        user=query.user,
                        source_system="collector",
                    )
        else:
            requested_user = query.get_param("username")
            if requested_user:
                params["user"] = requested_user
        return params

    @classmethod
    def _batch_payload(
        cls,
        query: BaseTraceQuery,
        config: dict[str, Any],
        **values: Any,
    ) -> dict[str, Any]:
        params = cls._params(query, config)
        payload = {
            key: params[key]
            for key in ("from", "to", "space_id", "user", "agent_product")
            if key in params
        }
        payload.update(values)
        return payload

    def list_traces(self, query: TraceListQuery, *, _agent_filter: bool = True) -> dict[str, Any]:
        client, config = self._context(query)
        return client.get(
            "/api/v1/ai-vision/traces",
            params=self._params(query, config, agent_filter=_agent_filter),
        )

    @staticmethod
    def _freeze_window_params(query: BaseTraceQuery) -> dict[str, Any]:
        params = dict(query.query_params.items())
        # Freeze the implicit storage window once so every page/detail uses the
        # same boundaries. Public SDK reads supply an explicit retention range.
        if params.get("to", params.get("toTimestamp")) in (None, ""):
            params["to"] = int(datetime.now(timezone.utc).timestamp() * 1000)
        if params.get("from", params.get("fromTimestamp")) in (None, ""):
            end = _epoch_millis(params.get("to", params.get("toTimestamp")))
            if isinstance(end, bool) or not isinstance(end, int):
                raise TraceQueryServiceError("Invalid trace time boundary", 3027)
            params["from"] = end - 86400000
        for key in ("from", "to", "fromTimestamp", "toTimestamp"):
            if key in params:
                params[key] = _epoch_millis(params[key])
                if isinstance(params[key], bool) or not isinstance(params[key], int):
                    raise TraceQueryServiceError("Invalid trace time boundary", 3027)
        if params.get("from", params.get("fromTimestamp")) > params.get("to", params.get("toTimestamp")):
            raise TraceQueryServiceError("Trace from must not be after to", 3027)
        return params

    def collect_traces(self, query: BaseTraceQuery, *, _prices=None) -> dict[str, Any]:
        """Read a complete, bounded window for compatibility and analytics.

        The storage API has no snapshot cursor. Refuse changing totals, repeated
        IDs and missing pages rather than labeling an inconsistent scan complete.
        A future server aggregation can replace this without changing callers.
        """
        params = self._freeze_window_params(query)
        params.pop("fields", None)
        params.update(page=1, limit=200)
        # Storage accepts only one sort column. Trace IDs are unique, whereas
        # timestamps tie frequently and can reshuffle records between pages.
        params["orderBy"] = "trace_id.asc"
        expected = None
        seen: set[str] = set()
        rows: list[dict[str, Any]] = []
        page = 1
        while True:
            params["page"] = page
            page_query = TraceListQuery(query.space, query.user, dict(params))
            payload = (self.list_traces(page_query, _agent_filter=False)
                       if query.agent_uuid else self.list_traces(page_query))
            meta = payload.get("meta") or {}
            items = payload.get("data")
            total, pages, limit = (meta.get(k) for k in ("totalItems", "totalPages", "limit"))
            if (not isinstance(items, list)
                    or any(isinstance(x, bool) or not isinstance(x, int) for x in (total, pages, limit))
                    or total < 0 or pages < 0 or limit < 1
                    or meta.get("page") != page):
                raise TraceQueryServiceError("Incomplete trace pagination metadata", 3035)
            if total > 10000:
                raise TraceQueryServiceError("Trace scan limit is 10000; narrow the time range", 3027)
            if expected is None:
                expected = (total, pages, limit)
            elif expected != (total, pages, limit):
                raise TraceQueryServiceError("Changed trace window during pagination; retry", 3035)
            if pages != max(1, (total + limit - 1) // limit) and not (total == 0 and pages == 0):
                raise TraceQueryServiceError("Incomplete trace pagination metadata", 3035)
            for item in items:
                trace_id = item.get("trace_id") if isinstance(item, dict) else None
                if not isinstance(trace_id, str) or not trace_id or trace_id in seen:
                    raise TraceQueryServiceError("Duplicate or missing trace ID in window; retry", 3035)
                seen.add(trace_id)
                rows.append(item)
            if page >= pages:
                break
            if len(items) != limit:
                raise TraceQueryServiceError("Incomplete trace page; retry", 3035)
            page += 1
        if len(rows) != expected[0]:
            raise TraceQueryServiceError("Incomplete trace window; retry", 3035)
        prices = get_space_model_prices(query.space) if _prices is None else _prices
        details = []
        session_id = params.get("session_id", params.get("sessionId"))
        detail_params = dict(params)
        # session_id selects candidate trace IDs at span grain. Full details and
        # their independent span-count check must include SID-free ancestors.
        for key in ("session_id", "sessionId"):
            detail_params.pop(key, None)
        for row in rows:
            trace_id = row["trace_id"]
            try:
                detail_query = TraceDetailQuery(query.space, query.user, detail_params, trace_id)
                detail = (self.get_trace_detail(detail_query, _agent_filter=False, _prices=prices)
                          if query.agent_uuid else self.get_trace_detail(detail_query, _prices=prices))
            except TraceQueryServiceError as exc:
                if exc.code == 3019:
                    raise TraceQueryServiceError("Trace window changed before detail read; retry", 3035) from exc
                raise
            if detail.get("traceId") != trace_id or not isinstance(detail.get("spans"), list):
                raise TraceQueryServiceError("Incomplete trace detail; retry", 3035)
            span_ids = {span.get("span_id") for span in detail["spans"]}
            selected_span_ids = (span_ids if session_id in (None, "") else {
                span.get("span_id") for span in detail["spans"]
                if str(span.get("session_id") or "") == str(session_id)
            })
            if (None in span_ids or len(span_ids) != len(detail["spans"])
                    or row.get("span_count") != len(selected_span_ids)):
                raise TraceQueryServiceError("Incomplete trace spans or storage row limit; narrow the time range", 3035)
            if query.agent_uuid:
                identities = {str(self._span_resource(span).get("aivision.agent.id") or "")
                              for span in detail["spans"]}
                if len(identities) != 1 or "" in identities:
                    raise TraceQueryServiceError("Missing or mixed Agent identity in trace window; retry", 3035)
                if identities != {query.agent_uuid}:
                    continue
            details.append(detail)
        return {"data": details, "meta": {
            "totalItems": len(details), "complete": True,
            "from": params.get("from", params.get("fromTimestamp")),
            "to": params.get("to", params.get("toTimestamp")),
            "filters": params.get("filters", []),
            "timeBoundary": "fromInclusiveToExclusive",
        }}

    def _window(self, query: BaseTraceQuery, *, _snapshot=True, _raw=False, _metrics=False,
                _pricing_inventory=False, _pricing_context=False):
        from apps.core.trace_query.native_query import NativeTraceWindow, validate_params
        validate_params(query.query_params)
        # Do not trust a storage backend to implement public filtering semantics.
        # Fetch the authorized time window first, then filter/project/aggregate.
        params = {key: value for key, value in query.query_params.items()
                  if key in {"from", "to", "fromTimestamp", "toTimestamp", "agent_product", "agent_uuid"}}
        from .snapshot_window import query_snapshot_window, needs_raw_observations, metrics_need_content
        from .query_control import query_mode
        raw = (_raw or query_mode() == "raw" or needs_raw_observations(query.query_params)
               or _metrics and metrics_need_content(query.query_params))
        snapshot = (query_snapshot_window(self, BaseTraceQuery(query.space, query.user, params), raw=raw, include_metrics=_metrics,
                                          pricing_inventory=_pricing_inventory, pricing_context=_pricing_context)
                    if _snapshot and query.query_params.get("purpose") != "diagnosis_input" else None)
        if snapshot is not None:
            return snapshot
        prices = get_space_model_prices(query.space)
        result = self.collect_traces(BaseTraceQuery(query.space, query.user, params), _prices=prices)
        if query.query_params.get("purpose") == "diagnosis_input":
            from apps.core.trace_query.diagnosis_input import is_internal_output_trace
            result = {**result, "data": [detail for detail in result["data"]
                                       if not is_internal_output_trace(detail.get("spans", []))]}
            result["meta"] = {**result["meta"], "totalItems": len(result["data"])}
        try:
            window = NativeTraceWindow(result["data"], project_id=str(query.space.uuid),
                                       prices=prices,
                                       include_previews=True)
        except ValueError as exc:
            raise TraceQueryServiceError("Invalid native trace", 3035) from exc
        return window, result["meta"]

    def _query_trace_page(self, query: TraceListQuery) -> dict[str, Any] | None:
        from .pagination import query_trace_page
        return query_trace_page(self, query)

    def _exact_content_result(self, query, *, facets_only, allow_preparation):
        from .content_trace import query_content_window

        try:
            scoped_window = query_content_window(self, query, facets_only=facets_only, bounded_content=allow_preparation)
            if scoped_window is None:
                return None
            render = self._facet_window if facets_only else self._list_trace_window
            return render(query, *scoped_window)
        except TraceQueryServiceError as exc:
            # A single body or media scan can exceed its limit. Release the
            # detail before trying the same scoped predicate against summaries.
            if exc.code != 3036 or not allow_preparation or request_byte_budget_exhausted():
                raise
            return None

    def query_traces(self, query: TraceListQuery) -> dict[str, Any]:
        from ..content import parse_content_filter
        from ..native_query import (
            SESSION_MEMBERS_PURPOSE,
            normalized_agent_params,
            validate_params,
        )
        from .query_control import query_mode
        from .read_model import query_read_model

        mode = query_mode()
        frozen = replace(query, query_params=normalized_agent_params(self._freeze_window_params(query)))
        validate_params(frozen.query_params)
        from .list_preparation import ordinary_list, query_prepared_list, summary_params
        bounded = ordinary_list(frozen.query_params)
        if mode != "raw" and bounded:
            frozen = replace(frozen, query_params=summary_params(frozen.query_params))
        if parse_content_filter(frozen.query_params).active:
            exact = self._exact_content_result(frozen, facets_only=False, allow_preparation=mode != "raw" and bounded)
            if exact is not None:
                return exact
        if mode == "raw":
            return self._query_traces_legacy(frozen)
        try:
            candidate, diagnostic = query_read_model(self, frozen, bounded_summary=bounded)
        except TraceQueryServiceError as exc:
            if (
                exc.code != 3036
                or request_byte_budget_exhausted()
                or (not bounded and frozen.query_params.get("purpose") != SESSION_MEMBERS_PURPOSE)
            ):
                raise
            candidate, diagnostic = None, {"state": "fallback", "reason": "page_capacity"}
        if candidate is not None:
            candidate["meta"]["readModel"] = {"mode": mode, **diagnostic}
            return candidate
        if bounded:
            result = query_prepared_list(self, frozen)
            result['meta']['readModel'] = {'mode': mode, **diagnostic}
            return result
        result = self._query_traces_legacy(frozen)
        result["meta"]["readModel"] = {"mode": mode, **diagnostic}
        return result

    def _query_traces_legacy(self, query: TraceListQuery) -> dict[str, Any]:
        from .snapshot_window import query_snapshot_window, needs_raw_observations
        from .query_control import query_mode
        from ..native_query import requests_input_evidence
        # A declined summary is not a reason to hydrate the entire window.
        # The page adapter independently validates supported predicates, global
        # totals/facets, complete traces and authorized scope. Try it before
        # recovery so an unrelated >512 MiB window cannot block a valid page.
        # Explicit raw mode retains its complete-window diagnostic semantics;
        # evidence requests already use the page contract for full page IO.
        diagnosis_purpose = query.query_params.get("purpose") == "diagnosis_input"
        evidence = requests_input_evidence(query.query_params)
        page_attempted = evidence or (query_mode() != "raw" and not diagnosis_purpose)
        page_capacity_error = None
        if page_attempted:
            try:
                page = self._query_trace_page(query)
            except TraceQueryServiceError as exc:
                if exc.code != 3036 or request_byte_budget_exhausted():
                    raise
                # Complete page spans may exceed capacity even when clean
                # summaries plus small dirty traces fit a verified snapshot.
                page_capacity_error, page = exc, None
            if page is not None:
                return page
        raw = query_mode() == "raw" or needs_raw_observations(query.query_params)
        snapshot = query_snapshot_window(self, query, raw=raw) if not diagnosis_purpose else None
        if snapshot is None:
            if page_capacity_error is not None:
                raise page_capacity_error
            page = None if page_attempted else self._query_trace_page(query)
            if page is not None:
                return page
            window, meta = self._window(query, _snapshot=False)
        else:
            window, meta = snapshot
        return self._list_trace_window(query, window, meta)

    @staticmethod
    def _list_trace_window(query, window, meta):
        result = window.list(query.query_params, allow_media=query.allow_sensitive_media)
        result["meta"].update({k: v for k, v in meta.items() if k != "totalItems"})
        result["meta"]["filters"] = query.get_param("filters", [])
        result["meta"]["agent_uuid"] = query.agent_uuid
        result["meta"]["agent_product"] = query.agent_product
        result["meta"].setdefault("queryMode", "compatibility_scan")
        from apps.core.trace_query.native_query import USER_IDENTITY_SEMANTICS
        result["meta"].update(userIdentityFacetsComplete=True, userIdentitySemantics=USER_IDENTITY_SEMANTICS)
        result["facets"] = window.facets(query.query_params, allow_media=query.allow_sensitive_media)
        return result

    def query_metrics(self, query: BaseTraceQuery) -> dict[str, Any]:
        from ..content import parse_content_filter
        from .statistics_aggregate import query_metrics_aggregate
        if parse_content_filter(query.query_params).active:
            raise TraceQueryServiceError("Trace content filters apply to trace lists and facets", 3027)
        aggregate = query_metrics_aggregate(self, query)
        if aggregate is not None:
            result = aggregate['metrics']
            result['meta'].update(filters=query.get_param('filters', []),
                                  agent_uuid=query.agent_uuid, agent_product=query.agent_product)
            return result
        window, meta = self._window(query, _metrics=True)
        return {**window.metrics(query.query_params), "meta": {**meta, "filters": query.get_param("filters", []),
                "agent_uuid": query.agent_uuid, "agent_product": query.agent_product}}

    def list_facets(self, query: TraceListQuery) -> dict[str, Any]:
        from .list_preparation import ordinary_list, query_prepared_list
        from .read_model import facet_result, query_read_model
        from .query_control import query_mode
        mode = query_mode()
        frozen = replace(query, query_params=self._freeze_window_params(query))
        if mode == "raw":
            return self._list_facets_legacy(frozen)
        bounded = ordinary_list(frozen.query_params)
        exact = self._exact_content_result(frozen, facets_only=True, allow_preparation=bounded)
        if exact is not None:
            return exact
        witness = replace(frozen, query_params={
            **frozen.query_params, "page": 1, "limit": 1, "fields": ["trace_id"]})
        try:
            candidate, diagnostic = query_read_model(self, witness, bounded_summary=True)
        except TraceQueryServiceError as exc:
            if exc.code != 3036 or not bounded or request_byte_budget_exhausted():
                raise
            candidate, diagnostic = None, {"state": "fallback", "reason": "page_capacity"}
        if candidate is not None:
            projected = facet_result(candidate)
            if projected is not None:
                projected["meta"]["readModel"] = {"mode": mode, **diagnostic}
                return projected
            diagnostic = {"state": "fallback", "reason": "facet_window_count_unavailable"}
        result = facet_result(query_prepared_list(self, witness))
        result["meta"]["readModel"] = {"mode": mode, **diagnostic}
        return result

    def _list_facets_legacy(self, query: TraceListQuery) -> dict[str, Any]:
        from .content_trace import query_content_window
        scoped_window = query_content_window(self, query, facets_only=True)
        window, meta = scoped_window if scoped_window is not None else self._window(query)
        return self._facet_window(query, window, meta)

    @staticmethod
    def _facet_window(query, window, meta):
        from apps.core.trace_query.native_query import ENVIRONMENT_SEMANTICS, USER_IDENTITY_SEMANTICS
        return {"data": window.facets(query.query_params, allow_media=query.allow_sensitive_media), "meta": {
            **meta, "supported": True, "environmentSemantics": ENVIRONMENT_SEMANTICS,
            "environmentFacetsComplete": True, "filters": query.get_param("filters", []),
            "userIdentityFacetsComplete": True, "userIdentitySemantics": USER_IDENTITY_SEMANTICS,
            "agent_uuid": query.agent_uuid, "agent_product": query.agent_product,
        }}

    def get_trace_detail(self, query: TraceDetailQuery, *, _agent_filter: bool = True, _prices=None) -> dict[str, Any]:
        client, config = self._context(query)
        view = None
        if query.get_param("small_preview") == "1":
            view = "preview"
        elif query.get_param("allow_outline") == "1":
            view = "outline"
        if view:
            query = replace(query, query_params=self._freeze_window_params(query))
        params = self._params(query, config, agent_filter=_agent_filter)
        if query.get_param("media_view") == "1":
            params["media_view"] = "1"
        return self._read_trace_detail(
            query, client, params, verify_agent=_agent_filter, prices=_prices, view=view
        )

    def _outline_billing(self, query, client, params, spans, *, verify_agent, direct_spans):
        """The pinned outline attests legacy fields only, even on a settled call."""
        paid, legacy = {}, {}
        for row in spans:
            if row.get("outline_pricing_evidence") != "complete":
                continue
            _, attrs = observation_source(row)
            mode = attrs.get("aivision.billing.mode")
            # Settlement takes precedence. Usage or dimensions alone cannot
            # prove the outline retained settlement or every reasoning alias.
            if "aivision.billing.cost" in attrs:
                continue
            if mode == "pay_as_you_go":
                paid[row["span_id"]] = row
            elif mode is None and _may_charge_legacy_call(attrs):
                legacy[row["span_id"]] = row
        if not paid and not legacy:
            return spans, set()

        # Only enrich the internal projection. Never return bodies in an outline
        # or expand the selected-span path into a second batch of direct reads.
        selected = direct_spans is not None
        if not selected:
            ids = [sid for sid, row in paid.items() if _span_source_revision(row)
                   and not row.get("contentUnavailableReason")]
            # Spend the remaining budget on unclassified calls. Keep their
            # measured tokens even if we cannot certify every legacy charge.
            for sid, row in legacy.items():
                if len(ids) >= _PREVIEW_BATCH_LIMIT:
                    break
                if _span_source_revision(row) and not row.get("contentUnavailableReason"):
                    ids.append(sid)
            direct_spans = []
            if 0 < len(ids) <= _PREVIEW_BATCH_LIMIT:
                scope = _span_batch_scope(params)
                try:
                    batch = client.post("/api/v1/ai-vision/spans/batch?media_view=1", payload={
                        **scope, "trace_id": query.trace_id, "span_ids": ids,
                    })
                except TraceQueryServiceError:
                    # A failed optional read cannot certify a legacy total.
                    batch = {"spans": []}
                direct_spans = batch.get("spans")
                if not isinstance(direct_spans, list) or any(
                    not isinstance(row, dict) or row.get("trace_id") != query.trace_id
                    or row.get("span_id") not in ids for row in direct_spans
                ) or len({row["span_id"] for row in direct_spans}) != len(direct_spans):
                    raise TraceQueryServiceError("Invalid billing span batch", 3035, reason="invalid_snapshot")
                self._verify_scope(query, [row for row in direct_spans if not row.get("contentUnavailableReason")],
                                   verify_agent=verify_agent)

        projected = {}
        for row in direct_spans:
            sid = row.get("span_id")
            outline = paid.get(sid) or legacy.get(sid)
            if (not outline or row.get("contentUnavailableReason") or not _span_source_revision(row)
                    or _span_source_revision(row) != _span_source_revision(outline)
                    or _span_snapshot_identity(row) != _span_snapshot_identity(outline)):
                continue
            _, attrs = observation_source(row)
            if attrs.get("aivision.billing.mode") != ("pay_as_you_go" if sid in paid else None):
                continue
            extra = {k: attrs[k] for k in _BILLING_SUPPLEMENT if k in attrs}
            if len(json.dumps(extra)) > _PREVIEW_TEXT_LIMIT:
                continue
            projected[sid] = {**outline, "attributes": {**(outline.get("attributes") or {}), **extra}}
        # Selected calls are priced from their complete bodies by
        # _add_direct_span_usage, which checks revisions or compares the
        # original legacy evidence when a data plane has no revision token.
        unverified = set() if selected else legacy.keys() - projected.keys()
        for sid in paid.keys() - projected.keys():
            projected[sid] = {**paid[sid], "outline_pricing_evidence": "clipped"}
        return [projected.get(row["span_id"], row) for row in spans], unverified

    def _read_trace_detail(
        self,
        query,
        client,
        params,
        *,
        verify_agent=True,
        prices=None,
        view=None,
        direct_spans=None,
        _trace_proof=_TRACE_PROOF_UNSET,
    ):
        count_params = {key: value for key, value in params.items()
                        if key not in ("fields", "orderBy", "trace_id", "page", "limit", "media_view")}
        path = f"/api/v1/ai-vision/traces/{query.trace_id}"
        previous = {}
        minimum_count = 0
        if view:
            # The data plane bounds both drawer views, including retries after a flush.
            params = {**params, "view": view}
        cache = get_direct_outline_cache()
        trace_proof_before: TraceRevisionProof | None = None
        if view == "outline" and verify_agent and cache.is_enabled():
            # Capture the server-side trace revision BEFORE reading the outline so
            # subsequent direct span lookups can prove no mutation occurred in the
            # interval [trace_proof_before, trace_proof_after].
            if _trace_proof is _TRACE_PROOF_UNSET:
                trace_proof_before = self._read_trace_revision_proof(query, client, params)
            else:
                trace_proof_before = _trace_proof
        # Detail and count are separate storage snapshots. A flush between them
        # may add spans; reconcile only a growing, unchanged subset, at most
        # three times. Never retry transport errors, identity/content changes,
        # duplicate IDs, malformed counts or a shrinking trace.
        try:
            for attempt in range(3):
                result = client.get(path, params=params)
                spans = result.get("spans") if view else result.get("spans", [])
                # Pre-outline SigNoz ignores view and returns complete raw rows.
                # Reuse that bounded response and verify its count via the legacy list.
                legacy_full = (
                    view == "outline" and "view" not in result and isinstance(spans, list)
                    and bool(spans) and all(isinstance(span, dict) and "payload" in span for span in spans)
                )
                if view and (
                    (result.get("view") != view and not legacy_full) or result.get("traceId") != query.trace_id
                    or not isinstance(spans, list)
                    or any(not isinstance(span, dict) or span.get("trace_id") != query.trace_id for span in spans)
                ):
                    raise TraceQueryServiceError(f"Invalid trace {view}", 3035, reason="invalid_snapshot")
                self._verify_scope(query, spans, verify_agent=verify_agent)
                span_ids = [span.get("span_id") for span in spans]
                if any(not isinstance(sid, str) or not sid for sid in span_ids) or len(set(span_ids)) != len(spans):
                    raise TraceQueryServiceError("Invalid trace span identities; retry", 3035, reason="invalid_snapshot")
                current = {span.get("span_id"): span for span in spans}
                if any(current.get(sid) != span for sid, span in previous.items()):
                    raise TraceQueryServiceError(
                        "Trace changed during detail read; retry", 3035, reason="snapshot_changed"
                    )
                if not spans and not view:
                    return result
                if view and not legacy_full:
                    count_result = client.get(path, params={**count_params, "view": "count"})
                    if count_result.get("view") != "count" or count_result.get("traceId") != query.trace_id:
                        raise TraceQueryServiceError("Invalid trace span count; retry", 3035, reason="invalid_snapshot")
                    count = count_result.get("spanCount")
                else:
                    listing = client.get("/api/v1/ai-vision/traces", params={
                        **count_params, "trace_id": query.trace_id, "page": 1, "limit": 1,
                    })
                    rows = listing.get("data")
                    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                        raise TraceQueryServiceError("Invalid trace span count; retry", 3035, reason="invalid_snapshot")
                    # Legacy storage can return other trace IDs despite the list filter.
                    matching = [row for row in rows if row.get("trace_id") == query.trace_id]
                    if len(matching) != 1:
                        raise TraceQueryServiceError("Invalid trace span count; retry", 3035, reason="invalid_snapshot")
                    count = matching[0].get("span_count")
                if type(count) is not int or count < minimum_count:
                    raise TraceQueryServiceError(
                        "Invalid or shrinking trace count during detail read", 3035, reason="invalid_snapshot"
                    )
                if count == len(spans):
                    if view and not spans:
                        raise TraceQueryServiceError(f"Empty trace {view}; retry", 3035, reason="invalid_snapshot")
                    break
                if count > len(spans) and attempt < 2:
                    logger.info("Native trace detail snapshot advanced: spans=%d count=%d read=%d",
                                len(spans), count, attempt + 1)
                    minimum_count = count
                    previous = current
                    continue
                raise TraceQueryServiceError(
                    "Incomplete trace spans or storage row limit; narrow the time range", 3035,
                    reason="span_count_mismatch",
                )
        except TraceQueryServiceError:
            if view == "outline" and verify_agent:
                get_direct_outline_cache().invalidate_trace(direct_outline_trace_scope(query, client))
            raise
        if result.get("spans"):
            result["meta"] = {"complete": True, "expectedSpanCount": len(spans),
                              "from": count_params.get("from"), "to": count_params.get("to"),
                              "timeBoundary": "fromInclusiveToExclusive"}
            is_outline = result.get("view") == "outline"
            if is_outline:
                # Completeness proves membership only. Keep per-span exclusions
                # on the tree and never fetch all bodies when one is unavailable.
                result["meta"]["fullPreviewAvailable"] = (
                    result.pop("fullPreviewAvailable", None) is True
                    and not any(span.get("contentUnavailableReason") for span in spans)
                )
                if not result["meta"]["fullPreviewAvailable"] and (ids := _preview_evidence_ids(spans)):
                    result["meta"]["previewEvidenceSpanIds"] = ids
            from apps.core.trace_query.semantics.observations import project_native_trace
            prices = get_space_model_prices(query.space) if prices is None else prices
            projection = result
            unverified = set()
            if is_outline:
                projected_spans, unverified = self._outline_billing(
                    query, client, count_params, spans, verify_agent=verify_agent, direct_spans=direct_spans,
                )
                projection = {**result, "spans": projected_spans}
            canonical = project_native_trace(projection, project_id=str(query.space.uuid), prices=prices,
                                             unverified_billing_ids=unverified)
            root = next(span for span in canonical["observations"] if span["id"] == canonical["rootObservationId"])
            result["semantics"] = {key: canonical[key] for key in (
                "input", "output", "tags", "environment", "environmentSource", "usage", "reportedUsage", "coverage", "costCoverage",
                "rootObservationId", "rootSelectionReason", "missingParentIds")}
            # A complete outline proves span membership, but omits output and
            # error.type. Its status text alone cannot establish cancellation.
            result["semantics"]["outputState"] = "unknown" if is_outline else trace_output_state(canonical["output"], root)
            result["semantics"]["userId"] = user_id_text(canonical["userId"])
            result["semantics"]["ioSources"] = canonical.get("ioSources")
            result["sessionId"] = canonical["sessionId"]
            from apps.core.trace_query.semantics.usage import observation_cost_coverages
            call_coverages = observation_cost_coverages(canonical["observations"])
            calls = {item["id"]: item for item in canonical["observations"] if item["id"] in call_coverages}
            # Older clients read derived skill tags from the root span.
            for span in result["spans"]:
                identifier = str(span.get("span_id"))
                if identifier in calls:
                    # Keep derived prices separate from original attributes.
                    # Detail and span-batch consumers share this frozen book
                    # and complete-trace ownership evidence.
                    span["usage"] = calls[identifier]["usage"]
                    span["costCoverage"] = call_coverages[identifier]
                if span.get("span_id") == canonical["rootObservationId"] and isinstance(
                    span.get("attributes"), dict
                ):
                    span["attributes"]["langfuse.trace.tags"] = root["attributes"].get("langfuse.trace.tags", [])
            projected = ProjectedNativeDetail(result, canonical, project_id=str(query.space.uuid), prices=prices)
            if view == "outline" and verify_agent:
                cache_key = direct_outline_cache_key(
                    query, client, params, prices, verify_agent=verify_agent
                )
                snapshot = build_cached_outline_snapshot(
                    projected,
                    snapshot_identity_fn=_span_snapshot_identity,
                    source_revision_fn=_span_source_revision,
                    trace_scope=direct_outline_trace_scope(query, client),
                    trace_proof=trace_proof_before,
                    exact_span_count=not has_extra_outline_filters(
                        params, query.agent_uuid
                    ),
                )
                if snapshot is not None:
                    cache.put(cache_key, snapshot)
                else:
                    cache.invalidate(cache_key)
            return projected
        return result

    _span_resource = staticmethod(span_resource)

    @classmethod
    def _verify_scope(cls, query, spans, *, verify_agent=True):
        # Every span is stamped by the authenticated collector. A matching root
        # cannot authorize a sibling/child belonging to a different identity.
        for span in spans:
            resource = cls._span_resource(span)
            if str(resource.get("aivision.space.id", "")) != str(query.space.uuid):
                raise TraceQueryServiceError("Telemetry record not found", 3019)
            if verify_agent and query.get_param("agent_uuid") and str(resource.get("aivision.agent.id", "")) != str(query.get_param("agent_uuid")):
                raise TraceQueryServiceError("Telemetry record not found", 3019)

    def list_mcp_spans(self, query: TraceListQuery) -> dict[str, Any]:
        client, config = self._context(query)
        return client.get(
            "/api/v1/ai-vision/mcp/tools",
            params={**self._params(query, config), "spans_only": "true"},
        )

    def list_memory_spans(self, query: TraceListQuery) -> dict[str, Any]:
        client, config = self._context(query)
        try:
            return client.get(
                "/api/v1/ai-vision/memory/operations",
                params=self._params(query, config),
            )
        except TraceQueryServiceError as exc:
            if exc.code == 3019:
                raise TraceQueryServiceError(
                    "Memory operation queries require a data plane with native memory support",
                    3011,
                    reason="native_memory_unsupported",
                ) from exc
            raise

    def list_skill_spans(self, query: TraceListQuery) -> dict[str, Any]:
        client, config = self._context(query)
        return client.get(
            "/api/v1/ai-vision/skill/spans",
            params=self._params(query, config),
        )

    def get_skill_source_spans(self, query: SpanBatchQuery) -> dict[str, Any]:
        span_ids = set(query.span_ids)
        if not span_ids:
            return {"spans": []}
        client, config = self._context(query)
        result = client.post(
            "/api/v1/ai-vision/spans/batch?media_view=1",
            payload=self._batch_payload(query, config, trace_id=query.trace_id, span_ids=sorted(span_ids)),
        )
        spans = result.get("spans")
        if not isinstance(spans, list) or any(
            not isinstance(span, dict) or not isinstance(span.get("span_id"), str)
            or span["span_id"] not in span_ids
            or span.get("trace_id") != query.trace_id for span in spans
        ) or len({span["span_id"] for span in spans}) != len(spans):
            raise TraceQueryServiceError("Invalid Skill source span response", 3035)
        self._verify_scope(query, spans)
        return {"spans": spans}

    def list_sessions(self, query: SessionListQuery) -> dict[str, Any]:
        if query.get_param("session_semantics") is not None:
            return self._list_canonical_sessions(query)
        from apps.core.trace_query.native_sessions import NativeSessionWindow

        params = self._freeze_window_params(query)
        # Storage session facets do not support instance identity predicates.
        # Select, paginate and aggregate only the verified native span window.
        scan_params = {key: value for key, value in params.items() if key in {
            "from", "to", "fromTimestamp", "toTimestamp", "agent_product", "agent_uuid",
        }}
        scan = self.collect_traces(BaseTraceQuery(query.space, query.user, scan_params))
        if scan.get("meta", {}).get("complete") is not True:
            raise TraceQueryServiceError("Incomplete session window; retry", 3035)
        try:
            result = NativeSessionWindow(
                scan["data"], project_id=str(query.space.uuid),
                prices=get_space_model_prices(query.space),
            ).list(params)
        except ValueError as exc:
            raise TraceQueryServiceError("Invalid native session", 3035) from exc
        result["meta"].update({key: value for key, value in scan["meta"].items() if key != "totalItems"})
        result["meta"].update(agent_uuid=query.agent_uuid, agent_product=query.agent_product)
        return result

    def _list_canonical_sessions(self, query: SessionListQuery) -> dict[str, Any]:
        from apps.core.trace_query.canonical_sessions import prepare_params
        from .session_read_model import query_read_model
        from .query_control import query_mode
        params = prepare_params(self._freeze_window_params(query))
        frozen = SessionListQuery(query.space, query.user, params)
        mode = query_mode()
        if mode == "raw":
            return self._canonical_sessions_legacy(frozen)
        try:
            candidate, diagnostic = query_read_model(self, frozen)
            if candidate is not None:
                candidate["meta"]["readModel"] = {"mode": mode, **diagnostic}
                return candidate
            result = self._canonical_sessions_legacy(frozen)
        except TraceQueryServiceError as exc:
            if exc.code != 3036 or request_byte_budget_exhausted():
                raise
            from .session_recovery import SessionRecoveryUnavailable, recover_list

            try:
                result = recover_list(self, frozen, self._session_window_scope(frozen))
            except SessionRecoveryUnavailable:
                raise exc from None
            diagnostic = {"state": "fallback", "reason": "window_capacity"}
        result["meta"]["readModel"] = {"mode": mode, **diagnostic}
        return result

    def _canonical_sessions_legacy(self, query: SessionListQuery) -> dict[str, Any]:
        from apps.core.trace_query.canonical_sessions import CanonicalSessionWindow
        params = dict(query.query_params)
        scope = self._session_window_scope(query)
        from .snapshot_window import query_snapshot_window
        from .query_control import query_mode
        snapshot = query_snapshot_window(self, scope, raw=query_mode() == "raw")
        if snapshot is not None:
            window, meta = snapshot
            rows = [{**row, "_traceTags": trace["tags"]} for row, trace in zip(window.rows, window.traces)]
            result = CanonicalSessionWindow(rows).list(params)
            result["meta"].update({key: value for key, value in meta.items() if key != "totalItems"},
                                  agent_uuid=query.agent_uuid, agent_product=query.agent_product)
            return result
        scan = self.collect_traces(scope)
        if scan.get("meta", {}).get("complete") is not True:
            raise TraceQueryServiceError("Incomplete canonical session window; retry", 3035)
        try:
            result = CanonicalSessionWindow.from_details(scan["data"], project_id=str(query.space.uuid),
                        prices=get_space_model_prices(query.space)).list(params)
        except ValueError as exc:
            raise TraceQueryServiceError("Invalid canonical session", 3035) from exc
        for key in ("from", "to"):
            if scan["meta"].get(key) is not None:
                result["meta"][key] = scan["meta"][key]
        result["meta"].update(agent_uuid=query.agent_uuid, agent_product=query.agent_product,
                              queryMode="canonical_session_scan")
        return result

    @staticmethod
    def _usage_item(identifier, usage):
        return {"id": identifier, "inputTokens": usage["input"], "outputTokens": usage["output"],
                "totalTokens": usage["total"], "usageDetails": {"input": usage["input"], "output": usage["output"], "total": usage["total"]},
                "usage": usage, "costCoverage": usage["costCoverage"]}

    @staticmethod
    def _io_item(identifier, input_trace, output_trace=None, *, session=False):
        # Legacy native consumers accept JSON strings; canonical projection keeps
        # arbitrary JSON values unchanged for SDK readback and exports.
        def text(value):
            return value if value is None or isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        def source(trace, field):
            if trace is None:
                return None, None
            root = next(span for span in trace["observations"] if span["id"] == trace["rootObservationId"])
            if trace.get(field) is None:
                return None, root
            derived = (trace.get("ioSources") or {}).get(field)
            if derived:
                evidence = {"traceId": trace["id"], **derived}
                if session:
                    evidence["rule"] = (
                        "session_first_trace/" if field == "input" else "session_last_trace/"
                    ) + evidence["rule"]
                selected = next((
                    span for span in trace["observations"] if span["id"] == derived["spanId"]
                ), root)
                return evidence, selected
            explicit = "langfuse.trace." + field
            rule = ("trace_attribute:" + explicit if explicit in root["attributes"]
                    else "trace_root:" + trace["rootSelectionReason"])
            selected = io_attribute(root["attributes"], field)
            if explicit not in root["attributes"] and selected == "aivision.request." + field:
                rule += "/attribute:" + selected
            if session:
                rule = ("session_first_trace/" if field == "input" else "session_last_trace/") + rule
            return {"traceId": trace["id"], "spanId": root["id"], "rule": rule}, root
        if output_trace is None and not session:
            output_trace = input_trace
        input_value = input_trace["input"] if input_trace else None
        output_value = output_trace["output"] if output_trace else None
        input_source, _ = source(input_trace, "input")
        output_source, root = source(output_trace, "output")
        return {"id": identifier, "input": text(input_value), "output": text(output_value),
                "inputValue": input_value, "outputValue": output_value,
                "inputSource": input_source, "outputSource": output_source,
                "inputState": _value_state(input_value), "outputState": trace_output_state(output_value, root)}

    def _projected_traces(self, query, trace_ids, *, parallel=True):
        """Project distinct traces in request order with one frozen price book."""
        from concurrent.futures import ThreadPoolExecutor

        from django.db import connection

        prices = get_space_model_prices(query.space)

        def project(trace_id):
            detail = self.get_trace_detail(
                TraceDetailQuery(query.space, query.user, query.query_params, trace_id), _prices=prices
            )
            return canonical_trace(
                detail,
                project_id=str(query.space.uuid),
                prices=prices,
            )

        ids = list(dict.fromkeys(trace_ids))
        if not parallel or len(ids) < 2:
            return [project(trace_id) for trace_id in ids]

        def project_in_worker(trace_id):
            try:
                return project(trace_id)
            finally:
                # Runtime-config resolution may touch the ORM off the request
                # thread; Django opens a connection per thread, so close it.
                connection.close()

        with ThreadPoolExecutor(max_workers=min(8, len(ids))) as pool:
            futures = [pool.submit(copy_context().run, project_in_worker, trace_id) for trace_id in ids]
            return [future.result() for future in futures]

    def _freeze_session_query(self, query):
        from ..canonical_sessions import SEMANTICS

        if query.get_param("session_semantics") not in (None, SEMANTICS):
            raise TraceQueryServiceError("Unsupported session_semantics", 3027)
        keys = {"from", "to", "fromTimestamp", "toTimestamp", "agent_product", "agent_uuid", "session_semantics"}
        scoped = replace(query, query_params={key: value for key, value in query.query_params.items() if key in keys})
        return replace(scoped, query_params=self._freeze_window_params(scoped))

    @staticmethod
    def _session_window_scope(query):
        params = {key: value for key, value in query.query_params.items() if key in {
            "from", "to", "fromTimestamp", "toTimestamp", "agent_product", "agent_uuid",
        }}
        return BaseTraceQuery(query.space, query.user, params)

    def _session_summary(self, query, session_ids):
        from ..canonical_sessions import SEMANTICS
        from .query_control import query_mode
        from .session_read_model import query_exact_session

        if (query.get_param("session_semantics") == SEMANTICS and query.agent_uuid
                and len(session_ids) == 1 and query_mode() != "raw"):
            return query_exact_session(self, query, session_ids[0])
        return None

    @staticmethod
    def _group_session_traces(window, session_ids, *, canonical):
        from ..semantics.observations import timestamp_ns

        groups = {identifier: [] for identifier in session_ids}
        for row, trace in zip(window.rows, window.traces):
            ids = [row["session_id"]] if canonical else trace["sessionIds"]
            for identifier in ids:
                if identifier in groups:
                    groups[identifier].append(trace)
        for traces in groups.values():
            traces.sort(key=lambda trace: (timestamp_ns(trace["timestamp"]), trace["id"]))
        return groups

    def _session_traces(self, query, session_ids, *, include_io=False):
        from ..canonical_sessions import SEMANTICS
        from .query_control import query_mode

        try:
            return self._session_traces_snapshot(query, session_ids, include_io=include_io)
        except TraceQueryServiceError as exc:
            if (
                exc.code != 3036
                or request_byte_budget_exhausted()
                or query_mode() == "raw"
                or query.get_param("session_semantics") != SEMANTICS
            ):
                raise
            from .session_recovery import SessionRecoveryUnavailable, recover_groups

            try:
                return recover_groups(self, self._session_window_scope(query), session_ids, include_io=include_io)
            except SessionRecoveryUnavailable:
                raise exc from None

    def _session_traces_snapshot(self, query, session_ids, *, include_io):
        from ..canonical_sessions import SEMANTICS
        from .query_control import query_mode
        from .snapshot_window import query_snapshot_window

        canonical = query.get_param("session_semantics") == SEMANTICS
        scope = self._session_window_scope(query)
        use_raw_snapshot = True
        if query_mode() != "raw":
            snapshot = query_snapshot_window(self, scope, include_metrics=True)
            if snapshot is None:
                # The metrics reader already tried the raw snapshot capability.
                use_raw_snapshot = False
            else:
                window, meta = snapshot
                # Older metrics facts omit child-only and aliased membership.
                if canonical or all("sessionIds" in trace for trace in window.traces):
                    groups = self._group_session_traces(window, session_ids, canonical=canonical)
                    if not include_io:
                        return groups, meta
                    hydrated = self._session_io_sources(scope, window, groups, canonical=canonical)
                    if hydrated is not None:
                        return hydrated, meta
        # Without complete membership or a matching source fence, resolve the
        # request from a fresh, complete window. Physical session_id filters
        # cannot discover canonical aliases or prove legacy child membership.
        window, meta = self._window(scope, _snapshot=use_raw_snapshot, _raw=True)
        return self._group_session_traces(window, session_ids, canonical=canonical), meta

    def _session_io_sources(self, query, window, groups, *, canonical):
        from .selected_sources import read_selected_sources

        # Session IO only reads the first input and last output. A dirty Trace
        # already arrived as complete raw spans in this same snapshot.
        endpoints = {identifier: traces[:1] + traces[-1:] if len(traces) > 1 else traces
                     for identifier, traces in groups.items()}
        clean = {row["trace_id"] for row in window.rows if "sourceRevision" in row}
        selected = list(dict.fromkeys(trace["id"] for traces in endpoints.values()
                                      for trace in traces if trace["id"] in clean))
        if not selected:
            return endpoints
        details = read_selected_sources(self, query, window, selected)
        if details is None:
            return None
        hydrated = {detail["traceId"]: canonical_trace(detail, project_id=str(query.space.uuid))
                    for detail in details}
        for identifier, traces in endpoints.items():
            endpoints[identifier] = [hydrated.get(trace["id"], trace) for trace in traces]
            for trace in endpoints[identifier]:
                ids = [trace["sessionId"]] if canonical else trace["sessionIds"]
                if identifier not in ids:
                    raise TraceQueryServiceError("Selected Trace source differs from session membership", 3035)
        return endpoints

    def _session_usage_item(self, identifier, traces, *, canonical):
        from ..canonical_sessions import aggregate_trace_usage
        from ..semantics.usage import aggregate_usage

        if canonical:
            # The validated session page combines disjoint per-Trace totals.
            # Do the same on the compatibility path for stable results.
            usages = [trace.get("usage") or aggregate_usage(trace["observations"]) for trace in traces]
            usage = aggregate_trace_usage([
                {"usage": item, "coverage": {"billableCalls": item["observationCount"]}} for item in usages
            ])
            return self._canonical_session_usage_item(identifier, usage)
        return self._usage_item(identifier, aggregate_usage(
            o for trace in traces for o in trace["observations"]))

    def _canonical_session_usage_item(self, identifier, usage):
        # Keep the established detail/batch provenance for deduplicated calls.
        source = "aggregate_unique_calls"
        return self._usage_item(identifier, {
            **usage, "source": dict.fromkeys(usage["source"], source),
            "cost": {**usage["cost"], "source": source},
        })

    def get_session_detail(self, query: SessionDetailQuery) -> dict[str, Any]:
        from ..canonical_sessions import SEMANTICS
        from ..semantics.observations import timestamp_ns

        query = self._freeze_session_query(query)
        identifier = query.session_id
        canonical = query.get_param("session_semantics") == SEMANTICS
        summary = self._session_summary(query, [identifier])
        if summary is not None:
            row, meta = summary
            if row is None:
                raise TraceQueryServiceError("Session not found", 3019)
            trace_ids = row["matched_trace_ids"]
            usage = self._canonical_session_usage_item(identifier, row["usage"])
        else:
            groups, meta = self._session_traces(query, [identifier])
            traces = groups[identifier]
            if not traces:
                raise TraceQueryServiceError("Session not found", 3019)
            trace_ids = [trace["id"] for trace in traces]
            usage = self._session_usage_item(identifier, traces, canonical=canonical)

        if canonical:
            # Canonical membership uses the exact selection window from the list.
            start_ms = query.get_param("from", query.get_param("fromTimestamp"))
            end_ms = query.get_param("to", query.get_param("toTimestamp"))
            meta = {**meta, "sessionSemantics": SEMANTICS}
        else:
            start_ms = timestamp_ns(traces[0]["timestamp"]) // 1000000
            end_ns = start_ms * 1000000
            for trace in traces:
                end_ns = max(end_ns, timestamp_ns(trace.get("lastEndTime")) or end_ns)
                for observation in trace["observations"]:
                    # Include the final span's start even if it has no end.
                    end_ns = max(end_ns, timestamp_ns(observation["startTime"]) + 1,
                                 timestamp_ns(observation.get("endTime")) or end_ns)
            end_ms = (end_ns + 999999) // 1000000
            # A span may finish after the selection window.
            if meta.get("from") is not None:
                start_ms = max(start_ms, int(meta["from"]))
            if meta.get("to") is not None:
                end_ms = min(end_ms, int(meta["to"]))
        return {"sessionId": identifier, "traceCount": len(trace_ids), "traceIds": trace_ids,
                "timeRange": {"from": str(start_ms), "to": str(end_ms)}, "usage": usage, "meta": meta}

    def get_trace_io_batch(self, query: TraceIOBatchQuery) -> dict[str, Any]:
        preview_only = query.get_param("preview_only") == "1"
        # Drawer detail modes may omit output or cancellation evidence. The
        # batch projects I/O from full detail, even when it returns a compact preview.
        detail_params = {key: value for key, value in query.query_params.items()
                         if key not in {"allow_outline", "small_preview"}}
        if preview_only:
            detail_params["media_view"] = "1"
        query = replace(query, query_params=detail_params)
        # A Session drawer can read its Trace list alongside this batch. Keep
        # each IO batch to one upstream read at a time so both fit the budget.
        traces = self._projected_traces(query, query.trace_ids, parallel=False)
        if preview_only:
            items = []
            for trace in traces:
                # Display-only previews never restore media or retain full value
                # copies. Remove references before slicing serialized messages,
                # so a truncated fragment cannot escape later Viewer filtering.
                preview = io_preview({**trace, **{
                    field: redact_trace_media(trace[field]) for field in ("input", "output")
                }})
                items.append({"id": trace["id"], "input": preview["input"], "output": preview["output"],
                              "ioPreview": preview})
            return {"data": items}
        return {"data": [self._io_item(trace["id"], trace) for trace in traces]}

    def get_trace_usage_batch(self, query: TraceUsageBatchQuery) -> dict[str, Any]:
        return {"data": [self._usage_item(trace["id"], trace["usage"])
                         for trace in self._projected_traces(query, query.trace_ids)]}

    def get_session_io_batch(self, query: SessionIOBatchQuery) -> dict[str, Any]:
        if not query.session_ids:
            return {"data": []}
        groups, meta = self._session_traces(self._freeze_session_query(query), query.session_ids, include_io=True)
        return {"data": [self._io_item(identifier, traces[0] if traces else None,
                                        traces[-1] if traces else None, session=True)
                         for identifier, traces in groups.items()], "meta": meta}

    def get_session_io(self, query: SessionIOQuery) -> dict[str, Any]:
        result = self.get_session_io_batch(
            SessionIOBatchQuery(
                query.space,
                query.user,
                query.query_params,
                [query.session_id],
            )
        )
        return next(
            (
                item
                for item in result.get("data", [])
                if item.get("id") == query.session_id
            ),
            self._io_item(query.session_id, None, session=True),
        )

    def get_session_usage_batch(self, query: SessionUsageBatchQuery) -> dict[str, Any]:
        from ..canonical_sessions import SEMANTICS

        if not query.session_ids:
            return {"data": []}
        query = self._freeze_session_query(query)
        session_ids = list(dict.fromkeys(query.session_ids))
        summary = self._session_summary(query, session_ids)
        if summary is not None:
            row, meta = summary
            item = (self._canonical_session_usage_item(session_ids[0], row["usage"]) if row is not None
                    else self._session_usage_item(session_ids[0], [], canonical=True))
            return {"data": [item], "meta": meta}
        groups, meta = self._session_traces(query, session_ids)
        canonical = query.get_param("session_semantics") == SEMANTICS
        return {"data": [self._session_usage_item(identifier, traces, canonical=canonical)
                         for identifier, traces in groups.items()], "meta": meta}

    def get_span_batch(self, query: SpanBatchQuery) -> dict[str, Any]:
        span_ids = list(dict.fromkeys(query.span_ids))
        if not span_ids:
            return {"spans": []}
        projection = query.get_param("view")
        bounded = projection in ("skill_relations", "preview_evidence")
        if bounded and (query.get_param("lookup") != "direct" or len(span_ids) > _PREVIEW_BATCH_LIMIT):
            raise TraceQueryServiceError("Projection requires a direct lookup of at most 24 spans", 3027)
        if query.get_param("lookup") == "direct":
            client, config = self._context(query)
            query = replace(query, query_params=self._freeze_window_params(query))
            params = self._params(query, config)
            if params.keys() - {*_SPAN_SCOPE_KEYS, "filters"}:
                raise TraceQueryServiceError(
                    "Direct span lookup supports only time, agent scope and a filters array", 3027
                )
            payload = _span_batch_scope(params)
            path = "/api/v1/ai-vision/spans/batch"
            if bounded or query.get_param("media_view") == "1":
                path += "?media_view=1"
            def read_batch(ids):
                try:
                    result = client.post(path, payload={
                        **payload, "trace_id": query.trace_id, "span_ids": ids,
                    })
                except TraceQueryServiceError as exc:
                    if exc.code != 3036:
                        raise
                    if len(ids) == 1:
                        return [{
                            "trace_id": query.trace_id,
                            "span_id": ids[0],
                            "contentUnavailableReason": "span_payload_limit",
                        }]
                    middle = len(ids) // 2
                    return read_batch(ids[:middle]) + read_batch(ids[middle:])
                batch_spans = result.get("spans")
                if not isinstance(batch_spans, list) or any(
                    not isinstance(span, dict) or span.get("trace_id") != query.trace_id
                    or span.get("span_id") not in ids for span in batch_spans
                ):
                    raise TraceQueryServiceError("Invalid span batch response", 3035)
                self._verify_scope(
                    query,
                    [span for span in batch_spans if not span.get("contentUnavailableReason")],
                )
                return batch_spans

            spans = read_batch(span_ids)
            if len({span["span_id"] for span in spans}) != len(spans):
                raise TraceQueryServiceError("Duplicate span batch response", 3035)
            if bounded:
                if len({span["span_id"] for span in spans}) != len(spans):
                    raise TraceQueryServiceError("Duplicate projected span IDs", 3035)
                if projection == "preview_evidence":
                    response = {"view": projection, "spans": [
                        span if span.get("contentUnavailableReason") else _preview_evidence(span)
                        for span in spans
                    ]}
                    if semantics := _preview_output_semantics(spans):
                        response["semantics"] = semantics
                    return response
                from apps.core.trace_query.semantics.skill_recognition import project_skill_relation

                return {"spans": [
                    span if span.get("contentUnavailableReason") else project_skill_relation(span)
                    for span in spans
                ]}
            self._add_direct_span_usage(query, client, params, spans)
            return {"spans": spans}
        detail = self.get_trace_detail(TraceDetailQuery(query.space, query.user, query.query_params, query.trace_id))
        return {"spans": [span for span in detail["spans"] if span.get("span_id") in span_ids]}

    clear_outline_cache = staticmethod(clear_direct_outline_cache)

    @staticmethod
    def _read_trace_revision_proof(
        query: BaseTraceQuery,
        client: _SigNozClient,
        params: dict[str, Any],
    ) -> TraceRevisionProof | None:
        """Fetch and verify the scoped trace's server-side revision proof.

        Uses ``GET /api/v1/ai-vision/traces/read-model/list-metadata`` which reads
        the trace's monotonic ``source_revision`` and ``maintenance_generation``
        without loading span bodies. Returns ``None`` (fail closed) whenever the
        optional proof is unavailable, timed out, malformed, or fails validation.
        Auth/permission, rate-limit, and capacity errors still propagate.
        """
        request = trace_list_metadata_request(query, params)
        if request is None:
            return None
        try:
            proof = client.get(
                "/api/v1/ai-vision/traces/read-model/list-metadata",
                params=request,
                timeout=TRACE_REVISION_PROOF_TIMEOUT_SECONDS,
            )
        except TraceQueryServiceError as exc:
            if exc.code == 3019:
                return None
            if exc.code == 3035:
                logger.warning(
                    "Optional trace revision proof could not be decoded (code=%s); falling back to fresh outline",
                    exc.code,
                )
                return None
            raise
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", None)
            if status in (400, 404, 405, 408):
                return None
            if type(status) is int and 500 <= status < 600:
                logger.warning(
                    "Optional trace revision proof failed with HTTP %s; falling back to fresh outline",
                    status,
                )
                return None
            raise
        except requests.RequestException as exc:
            logger.warning(
                "Optional trace revision proof request failed (%s); falling back to fresh outline",
                type(exc).__name__,
            )
            return None
        return validate_trace_list_metadata_proof(
            proof,
            space_id=request["space_id"],
            trace_id=request["trace_id"],
            from_ms=request["from"],
            to_ms=request["to"],
            user=params.get("user"),
            agent_product=params.get("agent_product"),
            agent_uuid=query.agent_uuid,
        )

    @staticmethod
    def _matches_cached_outline(snapshot, spans, model_spans) -> bool:
        for span in model_spans:
            if span["span_id"] not in snapshot.observation_ids:
                return False
        for span in spans:
            if span.get("start_time_unix_nano") is None:
                continue
            sid = span["span_id"]
            cached_span = snapshot.spans.get(sid)
            if cached_span is None:
                return False
            revision = _span_source_revision(span)
            if not revision or revision != cached_span.source_revision:
                return False
            expected_identity = cached_span.snapshot_identity
            reconciled = _reconciled_pilot_tool_status(
                {"status": {"code": cached_span.status_code}}, span
            )
            if reconciled is not None:
                expected_identity = expected_identity[:8] + (reconciled, expected_identity[9])
            if expected_identity != _span_snapshot_identity(span):
                return False
        return True

    def _add_direct_span_usage(self, query, client, params, spans):
        from apps.core.trace_query.semantics.observations import project_observation
        from apps.core.trace_query.semantics.usage import observation_cost_coverages

        project_id = str(query.space.uuid)
        model_spans = []
        for span in spans:
            if span.get("start_time_unix_nano") is None:
                continue
            observation = project_observation(span, project_id=project_id)
            if observation["type"] in {"GENERATION", "EMBEDDING"}:
                model_spans.append(span)
        if not model_spans:
            return

        # A single span cannot prove it owns a measurement. Read bounded
        # ancestry and validate its completeness before attaching pricing,
        # reusing a verified cached outline only when scope, pricing, span
        # identity, per-span revision, and the full scoped trace's server-side
        # (maintenance_generation, source_revision, span_count) all match.
        prices = get_space_model_prices(query.space)
        cache = get_direct_outline_cache()
        cache_key = direct_outline_cache_key(
            query, client, params, prices, verify_agent=True
        )
        cached_outline = cache.get(cache_key)
        trace_proof_for_refresh: Any = _TRACE_PROOF_UNSET
        if cached_outline is not None:
            if self._matches_cached_outline(cached_outline, spans, model_spans):
                current_proof = self._read_trace_revision_proof(query, client, params)
                trace_proof_for_refresh = current_proof
                if (
                    current_proof is not None
                    and (
                        current_proof.maintenance_generation,
                        current_proof.source_revision,
                    )
                    == cached_outline.trace_revision
                    and current_proof.span_count == cached_outline.trace_span_count
                ):
                    direct_calls = {
                        span["span_id"]: project_observation(
                            span, project_id=project_id, prices=prices
                        )
                        for span in spans
                        if span.get("start_time_unix_nano") is not None
                    }
                    context = [
                        direct_calls.get(item["id"], item)
                        for item in cached_outline.observations
                    ]
                    coverages = observation_cost_coverages(context)
                    for span in model_spans:
                        sid = span["span_id"]
                        span["usage"] = direct_calls[sid]["usage"]
                        span["costCoverage"] = coverages[sid]
                    return
            cache.invalidate(cache_key)

        trace_query = TraceDetailQuery(query.space, query.user, query.query_params, query.trace_id)
        outline = self._read_trace_detail(
            trace_query,
            client,
            params,
            prices=prices,
            view="outline",
            direct_spans=spans,
            _trace_proof=trace_proof_for_refresh,
        )
        outline_spans = {span["span_id"]: span for span in outline["spans"]}
        direct_calls = {}
        matching_revisions = set()
        for span in spans:
            if span.get("start_time_unix_nano") is None:
                continue
            sid = span["span_id"]
            outline_span = outline_spans.get(sid, {})
            revision = _span_source_revision(span)
            outline_revision = _span_source_revision(outline_span)
            reconciled = _reconciled_pilot_tool_status(outline_span, span)
            if reconciled is not None and revision == outline_revision:
                outline_span = {**outline_span, 'status': {'code': reconciled}}
            if (_span_snapshot_identity(outline_span) != _span_snapshot_identity(span)
                    or (revision and outline_revision and revision != outline_revision)):
                raise TraceQueryServiceError(
                    "Trace changed during detail read; retry", 3035, reason="snapshot_changed"
                )
            if revision and revision == outline_revision:
                matching_revisions.add(sid)
            direct_calls[sid] = project_observation(span, project_id=project_id, prices=prices)
        context = []
        for item in outline.canonical["observations"]:
            sid = item["id"]
            evidence = direct_calls.get(sid, item)
            if sid not in matching_revisions and (
                item.get("pricingEvidenceClipped")
                or evidence["type"] != item["type"]
                or evidence["usage"] != item["usage"]
                or (not _span_source_revision(outline_spans[sid])
                    and item["attributes"].get("agentic.decision.type") in ("model_routing", "tool_approval"))
            ):
                # Older data planes cannot prove that a selected raw body
                # resolves clipped or conflicting billing evidence in this tree.
                evidence = {**evidence, "pricingEvidenceClipped": True}
            context.append(evidence)
        coverages = observation_cost_coverages(context)
        for span in model_spans:
            sid = span["span_id"]
            span["usage"] = direct_calls[sid]["usage"]
            span["costCoverage"] = coverages[sid]

    def get_observation_detail(self, query: ObservationDetailQuery) -> dict[str, Any]:
        if not query.trace_id:
            raise TraceQueryServiceError(
                "trace_id is required for SigNoz span lookup", 3027
            )
        batch = self.get_span_batch(
            SpanBatchQuery(
                query.space,
                query.user,
                query.query_params,
                query.trace_id,
                [query.observation_id],
            )
        )
        for span in batch.get("spans", []):
            if span.get("span_id") == query.observation_id:
                return span
        raise TraceQueryServiceError("Span not found", 3019)
