import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

from apps.core.models.observation import PilotToolEvidence
from apps.core.trace_query.semantics.pilot import PilotTool, pilot_tool_fields
from apps.core.views.labs_mcp import _mcp_span_info
from apps.core.views.labs_memory import _scan_memory_window
from apps.core.views.langfuse_ingest import _attribute_values, _normalize_otlp_request
from apps.core.views.pilot_ingest import _export_batch, _tool_call_attributes
from apps.core.views.v2_query import AgentDashboardQueryView


def tool(name, result="", **extra):
    return {
        "gen_ai.session.id": "session",
        "gen_ai.turn.id": "turn",
        "gen_ai.agent.id": "instance",
        "gen_ai.span.kind": "TOOL",
        "gen_ai.tool.type": "function",
        "gen_ai.tool.name": name,
        "gen_ai.tool.call.result": result,
        **extra,
    }


def discovery(server):
    return tool(
        "tool_search",
        json.dumps(
            {
                "status": "completed",
                "tools": [
                    {
                        "type": "namespace",
                        "name": f"mcp__{server}",
                        "tools": [{"name": "lookup", "type": "function"}],
                    }
                ],
            }
        ),
    )


def result_blocks(message):
    return json.dumps(
        [
            {"type": "text", "content": "Wall time: 0.12 seconds\nOutput:"},
            {"type": "text", "content": message},
        ]
    )


class PilotDeliveryTests(TestCase):
    def test_split_delivery_is_project_scoped_and_ambiguous_names_are_not_reused(self):
        project = (1, "project")
        other = (2, "project")
        declaration = PilotTool(discovery("notebook"), b"x" * 16, 1, 2)
        call = PilotTool(tool("lookup"), b"x" * 16, 3, 4)
        list(pilot_tool_fields([declaration], project=project))
        self.assertNotIn(
            "mcp.server_id", next(pilot_tool_fields([call], project=other))
        )
        self.assertEqual(
            next(pilot_tool_fields([call], project=project))["mcp.server_id"],
            "notebook",
        )
        previous = PilotTool(call.attributes, call.trace_id, 1, 2)
        self.assertNotIn(
            "mcp.server_id", next(pilot_tool_fields([previous], project=project))
        )
        list(
            pilot_tool_fields(
                [PilotTool(discovery("other"), call.trace_id, 2, 3)], project=project
            )
        )
        self.assertNotIn(
            "mcp.server_id", next(pilot_tool_fields([call], project=project))
        )
        PilotToolEvidence.objects.update(expires_at="2020-01-01T00:00:00Z")
        list(pilot_tool_fields([declaration], project=project))
        self.assertEqual(
            next(pilot_tool_fields([call], project=project))["mcp.server_id"],
            "notebook",
        )

    def test_http_outcome_requires_matching_call_id(self):
        project = (1, "project")
        fields = tool("lookup", **{"gen_ai.tool.call.id": "one"})
        entry = {
            **fields,
            "trace_id": "ab" * 16,
            "time_unix_nano": "150",
            "tool.result.status": "success",
            "event.id": "event",
            "event.name": "tool.result",
        }
        _tool_call_attributes([entry], project=project)
        for call_id, expected in (("one", "ok"), ("other", None), ("", None)):
            call = PilotTool(
                {**fields, "gen_ai.tool.call.id": call_id},
                bytes.fromhex("ab" * 16),
                120,
                150,
            )
            self.assertEqual(
                next(pilot_tool_fields([call], project=project)).get(
                    "pilot.tool.outcome"
                ),
                expected,
            )


