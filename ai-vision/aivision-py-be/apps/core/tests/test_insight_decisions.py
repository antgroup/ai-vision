"""Published business decisions are scoped to one owner and exact trace snapshot."""

import json
from copy import copy
from functools import partial

from django.db import transaction
from django.test import TestCase, override_settings
from django.utils.crypto import salted_hmac

from apps.core.models import AgentTypeConfig, Insight, InsightTrace, Space
from apps.core.services.insight_analysis import InsightAnalysisError
from apps.core.services.insight_decisions import (
    decision_key as make_decision_key,
)
from apps.core.services.insight_decisions import (
    load_decisions,
    lock_decision_scope,
    verify_decisions,
)
from apps.core.tests.helpers import create_local_user, create_test_agent

decision_key = partial(make_decision_key, revision="fixture")


@override_settings(SECRET_KEY="decision-tests")
class InsightDecisionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = create_local_user("owner")
        space = Space.objects.create(name="Demo", type=1, creator=user)
        kind = AgentTypeConfig.objects.create(agent_name="sdk", agent_product="sdk")
        agent = create_test_agent(
            space=space, agent_type=kind, agent_product="sdk", name="demo"
        )
        cls.job = Insight.objects.create(
            user=user,
            space=space,
            agent=agent,
            model_connection_uuid="fixture",
            direction=Insight.Direction.NEGATIVE,
            question="What failed?",
            days=7,
            sample_size=40,
            errors_only=False,
            state=Insight.State.ACTIVE,
        )
        cls.sample = {
            "trace_id": "a" * 32,
            "input": "requested task",
            "output": "x" * 300,
            "truncated": False,
            "is_error": False,
        }

    def evidence(self, **changes):
        fields = {
            "insight": self.job,
            "trace_id": self.sample["trace_id"],
            "start_ms": 1,
            "end_ms": 2,
            "truncated": True,
            "outcome": "problem",
            "reason": "Missing deliverable",
        }
        return InsightTrace(**(fields | changes))

    def test_legacy_rows_are_nullable_and_do_not_participate(self):
        legacy = self.evidence()
        legacy.save()
        legacy.refresh_from_db()
        self.assertIsNone(legacy.decision_key)
        with self.assertNumQueries(0):
            self.assertEqual(load_decisions(self.job, [None, ""]), {})
            verify_decisions(self.job, [legacy])

    def test_pre_revision_keys_do_not_skip_a_new_assessment(self):
        previous = salted_hmac(
            "aivision.insight.decision.v8",
            json.dumps(
                [
                    self.job.space_id,
                    self.job.user_id,
                    self.job.agent_id,
                    self.job.model_connection_uuid,
                    self.sample["trace_id"],
                    self.sample["input"],
                    self.sample["output"],
                    False,
                    False,
                ],
                separators=(",", ":"),
            ),
            algorithm="sha256",
        ).hexdigest()
        self.evidence(
            decision_key=previous, outcome="success", reason="Reported a total."
        ).save()
        current = decision_key(self.job, self.sample)
        self.assertEqual(load_decisions(self.job, [current]), {})
        self.assertEqual(self.job.traces.get().outcome, "success")

    def test_key_is_secret_scoped_and_sensitive_to_the_full_snapshot(self):
        key = decision_key(self.job, self.sample)
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        with self.settings(SECRET_KEY="rotated"):
            self.assertNotEqual(decision_key(self.job, self.sample), key)
        for change in (
            {"trace_id": "b" * 32},
            {"input": "different task"},
            {"output": "x" * 299 + "y"},
            {"truncated": True},
            {"is_error": True},
            {"is_error": None},
        ):
            with self.subTest(field=next(iter(change))):
                self.assertNotEqual(decision_key(self.job, self.sample | change), key)

    def test_scope_is_checked_even_when_supplied_a_foreign_key(self):
        key = decision_key(self.job, self.sample)
        self.evidence(decision_key=key).save()
        for field in ("space_id", "user_id", "agent_id", "model_connection_uuid"):
            with self.subTest(field=field):
                other = copy(self.job)
                setattr(other, field, "other" if field.endswith("uuid") else 999999)
                self.assertNotEqual(decision_key(other, self.sample), key)
                self.assertEqual(load_decisions(other, [key]), {})

    def test_cross_direction_and_period_reuse_until_last_report_deleted(self):
        key = decision_key(self.job, self.sample)
        self.evidence(decision_key=key).save()
        other = copy(self.job)
        other.pk = None
        other.uuid = "second"
        other.direction = Insight.Direction.POSITIVE
        other.question = "What worked?"
        other.period = Insight.Period.YESTERDAY
        other.days = 1
        other.save()
        self.assertEqual(decision_key(other, self.sample), key)
        expected = {key: {"outcome": "problem", "reason": "Missing deliverable"}}
        keys = [key, key] + [f"{n:064x}" for n in range(499)]
        with self.assertNumQueries(1):
            self.assertEqual(load_decisions(other, iter(keys)), expected)
        self.evidence(insight=other, decision_key=key).save()
        self.job.delete()
        self.assertEqual(load_decisions(other, [key]), expected)
        other.delete()
        self.assertEqual(load_decisions(other, [key]), {})

    def test_publish_checks_all_rows_and_adopts_the_published_reason(self):
        self.evidence(decision_key="a" * 64, outcome="unknown").save()
        same = self.evidence(decision_key="a" * 64, outcome="unknown", reason="New")
        fresh = self.evidence(decision_key="b" * 64, reason="Fresh")
        with self.assertNumQueries(2):
            lock_decision_scope(self.job, [same, fresh])
            verify_decisions(self.job, [same, fresh])
        self.assertEqual(same.reason, "Missing deliverable")
        self.assertEqual(fresh.reason, "Fresh")

    def test_conflicting_publication_rolls_back_without_partial_changes(self):
        self.evidence(decision_key="a" * 64).save()
        first = self.evidence(decision_key="a" * 64, reason="Draft")
        conflict = self.evidence(decision_key="a" * 64, outcome="success")
        with self.assertRaises(InsightAnalysisError) as caught:
            with transaction.atomic():
                Insight.objects.filter(pk=self.job.pk).update(analyzed=2)
                verify_decisions(self.job, [first, conflict])
        self.assertEqual(caught.exception.key, "invalid_analysis")
        self.assertEqual(first.reason, "Draft")
        self.job.refresh_from_db()
        self.assertEqual(self.job.analyzed, 0)

    def test_assessment_override_scopes_both_fingerprint_and_published_lookup(self):
        old_key = decision_key(self.job, self.sample)
        self.job.node_model_connections = {"assess": "judge", "discover": "group"}
        self.job.save()
        key = decision_key(self.job, self.sample)
        self.assertNotEqual(key, old_key)
        row = self.evidence(decision_key=key)
        verify_decisions(self.job, [row])
        row.save()

        other = copy(self.job)
        expected = {key: {"outcome": row.outcome, "reason": row.reason}}
        for default, nodes in (
            ("different-default", {"assess": "judge", "review": "reviewer"}),
            ("judge", {}),
        ):
            other.model_connection_uuid = default
            other.node_model_connections = nodes
            with self.subTest(default=default), self.assertNumQueries(1):
                self.assertEqual(decision_key(other, self.sample), key)
                self.assertEqual(load_decisions(other, [key]), expected)

        other.model_connection_uuid = self.job.model_connection_uuid
        for nodes in ({}, {"assess": "different-judge"}):
            other.node_model_connections = nodes
            with self.subTest(nodes=nodes):
                self.assertNotEqual(decision_key(other, self.sample), key)
                self.assertEqual(load_decisions(other, [key]), {})

    def test_old_default_is_reusable_as_a_new_assessment_override(self):
        key = decision_key(self.job, self.sample)
        self.evidence(decision_key=key).save()
        other = copy(self.job)
        other.model_connection_uuid = "new-default"
        other.node_model_connections = {"assess": self.job.model_connection_uuid}
        self.assertEqual(decision_key(other, self.sample), key)
        draft = self.evidence(insight=other, decision_key=key, outcome="success")
        with self.assertRaises(InsightAnalysisError):
            verify_decisions(other, [draft])
