"""Tool evidence shared by Pilot traces and HTTP events."""

import json
import re
from dataclasses import dataclass

from apps.core.services.pilot_evidence import correlate_tools

from .codex_exec import COMMAND_OUTCOME, CommandEvidence, projected_exit
from .tool_outcome import (
    codex_script_failed,
    has_script_header,
    script_result_blocks,
    shell_header_outcome,
    tool_span_outcome,
)


@dataclass(frozen=True)
class PilotTool:
    attributes: dict
    trace_id: bytes
    start: int
    end: int
    failed: bool = False
    status_code: int = 0

    @property
    def scope(self):
        session = self.attributes.get("gen_ai.session.id")
        turn = self.attributes.get("gen_ai.turn.id")
        if not self.trace_id or not any(self.trace_id) or not session or not turn:
            return None
        instance = self.attributes.get("gen_ai.agent.id")
        if not all(isinstance(item, str) for item in (session, turn, instance or "")):
            return None
        return self.trace_id, session, turn, instance or ""


def _identifier(value):
    if isinstance(value, str) and re.fullmatch(r"[\w.-]{1,256}", value):
        return value
    return None


def _json_result(fields):
    raw = fields.get("gen_ai.tool.call.result")
    if isinstance(raw, str) and len(raw) <= 1_048_576:
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            pass
    return None


def _declarations(fields):
    result = _json_result(fields)
    if not isinstance(result, dict) or result.get("status") != "completed":
        return
    groups = result.get("tools")
    if not isinstance(groups, list):
        return
    for group in groups:
        if not isinstance(group, dict):
            continue
        namespace = _identifier(group.get("name"))
        if group.get("type") == "function" and namespace:
            yield namespace, None
        if group.get("type") != "namespace" or not isinstance(group.get("tools"), list):
            continue
        server = (
            namespace.removeprefix("mcp__")
            if namespace and namespace.startswith("mcp__")
            else None
        )
        for tool in group["tools"]:
            if isinstance(tool, dict) and tool.get("type") == "function":
                if name := _identifier(tool.get("name")):
                    yield name, server


def _identity(tool, declarations):
    fields = tool.attributes
    name = _identifier(fields.get("gen_ai.tool.name"))
    raw = fields.get("agentic.tool.raw_name") or name
    if isinstance(raw, str) and raw.startswith("mcp__"):
        server, _, method = raw[5:].partition("__")
        return server, method, "qualified"
    server = fields.get("mcp.server_id") or fields.get("mcp.server.name")
    if server:
        return server, fields.get("mcp.tool_name") or name, "server"
    namespace = fields.get("gen_ai.tool.namespace")
    if isinstance(namespace, str) and namespace.startswith("mcp__"):
        return namespace[5:], name, "namespace"
    if (
        not name
        or namespace
        or fields.get("agentic.tool.raw_name")
        or fields.get("agentic.tool.name")
        or fields.get("agentic.tool.type") not in (None, "", "unknown", "mcp")
        or fields.get("gen_ai.tool.type")
        not in (None, "", "unknown", "mcp", "function")
    ):
        return None
    match = declarations.get((tool.scope, name))
    if match and match[0] and match[1] <= tool.start:
        return match[0], name, "discovery"
    return None


_OUTPUT_HEADER = re.compile(
    r"\AWall time: \d+(?:\.\d+)? seconds?\r?\nOutput:[ \t]*(?:\r?\n|\Z)"
)


def _wrapped_result(fields):
    raw = fields.get("gen_ai.tool.call.result")
    if not isinstance(raw, str) or len(raw) > 1_048_576:
        return None
    if match := _OUTPUT_HEADER.match(raw):
        return raw[match.end() :]
    parts = _json_result(fields) if raw.lstrip().startswith("[") else None
    if (
        isinstance(parts, list)
        and len(parts) == 2
        and all(isinstance(part, dict) and part.get("type") == "text" for part in parts)
        and _OUTPUT_HEADER.fullmatch(str(parts[0].get("content")).rstrip())
        and isinstance(parts[1].get("content"), str)
    ):
        return parts[1]["content"]
    return None