class PilotSemanticsTests(SimpleTestCase):
    def test_background_dispatch_does_not_confirm_completion(self):
        message = (
            "Created At: 2026-12-14T12:00:01+08:00\n"
            "Tool is running as a background task with task id: group/task-1\n"
            "Task Details"
        )
        record = tool("run", message, **{"tool.result.status": "success"})
        self.assertEqual(self.normalize([record])[0]["status"]["code"], 0)
        self.assertNotIn(
            "pilot.tool.outcome", next(pilot_tool_fields([PilotTool(record, b"x", 1, 2)]))
        )

    def test_exit_metadata_overrides_transport_success_but_not_free_text(self):
        wrapped = [
            "Created At: 2026-12-14T12:00:01+08:00\nCompleted At: 2026-12-14T12:00:02+08:00\nCommand exited with code 1.\n\nDetails",
            '[{"role":"tool","parts":[{"type":"text","content":"(no output)\\n[exit code: 1]"}]}]',
            '[{"type":"text","content":"(no output)"},{"type":"text","content":"Exit code: 1"}]',
        ]
        for result in wrapped:
            record = tool("run", result, **{"tool.result.status": "success"})
            span = self.normalize([{**record, "status": 1}])[0]
            self.assertEqual(span["status"]["code"], 2)
            self.assertEqual(span["attributes"]["pilot.original.status_code"], "1")
            self.assertEqual(
                next(pilot_tool_fields([PilotTool(record, b"x", 1, 2)]))[
                    "pilot.tool.outcome"
                ],
                "error",
            )
        for text in ("Exit code: 1", "log\n" + wrapped[0], "text\n[exit code: 1]"):
            self.assertEqual(
                self.normalize([tool("run", text)])[0]["status"]["code"], 0
            )

    def test_wrapped_failure_and_cancelled_attempts(self):
        error = '{"error":"controlled"}'
        for raw in (
            result_blocks(error),
            "Wall time: 0.0063 seconds\nOutput:\n" + error,
        ):
            fields = tool("lookup", raw, **{"tool.result.status": "success"})
            self.assertEqual(self.normalize([fields])[0]["status"]["code"], 2)
            self.assertEqual(
                next(pilot_tool_fields([PilotTool(fields, b"x", 1, 2)]))[
                    "pilot.tool.outcome"
                ],
                "error",
            )
        sample = tool("lookup", "sample\nWall time: 1 seconds\nOutput:\n" + error)
        self.assertEqual(self.normalize([sample])[0]["status"]["code"], 0)
        for status in (0, 1, 2):
            attempt = tool(
                "mcp__notes__lookup",
                result_blocks("MCP tool call cancelled: no approval"),
                status=status,
            )
            span = self.normalize([attempt])[0]
            self.assertIsNone(_mcp_span_info(span))
            self.assertEqual(span["attributes"]["pilot.tool.outcome"], "cancelled")
            self.assertEqual(span["status"]["code"], status or 2)

    def test_service_and_business_counts_are_distinct(self):
        spans = self.normalize(
            [
                tool("mcp__notes__" + name)
                for name in ("lookup", "save", "clean", "scope")
            ]
        )
        stats = _scan_memory_window(
            spans,
            {
                "notes": {
                    "searchTools": ["lookup"],
                    "writeTools": ["save"],
                    "manageTools": ["clean"],
                }
            },
        )["overview"]
        self.assertEqual(
            [
                stats[key]
                for key in ("calls", "operationCalls", "managementCalls", "otherCalls")
            ],
            [4, 2, 1, 1],
        )

    def normalize(self, records, product="NewAgent", namespace="loongsuite-pilot"):
        request = ExportTraceServiceRequest()
        resource = request.resource_spans.add()
        resource.resource.attributes.add(
            key="service.namespace"
        ).value.string_value = namespace
        scope = resource.scope_spans.add()
        for index, record in enumerate(records):
            span = scope.spans.add(
                trace_id=record.get("trace_id", b"x" * 16),
                span_id=(index + 1).to_bytes(8),
                start_time_unix_nano=record.get("start", 10 * index + 1),
                end_time_unix_nano=record.get("end", 10 * index + 2),
            )
            span.status.code = record.get("status", 0)
            for key, value in record.items():
                if key not in {"trace_id", "start", "end", "status"}:
                    span.attributes.add(key=key).value.string_value = value
        with patch(
            "apps.core.views.langfuse_ingest.native_agent_product_filter",
            return_value=product,
        ):
            payload = _normalize_otlp_request(
                request, "", agent=SimpleNamespace(agent_product=product)
            )
        normalized = ExportTraceServiceRequest.FromString(payload)
        return [
            {
                "span_id": span.span_id.hex(),
                "trace_id": span.trace_id.hex(),
                "attributes": _attribute_values(span.attributes),
                "status": {"code": span.status.code},
            }
            for span in normalized.resource_spans[0].scope_spans[0].spans
        ]

    def test_memory_and_mcp_consume_the_same_pilot_identity_for_any_agent(self):
        header = "Wall time: 0.1 seconds\nOutput:\n"
        records = [
            tool(
                "lookup",
                header + '{"hits":[{"memory":{"text":"sample"}}]}',
                start=15,
                end=17,
            ),
            discovery("notebook"),
            tool("lookup", header + json.dumps({"result": '{"hits":[]}'})),
            tool(
                "lookup", result_blocks("Error calling tool 'lookup': HTTP error 404")
            ),
            tool("other", **{"mcp.server_id": "catalog"}),
            tool("mcp__another__other"),
        ]
        for product in ("Cursor", "OpenCode", "NewAgent"):
            with self.subTest(product=product):
                spans = self.normalize(records, product)
                self.assertEqual(_mcp_span_info(spans[0]), ("notebook", "lookup"))
                self.assertEqual(_mcp_span_info(spans[-2]), ("catalog", "other"))
                self.assertEqual(_mcp_span_info(spans[-1]), ("another", "other"))
                self.assertEqual(spans[0]["attributes"]["gen_ai.tool.name"], "lookup")
                self.assertEqual(
                    spans[0]["attributes"]["gen_ai.tool.call.result"],
                    records[0]["gen_ai.tool.call.result"],
                )
                result = _scan_memory_window(
                    spans, {"notebook": {"searchTools": ["lookup"]}}
                )
                overview = result["overview"]
                self.assertEqual(overview["calls"], 3)
                self.assertEqual(overview["searchResultCalls"], 2)
                self.assertEqual(overview["searchHitCalls"], 1)
                self.assertEqual(overview["errors"], 1)
                self.assertEqual(overview["unknownStatusCalls"], 2)

    def test_ambiguous_future_and_unrelated_declarations_are_not_evidence(self):
        records = [
            tool("lookup"),
            discovery("one"),
            tool("lookup", trace_id=b"y" * 16),
            tool("lookup", **{"gen_ai.turn.id": "another"}),
            tool("lookup", **{"gen_ai.session.id": "another"}),
            tool("lookup", **{"gen_ai.agent.id": "another"}),
            tool("lookup", **{"gen_ai.tool.type": "builtin"}),
            tool("lookup", result_blocks("MCP tool call cancelled: no approval")),
            tool(
                "lookup",
                result_blocks("MCP tool call requires approval, but policy denied"),
            ),
        ]
        spans = self.normalize(records)
        self.assertFalse(any(_mcp_span_info(span) for span in spans))
        self.assertEqual(
            [span["attributes"]["pilot.tool.outcome"] for span in spans[-2:]],
            ["cancelled", "blocked"],
        )
        for batch in (
            [discovery("one"), discovery("two"), tool("lookup")],
            [{**discovery("one"), "status": 2}, tool("lookup")],
            [tool("mcp__one__lookup", **{"tool.result.status": "blocked"})],
            [tool("tool_search", "{bad json"), tool("lookup")],
            [
                tool("unrelated", discovery("one")["gen_ai.tool.call.result"]),
                tool("lookup"),
            ],
        ):
            self.assertIsNone(_mcp_span_info(self.normalize(batch)[-1]))
        unrelated = self.normalize(
            [discovery("one"), tool("lookup")], namespace="unrelated"
        )
        self.assertIsNone(_mcp_span_info(unrelated[-1]))

    def test_exit_headers_and_structured_errors_do_not_promote_unknown_to_success(self):
        header = (
            "Chunk ID: abc0\nWall time: 1 seconds\nProcess exited with code 7\nOutput:"
        )
        spans = self.normalize(
            [
                tool("run", header),
                tool("run", "Exit code: 0\nOutput:\n" + header),
                tool("run", "sample\n" + header),
                tool("run", '{"isError":true}'),
                tool("run", header, status=1),
                tool("run", '{"exit_code":0}', status=2),
                tool("run", "[REDACTED]"),
            ]
        )
        self.assertEqual(
            [span["status"]["code"] for span in spans], [2, 1, 0, 2, 1, 2, 0]
        )

    def test_http_and_traces_preserve_raw_events_and_explicit_cache_zero(self):
        alias = "gen_ai.usage.cache_write_input_tokens"
        canonical = "gen_ai.usage.cache_creation.input_tokens"
        records = [
            discovery("one"),
            tool("lookup", '{"exit_code":1}'),
            {"gen_ai.span.kind": "LLM", alias: "42"},
            {"gen_ai.span.kind": "LLM", alias: "42", canonical: "0"},
        ]
        entries = [
            {
                **record,
                "event.name": "tool.result" if index < 2 else "llm.response",
                "event.id": str(index),
                "trace_id": "ab" * 16,
                "time_unix_nano": str(10_000_000 * (index + 1)),
            }
            for index, record in enumerate(records)
        ]
        request = _export_batch(
            entries,
            agent_id="agent",
            product_filter="Example",
            app="example",
            topic=None,
            call_attributes=_tool_call_attributes(entries),
        )
        fields = [
            _attribute_values(log.attributes)
            for resource in request.resource_logs
            for scope in resource.scope_logs
            for log in scope.log_records
        ]
        spans = self.normalize(records)
        self.assertEqual(json.loads(fields[1]["pilot.raw_event"]), entries[1])
        self.assertEqual(fields[1]["agentic.tool.type"], "mcp")
        self.assertEqual(fields[1]["mcp.server_id"], "one")
        self.assertEqual(fields[1]["error.type"], "tool.error")
        self.assertEqual([entry[canonical] for entry in fields[2:]], [42, 0])
        self.assertEqual(
            [int(span["attributes"][canonical]) for span in spans[2:]], [42, 0]
        )

    @patch("apps.core.views.v2_query.requests.post")
    def test_event_stream_has_a_bounded_default_and_respects_caller_limits(self, post):
        post.return_value.json.return_value = {"rows": [], "columns": []}
        for key, params, expected in (
            ("example.overview.event_stream", {}, {"limit": 1000}),
            ("other.overview.event_stream", {"limit": 10}, {"limit": 10}),
            ("example.tokens.timeseries", {}, {}),
        ):
            AgentDashboardQueryView._execute_query(
                endpoint="http://example.invalid",
                access_token="",
                query_key=key,
                params=params,
            )
            self.assertEqual(post.call_args.kwargs["json"]["params"], expected)
