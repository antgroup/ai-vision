import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import SkillConfig, Space
from apps.core.tests.helpers import (
    SpaceKeyTestCase,
    create_local_user,
    create_test_space_member,
)
from apps.core.trace_query.langfuse.provider import LangfuseTraceProvider
from apps.core.trace_query.semantics.observations import timestamp_ns
from apps.core.trace_query.semantics.skill_recognition import (
    _native_skill_name,
    trace_skill_tag_changes,
)
from apps.core.trace_query.service import TraceQueryService
from apps.core.trace_query.signoz.provider import SignozTraceProvider
from apps.core.trace_query.types import SpanBatchQuery, TraceQueryServiceError
from apps.core.views.labs_skill import (
    _sanitize_incoming,
    _scan_skill_window,
    _skill_span_info,
)

TOOL = {"gen_ai.span.kind": "TOOL"}


class SkillSpanInfoTests(SimpleTestCase):
    def test_entry_recognition_requires_a_complete_file_operand(self):
        path = "skills/.system/deploy/SKILL.md"
        for command in (
            f"cat {path}.bak",
            f"cat /tmp/not-{path}",
            f"cat /tmp/notes # ignored; cat {path}",
            f"cat /tmp/notes >{path}",
            f"grep -F {path} /tmp/notes",
            f"grep -e {path} /tmp/notes",
            f"sed '{path}' /tmp/notes",
            ["grep", "-F", path, "/tmp/notes"],
        ):
            with self.subTest(command=command):
                self.assertIsNone(_skill_span_info({"attributes": {
                    **TOOL, "gen_ai.tool.call.arguments": json.dumps({"command": command}),
                }}))
        for command in (f"grep -F needle {path}", ["cat", path]):
            with self.subTest(command=command):
                self.assertEqual(_skill_span_info({"attributes": {
                    **TOOL, "gen_ai.tool.call.arguments": json.dumps({"command": command}),
                }}), ("deploy", True))

    def test_window_parses_each_span_once_even_with_nested_skills(self):
        spans = [
            {
                "span_id": str(index),
                "parent_span_id": str(index - 1) if index else "",
                "attributes": {
                    "agentic.tool.type": "skill",
                    "agentic.tool.name": f"skill-{index % 2}",
                },
            }
            for index in range(50)
        ]
        with patch(
            "apps.core.views.labs_skill._skill_span_info", wraps=_skill_span_info
        ) as recognize:
            result = _scan_skill_window([{"trace_id": "trace", "spans": spans}], "codex")
        self.assertEqual(recognize.call_count, len(spans))
        self.assertEqual(result["overview"]["calls"], 50)
        self.assertEqual(sum(edge["calls"] for edge in result["relations"]), 49)

    def test_native_tool_type_wins(self):
        span = {
            "attributes": {
                **TOOL,
                "agentic.tool.type": "skill",
                "agentic.tool.name": "visualize",
                "agentic.tool.id": "skill-visualize",
            }
        }
        self.assertEqual(_skill_span_info(span), ("visualize", False))

    def test_aicoder_storage_columns_report_natively(self):
        span = {"attributes": {"agentic.skill.name": "deploy"}}
        self.assertEqual(_skill_span_info(span), ("deploy", False))

    def test_native_report_reads_gen_ai_skill_name_before_the_legacy_column(self):
        span = {
            "attributes": {
                **TOOL,
                "agentic.tool.type": "skill",
                "gen_ai.skill.name": "code-review",
                "agentic.skill.name": "legacy-name",
            }
        }
        self.assertEqual(_skill_span_info(span), ("code-review", False))
        self.assertEqual(_native_skill_name(span["attributes"]), "code-review")

    def test_wildcard_skill_names_are_ignored(self):
        for attributes in (
            {**TOOL, "agentic.tool.type": "skill", "agentic.tool.name": "*"},
            {**TOOL, "agentic.tool.type": "skill", "gen_ai.skill.name": "skills/*"},
            {"agentic.skill.name": "?"},
            {
                **TOOL,
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "load_skill",
                "gen_ai.skill.name": "*",
            },
        ):
            with self.subTest(attributes=attributes):
                self.assertIsNone(_skill_span_info({"attributes": attributes}))
                self.assertIsNone(_native_skill_name(attributes))

        fallback = {
            **TOOL,
            "agentic.tool.type": "skill",
            "agentic.tool.name": "*",
            "gen_ai.skill.name": "code-review",
        }
        self.assertEqual(
            _skill_span_info({"attributes": fallback}), ("code-review", False)
        )

    def test_file_attribution_span_is_not_a_skill_call(self):
        # Physical spans under a loaded Skill carry gen_ai.skill.name with a
        # builtin tool type: related files, never a second Skill call.
        attributes = {
            **TOOL,
            "gen_ai.skill.name": "data-retention",
            "gen_ai.skill.resource.name": "references/retention-policy.md",
            "agentic.skill.file.action": "read",
        }
        self.assertIsNone(_skill_span_info({"attributes": attributes}))
        self.assertIsNone(_native_skill_name(attributes))

    def test_plugin_reported_derived_boolean_is_preserved(self):
        span = {
            "attributes": {
                **TOOL,
                "agentic.tool.type": "skill",
                "agentic.tool.name": "weather",
                "agentic.tool.derived": True,
            }
        }
        self.assertEqual(_skill_span_info(span), ("weather", True))

    def test_derived_exec_shape(self):
        span = {
            "attributes": {
                **TOOL,
                "agentic.tool.call.arguments": "cat /root/.codex/skills/visualize/SKILL.md",
            }
        }
        self.assertEqual(_skill_span_info(span), ("visualize", True))

    def test_derived_loader_tool_takes_skill_name_from_its_name_argument(self):
        # A harness without a native Skill report loads Skills through a tool
        # named for the purpose and passes the Skill name as `name`.
        span = {
            "attributes": {
                **TOOL,
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "skill",
                "gen_ai.tool.call.arguments": json.dumps({"name": "skill-aiv219-alpha"}),
            }
        }
        self.assertEqual(_skill_span_info(span), ("skill-aiv219-alpha", True))
        for arguments in (
            json.dumps({"name": "../escape"}),
            json.dumps({"name": ["a", "b"]}),
            json.dumps({"command": "echo hello"}),
        ):
            span["attributes"]["gen_ai.tool.call.arguments"] = arguments
            with self.subTest(arguments=arguments):
                self.assertIsNone(_skill_span_info(span))
        span["attributes"]["gen_ai.tool.name"] = "bash"
        span["attributes"]["gen_ai.tool.call.arguments"] = json.dumps({"name": "skill-aiv219-alpha"})
        self.assertIsNone(_skill_span_info(span), "other tools ignore a bare name argument")

    def test_derived_read_file_shape_with_escaped_slashes(self):
        span = {
            "attributes": {
                **TOOL,
                "gen_ai.tool.call.name": "read_file",
                "gen_ai.tool.call.arguments": '{"file_path":"\\/skills\\/blog-post\\/SKILL.md"}',
            }
        }
        self.assertEqual(_skill_span_info(span), ("blog-post", True))
        span["attributes"]["gen_ai.tool.call.arguments"] = json.dumps(
            {"Path": json.dumps(r"C:\project\skills\blog-post\SKILL.md")}
        )
        self.assertEqual(_skill_span_info(span), ("blog-post", True))

    def test_derived_wrapped_and_compound_reader_commands(self):
        # Real production shapes: the reader program is not the first token
        # of the whole command text.
        for arguments in (
            '{"cmd":"/bin/zsh -lc \'cat /root/.codex/skills/visualize/SKILL.md\'"}',
            '{"cmd":"bash -lc \\"cat /root/.codex/skills/visualize/SKILL.md\\" >/tmp/skill.md; wc -l /tmp/skill.md"}',
            '{"cmd":"cat /root/.codex/skills/visualize/SKILL.md | grep -n foo"}',
        ):
            span = {
                "attributes": {**TOOL, "agentic.tool.call.arguments": arguments}
            }
            self.assertEqual(
                _skill_span_info(span), ("visualize", True), arguments
            )

    def test_non_reader_shell_text_never_derives(self):
        for arguments in (
            '{"cmd":"printf \'/skills/visualize/SKILL.md\'"}',
            '{"cmd":"node /skills/visualize/SKILL.md"}',
            '{"cmd":"find /skills/visualize -name SKILL.md -print"}',
            '{"cmd":"echo \\"a; cat /skills/visualize/SKILL.md\\""}',
            "echo \"a; cat /skills/visualize/SKILL.md\"",
            "# cat /skills/visualize/SKILL.md",
        ):
            span = {
                "attributes": {**TOOL, "agentic.tool.call.arguments": arguments}
            }
            self.assertIsNone(_skill_span_info(span), arguments)

    def test_writer_tool_shapes_never_derive(self):
        for tool_name in ("write_file", "edit", "apply_patch"):
            span = {
                "attributes": {
                    **TOOL,
                    "gen_ai.tool.call.name": tool_name,
                    "gen_ai.tool.call.arguments": '{"file_path":"/skills/blog-post/SKILL.md"}',
                }
            }
            self.assertIsNone(_skill_span_info(span), tool_name)

    def test_writer_tool_name_aliases_never_derive(self):
        for key in (
            "gen_ai.tool.call.name",
            "agentic.tool.raw_name",
            "agentic.tool.name",
            "gen_ai.tool.name",
        ):
            for tool_name in (
                "write",
                "write_file",
                "writefile",
                "edit",
                "edit_file",
                "apply_patch",
                "multi_edit",
                "create_file",
                "notebook_edit",
                "str_replace",
            ):
                with self.subTest(key=key, tool_name=tool_name):
                    span = {
                        "attributes": {
                            **TOOL,
                            key: tool_name,
                            "gen_ai.tool.call.arguments": json.dumps(
                                {
                                    "path": "/skills/deploy/SKILL.md",
                                    "content": "# Updated instructions",
                                }
                            ),
                        }
                    }
                    self.assertIsNone(_skill_span_info(span))

    def test_producer_writer_shapes_never_derive(self):
        for display_name in ("write", "tool write"):
            span = {
                "attributes": {
                    **TOOL,
                    "gen_ai.tool.name": display_name,
                    "agentic.tool.type": "builtin",
                    "agentic.tool.name": "write",
                    "agentic.tool.raw_name": "write",
                    "gen_ai.tool.call.arguments": json.dumps(
                        {
                            "path": "/skills/deploy/SKILL.md",
                            "content": "# Updated instructions",
                        }
                    ),
                }
            }
            self.assertIsNone(_skill_span_info(span), display_name)

    def test_producer_reader_shape_still_derives(self):
        span = {
            "attributes": {
                **TOOL,
                "gen_ai.tool.name": "read",
                "agentic.tool.type": "builtin",
                "agentic.tool.name": "read",
                "agentic.tool.raw_name": "read",
                "gen_ai.tool.call.arguments": '{"path":"/skills/deploy/SKILL.md"}',
            }
        }
        self.assertEqual(_skill_span_info(span), ("deploy", True))

    def test_unrelated_reader_does_not_turn_a_skill_mention_into_usage(self):
        for command in (
            "echo /skills/deploy/SKILL.md; cat README.md",
            "printf /skills/deploy/SKILL.md | head -n 1",
            "cat README.md; echo /skills/deploy/SKILL.md",
        ):
            span = {
                "attributes": {
                    **TOOL,
                    "gen_ai.tool.call.arguments": json.dumps({"cmd": command}),
                }
            }
            self.assertIsNone(_skill_span_info(span), command)

    def test_name_comes_from_the_reader_instead_of_an_earlier_mention(self):
        span = {
            "attributes": {
                **TOOL,
                "gen_ai.tool.call.arguments": json.dumps(
                    {
                        "cmd": "echo /skills/wrong/SKILL.md; cat /skills/real/SKILL.md",
                    }
                ),
            }
        }
        self.assertEqual(_skill_span_info(span), ("real", True))

    def test_middleware_narration_never_matches(self):
        span = {
            "attributes": {
                "gen_ai.span.kind": "CHAIN",
                "gen_ai.tool.call.arguments": "SkillsMiddleware lists skills/x/SKILL.md",
            }
        }
        self.assertIsNone(_skill_span_info(span))

    def test_tool_result_is_never_evidence(self):
        span = {
            "attributes": {
                **TOOL,
                "agentic.tool.call.result": "271",
                "agentic.skill.output": "/skills/blog-post/SKILL.md",
            }
        }
        self.assertIsNone(_skill_span_info(span))

    def test_directory_listing_is_not_a_call(self):
        span = {
            "attributes": {
                "skills_metadata": '[{"name":"blog-post","description":"write"}]'
            }
        }
        self.assertIsNone(_skill_span_info(span))

    # Turn 11/15 reuse shape: codex replays the user message carrying its
    # skill badge link into the LLM span's input messages.
    INPUT_MESSAGES = (
        '[{"role":"user","content":"[$visualize:visualize]('
        "/Users/sunchong/.codex/plugins/cache/openai-bundled/visualize/1.0.49"
        '/skills/visualize/SKILL.md) 做一个交互式数据可视化 demo"}]'
    )

    def test_host_invocation_link_in_llm_input_messages_is_not_a_call(self):
        # A chat turn is not a skill invocation: the user message merely
        # carries the host's skill badge link (appearance), while the
        # SKILL.md read on a TOOL span is the usage evidence (execution).
        # Recognizing the turn would double-count one @-mention beside its
        # own read span.
        span = {
            "attributes": {
                "gen_ai.span.kind": "LLM",
                "gen_ai.input.messages": self.INPUT_MESSAGES,
            }
        }
        self.assertIsNone(_skill_span_info(span))

    # Plugin-inferred invocations carry no command text in their arguments,
    # so the platform cannot re-judge them; the same event re-enters through
    # the gated shape branch on the exec TOOL span instead.
    FALLBACK_ARGUMENTS = (
        '{"skill":"visualize","invocation":"$visualize",'
        '"source":"command_path_fallback","byte_range":null}'
    )

    def test_fallback_native_span_is_not_usage(self):
        span = {
            "attributes": {
                **TOOL,
                "agentic.tool.type": "skill",
                "agentic.tool.name": "visualize",
                "gen_ai.tool.call.arguments": self.FALLBACK_ARGUMENTS,
            }
        }
        self.assertIsNone(_skill_span_info(span))

    def test_semantic_native_sources_stay_authoritative(self):
        for arguments in (
            '{"skill":"visualize","source":"codex_text_element"}',
            '{"skill":"visualize","source":"legacy_markdown"}',
            None,
            "[REDACTED]",
            "cat /root/.codex/skills/visualize/SKILL.md",
        ):
            span = {
                "attributes": {
                    **TOOL,
                    "agentic.tool.type": "skill",
                    "agentic.tool.name": "visualize",
                    **(
                        {"gen_ai.tool.call.arguments": arguments}
                        if arguments is not None
                        else {}
                    ),
                }
            }
            self.assertEqual(
                _skill_span_info(span), ("visualize", False), arguments
            )

    def test_redirect_onto_skill_md_is_not_usage(self):
        for arguments in (
            '{"cmd":"cat > /root/.codex/skills/visualize/SKILL.md"}',
            '{"cmd":"cat >> /root/.codex/skills/visualize/SKILL.md"}',
            '{"cmd":"cat >\'/root/.codex/skills/visualize/SKILL.md\'"}',
            '{"cmd":"sed -i \'s/a/b/\' /root/.codex/skills/visualize/SKILL.md"}',
            '{"cmd":"echo x > /root/.codex/skills/visualize/SKILL.md"}',
        ):
            span = {
                "attributes": {**TOOL, "agentic.tool.call.arguments": arguments}
            }
            self.assertIsNone(_skill_span_info(span), arguments)

    def test_reading_then_redirecting_elsewhere_still_counts(self):
        for arguments in (
            '{"cmd":"cat /root/.codex/skills/visualize/SKILL.md > /tmp/copy.md"}',
            '{"cmd":"cat /root/.codex/skills/visualize/SKILL.md 2>/tmp/err.log"}',
            '{"cmd":"head -n 20 /root/.codex/skills/visualize/SKILL.md"}',
        ):
            span = {
                "attributes": {**TOOL, "agentic.tool.call.arguments": arguments}
            }
            self.assertEqual(
                _skill_span_info(span), ("visualize", True), arguments
            )


