"""Match visible trace content without fetching attachment bodies."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from .types import TraceQueryServiceError

FILE_TYPES = frozenset({"image", "audio", "video", "pdf", "markdown", "html", "powerpoint"})
CONTENT_TYPES = FILE_TYPES | {"conversation", "mcp", "skill", "memory"}
CONTENT_PARAMS = frozenset({"content_types", "content_mode", "content_direction"})

_MIMES = {
    "application/pdf": "pdf",
    "text/markdown": "markdown",
    "text/x-markdown": "markdown",
    "text/html": "html",
    "application/vnd.ms-powerpoint": "powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "powerpoint",
}
_EXTENSIONS = {
    "image": {".avif", ".bmp", ".gif", ".heic", ".jpeg", ".jpg", ".png", ".svg", ".tiff", ".webp"},
    "audio": {".aac", ".flac", ".m4a", ".mp3", ".oga", ".ogg", ".opus", ".wav"},
    "video": {".avi", ".m4v", ".mov", ".mp4", ".mpeg", ".ogv", ".webm"},
    "pdf": {".pdf"},
    "markdown": {".md", ".markdown"},
    "html": {".htm", ".html"},
    "powerpoint": {".ppt", ".pptx"},
}
_MEDIA_KINDS = {
    "image": "image", "image_url": "image", "input_image": "image",
    "audio": "audio", "audio_url": "audio", "input_audio": "audio",
    "video": "video", "video_url": "video", "input_video": "video",
    "pdf": "pdf", "markdown": "markdown", "html": "html", "powerpoint": "powerpoint",
}
_ATTACHMENT_KINDS = {"attachment", "artifact", "file", "input_file", "output_file", "document",
                     "aivision_attachment"}
MEDIA_DESCRIPTOR_KINDS = {*_MEDIA_KINDS, *_ATTACHMENT_KINDS, "base64", "media"}
_DESCRIPTOR_FIELDS = (
    "source", "file", "resource", "image_url", "audio_url", "video_url", "input_audio", "input_file",
)
_INLINE_PAYLOAD_FIELDS = ("data", "file_data", "blob")
_URL_FIELDS = ("url", "file_url", "fileUrl", "download_url", "downloadUrl")
_FILE_POINTER_FIELDS = ("file_url", "fileUrl", "download_url", "downloadUrl", "file_data", "blob", "file_id")
_GENERIC_PAYLOAD_FIELDS = ("url", "imageUrl", "audioUrl", "videoUrl", "data", *_FILE_POINTER_FIELDS)
_POINTER_FIELDS = (*_URL_FIELDS, "imageUrl", "audioUrl", "videoUrl", "file_id", "path",
                   *_INLINE_PAYLOAD_FIELDS, *_DESCRIPTOR_FIELDS)
_GENERIC_MIME_FIELDS = ("mimeType", "mime_type", "media_type")
_MIME_FIELDS = ("mimeType", "mime_type", "media_type", "mimetype", "mime", "contentType", "content_type")
_FILE_NAME_FIELDS = ("fileName", "filename", "file_name")
_NAME_FIELDS = (*_FILE_NAME_FIELDS, "name", "path")
_ENVELOPES = ("messages", "content", "parts", "args", "input", "output", "result", "message")
_TEXT_MESSAGE_ROLES = ("user", "assistant", "human", "ai", "system", "developer")
ATTACHMENT_ENVELOPES = ("attachments", "artifacts", "files")
_MAX_ENVELOPE_CHARS = 4 * 1024 * 1024
_MAX_MEDIA_SCAN_NODES = 20_000
_MAX_MEDIA_SCAN_DEPTH = 64
_DATA_MIME = re.compile(r"^data:([^;,]{1,200});base64,", re.IGNORECASE)
_MEDIA_MIME = re.compile(r"^(image|audio|video)/[a-z0-9.+-]+$")
_BASE64 = re.compile(r"[A-Za-z\d+/]*={0,2}", re.ASCII)
_EXTENSION = re.compile(r"\.[a-z\d]+$", re.IGNORECASE | re.ASCII)
_REF_ID = re.compile(r"^(?:[\da-f]{64}|[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12})$", re.IGNORECASE)
_PRIVATE_SOURCE = re.compile(r"\[(?:REDACTED|FILTERED|MASKED)[^\]]*\]", re.IGNORECASE)


@dataclass(frozen=True)
class ContentFilter:
    types: tuple[str, ...]
    mode: str = "all"
    direction: str = "any"

    @property
    def active(self) -> bool:
        return bool(self.types) or self.direction != "any"

    def can_match(self, *, allow_media: bool) -> bool:
        """A Viewer can only satisfy a predicate with visible operation types."""
        return allow_media or self.matching_types(set(CONTENT_TYPES - FILE_TYPES)) is not None

    def matching_types(self, observed: set[str]) -> list[str] | None:
        """Return the matching labels, or None if a trace misses the predicate."""
        if not self.types:
            return sorted(observed & FILE_TYPES) or None
        matching = [name for name in self.types if name in observed]
        if not matching or self.mode == "all" and len(matching) != len(self.types):
            return None
        return matching


def parse_content_filter(params) -> ContentFilter:
    raw = params.get("content_types", "")
    if not isinstance(raw, str):
        raise TraceQueryServiceError("content_types must be a comma-separated string", 3027)
    types = tuple(dict.fromkeys(part.strip() for part in raw.split(",") if part.strip()))
    if any(value not in CONTENT_TYPES for value in types):
        raise TraceQueryServiceError("Unknown trace content type", 3027)
    mode = params.get("content_mode", "all")
    direction = params.get("content_direction", "any")
    if mode not in ("all", "any"):
        raise TraceQueryServiceError("content_mode must be all or any", 3027)
    if direction not in ("any", "input", "output"):
        raise TraceQueryServiceError("content_direction must be any, input or output", 3027)
    return ContentFilter(types=types, mode=mode, direction=direction)


def _mime_content_type(mime: str) -> str | None:
    mime = mime.split(";", 1)[0].strip().lower()
    family = _MEDIA_MIME.fullmatch(mime)
    return family.group(1) if family is not None else _MIMES.get(mime)


def _media_scan_limit() -> TraceQueryServiceError:
    return TraceQueryServiceError("Trace content exceeds the inspection limit; narrow the time range",
                                  3036, reason="content_inspection_limit",
                                  details={"reason": "content_inspection_limit"})


def _decode_envelope(value: Any, *, require_complete: bool = False, decode_scalars: bool = False) -> Any:
    if not isinstance(value, str):
        return value
    if len(value) > _MAX_ENVELOPE_CHARS:
        if require_complete and value.lstrip().startswith(("{", "[")):
            raise _media_scan_limit()
        return value
    if decode_scalars or value.lstrip().startswith(("{", "[")):
        try:
            return json.loads(value)
        except RecursionError as exc:
            if require_complete:
                raise _media_scan_limit() from exc
        except ValueError:
            pass
    return value


def _text_field(source: dict, keys) -> str:
    return next((source[key] for key in keys if isinstance(source.get(key), str) and source[key]), "")


def _data_mime(value: str) -> str:
    match = _DATA_MIME.match(value)
    return match.group(1) if match and _valid_base64(value, match.end()) else ""


def _valid_base64(value: str, start: int = 0) -> bool:
    size = len(value) - start
    return 0 < size <= _MAX_ENVELOPE_CHARS and size % 4 == 0 and _BASE64.fullmatch(value, start) is not None


def file_block_type(block: dict, *, recorded_attachment: bool = False) -> str | None:
    kind = block.get("type")
    if not isinstance(kind, str):
        kind = ""
    text_source = kind == "text" and isinstance(block.get("source"), dict)
    if kind in {"aivision_media_error", "input_text", "output_text"} or kind == "text" and (
        not text_source or isinstance(block.get("text"), str) or isinstance(block.get("content"), str)
    ):
        return None
    # Ordinary HTTP and tool metadata can also have a Content-Type and path.
    # An untyped descriptor needs a payload, and generic MIME aliases need
    # an explicit filename or file pointer.
    explicit = recorded_attachment or kind in MEDIA_DESCRIPTOR_KINDS or text_source
    if explicit:
        sources = [block, *(block[key] for key in _DESCRIPTOR_FIELDS if isinstance(block.get(key), dict))]
        mime = next((value for item in sources if (value := _text_field(item, _MIME_FIELDS))), "")
        pointer_fields = _POINTER_FIELDS
    else:
        if block.keys().isdisjoint(_GENERIC_PAYLOAD_FIELDS):
            return None
        named_file = _text_field(block, _FILE_NAME_FIELDS) or _text_field(block, _FILE_POINTER_FIELDS)
        mime = _text_field(block, _MIME_FIELDS if named_file else _GENERIC_MIME_FIELDS)
        if not mime:
            return None
        sources = [block]
        pointer_fields = _GENERIC_PAYLOAD_FIELDS
    name = next((value for item in sources if (value := _text_field(item, _NAME_FIELDS))), "")
    attachment = recorded_attachment or kind in _ATTACHMENT_KINDS
    if any(_PRIVATE_SOURCE.search(value[:128]) for value in (name, mime)):
        return None
    if kind == "aivision_attachment":
        pointer = _text_field(block, ("id",))
        if not _REF_ID.fullmatch(pointer):
            return None
    else:
        candidates = [(key, item[key]) for item in sources for key in pointer_fields
                      if isinstance(item.get(key), str) and item[key].strip()]
        if attachment and isinstance(block.get("id"), str) and block["id"].strip():
            candidates.append(("id", block["id"]))
        if kind in {"html", "markdown"}:
            text = _text_field(block, ("text", "content"))
            if text:
                candidates.append(("text", text))
        if kind == "input_audio":
            audio = block.get("input_audio")
            if not isinstance(audio, dict) or not isinstance(data := audio.get("data"), str):
                return None
            if data[:5].lower() != "data:" and audio.get("format") not in ("mp3", "wav"):
                return None
            candidates = [("data", data)]
        data_mime = ""
        has_source = False
        for key, source in candidates:
            if source.startswith("@@@langfuseMedia:") or _PRIVATE_SOURCE.search(source[:128]):
                return None
            prefix = source[:8].lower()
            is_url = prefix.startswith(("http://", "https://"))
            if prefix.startswith("data:"):
                inline_mime = _data_mime(source)
                if not inline_mime:
                    return None
                data_mime = data_mime or inline_mime
                has_source = True
            elif kind in {"image_url", "input_image"}:
                has_source = has_source or is_url
            elif kind in {"audio_url", "video_url"} or key in _INLINE_PAYLOAD_FIELDS and kind not in {"html", "markdown"}:
                has_source = has_source or is_url or _valid_base64(source)
            else:
                has_source = True
        if not has_source and not (attachment and name):
            return None
        mime = data_mime or mime
    if mime and mime.split(";", 1)[0].strip().lower() not in {"application/octet-stream", "binary/octet-stream"}:
        return _mime_content_type(mime)
    if kind in _MEDIA_KINDS:
        return _MEDIA_KINDS[kind]
    if not attachment:
        return None
    if not name:
        name = next((value for item in sources if (value := _text_field(item, _URL_FIELDS))), "")
    suffix = _EXTENSION.search(re.split(r"[?#]", name, maxsplit=1)[0])
    ext = suffix.group().lower() if suffix else ""
    return next((key for key, extensions in _EXTENSIONS.items() if ext in extensions), None)


def _media_types(value: Any, wanted: set[str]) -> set[str]:
    result = set()
    if value is None or not wanted:
        return result
    remaining = _MAX_MEDIA_SCAN_NODES

    def visit(part, depth, recorded_attachment=False, *, decode_strings=True):
        nonlocal remaining
        if len(result) == len(wanted):
            return
        if remaining <= 0 or depth > _MAX_MEDIA_SCAN_DEPTH:
            raise _media_scan_limit()
        remaining -= 1
        if isinstance(part, str):
            decoded = _decode_envelope(part, require_complete=True) if decode_strings else part
            if isinstance(decoded, (dict, list)):
                visit(decoded, depth + 1, recorded_attachment)
            elif (category := _mime_content_type(_data_mime(part))) in wanted:
                result.add(category)
        elif isinstance(part, list):
            for item in part:
                visit(item, depth + 1, recorded_attachment, decode_strings=decode_strings)
                if len(result) == len(wanted):
                    break
        elif isinstance(part, dict):
            if (media := file_block_type(part, recorded_attachment=recorded_attachment)) in wanted:
                result.add(media)
            if part.get("type") in ("text", "input_text", "output_text", "aivision_media_error"):
                return
            for key in ATTACHMENT_ENVELOPES:
                if key in part:
                    visit(part[key], depth + 1, True)
            message_text = part.get("role") in _TEXT_MESSAGE_ROLES
            for key in _ENVELOPES:
                if key in part:
                    visit(part[key], depth + 1, decode_strings=not (message_text and key in ("content", "parts")))
            if part.get("lc") == 1 and part.get("type") == "constructor" and isinstance(part.get("kwargs"), dict):
                if "content" in part["kwargs"]:
                    visit(part["kwargs"]["content"], depth + 1, decode_strings=False)
            if isinstance(part.get("__nv_pydantic__"), str) and isinstance(part.get("data"), dict):
                if "content" in part["data"]:
                    visit(part["data"]["content"], depth + 1, decode_strings=False)

    visit(value, 0)
    return result


def _content_attributes(observation: dict) -> dict:
    metadata = _decode_envelope(observation.get("metadata"))
    attrs = dict(metadata) if isinstance(metadata, dict) else {}
    attrs.update({key.removeprefix("attributes."): value for key, value in attrs.items()
                  if key.startswith("attributes.")})
    wrapped_attributes = _decode_envelope(metadata.get("attributes")) if isinstance(metadata, dict) else None
    if isinstance(wrapped_attributes, dict):
        attrs.update(wrapped_attributes)
    attributes = _decode_envelope(observation.get("attributes"))
    if isinstance(attributes, dict):
        attrs.update(attributes)
    return attrs


def _langfuse_content_io(record: dict, attrs: dict, *, observation: bool) -> dict:
    from .semantics.observations import io_attribute

    provenance = "aivision.normalization.sources"
    if provenance in attrs:
        sources = _decode_envelope(attrs[provenance])
        attrs[provenance] = sources if isinstance(sources, dict) else {}
    for direction in ("input", "output"):
        key = f"langfuse.observation.{direction}" if observation else f"{direction}.value"
        # The drawer sets the direct IO alias from the provider record on top
        # of the merged metadata. An absent direct value removes that alias.
        if direction in record:
            attrs[key] = record[direction]
        else:
            attrs.pop(key, None)
    return {direction: attrs.get(io_attribute(attrs, direction, preserve_null_tool=True))
            for direction in ("input", "output")}


def _native_content_io(attrs: dict, directions: tuple[str, ...]) -> dict:
    from .semantics.observations import io_attribute

    return {
        direction: _decode_envelope(
            attrs.get(io_attribute(attrs, direction, preserve_null_tool=True)),
            decode_scalars=True,
        )
        for direction in directions
    }


def _trimmed_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _operation_types(observation: dict, attrs: dict, io_values: dict, *,
                     native: bool, langfuse_io: bool) -> set[str]:
    from .semantics.observations import reported_observation_kinds
    from .semantics.skill_recognition import _skill_span_info

    operation = attrs.get("gen_ai.operation.name")
    drawer_evidence = native or langfuse_io
    reported_kind = None
    if drawer_evidence:
        reported_kind, _ = reported_observation_kinds(
            attrs, fallback_kind=observation.get("type") if langfuse_io else None,
        )
    if native:
        # Match traceContentSources' reported kind and its separate MCP detector.
        # The canonical observation type can be synthesized for token accounting.
        kinds = {reported_kind}
    else:
        kinds = {str(value).upper() for value in (
            observation.get("type"), attrs.get("gen_ai.span.kind"), attrs.get("openinference.span.kind"),
            attrs.get("langfuse.observation.type"),
        )}
    if drawer_evidence:
        raw_tool = (_trimmed_text(attrs.get("agentic.tool.raw_name"))
                    or _trimmed_text(attrs.get("gen_ai.tool.name")))
        # A Langfuse operation can identify the generic TOOL kind while an
        # original instrumented kind still identifies the MCP specialization.
        mcp_tool = (
            _trimmed_text(attrs.get("agentic.tool.type")).lower() == "mcp"
            or _trimmed_text(attrs.get("gen_ai.span.kind")).upper() == "MCP"
            or raw_tool.startswith("mcp__")
            or langfuse_io and "MCP" in kinds
        )
    else:
        raw_tool = _text_field(attrs, ("agentic.tool.raw_name", "gen_ai.tool.name"))
        mcp_tool = ("MCP" in kinds or str(attrs.get("agentic.tool.type", "")).lower() == "mcp"
                    or raw_tool.strip().startswith("mcp__"))
    conversation_kinds = {reported_kind} if drawer_evidence else kinds
    chat_operation = operation == "text_completion" or (not drawer_evidence and operation == "chat")

    def chat_values():
        for direction in ("input", "output"):
            value = io_values.get(direction)
            yield value if native else _decode_envelope(value)
            if drawer_evidence:
                yield _decode_envelope(attrs.get(f"langfuse.trace.{direction}"))

    result = set()
    if (conversation_kinds & {"GENERATION", "LLM", "CHAT", "MESSAGE"} or chat_operation
            or any(_contains_chat_message(value, native=drawer_evidence) for value in chat_values())):
        result.add("conversation")
    if "MCP" in kinds or mcp_tool:
        result.add("mcp")
    if "SKILL" in kinds or operation in ("skill", "invoke_skill") or _skill_span_info({"attributes": attrs}):
        result.add("skill")
    scope = attrs.get("aivision.otlp.scope.name")
    operation_name = attrs.get("powercontext.operation.name")
    layer = attrs.get("powercontext.operation.unit")
    transport = attrs.get("powercontext.transport")
    service_operations = ("prepare_context", "capture_content_source")
    recall = (
        "powercontext.operation.name" not in attrs and "powercontext.operation.unit" not in attrs
        if native else operation_name is None and layer is None
    )
    native_memory = (
        scope == "powercontext.langchain" and attrs.get("gen_ai.provider.name") == "powercontext"
        and operation == "retrieval" and recall
        or operation_name in service_operations and (
            scope == "powercontext.client" and layer == "dependency"
            or scope == "powercontext.server" and (
                layer == "application" or layer == "transport" and transport == "http"
            )
        )
    )
    if native and _trimmed_text(transport).lower() == "mcp":
        native_memory = False
    if ("MEMORY" in kinds or native_memory and not mcp_tool
            or mcp_tool and _trimmed_text(attrs.get("agentic.tool.category")).lower() == "memory"):
        result.add("memory")
    return result


def _contains_chat_message(value, *, native, depth=0):
    if depth > (8 if native else 3):
        return False
    if isinstance(value, list):
        return any(_contains_chat_message(item, native=native, depth=depth + 1) for item in value)
    if not isinstance(value, dict):
        return False
    role, content, parts = value.get("role"), value.get("content"), value.get("parts")
    if native:
        role = _trimmed_text(role)
        has_content = isinstance(content, (str, dict, list)) or isinstance(parts, list)
    else:
        has_content = content is not None or parts is not None
    return (role in ("user", "assistant", "human", "ai") and has_content
            or _contains_chat_message(value.get("messages"), native=native, depth=depth + 1))


def native_trace_content_types(trace: dict, content: ContentFilter, *, allow_media: bool, sources=None, by_direction=False) -> set[str]:
    """Classify the recorded I/O and instrumentation available to the Native drawer."""
    # Canonical trace I/O can inherit the root's projected output. Scan the
    # owning spans, including any explicit langfuse.trace.* values on them.
    return _trace_content_types(trace["observations"], content, allow_media=allow_media, native=True, sources=sources,
                                by_direction=by_direction)


def trace_content_types(trace: dict, content: ContentFilter, *, allow_media: bool, langfuse_io: bool = False) -> set[str]:
    """Classify a provider trace over its root and unobscured observations."""
    observations = trace.get("observations")
    records = [trace, *(item for item in observations if isinstance(item, dict))] if isinstance(observations, list) else [trace]
    return _trace_content_types(records, content, allow_media=allow_media, langfuse_io=langfuse_io)


def _trace_content_types(records, content: ContentFilter, *, allow_media: bool, langfuse_io=False, native=False, sources=None, by_direction=False) -> set[str]:
    directions = ("input", "output") if content.direction == "any" else (content.direction,)
    wanted_media = set(FILE_TYPES.intersection(content.types) if content.types else FILE_TYPES) if allow_media else set()
    # Projection records the first source for each direction, in traversal
    # order. A normal query stops after the first match across both directions.
    remaining = {d: wanted_media.copy() if by_direction else wanted_media for d in directions}
    accepts_operations = not FILE_TYPES.issuperset(content.types)
    detected = set()
    for index, record in enumerate(records):
        if not wanted_media and not accepts_operations:
            break
        if native:
            attrs = record["attributes"]
            io_values = _native_content_io(attrs, ("input", "output") if accepts_operations else directions)
        else:
            attrs = _content_attributes(record) if accepts_operations or langfuse_io else {}
            io_values = _langfuse_content_io(record, attrs, observation=index > 0) if langfuse_io else record
        if accepts_operations:
            operations = _operation_types(record, attrs, io_values, native=native, langfuse_io=langfuse_io)
            detected.update(operations)
            if sources is not None:
                for topic in operations:
                    sources.setdefault((topic, None) if by_direction else topic, (record, None))
        if wanted_media:
            attributes = attrs if native or langfuse_io else record.get("attributes")
            attributes = attributes if isinstance(attributes, dict) else {}
            for direction in directions:
                for value in (io_values.get(direction), attributes.get(f"langfuse.trace.{direction}")):
                    matched = _media_types(value, remaining[direction])
                    detected.update(matched)
                    if sources is not None:
                        for topic in matched:
                            sources.setdefault((topic, direction) if by_direction else topic, (record, direction))
                    remaining[direction].difference_update(matched)
    return detected
