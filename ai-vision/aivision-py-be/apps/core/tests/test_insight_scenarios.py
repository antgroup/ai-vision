"""Replay the UI's synthetic sales examples through the API and worker.

The annotations stand in for model judgments. These tests check how those
judgments are requested, validated and published. Model accuracy needs a live evaluation.
"""

import json
from collections import Counter
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient

from apps.core.models import AgentTypeConfig, Insight, InsightRun, Space
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)

FIXTURE = Path(__file__).resolve().parents[4] / "docs/fixtures/insight-scenarios.json"
SCENARIO = json.loads(FIXTURE.read_text(encoding="utf-8"))
TARGET = {"negative": "problem", "positive": "success"}
START = datetime(2026, 11, 12, tzinfo=UTC)
SOURCE_FIELDS = (
    "trace_id",
    "start_ms",
    "end_ms",
    "duration_ms",
    "total_tokens",
    "is_error",
    "truncated",
    "input",
    "output",
)


def trial_response(direction, samples, incremental):
    """Replay the annotated outcomes in the AgentLens trial wire format."""
    evidence = {}
    if incremental:
        evidence["assignments"] = [0, 1]
        summary = {
            "negative": "除了档案超时，邮件授权过期也导致任务未完成。",
            "positive": "备用周报补齐了拜访记录，逐份检查文件也值得复用。",
        }[direction]
    else:
        summary = SCENARIO[direction]["summary"]
        topics = evidence["categories"] = deepcopy(SCENARIO[direction]["categories"])
        for topic in topics:
            for group in topic["subcategories"]:
                group["indices"] = [
                    i
                    for i, s in enumerate(samples)
                    if (s["category"], s["subcategory"])
                    == (topic["name"], group["name"])
                ]
    return {
        "execution": {"status": "succeeded"},
        "metrics": [
            {
                "name": "topic_coverage",
                "verdict": "good",
                "reason": summary,
                "evidence": evidence,
            }
        ],
    }


