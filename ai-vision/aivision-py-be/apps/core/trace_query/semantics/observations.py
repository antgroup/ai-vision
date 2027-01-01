"""Lossless trace projections shared by native and compatibility consumers."""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from .skill_recognition import trace_skill_tag_changes
from .sdk_metadata import OTLP_SCOPE_NAME, langfuse_metadata_is_json
from .usage import FIELDS, aggregate_usage, indexed_model_prices, normalize_usage, reported_usage, usage_coverage

_TIME = re.compile(
    r"^(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)?$"
)
_EXPLICIT_BILLING_OPERATIONS = (
    "generate_content", "realtime_inference",
    "image_generation", "video_generation", "audio_generation",
    "speech_synthesis", "speech_recognition", "model_request",
)
_OPERATIONS = {
    "chat": "GENERATION",
    **dict.fromkeys(_EXPLICIT_BILLING_OPERATIONS, "GENERATION"),
    "text_completion": "GENERATION",
    "embeddings": "EMBEDDING",
    "embedding": "EMBEDDING",
    "embed": "EMBEDDING",
    "create_embedding": "EMBEDDING",
    "workflow": "CHAIN",
    "invoke_workflow": "CHAIN",
    "chain": "CHAIN",
    "react": "CHAIN",
    "memory": "CHAIN",
    "rerank": "CHAIN",
    "execute_tool": "TOOL",
    "invoke_agent": "AGENT",
    "retrieval": "RETRIEVER",
}
_MODEL_FIELDS = (
    "gen_ai.request.model",
    "gen_ai.response.model",
    "langfuse.observation.model.name",
    "llm.model_name",
)


def timestamp_ns(value):
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, str):
        match = _TIME.match(value)
        if match:
            whole, fraction, offset = match.groups()
            try:
                parsed = datetime.fromisoformat(
                    whole + (offset or "+00:00").replace("Z", "+00:00")
                )
                delta = parsed.astimezone(timezone.utc) - datetime(
                    1970, 1, 1, tzinfo=timezone.utc
                )
            except (ValueError, OverflowError):
                return None
            return (delta.days * 86400 + delta.seconds) * 1000000000 + int(
                (fraction or "").ljust(9, "0")
            )
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            return None
        return int(number)
    except (ValueError, TypeError, InvalidOperation):
        return None


def iso_timestamp(value):
    nano = timestamp_ns(value)
    if nano is None:
        return None
    seconds, fraction = divmod(nano, 1000000000)
    return (
        datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        + f".{fraction:09d}Z"
    )