def _trace(trace_id: str, spans: list[dict]) -> dict:
    return {"trace_id": trace_id, "spans": spans}


def _skill_span(
    span_id: str, parent: str, name: str, start_offset_ms: int = 0
) -> dict:
    start = 1_792_108_800_000_000_000 + start_offset_ms * 1_000_000
    return {
        "span_id": span_id,
        "parent_span_id": parent,
        "trace_id": "t",
        "attributes": {
            **TOOL,
            "gen_ai.tool.call.name": "read_file",
            "agentic.tool.call.arguments": f'{{"file_path":"/skills/{name}/SKILL.md"}}',
        },
        "status": {"code": "OK"},
        "start_time_unix_nano": start,
        "end_time_unix_nano": start + 100_000_000,
    }


def _native_skill_span(
    span_id: str,
    parent: str,
    name: str,
    duration_ms: int = 500,
    arguments: str | None = None,
) -> dict:
    attributes = {
        **TOOL,
        "agentic.tool.type": "skill",
        "agentic.tool.name": name,
    }
    if arguments is not None:
        attributes["gen_ai.tool.call.arguments"] = arguments
    return {
        "span_id": span_id,
        "parent_span_id": parent,
        "trace_id": "t",
        "attributes": attributes,
        "status": {"code": "OK"},
        "start_time_unix_nano": 1_792_108_800_000_000_000,
        "end_time_unix_nano": 1_792_108_800_000_000_000 + duration_ms * 1_000_000,
    }


def _linked_skill_load(read: dict, *, gap_ms: int = 2) -> dict:
    marker = _native_skill_span("load", "root", "weather", duration_ms=0)
    marker["attributes"]["agentic.tool.derived"] = True
    start = read["end_time_unix_nano"] + gap_ms * 1_000_000
    marker.update(
        start_time_unix_nano=start,
        end_time_unix_nano=start,
        links=[{"trace_id": read["trace_id"], "span_id": read["span_id"]}],
    )
    return marker


def _openclaw_skill_pair(arguments: str, *, name: str = "weather") -> tuple[dict, dict]:
    read = _skill_span("read", "root", name)
    read["attributes"] = {
        **TOOL,
        "gen_ai.tool.name": "read",
        "gen_ai.tool.call.id": "call-1",
        "gen_ai.tool.call.arguments": arguments,
        "agentic.tool.type": "builtin",
        "agentic.tool.duration_ms": 12,
    }
    marker = _linked_skill_load(read)
    marker["attributes"].update({
        "gen_ai.tool.name": "Skill",
        "gen_ai.tool.call.id": "skill-load-call-1",
        "agentic.tool.raw_name": "read",
        "agentic.tool.name": name,
    })
    return read, marker