_TIMED_EXIT = re.compile(
    r"\ACreated At: \d{4}-\d\d-\d\dT[\d:+.Z-]+\r?\n"
    r"Completed At: \d{4}-\d\d-\d\dT[\d:+.Z-]+\r?\n"
    r"Command exited with code (-?\d{1,10})\.(?:\r?\n|\Z)"
)
_BACKGROUND_START = re.compile(
    r"\ACreated At: \d{4}-\d\d-\d\dT[\d:+.Z-]+\r?\n"
    r"Tool is running as a background task with task id: \S+(?:\r?\n|\Z)"
)


def _transport_exit(fields):
    raw = fields.get("gen_ai.tool.call.result")
    if not isinstance(raw, str) or len(raw) > 1_048_576:
        return None
    if match := _TIMED_EXIT.match(raw):
        return int(match[1])
    if not raw.lstrip().startswith("["):
        return None
    blocks = _json_result(fields)
    if not isinstance(blocks, list) or not all(
        isinstance(block, dict) for block in blocks
    ):
        return None
    if len(blocks) == 2 and all(block.get("type") == "text" for block in blocks):
        match = re.fullmatch(r"Exit code: (-?\d{1,10})", str(blocks[1].get("content")))
        # Scripts can print an exit-code line before finishing or raising an error.
        if match and not (
            script_result_blocks(blocks) or codex_script_failed(fields, blocks)
        ):
            return int(match[1])
        return None
    if len(blocks) == 1 and blocks[0].get("role") == "tool":
        parts = blocks[0].get("parts")
        if (
            isinstance(parts, list)
            and len(parts) == 1
            and isinstance(parts[0], dict)
            and parts[0].get("type") == "text"
        ):
            match = re.fullmatch(
                r"\(no output\)\r?\n\[exit code: (-?\d{1,10})\]",
                str(parts[0].get("content")),
            )
            return int(match[1]) if match else None
    return None


def _outcome(fields, status_code=0):
    # HTTP events can also reach this path without OTLP attribute cleanup.
    if COMMAND_OUTCOME in fields:
        fields = fields.copy()
        del fields[COMMAND_OUTCOME]
    status = fields.get("tool.result.status")
    success = fields.get("gen_ai.tool.success")
    if status in ("cancelled", "canceled", "blocked"):
        return "cancelled" if status != "blocked" else "blocked"
    message = _wrapped_result(fields)
    if message is not None:
        if message.startswith("MCP tool call cancelled:"):
            return "cancelled"
        if message.startswith("MCP tool call requires approval,"):
            return "blocked"
        if re.match(
            r"Error (?:calling|executing) tool (?:'[^'\n]+'|[\w.-]+):", message
        ):
            return "error"
        # Keep the outer result when the tool returns a script example.
        if not has_script_header(message):
            fields = {**fields, "gen_ai.tool.call.result": message}
    if (
        fields.get("error.type")
        or status in ("error", "failure", "failed")
        or success in (False, "false")
    ):
        return "error"
    raw = fields.get("gen_ai.tool.call.result")
    if isinstance(raw, str) and _BACKGROUND_START.match(raw):
        return "unknown"
    exit_code = _transport_exit(fields)
    if exit_code is not None:
        return "error" if exit_code else "ok"
    header_outcome = (
        shell_header_outcome(raw) if isinstance(raw, str) else "unknown"
    )
    if header_outcome == "error":
        return "error"
    outcome = tool_span_outcome(
        {"attributes": fields, "status": {"code": status_code}}
    )
    if outcome == "error":
        return "error"
    if header_outcome == "ok":
        return "ok"
    if outcome == "unknown" and (status == "success" or success in (True, "true")):
        return "ok"
    return outcome


