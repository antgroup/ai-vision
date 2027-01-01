"""Decode synthetic OTLP and replay annotated model judgments via the Insights API."""

import json
import os
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.core.models import AgentTypeConfig, Insight, Space
from apps.core.services import insights
from apps.core.services.insight_source import sample_traces
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)
from apps.core.tests.insight_packs import PACKS, build_pack, details
from apps.core.trace_query.native_query import NativeTraceWindow

END = datetime(2026, 12, 12, 17, tzinfo=UTC)
TARGET = {"negative": "problem", "positive": "success"}


def annotated_trial(batch, answers):
    """Look up the actual excerpts in sample order, without exporting labels to the model."""
    if "practices" in batch:
        return response_for(
            {
                "rules": [
                    [i, "Separate", i + 1] for i in range(len(batch["practices"]))
                ],
                "merges": [],
            },
            "No duplicates",
        )
    by_text = {(row["request"], row["reply"]): row for row in answers.values()}
    rows = [by_text[s["input"], s["output"]] for s in batch["samples"]]
    if "direction" not in batch:
        states = {
            "problem": ("provided", True),
            "success": ("provided", False),
            "unknown": ("pending", False),
        }
        return response_for(
            {
                "assessments": [
                    [
                        i,
                        states[r["outcome"]][0],
                        "要求",
                        r["reason"],
                        states[r["outcome"]][1],
                    ]
                    for i, r in enumerate(rows)
                ]
            },
            "assessment",
        )
    target = TARGET[batch["direction"]]
    evidence = {}
    targets = list(enumerate(rows))
    assert all(r["outcome"] == target for r in rows)
    if "categories" in batch:
        labels = {(c["topic"], c["subtopic"]): c["label"] for c in batch["categories"]}
        assignments = evidence["assignments"] = [None] * len(rows)
        for i, r in targets:
            assignments[i] = labels.get((r["topic"], r["factor"]), 0)
        summary = f"本轮新增 {len(rows)} 条轨迹，其中 {assignments.count(0)} 条需要复核新类别。"
    else:
        topics = {}
        for i, r in targets:
            groups = topics.setdefault(r["topic"], {})
            group = groups.setdefault(
                r["factor"], {"name": r["factor"], "action": r["action"], "indices": []}
            )
            group["indices"].append(i)
        evidence["categories"] = [
            {
                "name": name,
                "description": "、".join(groups),
                "subcategories": list(groups.values()),
            }
            for name, groups in topics.items()
        ]
        focus = "未满足请求" if target == "problem" else "满足了请求"
        most, count = Counter(r["topic"] for _, r in targets).most_common(1)[0]
        summary = f"{len(rows)} 条轨迹中有 {len(targets)} 条{focus}，其中“{most}”有 {count} 条。"
    return response_for(evidence, summary)


