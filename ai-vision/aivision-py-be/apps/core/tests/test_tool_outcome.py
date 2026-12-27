import json
from unittest import TestCase

from apps.core.trace_query.semantics.tool_outcome import tool_span_outcome


def script_output(*values):
    header = {"type": "text", "content": "Script completed\nWall time 0.2 seconds\nOutput:\n"}
    return [header, *({"type": "text", "content": json.dumps(value)} for value in values)]


class ScriptToolOutcomeTests(TestCase):
    def test_inner_tool_failure_overrides_success_across_result_sources(self):
        for key in ("gen_ai.tool.call.result", "langfuse.observation.output", "output.value"):
            for failure in (
                {"exit_code": 7, "output": ""},
                {"isError": True, "content": [{"type": "text", "text": "unavailable"}]},
                {"is_error": True, "content": []},
            ):
                blocks = script_output({"exit_code": 0, "output": "ok"}, failure, {"isError": False, "content": []})
                with self.subTest(key=key, failure=failure):
                    span = {"attributes": {key: json.dumps(blocks)}, "status": {"code": "OK"}}
                    self.assertEqual(tool_span_outcome(span), "error")

    def test_only_direct_result_shapes_are_evidence(self):
        failure = {"isError": True, "content": []}
        for value in (
            {"exit_code": 0, "output": json.dumps(failure)},
            {"exit_code": True, "output": ""},
            {"exit_code": 1},
            {"isError": True},
            {"error": "example", "status": "failed"},
            {"content": [{"type": "text", "text": json.dumps(failure)}]},
            {"isError": False, "content": [], "structuredContent": failure},
            json.dumps(failure),
            "Error calling tool 'lookup': timeout",
            1,
        ):
            with self.subTest(value=value):
                span = {"attributes": {"gen_ai.tool.call.result": script_output(value)}}
                self.assertEqual(tool_span_outcome(span), "unknown")

    def test_no_inference_from_ordinary_text_or_incomplete_envelopes(self):
        blocks = script_output({"exit_code": 9, "output": ""})
        for result in (
            blocks[1:],
            [{"type": "text", "content": "log\n" + blocks[0]["content"]}, blocks[1]],
            [*blocks, {"type": "text"}],
            [*blocks, {"type": "text", "content": "x" * 1_048_576}],
            json.dumps(json.dumps(json.dumps(blocks))),
        ):
            span = {"attributes": {"gen_ai.tool.call.result": result}, "status": {"code": "OK"}}
            self.assertEqual(tool_span_outcome(span), "ok")


def tool_message(content):
    return json.dumps([{"role": "tool", "parts": [{"type": "text", "content": content}]}])


class ToolMessageOutcomeTests(TestCase):
    """Tool-role text messages whose wrapper states the exit status or failure."""

    def test_closing_exit_line_marks_non_zero_as_error(self):
        for content, expected in (
            ("[stderr]\nMARKER\n[exit code: 7]", "error"),
            ("(no output)\n[exit code: 0]", "ok"),
            ("AIV219-S03-TOOL-OK\n", "unknown"),
            ("[exit code: 0]", "ok"),
        ):
            with self.subTest(content=content):
                span = {"attributes": {"gen_ai.tool.call.result": tool_message(content)}}
                self.assertEqual(tool_span_outcome(span), expected)

    def test_transport_error_prefix_marks_mcp_failure_as_error(self):
        span = {
            "attributes": {
                "agentic.tool.type": "mcp",
                "gen_ai.tool.call.result": tool_message(
                    "Error: Error executing tool fail_business: ORDER_REJECTED by alpha"
                ),
            },
            "status": {"code": "UNSET"},
        }
        self.assertEqual(tool_span_outcome(span), "error")

    def test_plain_text_and_multi_part_messages_are_not_evidence(self):
        for result in (
            json.dumps([{"role": "assistant", "parts": [{"type": "text", "content": "Error: Error executing tool x: y"}]}]),
            json.dumps([{"role": "tool", "parts": [{"type": "text", "content": "done"}, {"type": "text", "content": "[exit code: 3]"}]}]),
            "Error: Error executing tool x: y",
            json.dumps([{"role": "tool", "parts": [{"type": "text", "content": "see [exit code: 7] above"}]}]),
        ):
            with self.subTest(result=result):
                span = {"attributes": {"gen_ai.tool.call.result": result}}
                self.assertEqual(tool_span_outcome(span), "unknown")

    def test_exec_command_failure_overrides_reported_success(self):
        failure = (
            'exec_command failed: CreateProcess { message: '
            '"Rejected(\\"Failed to create unified exec process: No such file or directory\\")" }'
        )
        for result in (
            failure,
            json.dumps([{"type": "text", "content": failure}]),
            json.dumps([
                {"type": "text", "content": "Wall time: 0.01 seconds\nOutput:"},
                {"type": "text", "content": failure},
            ]),
        ):
            with self.subTest(result=result):
                span = {
                    "attributes": {
                        "pilot.tool.outcome": "ok",
                        "gen_ai.tool.call.result": result,
                    },
                    "status": {"code": "OK"},
                }
                self.assertEqual(tool_span_outcome(span), "error")
        confirmed = {
            "attributes": {
                "pilot.tool.outcome": "ok",
                "gen_ai.tool.call.result": "completed",
            },
            "status": {"code": "UNSET"},
        }
        self.assertEqual(tool_span_outcome(confirmed), "ok")
        plain = {
            "attributes": {
                "gen_ai.tool.call.result": "log\nexec_command failed: not this tool",
            },
            "status": {"code": "UNSET"},
        }
        self.assertEqual(tool_span_outcome(plain), "unknown")