def _command_evidence(tool: PilotTool) -> CommandEvidence | None:
    """Only direct three-field Codex projections need source verification."""
    fields = tool.attributes
    if (
        fields.get("gen_ai.agent.name") != "codex"
        or fields.get("gen_ai.tool.name") != "exec"
        or fields.get("gen_ai.span.kind") == "MCP"
        or fields.get("agentic.tool.type") == "mcp"
        or fields.get("gen_ai.tool.type") == "mcp"
        or _identity(tool, {})
    ):
        return None
    blocks = script_result_blocks(fields.get("gen_ai.tool.call.result"))
    if len(blocks) != 1 or not isinstance(blocks[0], dict):
        return None
    if blocks[0].keys() not in (
        {"command", "stdout", "exit_code"},
        {"command", "output", "exit_code"},
    ):
        return None

    reported = fields.get("pilot.tool.outcome")
    if reported in ("blocked", "cancelled"):
        return CommandEvidence(reported)
    # Printed JSON can resemble native command metadata. Check the remaining
    # status signals independently, keeping the span intact.
    outcome = _outcome({**fields, "gen_ai.tool.call.result": ""}, tool.status_code)
    if outcome in ("blocked", "cancelled"):
        return CommandEvidence(outcome)
    command = projected_exit(fields.get("gen_ai.tool.call.arguments"), blocks[0])
    if command and command.outcome == "error":
        return command
    if outcome == "error" or fields.get("gen_ai.tool.call.error"):
        return CommandEvidence("error")
    if command is None:
        return CommandEvidence("unknown")
    # For a verified last exit of zero, retain any independent tool status.
    return command if command.exit_code is not None else CommandEvidence(outcome)


def pilot_tool_fields(tools: list[PilotTool], *, project=None, require_evidence=False):
    declarations = {}
    commands = [_command_evidence(tool) for tool in tools]
    outcomes = [
        command.outcome if command else _outcome(tool.attributes, tool.status_code)
        for tool, command in zip(tools, commands, strict=True)
    ]
    for tool, outcome in zip(tools, outcomes, strict=True):
        if not tool.scope or not tool.end or tool.failed:
            continue
        if tool.attributes.get("gen_ai.tool.name") != "tool_search" or outcome != "ok":
            continue
        for name, server in _declarations(tool.attributes):
            key = tool.scope, name
            previous, timestamp = declarations.get(key, (server, tool.end))
            declarations[key] = (
                server if previous == server else None,
                min(timestamp, tool.end),
            )

    correlate_tools(project, tools, declarations, outcomes, require_evidence=require_evidence)
    for tool, outcome, command in zip(tools, outcomes, commands, strict=True):
        derived = {}
        if command and outcome not in ("blocked", "cancelled"):
            # A later HTTP success describes the wrapper, not the inner command.
            if outcome != "error":
                outcome = command.outcome
            if outcome in ("error", "unknown"):
                derived[COMMAND_OUTCOME] = outcome
            elif (
                command.exit_code == 0
                and tool.attributes.get("pilot.tool.outcome") in ("unknown", "")
            ):
                # Ingestion preserves the original attribute, even when it is empty.
                derived[COMMAND_OUTCOME] = "ok"
            if (
                command.exit_code is not None
                and command.outcome == outcome
                and "code.tool.exit_code" not in tool.attributes
            ):
                derived["code.tool.exit_code"] = str(command.exit_code)
        elif outcome == "error" and (exit_code := _transport_exit(tool.attributes)):
            derived["code.tool.exit_code"] = str(exit_code)
        if outcome != "unknown":
            derived["pilot.tool.outcome"] = outcome
        if outcome in ("error", "cancelled", "blocked") and not tool.attributes.get(
            "error.type"
        ):
            derived["error.type"] = f"tool.{outcome}"
        identity = _identity(tool, declarations)
        if identity and outcome not in ("cancelled", "blocked"):
            server, name, source = identity
            if _identifier(server) and "__" not in server and _identifier(name):
                derived.update(
                    {
                        "agentic.tool.type": "mcp",
                        "agentic.tool.raw_name": f"mcp__{server}__{name}",
                        "agentic.tool.name": f"{server}.{name}",
                        "mcp.server_id": server,
                        "mcp.tool_name": name,
                        "pilot.mcp.source": source,
                    }
                )
        yield derived
