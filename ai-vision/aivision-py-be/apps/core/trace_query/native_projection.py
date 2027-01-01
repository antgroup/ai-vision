"""Request-local canonical reuse and bounded, display-only IO previews.

The cache is a Python attribute, never a wire field or cross-request cache.
Only the verified-detail reader creates it; arbitrary telemetry cannot inject it.
"""
import json
import math
import re

from .semantics.observations import project_native_trace
from .semantics.usage import model_prices_fingerprint

PREVIEW_VERSION = "native-trace-preview-v2"
PREVIEW_CHARS = 1024


class ProjectedNativeDetail(dict):
    def __init__(self, detail, canonical, *, project_id, prices):
        super().__init__(detail)
        self.canonical = canonical
        self.project_id = str(project_id)
        self.prices_fingerprint = model_prices_fingerprint(prices)


def canonical_trace(detail, *, project_id, prices=None):
    if (isinstance(detail, ProjectedNativeDetail) and detail.project_id == str(project_id)
            and detail.prices_fingerprint == model_prices_fingerprint(prices)):
        return detail.canonical
    return project_native_trace(detail, project_id=project_id, prices=prices)


def user_id_text(value):
    """Use the same scalar identity for detail, filters and session grouping."""
    if isinstance(value, str):
        return value
    if isinstance(value, (bool, int)) or isinstance(value, float) and math.isfinite(value):
        # Encode numbers before the browser parses JSON and rounds large IDs.
        return json.dumps(value)
    return None


def io_text(value):
    return value if value is None or isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _internal_message(item):
    # Preserve the visibility boundary before flattening a message to bare
    # text. A consumer of a stored preview cannot recover its role or type.
    role = str(item.get("role") or "").strip().casefold()
    kind = str(item.get("type") or "").strip().casefold()
    return role not in ("", "user", "assistant", "human", "model", "ai", "tool") or kind not in (
        "", "message", "text", "input_text", "output_text", "human", "ai", "tool",
    )


def _content_text(content):
    if isinstance(content, str):
        return content if content else None
    if not isinstance(content, list) or not content:
        return None
    parts, unknown, media, internal = [], [], False, False
    for part in content:
        if isinstance(part, str):
            parts.append(part)
        elif (isinstance(part, dict) and isinstance(part.get("type"), (str, type(None)))
              and _internal_message(part)
              and ("text" in part or "content" in part or "parts" in part)):
            internal = True
        elif (isinstance(part, dict) and part.get("type") in (None, "text", "input_text", "output_text")
              and (isinstance(part.get("text"), str) or isinstance(part.get("content"), str))):
            parts.append(part["text"] if isinstance(part.get("text"), str) else part["content"])
        elif isinstance(part, dict) and isinstance(part.get("type"), str) and (
            part.get("type") in {"aivision_attachment", "aivision_media_error"}
            or (part.get("type") in {"image", "image_url", "input_image", "audio", "audio_url", "input_audio",
                                     "video", "video_url", "file", "document", "input_file", "media", "base64"}
                and (isinstance(part.get("source"), dict) or any(
                    isinstance(part.get(key), (str, dict)) for key in
                    ("data", "blob", "url", "file_url", "file_data", "file_id", "file", "image_url", "audio_url", "video_url", "input_audio"))))
        ):
            media = True
        else:
            unknown.append(part)
    if parts:
        return "\n".join(parts)
    if internal:
        return "[REDACTED]"
    if unknown:
        # Keep tool/structured fallback information without reintroducing media.
        return json.dumps(unknown, ensure_ascii=False) if media else None
    return ""


def _message_text(message):
    if not isinstance(message, dict):
        return None
    if _internal_message(message):
        return "[REDACTED]"
    content_text = _content_text(message.get("content")) if "content" in message else None
    if content_text not in (None, ""):
        return content_text
    if message.get("parts") not in (None, "", []):
        parts_text = _content_text(message.get("parts"))
        if parts_text is not None:
            content_text = parts_text
    if content_text == "" and any(key in message for key in ("tool_calls", "function_call", "refusal")):
        return None
    return content_text