class ScanSkillWindowTests(SimpleTestCase):
    def test_openclaw_uses_catalog_name_and_keeps_the_physical_read(self):
        for arguments in (
            '{"path":"/workspace/skills/atc-cli/SKILL.md"}',
            '{"path":"/workspace/playbooks/atc/SKILL.md"}',
            "[REDACTED]",
        ):
            with self.subTest(arguments=arguments):
                read, marker = _openclaw_skill_pair(arguments, name="atc")
                result = _scan_skill_window([_trace("t", [marker, read])], "OpenClaw")
                self.assertEqual([skill["name"] for skill in result["skills"]], ["atc"])
                call, = result["skills"][0]["recentCalls"]
                self.assertEqual((call["spanId"], call["durationMs"]), ("read", 12))
                self.assertEqual(read["attributes"]["gen_ai.tool.call.arguments"], arguments)

    def test_openclaw_requires_the_matching_source_call_and_successful_read(self):
        for invalid_read in ("id", "tool", "status"):
            with self.subTest(invalid_read=invalid_read):
                read, marker = _openclaw_skill_pair("[REDACTED]")
                if invalid_read == "id":
                    read["attributes"]["gen_ai.tool.call.id"] = "other"
                elif invalid_read == "tool":
                    read["attributes"]["gen_ai.tool.name"] = "edit"
                else:
                    read["status"]["code"] = "ERROR"
                result = _scan_skill_window([_trace("t", [read, marker])], "OpenClaw")
                self.assertEqual([call["spanId"] for call in result["skills"][0]["recentCalls"]], ["load"])

    def test_signoz_source_lookup_fetches_only_requested_spans_in_scope(self):
        read, _ = _openclaw_skill_pair("[REDACTED]")
        read["resource"] = {"aivision.space.id": "space", "aivision.agent.id": "agent"}
        query = SpanBatchQuery(
            SimpleNamespace(uuid="space", type=2), None,
            {"agent_uuid": "agent", "from": 1792177200000, "to": 1792180800000}, "t", ["read"],
        )
        provider = SignozTraceProvider()
        client = Mock()
        with patch.object(provider, "_context", return_value=(client, {"agent_product_filter": "openclaw"})):
            client.post.return_value = {"spans": [read]}
            self.assertEqual(provider.get_skill_source_spans(query), {"spans": [read]})
            client.post.assert_called_once_with("/api/v1/ai-vision/spans/batch?media_view=1", payload={
                "space_id": "space", "agent_product": "openclaw", "from": 1792177200000,
                "to": 1792180800000, "trace_id": "t", "span_ids": ["read"],
            })
            for resource in (
                {"aivision.space.id": "other", "aivision.agent.id": "agent"},
                {"aivision.space.id": "space", "aivision.agent.id": "other"},
            ):
                with self.subTest(resource=resource):
                    client.post.return_value = {"spans": [{**read, "resource": resource}]}
                    with self.assertRaises(TraceQueryServiceError) as raised:
                        provider.get_skill_source_spans(query)
                    self.assertEqual(raised.exception.code, 3019)

    def test_linked_skill_load_merges_with_only_its_source_read(self):
        read = _skill_span("read", "root", "weather")
        independent = _skill_span("independent", "root", "weather", 1000)
        for gap_ms in (0, 2):
            with self.subTest(gap_ms=gap_ms):
                marker = _linked_skill_load(read, gap_ms=gap_ms)
                marker["links"] = [{"traceId": "t", "spanId": "read"}]
                result = _scan_skill_window(
                    [_trace("t", [marker, read, independent])], "OpenClaw"
                )
                skill = result["skills"][0]
                self.assertEqual(skill["calls"], 2)
                self.assertEqual(
                    [call["spanId"] for call in skill["recentCalls"]],
                    ["independent", "read"],
                )

    def test_linked_skill_load_does_not_merge_with_an_unrelated_overlapping_read(self):
        read = _skill_span("read", "root", "weather")
        for link in (
            {"trace_id": "other", "span_id": "read"},
            {"trace_id": "t", "span_id": "missing"},
        ):
            with self.subTest(link=link):
                marker = _linked_skill_load(read, gap_ms=-1)
                marker["links"] = [link]
                result = _scan_skill_window([_trace("t", [read, marker])], "OpenClaw")
                self.assertEqual(result["overview"]["calls"], 2)

    def test_linked_skill_load_does_not_replace_failed_or_different_skill_reads(self):
        failed = _skill_span("failed", "root", "weather")
        failed["status"] = {"code": "ERROR"}
        other = _skill_span("other", "root", "another-skill")
        for read, calls, failures in ((failed, 1, 1), (other, 2, 0)):
            with self.subTest(read=read["span_id"]):
                marker = _linked_skill_load(read)
                result = _scan_skill_window([_trace("t", [read, marker])], "OpenClaw")
                self.assertEqual(result["overview"]["calls"], calls)
                self.assertEqual(result["overview"]["failedReads"], failures)

    def test_opencode_loader_history_uses_original_span_and_keeps_independent_command(self):
        loader = _native_skill_span("loader", "root", "weather")
        loader["attributes"].update({
            "gen_ai.tool.name": "sKiLl",
            "gen_ai.tool.call.id": "call-loader",
            "gen_ai.tool.call.arguments": "[REDACTED]",
            "gen_ai.tool.call.result": "[REDACTED]",
            "agentic.tool.raw_name": "sKiLl",
            "agentic.tool.id": "call-loader",
        })
        failed = _native_skill_span("denied", "root", "skill")
        failed["attributes"].update({
            "gen_ai.tool.name": "skill",
            "agentic.tool.type": "builtin",
            "gen_ai.tool.call.arguments": '{"name":"weather"}',
        })
        failed["status"] = {"code": "ERROR", "message": "Permission denied"}
        command = _native_skill_span("command", "root", "weather")
        command["attributes"].update({
            "gen_ai.tool.name": "skill weather",
            "gen_ai.tool.call.id": "skill__command-message",
            "agentic.tool.id": "skill__weather",
        })

        for spans, expected_ids in (
            ([loader, loader, failed], {"loader"}),
            ([command], {"command"}),
            ([loader, command, failed], {"loader", "command"}),
        ):
            with self.subTest(expected_ids=expected_ids):
                result = _scan_skill_window([_trace("t", spans)], "OpenCode")
                self.assertEqual(result["overview"]["calls"], len(expected_ids))
                [skill] = result["skills"]
                self.assertEqual(skill["name"], "weather")
                self.assertEqual({call["spanId"] for call in skill["recentCalls"]}, expected_ids)
                self.assertEqual(trace_skill_tag_changes(spans), (["skill:weather"], set()))

    def test_framework_execute_tool_uses_outcomes_without_a_tool_kind(self):
        span = _skill_span("framework-read", "root", "deploy")
        span["attributes"] = {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "read_file",
            "gen_ai.tool.call.arguments": '{"file_path":"/skills/deploy/SKILL.md"}',
        }
        relay = "langchain_core.messages.tool.ToolMessage"
        for product, status, output, expected in (
            ("Deep Agents", "OK", "# Deploy", "ok"),
            ("Deep Agents", "ERROR", "Denied", "error"),
            ("NeMo Relay", "UNSET", {"__nv_pydantic__": relay, "data": {"status": "success"}}, "ok"),
            ("NeMo Relay", "UNSET", {"__nv_pydantic__": relay, "data": {"status": "error"}}, "error"),
        ):
            with self.subTest(product=product, expected=expected):
                span["status"] = {"code": status}
                span["attributes"]["gen_ai.tool.call.result"] = json.dumps(output)
                result = _scan_skill_window([_trace("t", [span])], product)
                self.assertEqual(result["overview"]["calls"], int(expected == "ok"))
                self.assertEqual(result["overview"]["failedReads"], int(expected == "error"))
                [history] = result["skills"][0]["recentCalls"]
                self.assertEqual((history["spanId"], history["status"]), ("framework-read", expected))
                self.assertEqual(
                    trace_skill_tag_changes([span]), (["skill:deploy"] if expected == "ok" else [], set())
                )

        for status in ("success", "error"):
            with self.subTest(normalized_tool_message=status):
                span["status"] = {"code": "UNSET"}
                span["attributes"].update({
                    "gen_ai.tool.call.result": "Raw content",
                    "output.value": json.dumps({
                        "type": "tool", "data": {"status": status, "content": "Raw content"},
                    }),
                })
                result = _scan_skill_window([_trace("t", [span])], "Deep Agents")
                self.assertEqual(result["overview"]["calls"], int(status == "success"))
                self.assertEqual(result["overview"]["failedReads"], int(status == "error"))
                self.assertEqual(trace_skill_tag_changes([span]), (["skill:deploy"] if status == "success" else [], set()))
        span["attributes"].pop("output.value")
        result = _scan_skill_window([_trace("t", [span])], "Deep Agents")
        self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (0, 0))
        self.assertEqual(trace_skill_tag_changes([span]), ([], set()))

    def test_path_arguments_require_a_reader_and_a_tool_span(self):
        for attrs in (
            {**TOOL, "gen_ai.tool.call.name": "stat"},
            TOOL,
            {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.call.name": "write_file"},
            {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.call.name": "read_file",
                "agentic.skill.file.action": "execute",
            },
            {"gen_ai.span.kind": "CHAIN", "gen_ai.tool.call.name": "read_file"},
        ):
            with self.subTest(attrs=attrs):
                span = _skill_span("not-reader", "root", "deploy")
                span["attributes"] = {
                    **attrs,
                    "gen_ai.tool.call.arguments": '{"filePath":"/skills/deploy/SKILL.md"}',
                }
                result = _scan_skill_window([_trace("t", [span])], "test")
                self.assertEqual(result["overview"]["calls"], 0)
                self.assertEqual(trace_skill_tag_changes([span]), ([], set()))

    def test_read_receipt_requires_matching_path_and_complete_file_envelope(self):
        span = _skill_span("receipt", "root", "deploy")
        path = "/var/tmp/skills/deploy/SKILL.md"
        receipt = f"<path>/private{path}</path>\n<type>file</type>\n<content>\n1: Deploy\n</content>"
        for text, status, calls in (
            (receipt, "UNSET", 1),
            (receipt.replace("deploy", "another"), "UNSET", 0),
            (receipt[:-2], "UNSET", 0),
            (receipt, "ERROR", 0),
        ):
            span["status"] = {"code": status}
            span["attributes"] = {
                **TOOL,
                "gen_ai.tool.name": "read",
                "gen_ai.tool.call.arguments": json.dumps({"file_path": path}),
                "gen_ai.tool.call.result": json.dumps(
                    [{"role": "tool", "parts": [{"type": "text", "content": text}]}]
                ),
            }
            result = _scan_skill_window([_trace("t", [span])], "generic")
            self.assertEqual(result["overview"]["calls"], calls)
            if calls:
                self.assertEqual(result["overview"]["reportedStatusCalls"], 1)

    def test_opencode_native_read_uses_file_path_in_history_and_trace_tags(self):
        span = _skill_span("opencode-read", "root", "deploy")
        span["attributes"] = {
            **TOOL,
            "gen_ai.tool.call.name": "read",
            "gen_ai.tool.call.arguments": '{"filePath":"/project/.agents/skills/deploy/SKILL.md"}',
            "gen_ai.tool.call.result": (
                "# Troubleshooting\n3: cat: /project/.agents/skills/deploy/SKILL.md: No such file or directory"
            ),
        }
        result = _scan_skill_window([_trace("t", [span])], "OpenCode")
        self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (1, 0))
        [skill] = result["skills"]
        [history] = skill["recentCalls"]
        self.assertEqual((skill["name"], history["spanId"], history["status"]), ("deploy", "opencode-read", "ok"))
        self.assertEqual(trace_skill_tag_changes([span]), (["skill:deploy"], set()))
        span["status"] = {"code": "ERROR", "message": "Denied"}
        result = _scan_skill_window([_trace("t", [span])], "OpenCode")
        self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (0, 1))
        self.assertEqual(trace_skill_tag_changes([span]), ([], set()))

    def test_opencode_bash_requires_the_reported_exit_and_a_reader_that_ran(self):
        command = "cat skills/deploy/SKILL.md"
        for args, exit_code, status, calls, failures in (
            (command, None, "OK", 0, 0),
            (command, 0, "OK", 1, 0),
            (command, "0", "UNSET", 1, 0),
            (command, False, "OK", 0, 0),
            (command, -1, "OK", 0, 1),
            (command, 0, "ERROR", 0, 1),
            (f"set -e; {command}", 0, "OK", 1, 0),
            (f"set -e\n{command}", 0, "OK", 1, 0),
            (f"set -e; {command}", None, "OK", 0, 0),
            (f"set -e; {command} || true", 0, "OK", 0, 0),
            (f"set -e; true || {command}", 0, "OK", 0, 0),
            (f"set -e; {command}; true", 0, "OK", 0, 0),
            (f"set --; {command}", 0, "OK", 0, 0),
            (f"true || {command}", 0, "OK", 0, 0),
        ):
            with self.subTest(args=args, exit_code=exit_code, status=status):
                span = _skill_span("bash", "root", "deploy")
                span["status"] = {"code": status}
                span["attributes"] = {
                    **TOOL,
                    "gen_ai.tool.name": "bash",
                    "gen_ai.tool.call.arguments": json.dumps({"command": args}),
                    "gen_ai.tool.call.result": "# Deploy",
                    "code.tool.exit_code": exit_code,
                }
                result = _scan_skill_window([_trace("t", [span])], "OpenCode")
                self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (calls, failures))
                if calls:
                    [history] = result["skills"][0]["recentCalls"]
                    self.assertEqual((history["spanId"], history["status"]), ("bash", "ok"))
                self.assertEqual(trace_skill_tag_changes([span]), (["skill:deploy"] if calls else [], set()))

    def test_opencode_redacted_failure_requires_attribution_to_the_entry_reader(self):
        reader = "cat skills/deploy/SKILL.md 2>/dev/null"
        for command, expected in (
            (reader, 1),
            (f"set -e; {reader}", 1),
            (f"set -e\n{reader}", 1),
            (f"set -e && {reader}", 1),
            (f"sh -c 'set -e; {reader}'", 1),
            (f"set -e; sh -c 'set -e; {reader}'", 1),
            (f"set -e; false; {reader}", 0),
            (f"cd /missing && {reader}", 0),
            (f"set -e; cd /missing && {reader}", 0),
            (f"cd /missing && sh -c 'set -e; {reader}'", 0),
            (f"set -e; {reader} || false", 0),
            (f"set -e; {reader}; false", 0),
        ):
            with self.subTest(command=command):
                span = _skill_span("physical-read", "root", "deploy")
                span["status"] = {"code": "ERROR"}
                span["attributes"] = {
                    **TOOL,
                    "gen_ai.tool.name": "bash",
                    "gen_ai.tool.call.arguments": json.dumps({"command": command}),
                    "gen_ai.tool.call.result": "[REDACTED]",
                    "code.tool.exit_code": 1,
                }
                result = _scan_skill_window([_trace("t", [span])], "OpenCode")
                self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (0, expected))
                if expected:
                    [history] = result["skills"][0]["recentCalls"]
                    self.assertEqual((history["traceId"], history["spanId"], history["status"]), ("t", "physical-read", "error"))
                    self.assertTrue(history["failedRead"])
                else:
                    self.assertEqual(result["skills"], [])
                self.assertEqual(trace_skill_tag_changes([span]), ([], set()))

    def test_exit_zero_proves_only_a_standalone_or_guaranteed_final_read(self):
        path = "skills/deploy/SKILL.md"
        diagnostic = f"cat: {path}: No such file or directory"
        captured = f"Chunk ID: test\nWall time: 0.01 seconds\nProcess exited with code 0\nFinal output:\n# Troubleshooting\n{diagnostic}"
        for command, output, calls, failures in (
            (f"cat {path}", captured, 1, 0),
            (f"cat {path}", {"exit_code": 0, "output": json.dumps({"message": diagnostic})}, 1, 0),
            (f"cd . && cat {path}", captured, 1, 0),
            (f"cd . && cat {path};", captured, 1, 0),
            (f"cat {path};", captured, 1, 0),
            (f"tail -n 0 {path}", {"exit_code": 0}, 0, 0),
            (f"tail -c0 {path}", {"exit_code": 0}, 0, 0),
            (f"cd . && head --bytes=00 {path}", {"exit_code": 0}, 0, 0),
            (["tail", "-0", path], {"exit_code": 0}, 0, 0),
            (f"tail -n 1 {path}", captured, 1, 0),
            (f"cd . && cat {path}; # done", captured, 1, 0),
            (f"# prepare\ncd . && cat {path};\n# done", captured, 1, 0),
            (f"cd . && cat {path} 2>/dev/null", captured, 1, 0),
            (f"cat {path} 2>/dev/null; true", {"exit_code": 0, "stdout": "", "stderr": ""}, 0, 0),
            (f"cat {path} 2>/dev/null &", {"exit_code": 0}, 0, 0),
            (f"cat {path}; true", {"exit_code": 0}, 0, 0),
            (f"cat {path}", {"status": "completed"}, 0, 0),
            (f"cd . && cat {path};;", {"exit_code": 0}, 0, 0),
            (f"cd . && cat {path}; true", {"exit_code": 0}, 0, 0),
            (f"cd '.' && cat {path}", captured, 1, 0),
            (f'cd "project with spaces" && cat {path}', captured, 1, 0),
            (f"cd . && cat {path} # read entry", captured, 1, 0),
            (f"bash -c 'cd . && cat {path}'", captured, 1, 0),
            (f'bash -c "cd . && cat {path}"', captured, 1, 0),
            (f"cd . && # read entry\n\ncat {path}", captured, 1, 0),
            (["/bin/zsh", "-lc", f"cd . && cat {path}"], captured, 1, 0),
            (f"cd . && cat {path}", {"exit_code": 0}, 1, 0),
            (f"cd . && cat {path}", {"status": "completed"}, 0, 0),
            (f"cd . && cat {path}", {"exit_code": 1}, 0, 0),
            (f"exit 0 && cat {path}", {"exit_code": 0}, 0, 0),
            (f"cd . && cat {path} || true", {"exit_code": 0}, 0, 0),
            (f"false && cat {path}; true", {"exit_code": 0}, 0, 0),
            (f"cd . && cat {path} | true", {"exit_code": 0}, 0, 0),
            (f"bash -c 'true || cat {path}'", {"exit_code": 0}, 0, 0),
            (f'bash -c "cd . && cat {path} $extra"', {"exit_code": 0}, 0, 0),
            (f"cat {path} || true", f"Exit code: 0\nOutput:\n{diagnostic}", 0, 1),
            (f"cat {path} || true", [{"type": "input_text", "text": f"Exit code: 0\nOutput:\n{diagnostic}"}], 0, 1),
            (f"cat {path}", [{"type": "input_text", "text": captured}], 1, 0),
            (f"cd . && cat {path}", {"exit_code": 0, "stderr": diagnostic}, 0, 1),
        ):
            with self.subTest(command=command, output=output):
                span = _skill_span("read", "root", "deploy")
                span["status"] = {"code": "UNSET"}
                span["attributes"] = {
                    **TOOL,
                    "agentic.tool.raw_name": "exec_command",
                    "gen_ai.tool.call.arguments": json.dumps({"cmd": command}),
                    "gen_ai.tool.call.result": json.dumps(output),
                }
                for result_value in (json.dumps(output), output):
                    span["attributes"]["gen_ai.tool.call.result"] = result_value
                    result = _scan_skill_window([_trace("t", [span])], "Codex")
                    self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (calls, failures))
                    if calls:
                        [history] = result["skills"][0]["recentCalls"]
                        self.assertEqual((history["spanId"], history["status"]), ("read", "ok"))
                    self.assertEqual(trace_skill_tag_changes([span]), (["skill:deploy"] if calls else [], set()))

    def test_successful_shell_exit_does_not_mask_an_entry_failure_or_prove_execution(self):
        path = "/skills/deploy/SKILL.md"
        for command, stderr, failures in (
            (f"cat {path} || true", f"cat: {path}: No such file or directory", 1),
            (f"cat {path}; true", f"cat: {path}: No such file or directory", 1),
            (f"true || cat {path}", "", 0),
            (f"bash -lc 'false &&\ncat {path}'", "", 0),
        ):
            with self.subTest(command=command):
                span = _skill_span("read", "root", "deploy")
                span["attributes"].update({
                    "agentic.tool.raw_name": "exec_command",
                    "agentic.tool.call.arguments": json.dumps({"cmd": command}),
                    "gen_ai.tool.call.result": json.dumps({"exit_code": 0, "stderr": stderr}),
                })
                result = _scan_skill_window([_trace("t", [span])], "Codex")
                self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (0, failures))

    def test_static_codex_exec_wrapper_attributes_a_single_reader_failure(self):
        command = 'cmd: "sed -n \'1,220p\' /opt/skills/deploy/SKILL.md"'
        options = 'yield_time_ms: 10000, "workdir": "/tmp/a,b", tty: false'
        for source in (
            f"const result = await tools.exec_command({{{command}, {options}}}); text(result.output);",
            f"// Read the skill instructions.\n/* Load entry. */\n"
            f"const result = await tools.exec_command({{{options}, {command},}}); text(result.output);",
            f"text((await tools.exec_command({{{command}}})).output);",
            f"async function main() {{\n  return await tools.exec_command({{{command}}});\n}}",
            f"const {{output}} = await tools.exec_command({{{command}}}); text(output);",
            f"let {{ output }} = await tools.exec_command({{{options}, {command},}})\ntext(output)",
        ):
            with self.subTest(source=source):
                span = _native_skill_span("read", "root", "deploy")
                span["attributes"].update({
                    "agentic.tool.raw_name": "exec",
                    "agentic.tool.derived": True,
                    "gen_ai.tool.call.arguments": json.dumps(source),
                    "gen_ai.tool.call.result": "Exit code: 1\nOutput:\n",
                })
                result = _scan_skill_window([_trace("t", [span])], "Codex")
                self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (0, 1))
                self.assertEqual(trace_skill_tag_changes([span]), ([], {"skill:deploy"}))
                span["status"] = {"code": "UNSET"}
                for code in (0, 1):
                    span["attributes"]["gen_ai.tool.call.result"] = json.dumps([
                        {"type": "input_text", "text": f"Exit code: {code}\nOutput:\n"},
                    ])
                    result = _scan_skill_window([_trace("t", [span])], "Codex")
                    self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (1 - code, code))
                    [history] = result["skills"][0]["recentCalls"]
                    self.assertEqual((history["spanId"], history["status"]), ("read", "ok" if code == 0 else "error"))
                    tags = (["skill:deploy"], set()) if code == 0 else ([], {"skill:deploy"})
                    self.assertEqual(trace_skill_tag_changes([span]), tags)

        for source in (
            f"const {{output}} = await tools.exec_command({{{command} + suffix}}); text(output);",
            f"const {{output}} = await tools.exec_command({{{command}}}); await tools.exec_command({{cmd: 'true'}}); text(output);",
        ):
            with self.subTest(source=source):
                span = _native_skill_span("read", "root", "deploy")
                span["attributes"].update({
                    "agentic.tool.raw_name": "exec",
                    "agentic.tool.derived": True,
                    "gen_ai.tool.call.arguments": json.dumps(source),
                    "gen_ai.tool.call.result": "Exit code: 0\nOutput:\n",
                })
                result = _scan_skill_window([_trace("t", [span])], "Codex")
                self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (0, 0))
                self.assertEqual(trace_skill_tag_changes([span]), ([], {"skill:deploy"}))

        for fields in (
            f"yield_time_ms: timeout, {command}",
            f"...options, {command}",
            f'{command}, command: "true"',
            rf'"c\u006dd": "true", {command}',
        ):
            with self.subTest(fields=fields):
                self.assertIsNone(_skill_span_info({"attributes": {
                    **TOOL,
                    "agentic.tool.raw_name": "exec",
                    "gen_ai.tool.call.arguments": json.dumps(f"tools.exec_command({{{fields}}});"),
                }}))

    def test_codex_shell_failure_must_belong_to_a_single_skill_file_read(self):
        path = "/private/skills/deploy/SKILL.md"
        for command, expected in (
            (f"cat {path}; false", 0),
            (f"cat {path} /tmp/missing.txt", 0),
            (f"cat -- {path} -another-file", 0),
            (f"cat -- '{path}'", 1),
            (["/bin/zsh", "-lc", f"head -n 10 '{path}'"], 1),
        ):
            with self.subTest(command=command):
                span = _skill_span("read", "root", "deploy")
                span["attributes"].update({
                    "agentic.tool.raw_name": "exec_command",
                    "agentic.tool.call.arguments": json.dumps({"command": command}),
                })
                span["status"] = {"code": "ERROR"}
                result = _scan_skill_window([_trace("t", [span])], "Codex")
                self.assertEqual(result["overview"]["failedReads"], expected)

    def test_failed_codex_shell_read_is_discoverable_without_counting_as_a_call(self):
        span = _skill_span("read", "root", "missing")
        span["attributes"].update({
            "agentic.tool.raw_name": "exec_command",
            "agentic.tool.call.arguments": '{"cmd":"cat /private/skills/missing/SKILL.md"}',
            "gen_ai.tool.call.result": (
                "Chunk ID: cdx001\nWall time: 0.0001 seconds\n"
                "Process exited with code 1\nOriginal token count: 8\n"
                "Output:\ncat: /private/skills/missing/SKILL.md: No such file or directory\n"
            ),
        })

        for legacy_skill_label in (False, True):
            with self.subTest(legacy_skill_label=legacy_skill_label):
                if legacy_skill_label:
                    span["attributes"].update({
                        "agentic.tool.type": "skill", "agentic.tool.name": "missing",
                    })
                result = _scan_skill_window([_trace("t", [span])], "codex")
                skill = result["skills"][0]
                for stats in (result["overview"], skill):
                    self.assertEqual(stats["calls"], 0)
                    self.assertEqual(stats["failedReads"], 1)
                    self.assertEqual(stats["provenance"], {"inferred": 0, "reported": 0})
                    self.assertEqual(stats["errors"], 0)
                    self.assertEqual(stats["reportedStatusCalls"], 0)
                    self.assertEqual(stats["measuredCalls"], 0)
                    self.assertIsNone(stats["p95Ms"])
                self.assertIsNone(skill["lastSeen"])
                self.assertEqual(skill["sourceAgents"], ["codex"])
                [row] = skill["recentCalls"]
                self.assertEqual((row["traceId"], row["spanId"]), ("t", "read"))
                self.assertTrue(row["derived"])
                self.assertTrue(row["failedRead"])
                self.assertEqual(row["status"], "error")
                self.assertEqual(row["durationMs"], 100)
                self.assertNotIn("/private/", str(row))

    def test_failed_read_does_not_suppress_reported_error_or_create_relation(self):
        invocation = _native_skill_span("native", "root", "deploy")
        invocation["status"] = {"code": "ERROR", "message": "reported failure"}
        failed_read = _skill_span("failed", "native", "deploy", 50)
        failed_read["attributes"]["gen_ai.tool.call.result"] = '{"exit_code":1}'
        failed_child = _skill_span("child", "native", "weather", 60)
        failed_child["status"] = {"code": 2, "message": "cat: /private/skills/weather/SKILL.md"}

        result = _scan_skill_window([_trace("t", [invocation, failed_read, failed_child])], "codex")

        self.assertEqual(result["relations"], [])
        self.assertEqual(result["overview"]["calls"], 1)
        self.assertEqual(result["overview"]["errors"], 1)
        self.assertEqual(result["overview"]["failedReads"], 2)
        deploy = next(skill for skill in result["skills"] if skill["name"] == "deploy")
        self.assertEqual(deploy["p95Ms"], 500)
        self.assertEqual(deploy["recentCalls"][-1]["timestamp"], deploy["lastSeen"])
        self.assertEqual(deploy["recentCalls"][-1]["lastError"], "reported failure")
        self.assertNotIn("/private/", str(result))

    def test_codex_bash_recognizes_compact_failure_and_redacted_legacy_attempt(self):
        compact = _skill_span("compact", "root", "missing")
        compact["agent_product"] = "Codex"
        compact["attributes"].update({
            "agentic.tool.raw_name": "Bash",
            "agentic.tool.call.arguments": '{"command":"cat /tmp/skills/missing/SKILL.md"}',
            "gen_ai.tool.call.result": "Exit code: 1\nOutput:\nNo such file or directory",
        })
        redacted = _native_skill_span("redacted", "root", "private")
        redacted["agent_product"] = "Codex"
        redacted["attributes"].update({
            "agentic.tool.raw_name": "Bash",
            "agentic.tool.derived": True,
            "agentic.tool.call.arguments": '"[REDACTED]"',
            "gen_ai.tool.call.arguments": "[REDACTED]",
        })
        redacted["status"] = {"code": "ERROR"}
        no_payload = _native_skill_span("no-payload", "root", "no-payload")
        no_payload["agent_product"] = "Codex"
        no_payload["attributes"].update({
            "agentic.tool.raw_name": "Bash",
            "agentic.tool.derived": True,
        })
        no_payload["status"] = {"code": "ERROR"}
        truncated = _native_skill_span("truncated", "root", "truncated")
        truncated["agent_product"] = "Codex"
        truncated["attributes"].update({
            **no_payload["attributes"],
            "agentic.tool.name": "truncated",
            "gen_ai.tool.call.arguments": "[TRUNCATED]",
        })
        truncated["status"] = {"code": "ERROR"}
        unmarked = _native_skill_span("unmarked", "root", "attributed")
        unmarked["agent_product"] = "Codex"
        unmarked["attributes"].update({
            "agentic.tool.raw_name": "Bash",
            "gen_ai.tool.call.arguments": "[REDACTED]",
        })
        unmarked["status"] = {"code": "ERROR"}

        result = _scan_skill_window(
            [_trace("t", [compact, redacted, no_payload, truncated, unmarked])], ""
        )

        self.assertEqual(result["overview"]["calls"], 0)
        self.assertEqual(result["overview"]["errors"], 0)
        self.assertEqual(result["overview"]["failedReads"], 4)
        self.assertEqual(
            {skill["name"]: skill["recentCalls"][0]["failedRead"] for skill in result["skills"]},
            {
                "missing": True, "private": True, "no-payload": True,
                "truncated": True,
            },
        )

    def test_system_directory_reads_name_the_skill_in_both_collection_modes(self):
        # Codex bundles its own skills below an intermediate .system/ directory.
        path = "/Users/dev/.codex/skills/.system/demo/SKILL.md"
        span = _skill_span("read", "root", "demo")
        span["attributes"].update({
            "agentic.tool.type": "skill",
            "agentic.tool.name": "demo",
            "agentic.tool.derived": True,
            "agentic.tool.raw_name": "exec_command",
            "agentic.tool.call.arguments": json.dumps({"cmd": f"cat {path}"}),
            "gen_ai.tool.call.result": (
                f"Exit code: 1\nOutput:\ncat: {path}: No such file or directory"
            ),
        })

        # Full collection keeps the command and stderr; privacy redacts both.
        redacted = {
            "agentic.tool.call.arguments": "[REDACTED]",
            "gen_ai.tool.call.result": "[REDACTED]",
        }
        for attributes in ({}, redacted):
            with self.subTest(attributes=attributes):
                span["attributes"].update(attributes)
                span["status"] = {"code": "ERROR"} if attributes else {"code": "OK"}
                result = _scan_skill_window([_trace("t", [span])], "Codex")
                skill = result["skills"][0]
                for stats in (result["overview"], skill):
                    self.assertEqual(stats["calls"], 0)
                    self.assertEqual(stats["failedReads"], 1)
                [row] = skill["recentCalls"]
                self.assertEqual(row["name"], "demo")
                self.assertTrue(row["failedRead"])

        # The same command without a collector label derives from its shape.
        span["attributes"].pop("agentic.tool.type")
        span["attributes"].pop("agentic.tool.derived")
        span["attributes"]["gen_ai.tool.call.result"] = '{"exit_code":0}'
        span["attributes"]["agentic.tool.call.arguments"] = json.dumps({"cmd": f"cat {path}"})
        span["status"] = {"code": "OK"}
        result = _scan_skill_window([_trace("t", [span])], "Codex")
        self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (1, 0))
        self.assertEqual(result["skills"][0]["name"], "demo")

    def test_attached_head_tail_counts_keep_their_read_failure(self):
        path = "/private/skills/deploy/SKILL.md"
        for command in (
            f"head -20 {path}",
            f"head -n20 '{path}'",
            f"tail -c 5 {path}",
            f"tail --bytes=5 {path}",
            ["/bin/zsh", "-c", f"head -20 {path}"],
        ):
            with self.subTest(command=command):
                span = _skill_span("read", "root", "deploy")
                span["attributes"].update({
                    "agentic.tool.raw_name": "exec_command",
                    "agentic.tool.call.arguments": json.dumps({"command": command}),
                })
                span["status"] = {"code": "ERROR"}
                result = _scan_skill_window([_trace("t", [span])], "Codex")
                self.assertEqual(
                    (result["overview"]["calls"], result["overview"]["failedReads"]),
                    (0, 1),
                )

        for command in (f"head -q {path}", f"head -20 {path} /dev/null"):
            with self.subTest(command=command):
                span = _skill_span("read", "root", "deploy")
                span["attributes"].update({
                    "agentic.tool.raw_name": "exec_command",
                    "agentic.tool.call.arguments": json.dumps({"cmd": command}),
                })
                span["status"] = {"code": "ERROR"}
                result = _scan_skill_window([_trace("t", [span])], "Codex")
                self.assertEqual(
                    (result["overview"]["calls"], result["overview"]["failedReads"]),
                    (0, 0),
                )

    def test_shell_failure_binds_to_the_read_by_file_evidence_regardless_of_agent(self):
        existing = "/skills/deploy/SKILL.md"
        # Combined output does not establish which step succeeded or failed.
        succeeded = _skill_span("succeeded", "root", "deploy")
        succeeded["attributes"].update({
            "gen_ai.tool.call.name": "Bash",
            "agentic.tool.call.arguments": json.dumps({"command": f"cat {existing}; false"}),
            "gen_ai.tool.call.result": f"# deploy\nNote: see {existing} for details.",
        })
        succeeded["status"] = {"code": "ERROR", "message": "command failed"}
        result = _scan_skill_window([_trace("t", [succeeded])], "Claude Code")
        self.assertEqual(
            (result["overview"]["calls"], result["overview"]["failedReads"], result["overview"]["errors"]),
            (0, 0, 0),
        )

        # A non-shell reader tool still fails as a whole read.
        reader = _skill_span("reader", "root", "deploy")
        reader["attributes"]["gen_ai.tool.call.name"] = "Read"
        reader["status"] = {"code": "ERROR", "message": "File does not exist"}
        result = _scan_skill_window([_trace("t", [reader])], "Claude Code")
        self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (0, 1))

        missing = "/skills/missing/SKILL.md"
        no_such_file = f"cat: {missing}: No such file or directory"
        # Compound or multi-file commands: stderr names the file that failed.
        for command in (
            f"cat {missing} && printf done",
            f"cat {missing} /dev/null",
            f"cat {missing}; echo done",
        ):
            with self.subTest(command=command):
                span = _skill_span("compound", "root", "missing")
                span["attributes"].update({
                    "agentic.tool.type": "skill",
                    "agentic.tool.name": "missing",
                    "agentic.tool.raw_name": "exec_command",
                    "agentic.tool.call.arguments": json.dumps({"cmd": command}),
                    "gen_ai.tool.call.result": f"Exit code: 1\nOutput:\n{no_such_file}",
                })
                result = _scan_skill_window([_trace("t", [span])], "Codex")
                self.assertEqual(
                    (result["overview"]["calls"], result["overview"]["failedReads"]),
                    (0, 1),
                )
        # The same evidence inside a structured shell result names the file too.
        structured = _skill_span("structured", "root", "missing")
        structured["attributes"].update({
            "gen_ai.tool.call.name": "Bash",
            "agentic.tool.call.arguments": json.dumps({"command": f"cat {missing} /dev/null"}),
            "gen_ai.tool.call.result": json.dumps({"stderr": no_such_file, "exit_code": 1}),
        })
        result = _scan_skill_window([_trace("t", [structured])], "Claude Code")
        self.assertEqual(
            (result["overview"]["calls"], result["overview"]["failedReads"]),
            (0, 1),
        )

    def test_missing_duration_and_time_are_unknown_not_zero_or_epoch(self):
        span = _native_skill_span("missing", "root", "deploy")
        span.pop("start_time_unix_nano")
        span.pop("end_time_unix_nano")
        result = _scan_skill_window([_trace("t", [span])], "codex")
        skill = result["skills"][0]
        self.assertIsNone(skill["recentCalls"][0]["timestamp"])
        self.assertIsNone(skill["recentCalls"][0]["durationMs"])
        self.assertIsNone(skill["p50Ms"])
        self.assertIsNone(skill["lastSeen"])
        self.assertEqual(skill["measuredCalls"], 0)

    def test_compound_read_only_and_same_skill_fallback_reads(self):
        def shell_span(
            name: str,
            command: str,
            result: str,
            *,
            status: str = "OK",
            outcome: str | None = "ok",
        ) -> dict:
            span = _skill_span("read", "root", name)
            span["status"] = {"code": status}
            span["attributes"] = {
                **TOOL,
                "gen_ai.tool.name": "exec_command",
                "gen_ai.tool.call.arguments": json.dumps({"command": command}),
                "gen_ai.tool.call.result": result,
                "gen_ai.skill.name": name,
                **({"pilot.tool.outcome": outcome} if outcome else {}),
            }
            return span

        compound = shell_span(
            "ai-vision-frontend",
            "cd ~/.codex/worktrees/issue-219/ai-vision/ai-vision/vfe; "
            "head -15 ../.codex/skills/ai-vision-frontend/SKILL.md; "
            "sed -n '741,772p' src/components/traces-otel/SpanDetailPanel.tsx; "
            "rg 'relatedSkillOnly|relatedActions' src/i18n/locales/zh-CN.json | tail -9",
            "Chunk ID: 1\nWall time: 0.03 seconds\nProcess exited with code 0\nOutput:\n# skill",
        )
        result = _scan_skill_window([_trace("t", [compound])], "Codex")
        self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (1, 0))

        pwd_read = shell_span(
            "dws",
            "pwd && cat /Users/sunchong/.agents/skills/dws/SKILL.md",
            "Chunk ID: 2\nWall time: 0.01 seconds\nProcess exited with code 0\nOutput:\n# dws",
        )
        result = _scan_skill_window([_trace("t", [pwd_read])], "Codex")
        self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (1, 0))

        fallback_failed = shell_span(
            "dws",
            "cat /Users/sunchong/.agents/skills/dws/SKILL.md || "
            "cat /Users/sunchong/.codex/skills/dws/SKILL.md",
            'exec_command failed: CreateProcess { message: "No such file or directory" }',
        )
        result = _scan_skill_window([_trace("t", [fallback_failed])], "Codex")
        self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (0, 1))

        fallback_ok = shell_span(
            "dws",
            "cat /Users/sunchong/.agents/skills/dws/SKILL.md || "
            "cat /Users/sunchong/.codex/skills/dws/SKILL.md",
            "Chunk ID: 3\nWall time: 0.02 seconds\nProcess exited with code 0\nOutput:\n# dws",
        )
        result = _scan_skill_window([_trace("t", [fallback_ok])], "Codex")
        self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (1, 0))

        listing = shell_span(
            "ai-vision-frontend",
            "cd ~/.codex/worktrees/issue-219/ai-vision/ai-vision/vfe; "
            "ls ../.codex/skills/ai-vision-frontend/",
            "Chunk ID: 4\nWall time: 0.01 seconds\nProcess exited with code 0\nOutput:\nSKILL.md",
        )
        result = _scan_skill_window([_trace("t", [listing])], "Codex")
        self.assertEqual((result["overview"]["calls"], result["overview"]["failedReads"]), (0, 0))


    def test_recent_calls_sort_by_time_after_trace_grouping_and_deduplicate_ids(self):
        latest = _skill_span("latest", "root", "deploy", 1000)
        early = _skill_span("early", "root", "deploy", 100)
        middle = _skill_span("middle", "root", "deploy", 900)
        middle["trace_id"] = "other"
        result = _scan_skill_window([_trace("t", [latest, early]), _trace("other", [middle, middle])], "codex")
        self.assertEqual([call["spanId"] for call in result["skills"][0]["recentCalls"]], ["latest", "middle", "early"])
        self.assertEqual(result["skills"][0]["calls"], 3)


    def test_fractional_times_sort_numerically_and_unknown_times_stay_last(self):
        whole = _native_skill_span("whole", "root", "deploy")
        fractional = _native_skill_span("fractional", "root", "deploy")
        unknown = _native_skill_span("unknown", "root", "deploy")
        whole["start_time_unix_nano"] = "2026-10-27T00:00:00Z"
        fractional["start_time_unix_nano"] = "2026-10-27T00:00:00.500000Z"
        unknown.pop("start_time_unix_nano")
        result = _scan_skill_window([_trace("t", [whole, fractional, unknown])], "codex")
        skill = result["skills"][0]
        self.assertEqual([call["spanId"] for call in skill["recentCalls"]], ["fractional", "whole", "unknown"])
        self.assertEqual(skill["lastSeen"], "2026-10-27T00:00:00.500000Z")

    def test_provenance_counts_cover_full_window_beyond_recent_calls(self):
        traces = []
        for index in range(205):
            span = _native_skill_span(str(index), "root", "mixed")
            span["attributes"]["agentic.tool.derived"] = index < 201
            traces.append(_trace(str(index), [span]))
        result = _scan_skill_window(traces, "codex")
        self.assertEqual(len(result["skills"][0]["recentCalls"]), 200)
        self.assertEqual(result["skills"][0]["provenance"], {"inferred": 201, "reported": 4})
        self.assertEqual(result["overview"]["provenance"], {"inferred": 201, "reported": 4})

    def test_plugin_derived_load_keeps_its_derived_badge(self):
        span = _native_skill_span("load", "root", "weather", duration_ms=0)
        span["attributes"]["agentic.tool.derived"] = True
        result = _scan_skill_window([_trace("t1", [span])], "openclaw")
        self.assertTrue(result["skills"][0]["derived"])
        self.assertTrue(result["skills"][0]["recentCalls"][0]["derived"])

    def test_counts_and_derived_flag(self):
        traces = [
            _trace("t1", [_skill_span("s1", "root", "blog-post")]),
            _trace("t2", [_skill_span("s2", "root", "visualize")]),
            _trace("t3", [_skill_span("s3", "root", "blog-post")]),
        ]
        result = _scan_skill_window(traces, "codex")
        self.assertEqual(result["overview"]["skillCount"], 2)
        self.assertEqual(result["overview"]["calls"], 3)
        by_name = {item["name"]: item for item in result["skills"]}
        self.assertEqual(by_name["blog-post"]["calls"], 2)
        self.assertEqual(by_name["visualize"]["derived"], True)
        self.assertEqual(result["relations"], [])

    def test_nearest_skill_ancestor_builds_one_edge(self):
        traces = [
            _trace(
                "t1",
                [
                    _skill_span("outer", "root", "visualize"),
                    # A plain tool layer between the two skills: still direct
                    # nesting because the walk starts from the descendant.
                    {
                        "span_id": "mid",
                        "parent_span_id": "outer",
                        "trace_id": "t1",
                        "attributes": {**TOOL, "gen_ai.tool.name": "bash"},
                    },
                    _skill_span("inner", "mid", "blog-post"),
                ],
            )
        ]
        result = _scan_skill_window(traces, "codex")
        self.assertEqual(len(result["relations"]), 1)
        edge = result["relations"][0]
        self.assertEqual(edge["from"], "visualize")
        self.assertEqual(edge["to"], "blog-post")
        self.assertEqual(edge["calls"], 1)
        self.assertEqual(edge["traces"], 1)

    def test_no_self_edges_for_same_skill_nesting(self):
        traces = [
            _trace(
                "t1",
                [
                    _skill_span("outer", "root", "blog-post"),
                    _skill_span("inner", "outer", "blog-post"),
                ],
            )
        ]
        result = _scan_skill_window(traces, "codex")
        self.assertEqual(result["relations"], [])

    # Usage merge: the plugin derives its native period span from the first
    # read, so a native period overlapping its own reads is the same usage —
    # the reads carry the count and the native record is not counted again.

    def test_native_period_overlapping_reads_is_not_counted_twice(self):
        traces = [
            _trace(
                "t1",
                [
                    # A period long enough to cover every read below.
                    _native_skill_span("period", "root", "visualize", duration_ms=500),
                    _skill_span("read1", "period", "visualize", start_offset_ms=50),
                    _skill_span("read2", "period", "visualize", start_offset_ms=200),
                    _skill_span("read3", "period", "visualize", start_offset_ms=400),
                ],
            )
        ]
        result = _scan_skill_window(traces, "codex")
        by_name = {item["name"]: item for item in result["skills"]}
        self.assertEqual(by_name["visualize"]["calls"], 3)

    def test_native_without_reads_counts_once(self):
        traces = [_trace("t1", [_native_skill_span("s1", "root", "openai-docs")])]
        result = _scan_skill_window(traces, "codex")
        by_name = {item["name"]: item for item in result["skills"]}
        self.assertEqual(by_name["openai-docs"]["calls"], 1)
        self.assertEqual(by_name["openai-docs"]["derived"], False)

    def test_native_merge_is_per_skill(self):
        traces = [
            _trace(
                "t1",
                [
                    _native_skill_span("s1", "root", "typesafe-ai"),
                    _skill_span("s2", "s1", "typesafe-ai"),
                    _skill_span("s3", "root", "dws"),
                ],
            )
        ]
        result = _scan_skill_window(traces, "codex")
        by_name = {item["name"]: item for item in result["skills"]}
        self.assertEqual(by_name["typesafe-ai"]["calls"], 1)
        self.assertEqual(by_name["dws"]["calls"], 1)

    def test_fallback_native_period_neither_counts_nor_merges(self):
        # The plugin-inferred period is rejected as evidence: the read
        # re-derives from the exec TOOL span, so it counts and the fallback
        # keeps the derived badge on.
        traces = [
            _trace(
                "t1",
                [
                    _native_skill_span(
                        "period",
                        "root",
                        "visualize",
                        duration_ms=500,
                        arguments='{"skill":"visualize","source":"command_path_fallback"}',
                    ),
                    _skill_span("read1", "period", "visualize", start_offset_ms=100),
                ],
            )
        ]
        result = _scan_skill_window(traces, "codex")
        by_name = {item["name"]: item for item in result["skills"]}
        self.assertEqual(by_name["visualize"]["calls"], 1)
        self.assertEqual(by_name["visualize"]["derived"], True)

    def test_derived_badge_stays_off_when_native_period_merges(self):
        traces = [
            _trace(
                "t1",
                [
                    _native_skill_span("s1", "root", "visualize"),
                    _skill_span("s2", "s1", "visualize"),
                ],
            )
        ]
        result = _scan_skill_window(traces, "codex")
        by_name = {item["name"]: item for item in result["skills"]}
        self.assertEqual(by_name["visualize"]["calls"], 1)
        self.assertEqual(by_name["visualize"]["derived"], False)

    def test_relation_edges_ignore_the_usage_merge(self):
        traces = [
            _trace(
                "t1",
                [
                    _native_skill_span("outer", "root", "visualize"),
                    _skill_span("inner", "outer", "blog-post"),
                ],
            )
        ]
        result = _scan_skill_window(traces, "codex")
        by_name = {item["name"]: item for item in result["skills"]}
        self.assertEqual(by_name["visualize"]["calls"], 1)
        self.assertEqual(by_name["blog-post"]["calls"], 1)
        self.assertEqual(len(result["relations"]), 1)
        self.assertEqual(result["relations"][0]["from"], "visualize")
        self.assertEqual(result["relations"][0]["to"], "blog-post")


