"""Run the real graph, worker, evidence selection and HTTP API on synthetic data."""

import json
import os
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from langsmith.run_helpers import get_tracing_context
from rest_framework.test import APIClient

from apps.core.models import AgentTypeConfig, Insight, Space
from apps.core.services import insights
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)
from apps.core.tests.insight_packs import PACKS, details
from apps.core.tests.insight_volume import build_day
from apps.core.tests.test_insight_history import NOW
from apps.core.tests.test_insight_packs import annotated_trial
from apps.core.trace_query.native_query import NativeTraceWindow

PACK = PACKS / "commerce.json"


def decision(evidence):
    result = Mock(status_code=200)
    result.json.return_value = {
        "execution": {
            "status": "succeeded",
            "evidence": {"rendered_prompt": "PRIVATE"},
        },
        "metrics": [
            {
                "name": "topic_coverage",
                "verdict": "good",
                "reason": "ok",
                "evidence": evidence,
            }
        ],
    }
    return result


@override_settings(
    AIVISION_NATIVE_TRACE_DELETE_ENABLED=False,
    AIVISION_TRACE_DELETION_EPOCH="",
    AGENTLENS_BASE_URL="https://trial.invalid",
    AGENTLENS_TOKEN="fixture",
)
class InsightAgentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_local_user("agentowner")
        cls.space = Space.objects.create(name="Review", type=1, creator=cls.user)
        create_test_space_member(space=cls.space, user=cls.user, role=1)
        kind = AgentTypeConfig.objects.create(agent_name="SDK", agent_product="sdk")
        cls.agent = create_test_agent(
            space=cls.space, agent_type=kind, agent_product="sdk", name="commerce"
        )

    def setUp(self):
        self.enterContext(
            patch(
                "apps.core.services.insights.assessor_revision", return_value="fixture"
            )
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.base = f"/api/v1/spaces/{self.space.uuid}/insights"
        self.query = f"?agent_uuid={self.agent.uuid}"
        self.config = {
            "direction": "negative",
            "question": json.loads(PACK.read_text())["focus"],
            "model_connection_uuid": "demo-model",
            "days": 1,
            "sample_size": 100,
            "errors_only": False,
            "interval_minutes": None,
            "investigate": True,
        }
        clock = self.enterContext(patch("apps.core.services.insights.timezone"))
        self.enterContext(patch("apps.core.services.insight_execution.timezone", clock))
        self.clock = clock.now
        self.clock.return_value = NOW
        self.source = self.enterContext(
            patch("apps.core.services.insight_source.get_default_trace_query_service")
        ).return_value
        self.enterContext(
            patch(
                "apps.core.services.insight_evidence.get_default_trace_query_service",
                return_value=self.source,
            )
        )
        self.http = self.enterContext(
            patch("apps.core.services.insight_analysis.requests.post")
        )
        self.http.side_effect = self.respond
        self.source.get_trace_detail.side_effect = self.read
        self.decisions = []
        self.compare = True

    def load(self, offsets=(1,)):
        self.expected, self.details = {}, {}
        for offset in offsets:
            payload, answers = build_day(PACK, NOW.date() - timedelta(days=offset))
            self.expected.update(answers)
            for item in details(payload):
                for span in item["spans"]:
                    span["resource_attributes"]["aivision.agent.id"] = self.agent.uuid
                item["meta"] = {
                    "complete": True,
                    "expectedSpanCount": len(item["spans"]),
                }
                self.details[item["traceId"]] = item
        window = NativeTraceWindow(
            self.details.values(),
            project_id=self.space.uuid,
            include_previews=True,
        )

        def listing(*, query_params, **kwargs):
            result = window.list(query_params)
            result["meta"]["agent_uuid"] = self.agent.uuid
            return result

        self.source.list_traces.side_effect = listing

    def read(self, *, trace_id, query_params, **kwargs):
        self.assertEqual(query_params["agent_uuid"], self.agent.uuid)
        return self.details[trace_id]

    def create(self, **kwargs):
        created = self.client.post(
            self.base + self.query, self.config | kwargs, format="json"
        )
        self.assertEqual(created.status_code, 200, created.content)
        self.job = Insight.objects.get(uuid=created.json()["data"]["uuid"])
        self.url = self.base + "/" + self.job.uuid
        Insight.objects.filter(pk=self.job.pk).update(due_at=NOW, gmt_create=NOW)

    def execute(self, state="complete"):
        self.assertTrue(insights.run_next())
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, state, self.job.error)
        return self.client.get(self.url + self.query).json()

    def respond(self, *args, **kwargs):
        self.assertIs(get_tracing_context()["enabled"], False)
        batch = kwargs["json"]["test_input"]["spans"][0]["batch"]
        if "samples" in batch or "practices" in batch:
            return annotated_trial(batch, self.expected)
        self.assertNotIn("trace_id", str(batch))
        self.assertNotIn("span_id", str(batch))
        self.assertNotIn("PRIVATE", str(batch))
        self.decisions.append(batch)
        if "candidates" in batch:
            factor = (
                "按标价计算退款"
                if batch["direction"] == "negative"
                else "按商品实付额核算"
            )
            candidate = next(
                item for item in batch["candidates"] if item["subcategory"] == factor
            )
            return decision({"action": "inspect", "index": candidate["index"]})
        if batch["can_compare"] and self.compare:
            return decision({"action": "compare"})
        citations = [
            span["ref"]
            for case in batch["observations"]
            for span in case["spans"]
            if span["operation"] in ("execute_tool", "chat")
        ]
        return decision(
            {
                "action": "finish",
                "verdict": "supported",
                "refs": citations,
                "finding": (
                    "两次查询都返回了扣券后的可退金额。问题样本的答复采用标价，对照样本则采用实付额。"
                    if len(batch["observations"]) == 2
                    else "答复使用了查询返回的实付额。"
                ),
                "next_step": "分别用有券和无券订单测试，核对最终答复金额与工具返回的可退金额。",
            }
        )

    def test_yesterday_pair_and_private_execution_tree(self):
        self.load()
        self.create(
            period="yesterday", time_zone="Asia/Shanghai", record_execution=True
        )
        with (
            patch.dict(os.environ, {"LANGSMITH_TRACING": "true"}),
            patch("langsmith.client.Client.create_run") as exported,
        ):
            detail = self.execute()
            exported.assert_not_called()
        job = detail["data"]
        self.assertGreaterEqual(job["analyzed"], 50)
        self.assertEqual(job["analyzed"], len(self.expected))
        self.assertEqual(self.http.call_count, 6)
        self.assertEqual(
            [row.get("can_compare") for row in self.decisions], [None, True, False]
        )
        self.assertEqual(self.source.get_trace_detail.call_count, 2)
        review = job["investigation"]
        self.assertEqual(review["subcategory"], "按标价计算退款")
        self.assertEqual(review["verdict"], "supported")
        selected = [
            call.kwargs["trace_id"]
            for call in self.source.get_trace_detail.call_args_list
        ]
        first, second = (self.expected[key] for key in selected)
        self.assertEqual(first["request"], second["request"])
        self.assertEqual([first["outcome"], second["outcome"]], ["problem", "success"])
        self.assertEqual(
            review["evidence"],
            [
                {
                    "trace_id": key,
                    "span_id": span["span_id"],
                    "operation": span["attributes"]["gen_ai.operation.name"],
                }
                for key in selected
                for span in self.details[key]["spans"][1:]
            ],
        )
        cases = self.decisions[-1]["observations"]
        self.assertEqual(cases[0]["spans"][1]["output"], cases[1]["spans"][1]["output"])
        self.assertNotEqual(
            cases[0]["spans"][2]["output"], cases[1]["spans"][2]["output"]
        )
        runs = self.client.get(self.url + "/runs" + self.query).json()
        spans = runs["data"]["items"][0]["trace"]["spans"]
        self.assertEqual(
            [
                s["attributes"]["langgraph.node"]
                for s in spans
                if "langgraph.node" in s["attributes"]
            ],
            [
                "sample",
                "reuse",
                "assess",
                "assess",
                "focus",
                "stratify",
                "discover",
                "aggregate",
                "pair",
                "plan",
                "inspect",
                "review",
                "inspect",
                "review",
            ],
        )
        self.assertEqual(
            spans[0]["attributes"]["gen_ai.operation.name"], "invoke_agent"
        )
        by_id = {s["span_id"]: s for s in spans}
        for span in spans:
            if span["name"] == "insight.model":
                self.assertEqual(span["attributes"]["gen_ai.operation.name"], "chat")
                self.assertIn(
                    by_id[span["parent_span_id"]]["name"],
                    (
                        "insight.assess",
                        "insight.discover",
                        "insight.classify",
                        "insight.plan",
                        "insight.review",
                    ),
                )
            if span["name"] == "insight.inspect":
                self.assertEqual(
                    span["attributes"]["gen_ai.operation.name"], "execute_tool"
                )
            if span["name"] == "insight.pair":
                self.assertEqual(
                    span["attributes"]["insight.pair_count"],
                    sum(bool(row["comparison_id"]) for row in job["traces"]),
                )
        for private in [
            *selected,
            "PRIVATE",
            first["request"],
            review["finding"],
            self.job.question,
        ]:
            self.assertNotIn(private, str(runs))
        self.assertNotIn("PRIVATE", str(detail))
        if directory := os.environ.get("AIVISION_INSIGHT_AGENT"):
            (Path(directory) / "agent.json").write_text(
                json.dumps({"detail": detail, "run": runs}, ensure_ascii=False),
                encoding="utf-8",
            )

    def test_week_positive_can_finish_after_one_read_without_recording(self):
        self.load(range(7, 14))
        self.compare = False
        self.create(
            period="previous_week",
            time_zone="Asia/Shanghai",
            days=7,
            sample_size=500,
            direction="positive",
        )
        result = self.execute()["data"]
        self.assertEqual(result["analyzed"], len(self.expected))
        self.assertGreaterEqual(result["analyzed"], 350)
        self.assertEqual(result["investigation"]["subcategory"], "按商品实付额核算")
        self.assertTrue(self.decisions[-1]["can_compare"])
        self.assertEqual(self.source.get_trace_detail.call_count, 1)
        targets = sum(row["outcome"] == "success" for row in self.expected.values())
        self.assertEqual(
            self.http.call_count,
            (len(self.expected) + 39) // 40 + (targets + 39) // 40 + 1 + 2,
        )
        self.assertEqual(
            set(
                self.http.call_args_list[-3].kwargs["json"]["test_input"]["spans"][0][
                    "batch"
                ]
            ),
            {"practices"},
        )
        self.assertFalse(self.job.runs.exists())
        self.assertEqual(
            self.client.get(self.url + "/runs" + self.query).status_code, 404
        )

    def test_disabled_or_inapplicable_review(self):
        for invalid in (
            {"investigate": 1},
            {"investigate": "true"},
            {"direction": "usage"},
        ):
            response = self.client.post(
                self.base + self.query, self.config | invalid, format="json"
            )
            self.assertEqual(response.status_code, 400)
        self.load()
        self.create(investigate=False)
        self.assertFalse(self.execute()["data"]["investigation"])
        self.source.get_trace_detail.assert_not_called()
        self.assertFalse(self.decisions)

    def test_reject_unknown_case_references_and_repeat_comparisons_atomically(self):
        self.load()
        for stage, invalid in [
            (1, {"action": "inspect", "index": True}),
            (1, {"action": "inspect", "index": 0, "trace_id": "foreign"}),
            (
                2,
                {
                    "action": "finish",
                    "verdict": "supported",
                    "finding": "guess",
                    "next_step": "check",
                    "refs": [999],
                },
            ),
            (
                3,
                {
                    "action": "finish",
                    "verdict": "supported",
                    "finding": "guess",
                    "next_step": "check",
                    "refs": [1],
                },
            ),
            (3, {"action": "compare"}),
            (
                3,
                {
                    "action": "finish",
                    "verdict": "inconclusive",
                    "finding": "partial",
                    "next_step": "check",
                    "refs": [5],
                },
            ),
        ]:
            with self.subTest(invalid=invalid):
                self.decisions.clear()
                self.source.get_trace_detail.reset_mock()

                def reply(*args, invalid=invalid, stage=stage, **kwargs):
                    valid = self.respond(*args, **kwargs)
                    return decision(invalid) if len(self.decisions) == stage else valid

                self.http.side_effect = reply
                self.create(record_execution=True)
                job = self.execute("failed")["data"]
                self.assertEqual(job["error"], "invalid_analysis")
                self.assertFalse(
                    job["traces"] or job["investigation"] or job["through_ms"]
                )
                self.assertEqual(self.source.get_trace_detail.call_count, stage - 1)
                self.assertEqual(
                    self.job.runs.get().spans[-1]["status"]["code"], "ERROR"
                )

    def test_pause_during_read_prevents_next_model_call(self):
        self.load()
        self.create(interval_minutes=15, record_execution=True)

        def pause(**kw):
            insights.change_state(Insight.objects.get(pk=self.job.pk), "pause")
            return self.read(**kw)

        self.source.get_trace_detail.side_effect = pause
        result = self.execute("paused")["data"]
        self.assertFalse(result["traces"] or result["investigation"])
        self.assertEqual(len(self.decisions), 1)
        self.assertEqual(self.job.runs.get().state, "interrupted")

    def test_continuous_empty_window_keeps_last_review(self):
        self.load()
        self.create(interval_minutes=15)
        first = self.execute("active")["data"]
        self.assertTrue(first["investigation"])
        self.clock.return_value = NOW + timedelta(minutes=30)
        self.load(())
        self.http.reset_mock()
        self.assertEqual(
            self.execute("active")["data"]["investigation"], first["investigation"]
        )
        self.http.assert_not_called()

    def test_no_target_skips_planning_even_across_multiple_batches(self):
        self.load()
        self.create(record_execution=True)

        def no_targets(*args, **kwargs):
            batch = kwargs["json"]["test_input"]["spans"][0]["batch"]
            return decision(
                {
                    "assessments": [
                        [i, "pending", "Target", "Needs confirmation", False]
                        for i in range(len(batch["samples"]))
                    ],
                }
            )

        self.http.side_effect = no_targets
        report = self.execute()["data"]
        self.assertFalse(report["investigation"] or report["categories"])
        self.assertEqual(report["analyzed"], len(self.expected))
        self.assertEqual(self.http.call_count, 2)
        self.source.get_trace_detail.assert_not_called()

    def test_no_visible_operations_allows_only_inconclusive_with_no_citations(self):
        self.load()
        self.create()

        def untyped(**kwargs):
            result = self.read(**kwargs)
            for span in result["spans"]:
                span["attributes"] = {}
            return result

        def insufficient(*args, **kwargs):
            batch = kwargs["json"]["test_input"]["spans"][0]["batch"]
            if "observations" not in batch:
                return self.respond(*args, **kwargs)
            self.assertFalse(batch["can_compare"])
            self.assertEqual(batch["observations"], [{"role": "target", "spans": []}])
            return decision(
                {
                    "action": "finish",
                    "verdict": "inconclusive",
                    "refs": [],
                    "finding": "缺少可复核的工具输出。\n令牌：PRIVATE",
                    "next_step": "检查是否采集了工具返回值。\nclient_secret=PRIVATE",
                }
            )

        self.source.get_trace_detail.side_effect = untyped
        self.http.side_effect = insufficient
        review = self.execute()["data"]["investigation"]
        self.assertEqual(review["verdict"], "inconclusive")
        self.assertEqual(review["evidence"], [])
        self.assertNotIn("PRIVATE", str(review))
        self.assertEqual(self.source.get_trace_detail.call_count, 1)

    def test_review_cannot_establish_a_finding_from_empty_root_spans(self):
        self.load()
        self.create()

        def roots_only(**kwargs):
            detail = self.read(**kwargs)
            for span in detail["spans"]:
                span["attributes"] = {"gen_ai.operation.name": "invoke_agent"}
            return detail

        def unsupported(*args, **kwargs):
            batch = kwargs["json"]["test_input"]["spans"][0]["batch"]
            if "observations" not in batch:
                return self.respond(*args, **kwargs)
            return decision(
                {
                    "action": "finish",
                    "verdict": "supported",
                    "finding": "No visible result",
                    "next_step": "Check",
                    "refs": [1],
                }
            )

        self.source.get_trace_detail.side_effect = roots_only
        self.http.side_effect = unsupported
        report = self.execute("failed")["data"]
        self.assertEqual(report["error"], "invalid_analysis")
        self.assertFalse(report["traces"] or report["through_ms"])

    def test_invalid_discovery_retries_only_topics_after_reloading_the_job(self):
        self.load()
        self.create(record_execution=True, investigate=False)
        requests = []

        def model(*args, **kwargs):
            batch = kwargs["json"]["test_input"]["spans"][0]["batch"]
            requests.append((batch.get("direction"), len(batch["samples"])))
            if "direction" in batch and sum(d is not None for d, _ in requests) <= 2:
                # No assignment may be manufactured for an undefined label.
                return decision(
                    {
                        "labels": [],
                        "rows": [[i, 7] for i in range(len(batch["samples"]))],
                    }
                )
            return self.respond(*args, **kwargs)

        self.http.side_effect = model
        for _ in range(2):
            data = self.execute("failed")["data"]
            self.assertEqual(data["error"], "invalid_analysis")
            self.assertFalse(data["traces"] or data["through_ms"] or data["categories"])
            self.assertNotIn("pending_decisions", data)
            self.assertFalse(self.job.traces.exists())
            self.assertFalse(insights.run_next())
            response = self.client.patch(
                self.url + self.query, {"action": "retry"}, format="json"
            )
            self.assertEqual(response.status_code, 200)
        report = self.execute()["data"]
        self.assertEqual(report["analyzed"], len(self.expected))
        self.assertEqual(
            sum(size for direction, size in requests if direction is None),
            len(self.expected),
        )
        runs = list(self.job.runs.order_by("pk"))
        self.assertEqual([r.state for r in runs], ["failed", "failed", "succeeded"])
        for run in runs[1:]:
            nodes = {s["name"]: s["attributes"] for s in run.spans}
            self.assertEqual(
                nodes["insight.reuse"]["insight.reused_count"], len(self.expected)
            )
            self.assertNotIn("insight.assess", nodes)
        self.assertIsNone(self.job.pending_decisions)

    def test_partial_detail_does_not_publish_or_send_review(self):
        self.load()
        self.create()
        self.source.get_trace_detail.side_effect = None
        self.source.get_trace_detail.return_value = {"view": "outline"}
        failed = self.execute("failed")["data"]
        self.assertEqual(failed["error"], "source_unavailable")
        self.assertFalse(
            failed["traces"] or failed["investigation"] or failed["through_ms"]
        )
        self.assertEqual(len(self.decisions), 1)

    def test_window_audit_rejects_missing_duplicate_foreign_or_mislabeled_members_before_review(
        self,
    ):
        self.load()
        original = insights._build_evidence
        for fault in ("missing", "duplicate", "foreign", "non_target", "unlisted"):

            def damage(*args, fault=fault, **kwargs):
                rows = original(*args, **kwargs)
                if fault == "missing":
                    return rows[1:]
                if fault == "duplicate":
                    return rows + [rows[0]]
                if fault == "foreign":
                    rows[0].trace_id = "0" * 32
                if fault == "non_target":
                    next(r for r in rows if r.outcome == "success").category = "Wrong"
                if fault == "unlisted":
                    next(r for r in rows if r.category).subcategory = "Unlisted"
                return rows

            with (
                self.subTest(fault=fault),
                patch.object(insights, "_build_evidence", side_effect=damage),
            ):
                self.create(record_execution=True)
                report = self.execute("failed")["data"]
                self.assertEqual(report["error"], "invalid_analysis")
                self.assertFalse(report["through_ms"] or report["traces"])
                self.assertEqual(self.source.get_trace_detail.call_count, 0)
                self.assertEqual(
                    self.job.runs.get().spans[-1]["name"], "insight.aggregate"
                )

    def test_aggregate_exposes_only_counts_for_unknown_and_unmatched(self):
        self.load()
        self.create(record_execution=True, investigate=False)
        job = self.execute()["data"]
        trace = self.job.runs.get().spans
        attrs = {s["name"]: s["attributes"] for s in trace}
        self.assertIn("insight.stratify", attrs)
        self.assertEqual(attrs["insight.stratify"]["insight.batch_count"], 1)
        self.assertGreater(attrs["insight.stratify"]["insight.contrast_count"], 0)
        self.assertEqual(attrs["insight.aggregate"]["insight.unknown_count"], 2)
        self.assertEqual(
            attrs["insight.aggregate"]["insight.unmatched_count"],
            sum(r["category"] == "__unmatched__" for r in job["traces"]),
        )
        self.assertEqual(self.http.call_count, 3)
        for row in self.expected.values():
            self.assertNotIn(row["request"], str(trace))

    def test_neutral_decisions_are_reused_in_both_directions_with_different_questions(
        self,
    ):
        self.load()
        snapshots = []
        for i, direction in enumerate(("positive", "negative")):
            self.http.reset_mock()
            self.create(
                direction=direction,
                question=f"新的问题 {i}",
                record_execution=True,
                investigate=False,
            )
            data = self.execute()["data"]
            snapshots.append(
                {
                    row["trace_id"]: (row["outcome"], row["reason"])
                    for row in data["traces"]
                }
            )
            calls = [
                c.kwargs["json"]["test_input"]["spans"][0]["batch"]
                for c in self.http.call_args_list
            ]
            neutral = [b for b in calls if "direction" not in b]
            self.assertEqual(len(neutral), 0 if i else 2)
            for batch in neutral:
                self.assertEqual(set(batch), {"samples"})
                for sample in batch["samples"]:
                    self.assertEqual(
                        set(sample), {"index", "input", "output", "truncated"}
                    )
            for b in calls[len(neutral) :]:
                self.assertEqual(b["question"], f"新的问题 {i}")
                self.assertEqual(b["direction"], direction)
                by_text = {
                    (v["request"], v["reply"]): v for v in self.expected.values()
                }
                for sample in b["samples"]:
                    gold = by_text[sample["input"], sample["output"]]
                    self.assertEqual(gold["outcome"], "problem" if i else "success")
                    self.assertEqual(sample["observation"], "要求 → " + gold["reason"])
            spans = self.job.runs.get().spans
            counts = [
                s["attributes"]["insight.reused_count"]
                for s in spans
                if s["name"] == "insight.reuse"
            ]
            self.assertEqual(counts, [len(self.expected) if i else 0])
        self.assertEqual(*snapshots)

    def test_topic_reply_cannot_reverse_a_decision_or_publish_partial_results(self):
        self.load()
        self.create(investigate=False)

        def rewrite(*args, **kwargs):
            reply = self.respond(*args, **kwargs)
            batch = kwargs["json"]["test_input"]["spans"][0]["batch"]
            if "direction" in batch:
                reply.json.return_value["metrics"][0]["evidence"]["outcomes"] = [
                    {"outcome": "success", "reason": "overwrite"}
                    for _ in batch["samples"]
                ]
            return reply

        self.http.side_effect = rewrite
        data = self.execute("failed")["data"]
        self.assertEqual(data["error"], "invalid_analysis")
        self.assertFalse(data["through_ms"] or data["traces"] or data["categories"])

    def test_partial_overlap_assesses_only_the_remaining_rows(self):
        self.load()
        self.create(investigate=False, sample_size=40)
        first = self.execute()["data"]
        prior = {row["trace_id"] for row in first["traces"]}
        self.assertEqual(len(prior), 40)
        self.http.reset_mock()
        self.create(direction="positive", investigate=False, record_execution=True)
        second = self.execute()["data"]
        self.assertEqual(len(second["traces"]), len(self.expected))
        batches = [
            c.kwargs["json"]["test_input"]["spans"][0]["batch"]
            for c in self.http.call_args_list
        ]
        self.assertEqual(sum("direction" not in b for b in batches), 1)
        self.assertCountEqual(
            [(r["input"], r["output"]) for r in batches[0]["samples"]],
            [
                (row["request"], row["reply"])
                for k, row in self.expected.items()
                if k not in prior
            ],
        )
        self.assertEqual(
            next(
                s["attributes"]["insight.reused_count"]
                for s in self.job.runs.get().spans
                if s["name"] == "insight.reuse"
            ),
            40,
        )

    def test_invalid_fields_share_one_bounded_recheck_before_publication(self):
        from .test_insight_pipeline import sample

        source = [sample(i, f"Weight of box {i}?", "2 kg") for i in range(80)]
        calls = []

        def respond(*args, **kwargs):
            batch = kwargs["json"]["test_input"]["spans"][0]["batch"]
            self.assertNotIn("direction", batch)
            calls.append([s["input"] for s in batch["samples"]])
            rows = [
                [i, "provided", "2 kg", "2000 g", False]
                for i in range(len(batch["samples"]))
            ]
            if len(calls) == 1:
                rows[5][1] = "unrecognized"
            elif len(calls) == 2:
                rows[1][4] = 1
            else:
                rows[1] = [1, "pending", "Final weight", "Awaiting scale", False]
            return decision({"assessments": rows})

        self.http.side_effect = respond
        self.create(investigate=False, record_execution=True)
        with patch.object(insights, "sample_traces", return_value=(source, 80)):
            report = self.execute()["data"]
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[2], [calls[0][5], calls[1][1]])
        self.assertEqual(report["analyzed"], 80)
        self.assertEqual(
            [r["trace_id"] for r in report["traces"] if r["outcome"] == "unknown"],
            ["3"],
        )
        self.assertEqual(len({r["trace_id"] for r in report["traces"]}), 80)
        spans = self.job.runs.get().spans
        self.assertEqual(
            [
                s["attributes"]["insight.sample_count"]
                for s in spans
                if s["name"] == "insight.model"
            ],
            [40, 40, 2],
        )
        self.assertNotIn("Weight of box", str(spans))

    def test_recheck_never_exceeds_budget_or_publishes_incomplete_decisions(self):
        from .test_insight_pipeline import sample

        source = [sample(i, f"Check {i}", "Done") for i in range(80)]
        for mode, calls in (
            ("no_room", 2),
            ("invalid_again", 3),
            ("duplicate", 1),
            ("overflow", 2),
        ):
            with self.subTest(mode=mode):
                self.create(investigate=False)
                self.http.reset_mock()

                def respond(*args, mode=mode, **kwargs):
                    batch = kwargs["json"]["test_input"]["spans"][0]["batch"]
                    self.assertNotIn("direction", batch)
                    rows = [
                        [i, "provided", "Need response", "Done", mode == "no_room"]
                        for i in range(len(batch["samples"]))
                    ]
                    if mode == "duplicate":
                        rows[1][0] = 0
                    else:
                        for row in rows[: 21 if mode == "overflow" else 1]:
                            row[1] = "unknown_state"
                    return decision({"assessments": rows})

                self.http.side_effect = respond
                with patch.object(insights, "sample_traces", return_value=(source, 80)):
                    report = self.execute("failed")["data"]
                self.assertEqual(report["error"], "invalid_analysis")
                self.assertEqual(self.http.call_count, calls)
                self.assertIsNone(report["through_ms"])
                self.assertFalse(report["traces"])

    def test_full_window_can_run_thirteen_batches_per_stage(self):
        from .test_insight_pipeline import sample

        self.create(direction="positive", investigate=False, sample_size=500)
        source = [sample(i, f"Report price {i}", f"Price is {i}") for i in range(500)]

        def respond(*args, **kwargs):
            batch = kwargs["json"]["test_input"]["spans"][0]["batch"]
            n = len(batch["samples"])
            self.assertLessEqual(n, 40)
            if "direction" not in batch:
                return decision(
                    {
                        "assessments": [
                            [i, "provided", "Target", "Price reported", False]
                            for i in range(n)
                        ]
                    }
                )
            evidence = {"rows": [[i, 1] for i in range(n)]}
            if "categories" not in batch:
                evidence["labels"] = [
                    {
                        "label": 1,
                        "topic": "price",
                        "subtopic": "quote",
                        "description": "reported",
                        "action": "check price",
                    }
                ]
            return decision(evidence)

        self.http.side_effect = respond
        with patch.object(insights, "sample_traces", return_value=(source, 500)):
            report = self.execute()["data"]
        self.assertEqual(self.http.call_count, 26)
        self.assertEqual(len(report["traces"]), 500)
        self.assertTrue(all(r["category"] == "price" for r in report["traces"]))

    def test_per_node_connections_are_used_for_calls_and_reuse_depends_on_assessor_only(
        self,
    ):
        self.load()
        overrides = {
            n: f"{n}-model"
            for n in ("assess", "discover", "classify", "plan", "review")
        }
        self.create(
            direction="positive",
            node_model_connections=overrides,
            record_execution=True,
        )
        first = self.execute()["data"]
        self.assertEqual(first["node_model_connections"], overrides)
        spans = self.job.runs.get().spans
        by_id = {s["span_id"]: s for s in spans}
        routed = [
            (
                by_id[s["parent_span_id"]]["attributes"]["langgraph.node"],
                s["attributes"]["insight.model_connection_id"],
            )
            for s in spans
            if s["name"] == "insight.model"
        ]
        self.assertEqual({n for n, _ in routed}, set(overrides))
        self.assertEqual(
            [model for _, model in routed], [overrides[n] for n, _ in routed]
        )
        self.assertEqual(
            [
                c.kwargs["json"]["spec"]["model_connection_uuid"]
                for c in self.http.call_args_list
            ],
            [m for _, m in routed],
        )
        for assessor, expected in [("assess-model", 0), ("replacement", 2)]:
            self.http.reset_mock()
            self.create(
                direction="negative",
                investigate=False,
                model_connection_uuid="new-base",
                node_model_connections={"assess": assessor},
            )
            self.execute()
            self.assertEqual(
                [
                    c.kwargs["json"]["spec"]["model_connection_uuid"]
                    for c in self.http.call_args_list
                ],
                [assessor] * expected + ["new-base"],
            )

    def test_node_unavailable_does_not_retry_a_different_connection(self):
        self.load()
        self.create(node_model_connections={"assess": "strong"})
        self.http.side_effect = None
        self.http.return_value.status_code = 503
        response = self.execute("failed")["data"]
        self.assertEqual(response["error"], "model_unavailable")
        self.assertFalse(response["traces"] or response["through_ms"])
        self.http.assert_called_once()
        self.assertEqual(
            self.http.call_args.kwargs["json"]["spec"]["model_connection_uuid"],
            "strong",
        )