def _select_message(raw):
    """Return the display text and the selected source before roles or media are lost."""
    try:
        value = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return raw, None
    if isinstance(value, list) and value:
        last = value[-1]
        text = _message_text(last)
        # A list of media/text blocks is one body. A conversation contributes
        # only its terminal message, even if that message has no visible text.
        selected = last if any(isinstance(item, dict) and "role" in item for item in value) else value
        return text if text is not None else raw, selected
    if isinstance(value, dict):
        text = _message_text(value)
        if text is not None:
            return text, value
        if isinstance(value.get("args"), list):
            flat = [item for arg in value["args"] for item in (arg if isinstance(arg, list) else [arg])]
            visible = [arg for arg in flat if not isinstance(arg, dict) or not _internal_message(arg)]
            parts = [arg if isinstance(arg, str) else arg.get("content", "") if isinstance(arg, dict) else "" for arg in visible]
            parts = [part for part in parts if isinstance(part, str) and part]
            if parts:
                return " › ".join(parts), value
            if len(visible) < len(flat):
                return "[REDACTED]", value
        messages = value.get("messages")
        if isinstance(messages, list) and messages:
            last = messages[-1]
            text = _message_text(last)
            # Keep wrapper-level direction and attachments, not its history.
            return text if text is not None else raw, [value, last]
    return raw, value


def message_content(raw):
    """Unbounded counterpart of the list's extractMessageContent."""
    return _select_message(raw)[0]


_CODEX_AGENTS_INSTRUCTIONS = re.compile(
    r'^\s*# AGENTS\.md instructions for [^\n]+\n\s*'
    r'<INSTRUCTIONS>.*?</INSTRUCTIONS>\s*',
    flags=re.S,
)
_CODEX_ENV_CONTEXT = re.compile(
    r'^\s*<environment_context>(.*?)</environment_context>\s*',
    flags=re.S,
)
_CODEX_ENV_CONTEXT_TAG = re.compile(
    r'<(?:cwd|shell|current_date|timezone|filesystem)(?:\s|>)'
)
_CODEX_TRAILING_SKILL = re.compile(
    r'(?:^|\n)[ \t]*<skill>\s*<name>[^<\n]+</name>\s*'
    r'<path>([^<\n]+)</path>.*?</skill>\s*\Z',
    flags=re.S,
)


def _codex_skill_path(path):
    return path.strip().replace('\\', '/').rsplit('/', 1)[-1].casefold() == 'skill.md'


def _strip_codex_wrappers(display):
    text = display
    changed = False
    while True:
        match = _CODEX_AGENTS_INSTRUCTIONS.match(text)
        if match:
            text = text[match.end():]
            changed = True
            continue
        match = _CODEX_ENV_CONTEXT.match(text)
        if match and _CODEX_ENV_CONTEXT_TAG.search(match.group(1)):
            text = text[match.end():]
            changed = True
            continue
        break
    while True:
        match = _CODEX_TRAILING_SKILL.search(text)
        if not match or not _codex_skill_path(match.group(1)):
            break
        text = text[:match.start()].rstrip()
        changed = True
    return text if changed else display


def _codex_producer(trace, field):
    source_id = ((trace.get("ioSources") or {}).get(field) or {}).get("spanId") or trace.get("rootObservationId")
    for item in trace.get("observations") or []:
        if item.get("id") != source_id:
            continue
        attrs = item.get("attributes") or {}
        resource = item.get("resourceAttributes") or {}
        trusted = resource.get("aivision.agent.product")
        if not isinstance(trusted, str) or not trusted.strip():
            trusted = (
                resource.get("ant.agent.product")
                or attrs.get("ant.agent.product")
                or resource.get("gen_ai.agent.type")
                or attrs.get("gen_ai.agent.type")
            )
        return isinstance(trusted, str) and trusted.strip().casefold() == "codex"
    return False


