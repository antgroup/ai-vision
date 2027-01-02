"""Read explicit tool outcomes from native span status and result metadata."""

import json
import math
import re

from .codex_exec import COMMAND_OUTCOME


_CODEX_EXIT_HEADER = re.compile(
    r"\AChunk ID: [A-Za-z0-9_-]+\r?\n"
    r"Wall time: [0-9]+(?:\.[0-9]+)?[ \t]+(?:seconds?|s)\r?\n"
    r"Process exited with code (-?[0-9]{1,20})(?:\r?\n|\Z)"
)
_CODEX_COMPACT_EXIT_HEADER = re.compile(
    r"\AExit code: (-?[0-9]{1,20})\r?\nOutput:(?:\r?\n|\Z)"
)
_SCRIPT_OUTPUT_HEADER = re.compile(
    r"Script completed\r?\nWall time:?[ \t]+[0-9]+(?:\.[0-9]+)?[ \t]+(?:seconds?|s)\r?\n"
    r"Output:[ \t]*(?:\r?\n)?"
)
_SECONDS = r"[0-9]+(?:\.[0-9]+)? seconds"
_SCRIPT_FAILED_HEADER = re.compile(
    rf"Script failed\r?\nWall time {_SECONDS}"
    rf"(?: \(code-mode {_SECONDS}; overhead -?{_SECONDS}\))?\r?\nOutput:(?:\r?\n)?"
)
_WALL_TIME_OUTPUT_HEADER = re.compile(
    r"Wall time: [0-9]+(?:\.[0-9]+)?[ \t]+(?:seconds?|s)\r?\nOutput:[ \t]*(?:\r?\n)?"
)
_MCP_TOOL_ERROR = re.compile(
    r"\A(?:Error:\s*)?Error (?:calling|executing) tool (?:'[^'\n]+'|[\w.-]+):"
)
_CODEX_EXEC_FAILED = re.compile(r"\Aexec_command failed:")


def _reject_json_constant(value: str):
    # Match JSON.parse: NaN/Infinity tokens are not valid JSON evidence.
    raise ValueError(f"Invalid JSON constant: {value}")


def _relay_tool_message_data(output: dict) -> dict:
    if output.get("__nv_pydantic__") == "langchain_core.messages.tool.ToolMessage":
        data = output.get("data")
    elif (
        output.get("lc") == 1
        and output.get("type") == "constructor"
        and output.get("id") == ["langchain_core", "messages", "ToolMessage"]
    ):
        data = output.get("kwargs")
    else:
        return {}
    return data if isinstance(data, dict) else {}


def _structured_tool_outcome(output: dict, require_exit_for_success: bool) -> str:
    exit_code = output.get("exit_code")
    try:
        finite_exit = (
            not isinstance(exit_code, bool)
            and isinstance(exit_code, (int, float))
            and math.isfinite(exit_code)
        )
    except OverflowError:
        finite_exit = False
    error = output.get("error")
    if (
        (isinstance(error, str) and error)
        or isinstance(error, dict)
        or output.get("is_error") is True
        or output.get("isError") is True
        or output.get("status") in ("failed", "error")
        or (finite_exit and exit_code != 0)
    ):
        return "error"
    if (finite_exit and exit_code == 0) or (
        not require_exit_for_success and output.get("status") in ("completed", "success")
    ):
        return "ok"
    return "unknown"


def _decode_result(output: object, *, layers: int = 2) -> object:
    for _ in range(layers):
        if not isinstance(output, str):
            break
        try:
            output = json.loads(output, parse_constant=_reject_json_constant)
        except (ValueError, RecursionError):
            break
    return output


def _wrapped_transport_text(result: object) -> str | None:
    if isinstance(result, str):
        text = result
    elif isinstance(result, list) and 1 <= len(result) <= 2:
        texts = []
        for block in result:
            if (
                not isinstance(block, dict)
                or block.get("type") not in ("text", "output_text")
            ):
                return None
            content = block.get("content", block.get("text"))
            if not isinstance(content, str):
                return None
            texts.append(content)
        if len(texts) == 2:
            if not (
                _WALL_TIME_OUTPUT_HEADER.fullmatch(texts[0].rstrip())
                or _SCRIPT_OUTPUT_HEADER.fullmatch(texts[0])
            ):
                return None
            return texts[1]
        text = texts[0]
    else:
        return None
    for header in (_WALL_TIME_OUTPUT_HEADER, _SCRIPT_OUTPUT_HEADER):
        match = header.match(text)
        if match:
            return text[match.end() :]
    return text


