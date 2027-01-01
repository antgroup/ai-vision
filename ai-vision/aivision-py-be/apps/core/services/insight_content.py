"""Extract only visible message text for the Insights model boundary."""

import json
import re

# Recognize the same placeholder family as native Trace content search.
REDACTION = re.compile(r"\[(?:REDACTED|FILTERED|MASKED)[^\]]*\]", re.I)


def redacted_only(text):
    return bool(REDACTION.search(text)) and not REDACTION.sub("", text).strip()


def visible_text(value, *, user_input=False, depth=0):
    """Read explicit text fields, never serialized unknown or clipped blocks."""
    if depth > 8:
        return ""

    def read(item):
        return visible_text(item, user_input=user_input, depth=depth + 1)

    if type(value) in (int, float, bool):
        return json.dumps(value)
    if isinstance(value, str):
        if len(value) > 16_384:
            return ""
        text = value.strip()
        if text.startswith(("{", "[", '"')) and not REDACTION.match(text):
            try:
                parsed = json.loads(text)
                if (
                    isinstance(parsed, list)
                    and parsed
                    and all(type(v) in (int, float, bool) for v in parsed)
                ):
                    return text
                return read(parsed)
            except (ValueError, RecursionError):
                # A bracketed label is also common in ordinary prose. Never
                # fall back to a raw, potentially truncated JSON envelope.
                if text.startswith('"') and '"' in text[1:] and "{" not in text:
                    return text
                if not text.startswith("[") or any(c in text for c in '{"'):
                    return ""
        return text
    if isinstance(value, list):
        # Never promote a prior message when the terminal one has no body.
        if any(isinstance(v, dict) and "role" in v for v in value):
            return read(value[-1])
        return "\n".join(filter(None, (read(part) for part in value[-16:])))
    if isinstance(value, dict):
        roles = (
            ("user", "human") if user_input else ("assistant", "model", "tool", "ai")
        )
        if value.get("role") is not None and value["role"] not in roles:
            return ""
        field = "input_text" if user_input else "output_text"
        kinds = ("text", "message", field)
        if value.get("type") is not None and value["type"] not in kinds:
            return ""
        for key in (
            "content",
            "parts",
            "text",
            field,
            "result",
            "answer",
            "messages",
        ):
            if key in value:
                return read(value[key])
    return ""
