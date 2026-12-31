"""Parse documented SDK message shapes without inventing missing semantics."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from agentlens.service.datasource.projection.models import (
    ContextEvidence,
    MessageEvidence,
    SourceReference,
    TextEvidence,
)

INPUT_KEYS = (
    "attributes.langfuse.observation.input",
    "attributes.gen_ai.input.messages",
    "attributes.input.value",
)
OUTPUT_KEYS = (
    "attributes.langfuse.observation.output",
    "attributes.gen_ai.output.messages",
    "attributes.output.value",
)
_ROLES = {"human": "user", "ai": "assistant", "function": "tool"}
_SDK_ENVELOPE_TYPES = frozenset(
    {"human", "ai", "system", "tool", "function", "user", "assistant", "constructor"}
)


def _normalized_kind(value: Any) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def is_langfuse_generation_observation(data: Mapping[str, Any], *, prefix: str = "") -> bool:
    """Match generation/LLM eligibility for on-demand Langfuse message synthesis."""
    obs_type = _normalized_kind(data.get(f"{prefix}langfuse.observation.type"))
    oi_type = _normalized_kind(data.get(f"{prefix}openinference.span.kind"))
    normalized_type = obs_type or oi_type
    if normalized_type == "embedding":
        return False
    if normalized_type == "generation" or oi_type == "llm":
        return True
    if not normalized_type:
        return _normalized_kind(data.get(f"{prefix}gen_ai.span.kind")) == "llm"
    return False


def _is_sdk_message_envelope(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    item_type = item.get("type")
    if isinstance(item_type, str) and item_type in _SDK_ENVELOPE_TYPES:
        return True
    data = item.get("data")
    return isinstance(data, dict) and any(
        key in data for key in ("content", "parts", "role", "type")
    )


def _normalize_role_items(
    items: list[dict[str, Any]], *, default_role: str
) -> list[dict[str, Any]]:
    normalized = [dict(item) for item in items]
    if default_role == "assistant":
        for item in normalized:
            if item.get("role") == "user":
                item["role"] = "assistant"
    return normalized


def normalize_langfuse_messages(
    value: Any, *, default_role: str = "user", preserve_sdk_envelopes: bool = False
) -> list[dict[str, Any]] | None:
    """Normalize a Langfuse observation I/O value into a gen_ai message list on demand.

    Matches the message shapes previously materialized at ingest time:
      - JSON or Python list of message dicts containing ``role``
      - Dict containing a non-empty ``messages`` list of role dicts
      - Plain or JSON-encoded string (including JSON-encoded empty ``""``) wrapped as
        a single ``default_role`` message, while raw ``None`` / ``""`` returns None
      - Non-empty list of non-message items wrapped as a single ``default_role`` message
    Arbitrary dicts (e.g. tool argument objects or state blobs) and JSON scalars return None.
    """
    if value in (None, ""):
        return None
    parsed = value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            parsed = value

    if isinstance(parsed, list):
        if not parsed:
            return None
        if all(isinstance(item, dict) and item.get("role") for item in parsed):
            return _normalize_role_items(parsed, default_role=default_role)
        if preserve_sdk_envelopes and any(_is_sdk_message_envelope(item) for item in parsed):
            return None
        return [{"role": default_role, "content": parsed}]

    if isinstance(parsed, dict):
        nested = parsed.get("messages")
        if (
            isinstance(nested, list)
            and nested
            and all(isinstance(item, dict) and item.get("role") for item in nested)
        ):
            return _normalize_role_items(nested, default_role=default_role)
        return None

    if isinstance(parsed, str):
        return [{"role": default_role, "content": parsed}]
    return None


def with_langfuse_message_aliases(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return a non-mutating copy of spans with gen_ai message aliases for Langfuse generations."""
    changed = False
    compat_spans: list[dict[str, Any]] = []
    for span in spans:
        if not isinstance(span, dict):
            compat_spans.append(span)
            continue
        new_span: dict[str, Any] | None = None

        nested_attrs = span.get("attributes")
        if isinstance(nested_attrs, dict) and is_langfuse_generation_observation(
            nested_attrs, prefix=""
        ):
            new_attrs: dict[str, Any] | None = None
            for direction, default_role in (("input", "user"), ("output", "assistant")):
                target = f"gen_ai.{direction}.messages"
                source_key = f"langfuse.observation.{direction}"
                if (
                    (target not in nested_attrs or nested_attrs[target] is None)
                    and source_key in nested_attrs
                    and nested_attrs[source_key] not in (None, "")
                ):
                    normalized = normalize_langfuse_messages(
                        nested_attrs[source_key], default_role=default_role
                    )
                    if normalized is not None:
                        if new_attrs is None:
                            new_attrs = dict(nested_attrs)
                        new_attrs[target] = json.dumps(normalized, ensure_ascii=False)
            if new_attrs is not None:
                new_span = {**span, "attributes": new_attrs}

        if is_langfuse_generation_observation(span, prefix="attributes."):
            for direction, default_role in (("input", "user"), ("output", "assistant")):
                target = f"attributes.gen_ai.{direction}.messages"
                source_key = f"attributes.langfuse.observation.{direction}"
                if (
                    (target not in span or span[target] is None)
                    and source_key in span
                    and span[source_key] not in (None, "")
                ):
                    normalized = normalize_langfuse_messages(
                        span[source_key], default_role=default_role
                    )
                    if normalized is not None:
                        if new_span is None:
                            new_span = dict(span)
                        new_span[target] = json.dumps(normalized, ensure_ascii=False)

        if new_span is not None:
            changed = True
            compat_spans.append(new_span)
        else:
            compat_spans.append(span)

    return compat_spans if changed else spans