def transport_wrapper_outcome(result: object) -> str:
    text = _wrapped_transport_text(result)
    if not text:
        return "unknown"
    if _CODEX_EXEC_FAILED.match(text):
        return "error"
    if text.startswith("MCP tool call cancelled:"):
        return "cancelled"
    if text.startswith("MCP tool call requires approval,"):
        return "blocked"
    if isinstance(result, list) and _MCP_TOOL_ERROR.match(text):
        return "error"
    return "unknown"


def _script_header(blocks: object) -> str:
    if not isinstance(blocks, list) or not 2 <= len(blocks) <= 257:
        return ""
    header = blocks[0]
    if not isinstance(header, dict) or header.get("type") != "text":
        return ""
    content = header.get("content")
    return content if isinstance(content, str) else ""


def has_script_header(output: str) -> bool:
    if not output.lstrip().startswith(("[", '"')):
        return False
    header = _script_header(_decode_result(output))
    return bool(
        _SCRIPT_FAILED_HEADER.fullmatch(header)
        or _SCRIPT_OUTPUT_HEADER.fullmatch(header)
    )


def codex_script_failed(attributes: dict, blocks: object) -> bool:
    """Only the first block of an exec or wait result carries the script status."""
    return (
        attributes.get("gen_ai.tool.name") in ("exec", "wait")
        and _SCRIPT_FAILED_HEADER.fullmatch(_script_header(blocks)) is not None
    )


def script_result_blocks(output: object) -> tuple[object, ...]:
    """Decode only the direct output blocks of a completed script transport."""
    if isinstance(output, str) and len(output) > 1_048_576:
        return ()
    blocks = _decode_result(output)
    if not isinstance(blocks, list) or not 2 <= len(blocks) <= 257:
        return ()
    if not all(
        isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("content"), str)
        for block in blocks
    ):
        return ()
    if sum(len(block["content"]) for block in blocks) > 1_048_576:
        return ()
    if not _SCRIPT_OUTPUT_HEADER.fullmatch(blocks[0]["content"]):
        return ()
    return tuple(_decode_result(block["content"], layers=1) for block in blocks[1:])


def _script_tool_failed(block: object) -> bool:
    if not isinstance(block, dict):
        return False
    if isinstance(block.get("content"), list) and (block.get("isError") is True or block.get("is_error") is True):
        return True
    exit_code = block.get("exit_code")
    return type(exit_code) is int and exit_code != 0 and isinstance(block.get("output"), str)


def codex_shell_text(output: object) -> str | None:
    output = _decode_result(output)
    if isinstance(output, list) and len(output) == 1:
        block = output[0]
        if isinstance(block, dict) and block.get("type") == "input_text":
            output = block.get("text")
    return output if isinstance(output, str) else None


def shell_header_outcome(text: str) -> str:
    match = _CODEX_EXIT_HEADER.match(text) or _CODEX_COMPACT_EXIT_HEADER.match(text)
    if not match:
        return "unknown"
    return "error" if int(match[1]) else "ok"


# Harnesses that render a tool result as one tool-role text message append the
# process exit status as the last line, and prefix a failed MCP call with an
# "Error: Error executing tool <name>:" wrapper. Both are transport text, so
# only the closing line and the opening prefix are inspected.
_TOOL_MESSAGE_EXIT = re.compile(r"(?:\A|\r?\n)\[exit code: (-?[0-9]{1,20})\]\Z")
_TOOL_TRANSPORT_ERROR = re.compile(r"\AError: Error (?:calling|executing) tool (?:'[^'\n]+'|[\w.-]+):")


def tool_message_text(result: object) -> str | None:
    """Text of a single tool-role message carrying exactly one text part."""
    if not isinstance(result, list) or len(result) != 1:
        return None
    message = result[0]
    if not isinstance(message, dict) or message.get("role") != "tool":
        return None
    parts = message.get("parts")
    if (
        not isinstance(parts, list)
        or len(parts) != 1
        or not isinstance(parts[0], dict)
        or parts[0].get("type") != "text"
    ):
        return None
    content = parts[0].get("content")
    return content if isinstance(content, str) else None


def transport_text_outcome(text: str) -> str:
    """Outcome asserted by the result wrapper itself, not by command output."""
    if _TOOL_TRANSPORT_ERROR.match(text) or _CODEX_EXEC_FAILED.match(text):
        return "error"
    match = _TOOL_MESSAGE_EXIT.search(text)
    if not match:
        return "unknown"
    return "error" if int(match[1]) else "ok"


