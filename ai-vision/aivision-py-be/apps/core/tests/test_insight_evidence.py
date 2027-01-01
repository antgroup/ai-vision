"""Read-only evidence from synthetic OTLP through the native SigNoz provider."""

import json
from copy import deepcopy
from unittest.mock import patch

from django.test import TestCase, override_settings
from requests.exceptions import Timeout

from apps.core.models import (
    Agent,
    AgentTypeConfig,
    DataSource,
    ObservationSubjectBinding,
    Space,
)
from apps.core.services import insight_evidence as evidence
from apps.core.services.insight_source import InsightSourceError, _sample
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)
from apps.core.tests.insight_packs import PACKS, build_pack, details
from apps.core.trace_query.memory_budget import consume_bytes
from apps.core.trace_query.native_query import NativeTraceWindow


class InsightEvidenceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_local_user("reviewer")
        cls.space = Space.objects.create(name="Evidence", type=1, creator=cls.user)
        cls.member = create_test_space_member(space=cls.space, user=cls.user, role=1)
        kind = AgentTypeConfig.objects.create(agent_name="SDK", agent_product="sdk")
        cls.agent = create_test_agent(
            space=cls.space, agent_type=kind, agent_product="sdk", name="demo"
        )
        DataSource.objects.create(
            agent_type=kind,
            enabled=1,
            source_system="signoz",
            datasource_type="traces",
            config={
                "endpoint": "https://signoz.invalid",
                "agent_product_filter": "stored-sdk",
            },
        )
        payloads, _ = build_pack(PACKS / "commerce.json", 1797091200000)
        cls.detail = details(payloads["initial"])[1]  # recovered tool timeout
        for span in cls.detail["spans"]:
            span["resource_attributes"].update(
                {
                    "aivision.space.id": cls.space.uuid,
                    "aivision.agent.id": cls.agent.uuid,
                }
            )
        window = NativeTraceWindow(
            [cls.detail], project_id=cls.space.uuid, include_previews=True
        )
        cls.sample = _sample(window.rows[0])

    def setUp(self):
        self.transport = self.enterContext(
            patch(
                "apps.core.trace_query.signoz.provider._SigNozClient.get",
                side_effect=self.storage,
            )
        )

    def storage(self, path, *, params):
        self.assertEqual(params["space_id"], self.space.uuid)
        self.assertEqual(params["agent_product"], "stored-sdk")
        self.assertEqual(params["user"], self.user.uuid)
        self.assertEqual(
            json.loads(params["filters"]),
            [
                {
                    "field": "resource.attributes.aivision.agent.id",
                    "op": "=",
                    "value": self.agent.uuid,
                }
            ],
        )
        self.assertEqual(params["from"], self.sample["start_ms"])
        self.assertEqual(params["to"], self.sample["end_ms"] + 1)
        base = "/api/v1/ai-vision/traces"
        if path == base:
            self.assertEqual(params["trace_id"], self.sample["trace_id"])
            return {
                "data": [
                    {
                        "trace_id": self.sample["trace_id"],
                        "span_count": len(self.detail["spans"]),
                    }
                ]
            }
        self.assertEqual(path, base + "/" + self.sample["trace_id"])
        return deepcopy(self.detail)

    def read(self):
        return evidence.read_trace_evidence(
            space=self.space, user=self.user, agent=self.agent, sample=self.sample
        )

    def test_recovered_tool_error_includes_names_status_output_and_original_span_ids(
        self,
    ):
        expected = [s["span_id"] for s in self.detail["spans"]]
        self.detail["spans"].reverse()
        root, failed, retried, model = self.read()
        self.assertEqual(self.transport.call_count, 2)
        self.assertEqual(failed["operation"], "execute_tool")
        self.assertEqual(failed["duration_ms"], 2500)
        self.assertEqual(failed["status"], "ERROR")
        self.assertIn("超时", failed["output"])
        self.assertEqual(retried["name"], "lookup_refund_retry")
        self.assertEqual(retried["status"], "OK")
        self.assertIn("86 元", retried["output"])
        self.assertEqual(model["name"], "demo-assistant")
        self.assertEqual(model["output"], self.sample["output"])
        self.assertEqual(root["operation"], "invoke_agent")
        self.assertNotIn("output", root)
        self.assertEqual(
            [r["span_id"] for r in (root, failed, retried, model)],
            expected,
        )

    def test_legacy_kinds_and_flat_status_codes_stay_on_the_allowlist(self):
        root, failed, retried, model = self.detail["spans"]
        for span in self.detail["spans"]:
            del span["attributes"]["gen_ai.operation.name"]
        root["attributes"]["langfuse.observation.type"] = "agent"
        failed["attributes"]["gen_ai.span.kind"] = "TOOL"
        failed.update(status={}, status_code=2, status_message="private error")
        retried["attributes"]["openinference.span.kind"] = "tool"
        retried["status"] = "OK"
        model["attributes"]["gen_ai.span.kind"] = "LLM"
        model.pop("status")
        model["status_code"] = 1
        nodes = self.read()
        self.assertEqual(
            [(n["operation"], n["status"]) for n in nodes],
            [
                ("invoke_agent", "ERROR"),
                ("execute_tool", "ERROR"),
                ("execute_tool", "OK"),
                ("chat", "OK"),
            ],
        )
        self.assertEqual(nodes[-1]["output"], self.sample["output"])
        self.assertNotIn("private error", str(nodes))

    def test_explicit_operation_and_status_override_legacy_fields(self):
        _, failed, retried, model = self.detail["spans"]
        failed["attributes"]["gen_ai.span.kind"] = "LLM"
        failed["status_code"] = 1
        retried["attributes"]["gen_ai.operation.name"] = "chat"
        retried["attributes"]["gen_ai.span.kind"] = "TOOL"
        retried["attributes"]["aivision.normalization.sources"] = json.dumps(
            {"gen_ai.operation.name": "gen_ai.span.kind"}
        )
        model["attributes"]["langfuse.observation.type"] = "tool"
        model["status_code"] = 2
        _, error, retry, answer = self.read()
        self.assertEqual(
            (error["operation"], error["status"]), ("execute_tool", "ERROR")
        )
        self.assertEqual(retry["operation"], "execute_tool")
        self.assertIn("86 元", retry["output"])
        self.assertEqual((answer["operation"], answer["status"]), ("chat", "OK"))

    def test_verified_trace_without_supported_nodes_yields_no_evidence(self):
        for span in self.detail["spans"]:
            span["attributes"] = {"gen_ai.span.kind": "private-custom-kind"}
        self.assertEqual(self.read(), [])
        self.detail["spans"][-1]["trace_id"] = "different-trace"
        with self.assertRaises(InsightSourceError):
            self.read()

    def test_only_visible_output_is_returned_and_credentials_are_masked_before_clipping(
        self,
    ):
        root, failed, retried, model = self.detail["spans"]
        failed["status"] = {"code": "ERROR", "message": "raw-exception-secret"}
        failed["attributes"][
            "gen_ai.tool.call.result"
        ] = "Traceback (most recent call last): sensitive"
        retried["attributes"].update(
            {
                "gen_ai.tool.call.arguments": "input-sensitive",
                "gen_ai.tool.call.result": json.dumps(
                    {
                        "result": "approved token=hidden\nclientSecret=hidden2\n令牌：hidden5",
                        "args": "private-args",
                        "debug": "private-internal",
                    }
                ),
            }
        )
        model["attributes"]["gen_ai.output.messages"] = json.dumps(
            [
                {"role": "user", "content": "hidden-request"},
                {
                    "role": "assistant",
                    "reasoning_content": "hidden-rationale",
                    "content": [
                        {"type": "thinking", "text": "private-rationale"},
                        {
                            "type": "image_url",
                            "image_url": "https://private.invalid/media",
                        },
                        {
                            "type": "text",
                            "text": "answer a@example.test Bearer hidden3 password=hidden4 "
                            + "末" * 400,
                        },
                    ],
                    "tool_calls": [{"arguments": "hidden-call"}],
                },
            ]
        )
        nodes = self.read()
        self.assertNotIn("output", nodes[1])
        self.assertIn("approved", nodes[2]["output"])
        self.assertIn("answer", nodes[3]["output"])
        self.assertIn("[redacted]", nodes[3]["output"])
        self.assertLessEqual(len(nodes[3]["output"]), evidence.MAX_OUTPUT)
        raw = json.dumps(nodes, ensure_ascii=False)
        for value in (
            "private",
            "hidden",
            "example.test",
            "sensitive",
            "raw-exception",
            self.sample["input"],
        ):
            self.assertNotIn(value, raw)

    def test_unparseable_and_non_public_results_have_no_raw_fallback(self):
        _, failed, retried, model = self.detail["spans"]
        failed["attributes"]["gen_ai.tool.call.result"] = '{"text":"unfinished'
        retried["attributes"]["gen_ai.tool.call.result"] = {"arguments": "private"}
        retried["attributes"]["gen_ai.tool.name"] = "sk-private"
        model["attributes"]["gen_ai.output.messages"] = [
            {"role": "assistant", "content": "<think>hidden rationale</think>"},
        ]
        nodes = self.read()
        self.assertTrue(all("output" not in node for node in nodes))
        self.assertNotIn("name", nodes[2])

    def test_full_detail_identity_and_count_are_mandatory_even_for_unselected_spans(
        self,
    ):
        row = self.detail["spans"][0]
        valid = dict(self.detail, meta={"complete": True, "expectedSpanCount": 4})
        bad_spans = [
            dict(row, trace_id="foreign"),
            dict(row, span_id=""),
            row,
            None,
        ]
        invalid = [
            None,
            {},
            dict(valid, traceId="foreign"),
            dict(valid, spans=[]),
            dict(valid, view="outline"),
            dict(valid, meta={"complete": False, "expectedSpanCount": 4}),
            dict(valid, meta={"complete": True, "expectedSpanCount": 5}),
        ]
        for bad in bad_spans:
            invalid.append(
                dict(
                    valid,
                    spans=self.detail["spans"] + [bad],
                    meta={"complete": True, "expectedSpanCount": 5},
                )
            )
        with patch.object(evidence, "get_default_trace_query_service") as service:
            for index, detail in enumerate(invalid):
                with self.subTest(index=index):
                    service.return_value.get_trace_detail.return_value = detail
                    with self.assertRaises(InsightSourceError):
                        self.read()

    def test_scope_denial_is_not_replaced_by_less_restricted_data(self):
        self.detail["spans"][2]["resource_attributes"][
            "aivision.agent.id"
        ] = "another-agent"
        with self.assertRaises(InsightSourceError):
            self.read()
        self.assertEqual(self.transport.call_count, 1)
        self.transport.reset_mock()
        other = create_local_user("another-developer")
        create_test_space_member(space=self.space, user=other, role=2)
        with self.assertRaises(InsightSourceError):
            evidence.read_trace_evidence(
                space=self.space, user=other, agent=self.agent, sample=self.sample
            )
        self.member.role = 3
        self.member.save()
        with self.assertRaises(InsightSourceError):
            self.read()
        self.transport.assert_not_called()

    def test_invalid_source_and_transport_failures_never_return_partial_evidence(self):
        for overrides in (
            {"trace_id": "../unexpected"},
            {"end_ms": 0},
            {"start_ms": None},
        ):
            with (
                self.subTest(overrides=overrides),
                self.assertRaises(InsightSourceError),
            ):
                evidence.read_trace_evidence(
                    space=self.space,
                    user=self.user,
                    agent=self.agent,
                    sample=self.sample | overrides,
                )
        self.transport.assert_not_called()
        self.transport.side_effect = Timeout("private-upstream-body")
        with self.assertRaisesRegex(InsightSourceError, "^source_unavailable$"):
            self.read()

    def test_reassigned_agent_cannot_read_with_the_previously_authorized_object(self):
        other = create_local_user("new-owner")
        create_test_space_member(space=self.space, user=other, role=2)
        binding = ObservationSubjectBinding.objects.get(space=self.space, user=other)
        Agent.objects.filter(pk=self.agent.pk).update(
            observation_subject_binding=binding
        )
        with self.assertRaises(InsightSourceError):
            self.read()
        self.transport.assert_not_called()

    @override_settings(AIVISION_TRACE_REQUEST_MAX_BYTES=64)
    def test_provider_byte_budget_covers_both_detail_and_count(self):
        def limited(path, *, params):
            consume_bytes(40)
            return self.storage(path, params=params)

        self.transport.side_effect = limited
        with self.assertRaises(InsightSourceError):
            self.read()
        self.assertEqual(self.transport.call_count, 2)

    def test_long_trace_keeps_failed_calls_and_bounds_the_entire_response(self):
        root, failed, retried, model = self.detail["spans"]
        extras = []
        for i in range(20):
            item = deepcopy(retried)
            item["span_id"] = f"{i+10:016x}"
            item["attributes"]["gen_ai.tool.call.result"] = "x" * 2000
            extras.append(item)
        self.detail["spans"] = [root, model, *extras, failed, retried]
        nodes = self.read()
        self.assertEqual(nodes[0]["span_id"], failed["span_id"])
        self.assertEqual(nodes[-1]["span_id"], model["span_id"])
        self.assertEqual(len(nodes), 8)
        self.assertLessEqual(
            len(json.dumps(nodes, ensure_ascii=False)), evidence.MAX_CHARS
        )
