"""Project isolation, validation and observation across the two execution clocks."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import requests
from django.core.cache import cache
from django.db import OperationalError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from ..models import Space, TraceAssistantRun, TraceAssistantTrace
from ..permissions.constants import ROLE_PERMISSIONS, TELEMETRY_TRACE_READ
from .helpers import create_local_user, create_test_space_member


def step(name, offset, duration, state="ok"):
    return dict(name=name, offset_ms=offset, duration_ms=duration, state=state)


@override_settings(
    AGENTLENS_BASE_URL="https://agentlens.invalid",
    AGENTLENS_TOKEN="fixture-service-token",
)
class AssistantProjectTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = create_local_user("project-admin")
        cls.dev = create_local_user("project-dev")
        cls.reader = create_local_user("project-reader")
        cls.space = Space.objects.create(
            name="Team", type=2, owner=cls.admin, creator=cls.admin
        )
        for user, role in ((cls.admin, 1), (cls.dev, 2), (cls.reader, 3)):
            create_test_space_member(space=cls.space, user=user, role=role)

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(self.dev)
        base = f"/api/v1/spaces/{self.space.uuid}/trace-assistant"
        self.url = f"{base}/project/traces"
        self.ask_url = f"{base}/ask"
        self.event = dict(
            trace_id=uuid4().hex,
            session_id=uuid4().hex,
            turn=1,
            mode="local",
            scope="spans",
            source="signoz",
            topic="errors",
            state="answered",
            attached=False,
            total_rows=9,
            sample_rows=None,
            citation_count=1,
            elapsed_ms=7,
            steps=[step("ava.analyze", 0, 5), step("answer.local", 5, 2)],
        )
        self.detail = f'{self.url}/{self.event["trace_id"]}'
        self.model = self.event | dict(
            mode="model",
            sample_rows=1,
            elapsed_ms=30,
            attached=True,
            steps=[
                step("ava.analyze", 0, 5),
                step("context.sample", 5, 1),
                step("model.request", 6, 24),
            ],
        )
        self.headers = {
            "HTTP_X_AVA_TRACE_ID": self.event["trace_id"],
            "HTTP_X_AVA_SESSION_ID": self.event["session_id"],
            "HTTP_X_AVA_TURN": "1",
            "HTTP_X_AVA_SOURCE": "signoz",
            "HTTP_X_AVA_TOPIC": "errors",
        }
        self.body = {
            "connection_uuid": "private-connection",
            "question": "private-question",
            "scope": "spans",
            "total_rows": 9,
            "rows": [
                dict(
                    ref=7,
                    parent_ref=None,
                    name="private-tool",
                    status="error",
                    start_ms=None,
                    duration_ms=7,
                    tokens=None,
                    model="private-model",
                )
            ],
            "excerpts": {"input": "private-excerpt"},
        }
        self.metric = dict(
            name="answer_supported", verdict="good", reason="private-answer [7]."
        )
        self.trial = self.enterContext(
            patch("apps.core.views.agentlens_proxy.http_requests.post")
        )
        self.trial.return_value = SimpleNamespace(
            status_code=200,
            json=lambda: {
                "execution": {"status": "succeeded"},
                "metrics": [self.metric],
            },
        )

    def report(self, event=None):
        response = self.client.post(self.url, event or self.event, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            response.data["data"], {"trace_id": (event or self.event)["trace_id"]}
        )

    def get(self, url=None, **filters):
        response = self.client.get(url or self.url, filters)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("no-store", response["Cache-Control"])
        return response.data["data"]

    def ask(self, **headers):
        return self.client.post(self.ask_url, self.body, format="json", **headers)

    def feedback(self, helpful):
        return self.client.patch(self.detail, {"helpful": helpful}, format="json")

    def test_automatic_browser_observation_and_independent_feedback(self):
        self.client.force_authenticate(self.reader)
        self.report()
        trace = self.get(self.detail)
        self.assertEqual(self.get()["items"], [trace])
        root, analysis, answer = trace["spans"]
        self.assertEqual(root["name"], "assistant.turn")
        self.assertIsNone(root["parent_span_id"])
        self.assertRegex(root["span_id"], r"^[a-f0-9]{16}$")
        self.assertEqual(analysis["parent_span_id"], root["span_id"])
        self.assertEqual(answer["parent_span_id"], root["span_id"])
        self.assertIsNone(trace["server_state"])
        self.assertTrue(trace["can_rate"])
        for helpful in (True, False, None):
            self.assertEqual(
                self.feedback(helpful).data["data"], trace | {"helpful": helpful}
            )
            self.report()
            self.assertIs(self.get(self.detail)["helpful"], helpful)
        self.assertFalse(TraceAssistantRun.objects.exists())

    def test_viewer_and_space_isolation_including_session_and_trace_collisions(self):
        self.report()
        original = self.get(self.detail)
        self.client.force_authenticate(self.reader)
        self.assertFalse(self.get()["space_wide"])
        self.assertEqual(self.get()["total"], 0)
        self.assertEqual(self.client.get(self.detail).status_code, 404)
        self.assertEqual(self.feedback(True).status_code, 404)
        duplicate = self.client.post(self.url, self.event, format="json")
        self.assertEqual(duplicate.status_code, 409)
        self.report(self.event | {"trace_id": uuid4().hex})
        self.client.force_authenticate(self.admin)
        project = self.get()
        self.assertTrue(project["space_wide"])
        self.assertEqual(project["total"], 2)
        self.assertEqual(len({r["session_id"] for r in project["items"]}), 2)
        self.assertNotIn(self.reader.uuid, str(project))
        self.assertNotIn(self.dev.name, str(project))
        self.assertNotIn(self.event["session_id"], str(project))
        self.assertEqual(self.get(self.detail), original | {"can_rate": False})
        self.assertEqual(self.feedback(False).status_code, 404)
        other = Space.objects.create(name="Other", type=1, creator=self.admin)
        create_test_space_member(space=other, user=self.admin, role=1)
        self.assertEqual(
            self.get(self.url.replace(self.space.uuid, other.uuid))["total"], 0
        )
        self.assertEqual(
            self.client.get(
                self.detail.replace(self.space.uuid, other.uuid)
            ).status_code,
            404,
        )
        self.client.force_authenticate(create_local_user("outside"))
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(
            self.client.post(self.url, self.event, format="json").status_code, 404
        )
        self.client.force_authenticate(self.reader)
        with patch.dict(
            ROLE_PERMISSIONS, {3: ROLE_PERMISSIONS[3] - {TELEMETRY_TRACE_READ}}
        ):
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertEqual(
                self.client.post(self.url, self.event, format="json").status_code, 403
            )

    def test_filters_page_counts_and_rolling_retention(self):
        self.report()
        self.feedback(False)
        session_id = self.get(self.detail)["session_id"]
        for turn in range(2, 28):
            self.report(self.event | dict(turn=turn, trace_id=uuid4().hex))
        self.report(
            self.event
            | dict(
                trace_id=uuid4().hex,
                session_id=uuid4().hex,
                scope="traces",
                mode="period",
                topic="period",
                source="langfuse",
                state="failed",
                total_rows=0,
                citation_count=0,
                steps=[step("period.fetch", 0, 7, "failed")],
            )
        )
        first = self.get()
        self.assertEqual(first["project"], "ava")
        self.assertEqual(len(first["items"]), 25)
        self.assertEqual(first["total"], 28)
        self.assertEqual(
            first["summary"],
            dict(
                answered=27,
                insufficient=0,
                stopped=0,
                failed=1,
                helpful=0,
                unhelpful=1,
            ),
        )
        self.assertEqual(first["items"][0]["mode"], "period")
        self.assertEqual(len(self.get(page=2)["items"]), 3)
        self.assertEqual(
            self.get(mode="local", rating="unrated", session_id=session_id)["total"], 26
        )
        self.assertEqual(self.get(state="failed")["summary"]["failed"], 1)
        record = TraceAssistantTrace.objects.filter(trace_id=self.event["trace_id"])
        record.update(gmt_create=timezone.now() - timedelta(days=8))
        self.assertEqual(self.get(rating="unhelpful")["total"], 0)
        self.assertEqual(self.get(days=30, rating="unhelpful")["total"], 1)
        record.update(gmt_create=timezone.now() - timedelta(days=31))
        self.assertEqual(self.client.get(self.detail).status_code, 404)
        self.assertEqual(self.feedback(True).status_code, 404)
        self.report(self.event | {"trace_id": uuid4().hex})
        self.assertFalse(record.exists())

    def test_reject_extra_fields_arbitrary_text_and_forged_server_events(self):
        for edit in (
            dict(turn=True),
            dict(turn=0),
            dict(turn=1_000_001),
            dict(scope="private"),
            dict(topic="private"),
            dict(mode=[]),
            dict(user=self.dev.uuid),
            dict(attached=True),
            dict(source=None),
            dict(question="private"),
            dict(answer="private"),
            dict(server_state="answered"),
            dict(trace_id="private"),
            dict(session_id="A" * 32),
            dict(sample_rows=1),
            dict(citation_count=10),
            dict(elapsed_ms=2**31),
            dict(total_rows=-1),
            dict(total_rows=2**53),
            dict(steps=[step("model.trial", 0, 2)]),
            dict(
                steps=[
                    step("ava.analyze", 0, 5) | {"input": "private"},
                    step("answer.local", 5, 1),
                ]
            ),
            dict(steps=[step("ava.analyze", 0, 6), step("answer.local", 5, 2)]),
            dict(steps=[step("ava.analyze", 0, 1), step("answer.local", 6, 3)]),
            dict(steps=[]),
            dict(state="stopped"),
        ):
            with self.subTest(changed=edit.keys()):
                result = self.client.post(self.url, self.event | edit, format="json")
                self.assertEqual(result.status_code, 422)
                self.assertNotIn("private", str(result.data))
        self.assertFalse(TraceAssistantTrace.objects.exists())
        for query in (
            "page=-1",
            "days=60",
            "rating=error",
            "mode=all",
            "page=1&page=2",
            "scope=private",
        ):
            self.assertEqual(self.client.get(f"{self.url}?{query}").status_code, 422)
        self.report()
        self.assertEqual(self.feedback(1).status_code, 422)

    def test_model_first_uses_verified_answer_and_independent_measurements(self):
        with patch(
            "apps.core.views.agentlens_proxy.monotonic_ns",
            side_effect=[0, 17_000_000, 19_000_000],
        ):
            response = self.ask(**self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.event["trace_id"], str(self.trial.call_args))
        self.assertNotIn(self.event["session_id"], str(self.trial.call_args))
        server = self.get(self.detail)
        self.assertRegex(server["version"], r"^ava-v1-[a-f0-9]{8}$")
        self.assertEqual(server["elapsed_ms"], 19)
        self.assertEqual(server["server_state"], "answered")
        self.assertTrue(server["attached"])
        self.assertEqual(server["citation_count"], 1)
        self.assertEqual(server["spans"][0]["origin"], "server")
        self.report(self.model)
        self.report(self.model)
        self.assertEqual(self.get()["total"], 1)
        self.assertEqual(self.get(self.detail)["version"], server["version"])
        root, _, _, request, trial, validation = self.get(self.detail)["spans"]
        self.assertEqual(root["origin"], "browser")
        self.assertEqual(root["duration_ms"], 30)
        for child in (trial, validation):
            self.assertEqual(child["parent_span_id"], request["span_id"])
            self.assertEqual(child["origin"], "server")
        self.assertEqual((trial["offset_ms"], trial["duration_ms"]), (6, 17))
        self.assertEqual((validation["offset_ms"], validation["duration_ms"]), (23, 2))
        self.assertNotIn("private-", str(TraceAssistantTrace.objects.values().get()))

    def test_version_tracks_the_fixed_template_and_excludes_question_and_excerpts(self):
        self.assertEqual(self.ask().status_code, 200)
        first = self.get()["items"][0]["version"]
        self.body.update(
            question="New question", excerpts={"output": "another excerpt"}
        )
        self.assertEqual(self.ask().status_code, 200)
        self.assertEqual(self.get()["items"][0]["version"], first)
        del self.body["excerpts"]
        self.assertEqual(self.ask().status_code, 200)
        self.assertNotEqual(self.get()["items"][0]["version"], first)

    def test_stopped_browser_and_late_server_preserve_both_outcomes(self):
        stopped = self.model | dict(
            state="stopped",
            citation_count=0,
            steps=[*self.model["steps"][:2], step("model.request", 6, 24, "stopped")],
        )
        self.report(stopped)
        self.feedback(False)
        self.assertEqual(self.ask(**self.headers).status_code, 200)
        self.report(stopped)
        self.assertEqual(self.ask(**self.headers).status_code, 200)
        merged = self.get(self.detail)
        self.assertEqual(
            (merged["state"], merged["server_state"]), ("stopped", "answered")
        )
        self.assertEqual(merged["spans"][-1]["state"], "ok")
        self.assertRegex(merged["version"], r"^ava-v1-[a-f0-9]{8}$")
        self.assertIs(merged["helpful"], False)
        self.assertEqual(self.get()["total"], 1)

    def test_unrelated_model_request_cannot_merge_with_another_members_trace(self):
        self.report(self.model)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.ask(**self.headers).status_code, 200)
        project = self.get()
        self.assertEqual(project["total"], 2)
        self.assertIsNone(self.get(self.detail)["server_state"])
        self.assertEqual(len({turn["session_id"] for turn in project["items"]}), 2)

    def test_failed_trial_with_http_200_never_reaches_answer_validation(self):
        self.trial.return_value.json = lambda: {
            "execution": {
                "status": "failed",
                "code": "model_unavailable",
                "msg": "private-model-error",
            },
            "metrics": [self.metric | {"verdict": "failed"}],
        }
        response = self.ask(**self.headers)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("private-", str(response.data))
        trace = self.get(self.detail)
        self.assertEqual(trace["server_state"], "failed")
        self.assertEqual(trace["citation_count"], 0)
        self.assertEqual(
            [(span["name"], span["state"]) for span in trace["spans"]],
            [("assistant.turn", "failed"), ("model.trial", "failed")],
        )
        self.assertNotIn("private-", str(trace))

    def test_missing_or_invalid_headers_and_transport_failures(self):
        self.metric["verdict"] = "bad"
        self.assertEqual(self.ask().status_code, 200)
        trace = self.get()["items"][0]
        self.assertEqual(trace["state"], "insufficient")
        self.assertIsNone(trace["source"])
        self.metric["reason"] = "private-invalid [8]"
        invalid = self.headers | {"HTTP_X_AVA_TOPIC": "private-invalid"}
        self.assertEqual(self.ask(**invalid).status_code, 502)
        trace = self.get()["items"][0]
        self.assertEqual(trace["topic"], "other")
        self.assertNotEqual(trace["trace_id"], self.event["trace_id"])
        self.assertEqual(
            [(span["name"], span["state"]) for span in trace["spans"][1:]],
            [("model.trial", "ok"), ("answer.validate", "failed")],
        )
        self.trial.side_effect = requests.Timeout("private-timeout")
        self.assertEqual(self.ask(**self.headers).status_code, 504)
        timeout = self.get(self.detail)
        self.assertEqual(timeout["state"], "failed")
        self.assertEqual(len(timeout["spans"]), 2)
        self.assertEqual(timeout["spans"][-1]["state"], "timeout")
        self.assertNotIn("private-", str(self.get()))

    def test_unavailable_observation_does_not_change_answer_or_leak_errors(self):
        with patch(
            "apps.core.services.assistant_project._merge",
            side_effect=OperationalError("private-db"),
        ):
            with self.assertLogs(
                "apps.core.views.agentlens_proxy", level="WARNING"
            ) as log:
                result = self.ask()
            self.assertNotIn("private", str(log.output))
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data["data"]["answer"], self.metric["reason"])
        self.assertEqual(self.get()["total"], 0)

    def test_browser_rate_limit_does_not_disable_reads_or_model_observation(self):
        with patch.dict(
            ScopedRateThrottle.THROTTLE_RATES, {"ava_trace_write": "1/min"}
        ):
            self.report()
            self.assertEqual(self.feedback(True).status_code, 429)
            self.assertEqual(self.ask().status_code, 200)
            self.assertEqual(self.get()["total"], 2)

    def test_session_and_csrf_required_for_observation_and_feedback(self):
        browser = APIClient(enforce_csrf_checks=True)
        self.assertEqual(
            browser.post(self.url, self.event, format="json").status_code, 401
        )
        self.reader.set_password("Fixture-password-123!")
        self.reader.save(update_fields=["password"])
        browser.get("/api/v1/auth/csrf")
        login = browser.post(
            "/api/v1/auth/login",
            {"email": self.reader.email, "password": "Fixture-password-123!"},
            format="json",
            HTTP_X_CSRFTOKEN=browser.cookies["csrftoken"].value,
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(
            browser.post(self.url, self.event, format="json").status_code, 403
        )
        self.assertEqual(
            browser.post(
                self.url,
                self.event,
                format="json",
                HTTP_X_CSRFTOKEN=browser.cookies["csrftoken"].value,
            ).status_code,
            200,
        )
        self.assertEqual(
            browser.patch(self.detail, {"helpful": True}, format="json").status_code,
            403,
        )