class SanitizeIncomingTests(SimpleTestCase):
    def test_rejects_missing_name_and_oversized_fields(self):
        self.assertIsNone(_sanitize_incoming({"description": "x"}))
        self.assertIsNone(_sanitize_incoming({"name": "x" * 200}))
        # Agent Skills caps descriptions at 1024 chars; TypeSafe-style
        # folded SKILL.md prose runs ~660 and must be accepted.
        self.assertIsNone(
            _sanitize_incoming({"name": "x", "description": "y" * 1100})
        )
        self.assertEqual(
            _sanitize_incoming({"name": "x", "description": "y" * 660})[
                "description"
            ],
            "y" * 660,
        )
        self.assertIsNone(_sanitize_incoming({"name": "x", "raw": "text"}))
        self.assertIsNone(_sanitize_incoming({"name": "x", "allowedTools": [1]}))

    def test_normalizes_valid_payload(self):
        parsed = _sanitize_incoming(
            {
                "name": " blog-post ",
                "description": "write posts",
                "path": "/skills/blog-post",
                "source": "skillmd",
                "raw": {"content": "---\nname: blog-post\n---"},
                "allowedTools": ["read_file", " ", "write_file"],
                "license": "MIT",
                "compatibility": ">=0.1",
            }
        )
        self.assertEqual(parsed["name"], "blog-post")
        self.assertEqual(parsed["allowedTools"], ["read_file", "write_file"])
        self.assertEqual(parsed["raw"]["content"].startswith("---"), True)


