"""Run the real publication transactions on separate MySQL-compatible sessions."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from rest_framework.test import APIClient

from apps.core.models import AgentTypeConfig, Insight, InsightTrace, Space
from apps.core.services import insights
from apps.core.services.insight_analysis import InsightAnalysisError
from apps.core.services.insight_decisions import load_decisions
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)
from apps.core.views import insights as views


@skipUnlessDBFeature("has_select_for_update")
@override_settings(
    AIVISION_NATIVE_TRACE_DELETE_ENABLED=False, AIVISION_TRACE_DELETION_EPOCH=""
)
class InsightPublicationTests(TransactionTestCase):
    key = "d" * 64

    def setUp(self):
        self.user = create_local_user("publisher")
        self.space = Space.objects.create(name="Demo", type=1, creator=self.user)
        create_test_space_member(space=self.space, user=self.user, role=1)
        kind = AgentTypeConfig.objects.create(agent_name="sdk", agent_product="sdk")
        self.agent = create_test_agent(
            space=self.space, agent_type=kind, agent_product="sdk", name="demo"
        )

    def job(self, direction):
        return Insight.objects.create(
            user=self.user,
            space=self.space,
            agent=self.agent,
            model_connection_uuid="fixture",
            direction=direction,
            question="Report",
            days=7,
            sample_size=40,
            errors_only=False,
            state=Insight.State.RUNNING,
            claim=uuid4(),
        )

    def repeatable_read(self):
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute("SELECT CONNECTION_ID(), @@tx_isolation")
            session, isolation = cursor.fetchone()
        self.assertEqual(isolation, "REPEATABLE-READ")
        return session

    def race(self, outcome):
        first = self.job(Insight.Direction.NEGATIVE)
        second = self.job(Insight.Direction.POSITIVE)
        first_session = self.repeatable_read()
        waiting = Event()
        lock = insights.lock_decision_scope

        def analyzed(window):
            winner = window.job.pk == first.pk
            window.job.analyzed = 1
            window.job.through_ms = 100
            window.evidence = [
                InsightTrace(
                    insight=window.job,
                    trace_id="a" * 32,
                    start_ms=1,
                    end_ms=2,
                    truncated=False,
                    decision_key=self.key,
                    outcome="problem" if winner else outcome,
                    reason="First reason" if winner else "Second reason",
                )
            ]

        def lock_after_snapshot(job, evidence):
            if job.pk == second.pk and not waiting.is_set():
                # The first publisher holds the Agent lock with uncommitted
                # evidence. Establish an explicitly empty snapshot on the waiter.
                self.assertEqual(load_decisions(job, [self.key]), {})
                waiting.set()
            lock(job, evidence)

        def publish_second():
            try:
                self.assertNotEqual(first_session, self.repeatable_read())
                insights._execute(second, None)
            finally:
                connections.close_all()

        with (
            patch(
                "apps.core.services.insight_agent.run_agent", side_effect=analyzed
            ) as graph,
            patch.object(
                insights, "lock_decision_scope", side_effect=lock_after_snapshot
            ),
            ThreadPoolExecutor(max_workers=1) as worker,
        ):
            with transaction.atomic():
                insights._execute(first, None)
                pending = worker.submit(publish_second)
                self.assertTrue(waiting.wait(10))
                with self.assertRaises(TimeoutError):
                    pending.result(timeout=0.2)
            if outcome == "problem":
                pending.result(timeout=10)
            else:
                with self.assertRaises(InsightAnalysisError):
                    pending.result(timeout=10)
            self.assertEqual(graph.call_count, 2)
        self.assertEqual(
            load_decisions(second, [self.key]),
            {self.key: {"outcome": "problem", "reason": "First reason"}},
        )
        second.refresh_from_db()
        return second

    def test_conflicting_outcome_does_not_publish_or_advance(self):
        second = self.race("success")
        self.assertFalse(second.traces.exists())
        self.assertEqual(second.analyzed, 0)
        self.assertIsNone(second.through_ms)

    def test_same_outcome_adopts_first_reason(self):
        second = self.race("problem")
        self.assertEqual(second.traces.get().reason, "First reason")
        self.assertEqual(second.analyzed, 1)
        self.assertEqual(second.through_ms, 100)

    def test_detail_does_not_mix_an_old_report_with_new_evidence(self):
        job = self.job(Insight.Direction.NEGATIVE)
        ready = Event()
        public = views._public

        def publish():
            try:
                with transaction.atomic():
                    ready.set()
                    Insight.objects.filter(pk=job.pk).update(
                        analyzed=1, categories=["New"]
                    )
                    job.traces.create(
                        trace_id="a" * 32, start_ms=1, end_ms=2, truncated=False
                    )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as worker:

            def between_reads(current, **kwargs):
                nonlocal pending
                pending = worker.submit(publish)
                self.assertTrue(ready.wait(10))
                try:
                    pending.result(timeout=0.3)
                except TimeoutError:
                    pass
                return public(current, **kwargs)

            pending = None
            client = APIClient()
            client.force_authenticate(user=self.user)
            path = f"/api/v1/spaces/{self.space.uuid}/insights/{job.uuid}?agent_uuid={self.agent.uuid}"
            with patch.object(views, "_public", side_effect=between_reads):
                detail = client.get(path).json()["data"]
            pending.result(timeout=10)
        self.assertEqual(
            (detail["analyzed"], detail["categories"], detail["traces"]), (0, [], [])
        )
        updated = client.get(path).json()["data"]
        self.assertEqual(
            (updated["analyzed"], updated["categories"], len(updated["traces"])),
            (1, ["New"], 1),
        )