def _json(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            pass
    return value


def _first(mapping, *keys, default=None):
    return next((mapping[key] for key in keys if mapping.get(key) is not None), default)


def _tag_labels(value):
    # SDKs store a string, a string array, or its JSON encoding. Structured
    # attributes must remain inspectable by the media filter in the raw span.
    if isinstance(value, str) and value.lstrip().startswith(("[", "{", '"')):
        value = _json(value)
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return [tag for tag in value if isinstance(tag, str)]
    return []


def _metadata(attrs, prefix):
    base = _json(attrs.get(prefix))
    result = dict(base) if isinstance(base, dict) else {}
    # Newly ingested legacy SDK values retain their actual OTLP type. Rows
    # without provenance keep the established historical projection; their
    # original SDK version/type cannot be recovered from the stored string.
    decode = langfuse_metadata_is_json(attrs) is not False
    result.update(
        {
            key[len(prefix) + 1 :]: _json(value) if decode else value
            for key, value in attrs.items()
            if key.startswith(prefix + ".")
        }
    )
    return result


def io_attribute(attrs, field, *, preserve_null_tool=False):
    """Name the actual IO source, sharing precedence with its value projection."""
    standard = f"gen_ai.{field}.messages"
    sources = _json(attrs.get("aivision.normalization.sources"))
    sources = sources if isinstance(sources, dict) else {}
    # Derived chat messages are a presentation projection; the original SDK
    # value still carries arbitrary structured payloads. Explicit OTel wins.
    if standard in attrs and standard not in sources:
        return standard
    tool_key = "gen_ai.tool.call.arguments" if field == "input" else "gen_ai.tool.call.result"
    return next(
        (key for key in (
            f"langfuse.observation.{field}",
            f"{field}.value",
            standard,
            tool_key,
            f"aivision.request.{field}",
        ) if attrs.get(key) is not None or (preserve_null_tool and key == tool_key and key in attrs)),
        None,
    )


def _io(attrs, field):
    return _json(attrs.get(io_attribute(attrs, field)))


def reported_observation_kinds(attrs, *, fallback_kind=None):
    """Return the resolved and SDK compatibility kinds before usage promotion."""
    compatibility_kind = _first(
        attrs,
        "langfuse.observation.type",
        "gen_ai.span.kind",
        "openinference.span.kind",
        default=fallback_kind,
    )
    operation = attrs.get("gen_ai.operation.name")
    sources = _json(attrs.get("aivision.normalization.sources"))
    explicit_operation = (
        operation
        if not isinstance(sources, dict) or "gen_ai.operation.name" not in sources
        else None
    )
    compatibility_kind = str(compatibility_kind).upper() if compatibility_kind else None
    resolved_kind = _OPERATIONS.get(explicit_operation) or (
        compatibility_kind or _OPERATIONS.get(operation, "SPAN")
    )
    return resolved_kind, compatibility_kind


def observation_source(span):
    """Resolve recorded attributes in the same order for projection and filtering."""
    payload = span.get("payload") or {}
    if isinstance(payload, str):
        payload = _json(payload)
    payload = payload if isinstance(payload, dict) else {}
    merged = {**payload, **span}
    attrs = dict(payload.get("attributes") or {})
    attrs.update(span.get("attributes") or {})
    attrs.update(
        {
            key[len("attributes.") :]: value
            for key, value in span.items()
            if key.startswith("attributes.")
        }
    )
    return merged, attrs


def span_resource(span):
    """Read the envelope used for Space and Agent authorization."""
    resource = span.get("resource") or {}
    resource = (
        dict(resource.get("attributes", resource)) if isinstance(resource, dict) else {}
    )
    resource.update(span.get("resource_attributes") or {})
    resource.update(
        {
            key[len("resource.attributes.") :]: value
            for key, value in span.items()
            if key.startswith("resource.attributes.")
        }
    )
    return resource


def project_observation(span, *, project_id, trace_id=None, prices=None, unverified_billing=False):
    merged, attrs = observation_source(span)
    resource = span_resource(merged)
    if span.get("payload"):
        # A nested payload can supply extra display metadata. It cannot
        # override either scope stamp when a flattened alias is present.
        stamps = span_resource(span)
        for key in ("aivision.space.id", "aivision.agent.id"):
            if key in stamps:
                resource[key] = stamps[key]
    start = _first(merged, "start_time_unix_nano", "startTime", "startTimeUnixNano")
    end = _first(merged, "end_time_unix_nano", "endTime", "endTimeUnixNano")
    start_ns, end_ns = timestamp_ns(start), timestamp_ns(end)
    if start_ns is None:
        raise ValueError("Observation start time is missing or invalid")
    identifier = _first(merged, "span_id", "spanId", "id")
    if not identifier:
        raise ValueError("Observation id is missing")
    parent = _first(merged, "parent_span_id", "parentSpanId", "parentObservationId")
    parent = None if not parent or set(str(parent)) == {"0"} else str(parent)
    kind, compatibility_kind = reported_observation_kinds(attrs)
    if kind == "LLM":
        kind = "GENERATION"
    elif kind == "CHAT":
        kind = "AGENT"
    model = _first(attrs, *_MODEL_FIELDS)
    native_decision = attrs.get("agentic.decision.type") in (
        "model_routing", "tool_approval",
    )
    if native_decision and not (isinstance(model, str) and model.strip()):
        model = next((
            attrs[key] for key in (*_MODEL_FIELDS, "agentic.decision.model")
            if isinstance(attrs.get(key), str) and attrs[key].strip()
        ), None)
    provider = _first(attrs, "gen_ai.provider.name", "gen_ai.system")
    # Older gateways did not infer a subscription for these operation-only
    # spans. A newly counted span's tokens do not establish its billing mode.
    require_billing_mode = (
        kind == "GENERATION"
        and attrs.get("gen_ai.operation.name") in _EXPLICIT_BILLING_OPERATIONS
        and compatibility_kind not in {"GENERATION", "EMBEDDING", "LLM"}
    )
    usage_context = {"model": model, "provider": provider, "prices": prices, "observed_at": iso_timestamp(start_ns)}
    usage = normalize_usage(attrs, **usage_context, require_billing_mode=require_billing_mode or unverified_billing)
    # Explicit model-backed decisions are calls, not generic parent rollups.
    # Reuse GENERATION so every usage consumer retains its dedup/ancestry rules.
    generic_decision = kind in {"SPAN", "DECISION"} or (
        require_billing_mode and compatibility_kind in {None, "SPAN", "DECISION"}
    )
    if (
        generic_decision
        and native_decision
        and isinstance(model, str) and model.strip()
        and any(usage[field] is not None for field in ("input", "output", "total"))
    ):
        kind = "GENERATION"
        if require_billing_mode:
            # This decision already qualified as a model call before the new
            # operation mapping. Preserve its established pricing behavior.
            usage = normalize_usage(attrs, **usage_context, require_billing_mode=unverified_billing)
    metadata = _metadata(attrs, "langfuse.observation.metadata")
    trace_metadata = _metadata(attrs, "langfuse.trace.metadata")
    level = str(attrs.get("langfuse.observation.level") or "DEFAULT").upper()
    if level not in {"DEBUG", "DEFAULT", "WARNING", "ERROR"}:
        level = "DEFAULT"
    status = merged.get("status") or {}
    if not isinstance(status, dict):
        status = {"code": status}
    status = dict(status)
    if "code" not in status and merged.get("status_code") is not None:
        status["code"] = merged["status_code"]
    if "message" not in status and merged.get("status_message") is not None:
        status["message"] = merged["status_message"]
    completion = _json(attrs.get("langfuse.observation.completion_start_time"))
    completion_ns = timestamp_ns(completion)
    result = {
        "id": str(identifier),
        "traceId": str(_first(merged, "trace_id", "traceId", default=trace_id) or ""),
        "projectId": str(project_id),
        "parentObservationId": parent,
        "type": kind,
        "name": merged.get("name"),
        "startTime": iso_timestamp(start_ns),
        "endTime": iso_timestamp(end_ns),
        "completionStartTime": iso_timestamp(completion_ns),
        "latency": (
            float(Decimal(end_ns - start_ns) / Decimal(1000000000))
            if end_ns is not None
            else None
        ),
        "timeToFirstToken": (
            float(Decimal(completion_ns - start_ns) / Decimal(1000000000))
            if completion_ns is not None
            else None
        ),
        "model": model,
        "provider": provider,
        "modelParameters": _json(attrs.get("langfuse.observation.model.parameters")),
        "input": _io(attrs, "input"),
        "output": _io(attrs, "output"),
        "metadata": metadata,
        "traceMetadata": trace_metadata,
        "version": attrs.get("langfuse.version"),
        "level": level,
        "statusMessage": attrs.get("langfuse.observation.status_message"),
        "otelStatus": status,
        "environment": _first(
            attrs,
            "langfuse.environment",
            "deployment.environment.name",
            "deployment.environment",
            default="default",
        ),
        "sessionId": _first(
            attrs,
            "gen_ai.conversation.id",
            "langfuse.session.id",
            "session.id",
            default=merged.get("session_id"),
        ),
        "userId": _first(attrs, "gen_ai.user.id", "langfuse.user.id", "user.id"),
        "tags": _tag_labels(attrs.get("langfuse.trace.tags")),
        "release": attrs.get("langfuse.release"),
        "promptName": attrs.get("langfuse.observation.prompt.name"),
        "promptVersion": _json(attrs.get("langfuse.observation.prompt.version")),
        "usage": usage,
        "attributes": attrs,
        "resourceAttributes": resource,
        "events": merged.get("events") or [],
        "links": merged.get("links") or [],
    }
    return result


def _loongsuite_model_wrapper(parent, child):
    if any(
        item["type"] != "GENERATION" or item.get("pricingEvidenceClipped")
        or item["resourceAttributes"].get("ant.agent.product") != "loongsuite"
        or not item["endTime"] or item["level"] == "ERROR"
        or item["otelStatus"].get("code") in (2, "ERROR", "STATUS_CODE_ERROR")
        for item in (parent, child)
    ):
        return False
    outer, inner = parent["attributes"], child["attributes"]
    model = outer.get("gen_ai.request.model")
    usage = child["usage"]
    if (
        not isinstance(model, str) or not model.strip() or model != inner.get("gen_ai.request.model")
        or inner.get("gen_ai.operation.name") != "chat"
        or not parent["startTime"] <= child["startTime"] < child["endTime"] <= parent["endTime"]
        or usage["input"] is None or usage["output"] is None
        or usage["total"] != usage["input"] + usage["output"]
        or "langfuse.observation.cost_details" in outer
        or (outer.get("gen_ai.response.id") and outer["gen_ai.response.id"] != inner.get("gen_ai.response.id"))
    ):
        return False
    scopes = outer.get(OTLP_SCOPE_NAME), inner.get(OTLP_SCOPE_NAME)
    if scopes == ("opentelemetry.util.genai.handler", "opentelemetry.instrumentation.openai_v2"):
        return (
            outer.get("gen_ai.operation.name") == "chat"
            and outer.get("gen_ai.span.kind") == "LLM"
            and parent["provider"] == child["provider"] == "openai"
            and not parent["usage"]["raw"]
        )
    if scopes == ("gcp.vertex.agent", "loongsuite.instrumentation.adk-go"):
        return (
            outer.get("gen_ai.operation.name") == "generate_content"
            and inner.get("gen_ai.system") == "google_adk"
            and all(parent["usage"][field] == usage[field] for field in FIELDS)
        )
    return False


def project_trace(detail, *, project_id, prices=None, unverified_billing_ids=frozenset()):
    prices = indexed_model_prices(prices)
    trace_id = str(_first(detail, "traceId", "trace_id", "id") or "")
    observations = [
        project_observation(
            item, project_id=project_id, trace_id=trace_id, prices=prices,
            unverified_billing=item.get("span_id") in unverified_billing_ids,
        )
        for item in detail.get("spans", [])
    ]
    if detail.get("view") == "outline":
        for span, item in zip(detail["spans"], observations):
            # Older outlines can silently omit payload-only usage, kind and
            # provenance, even when a revision identifies the exact source row.
            if span.get("outline_pricing_evidence") != "complete":
                item["pricingEvidenceClipped"] = True
                item["usage"] = normalize_usage({})
    unique = {item["id"]: item for item in observations}
    observations = sorted(
        unique.values(), key=lambda item: (item["startTime"], item["id"])
    )
    if not observations:
        raise ValueError("Trace has no observations")
    if any(item["traceId"] != trace_id for item in observations):
        raise ValueError("Observation belongs to another trace")
    if any(item["resourceAttributes"].get("ant.agent.product") == "loongsuite" for item in observations):
        child_counts = Counter(item["parentObservationId"] for item in observations)
        for child in observations:
            parent = unique.get(child["parentObservationId"])
            if parent and child_counts[parent["id"]] == 1 and _loongsuite_model_wrapper(parent, child):
                parent["type"] = "SPAN"
    roots = [item for item in observations if not item["parentObservationId"]]
    explicit = [
        item
        for item in observations
        if item["attributes"].get("langfuse.internal.is_app_root")
        in (True, "true", "1")
        or item["attributes"].get("langfuse.internal.as_root") in (True, "true", "1")
    ]
    orphaned = [
        item
        for item in observations
        if item["parentObservationId"] and item["parentObservationId"] not in unique
    ]
    candidates = explicit or roots or orphaned or observations
    root = candidates[0]
    reason = (
        "explicit"
        if explicit
        else "root" if roots else "missing_parent" if orphaned else "cycle"
    )
    if len(candidates) > 1:
        reason = "multiple_" + reason
    # Use the Labs recognition rules to include successful reads and remove
    # stale tags from collector reports that only point to a failed read.
    skill_tags, stale_skill_tags = trace_skill_tag_changes(detail.get("spans") or [])
    if skill_tags or stale_skill_tags:
        for observation in observations:
            attrs = observation["attributes"]
            existing = attrs.get("langfuse.trace.tags")
            if existing is None and (observation["id"] != root["id"] or not skill_tags):
                continue
            retained = [tag for tag in observation["tags"] if tag not in stale_skill_tags]
            attrs["langfuse.trace.tags"] = list(dict.fromkeys([*retained, *skill_tags]))
            # The observation-level tags field was snapshotted during
            # projection; keep it identical to the merged attributes value.
            observation["tags"] = attrs["langfuse.trace.tags"]
    start = min(item["startTime"] for item in observations)
    ends = [item["endTime"] for item in observations if item["endTime"] is not None]
    end = max(ends) if ends else None
    session_ids = list(
        dict.fromkeys(item["sessionId"] for item in observations if item["sessionId"])
    )
    # SDK trace updates live on the observation receiving the update, not
    # necessarily the selected root. Actual update timestamps are unavailable;
    # use completion (or start), start, then span ID as a stable ordering proxy.
    # Resolve each scalar independently and merge metadata keys in that order.
    trace_values = {}
    trace_metadata = {}
    has_trace_metadata = False
    for observation in sorted(observations, key=lambda item: (
        item["endTime"] or item["startTime"], item["startTime"], item["id"],
    )):
        update = observation["attributes"]
        for field, keys in {
            "name": ("langfuse.trace.name",),
            "input": ("langfuse.trace.input",),
            "output": ("langfuse.trace.output",),
            "userId": ("gen_ai.user.id", "langfuse.user.id", "user.id"),
            "tags": ("langfuse.trace.tags",),
        }.items():
            for key in keys:
                if key in update:
                    trace_values[field] = _json(update[key]) if field in {"input", "output"} else update[key]
                    break
        if any(key == "langfuse.trace.metadata" or key.startswith("langfuse.trace.metadata.") for key in update):
            has_trace_metadata = True
            trace_metadata.update(observation["traceMetadata"])
    trace = {
        "id": trace_id,
        "projectId": str(project_id),
        "timestamp": start,
        "name": trace_values.get("name", root["name"]),
        "input": trace_values.get("input", root["input"]),
        "output": trace_values.get("output", root["output"]),
        "sessionId": root["sessionId"]
        or (session_ids[0] if len(session_ids) == 1 else None),
        "userId": trace_values.get("userId", root["userId"]),
        "metadata": trace_metadata if has_trace_metadata else root["metadata"],
        "tags": _tag_labels(trace_values.get("tags", root["tags"])),
        "release": root["release"],
        "version": root["version"],
        "environment": root["environment"],
        "public": False,
        "observations": observations,
        "scores": [],
        "latency": (
            float(
                Decimal(timestamp_ns(end) - timestamp_ns(start)) / Decimal(1000000000)
            )
            if end
            else None
        ),
        "usage": aggregate_usage(observations, prices=prices),
        "rootObservationId": root["id"],
        "rootSelectionReason": reason,
        "missingParentIds": sorted({item["parentObservationId"] for item in orphaned}),
        "sessionIds": session_ids,
    }
    from .hermes import turn_io

    turn_io(trace)
    return trace


_PILOT_REASONING_PARTS = {"reasoning", "thinking", "internal_reasoning", "reasoning_content"}
PILOT_CANCELLED_FINISH_REASONS = {"cancelled", "canceled", "aborted"}
PILOT_NON_FINAL_FINISH_REASONS = {
    "tool_calls",
    "tool_call",
    "function_call",
    "tool_use",
    *PILOT_CANCELLED_FINISH_REASONS,
}
_CANCEL_EXCEPTION_TYPES = {
    "cancellederror", "cancelederror",
    "cancellationexception", "operationcanceledexception", "taskcanceledexception",
    "aborterror", "messageabortederror",
}
_CANCEL_ERROR_TYPES = _CANCEL_EXCEPTION_TYPES | {"cancelled", "canceled", "aborted"}
_LEGACY_CANCEL_MESSAGES = {
    "cancelled", "cancelled by user",
    "request cancelled", "request cancelled by user", "request was cancelled",
    "operation cancelled", "operation cancelled by user", "operation was cancelled",
    "turn cancelled", "turn cancelled by user", "turn aborted or cancelled",
}


def pilot_terminal_finish_reason(messages):
    if isinstance(messages, str):
        try:
            messages = json.loads(messages)
        except (ValueError, RecursionError):
            return None
    if isinstance(messages, list) and messages and isinstance(messages[-1], dict):
        finish = messages[-1].get("finish_reason")
        if isinstance(finish, str) and finish.strip():
            return finish.strip().casefold()
    return None


def _normalized_kind(value):
    return value.strip().lower() if isinstance(value, str) else ""


def _is_langfuse_generation_observation(attrs):
    """Match generation/LLM eligibility used by Langfuse message normalization."""
    obs_type = _normalized_kind(attrs.get("langfuse.observation.type"))
    oi_type = _normalized_kind(attrs.get("openinference.span.kind"))
    normalized_type = obs_type or oi_type
    if normalized_type == "embedding":
        return False
    if normalized_type == "generation" or oi_type == "llm":
        return True
    if not normalized_type:
        return _normalized_kind(attrs.get("gen_ai.span.kind")) == "llm"
    return False


def _langfuse_output_finish_reason(attrs):
    if not _is_langfuse_generation_observation(attrs):
        return None
    raw = attrs.get("langfuse.observation.output")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (ValueError, RecursionError):
            return None
    else:
        parsed = raw
    messages = parsed.get("messages") if isinstance(parsed, dict) else parsed
    if (
        isinstance(messages, list)
        and messages
        and all(
            isinstance(item, dict)
            and isinstance(item.get("role"), str)
            and bool(item["role"].strip())
            for item in messages
        )
    ):
        return pilot_terminal_finish_reason(messages)
    return None


def _observation_output_finish_reason(observation):
    attrs = observation["attributes"]
    sources = _json(attrs.get("aivision.normalization.sources"))
    sources = sources if isinstance(sources, dict) else {}
    standard = "gen_ai.output.messages"
    if standard in attrs and standard not in sources:
        return pilot_terminal_finish_reason(attrs.get(standard))
    if standard in attrs and not (
        sources.get(standard) == "langfuse.observation.output"
        and "langfuse.observation.output" in attrs
    ):
        finish_reason = pilot_terminal_finish_reason(attrs.get(standard))
        if finish_reason is not None:
            return finish_reason
    return _langfuse_output_finish_reason(attrs)


def _value_state(value):
    return "unknown" if value is None else "empty" if value in ("", [], {}) else "available"


def trace_output_state(value, observation):
    if observation is None:
        return _value_state(value)

    finish_reason = _observation_output_finish_reason(observation)
    if finish_reason in PILOT_CANCELLED_FINISH_REASONS:
        return "cancelled"
    if finish_reason in PILOT_NON_FINAL_FINISH_REASONS:
        return "unknown"

    status = observation["otelStatus"]
    if value is None and str(status.get("code", "")).strip().upper() not in {"1", "OK", "STATUS_CODE_OK"}:
        error_type = observation["attributes"].get("error.type")
        if isinstance(error_type, str) and error_type.strip():
            # OTel error.type may contain a qualified exception name.
            cancelled = error_type.strip().rsplit(".", 1)[-1].casefold() in _CANCEL_ERROR_TYPES
        else:
            # Relay can report just the class, and Langfuse streaming can append
            # its message. Check the exact leading class without reading the message as evidence.
            message = str(status.get("message", "")).strip().casefold()
            exception, separator, detail = message.partition(":")
            legacy_message = " ".join(message.rstrip(".").split())
            cancelled = (
                (bool(separator) and exception in _CANCEL_EXCEPTION_TYPES and (not detail or detail.startswith(" ")))
                or legacy_message in _CANCEL_ERROR_TYPES
                or legacy_message.replace("canceled", "cancelled") in _LEGACY_CANCEL_MESSAGES
            )
        if cancelled:
            return "cancelled"

    return "unfinished" if not observation["endTime"] else _value_state(value)


def _pilot_text_parts(parts):
    texts = []
    for part in parts:
        if not isinstance(part, dict):
            return None
        kind = part.get("type")
        if kind in ("text", "output_text"):
            text = (
                part.get("content")
                if isinstance(part.get("content"), str)
                else part.get("text")
            )
            if not isinstance(text, str):
                return None
            texts.append(text)
        elif kind in _PILOT_REASONING_PARTS:
            continue
        else:
            return None
    return "\n".join(texts) if texts else None


def pilot_terminal_text(messages, role):
    """Return only the terminal visible text of a Pilot turn envelope.

    Reasoning and thinking parts are internal and never surface as the final
    answer. Tool requests, refusals and cancelled or unfinished turns stay
    unavailable instead of promoting intermediate text or tool JSON.
    """
    if isinstance(messages, str):
        try:
            messages = json.loads(messages)
        except (ValueError, RecursionError):
            return None
    if not isinstance(messages, list) or not messages:
        return None
    message = messages[-1]
    if not isinstance(message, dict) or message.get("role") != role:
        return None
    if role == "assistant":
        if (
            message.get("tool_calls")
            or message.get("tool_call")
            or message.get("function_call")
            or pilot_terminal_finish_reason(messages) in PILOT_NON_FINAL_FINISH_REASONS
        ):
            return None
        parts = message.get("parts")
        if not isinstance(parts, list) or not parts:
            content = message.get("content")
            if isinstance(content, str):
                return content if content else None
            if not isinstance(content, list):
                return None
            parts = content
        return _pilot_text_parts(parts)
    parts = message.get("parts")
    if not isinstance(parts, list) or not parts:
        content = message.get("content")
        if isinstance(content, str):
            return content
        if not isinstance(content, list):
            return None
        parts = content
    texts = []
    for part in parts:
        if not isinstance(part, dict) or part.get("type") != "text":
            return None
        text = (
            part.get("content")
            if isinstance(part.get("content"), str)
            else part.get("text")
        )
        if not isinstance(text, str):
            return None
        texts.append(text)
    return "\n".join(texts)


def _pilot_direct_agents(observations, root):
    agents = []
    for item in observations:
        if item.get("parentObservationId") != root["id"]:
            continue
        attrs = item.get("attributes") or {}
        if str(attrs.get("agentic.tool.type") or "").strip().lower() == "subagent":
            continue
        if any(str(key).startswith("agentic.subagent.") for key in attrs):
            continue
        kind = str(attrs.get("gen_ai.span.kind") or item.get("type") or "").upper()
        operation = attrs.get("gen_ai.operation.name")
        name = item.get("name") if isinstance(item.get("name"), str) else ""
        if kind in ("AGENT", "CHAIN") or operation == "invoke_agent" or name.startswith("invoke_agent "):
            agents.append(item)
    return agents


def _pilot_has_envelope(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return False
    if isinstance(value, list):
        return any(
            isinstance(item, dict)
            and any(key in item for key in ("role", "parts", "content", "messages"))
            for item in value
        )
    if isinstance(value, dict):
        return any(key in value for key in ("role", "parts", "content", "messages"))
    return False


def _pilot_turn_io(trace):
    """Project the turn envelope Pilot records on the entry and direct agent span.

    The envelope shape (`role` plus text `parts`) comes from Pilot's shared OTel
    util, so it is keyed on the Pilot namespace and entry span, never on an
    agent product name.
    """
    observations = trace["observations"]
    root = next(item for item in observations if item["id"] == trace["rootObservationId"])
    resource = root["resourceAttributes"]
    if (
        root["name"] != "enter_ai_application_system"
        or resource.get("service.namespace") != "loongsuite-pilot"
    ):
        return

    # Pilot repeats the turn envelope on the root and the direct agent.
    # Model inputs carry entire histories, including tool and developer messages.
    # Only the recorded turn envelopes are suitable for the trace summary.
    agents = _pilot_direct_agents(observations, root)
    for field, role in (("input", "user"), ("output", "assistant")):
        if any(f"langfuse.trace.{field}" in item["attributes"] for item in observations):
            continue
        source = root
        text = pilot_terminal_text(root[field], role)
        if text is None and _pilot_has_envelope(root[field]):
            # A recorded ENTRY envelope is authoritative even when it contains
            # only an intermediate, cancelled or reasoning message.
            trace[field] = None
            trace.setdefault("ioSources", {})[field] = None
            continue
        if text is None and field == "output" and trace_output_state(None, root) == "cancelled":
            # A cancelled ENTRY must not promote a child agent's answer.
            trace["output"] = None
            trace.setdefault("ioSources", {})["output"] = None
            continue
        if text is None and len(agents) == 1:
            source = agents[0]
            text = pilot_terminal_text(source[field], role)
        if text is not None:
            trace[field] = text
            trace.setdefault("ioSources", {})[field] = {
                "spanId": source["id"], "rule": f"pilot_{role}_message",
            }
        elif field == "output" and _pilot_has_envelope(source["output"]):
            trace["output"] = None
            trace.setdefault("ioSources", {})["output"] = None


def project_native_trace(detail, *, project_id, prices=None, include_unanswered_input=False,
                         unverified_billing_ids=frozenset()):
    """Add native summaries without changing the public Langfuse v1 facade.

    Environment belongs to the selected root. Children resolve their own
    environment and never supply a trace fallback. Keep raw aliases intact so
    observation predicates and provenance remain inspectable.
    """
    trace = project_trace(detail, project_id=project_id, prices=prices, unverified_billing_ids=unverified_billing_ids)
    _pilot_turn_io(trace)
    from .primary_agent_io import apply_primary_agent_io

    apply_primary_agent_io(trace, detail, include_unanswered_input=include_unanswered_input)
    unknown_environments = {
        span.get("span_id") for span in detail.get("spans", [])
        if span.get("outline_environment_evidence") != "complete"
    } if detail.get("view") == "outline" else set()
    source_revisions = {
        span.get("span_id"): revision for span in detail.get("spans", [])
        if isinstance(revision := span.get("source_row_revision"), str) and revision.strip()
    }
    for observation in trace["observations"]:
        if revision := source_revisions.get(observation["id"]):
            observation["_sourceRowRevision"] = revision
        if observation["id"] in unknown_environments:
            observation.update(environment=None, environmentSource=None)
            continue
        environment, source = "default", None
        for prefix, values, keys in (
            ("attributes.", observation["attributes"], (
                "langfuse.environment", "deployment.environment.name", "deployment.environment",
            )),
            ("resource.attributes.", observation["resourceAttributes"], (
                "ant.agent.env", "deployment.environment.name", "deployment.environment",
            )),
        ):
            for key in keys:
                value = values.get(key)
                if isinstance(value, str) and value.strip():
                    environment, source = value, prefix + key
                    break
            if source is not None:
                break
        observation.update(environment=environment, environmentSource=source)
    root = next(item for item in trace["observations"] if item["id"] == trace["rootObservationId"])
    clipped = trace["usage"]["unknownReason"] == "outline_pricing_evidence_clipped"
    trace.update(
        environment=root["environment"], environmentSource=root["environmentSource"],
        reportedUsage=None if clipped else reported_usage(trace["observations"]),
        coverage=None if clipped else usage_coverage(trace["observations"]),
        costCoverage=trace["usage"]["costCoverage"],
    )
    return trace