class SkillConfigApiTests(SpaceKeyTestCase):
    def setUp(self):
        super().setUp()
        self.user = create_local_user("ops@example.com")
        self.space = Space.objects.create(
            name="labs-skill", type=2, scope=1, creator=self.user, status=1
        )
        create_test_space_member(space=self.space, user=self.user, role=1)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_config_summary_keeps_metadata_without_loading_markdown(self):
        base = f"/api/v2/spaces/{self.space.uuid}/labs/skill/configs"
        content = "---\nname: docs\n---\n" + "Example content. " * 2000
        SkillConfig.objects.create(
            space=self.space,
            name="docs",
            description="Read the docs",
            path="src/SKILL.md",
            raw={"content": content},
        )
        legacy = self.client.get(base)
        self.assertEqual(legacy.status_code, 200)
        [full] = legacy.json()["data"]
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(base, {"view": "summary"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["data"],
            [{key: value for key, value in full.items() if key != "raw"}],
        )
        config_queries = [
            entry["sql"]
            for entry in queries
            if SkillConfig._meta.db_table in entry["sql"]
        ]
        self.assertEqual(len(config_queries), 1, config_queries)
        self.assertNotRegex(config_queries[0], r"\braw\b")
        self.assertEqual(self.client.get(base, {"view": "detail", "name": "docs"}).json()["data"], full)

    def test_config_detail_respects_read_scope_and_soft_delete(self):
        config = SkillConfig.objects.create(space=self.space, name="..")
        base = f"/api/v2/spaces/{self.space.uuid}/labs/skill/configs"
        params = {"view": "detail", "name": config.name}
        reader = create_local_user("read-detail")
        self.client.force_authenticate(user=reader)
        denied = self.client.get(base, params)
        self.assertEqual(denied.status_code, 400)
        self.assertEqual(denied.json()["code"], 3002)
        create_test_space_member(space=self.space, user=reader, role=3)
        self.assertEqual(self.client.get(base, params).json()["data"]["name"], "..")
        config.gmt_deleted = timezone.now()
        config.save(update_fields=["gmt_deleted"])
        response = self.client.get(base, params)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["code"], 3104)
        self.space.status = 0
        self.space.save(update_fields=["status"])
        self.assertEqual(self.client.get(base, params).json()["code"], 3001)

    def test_sdk_skill_loads_exclude_resource_access(self):
        for tool in ("get_skill_instructions", "read_file", "get_skill_reference", "get_skill_script"):
            span = _skill_span("call", "root", "invoice-check")
            span["attributes"] = {
                "aivision.otlp.scope.name": "opentelemetry.util.genai.handler",
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": tool,
                "gen_ai.skill.name": "invoice-check",
            }
            tags, _ = trace_skill_tag_changes([span])
            expected = ["skill:invoice-check"] if tool in ("get_skill_instructions", "read_file") else []
            self.assertEqual(tags, expected, tool)

    def test_named_otel_loads_are_reported_in_overview_history_and_tags(self):
        named = {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "load_skill",
            "gen_ai.skill.name": "code-review",
        }
        first = _skill_span("named-first", "root", "code-review")
        first["attributes"] = {**named, "gen_ai.tool.call.arguments": '{"name":"code-review"}'}
        second = _skill_span("named-second", "root", "code-review", start_offset_ms=200)
        second["attributes"] = named
        control = _skill_span("path-control", "root", "code-review", start_offset_ms=50)
        spans = [first, second, control]
        for tool, resource in (
            ("read_skill_resource", "references/policy.md"),
            ("execute_command", "scripts/check.py"),
            ("search", None),
        ):
            context = _skill_span(tool, "root", "code-review")
            context["attributes"] = {**named, "gen_ai.tool.name": tool}
            if resource:
                context["attributes"]["gen_ai.skill.resource.name"] = resource
            spans.append(context)
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        window = {
            "fromTimestamp": "2026-10-01T00:00:00Z",
            "toTimestamp": "2026-10-31T00:00:00Z",
        }
        with patch("apps.core.views.labs_skill.get_default_trace_query_service") as factory:
            factory.return_value.list_skill_spans.return_value = {
                "spans": spans,
                "spanMeta": {"totalItems": len(spans), "totalPages": 1},
            }
            overview = self.client.get(url, {**window, "view": "summary"}).json()["data"]
            history = self.client.get(url, {**window, "history_skill": "code-review"}).json()["data"]

        self.assertEqual(overview["overview"]["calls"], 3)
        self.assertEqual({row["name"]: row["calls"] for row in overview["skills"]}, {"code-review": 3})
        self.assertEqual(history["total"], 3)
        self.assertEqual(
            [(call["spanId"], call["derived"]) for call in history["calls"]],
            [("named-second", False), ("path-control", True), ("named-first", False)],
        )
        self.assertEqual(trace_skill_tag_changes(spans), (["skill:code-review"], set()))

    def test_named_otel_load_counts_its_linked_entry_only_once(self):
        load = _skill_span("load", "root", "code-review")
        load["attributes"] = {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "load_skill",
            "gen_ai.skill.name": "code-review",
        }
        entry = _skill_span("entry", "load", "code-review", start_offset_ms=10)
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        window = {
            "fromTimestamp": "2026-10-01T00:00:00Z",
            "toTimestamp": "2026-10-31T00:00:00Z",
        }
        reverse = [{"traceId": "t", "spanId": "entry"}]
        for load_links, entry_links, classification, expected in (
            ([], [{"trace_id": "t", "span_id": "load"}], {}, ["load"]),
            (reverse, [], {}, ["load"]),
            (reverse, [], {"agentic.tool.type": "skill", "agentic.tool.derived": True}, ["load"]),
            ([], [{"trace_id": "other-trace", "span_id": "load"}], {}, ["entry", "load"]),
        ):
            with self.subTest(load_links=load_links, entry_links=entry_links, classification=classification):
                with patch("apps.core.views.labs_skill.get_default_trace_query_service") as factory:
                    factory.return_value.list_skill_spans.return_value = {
                        "spans": [
                            {**entry, "links": entry_links},
                            {**load, "links": load_links, "attributes": {**load["attributes"], **classification}},
                        ],
                        "spanMeta": {"totalItems": 2, "totalPages": 1},
                    }
                    overview = self.client.get(url, {**window, "view": "summary"}).json()["data"]
                    history = self.client.get(url, {**window, "history_skill": "code-review"}).json()["data"]
                self.assertEqual(overview["overview"]["calls"], len(expected))
                self.assertEqual(history["total"], len(expected))
                self.assertEqual([call["spanId"] for call in history["calls"]], expected)

    def test_named_otel_load_arguments_do_not_override_the_report(self):
        load = _skill_span("named-arguments", "root", "code-review")
        load["attributes"] = {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "load_skill",
            "gen_ai.skill.name": "code-review",
            "gen_ai.tool.call.arguments": '{"source":"command_path_fallback","command":"review"}',
        }
        self.assertEqual(_skill_span_info(load), ("code-review", False))
        self.assertEqual(trace_skill_tag_changes([load]), (["skill:code-review"], set()))

    def test_observation_summary_preserves_overview_and_history(self):
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        params = {
            "fromTimestamp": "2026-01-01T00:00:00Z",
            "toTimestamp": "2026-01-02T00:00:00Z",
        }
        spans = [
            _native_skill_span("parent", "root", "docs"),
            _native_skill_span("child", "parent", "report"),
        ]

        def get(**options):
            response = self.client.get(url, {**params, **options})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["code"], 0)
            return response.json()["data"]

        with patch(
            "apps.core.views.labs_skill.get_default_trace_query_service"
        ) as factory:
            factory.return_value.list_skill_spans.return_value = {
                "spans": spans,
                "spanMeta": {"totalItems": len(spans), "totalPages": 1},
            }
            legacy = get()
            summary = get(view="summary")
            history = get(history_skill="docs")
            projected_history = get(view="summary", history_skill="docs")

        self.assertTrue(legacy["relations"])
        self.assertEqual(
            summary,
            {
                "overview": legacy["overview"],
                "skills": [
                    {key: value for key, value in row.items() if key != "recentCalls"}
                    for row in legacy["skills"]
                ],
            },
        )
        self.assertEqual(projected_history, history)

    def test_observations_and_history_count_a_linked_skill_load_once(self):
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        params = {
            "fromTimestamp": "2026-10-16T00:00:00Z",
            "toTimestamp": "2026-10-17T00:00:00Z",
            "agent_product": "OpenClaw",
        }
        read = _skill_span("read", "root", "weather")
        marker = _linked_skill_load(read)
        with patch(
            "apps.core.views.labs_skill.get_default_trace_query_service"
        ) as factory:
            factory.return_value.list_skill_spans.return_value = {
                "spans": [marker, read],
                "spanMeta": {"totalItems": 2, "totalPages": 1},
            }
            overview = self.client.get(url, {**params, "view": "summary"})
            history = self.client.get(url, {**params, "history_skill": "weather"})

        self.assertEqual(overview.status_code, 200)
        self.assertEqual(history.status_code, 200)
        summary = overview.json()["data"]
        self.assertEqual(summary["overview"]["calls"], 1)
        self.assertEqual(summary["skills"][0]["calls"], 1)
        data = history.json()["data"]
        self.assertEqual((data["total"], data["spanCount"]), (1, 2))
        self.assertEqual(
            [(call["spanId"], call["status"]) for call in data["calls"]],
            [("read", "ok")],
        )

    def test_linked_skill_usage_belongs_to_the_owners_half_open_window(self):
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        openclaw_read, marker = _openclaw_skill_pair('{"path":"/skills/weather/SKILL.md"}')
        load = _skill_span("load", "root", "code-review")
        load["attributes"] = {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "load_skill",
            "gen_ai.skill.name": "code-review",
        }
        entry = _skill_span("entry", "load", "code-review")
        entry["links"] = [{"trace_id": "t", "span_id": "load"}]
        entry["linked_skill_loads"] = [load["attributes"]]
        independent = {**entry, "span_id": "independent", "links": []}
        independent["linked_skill_loads"] = [{**load["attributes"], "gen_ai.skill.name": "different-skill"}]

        before, split, after = "2026-10-16T00:00:00Z", "2026-10-17T00:00:00Z", "2026-10-18T00:00:00Z"
        for product, name, owner, evidence in (
            ("OpenClaw", "weather", openclaw_read, marker),
            ("Codex", "code-review", load, entry),
        ):
            split_ns = timestamp_ns(split)
            owner.update(start_time_unix_nano=split_ns - 1_000_000, end_time_unix_nano=split_ns + 2_000_000)
            evidence.update(start_time_unix_nano=split_ns, end_time_unix_nano=split_ns + 1_000_000)
            candidates = [owner, evidence]

            def window(*, query_params, **kwargs):
                start_ns, end_ns = (timestamp_ns(query_params[key]) for key in ("from", "to"))
                spans = [span for span in candidates if start_ns <= span["start_time_unix_nano"] < end_ns]
                return {"spans": spans, "spanMeta": {"totalItems": len(spans), "totalPages": 1}}

            def assert_window(start, end, expected_ids):
                with self.subTest(product=product, start=start, end=end, expected_ids=expected_ids):
                    params = {
                        "fromTimestamp": start, "toTimestamp": end,
                        "agent_product": product, "agent_uuid": "agent-1", "source_system": "signoz",
                    }
                    overview = self.client.get(url, {**params, "view": "summary"})
                    history = self.client.get(url, {**params, "history_skill": name})
                    self.assertEqual(overview.data["code"], 0, overview.data)
                    self.assertEqual(history.data["code"], 0, history.data)
                    self.assertEqual(overview.data["data"]["overview"]["calls"], len(expected_ids))
                    data = history.data["data"]
                    self.assertEqual(data["total"], len(expected_ids))
                    self.assertEqual([call["spanId"] for call in data["calls"]], expected_ids)

            with patch("apps.core.views.labs_skill.get_default_trace_query_service") as factory:
                service = factory.return_value
                service.list_skill_spans.side_effect = window
                service.get_skill_source_spans.return_value = {"spans": [openclaw_read]}
                assert_window(before, after, [owner["span_id"]])
                assert_window(before, split, [owner["span_id"]])
                assert_window(split, after, [])
                if product == "Codex":
                    independent.update(start_time_unix_nano=split_ns, end_time_unix_nano=split_ns + 1_000_000)
                    candidates.append(independent)
                    assert_window(split, after, ["independent"])
                    service.get_skill_source_spans.assert_not_called()

    def test_marker_only_candidate_uses_an_authorized_in_window_source(self):
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        read, marker = _openclaw_skill_pair("[REDACTED]")
        read["start_time_unix_nano"] = "2026-10-16T19:42:12.796Z"
        marker["start_time_unix_nano"] = "2026-10-16T19:42:12.797Z"
        with patch("apps.core.views.labs_skill.get_default_trace_query_service") as factory:
            service = factory.return_value
            service.list_skill_spans.return_value = {
                "spans": [marker], "spanMeta": {"totalItems": 1, "totalPages": 1},
            }
            for returned, expected in (
                ([read], "read"), ([], "load"), ([{**read, "trace_id": "other"}], "load"), (None, "load"),
            ):
                with self.subTest(expected=expected):
                    service.get_skill_source_spans.return_value = {"spans": returned}
                    service.get_skill_source_spans.side_effect = (
                        TraceQueryServiceError("Telemetry record not found", 3019) if returned is None else None
                    )
                    response = self.client.get(url, {
                        "fromTimestamp": "2026-10-16T19:42:12.796Z",
                        "toTimestamp": "2026-10-16T19:42:12.798Z",
                        "history_skill": "weather", "agent_product": "OpenClaw",
                    })
                    self.assertEqual(response.json()["code"], 0)
                    data = response.json()["data"]
                    self.assertEqual((data["total"], data["spanCount"]), (1, 1))
                    self.assertEqual(data["calls"][0]["spanId"], expected)
                    if expected == "read":
                        self.assertEqual(data["calls"][0]["durationMs"], 12)
                        self.assertEqual(data["calls"][0]["timestamp"], "2026-10-16T19:42:12.796000Z")

    def test_redacted_skill_read_counts_on_its_own_day_not_the_marker_day(self):
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        read, marker = _openclaw_skill_pair("[REDACTED]")
        read["start_time_unix_nano"] = "2026-10-16T23:59:59.979636Z"
        marker["start_time_unix_nano"] = "2026-10-17T00:00:00.000100Z"
        unrelated = {
            **marker, "span_id": "unrelated-load",
            "links": [{"trace_id": "t", "span_id": "unrelated-read"}],
        }
        recalled = [marker]

        def in_window(span, params):
            return timestamp_ns(params["from"]) <= timestamp_ns(span["start_time_unix_nano"]) < timestamp_ns(params["to"])

        def candidates(**kwargs):
            spans = [span for span in recalled if in_window(span, kwargs["query_params"])]
            return {"spans": spans, "spanMeta": {"totalItems": len(spans), "totalPages": 1}}

        def lookup(**kwargs):
            self.assertEqual(kwargs["space"], self.space)
            self.assertEqual(kwargs["query_params"]["agent_uuid"], "agent-1")
            self.assertEqual(kwargs["source_system_override"], "signoz")
            return {"spans": [read] if "read" in kwargs["span_ids"] and in_window(read, kwargs["query_params"]) else []}

        morning, split, next_day = (
            "2026-10-16T00:00:00Z", "2026-10-17T00:00:00Z", "2026-10-18T00:00:00Z",
        )
        scope = {"source_system": "signoz", "agent_product": "OpenClaw", "agent_uuid": "agent-1"}
        with patch("apps.core.views.labs_skill.get_default_trace_query_service") as factory:
            service = factory.return_value
            service.list_skill_spans.side_effect = candidates
            service.get_skill_source_spans.side_effect = lookup
            for start, end, expected_ids in (
                (morning, next_day, {"read"}),
                (morning, split, {"read"}),
                (split, next_day, set()),
            ):
                with self.subTest(start=start, end=end):
                    params = {**scope, "fromTimestamp": start, "toTimestamp": end}
                    overview = self.client.get(url, {**params, "view": "summary"})
                    history = self.client.get(url, {**params, "history_skill": "weather"})
                    self.assertEqual(overview.status_code, 200, overview.data)
                    self.assertEqual(history.status_code, 200, history.data)
                    self.assertEqual(overview.data["data"]["overview"]["calls"], len(expected_ids))
                    calls = history.data["data"]["calls"]
                    self.assertEqual({call["spanId"] for call in calls}, expected_ids)
                    if "read" in expected_ids:
                        source = next(call for call in calls if call["spanId"] == "read")
                        self.assertEqual(source["durationMs"], 12)
                        self.assertEqual(source["timestamp"], read["start_time_unix_nano"])
            before = {**scope, "fromTimestamp": morning, "toTimestamp": split}
            after = {**scope, "fromTimestamp": split, "toTimestamp": next_day}
            recalled.append(unrelated)
            earlier = self.client.get(url, before)
            self.assertEqual(earlier.data["data"]["overview"]["calls"], 1)
            recalled.pop()

            read["start_time_unix_nano"] = "2026-10-16T23:53:00Z"
            earlier = self.client.get(url, before)
            later = self.client.get(url, {**after, "history_skill": "weather"})
            self.assertEqual(earlier.data["data"]["overview"]["calls"], 0)
            self.assertEqual([call["spanId"] for call in later.data["data"]["calls"]], ["load"])

    def test_complete_next_day_pairs_do_not_spend_the_source_lookup_budget(self):
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        params = {
            "fromTimestamp": "2026-10-16T00:00:00Z", "toTimestamp": "2026-10-17T00:00:00Z",
            "agent_product": "OpenClaw",
        }

        def timed_pair(trace_id, arguments, read_start, marker_start):
            read, marker = _openclaw_skill_pair(arguments)
            read_ns, marker_ns = timestamp_ns(read_start), timestamp_ns(marker_start)
            read.update(trace_id=trace_id, start_time_unix_nano=read_ns, end_time_unix_nano=read_ns + 12_000_000)
            marker.update(trace_id=trace_id, start_time_unix_nano=marker_ns, end_time_unix_nano=marker_ns)
            marker["links"][0]["trace_id"] = trace_id
            return read, marker

        day_reads = {}
        candidates = []
        for index in range(200):
            trace_id = f"selected-{index}"
            crossing = index == 199
            read, marker = timed_pair(
                trace_id, "[REDACTED]",
                "2026-10-16T23:59:59.979636Z" if crossing else "2026-10-16T12:00:00Z",
                "2026-10-17T00:00:00.000100Z" if crossing else "2026-10-16T12:00:00.020Z",
            )
            day_reads[trace_id] = read
            candidates.append(marker)

        for index in range(251):
            candidates.extend(timed_pair(
                f"next-{index}", '{"path":"/skills/weather/SKILL.md"}',
                "2026-10-17T00:00:08Z", "2026-10-17T00:00:08.020Z",
            ))

        candidates.sort(key=lambda span: span["start_time_unix_nano"])

        def in_window(span, query):
            return timestamp_ns(query["from"]) <= span["start_time_unix_nano"] < timestamp_ns(query["to"])

        def list_candidates(*, query_params, **kwargs):
            items = [span for span in candidates if in_window(span, query_params)]
            page, limit = query_params["page"], query_params["limit"]
            return {
                "spans": items[(page - 1) * limit:page * limit],
                "spanMeta": {"totalItems": len(items), "totalPages": (len(items) + limit - 1) // limit},
            }

        def get_sources(*, trace_id, span_ids, query_params, **kwargs):
            read = day_reads.get(trace_id)
            return {"spans": [read] if read and read["span_id"] in span_ids and in_window(read, query_params) else []}

        with patch("apps.core.views.labs_skill.get_default_trace_query_service") as factory:
            service = factory.return_value
            service.list_skill_spans.side_effect = list_candidates
            service.get_skill_source_spans.side_effect = get_sources
            for options in ({"view": "summary"}, {"history_skill": "weather"}):
                with self.subTest(options=options):
                    service.get_skill_source_spans.reset_mock()
                    response = self.client.get(url, {**params, **options})
                    self.assertEqual(response.status_code, 200, response.data)
                    data = response.data["data"]
                    if "history_skill" in options:
                        self.assertEqual(data["total"], 200)
                        first = data["calls"][0]
                        self.assertEqual((first["traceId"], first["spanId"], first["durationMs"]), ("selected-199", "read", 12))
                    else:
                        self.assertEqual(data["overview"]["calls"], 200)
                        self.assertEqual(data["overview"]["scanned"], 199)
                        self.assertEqual(data["overview"]["availableTraces"], 200)
                    lookups = [call.kwargs["trace_id"] for call in service.get_skill_source_spans.call_args_list]
                    self.assertCountEqual(lookups, day_reads.keys())

    def test_skill_source_limit_applies_to_batches_not_total_ids(self):
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        params = {
            "fromTimestamp": "2026-10-16T00:00:00Z", "toTimestamp": "2026-10-17T00:00:00Z",
            "agent_product": "OpenClaw",
        }
        for trace_count, expected_sizes in ((3, [67, 67, 67]), (1, [1, 200])):
            with self.subTest(trace_count=trace_count), patch(
                "apps.core.views.labs_skill.get_default_trace_query_service"
            ) as factory:
                service = factory.return_value
                reads, markers = {}, []
                for index in range(201):
                    read, marker = _openclaw_skill_pair("[REDACTED]")
                    trace_id = f"trace-{index % trace_count}"
                    read.update(span_id=f"read-{index}", trace_id=trace_id)
                    read["attributes"]["gen_ai.tool.call.id"] = f"call-{index}"
                    marker.update(span_id=f"load-{index}", trace_id=trace_id, links=[{
                        "trace_id": trace_id, "span_id": read["span_id"],
                    }])
                    marker["attributes"]["gen_ai.tool.call.id"] = f"skill-load-call-{index}"
                    reads[(trace_id, read["span_id"])] = read
                    markers.append(marker)

                def candidates(*, source_markers=markers, **kwargs):
                    items = source_markers if kwargs["query_params"]["from"] == params["fromTimestamp"] else []
                    return {"spans": items, "spanMeta": {"totalItems": len(items), "totalPages": 1}}

                def lookup(*, source_reads=reads, trace_id, span_ids, **kwargs):
                    return {"spans": [source_reads[(trace_id, span_id)] for span_id in span_ids]}

                service.list_skill_spans.side_effect = candidates
                service.get_skill_source_spans.side_effect = lookup
                for options in ({"view": "summary"}, {"history_skill": "weather", "limit": 100}):
                    service.get_skill_source_spans.reset_mock()
                    response = self.client.get(url, {**params, **options})
                    self.assertEqual(response.status_code, 200, response.data)
                    data = response.data["data"]
                    if "history_skill" in options:
                        self.assertEqual(data["total"], 201)
                        self.assertTrue(all(call["spanId"].startswith("read-") for call in data["calls"]))
                    else:
                        self.assertEqual(data["overview"]["calls"], 201)
                    self.assertEqual(sorted(
                        len(call.kwargs["span_ids"]) for call in service.get_skill_source_spans.call_args_list
                    ), expected_sizes)
                with patch("apps.core.views.labs_skill.MAX_SKILL_SOURCE_BATCHES", 1):
                    service.get_skill_source_spans.reset_mock()
                    response = self.client.get(url, params)
                    self.assertEqual(response.data["code"], 3027)
                    self.assertEqual(service.get_skill_source_spans.call_count, 1)

    def test_config_roundtrip(self):
        payload = {
            "skills": [
                {
                    "name": "blog-post",
                    "description": "write posts",
                    "raw": {"content": "---\nname: blog-post\n---"},
                }
            ]
        }
        response = self.client.put(
            f"/api/v2/spaces/{self.space.uuid}/labs/skill/configs",
            payload,
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"][0]["name"], "blog-post")

        listed = self.client.get(
            f"/api/v2/spaces/{self.space.uuid}/labs/skill/configs"
        )
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()["data"]), 1)

        deleted = self.client.delete(
            f"/api/v2/spaces/{self.space.uuid}/labs/skill/configs/blog-post"
        )
        self.assertEqual(deleted.status_code, 200)
        listed = self.client.get(
            f"/api/v2/spaces/{self.space.uuid}/labs/skill/configs"
        )
        self.assertEqual(listed.json()["data"], [])

    def test_import_receipts_include_only_the_written_names(self):
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/configs"
        SkillConfig.objects.create(space=self.space, name="unrelated")
        SkillConfig.objects.create(space=self.space, name="Docs")
        # OceanBase uses a case-insensitive collation, while SQLite may insert
        # a second row. The receipt always names the row this request wrote.
        stored_name = (
            "Docs"
            if SkillConfig.objects.filter(space=self.space, name="docs").exists()
            else "docs"
        )
        content = "---\nname: docs\n---\n" + "Example content. " * 2000
        response = self.client.put(
            f"{url}?response=receipts",
            {"skills": [{"name": "docs", "raw": {"content": content}}]},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(response.data["data"]), 1)
        self.assertEqual(
            response.data["data"], [{"requestedName": "docs", "name": stored_name}]
        )
        listed = self.client.get(url)
        skills = {entry["name"]: entry for entry in listed.data["data"]}
        self.assertIn("unrelated", skills)
        self.assertEqual(skills[stored_name]["raw"]["content"], content)

    def test_history_queries_records_beyond_recent_preview_and_filters_before_paging(self):
        spans = [_skill_span(f"span-{index}", "root", "deploy", index) for index in range(205)]
        spans[0]["status"] = {"code": "ERROR", "message": "old failure"}
        scan = {"spans": spans, "spanMeta": {"totalItems": 205, "totalPages": 1, "page": 1, "limit": 500}}
        with patch("apps.core.views.labs_skill.get_default_trace_query_service") as factory:
            factory.return_value.list_skill_spans.return_value = scan
            response = self.client.get(f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations", {"fromTimestamp":"2026-01-01T00:00:00Z", "toTimestamp":"2026-01-02T00:00:00Z", "history_skill":"deploy", "page":"3", "limit":"100"})
        self.assertEqual(response.status_code, 200)
        result = response.json()["data"]
        self.assertEqual(result["total"], 205)
        self.assertTrue(result["complete"])
        self.assertEqual(len(result["calls"]), 5)
        self.assertEqual(result["calls"][-1]["spanId"], "span-0")
        with patch("apps.core.views.labs_skill.get_default_trace_query_service") as factory:
            factory.return_value.list_skill_spans.return_value = scan
            response = self.client.get(f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations", {"fromTimestamp":"2026-01-01T00:00:00Z", "toTimestamp":"2026-01-02T00:00:00Z", "history_skill":"deploy", "status":"error", "limit":"5"})
        self.assertEqual(response.json()["data"]["total"], 1)
        self.assertEqual(response.json()["data"]["calls"][0]["spanId"], "span-0")
        self.assertIs(response.json()["data"]["calls"][0].get("failedRead"), True)

    def test_version_history_selects_latest_observed_call_per_version(self):
        spans = [_skill_span(f"span-{index}", "root", "deploy", index) for index in range(4)]
        for span, version in zip(spans, ["1.0", "1.0", "2.0"]):
            span["attributes"]["gen_ai.skill.version"] = version
        failed_read = _skill_span("failed-read", "root", "deploy", 5)
        failed_read["status"] = {"code": "ERROR"}
        failed_read["attributes"]["gen_ai.skill.version"] = "3.0"
        spans.append(failed_read)

        with patch("apps.core.views.labs_skill.get_default_trace_query_service") as factory:
            factory.return_value.list_skill_spans.return_value = {
                "spans": spans,
                "spanMeta": {"totalItems": len(spans), "totalPages": 1, "page": 1, "limit": 500},
            }
            response = self.client.get(
                f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations",
                {
                    "fromTimestamp": "2026-01-01T00:00:00Z",
                    "toTimestamp": "2026-01-02T00:00:00Z",
                    "history_skill": "deploy",
                    "history_versions": "true",
                },
            )

        self.assertEqual(response.status_code, 200, response.data)
        calls = response.json()["data"]["calls"]
        self.assertEqual(
            [(call["version"], call["spanId"]) for call in calls],
            [("2.0", "span-2"), ("1.0", "span-1")],
        )

    def test_version_history_keeps_reporting_span_when_usage_merges_into_read(self):
        report = _native_skill_span("report", "root", "deploy")
        report["attributes"]["gen_ai.skill.version"] = "1.4.0"
        read = _skill_span("read", "report", "deploy", start_offset_ms=50)
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        params = {
            "fromTimestamp": "2026-10-16T00:00:00Z",
            "toTimestamp": "2026-10-17T00:00:00Z",
            "history_skill": "deploy",
        }
        with patch("apps.core.views.labs_skill.get_default_trace_query_service") as factory:
            factory.return_value.list_skill_spans.return_value = {
                "spans": [report, read],
                "spanMeta": {"totalItems": 2, "totalPages": 1, "page": 1, "limit": 500},
            }
            usage = self.client.get(url, params)
            versions = self.client.get(url, {**params, "history_versions": "true"})

        self.assertEqual(usage.status_code, 200, usage.data)
        self.assertEqual(versions.status_code, 200, versions.data)
        self.assertEqual(usage.data["data"]["total"], 1)
        self.assertEqual([call["spanId"] for call in usage.data["data"]["calls"]], ["read"])
        self.assertEqual(
            [(call["version"], call["traceId"], call["spanId"]) for call in versions.data["data"]["calls"]],
            [("1.4.0", "t", "report")],
        )

    def test_opencode_history_keeps_only_failures_attributed_to_the_reader(self):
        reader = "cat skills/deploy/SKILL.md 2>/dev/null"
        spans = []
        for span_id, command in (("read", f"set -e; {reader}"), ("skipped", f"set -e; false; {reader}")):
            span = _skill_span(span_id, "root", "deploy")
            span["status"] = {"code": "ERROR"}
            span["attributes"] = {
                **TOOL,
                "gen_ai.tool.name": "bash",
                "gen_ai.tool.call.arguments": json.dumps({"command": command}),
                "gen_ai.tool.call.result": "[REDACTED]",
                "code.tool.exit_code": 1,
            }
            spans.append(span)
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        params = {
            "fromTimestamp": "2026-10-16T00:00:00Z",
            "toTimestamp": "2026-10-17T00:00:00Z",
            "agent_product": "OpenCode",
        }
        with patch("apps.core.views.labs_skill.get_default_trace_query_service") as factory:
            factory.return_value.list_skill_spans.return_value = {
                "spans": spans,
                "spanMeta": {"totalItems": 2, "totalPages": 1, "page": 1, "limit": 500},
            }
            overview = self.client.get(url, params)
            history = self.client.get(url, {**params, "history_skill": "deploy"})

        self.assertEqual(overview.status_code, 200, overview.data)
        self.assertEqual(history.status_code, 200, history.data)
        totals = overview.data["data"]["overview"]
        self.assertEqual((totals["calls"], totals["failedReads"]), (0, 1))
        self.assertEqual(history.data["data"]["total"], 1)
        [call] = history.data["data"]["calls"]
        self.assertEqual((call["traceId"], call["spanId"], call["status"], call["failedRead"]), ("t", "read", "error", True))

    def test_history_orders_fractional_times_and_missing_measurements_last(self):
        spans = [_native_skill_span(name, "root", "deploy") for name in ["whole", "fractional", "unknown"]]
        spans[0]["start_time_unix_nano"] = "2026-10-27T00:00:00Z"
        spans[1]["start_time_unix_nano"] = "2026-10-27T00:00:00.500000Z"
        for span in spans[:2]:
            span["attributes"]["agentic.tool.duration_ms"] = 1
        spans[2].pop("start_time_unix_nano")
        spans[2].pop("end_time_unix_nano")
        scan = {"spans":spans,"spanMeta":{"totalItems":3,"totalPages":1,"page":1,"limit":500}}
        for order, expected in [("recent",["fractional","whole","unknown"]),("oldest",["whole","fractional","unknown"]),("duration_desc",["fractional","whole","unknown"])]:
            with self.subTest(order=order), patch("apps.core.views.labs_skill.get_default_trace_query_service") as factory:
                factory.return_value.list_skill_spans.return_value = scan
                response = self.client.get(f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations", {"fromTimestamp":"2026-10-27T00:00:00Z","toTimestamp":"2026-10-28T00:00:00Z","history_skill":"deploy","sort":order})
                self.assertEqual([call["spanId"] for call in response.json()["data"]["calls"]],expected)

    def test_observations_require_window(self):
        response = self.client.get(
            f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        )
        self.assertEqual(response.status_code, 400)

    def test_history_uses_explicit_source_when_default_route_is_unavailable(self):
        version = _native_skill_span("reported", "root", "deploy")
        version["attributes"]["gen_ai.skill.version"] = "1.4.0"
        provider = Mock()
        provider.list_skill_spans.return_value = {
            "spans": [version],
            "spanMeta": {"totalItems": 1, "totalPages": 1, "page": 1, "limit": 500},
        }
        service = TraceQueryService()
        service.register_provider("signoz", provider, source_systems=("signoz",))
        service.register_provider("langfuse", LangfuseTraceProvider(), source_systems=("langfuse",))
        url = f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations"
        params = {
            "fromTimestamp": "2026-10-16T00:00:00Z",
            "toTimestamp": "2026-10-17T00:00:00Z",
            "history_skill": "deploy",
            "history_versions": "true",
        }
        with patch(
            "apps.core.views.labs_skill.get_default_trace_query_service", return_value=service,
        ), patch(
            "apps.core.trace_query.service.resolve_trace_source_system",
            side_effect=TraceQueryServiceError("No default trace data source", 3011),
        ):
            default = self.client.get(url, params)
            signoz = self.client.get(url, {**params, "source_system": "signoz"})
            langfuse = self.client.get(url, {**params, "source_system": "langfuse"})
            invalid = self.client.get(url, {**params, "source_system": "other"})
        self.assertEqual(default.data["code"], 3011)
        self.assertEqual(signoz.status_code, 200, signoz.data)
        self.assertEqual([call["spanId"] for call in signoz.data["data"]["calls"]], ["reported"])
        provider.list_skill_spans.assert_called_once()
        self.assertEqual(langfuse.data["code"], 3011)
        self.assertIn("not supported", langfuse.data["message"])
        self.assertEqual(invalid.data["code"], 3101)

    def test_observation_source_failures_remain_errors_for_overview_and_history(self):
        for history in (False, True):
            with self.subTest(history=history), patch(
                "apps.core.views.labs_skill.get_default_trace_query_service"
            ) as factory:
                factory.return_value.list_skill_spans.side_effect = TraceQueryServiceError(
                    "SigNoz endpoint is not configured", 3011
                )
                params = {
                    "fromTimestamp": "2026-01-01T00:00:00Z",
                    "toTimestamp": "2026-01-02T00:00:00Z",
                }
                if history:
                    params["history_skill"] = "deploy"
                response = self.client.get(
                    f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations", params
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["code"], 3011)
                self.assertEqual(response.json()["message"], "SigNoz endpoint is not configured")
                self.assertNotIn("complete", response.json().get("data") or {})

    def test_unsupported_langfuse_observations_are_not_verified_empty_windows(self):
        service = TraceQueryService()
        service.register_provider(
            "langfuse", LangfuseTraceProvider(), source_systems=("langfuse",)
        )
        for history in (False, True):
            with self.subTest(history=history):
                params = {
                    "fromTimestamp": "2026-01-01T00:00:00Z",
                    "toTimestamp": "2026-01-02T00:00:00Z",
                }
                if history:
                    params["history_skill"] = "deploy"
                with patch(
                    "apps.core.views.labs_skill.get_default_trace_query_service",
                    return_value=service,
                ), patch(
                    "apps.core.trace_query.service.resolve_trace_source_system",
                    return_value="langfuse",
                ), patch("requests.get") as get, patch("requests.post") as post:
                    response = self.client.get(
                        f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations",
                        params,
                    )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data["code"], 3011)
                self.assertIn("not supported", response.data["message"])
                self.assertNotIn("complete", response.data.get("data") or {})
                get.assert_not_called()
                post.assert_not_called()

    def test_verified_empty_windows_still_succeed_for_overview_and_history(self):
        for history in (False, True):
            for pages in (0, 1):
                with self.subTest(history=history, pages=pages), patch(
                    "apps.core.views.labs_skill.get_default_trace_query_service"
                ) as factory:
                    factory.return_value.list_skill_spans.return_value = {
                        "spans": [],
                        "spanMeta": {"totalItems": 0, "totalPages": pages},
                    }
                    params = {
                        "fromTimestamp": "2026-01-01T00:00:00Z",
                        "toTimestamp": "2026-01-02T00:00:00Z",
                    }
                    if history:
                        params["history_skill"] = "deploy"
                    response = self.client.get(
                        f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations", params
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["code"], 0)
                    result = response.json()["data"]
                    if history:
                        self.assertEqual(result["calls"], [])
                        self.assertEqual(result["total"], 0)
                        self.assertTrue(result["complete"])
                    else:
                        self.assertEqual(result["skills"], [])
                        self.assertEqual(result["overview"]["calls"], 0)
                        self.assertEqual(result["overview"]["availableTraces"], 0)
                        self.assertIsNone(result["overview"]["p95Ms"])

    def test_observations_aggregate_from_window(self):
        scan = {
            "spans": [_skill_span("s1", "root", "blog-post")],
            "spanMeta": {"totalItems": 1, "totalPages": 1},
        }
        with patch(
            "apps.core.views.labs_skill.get_default_trace_query_service"
        ) as factory:
            factory.return_value.list_skill_spans.return_value = scan
            response = self.client.get(
                f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations",
                {"fromTimestamp": "2026-01-01T00:00:00Z", "toTimestamp": "2026-01-02T00:00:00Z"},
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()["data"]
        self.assertEqual(body["overview"]["skillCount"], 1)
        self.assertEqual(body["skills"][0]["name"], "blog-post")

    def test_observations_aggregate_every_storage_page(self):
        pages = [
            {
                "spans": [
                    _skill_span(f"s{i}", "root", "blog-post") for i in range(500)
                ],
                "spanMeta": {
                    "totalItems": 501,
                    "totalPages": 2,
                    "page": 1,
                    "limit": 500,
                },
            },
            {
                "spans": [_skill_span("last", "root", "visualize")],
                "spanMeta": {
                    "totalItems": 501,
                    "totalPages": 2,
                    "page": 2,
                    "limit": 500,
                },
            },
            {"spans": [], "spanMeta": {"totalItems": 0, "totalPages": 0}},
        ]
        with patch(
            "apps.core.views.labs_skill.get_default_trace_query_service"
        ) as factory:
            factory.return_value.list_skill_spans.side_effect = pages
            response = self.client.get(
                f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations",
                {
                    "fromTimestamp": "2026-01-01T00:00:00Z",
                    "toTimestamp": "2026-01-02T00:00:00Z",
                },
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()["data"]
        self.assertEqual(body["overview"]["calls"], 501)
        self.assertEqual(body["overview"]["scanned"], 501)
        self.assertEqual(body["overview"]["availableTraces"], 1)
        self.assertEqual(
            {item["name"] for item in body["skills"]}, {"blog-post", "visualize"}
        )

    def test_observations_refuse_an_incomplete_storage_page(self):
        scan = {
            "spans": [_skill_span("only", "root", "blog-post")],
            "spanMeta": {"totalItems": 501, "totalPages": 2, "page": 1, "limit": 500},
        }
        with patch(
            "apps.core.views.labs_skill.get_default_trace_query_service"
        ) as factory:
            factory.return_value.list_skill_spans.return_value = scan
            response = self.client.get(
                f"/api/v2/spaces/{self.space.uuid}/labs/skill/observations",
                {
                    "fromTimestamp": "2026-01-01T00:00:00Z",
                    "toTimestamp": "2026-01-02T00:00:00Z",
                },
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], 3035)