def decode(value: Any) -> Any:
    """Decode an explicitly selected SDK metadata/container, never a body field."""
    if not isinstance(value, str):
        return value
    if not value.strip():
        return None
    if value == "[REDACTED]":
        return value
    try:
        return json.loads(value)
    except ValueError as exc:
        if value.lstrip().startswith(("{", "[", '"')):
            raise ValueError("invalid serialized message input/output") from exc
        return value


def source(row: dict, trace_id: str, path: str, call_id: str | None = None) -> SourceReference:
    # Ingest normalization may add a gen_ai alias; report its recorded original
    # field rather than falsely attributing that alias to the SDK.
    aliases = decode(row.get("attributes.aivision.normalization.sources"))
    if isinstance(aliases, dict):
        for key, original in aliases.items():
            alias = f"attributes.{key}"
            if isinstance(original, str) and (
                path == alias or path.startswith((alias + "[", alias + "."))
            ):
                path = f"attributes.{original}" + path[len(alias) :]
                break
    return SourceReference(trace_id, str(row.get("span_id") or "") or None, path, call_id)


def select_field(row: dict, keys: tuple[str, ...]) -> tuple[Any, str | None]:
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key], key
    return None, None


def decode_message_container(value: Any, *, declared_sdk_container: bool = False) -> Any:
    """Decode SDK message envelopes while keeping legacy literal bodies exact.

    A role/message envelope identifies the structured protocol. Application body
    fields never pass through this function; their JSON-looking text is literal.
    """
    if not isinstance(value, str):
        return value
    try:
        parsed = json.loads(value)
    except ValueError as exc:
        declared = re.match(
            r'\s*(?:\[\s*\{|\{\s*"(?:messages|role|type|data|kwargs|__nv_pydantic__)"\s*:)', value
        )
        if declared:
            raise ValueError("invalid serialized message input/output") from exc
        return value
    envelope_keys = {"role", "messages", "parts", "data", "kwargs", "__nv_pydantic__"}

    def envelope(item):
        return isinstance(item, dict) and (
            bool(envelope_keys.intersection(item))
            or (
                isinstance(item.get("type"), str)
                and item["type"]
                in {"user", "human", "assistant", "ai", "system", "tool", "function", "constructor"}
            )
        )

    if (
        (declared_sdk_container and isinstance(parsed, (dict, list)))
        or envelope(parsed)
        or (isinstance(parsed, list) and (not parsed or any(envelope(item) for item in parsed)))
    ):
        return parsed
    return value


def message_field(row: dict, keys: tuple[str, ...]) -> tuple[Any, str | None]:
    value, key = select_field(row, keys)
    original = source(row, "", key).field_path if key else ""
    return decode_message_container(
        value, declared_sdk_container=original.startswith("attributes.langfuse.")
    ), key


def text_parts(
    value: Any, row: dict, trace_id: str, path: str, call_id: str | None = None
) -> TextEvidence | None:
    if isinstance(value, str):
        return (
            TextEvidence(value, [source(row, trace_id, path, call_id)]) if value.strip() else None
        )
    if not isinstance(value, list):
        return None
    parts, refs = [], []
    for index, block in enumerate(value):
        if isinstance(block, str):
            text, location = block, f"{path}[{index}]"
        elif isinstance(block, dict) and block.get("type") in (
            None,
            "text",
            "input_text",
            "output_text",
        ):
            key = "text" if "text" in block else "content"
            text, location = block.get(key), f"{path}[{index}].{key}"
        else:
            continue
        if isinstance(text, str) and text.strip():
            parts.append(text)
            refs.append(source(row, trace_id, location, call_id))
    return TextEvidence("\n".join(parts), refs) if parts else None