def response_for(evidence, summary):
    response = Mock(status_code=200)
    response.json.return_value = {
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
    return response


@override_settings(
    AIVISION_NATIVE_TRACE_DELETE_ENABLED=False,
    AIVISION_TRACE_DELETION_EPOCH="",
    AGENTLENS_BASE_URL="https://lens.invalid",
    AGENTLENS_TOKEN="fixture",
)
class InsightPackTests(TestCase):
    def setUp(self):
        self.enterContext(
            patch(
                "apps.core.services.insights.assessor_revision", return_value="fixture"
            )
        )
        self.user = create_local_user("demo")
        self.space = Space.objects.create(name="Demo", type=1, creator=self.user)
        create_test_space_member(space=self.space, user=self.user, role=1)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.kind = AgentTypeConfig.objects.create(
            agent_name="SDK", agent_product="sdk"
        )

    def project(self, *, space, query_params, **kwargs):
        rows = [
            row
            for row in self.traces
            if query_params["from"]
            <= int(row["spans"][0]["start_time_unix_nano"]) // 1_000_000
            < query_params["to"]
        ]
        window = NativeTraceWindow(rows, project_id=space.uuid, include_previews=True)
        result = window.list(query_params)
        result["meta"]["agent_uuid"] = query_params["agent_uuid"]
        return result

    def analyze(self, agent, question, answers, end, direction, *, continuous=False):
        start = end - timedelta(hours=1) if continuous else end
        base = f"/api/v1/spaces/{self.space.uuid}/insights"
        query = f"?agent_uuid={agent.uuid}"
        body = {
            "question": question,
            "direction": direction,
            "days": 7,
            "errors_only": False,
            "sample_size": 20,
            "interval_minutes": 60 if continuous else None,
            "model_connection_uuid": "demo-model",
        }
        if direction == "negative":
            body["record_execution"] = True
        response = self.client.post(base + query, body, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        job = response.json()["data"]
        url = f"{base}/{job['uuid']}"
        Insight.objects.filter(uuid=job["uuid"]).update(due_at=start, gmt_create=start)

        # Only replace the model transport. Other HTTP clients remain independent.
        with (
            patch("apps.core.services.insight_analysis.requests") as transport,
            patch("apps.core.services.insights.timezone") as clock,
            patch("apps.core.services.insight_execution.timezone", clock),
        ):
            transport.post.side_effect = lambda *a, **kw: annotated_trial(
                kw["json"]["test_input"]["spans"][0]["batch"], answers
            )
            clock.now.return_value = start
            self.assertTrue(insights.run_next())
            report = self.client.get(url + query).json()["data"]
            self.assertEqual(report["error"], "")
            if continuous:
                first = report
                self.assertEqual(first["analyzed"], len(answers) - 4)
                clock.now.return_value = end
                self.assertTrue(insights.run_next())
                report = self.client.get(url + query).json()["data"]
                self.assertEqual(report["error"], "")
                self.assertEqual(report["categories"], first["categories"])
                self.assertEqual(report["traces"][4:], first["traces"])
            self.assertEqual(
                transport.post.call_count,
                2 if continuous or direction == "negative" else 1,
            )
        self.assertEqual(report["state"], "active" if continuous else "complete")
        for key in ("matched", "sampled", "analyzed"):
            self.assertEqual(report[key], len(answers))
        rows = {r["trace_id"]: r for r in report["traces"]}
        self.assertEqual(rows.keys(), answers.keys())
        initial = {
            (a["topic"], a["factor"])
            for a in answers.values()
            if a["phase"] == "initial" and a["outcome"] == TARGET[direction]
        }
        for key, r in rows.items():
            expected = answers[key]
            self.assertEqual(r["reason"], "要求 → " + expected["reason"])
            for field in ("outcome", "is_error"):
                self.assertEqual(r[field], expected[field])
            self.assertEqual(r["total_tokens"] is None, r["outcome"] == "unknown")
            if r["outcome"] != TARGET[direction]:
                self.assertFalse(
                    r["category"] or r["subcategory"] or r["comparison_id"]
                )
                continue
            opposite = answers[r["comparison_id"]]
            self.assertEqual(opposite["request"], expected["request"])
            self.assertEqual(
                {opposite["outcome"], r["outcome"]}, {"problem", "success"}
            )
            if continuous and (expected["topic"], expected["factor"]) not in initial:
                self.assertEqual(r["category"], "__unmatched__")
            else:
                self.assertEqual(r["category"], expected["topic"])
                self.assertEqual(r["subcategory"], expected["factor"])
        self.assertEqual(
            sum(r["category"] == "__unmatched__" for r in rows.values()),
            int(continuous),
        )
        history = self.client.get(url + "/runs" + query)
        if continuous:
            self.assertEqual(self.client.delete(url + query).status_code, 200)
        if direction == "positive":
            self.assertEqual(history.status_code, 404)
            self.assertFalse(report["record_execution"])
            return report, []
        runs = history.json()["data"]["items"]
        self.assertEqual(
            [r["analyzed"] for r in runs],
            [4, len(answers) - 4] if continuous else [len(answers)],
        )
        for run in runs:
            self.assertEqual(run["state"], "succeeded")
            names = [s["name"] for s in run["trace"]["spans"]]
            self.assertEqual(names.count("insight.model"), 1 if continuous else 2)
        return report, runs

    def exercise(self, path, agent, answers, end):
        spec = json.loads(path.read_text(encoding="utf-8"))
        errors, total = sample_traces(
            space=self.space,
            user=self.user,
            agent=agent,
            start_ms=int((end - timedelta(days=7)).timestamp() * 1000),
            end_ms=int(end.timestamp() * 1000),
            errors_only=True,
            limit=20,
        )
        self.assertEqual(total, 3)
        self.assertEqual(
            Counter(answers[e["trace_id"]]["outcome"] for e in errors),
            {"problem": 2, "success": 1},
        )
        report = {"key": path.stem, "title": spec["title"]}
        report["negative"], report["batch_runs"] = self.analyze(
            agent, spec["focus"], answers, end, "negative"
        )
        report["positive"], _ = self.analyze(
            agent, spec["focus"], answers, end, "positive"
        )
        report["continuous"], report["runs"] = self.analyze(
            agent, spec["focus"], answers, end, "negative", continuous=True
        )
        report["positive_continuous"], _ = self.analyze(
            agent, spec["focus"], answers, end, "positive", continuous=True
        )
        return report

    def test_replay_all_packs(self):
        self.traces = []
        reports = []
        with patch(
            "apps.core.services.insight_source.get_default_trace_query_service"
        ) as service:
            service.return_value.list_traces.side_effect = self.project
            for path in sorted(PACKS.glob("*.json")):
                with self.subTest(pack=path.stem):
                    agent = create_test_agent(
                        space=self.space,
                        agent_type=self.kind,
                        agent_product="sdk",
                        name=path.stem,
                    )
                    payloads, answers = build_pack(path, int(END.timestamp() * 1000))
                    traces = {
                        row["traceId"]: row
                        for p in payloads.values()
                        for row in details(p)
                    }
                    # Ingestion binds the resource to the authorized Agent.
                    for row in traces.values():
                        for span in row["spans"]:
                            span["resource_attributes"]["aivision.agent.id"] = str(
                                agent.uuid
                            )
                    self.traces.extend(traces.values())
                    report = self.exercise(path, agent, answers, END)
                    reports.append(dict(report, details=traces))
        self.assertEqual(len(reports), 12)
        if directory := os.environ.get("AIVISION_INSIGHT_REPLAY"):
            (Path(directory) / "reports.json").write_text(
                json.dumps(reports, ensure_ascii=False), encoding="utf-8"
            )