@override_settings(
    AIVISION_NATIVE_TRACE_DELETE_ENABLED=False,
    AIVISION_TRACE_DELETION_EPOCH="",
    AGENTLENS_BASE_URL="https://lens.invalid",
    AGENTLENS_TOKEN="fixture",
)
class InsightScenarioTests(TransactionTestCase):
    # run_insights closes old connections on entry and exit. Let setup writes
    # commit so the worker and subsequent API requests can reconnect.

    def setUp(self):
        self.enterContext(
            patch(
                "apps.core.services.insights.assessor_revision", return_value="fixture"
            )
        )
        user = create_local_user("sales")
        space = Space.objects.create(name="Sales", type=1, creator=user)
        create_test_space_member(space=space, user=user, role=1)
        kind = AgentTypeConfig.objects.create(
            agent_name="Sales Agent", agent_product="sales"
        )
        agent = create_test_agent(
            space=space, agent_type=kind, agent_product="sales", name="Sales"
        )
        self.base = f"/api/v1/spaces/{space.uuid}/insights"
        self.query = f"?agent_uuid={agent.uuid}"
        self.client = APIClient()
        self.client.force_authenticate(user=user)
        self.clock = self.enterContext(patch("django.utils.timezone.now"))
        self.source = self.enterContext(
            patch("apps.core.services.insights.sample_traces", side_effect=self.sample)
        )
        self.http = self.enterContext(
            patch("apps.core.services.insight_analysis.requests.post")
        )
        self.http.return_value.status_code = 200

    @staticmethod
    def sample(*, start_ms, end_ms, errors_only, limit, **kwargs):
        # Use the worker's actual time window. Never give the model the labels.
        matches = [
            {field: row[field] for field in SOURCE_FIELDS}
            for row in SCENARIO["incremental"] + SCENARIO["initial"]
            if start_ms <= row["start_ms"] < end_ms
            and (not errors_only or row["is_error"])
        ]
        return matches[:limit], len(matches)

    def create(self, direction, *, continuous=False, record_execution=False):
        self.clock.return_value = START
        config = {
            "question": SCENARIO[direction]["question"],
            "direction": direction,
            "model_connection_uuid": "sales-model",
            "days": 7,
            "sample_size": 20,
            "errors_only": False,
            "interval_minutes": 60 if continuous else None,
        }
        if record_execution:
            config["record_execution"] = True
        response = self.client.post(self.base + self.query, config, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        job = response.json()["data"]
        self.assertEqual(job["state"], "queued")
        # The field default captures the original timezone.now at import time.
        Insight.objects.filter(uuid=job["uuid"]).update(due_at=START)
        self.detail = f"{self.base}/{job['uuid']}{self.query}"
        self.history = f"{self.base}/{job['uuid']}/runs{self.query}"

    def process(self, direction, *, incremental=False):
        samples = SCENARIO["incremental" if incremental else "initial"]
        targets = [s for s in samples if s["outcome"] == TARGET[direction]]
        trial = trial_response(direction, targets, incremental)
        judgment = deepcopy(trial)
        states = {
            "problem": ("provided", True),
            "success": ("provided", False),
            "unknown": ("unverified", False),
        }
        judgment["metrics"][0]["evidence"] = {
            "assessments": [
                [
                    i,
                    states[r["outcome"]][0],
                    "要求",
                    r["reason"],
                    states[r["outcome"]][1],
                ]
                for i, r in enumerate(samples)
            ]
        }
        reuse = Insight.objects.filter(traces__trace_id=samples[0]["trace_id"]).exists()
        for item in (judgment, trial):
            item["execution"]["evidence"] = {
                "rendered_prompt": "private prompt",
                "judge_requests": [{"api_key": "secret"}, {"total_tokens": 1234567}],
            }
        self.http.return_value.json.side_effect = (
            [trial] if reuse else [judgment, trial]
        )
        prior_calls = self.http.call_count
        call_command("run_insights", once=True)
        report = self.client.get(self.detail).json()["data"]
        self.assertEqual(report["error"], "")
        self.assertEqual(report["direction"], direction)
        self.assertFalse(self.source.call_args.kwargs["errors_only"])
        self.assertEqual(self.http.call_count, prior_calls + (1 if reuse else 2))
        batch = self.http.call_args.kwargs["json"]["test_input"]["spans"][0]["batch"]
        self.assertEqual(batch["direction"], direction)
        self.assertEqual(batch["question"], SCENARIO[direction]["question"])
        self.assertEqual(
            batch["samples"],
            [
                {
                    "index": i,
                    "input": s["input"],
                    "output": s["output"],
                    **({"is_error": s["is_error"]} if direction != "positive" else {}),
                    "truncated": s["truncated"],
                    "observation": "要求 → " + s["reason"],
                }
                for i, s in enumerate(targets)
            ],
        )
        self.assertEqual("categories" in batch, incremental)
        self.assertEqual(report["summary"], trial["metrics"][0]["reason"])
        self.assertEqual(report["categories"], SCENARIO[direction]["categories"])
        expected = samples + SCENARIO["initial"] if incremental else samples
        self.assertEqual(report["analyzed"], len(expected))
        self.assertEqual(len(report["traces"]), len(expected))
        for row, sample in zip(report["traces"], expected, strict=True):
            with self.subTest(direction=direction, trace_id=sample["trace_id"]):
                public = {
                    k: v for k, v in sample.items() if k not in ("input", "output")
                }
                public["reason"] = "要求 → " + sample["reason"]
                if sample["outcome"] != TARGET[direction]:
                    public.update(category="", subcategory="", comparison_id="")
                self.assertEqual(row, public)
        return report

    def test_same_requests_have_opposite_outcomes_independent_of_trace_status(self):
        for direction, target_count in (("negative", 8), ("positive", 7)):
            with self.subTest(direction=direction):
                self.create(direction)
                report = self.process(direction)
                self.assertEqual(report["state"], "complete")
                traces = report["traces"]
                self.assertEqual(
                    Counter(t["outcome"] for t in traces),
                    {"problem": 8, "success": 7, "unknown": 3},
                )
                targets = [t for t in traces if t["category"]]
                self.assertEqual(len(targets), target_count)
                self.assertEqual(sum(bool(t["comparison_id"]) for t in targets), 5)
                # The same archive timeout was recovered in the second Trace.
                self.assertTrue(traces[0]["is_error"] and traces[1]["is_error"])
                self.assertEqual(
                    targets[0]["comparison_id"],
                    traces[1 if direction == "negative" else 0]["trace_id"],
                )
                # An apparently clean execution produced the wrong quote.
                self.assertFalse(traces[10]["is_error"])
                self.assertEqual(traces[10]["outcome"], "problem")
                self.assertEqual(traces[12]["outcome"], "unknown")
                self.assertTrue(traces[12]["truncated"])
        self.assertFalse(InsightRun.objects.exists())

    def test_incremental_additions_publish_atomically_with_the_original_evidence(self):
        self.create("negative", continuous=True)
        first = self.process("negative")
        self.clock.return_value = START + timedelta(hours=1)
        decisions = [
            {"outcome": r["outcome"], "reason": r["reason"]}
            for r in SCENARIO["incremental"]
        ]
        n = sum(len(t["subcategories"]) for t in first["categories"])
        rule = {
            "label": n + 1,
            "topic": "Permissions",
            "description": "Stored access grant is no longer valid",
            "subtopic": "Expired grant",
            "action": "Check grant expiry",
        }
        fresh = trial_response("negative", [], True)
        fresh["metrics"][0]["evidence"] = {
            "factors": [[0, "Expired", n + 1], [1, "Timeout", 1]],
            "additions": [rule],
        }
        bad = deepcopy(fresh)
        bad["metrics"][0]["evidence"]["additions"][0]["label"] = 1
        self.http.return_value.json.side_effect = [bad, fresh]
        with patch(
            "apps.core.services.insights.assess_tasks", return_value=decisions
        ) as assess:
            call_command("run_insights", once=True)
            failed = self.client.get(self.detail).json()["data"]
            self.assertEqual(failed["error"], "invalid_analysis")
            for key in ("through_ms", "categories", "traces", "analyzed"):
                self.assertEqual(failed[key], first[key])
            self.client.patch(self.detail, {"action": "retry"}, format="json")
            call_command("run_insights", once=True)
            assess.assert_called_once()
        updated = self.client.get(self.detail).json()["data"]
        self.assertEqual(updated["state"], "active")
        self.assertEqual(updated["traces"][4:], first["traces"])
        self.assertEqual(updated["categories"][:-1], first["categories"])
        self.assertNotIn("indices", str(updated["categories"]))
        self.assertEqual(updated["categories"][-1]["name"], "Permissions")
        targets = [r for r in updated["traces"][:4] if r["category"]]
        self.assertEqual(targets[0]["subcategory"], "Expired grant")
        self.assertEqual(targets[1]["category"], first["categories"][0]["name"])

    def test_continuous_keeps_existing_actions_and_separates_new_factors(self):
        for direction in TARGET:
            with self.subTest(direction=direction):
                self.create(direction, continuous=True, record_execution=True)
                first = self.process(direction)
                self.clock.return_value = START + timedelta(hours=1)
                updated = self.process(direction, incremental=True)
                self.assertEqual(updated["state"], "active")
                self.assertEqual(
                    self.source.call_args.kwargs["start_ms"], first["through_ms"]
                )
                self.assertEqual(updated["traces"][4:], first["traces"])
                targets = [t for t in updated["traces"][:4] if t["category"]]
                self.assertEqual(
                    [t["category"] for t in targets],
                    ["__unmatched__", first["categories"][0]["name"]],
                )
                self.clock.return_value = START + timedelta(hours=2)
                calls = self.http.call_count
                call_command("run_insights", once=True)
                empty, later, initial = self.client.get(self.history).json()["data"][
                    "items"
                ]
                self.assertEqual(self.http.call_count, calls)
                for run, count, phase in (
                    (empty, 0, None),
                    (later, 4, "insight.classify"),
                    (initial, 18, "insight.discover"),
                ):
                    self.assertEqual(run["analyzed"], count)
                    self.assertEqual(run["state"], "succeeded")
                    names = [span["name"] for span in run["trace"]["spans"]]
                    self.assertEqual(
                        names.count("insight.model"),
                        (2 if direction == "negative" else 1) if count else 0,
                    )
                    if phase:
                        self.assertIn(phase, names)

    def test_opt_in_records_only_the_locally_observed_request_and_safe_metadata(self):
        self.create("negative", record_execution=True)
        snapshots = []

        def respond(*args, **kwargs):
            snapshots.extend(self.client.get(self.history).json()["data"]["items"])
            return self.http.return_value

        self.http.side_effect = respond
        self.process("negative")
        [pending, grouping] = snapshots
        self.assertEqual(grouping["trace"]["spans"][-2]["name"], "insight.discover")
        self.assertEqual(pending["state"], "running")
        request = pending["trace"]["spans"][-1]
        self.assertEqual(request["name"], "insight.model")
        self.assertNotIn("end_time_unix_nano", request)
        [run] = self.client.get(self.history).json()["data"]["items"]
        self.assertEqual(run["trace_id"], pending["trace_id"])
        (
            root,
            sample,
            reuse,
            phase,
            model,
            validation,
            focus,
            stratify,
            discover,
            topic_call,
            topic_check,
            aggregate,
            publish,
        ) = run["trace"]["spans"]
        self.assertEqual(model["span_id"], request["span_id"])
        self.assertEqual(model["attributes"]["http.response.status_code"], 200)
        self.assertEqual(model["attributes"]["insight.sample_count"], 18)
        for span in (topic_call, topic_check):
            self.assertEqual(span["parent_span_id"], discover["span_id"])
        for span in (
            sample,
            reuse,
            phase,
            focus,
            stratify,
            discover,
            aggregate,
            publish,
        ):
            self.assertEqual(span["parent_span_id"], root["span_id"])
        for span in (model, validation):
            self.assertEqual(span["parent_span_id"], phase["span_id"])
        for span in run["trace"]["spans"]:
            self.assertEqual(span["trace_id"], run["trace_id"])
            self.assertEqual(span["status"]["code"], "OK")
            self.assertEqual(
                int(span["duration_nano"]),
                int(span["end_time_unix_nano"]) - int(span["start_time_unix_nano"]),
            )
        stored = json.dumps(InsightRun.objects.get().spans, ensure_ascii=False)
        for sensitive in (
            "private prompt",
            "secret",
            "judge_requests",
            "total_tokens",
            "lens.invalid",
            "fixture",
            SCENARIO["initial"][0]["input"],
            SCENARIO["initial"][0]["output"],
            SCENARIO["negative"]["question"],
            SCENARIO["negative"]["summary"],
        ):
            self.assertNotIn(sensitive, stored)

    def test_failure_attribution_and_explicit_retries_keep_separate_histories(self):
        self.create("positive", record_execution=True)
        self.http.return_value.json.return_value = {
            "execution": {
                "status": "failed",
                "code": "judge_unavailable",
                "message": "private error",
            },
        }
        call_command("run_insights", once=True)
        self.client.patch(self.detail, {"action": "retry"}, format="json")
        self.http.return_value.json.return_value = {
            "execution": {"status": "succeeded"},
            "metrics": [],
        }
        call_command("run_insights", once=True)
        self.client.patch(self.detail, {"action": "retry"}, format="json")
        self.process("positive")
        runs = self.client.get(self.history).json()["data"]["items"]
        self.assertEqual(len({r["trace_id"] for r in runs}), 3)
        completed, invalid, unavailable = runs
        self.assertEqual(completed["state"], "succeeded")
        self.assertNotIn("private error", str(runs))
        for run, step, error in (
            (invalid, "insight.validate", "invalid_analysis"),
            (unavailable, "insight.model", "model_unavailable"),
        ):
            self.assertEqual((run["state"], run["error"]), ("failed", error))
            spans = run["trace"]["spans"]
            self.assertEqual(spans[-1]["name"], step)
            self.assertEqual(spans[-1]["status"]["code"], "ERROR")
        self.assertEqual(invalid["trace"]["spans"][-2]["status"]["code"], "OK")
