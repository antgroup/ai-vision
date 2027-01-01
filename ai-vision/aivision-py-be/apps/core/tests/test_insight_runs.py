"""Private execution traces follow their parent report's scope and lifetime."""

from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import (
    AgentTypeConfig,
    Insight,
    InsightRun,
    ObservationSubjectBinding,
    Space,
    TraceDeletionCommand,
)
from apps.core.services.trace_deletion import drive_native_trace_deletion
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)


@override_settings(
    AIVISION_NATIVE_TRACE_DELETE_ENABLED=False, AIVISION_TRACE_DELETION_EPOCH=""
)
class InsightRunTests(TestCase):
    def setUp(self):
        self.user = create_local_user("owner")
        self.space = Space.objects.create(name="Space", type=1, creator=self.user)
        self.member = create_test_space_member(space=self.space, user=self.user, role=1)
        kind = AgentTypeConfig.objects.create(agent_name="sdk", agent_product="sdk")
        self.agent = create_test_agent(
            space=self.space, agent_type=kind, agent_product="sdk", name="sdk"
        )
        self.config = {
            "question": "Private question",
            "model_connection_uuid": uuid4().hex,
            "days": 7,
            "sample_size": 20,
            "errors_only": False,
        }
        self.job = self.new_job(interval=60)
        self.base = f"/api/v1/spaces/{self.space.uuid}/insights"
        self.detail = f"{self.base}/{self.job.uuid}"
        self.query = f"?agent_uuid={self.agent.uuid}"
        self.runs = self.detail + "/runs" + self.query
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def new_job(self, *, interval=None):
        return Insight.objects.create(
            space=self.space,
            user=self.user,
            agent=self.agent,
            **self.config,
            record_execution=True,
            interval_minutes=interval,
            state=Insight.State.ACTIVE if interval else Insight.State.COMPLETE,
        )

    def test_only_explicit_opt_in_enables_runs_for_a_new_report(self):
        for options in ({}, {"record_execution": False}, {"record_execution": True}):
            with self.subTest(options=options):
                enabled = options.get("record_execution", False)
                response = self.client.post(
                    self.base + self.query,
                    self.config | {"interval_minutes": None} | options,
                    format="json",
                )
                self.assertEqual(response.status_code, 200)
                created = response.json()["data"]
                self.assertIs(created["record_execution"], enabled)
                detail = f"{self.base}/{created['uuid']}"
                report = self.client.get(detail + self.query).json()["data"]
                self.assertIs(report["record_execution"], enabled)
                listing = self.client.get(self.base + self.query).json()["data"]
                self.assertIs(listing["items"][0]["record_execution"], enabled)
                runs = self.client.get(detail + "/runs" + self.query)
                self.assertEqual(runs.status_code, 200 if enabled else 404)

    def test_recording_rejects_non_boolean_values(self):
        for value in (None, 0, 1, "true", "false", [], {}):
            with self.subTest(value=value):
                response = self.client.post(
                    self.base + self.query,
                    self.config | {"interval_minutes": 60, "record_execution": value},
                    format="json",
                )
                self.assertEqual(response.status_code, 400)
        self.assertEqual(Insight.objects.count(), 1)

    def test_prior_report_cannot_be_opted_in_or_read_retroactively(self):
        old = Insight.objects.create(
            space=self.space,
            user=self.user,
            agent=self.agent,
            **self.config,
            interval_minutes=60,
            state=Insight.State.ACTIVE,
        )
        # Even a stale execution row must stay inaccessible without an opt-in.
        stale = old.runs.create(trace_id=uuid4().hex, started_at=timezone.now())
        detail = f"{self.base}/{old.uuid}"
        for body in (
            {"record_execution": True},
            {"action": "update", "record_execution": True},
        ):
            response = self.client.patch(detail + self.query, body, format="json")
            self.assertEqual(response.status_code, 400)
        report = self.client.get(detail + self.query)
        self.assertIs(report.json()["data"]["record_execution"], False)
        self.assertNotIn(stale.trace_id, report.content.decode())
        runs = self.client.get(detail + "/runs" + self.query + "&record_execution=true")
        self.assertEqual(runs.status_code, 404)
        self.assertNotIn(stale.trace_id, runs.content.decode())

    def test_execution_traces_are_loaded_separately_newest_first(self):
        now = timezone.now()
        for number in range(1, 11):
            self.job.runs.create(
                trace_id=f"{number:032x}",
                started_at=now,
                finished_at=now,
                state=InsightRun.State.SUCCEEDED,
                matched=28,
                sampled=20,
                analyzed=18,
                spans=[{"name": "insight.run", "span_id": f"{number:016x}"}],
            )
        current = self.job.runs.create(trace_id=uuid4().hex, started_at=now)
        self.new_job().runs.create(trace_id=uuid4().hex, started_at=now)
        report = self.client.get(self.detail + self.query)
        self.assertEqual(report.status_code, 200)
        self.assertNotIn(current.trace_id, report.content.decode())
        first = self.client.get(self.runs).json()["data"]
        self.assertEqual(first["total"], 11)
        self.assertEqual(len(first["items"]), 10)
        running, last = first["items"][:2]
        self.assertEqual(running["state"], "running")
        self.assertIsNone(running["finished_at"])
        self.assertEqual(running["trace"], {"traceId": current.trace_id, "spans": []})
        self.assertEqual(last["trace_id"], f"{10:032x}")
        self.assertEqual(
            last["trace"],
            {
                "traceId": last["trace_id"],
                "spans": [{"name": "insight.run", "span_id": f"{10:016x}"}],
            },
        )
        self.assertEqual(
            (last["matched"], last["sampled"], last["analyzed"]), (28, 20, 18)
        )
        self.assertNotIn("spans", last)
        self.assertNotIn(self.job.question, str(first))
        second = self.client.get(self.runs + "&page=2").json()["data"]
        self.assertEqual(second["total"], 11)
        self.assertEqual([item["trace_id"] for item in second["items"]], [f"{1:032x}"])
        self.assertEqual(
            self.client.get(self.runs + "&page=3").json()["data"]["items"], []
        )
        for page in ("0", "1.5", "1000000"):
            with self.subTest(page=page):
                self.assertEqual(
                    self.client.get(self.runs + "&page=" + page).status_code, 400
                )

    def test_private_read_requires_the_current_owner_agent_and_live_permissions(self):
        self.job.runs.create(trace_id=uuid4().hex, started_at=timezone.now())
        other = create_local_user("other")
        create_test_space_member(space=self.space, user=other, role=2)
        another = create_test_agent(
            space=self.space,
            agent_type=self.agent.agent_type,
            agent_product="sdk",
            name="other",
        )
        self.assertEqual(
            self.client.get(
                self.runs.replace(self.agent.uuid, another.uuid)
            ).status_code,
            404,
        )
        self.assertEqual(self.client.get(self.detail + "/runs").status_code, 404)
        self.assertEqual(self.client.delete(self.runs).status_code, 405)
        self.client.force_authenticate(user=other)
        self.assertEqual(self.client.get(self.runs).status_code, 403)
        self.client.force_authenticate(user=self.user)
        self.member.role = 3
        self.member.save()
        self.assertEqual(self.client.get(self.runs).status_code, 403)

    def test_rebinding_agent_does_not_transfer_earlier_private_runs(self):
        self.job.runs.create(trace_id=uuid4().hex, started_at=timezone.now())
        other = create_local_user("new-owner")
        create_test_space_member(space=self.space, user=other, role=2)
        self.agent.observation_subject_binding = ObservationSubjectBinding.objects.get(
            space=self.space, user=other
        )
        self.agent.save(update_fields=["observation_subject_binding"])
        self.assertEqual(self.client.get(self.runs).status_code, 403)
        self.client.force_authenticate(user=other)
        self.assertEqual(self.client.get(self.runs).status_code, 404)

    def test_report_deletion_cascades_to_runs(self):
        self.job.runs.create(trace_id=uuid4().hex, started_at=timezone.now())
        self.assertEqual(self.client.delete(self.detail + self.query).status_code, 200)
        self.assertFalse(InsightRun.objects.exists())
        self.assertEqual(self.client.get(self.runs).status_code, 404)

    def test_source_deletion_removes_all_runs_only_for_affected_reports(self):
        source = uuid4().hex
        self.job.investigation = {
            "finding": "derived",
            "evidence": [{"trace_id": source}],
        }
        self.job.save(update_fields=["investigation"])
        batch = self.new_job()
        unrelated = self.new_job(interval=60)
        for job in (self.job, batch, unrelated):
            job.traces.create(
                trace_id=uuid4().hex if job == unrelated else source,
                start_ms=123,
                end_ms=456,
                truncated=False,
                category="Code",
                subcategory="Repair",
            )
            job.runs.create(trace_id=uuid4().hex, started_at=timezone.now())
        self.job.runs.create(trace_id=uuid4().hex, started_at=timezone.now())
        command = TraceDeletionCommand.objects.create(
            phase="committed",
            agent_id_at_admission=self.agent.pk,
            space_id_at_admission=self.space.pk,
            agent_uuid=self.agent.uuid,
            space_uuid=self.space.uuid,
            actor_key_id=1,
            submitted_count=1,
            sources=[{"trace_id": source}],
            legacy_session_ids=[],
        )
        module = "apps.core.services.trace_deletion"
        with (
            patch(module + "._withdraw_diagnosis"),
            patch(module + "._diagnosis"),
            patch(module + "._storage", return_value={"phase": "complete"}),
        ):
            drive_native_trace_deletion(command.pk)
        self.assertFalse(Insight.objects.filter(pk=batch.pk).exists())
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, Insight.State.PAUSED)
        self.assertEqual(self.job.investigation, {})
        self.assertEqual(
            self.client.get(self.runs).json()["data"], {"items": [], "total": 0}
        )
        self.assertEqual(InsightRun.objects.get().insight, unrelated)
