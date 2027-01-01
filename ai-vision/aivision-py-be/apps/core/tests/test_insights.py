"""Insight endpoints and durable worker with controlled source and model I/O."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import (
    AgentTypeConfig,
    Insight,
    InsightRun,
    InsightTrace,
    Space,
    TraceDeletionCommand,
)
from apps.core.services import insights
from apps.core.services.insight_analysis import InsightAnalysisError
from apps.core.services.trace_deletion import drive_native_trace_deletion
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)


def row(number, text="private excerpt"):
    return {
        "trace_id": f"{number:032x}",
        "input": text,
        "output": "",
        "duration_ms": 30,
        "is_error": False,
        "start_ms": 123,
        "end_ms": 153,
        "total_tokens": None,
        "truncated": False,
    }


def classification(**kwargs):
    return {
        "summary": "People request fixes",
        "categories": [
            {
                "name": "Code",
                "description": "Coding tasks",
                "subcategories": [
                    {"name": "Repair", "indices": list(range(len(kwargs["samples"])))}
                ],
            },
        ],
    }


@override_settings(
    AIVISION_NATIVE_TRACE_DELETE_ENABLED=False, AIVISION_TRACE_DELETION_EPOCH=""
)
class InsightTests(TestCase):
    def setUp(self):
        self.user = create_local_user("owner")
        self.space = Space.objects.create(name="Space", type=1, creator=self.user)
        self.member = create_test_space_member(space=self.space, user=self.user, role=1)
        kind = AgentTypeConfig.objects.create(agent_name="sdk", agent_product="sdk")
        self.agent = create_test_agent(
            space=self.space, agent_type=kind, agent_product="sdk", name="sdk"
        )
        self.base = f"/api/v1/spaces/{self.space.uuid}/insights"
        self.query = f"?agent_uuid={self.agent.uuid}"
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.body = {
            "question": "Which requests?",
            "model_connection_uuid": uuid4().hex,
            "days": 7,
            "errors_only": False,
            "sample_size": 20,
            "interval_minutes": None,
        }
        self.connection = {
            "uuid": self.body["model_connection_uuid"],
            "space_uuid": self.space.uuid,
            "endpoint": "https://models.invalid/v1",
            "model_name": "judge-a",
        }
        self.metadata = self.enterContext(patch("requests.get"))
        self.metadata.return_value.status_code = 200
        self.metadata.return_value.json.return_value = self.connection
        self.source = self.enterContext(
            patch.object(
                insights, "sample_traces", return_value=([row(1), row(2, "")], 45)
            )
        )
        self.model = self.enterContext(
            patch.object(insights, "analyze_traces", side_effect=classification)
        )

    def create(self, **config):
        response = self.client.post(
            self.base + self.query, self.body | config, format="json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.uuid = response.json()["data"]["uuid"]
        self.detail = self.base + "/" + self.uuid + self.query
        self.assertEqual(response.json()["data"]["state"], "queued")
        self.model.assert_not_called()

    def result(self):
        return self.client.get(self.detail).json()["data"]

    def action(self, action, status=200):
        response = self.client.patch(self.detail, {"action": action}, format="json")
        self.assertEqual(response.status_code, status, response.content)
        return response.json()["data"]

    def test_batch_and_evidence_only_after_explicit_submission(self):
        self.create(errors_only=True)
        self.assertTrue(insights.run_next())
        self.assertFalse(insights.run_next())
        result = self.result()
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["direction"], "usage")
        self.assertEqual(
            (result["matched"], result["sampled"], result["analyzed"]), (45, 2, 1)
        )
        [trace] = result["traces"]
        self.assertIsNone(trace["total_tokens"])
        self.assertEqual(trace["category"], "Code")
        self.assertEqual(trace["trace_id"], row(1)["trace_id"])
        self.assertNotIn("private excerpt", str(result))
        self.assertNotIn("indices", str(result))
        self.assertEqual(self.model.call_args.kwargs["space_id"], self.space.uuid)
        self.assertIsNone(self.model.call_args.kwargs["categories"])
        params = self.source.call_args.kwargs
        self.assertEqual(params["end_ms"] - params["start_ms"], 7 * 86_400_000)
        self.assertTrue(params["errors_only"])
        self.action("pause", 409)
        listing = self.client.get(self.base + self.query).json()["data"]
        self.assertEqual(listing["total"], 1)
        self.assertNotIn("traces", listing["items"][0])
        self.assertEqual(self.client.delete(self.detail).status_code, 200)
        self.assertFalse(InsightTrace.objects.exists())
        self.assertEqual(self.client.get(self.detail).status_code, 404)

    def test_serialization_failure_after_save_retries_only_publication(self):
        self.create()
        save = Insight.save
        publications = []

        def abort_once(job, *args, **kwargs):
            save(job, *args, **kwargs)
            if "through_ms" in kwargs.get("update_fields", ()):
                publications.append(job.pk)
                if len(publications) == 1:
                    raise DatabaseError(6235, "Cannot serialize")

        with patch.object(Insight, "save", abort_once):
            self.assertTrue(insights.run_next())
        self.assertEqual(len(publications), 2)
        self.model.assert_called_once()
        self.source.assert_called_once()
        self.assertEqual(self.result()["state"], "complete")
        self.assertEqual(InsightTrace.objects.count(), 1)

    def test_only_serialization_failures_retry_and_only_once(self):
        for code, attempts in ((6235, 2), (9999, 1)):
            with self.subTest(code=code):
                self.model.reset_mock()
                self.create()
                with patch.object(
                    insights, "verify_decisions", side_effect=DatabaseError(code)
                ) as verify:
                    self.assertTrue(insights.run_next())
                self.assertEqual(verify.call_count, attempts)
                self.model.assert_called_once()
                self.assertEqual(self.result()["state"], "failed")
                self.assertIsNone(self.result()["through_ms"])
                self.assertFalse(InsightTrace.objects.exists())

    def test_continuous_uses_timer_and_fixed_labels_without_recounting(self):
        self.create(interval_minutes=60)
        insights.run_next()
        first = self.result()
        self.assertEqual(first["state"], "active")
        self.assertFalse(insights.run_next())
        self.source.return_value = ([row(1), row(3, "x" * 400)], 2)
        later = timezone.now() + timedelta(minutes=61)
        with patch.object(timezone, "now", return_value=later):
            self.assertTrue(insights.run_next())
        self.assertEqual(self.source.call_args.kwargs["start_ms"], first["through_ms"])
        kwargs = self.model.call_args.kwargs
        self.assertEqual(kwargs["categories"], first["categories"])
        self.assertEqual(
            [s["trace_id"] for s in kwargs["samples"]], [row(3)["trace_id"]]
        )
        self.assertEqual(self.result()["analyzed"], 2)
        self.assertTrue(self.result()["traces"][0]["truncated"])
        self.assertEqual(self.action("pause")["state"], "paused")
        self.assertFalse(insights.run_next())
        self.assertEqual(self.action("resume")["state"], "queued")

    def test_empty_then_failure_keeps_cursor_and_retries(self):
        self.source.return_value = ([], 0)
        self.create(interval_minutes=15, record_execution=False)
        insights.run_next()
        self.model.assert_not_called()
        first = self.result()
        self.source.return_value = ([row(4)], 1)
        self.model.side_effect = InsightAnalysisError()
        self.action("update")
        insights.run_next()
        failed = self.result()
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["error"], "invalid_analysis")
        self.assertEqual(failed["through_ms"], first["through_ms"])
        self.assertFalse(insights.run_next())
        self.model.side_effect = classification
        self.action("retry")
        insights.run_next()
        self.assertEqual(self.result()["analyzed"], 1)
        self.assertFalse(InsightRun.objects.exists())

    def test_no_problems_does_not_freeze_an_empty_taxonomy_or_compare_old_inputs(self):
        self.create(direction="negative", interval_minutes=15)
        self.enterContext(
            patch.object(
                insights,
                "assess_tasks",
                side_effect=[
                    [{"outcome": "success", "reason": "Delivered"}],
                    [
                        {"outcome": "problem", "reason": "No result"},
                        {"outcome": "success", "reason": "Result returned"},
                    ],
                ],
            )
        )
        self.model.side_effect = [
            {
                "summary": "One unresolved request",
                "categories": [
                    {
                        "name": "Missing result",
                        "description": "No result was returned",
                        "subcategories": [
                            {
                                "name": "Timeout",
                                "action": "Check retries",
                                "indices": [0],
                            }
                        ],
                    }
                ],
            },
        ]
        insights.run_next()
        first = self.result()
        self.assertEqual(first["categories"], [])
        self.assertEqual(first["analyzed"], 1)
        self.assertEqual(first["traces"][0]["outcome"], "success")
        self.model.assert_not_called()
        self.source.return_value = ([row(1), row(3), {**row(4), "truncated": True}], 3)
        self.action("update")
        with patch.object(
            timezone, "now", return_value=timezone.now() + timedelta(minutes=1)
        ):
            insights.run_next()
        self.assertIsNone(self.model.call_args.kwargs["categories"])
        current = self.result()
        self.assertEqual(current["analyzed"], 3)
        problem = next(r for r in current["traces"] if r["outcome"] == "problem")
        self.assertEqual(problem["trace_id"], row(3)["trace_id"])
        self.assertEqual(problem["category"], "Missing result")
        self.assertEqual(problem["comparison_id"], "")

    def test_expired_claim_recovery_and_pause_fences_late_results(self):
        self.create(interval_minutes=15, record_execution=True)
        Insight.objects.update(
            state="running", claim=uuid4(), due_at=timezone.now() - timedelta(minutes=1)
        )

        def pause(**kwargs):
            self.assertFalse(insights.run_next())
            self.action("pause")
            return classification(**kwargs)

        self.model.side_effect = pause
        self.assertTrue(insights.run_next())
        self.assertEqual(self.result()["state"], "paused")
        self.assertFalse(InsightTrace.objects.exists())
        run = InsightRun.objects.get()
        self.assertEqual(run.state, "interrupted")
        self.assertEqual(run.spans[-1]["attributes"]["insight.state"], "interrupted")
        self.assertNotIn("insight.publish", [span["name"] for span in run.spans])

    def test_expired_worker_cannot_overwrite_replacement_or_reopen_history(self):
        self.create(record_execution=True)

        def supersede(**kwargs):
            old = InsightRun.objects.get()
            self.assertNotEqual(old.trace_id, Insight.objects.get().claim.hex)
            Insight.objects.update(due_at=timezone.now() - timedelta(minutes=1))
            self.model.side_effect = classification
            insights.run_next()
            raise InsightAnalysisError()

        self.model.side_effect = supersede
        insights.run_next()
        self.assertEqual(self.result()["state"], "complete")
        self.assertEqual(
            list(InsightRun.objects.order_by("id").values_list("state", flat=True)),
            ["interrupted", "succeeded"],
        )

    def test_delete_during_analysis_does_not_resurrect_history_or_evidence(self):
        self.create(record_execution=True)

        def delete(**kwargs):
            self.client.delete(self.detail)
            return classification(**kwargs)

        self.model.side_effect = delete
        insights.run_next()
        self.assertFalse(Insight.objects.exists())
        self.assertFalse(InsightRun.objects.exists())
        self.assertFalse(InsightTrace.objects.exists())

    def test_pause_during_sampling_avoids_model_transfer(self):
        self.create(interval_minutes=15)

        def pause(**kwargs):
            self.action("pause")
            return [row(1)], 1

        self.source.side_effect = pause
        insights.run_next()
        self.model.assert_not_called()
        self.assertEqual(self.result()["state"], "paused")

    @override_settings(
        AIVISION_TRACE_DELETION_EPOCH="test",
        SIGNOZ_TRACE_DELETION_KEY="test",
        SIGNOZ_INTERNAL_URL="http://test.invalid",
    )
    def test_model_retry_budget_covered_by_writer_fence(self):
        self.create()
        module = "apps.core.services.trace_deletion"
        clock = timezone.now()

        def slow_model(**kwargs):
            nonlocal clock
            clock += timedelta(seconds=150)
            return classification(**kwargs)

        self.model.side_effect = slow_model
        with (
            patch(module + ".current_ingest_org_id", return_value="org"),
            patch(module + "._writer_request", return_value={"phase": "open"}),
            patch.object(timezone, "now", side_effect=lambda: clock),
        ):
            insights.run_next()
        self.assertEqual(self.result()["state"], "complete")

    def test_owner_and_live_permission_required_before_reads_and_execution(self):
        self.create()
        other = create_local_user("other")
        create_test_space_member(space=self.space, user=other, role=2)
        another = create_test_agent(
            space=self.space,
            agent_type=self.agent.agent_type,
            agent_product="sdk",
            name="another",
        )
        self.assertEqual(
            self.client.get(
                self.detail.replace(self.agent.uuid, another.uuid)
            ).status_code,
            404,
        )
        self.client.force_authenticate(user=other)
        self.assertEqual(self.client.get(self.detail).status_code, 403)
        self.assertEqual(
            self.client.post(
                self.base + self.query, self.body, format="json"
            ).status_code,
            403,
        )
        self.member.role = 3
        self.member.save()
        self.client.force_authenticate(user=self.user)
        self.assertEqual(self.client.delete(self.detail).status_code, 403)
        insights.run_next()
        self.assertEqual(Insight.objects.get().error, "permission_denied")
        self.source.assert_not_called()
        self.model.assert_not_called()

    def test_invalid_ranges_and_unknown_fields_never_create_jobs(self):
        for config in (
            {"direction": None},
            {"direction": "errors"},
            {"direction": ["positive"]},
            {"sample_size": 501},
            {"period": "yesterday", "time_zone": "UTC"},
            {
                "period": "previous_week",
                "time_zone": "Asia/Shanghai",
                "interval_minutes": 60,
            },
            {"period": "previous_week", "time_zone": "../../zone"},
            {"period": "previous_week", "time_zone": "Unknown/Unknown"},
            {"period": "previous_week"},
            {"period": "previous_week", "time_zone": ["UTC"]},
            {"period": "rolling", "time_zone": "UTC"},
            {"period": "month", "time_zone": "UTC"},
            {"window_end_ms": 123},
            {"days": True},
            {"interval_minutes": 0},
            {"question": " "},
            {"errors_only": 1},
            {"space_uuid": "foreign"},
            {"model_connection_uuid": "../model"},
        ):
            with self.subTest(config=config):
                response = self.client.post(
                    self.base + self.query, self.body | config, format="json"
                )
                self.assertEqual(response.status_code, 400)
        self.assertFalse(Insight.objects.exists())

    def test_yesterday_uses_local_midnights_and_is_frozen_across_retry(self):
        # US daylight saving time starts on March 8. Yesterday has 23 hours.
        anchor = datetime(2026, 3, 9, 5, tzinfo=UTC)
        with patch("apps.core.services.insights.timezone") as clock:
            clock.now.return_value = anchor
            self.create(period="yesterday", time_zone="America/New_York", days=1)
        job = self.result()
        self.assertEqual(job["window_end_ms"], int(anchor.timestamp() - 3600) * 1000)
        self.assertEqual(job["window_end_ms"] - job["window_start_ms"], 23 * 3600_000)
        self.model.side_effect = InsightAnalysisError()
        self.assertTrue(insights.run_next())
        self.action("retry")
        self.model.side_effect = classification
        self.assertTrue(insights.run_next())
        for call in self.source.call_args_list:
            self.assertEqual(call.kwargs["start_ms"], job["window_start_ms"])
            self.assertEqual(call.kwargs["end_ms"], job["window_end_ms"])
        self.assertEqual(self.result()["through_ms"], job["window_end_ms"])

    def test_later_batch_failure_publishes_nothing_and_preserves_cursor(self):
        self.source.return_value = ([row(i) for i in range(90)], 90)
        self.create(sample_size=100, interval_minutes=60)
        self.model.side_effect = [
            classification(samples=[None] * 40),
            InsightAnalysisError(),
        ]
        self.assertTrue(insights.run_next())
        self.assertEqual(self.model.call_count, 2)
        failed = self.result()
        self.assertEqual(failed["state"], "failed")
        self.assertIsNone(failed["through_ms"])
        self.assertEqual(failed["traces"], [])
        self.assertEqual(failed["categories"], [])
        self.action("retry")
        self.model.side_effect = classification
        self.assertTrue(insights.run_next())
        report = self.result()
        self.assertEqual(
            [len(c.kwargs["samples"]) for c in self.model.call_args_list[-3:]],
            [40, 40, 10],
        )
        self.assertEqual(report["analyzed"], 90)
        self.assertEqual(len(report["traces"]), 90)
        self.assertEqual(report["summary"], "")

    def fail_discovery(self):
        self.assessed = []

        def judge(*, samples, **kwargs):
            self.assessed.extend(s["trace_id"] for s in samples)
            return [{"outcome": "problem", "reason": "Not delivered"} for _ in samples]

        self.enterContext(patch.object(insights, "assess_tasks", side_effect=judge))
        self.source.return_value = ([row(1), row(2)], 2)
        self.create(direction="negative")
        self.model.side_effect = InsightAnalysisError()
        self.assertTrue(insights.run_next())
        self.assertEqual(self.result()["state"], "failed")
        self.assertEqual(self.assessed, [row(1)["trace_id"], row(2)["trace_id"]])
        self.assessed.clear()
        self.model.side_effect = classification

    def test_published_judgments_follow_assessor_configuration_not_grouping(self):
        judge = self.enterContext(
            patch.object(
                insights,
                "assess_tasks",
                return_value=[{"outcome": "problem", "reason": "Not delivered"}],
            )
        )
        assessor = self.connection["uuid"]
        self.create(direction="negative")
        self.assertTrue(insights.run_next())
        self.assertEqual(self.result()["state"], "complete")
        self.assertEqual(judge.call_count, 1)
        self.connection.update(name="Renamed", status="available", gmt_modified="later")
        for change, expected in (
            ({}, 1),
            ({"model_name": "judge-b"}, 2),
            ({"endpoint": "https://new.invalid/v1"}, 3),
        ):
            self.connection.update(change)
            self.model.reset_mock()
            self.create(
                direction="positive",
                model_connection_uuid="other-grouping-model",
                node_model_connections={"assess": assessor},
            )
            self.assertTrue(insights.run_next())
            self.assertEqual(self.result()["state"], "complete")
            self.assertEqual(judge.call_count, expected)
            self.assertEqual(judge.call_args.kwargs["model_connection_uuid"], assessor)
        for call in self.metadata.call_args_list:
            self.assertTrue(call.args[0].endswith(f"/model-connection/{assessor}"))
            self.assertFalse(call.kwargs["allow_redirects"])

    def test_retry_does_not_use_checkpoint_after_in_place_assessor_change(self):
        self.fail_discovery()
        self.connection.update(model_name="judge-b")
        self.action("retry")
        self.assertTrue(insights.run_next())
        self.assertEqual(self.result()["state"], "complete")
        self.assertEqual(self.assessed, [row(1)["trace_id"], row(2)["trace_id"]])

    def test_changed_assessor_during_trial_does_not_publish_or_checkpoint(self):
        self.create(direction="negative", record_execution=True)
        self.metadata.return_value.json.side_effect = [
            self.connection,
            self.connection | {"model_name": "judge-b"},
        ]
        with patch.object(
            insights,
            "assess_tasks",
            return_value=[{"outcome": "problem", "reason": "Not delivered"}],
        ):
            self.assertTrue(insights.run_next())
        self.model.assert_not_called()
        self.assertEqual(self.result()["error"], "model_unavailable")
        self.assertFalse(self.result()["traces"])
        self.assertIsNone(Insight.objects.get().pending_decisions)
        self.assertNotIn(
            self.connection["endpoint"], str(InsightRun.objects.get().spans)
        )

    def test_invalid_assessor_metadata_cannot_fall_back_to_pending_decisions(self):
        self.fail_discovery()
        for metadata in (
            self.connection | {"space_uuid": "other-space"},
            self.connection | {"uuid": "other-connection"},
            self.connection | {"model_name": ""},
            self.connection | {"endpoint": None},
            None,
        ):
            with self.subTest(metadata=metadata):
                self.metadata.return_value.json.return_value = metadata
                self.action("retry")
                self.assertTrue(insights.run_next())
                self.assertEqual(self.result()["error"], "model_unavailable")
                self.assertEqual(self.assessed, [])
                self.assertFalse(self.result()["traces"])
        self.metadata.return_value.status_code = 403
        self.metadata.return_value.json.return_value = self.connection
        self.action("retry")
        self.assertTrue(insights.run_next())
        self.assertEqual(self.result()["error"], "model_unavailable")
        self.assertEqual(self.assessed, [])
        self.assertFalse(self.result()["traces"])

    def test_retry_rechecks_only_new_and_changed_source_snapshots(self):
        self.fail_discovery()
        self.source.return_value = ([row(2, "updated"), row(1), row(3)], 3)
        self.action("retry")
        self.assertTrue(insights.run_next())
        self.assertEqual(self.assessed, [row(2)["trace_id"], row(3)["trace_id"]])
        self.assertEqual(self.result()["analyzed"], 3)
        self.assertFalse(InsightRun.objects.exists())

    def test_unpublished_judgments_are_private_and_yield_to_publication(self):
        self.fail_discovery()
        failed_detail = self.detail
        self.model.reset_mock()
        self.create(direction="negative")
        with patch.object(
            insights,
            "assess_tasks",
            return_value=[
                {"outcome": "success", "reason": "Delivered"},
                {"outcome": "success", "reason": "Confirmed"},
            ],
        ):
            self.assertTrue(insights.run_next())
        published = self.result()["traces"]
        self.assertEqual([r["outcome"] for r in published], ["success", "success"])
        self.detail = failed_detail
        self.action("retry")
        self.assertTrue(insights.run_next())
        self.assertEqual(self.result()["traces"], published)
        self.assertEqual(self.assessed, [])

    def test_native_withdrawal_removes_unpublished_judgments_too(self):
        from apps.core.services.trace_deletion import _withdraw_insights

        self.fail_discovery()
        pending = Insight.objects.get().pending_decisions
        self.assertEqual(len(pending), 2)
        self.assertNotIn("private excerpt", str(pending))
        _withdraw_insights(
            TraceDeletionCommand(
                space_id_at_admission=self.space.pk,
                agent_id_at_admission=self.agent.pk,
                sources=[{"trace_id": row(1)["trace_id"]}],
            )
        )
        self.assertIsNone(Insight.objects.get().pending_decisions)

    def test_delete_source_withdraws_its_derived_report(self):
        self.create()
        insights.run_next()
        self.model.reset_mock()
        self.create(interval_minutes=60)
        insights.run_next()
        unrelated = Insight.objects.create(
            space=self.space, agent=self.agent, user=self.user, **self.body
        )
        command = TraceDeletionCommand.objects.create(
            phase="committed",
            agent_id_at_admission=self.agent.pk,
            space_id_at_admission=self.space.pk,
            agent_uuid=self.agent.uuid,
            space_uuid=self.space.uuid,
            actor_key_id=1,
            submitted_count=1,
            sources=[{"trace_id": row(1)["trace_id"]}],
            legacy_session_ids=[],
        )
        module = "apps.core.services.trace_deletion"
        with (
            patch(module + "._withdraw_diagnosis"),
            patch(module + "._diagnosis"),
            patch(module + "._storage", return_value={"phase": "complete"}),
        ):
            drive_native_trace_deletion(command.pk)
        self.assertEqual(Insight.objects.exclude(uuid=self.uuid).get(), unrelated)
        live = self.result()
        self.assertEqual(live["state"], "paused")
        self.assertEqual(live["error"], "source_deleted")
        self.assertEqual(live["question"], self.body["question"])
        self.assertEqual(
            (live["analyzed"], live["categories"], live["summary"]), (0, [], "")
        )
        self.assertFalse(InsightTrace.objects.exists())
