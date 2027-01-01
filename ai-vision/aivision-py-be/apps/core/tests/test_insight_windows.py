"""Exercise durable rolling windows across retries, interruptions and deletion."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.models import AgentTypeConfig, Insight, Space, TraceDeletionCommand
from apps.core.services import insights, trace_deletion
from apps.core.services.insight_analysis import InsightAnalysisError
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)
from apps.core.tests.test_insights import classification, row

NOW = datetime(2026, 6, 8, 0, 2, tzinfo=UTC)
END = int(datetime(2026, 6, 8, tzinfo=UTC).timestamp() * 1000)
WEEK = 7 * 86_400_000


@override_settings(
    AIVISION_NATIVE_TRACE_DELETE_ENABLED=False, AIVISION_TRACE_DELETION_EPOCH=""
)
class InsightWindowTests(TestCase):
    def setUp(self):
        user = create_local_user("owner")
        space = Space.objects.create(name="Space", type=1, creator=user)
        create_test_space_member(space=space, user=user, role=1)
        kind = AgentTypeConfig.objects.create(agent_name="sdk", agent_product="sdk")
        agent = create_test_agent(
            space=space, agent_type=kind, agent_product="sdk", name="sdk"
        )
        self.job = Insight.objects.create(
            space=space,
            agent=agent,
            user=user,
            question="Which requests?",
            model_connection_uuid="demo-model",
            days=7,
            sample_size=20,
            interval_minutes=15,
            errors_only=False,
            due_at=NOW,
        )
        self.events = {1: END - WEEK + 1_000}
        self.windows = []
        self.source = self.enterContext(
            patch.object(insights, "sample_traces", side_effect=self.sample)
        )
        self.model = self.enterContext(
            patch.object(insights, "analyze_traces", side_effect=classification)
        )

    def sample(self, *, start_ms, end_ms, limit, **kwargs):
        self.windows.append((start_ms, end_ms))
        rows = [
            dict(row(i), start_ms=stamp, end_ms=stamp + 30)
            for i, stamp in sorted(self.events.items(), key=lambda pair: -pair[1])
            if start_ms <= stamp < end_ms
        ]
        return rows[:limit], len(rows)

    def tick(self, seconds, expected, action=None):
        now = NOW + timedelta(seconds=seconds)
        with patch.object(timezone, "now", return_value=now):
            if action:
                insights.change_state(self.job, action)
            self.assertTrue(insights.run_next())
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, expected)

    def test_initial_retry_keeps_trace_at_start_of_lookback(self):
        self.model.side_effect = InsightAnalysisError("model_unavailable")
        self.tick(0, "failed")
        self.assertIsNone(self.job.through_ms)
        self.model.side_effect = classification
        self.tick(5, "active", "retry")
        self.assertEqual(self.windows, [(END - WEEK, END)] * 2)
        self.assertEqual(self.job.traces.get().trace_id, row(1)["trace_id"])
        self.assertEqual(self.job.through_ms, END)

    def test_retry_at_sample_cap_defers_upper_boundary_trace_to_next_check(self):
        self.events = {i: END + i * 30_000 for i in range(1, 21)}
        self.events[21] = END + 900_000
        self.tick(0, "active")
        self.assertEqual((self.job.through_ms, self.job.matched), (END, 0))
        self.model.side_effect = InsightAnalysisError()
        self.tick(900, "failed")
        self.assertEqual(self.job.through_ms, END)
        self.model.side_effect = classification
        self.tick(905, "active", "retry")
        self.assertEqual(self.windows[1:], [(END, END + 900_000)] * 2)
        self.assertCountEqual(
            self.job.traces.values_list("trace_id", flat=True),
            [row(i)["trace_id"] for i in range(1, 21)],
        )
        self.tick(1805, "active")
        self.assertEqual(self.windows[-1], (END + 900_000, END + 1_805_000))
        self.assertEqual((self.job.matched, self.job.analyzed), (21, 21))
        self.assertTrue(self.job.traces.filter(trace_id=row(21)["trace_id"]).exists())

    def test_expired_claim_keeps_window_even_if_worker_stopped_before_read(self):
        with patch.object(insights, "_execute", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                self.tick(0, "running")
        self.tick(301, "active")
        self.assertEqual(self.windows, [(END - WEEK, END)])
        self.assertEqual(self.job.traces.get().trace_id, row(1)["trace_id"])

    def test_pause_while_sampling_preserves_unpublished_window_on_resume(self):
        def interrupt(**kwargs):
            insights.change_state(Insight.objects.get(pk=self.job.pk), "pause")
            return self.sample(**kwargs)

        self.source.side_effect = interrupt
        self.tick(0, "paused")
        self.assertFalse(self.job.traces.exists())
        self.source.side_effect = self.sample
        self.tick(3600, "active", "resume")
        self.assertEqual(self.windows, [(END - WEEK, END)] * 2)
        self.assertEqual(self.job.traces.get().trace_id, row(1)["trace_id"])

    def test_source_withdrawal_resets_unpublished_window_for_new_lookback(self):
        self.tick(0, "active")
        self.events = {2: END + 1_000}
        self.model.side_effect = InsightAnalysisError()
        self.tick(900, "failed")
        trace_deletion._withdraw_insights(
            TraceDeletionCommand(
                space_id_at_admission=self.job.space_id,
                agent_id_at_admission=self.job.agent_id,
                sources=[{"trace_id": row(1)["trace_id"]}],
            )
        )
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, "paused")
        self.assertIsNone(self.job.through_ms)
        self.model.side_effect = classification
        self.tick(3600, "active", "resume")
        self.assertEqual(self.windows[-1], (END + 3_600_000 - WEEK, END + 3_600_000))
        self.assertEqual(self.job.traces.get().trace_id, row(2)["trace_id"])