def _sdk_tool_message_outcomes(attributes: dict, require_exit_for_success: bool) -> list[str]:
    outcomes = []
    for key in ("langfuse.observation.output", "output.value"):
        raw = _decode_result(attributes.get(key))
        if not isinstance(raw, dict):
            continue
        data = _relay_tool_message_data(raw)
        legacy = raw.get("data")
        if not data and raw.get("type") == "tool" and isinstance(legacy, dict) and "content" in legacy:
            data = legacy
        outcomes.append(_structured_tool_outcome(data, require_exit_for_success))
    return outcomes


def _completed_file_read(attributes: dict, result: object) -> bool:
    if attributes.get("gen_ai.tool.name") not in ("read", "read_file", "readfile"):
        return False
    if not isinstance(result, list) or len(result) != 1:
        return False
    message = result[0]
    if not isinstance(message, dict) or message.get("role") != "tool":
        return False
    parts = message.get("parts")
    if not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict):
        return False
    content = parts[0].get("content")
    if parts[0].get("type") != "text" or not isinstance(content, str):
        return False
    match = re.fullmatch(
        r"<path>([^<>\r\n]+)</path>\r?\n<type>file</type>\r?\n<content>\r?\n[\s\S]+</content>",
        content,
    )
    arguments = _decode_result(attributes.get("gen_ai.tool.call.arguments"))
    if not match or not isinstance(arguments, dict):
        return False
    path = arguments.get("file_path") or arguments.get("filePath") or arguments.get("path")
    return isinstance(path, str) and (
        match[1] == path or (path.startswith("/var/") and match[1] == "/private" + path)
    )


def tool_span_outcome(
    span: dict, *, codex_shell: bool = False, require_exit_for_success: bool = False
) -> str:
    """Return the outcome asserted by the span, including a known shell header."""
    attributes = span.get("attributes") or {}
    status = span.get("status") if isinstance(span.get("status"), dict) else {}
    code = str(status.get("code", "")).upper()
    explicit = attributes.get("pilot.tool.outcome")
    if explicit in ("blocked", "cancelled"):
        return explicit
    if (
        code in {"2", "ERROR", "STATUS_CODE_ERROR"}
        or attributes.get("langfuse.observation.level") == "ERROR"
    ):
        return "error"
    if explicit == "error":
        return "error"
    # Only ingestion can distinguish a rejected projection from legacy metadata.
    command = attributes.get(COMMAND_OUTCOME)
    if attributes.get("gen_ai.tool.name") == "exec" and command in ("error", "unknown"):
        return command
    output = attributes.get("gen_ai.tool.call.result")
    if output is None:
        output = attributes.get("langfuse.observation.output")
    if output is None:
        output = attributes.get("output.value")
    if output is None:
        output = attributes.get("agentic.skill.output")
    result = _decode_result(output)
    if codex_script_failed(attributes, result):
        return "error"
    outcomes = _sdk_tool_message_outcomes(attributes, require_exit_for_success)
    if explicit == "ok":
        outcomes.append("ok")
    outcomes.append(transport_wrapper_outcome(result))
    message_text = tool_message_text(result)
    if message_text is not None:
        outcomes.append(transport_text_outcome(message_text))
    reported_exit = attributes.get("code.tool.exit_code")
    if (
        type(reported_exit) is int
        or (isinstance(reported_exit, float) and reported_exit.is_integer())
        or (isinstance(reported_exit, str) and re.fullmatch(r"-?[0-9]{1,20}", reported_exit))
    ):
        outcomes.append("error" if int(reported_exit) else "ok")
    if isinstance(result, dict):
        outcomes.append(_structured_tool_outcome(result, require_exit_for_success))
        outcomes.append(_structured_tool_outcome(_relay_tool_message_data(result), require_exit_for_success))
    elif isinstance(result, list) and any(_script_tool_failed(block) for block in script_result_blocks(result)):
        return "error"
    text = codex_shell_text(output) if codex_shell and not isinstance(result, dict) else None
    if text is not None:
        # Only inspect the transport prefix. Command stdout can contain either
        # header string without expressing this shell tool's exit code.
        outcomes.append(shell_header_outcome(text))
    if "error" in outcomes:
        return "error"
    if "ok" in outcomes:
        return "ok"
    if not require_exit_for_success and (
        code in {"1", "OK", "STATUS_CODE_OK"} or _completed_file_read(attributes, result)
    ):
        return "ok"
    return "unknown"