def messages(value: Any, row: dict, trace_id: str, path: str) -> list[MessageEvidence]:
    """Langfuse, LangChain data/constructor and Relay parts/pydantic envelopes."""
    if isinstance(value, dict) and isinstance(value.get("messages"), list):
        return messages(value["messages"], row, trace_id, path + ".messages")
    if isinstance(value, list):
        result = []
        for index, item in enumerate(value):
            result.extend(messages(item, row, trace_id, f"{path}[{index}]"))
        return result
    if not isinstance(value, dict):
        return []
    raw_role = value.get("role", value.get("type"))
    role = _ROLES.get(raw_role, raw_role) if isinstance(raw_role, str) else None
    roles = {"user", "assistant", "system", "tool"}

    def nested_messages(key, inherited_role):
        nested = value[key]
        raw_nested_role = nested.get("role", nested.get("type"))
        nested_role = (
            _ROLES.get(raw_nested_role, raw_nested_role)
            if isinstance(raw_nested_role, str)
            else None
        )
        if inherited_role in roles and nested_role not in roles:
            # The role belongs to the SDK envelope, not to its body kwargs/data.
            nested = {**nested, "role": inherited_role}
        return messages(nested, row, trace_id, path + "." + key)

    if isinstance(value.get("data"), dict):
        return nested_messages("data", role)
    if value.get("type") == "constructor" and isinstance(value.get("kwargs"), dict):
        identifier = value.get("id")
        class_name = identifier[-1] if isinstance(identifier, list) and identifier else None
        constructor_roles = {
            "HumanMessage": "user",
            "AIMessage": "assistant",
            "SystemMessage": "system",
            "ToolMessage": "tool",
            "FunctionMessage": "tool",
        }
        return nested_messages("kwargs", constructor_roles.get(class_name))
    if role not in {"user", "assistant", "system", "tool"}:
        return []
    call_id = value.get("tool_call_id")
    call_id = str(call_id) if call_id not in (None, "") else None
    if isinstance(value.get("parts"), list):
        responses = [
            (i, p)
            for i, p in enumerate(value["parts"])
            if isinstance(p, dict) and p.get("type") == "tool_call_response"
        ]
        if len(responses) == 1:
            index, response = responses[0]
            call_id = str(response.get("id") or "") or None
            body = response.get("response")
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False, allow_nan=False)
            evidence = text_parts(body, row, trace_id, f"{path}.parts[{index}].response", call_id)
        else:
            evidence = text_parts(value["parts"], row, trace_id, path + ".parts", call_id)
    else:
        content = value.get("content")
        # Bound function schemas masquerading as tool messages are not ToolMessages.
        if (
            role == "tool"
            and not call_id
            and isinstance(content, dict)
            and content.get("type") == "function"
        ):
            return []
        evidence = text_parts(content, row, trace_id, path + ".content", call_id)
    # Keep role identity even when the latest message has only images/reasoning/
    # tool calls. Filtering here would promote an earlier message to current.
    if evidence:
        return [MessageEvidence(evidence.content, evidence.sources, role)]
    body_path = path + (".parts" if "parts" in value else ".content" if "content" in value else "")
    return [MessageEvidence(None, [source(row, trace_id, body_path, call_id)], role)]


def field_messages(row: dict, trace_id: str, keys: tuple[str, ...]) -> list[MessageEvidence]:
    value, key = message_field(row, keys)
    return messages(value, row, trace_id, key) if key else []


def current_message(items: list[MessageEvidence], role: str) -> MessageEvidence | None:
    """Latest observed role boundary, including messages without visible text."""
    return next((item for item in reversed(items) if item.role == role), None)


def supplied_context(row: dict, trace_id: str, tool_rows: list[dict]) -> list[ContextEvidence]:
    result = []
    for message in field_messages(row, trace_id, INPUT_KEYS):
        if message.role not in {"tool", "system"} or not message.content:
            continue
        producer = None
        call_id = message.sources[0].call_id
        if call_id:
            matches = [
                tool
                for tool in tool_rows
                if str(tool.get("attributes.gen_ai.tool.call.id") or "") == call_id
            ]
            if len(matches) == 1:
                tool = matches[0]
                # Identity plus observed ordering is required for producer attribution.
                from agentlens.service.datasource.projection.projectors.coding.adapter import (
                    _parse_ts,
                )

                ended, started = (
                    _parse_ts(tool.get("end_time_unix_nano")),
                    _parse_ts(row.get("start_time_unix_nano")),
                )
                try:
                    precedes = int(tool.get("end_time_unix_nano")) <= int(
                        row.get("start_time_unix_nano")
                    )
                except (TypeError, ValueError):
                    precedes = ended is not None and started is not None and ended <= started
                if precedes:
                    output, field = select_field(
                        tool,
                        (
                            "attributes.gen_ai.tool.call.result",
                            "attributes.langfuse.observation.output",
                        ),
                    )
                    output_text = (
                        output
                        if isinstance(output, str)
                        else json.dumps(output, ensure_ascii=False, allow_nan=False)
                    )
                    if field and output_text == message.content:
                        producer = source(tool, trace_id, field, call_id)
        result.append(
            ContextEvidence(
                message.content,
                message.sources,
                "instruction" if message.role == "system" else "tool_result",
                producer,
            )
        )
    return result
