"""Static Codex exec forms shared by command and Skill recognition."""

import json
import re
from typing import NamedTuple


COMMAND_OUTCOME = "aivision.codex.command_outcome"

_STATIC_EXEC_STRING = r'"(?:[^"\\\r\n]|\\.)*"'
_STATIC_EXEC_COMMAND_KEY = r'(?:cmd|command|"cmd"|"command")'
_STATIC_EXEC_OTHER_FIELD = (
    rf'(?!{_STATIC_EXEC_COMMAND_KEY}\s*:)(?:[A-Za-z_$][A-Za-z0-9_$]*|"[A-Za-z_$][A-Za-z0-9_$]*")'
    rf'\s*:\s*(?:{_STATIC_EXEC_STRING}|[0-9]+|true|false)'
)
STATIC_EXEC_CALL = (
    r'tools\.exec_command\s*\(\s*\{\s*'
    rf'(?:{_STATIC_EXEC_OTHER_FIELD}\s*,\s*)*{_STATIC_EXEC_COMMAND_KEY}\s*:\s*(?P<command>{_STATIC_EXEC_STRING})'
    rf'(?:\s*,\s*{_STATIC_EXEC_OTHER_FIELD})*\s*,?\s*\}}\s*\)'
)

_BINDING = re.compile(
    rf"const\s+(?P<name>[a-zA-Z_$][\w$]*)\s*=\s*await\s+{STATIC_EXEC_CALL}\s*;\s*",
    re.ASCII,
)
_PRINT = re.compile(r"text\s*\(\s*JSON\.stringify\s*\(\s*\{(.*)\}\s*\)\s*\)\s*;?", re.DOTALL)
_FIELD = re.compile(
    rf"\s*(command|output|stdout|exit_code)\s*:\s*({_STATIC_EXEC_STRING}|[a-zA-Z_$][\w$]*\.(?:output|exit_code))"
    r"\s*(?:,|\Z)",
    re.ASCII,
)


class CommandEvidence(NamedTuple):
    outcome: str
    exit_code: int | None = None


def projected_exit(source: object, result: dict) -> CommandEvidence | None:
    """Verify a direct projection of the last binding. Only a sole call proves success."""
    output = "stdout" if "stdout" in result else "output"
    code = result["exit_code"]
    if (
        not isinstance(source, str)
        or len(source) > 16_384
        or not isinstance(result[output], str)
        or not isinstance(result["command"], str)
        or not result["command"].strip()
        or type(code) is not int
        or abs(code) > 2**53 - 1
    ):
        return None

    source = source.strip()
    call = _BINDING.match(source)
    if not call:
        return None
    while following := _BINDING.match(source, call.end()):
        call = following
    printed = _PRINT.fullmatch(source, call.end())
    if not printed:
        return None
    try:
        if json.loads(call["command"]) != result["command"]:
            return None
    except ValueError:
        return None

    # Consume each field once, in any order. Reject literals in place of
    # result references, mixed bindings, duplicate keys and extra expressions.
    expected = {
        "command": call["command"],
        output: call["name"] + ".output",
        "exit_code": call["name"] + ".exit_code",
    }
    fields = printed[1].strip()
    while fields:
        field = _FIELD.match(fields)
        if not field or expected.pop(field[1], None) != field[2]:
            return None
        fields = fields[field.end():]
    if expected:
        return None
    if call.start() == 0:
        return CommandEvidence("error" if code else "ok", code)
    return CommandEvidence("error" if code else "unknown")