def _derived_message(trace, source, field):
    """Recover the selected message without interpreting its literal display text."""
    from .semantics.hermes import turn_message
    from .semantics.primary_agent_io import primary_agent_message

    observation = next((item for item in trace.get("observations", [])
                        if item["id"] == source["spanId"]), None)
    if observation is None:
        return None
    rule = source["rule"]
    if rule.startswith("primary_agent_"):
        return primary_agent_message(observation["attributes"], field)
    if rule.startswith("hermes_turn_"):
        return turn_message(observation["attributes"], field)
    if rule.startswith("pilot_"):
        # Pilot selects only a terminal message from the recorded turn list.
        messages = observation.get(field)
        if isinstance(messages, str):
            try:
                messages = json.loads(messages)
            except (ValueError, RecursionError):
                return None
        return messages[-1] if isinstance(messages, list) and messages else None
    return None


def _preview_loss(selected, *, user_input):
    """Inspect the selected turn, including siblings of a displayed caption."""
    from .content import ATTACHMENT_ENVELOPES

    wrong_roles = ("assistant", "model", "ai", "tool") if user_input else ("user", "human")
    wrong_types = ("output_text", "ai", "tool") if user_input else ("input_text", "human")
    omitted = mismatch = False
    pending = [selected]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            role = str(item.get("role") or "").strip().casefold()
            kind = str(item.get("type") or "").strip().casefold()
            omitted |= kind == "aivision_media_error"
            mismatch |= role in wrong_roles or kind in wrong_types
            # _select_message already chose the terminal item in 'messages'.
            pending.extend(item[key] for key in ("content", "parts", "args", *ATTACHMENT_ENVELOPES)
                           if key in item)
    return omitted, mismatch


def _display_preview(
    value, *, user_input=None, literal=False, source_message=None, strip_codex_wrappers=False
):
    from .media_visibility import redact_trace_media

    # Filter complete values before slicing: truncated serialized media cannot
    # be parsed by the final reader-permission filter. Keep canonical IO intact.
    raw = io_text(redact_trace_media(value))
    if raw in (None, "") and source_message is None:
        return raw, False
    display, selected = (raw, redact_trace_media(source_message)) if literal else _select_message(raw)
    # Operation previews are display-only. For derived Trace IO, inspect the
    # selected source since its canonical text no longer contains attachments.
    omitted = mismatch = False
    if user_input is not None and selected is not None:
        omitted, mismatch = _preview_loss(selected, user_input=user_input)
    if user_input and strip_codex_wrappers:
        display = _strip_codex_wrappers(display)
    if display == "":
        return "", omitted or mismatch

    def encode(count):
        # The v2 storage contract rejects additional top-level preview fields.
        # Mark only this generated envelope, never the user's nested JSON.
        envelope = {"content": display[:count]}
        if mismatch:
            envelope["directionMismatch"] = True
        return json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))

    # Keep a complete message object so the frontend extracts once, including
    # when the selected user's text itself happens to be valid JSON.
    low, high = 0, min(len(display), PREVIEW_CHARS)
    while low < high:
        middle = (low + high + 1) // 2
        if len(encode(middle)) <= PREVIEW_CHARS:
            low = middle
        else:
            high = middle - 1
    return encode(low), omitted or low < len(display)


def io_preview(trace):
    ioSources = trace.get("ioSources") if isinstance(trace.get("ioSources"), dict) else {}

    def source(field):
        value = ioSources.get(field)
        if not isinstance(value, dict) or trace.get(field) is None:
            return None
        span_id, rule = value.get("spanId"), value.get("rule")
        return {"spanId": span_id, "rule": rule} if (
            isinstance(span_id, str) and span_id and isinstance(rule, str) and rule
        ) else None

    sources = {field: source(field) for field in ("input", "output")}
    values = {
        field: _display_preview(
            trace[field],
            user_input=field == "input",
            literal=sources[field] is not None,
            source_message=_derived_message(trace, sources[field], field) if sources[field] else None,
            strip_codex_wrappers=field == "input" and _codex_producer(trace, field),
        )
        for field in ("input", "output")
    }
    return {"version": PREVIEW_VERSION, "format": "message-content-v1", "complete": True,
            "rootObservationId": trace["rootObservationId"],
            **({"rootSelectionReason": trace["rootSelectionReason"]}
               if trace.get("rootSelectionReason") == "hermes_turn" else {}),
            **{field: value[0] for field, value in values.items()},
            **{field + "Truncated": value[1] for field, value in values.items()},
            "inputSource": sources["input"], "outputSource": sources["output"]}
