"""Calendar reviews with real projections, multi-page sampling and annotated judgments."""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.core.models import AgentTypeConfig, Insight, Space
from apps.core.services import insights
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)
from apps.core.tests.insight_history import history
from apps.core.tests.insight_packs import PACKS, details
from apps.core.tests.insight_volume import BEIJING
from apps.core.tests.test_insight_packs import TARGET, annotated_trial
from apps.core.trace_query.native_query import NativeTraceWindow

NOW = datetime(2026, 12, 13, 11, 30, tzinfo=BEIJING)


@override_settings(
    AIVISION_NATIVE_TRACE_DELETE_ENABLED=False,
    AIVISION_TRACE_DELETION_EPOCH="",
    AGENTLENS_BASE_URL="https://lens.invalid",
    AGENTLENS_TOKEN="fixture",
)
class CalendarReviewTests(TestCase):
    def setUp(self):
        self.enterContext(
            patch(
                "apps.core.services.insights.assessor_revision", return_value="fixture"
            )
        )
        self.user = create_local_user("reviewer")
        self.space = Space.objects.create(name="Reviews", type=1, creator=self.user)
        create_test_space_member(space=self.space, user=self.user, role=1)
        self.kind = AgentTypeConfig.objects.create(
            agent_name="SDK", agent_product="sdk"
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def review(self, agent, question, period, start, end, expected):
        base = f"/api/v1/spaces/{self.space.uuid}/insights"
        query = f"?agent_uuid={agent.uuid}"
        data = {}
        for direction, target in TARGET.items():
            request = {
                "question": question,
                "direction": direction,
                "interval_minutes": None,
                "days": (end - start).days,
                "period": period,
                "time_zone": "Asia/Shanghai",
                "errors_only": False,
                "sample_size": 100 if period == "yesterday" else 500,
                "model_connection_uuid": "demo-model",
                "record_execution": direction == "negative",
            }
            with (
                patch("apps.core.services.insights.timezone") as clock,
                patch("apps.core.services.insight_execution.timezone", clock),
                patch("apps.core.services.insight_analysis.requests") as model,
            ):
                clock.now.return_value = NOW
                created = self.client.post(base + query, request, format="json")
                self.assertEqual(created.status_code, 200, created.content)
                job = created.json()["data"]
                url = f"{base}/{job['uuid']}"
                self.assertEqual(job["window_start_ms"], int(start.timestamp() * 1000))
                self.assertEqual(job["window_end_ms"], int(end.timestamp() * 1000))
                Insight.objects.filter(uuid=job["uuid"]).update(
                    due_at=NOW, gmt_create=NOW
                )
                model.post.side_effect = lambda *a, **kw: annotated_trial(
                    kw["json"]["test_input"]["spans"][0]["batch"], expected
                )
                self.assertTrue(insights.run_next())
                report = data[direction] = self.client.get(url + query).json()["data"]
                self.assertEqual(report["state"], "complete", report["error"])
                target_count = sum(r["outcome"] == target for r in expected.values())
                judgments = (len(expected) + 39) // 40 if direction == "negative" else 0
                groups = (target_count + 39) // 40
                extra = int(
                    direction == "positive"
                    and 1 < groups
                    and groups + 1 < (len(expected) + 39) // 40
                )
                self.assertEqual(model.post.call_count, judgments + groups + extra)
                if extra:
                    payload = model.post.call_args.kwargs["json"]["test_input"][
                        "spans"
                    ][0]["batch"]
                    self.assertEqual(set(payload), {"practices"})
                self.assertEqual(
                    sum(
                        "samples"
                        in (
                            batch := c.kwargs["json"]["test_input"]["spans"][0]["batch"]
                        )
                        and "direction" not in batch
                        for c in model.post.call_args_list
                    ),
                    judgments,
                )
            for count in ("matched", "sampled", "analyzed"):
                self.assertEqual(report[count], len(expected))
            rows = report["traces"]
            self.assertEqual({r["trace_id"] for r in rows}, expected.keys())
            self.assertEqual(report["through_ms"], job["window_end_ms"])
            self.assertFalse(report["summary"])
            for row in rows:
                ref = expected[row["trace_id"]]
                self.assertEqual(
                    (row["outcome"], row["reason"], row["is_error"]),
                    (ref["outcome"], "要求 → " + ref["reason"], ref["is_error"]),
                )
                if row["outcome"] != target:
                    self.assertFalse(row["category"] or row["comparison_id"])
                    continue
                if row["category"] != "__unmatched__":
                    self.assertEqual(
                        (row["category"], row["subcategory"]),
                        (ref["topic"], ref["factor"]),
                    )
                if row["comparison_id"]:
                    opposite = expected[row["comparison_id"]]
                    self.assertEqual(opposite["request"], ref["request"])
                    self.assertEqual(
                        {target, opposite["outcome"]}, {"problem", "success"}
                    )
                elif target == "problem":
                    self.fail("Lost a same-request success across batch boundaries")
            if request["record_execution"]:
                runs = data["runs"] = self.client.get(url + "/runs" + query).json()[
                    "data"
                ]["items"]
                self.assertEqual(len(runs), 1)
                spans = runs[0]["trace"]["spans"]
                calls = [
                    s["attributes"]["insight.sample_count"]
                    for s in spans
                    if s["name"] == "insight.model"
                ]
                self.assertEqual(len(calls), model.post.call_count)
                self.assertEqual(sum(calls), len(expected) + target_count)
                self.assertLessEqual(max(calls), 40)
        return data

    def test_yesterday_and_previous_week(self):
        snapshots = []
        today = NOW.replace(hour=0, minute=0)
        for path in sorted(PACKS.glob("*.json")):
            with self.subTest(pack=path.stem):
                spec = json.loads(path.read_text(encoding="utf-8"))
                agent = create_test_agent(
                    space=self.space,
                    agent_type=self.kind,
                    agent_product="sdk",
                    name=path.stem,
                )
                days = {}
                raw = {}
                for day, payload, answers in history(path, today.date()):
                    self.assertGreaterEqual(len(answers), 50)
                    days[day] = answers
                    for item in details(payload):
                        for span in item["spans"]:
                            span["resource_attributes"]["aivision.agent.id"] = str(
                                agent.uuid
                            )
                        raw[item["traceId"]] = item
                report = {
                    "key": path.stem,
                    "title": spec["title"],
                    "periods": {},
                    "details": {},
                }
                # The reference ranges are explicit, independent of server date arithmetic.
                for period, left, right in (
                    ("yesterday", 1, 0),
                    ("previous_week", 13, 6),
                ):
                    start = today - timedelta(days=left)
                    end = today - timedelta(days=right)
                    expected = {
                        k: v
                        for date, labels in days.items()
                        if start.date() <= date < end.date()
                        for k, v in labels.items()
                    }
                    records = {k: raw[k] for k in expected}
                    report["details"].update(records)
                    window = NativeTraceWindow(
                        records.values(),
                        project_id=self.space.uuid,
                        include_previews=True,
                    )

                    def read(
                        *,
                        query_params,
                        start=start,
                        end=end,
                        window=window,
                        agent=agent,
                        **kwargs,
                    ):
                        self.assertEqual(
                            (query_params["from"], query_params["to"]),
                            (
                                int(start.timestamp() * 1000),
                                int(end.timestamp() * 1000),
                            ),
                        )
                        result = window.list(query_params)
                        result["meta"]["agent_uuid"] = str(agent.uuid)
                        return result

                    with patch(
                        "apps.core.services.insight_source.get_default_trace_query_service"
                    ) as service:
                        service.return_value.list_traces.side_effect = read
                        report["periods"][period] = self.review(
                            agent, spec["focus"], period, start, end, expected
                        )
                snapshots.append(report)
        self.assertEqual(len(snapshots), 12)
        if directory := os.environ.get("AIVISION_INSIGHT_HISTORY"):
            (Path(directory) / "reports.json").write_text(
                json.dumps(snapshots, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
