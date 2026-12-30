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

    def _usage_turn(
        self,
        *,
        question="How many tokens were recorded in total?",
        rows=None,
        total_rows=None,
        verdict="bad",
        reason="Insufficient evidence.",
    ):
        trace_id = uuid4().hex
        session_id = uuid4().hex
        rows = rows or [
            dict(
                ref=1,
                parent_ref=None,
                name="private-model-call",
                call_type="model",
                status="ok",
                start_ms=0,
                duration_ms=12,
                tokens=15,
                model="private-model",
            )
        ]
        total_rows = len(rows) if total_rows is None else total_rows
        body = {
            "connection_uuid": "private-connection",
            "question": question,
            "scope": "spans",
            "total_rows": total_rows,
            "rows": rows,
            "summary": {
                "error_count": sum(row["status"] == "error" for row in rows),
                "duration_count": sum(row["duration_ms"] is not None for row in rows),
                "status_count": sum(row["status"] != "unknown" for row in rows),
                "tokens_count": sum(row["tokens"] is not None for row in rows),
                "duration_p95_ms": 12,
            },
        }
        headers = {
            "HTTP_X_AVA_TRACE_ID": trace_id,
            "HTTP_X_AVA_SESSION_ID": session_id,
            "HTTP_X_AVA_TURN": "1",
            "HTTP_X_AVA_SOURCE": "signoz",
            "HTTP_X_AVA_TOPIC": "tokens",
        }
        browser_event = dict(
            trace_id=trace_id,
            session_id=session_id,
            turn=1,
            mode="model",
            scope="spans",
            source="signoz",
            topic="tokens",
            state="insufficient" if verdict == "bad" else "answered",
            attached=False,
            total_rows=total_rows,
            sample_rows=len(rows),
            citation_count=0,
            elapsed_ms=30,
            steps=[
                step("ava.analyze", 0, 5),
                step("context.sample", 5, 1),
                step("model.request", 6, 24),
            ],
        )
        self.metric = dict(name="answer_supported", verdict=verdict, reason=reason)
        return trace_id, body, headers, browser_event

    def test_negative_verdict_four_cases_and_arrival_orders(self):
        overlap_rows = [
            dict(
                ref=1,
                parent_ref=None,
                name="private-parent",
                call_type="model",
                status="ok",
                start_ms=0,
                duration_ms=20,
                tokens=15,
                model="private-model",
            ),
            dict(
                ref=2,
                parent_ref=1,
                name="private-child",
                call_type="model",
                status="ok",
                start_ms=5,
                duration_ms=10,
                tokens=10,
                model="private-model",
            ),
        ]
        zero_rows = [
            dict(
                ref=1,
                parent_ref=None,
                name="private-zero-call",
                call_type="model",
                status="ok",
                start_ms=0,
                duration_ms=8,
                tokens=0,
                model="private-model",
            )
        ]
        cases = (
            (
                "15-token-subtotal",
                dict(question="How many tokens were recorded in total?"),
                "verified_answer",
                "available",
                "answered",
                True,
            ),
            (
                "explicit-zero-subtotal",
                dict(
                    question="How many tokens were recorded in total?", rows=zero_rows
                ),
                "verified_answer",
                "available",
                "answered",
                True,
            ),
            (
                "explicit-zero-call",
                dict(
                    question="How many tokens did call [1] report?", rows=zero_rows
                ),
                "verified_answer",
                "available",
                "answered",
                True,
            ),
            (
                "withheld-overlap",
                dict(
                    question="How many tokens were recorded in total?",
                    rows=overlap_rows,
                ),
                "verified_withheld",
                "withheld",
                "insufficient",
                False,
            ),
            (
                "genuinely-unsupported",
                dict(question="Explain why the downstream service timed out"),
                "insufficient",
                "none",
                "insufficient",
                False,
            ),
        )
        for name, kwargs, display_result, expected_summary, expected_state, verified in cases:
            for order in ("server-first", "browser-first"):
                with self.subTest(case=name, order=order):
                    trace_id, body, headers, event = self._usage_turn(**kwargs)
                    event = event | {"display_result": display_result}
                    detail = f"{self.url}/{trace_id}"
                    if order == "server-first":
                        response = self.client.post(
                            self.ask_url, body, format="json", **headers
                        )
                        self.assertEqual(response.status_code, 200)
                        before_browser = self.get(detail)
                        self.assertEqual(before_browser["state"], "insufficient")
                        self.assertEqual(before_browser["server_state"], "insufficient")
                        self.assertEqual(
                            before_browser["server_summary"], expected_summary
                        )
                        self.assertIsNone(before_browser["display_result"])
                        self.assertFalse(before_browser["verified_answer"])
                        self.report(event)
                    else:
                        self.report(event)
                        before_server = self.get(detail)
                        # Browser-first stays pending until server corroborates.
                        self.assertEqual(before_server["state"], "insufficient")
                        self.assertIsNone(before_server["server_state"])
                        self.assertIsNone(before_server["server_summary"])
                        self.assertEqual(
                            before_server["display_result"], display_result
                        )
                        self.assertFalse(before_server["verified_answer"])
                        response = self.client.post(
                            self.ask_url, body, format="json", **headers
                        )
                        self.assertEqual(response.status_code, 200)

                    merged = self.get(detail)
                    self.assertEqual(merged["state"], expected_state)
                    self.assertEqual(merged["server_state"], "insufficient")
                    self.assertEqual(merged["server_summary"], expected_summary)
                    self.assertEqual(merged["display_result"], display_result)
                    self.assertIs(merged["verified_answer"], verified)
                    # Byte-for-byte duplicate browser retry remains idempotent and preserves feedback.
                    self.assertEqual(
                        self.client.patch(
                            detail, {"helpful": True}, format="json"
                        ).status_code,
                        200,
                    )
                    self.report(event)
                    retried = self.get(detail)
                    self.assertEqual(retried["state"], expected_state)
                    self.assertIs(retried["verified_answer"], verified)
                    self.assertIs(retried["helpful"], True)
                    self.assertNotIn(
                        "private-",
                        str(
                            TraceAssistantTrace.objects.filter(trace_id=trace_id)
                            .values()
                            .get()
                        ),
                    )
                    self.assertNotIn("Insufficient evidence", str(merged))

    def test_withheld_and_unavailable_are_never_counted_as_answered(self):
        overlap_rows = [
            dict(
                ref=1,
                parent_ref=None,
                name="parent",
                call_type="model",
                status="ok",
                start_ms=0,
                duration_ms=20,
                tokens=15,
                model="m",
            ),
            dict(
                ref=2,
                parent_ref=1,
                name="child",
                call_type="model",
                status="ok",
                start_ms=5,
                duration_ms=10,
                tokens=10,
                model="m",
            ),
        ]
        # Even if the model returns supported=True, a withheld overlap display stays insufficient.
        t_withheld, body, headers, event = self._usage_turn(
            rows=overlap_rows, verdict="good", reason="Looks fine [1]."
        )
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        self.report(
            event | {"state": "insufficient", "display_result": "verified_withheld"}
        )
        withheld = self.get(f"{self.url}/{t_withheld}")
        self.assertEqual(withheld["state"], "insufficient")
        self.assertEqual(withheld["server_state"], "answered")
        self.assertEqual(withheld["server_summary"], "withheld")
        self.assertEqual(withheld["display_result"], "verified_withheld")
        self.assertFalse(withheld["verified_answer"])

        # Unavailable (unreported model usage) is also kept out of answered.
        unreported_rows = [
            dict(
                ref=1,
                parent_ref=None,
                name="model-no-usage",
                call_type="model",
                status="ok",
                start_ms=0,
                duration_ms=8,
                tokens=None,
                model="m",
            )
        ]
        t_unavail, body, headers, event = self._usage_turn(rows=unreported_rows)
        self.report(event | {"display_result": "verified_unavailable"})
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        unavail = self.get(f"{self.url}/{t_unavail}")
        self.assertEqual(unavail["state"], "insufficient")
        self.assertEqual(unavail["server_state"], "insufficient")
        self.assertEqual(unavail["server_summary"], "unavailable")
        self.assertEqual(unavail["display_result"], "verified_unavailable")
        self.assertFalse(unavail["verified_answer"])

        # Server-only withheld (model returned good, browser never confirmed) preserves
        # server_state without guessing what appeared in the browser, and is never
        # counted as a verified answer or confirmed withheld display.
        t_server_withheld, body, headers, _ = self._usage_turn(
            rows=overlap_rows, verdict="good", reason="25 [1]."
        )
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        server_withheld = self.get(f"{self.url}/{t_server_withheld}")
        self.assertEqual(server_withheld["state"], "answered")
        self.assertEqual(server_withheld["server_state"], "answered")
        self.assertEqual(server_withheld["server_summary"], "withheld")
        self.assertIsNone(server_withheld["display_result"])
        self.assertFalse(server_withheld["verified_answer"])

        # Explicit plain-prose browser confirmation (display_result="answered") alongside
        # a withheld server summary is not contradicted back to insufficient, and stays
        # uncounted in verified_answers and withheld.
        t_plain_fallback, body, headers, event = self._usage_turn(
            rows=overlap_rows, verdict="good", reason="25 [1]."
        )
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        self.report(event | {"state": "answered", "display_result": "answered"})
        plain_fallback = self.get(f"{self.url}/{t_plain_fallback}")
        self.assertEqual(plain_fallback["state"], "answered")
        self.assertEqual(plain_fallback["server_state"], "answered")
        self.assertEqual(plain_fallback["server_summary"], "withheld")
        self.assertEqual(plain_fallback["display_result"], "answered")
        self.assertFalse(plain_fallback["verified_answer"])

        project = self.get()
        self.assertEqual(project["summary"]["answered"], 2)
        self.assertEqual(project["summary"]["insufficient"], 2)
        self.assertEqual(project["verdicts"]["verified_answers"], 0)
        self.assertEqual(project["verdicts"]["withheld"], 1)
        self.assertEqual(project["verdicts"]["unavailable"], 1)

    def test_missing_conflicting_legacy_and_terminal_states_never_promote(self):
        # 1. Server-only (missing browser confirmation, e.g. dropped/429 browser report).
        t_server_only, body, headers, _ = self._usage_turn()
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        server_only = self.get(f"{self.url}/{t_server_only}")
        self.assertEqual(server_only["state"], "insufficient")
        self.assertEqual(server_only["server_state"], "insufficient")
        self.assertEqual(server_only["server_summary"], "available")
        self.assertIsNone(server_only["display_result"])
        self.assertFalse(server_only["verified_answer"])

        # 2. Browser-only claiming verified_answer even with state="answered" stays pending.
        t_browser_only, _, _, event = self._usage_turn()
        pending_claim = event | {"state": "answered", "display_result": "verified_answer"}
        self.report(pending_claim)
        browser_only = self.get(f"{self.url}/{t_browser_only}")
        self.assertEqual(browser_only["state"], "insufficient")
        self.assertIsNone(browser_only["server_state"])
        self.assertIsNone(browser_only["server_summary"])
        self.assertEqual(browser_only["display_result"], "verified_answer")
        self.assertFalse(browser_only["verified_answer"])
        # Byte-for-byte duplicate retry while still pending stays idempotent and preserves feedback.
        self.assertEqual(
            self.client.patch(
                f"{self.url}/{t_browser_only}", {"helpful": True}, format="json"
            ).status_code,
            200,
        )
        self.report(pending_claim)
        browser_only_retried = self.get(f"{self.url}/{t_browser_only}")
        self.assertEqual(browser_only_retried["state"], "insufficient")
        self.assertIs(browser_only_retried["helpful"], True)
        self.assertFalse(browser_only_retried["verified_answer"])
        # Conflicting retry on same trace_id with different display_result returns 409.
        self.assertEqual(
            self.client.post(
                self.url,
                event | {"state": "insufficient", "display_result": "insufficient"},
                format="json",
            ).status_code,
            409,
        )

        # 3. Conflicting evidence: browser claims verified_answer, server had no token_summary.
        t_conflict, body, headers, event = self._usage_turn(
            question="Explain the failure"
        )
        self.report(event | {"state": "answered", "display_result": "verified_answer"})
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        conflict = self.get(f"{self.url}/{t_conflict}")
        self.assertEqual(conflict["state"], "insufficient")
        self.assertEqual(conflict["server_state"], "insufficient")
        self.assertEqual(conflict["server_summary"], "none")
        self.assertEqual(conflict["display_result"], "verified_answer")
        self.assertFalse(conflict["verified_answer"])

        # 3b. Conflicting evidence even when model verdict is good (server_summary="none"):
        # never promoted to answered in either arrival order.
        for order in ("server_first", "browser_first"):
            t_conflict_good, body, headers, event = self._usage_turn(
                question="Explain the failure",
                verdict="good",
                reason="The failure happened on [1].",
            )
            claim = event | {"state": "answered", "display_result": "verified_answer"}
            if order == "server_first":
                self.assertEqual(
                    self.client.post(
                        self.ask_url, body, format="json", **headers
                    ).status_code,
                    200,
                )
                self.report(claim)
            else:
                self.report(claim)
                self.assertEqual(
                    self.client.post(
                        self.ask_url, body, format="json", **headers
                    ).status_code,
                    200,
                )
            conflict_good = self.get(f"{self.url}/{t_conflict_good}")
            self.assertEqual(conflict_good["state"], "insufficient", msg=order)
            self.assertEqual(conflict_good["server_state"], "answered", msg=order)
            self.assertEqual(conflict_good["server_summary"], "none", msg=order)
            self.assertEqual(
                conflict_good["display_result"], "verified_answer", msg=order
            )
            self.assertFalse(conflict_good["verified_answer"], msg=order)

        # 4. Conflicting evidence with server failure (502): never promoted.
        t_server_fail, body, headers, event = self._usage_turn()
        self.report(event | {"state": "insufficient", "display_result": "verified_answer"})
        self.trial.return_value.status_code = 502
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            502,
        )
        self.trial.return_value.status_code = 200
        server_fail = self.get(f"{self.url}/{t_server_fail}")
        self.assertEqual(server_fail["state"], "failed")
        self.assertEqual(server_fail["server_state"], "failed")
        self.assertIsNone(server_fail["server_summary"])
        self.assertFalse(server_fail["verified_answer"])

        # 5. Older browser client omitting display_result stays unconfirmed without guessing.
        t_old_client, body, headers, event = self._usage_turn()
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        self.report(event)  # No display_result key.
        old_client = self.get(f"{self.url}/{t_old_client}")
        self.assertEqual(old_client["state"], "insufficient")
        self.assertEqual(old_client["server_summary"], "available")
        self.assertIsNone(old_client["display_result"])
        self.assertFalse(old_client["verified_answer"])

        # 6. Pre-migration legacy row (server_summary=None, display_result=None) stays intact.
        legacy = TraceAssistantTrace.objects.create(
            space=self.space,
            user=self.dev,
            trace_id=uuid4().hex,
            session_id=uuid4().hex,
            turn=1,
            mode="model",
            scope="spans",
            source="signoz",
            topic="tokens",
            state="insufficient",
            server_state="insufficient",
            server_summary=None,
            display_result=None,
            total_rows=3,
            sample_rows=3,
            citation_count=0,
            elapsed_ms=20,
            attached=False,
            browser_steps=[
                step("ava.analyze", 0, 5),
                step("context.sample", 5, 1),
                step("model.request", 6, 14),
            ],
            server_steps=[step("model.trial", 0, 12), step("answer.validate", 12, 2)],
        )
        legacy_item = self.get(f"{self.url}/{legacy.trace_id}")
        self.assertEqual(legacy_item["state"], "insufficient")
        self.assertIsNone(legacy_item["server_summary"])
        self.assertIsNone(legacy_item["display_result"])
        self.assertFalse(legacy_item["verified_answer"])

        # 7. Browser stopped/failed + late server available preserves stopped/failed.
        t_stopped, body, headers, event = self._usage_turn()
        stopped_event = event | dict(
            state="stopped",
            display_result="stopped",
            steps=[*event["steps"][:2], step("model.request", 6, 24, "stopped")],
        )
        self.report(stopped_event)
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        stopped_item = self.get(f"{self.url}/{t_stopped}")
        self.assertEqual(stopped_item["state"], "stopped")
        self.assertEqual(stopped_item["server_state"], "insufficient")
        self.assertEqual(stopped_item["server_summary"], "available")
        self.assertEqual(stopped_item["display_result"], "stopped")
        self.assertFalse(stopped_item["verified_answer"])

        t_failed, body, headers, event = self._usage_turn()
        failed_event = event | dict(
            state="failed",
            display_result="failed",
            steps=[*event["steps"][:2], step("model.request", 6, 24, "failed")],
        )
        self.report(failed_event)
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        failed_item = self.get(f"{self.url}/{t_failed}")
        self.assertEqual(failed_item["state"], "failed")
        self.assertEqual(failed_item["server_state"], "insufficient")
        self.assertEqual(failed_item["server_summary"], "available")
        self.assertEqual(failed_item["display_result"], "failed")
        self.assertFalse(failed_item["verified_answer"])

        project = self.get()
        self.assertEqual(project["summary"]["answered"], 0)
        self.assertEqual(project["verdicts"]["verified_answers"], 0)

    def test_outcome_and_model_verdict_filters_and_display_result_validation(self):
        # 1. Verified 15-token answer with negative verdict (state=answered, verdict=insufficient).
        t_verified, body, headers, event = self._usage_turn()
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        self.report(event | {"display_result": "verified_answer"})

        # 2. Genuinely unsupported turn (state=insufficient, verdict=insufficient).
        t_unsupported, body, headers, event = self._usage_turn(
            question="Why did the request fail?"
        )
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        self.report(event | {"display_result": "insufficient"})

        # 3. Supported model answer (state=answered, verdict=answered).
        t_supported, body, headers, event = self._usage_turn(
            question="Which call was slowest?",
            verdict="good",
            reason="Call [1] was slowest.",
        )
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        self.report(event | {"display_result": "answered"})

        # 4. Local answered turn (state=answered, server_state=None).
        self.report(self.event | {"display_result": "answered"})

        all_items = self.get()
        self.assertEqual(all_items["total"], 4)
        self.assertEqual(all_items["summary"]["answered"], 3)
        self.assertEqual(all_items["summary"]["insufficient"], 1)
        self.assertEqual(
            all_items["verdicts"],
            dict(
                answered=1,
                insufficient=2,
                failed=0,
                verified_answers=1,
                verified_with_negative_verdict=1,
                withheld=0,
                unavailable=0,
            ),
        )

        # Separate outcome vs model-verdict filters and combined query.
        only_neg_verdict = self.get(verdict="insufficient")
        self.assertEqual(
            {item["trace_id"] for item in only_neg_verdict["items"]},
            {t_verified, t_unsupported},
        )
        self.assertEqual(only_neg_verdict["verdicts"]["verified_with_negative_verdict"], 1)

        verified_override = self.get(state="answered", verdict="insufficient")
        self.assertEqual(
            [item["trace_id"] for item in verified_override["items"]], [t_verified]
        )
        self.assertEqual(verified_override["summary"]["answered"], 1)
        self.assertEqual(verified_override["verdicts"]["insufficient"], 1)

        only_unanswered_neg = self.get(state="insufficient", verdict="insufficient")
        self.assertEqual(
            [item["trace_id"] for item in only_unanswered_neg["items"]],
            [t_unsupported],
        )

        only_pos_verdict = self.get(verdict="answered")
        self.assertEqual(
            [item["trace_id"] for item in only_pos_verdict["items"]], [t_supported]
        )

        # Invalid verdict filters return 422.
        for query in (
            "verdict=stopped",
            "verdict=private",
            "verdict=answered&verdict=insufficient",
        ):
            self.assertEqual(self.client.get(f"{self.url}?{query}").status_code, 422)

        # Invalid or forged display_result payloads return 422.
        _, _, _, base_model_event = self._usage_turn()
        for bad_event in (
            self.event | {"display_result": "verified_answer"},  # local mode
            self.event | {"display_result": None},
            self.event | {"display_result": "private-text"},
            self.event | {"display_result": "insufficient"},  # mismatches state=answered
            self.model | {"display_result": "verified_answer"},  # attached=True
            base_model_event | {"scope": "traces", "display_result": "verified_answer"},
            base_model_event | {"state": "answered", "display_result": "verified_withheld"},
            base_model_event
            | {
                "state": "failed",
                "display_result": "verified_answer",
                "steps": [
                    *base_model_event["steps"][:2],
                    step("model.request", 6, 24, "failed"),
                ],
            },
        ):
            with self.subTest(bad_display=bad_event.get("display_result")):
                res = self.client.post(self.url, bad_event, format="json")
                self.assertEqual(res.status_code, 422)
                self.assertNotIn("private", str(res.data))

    def test_one_time_display_confirmation_after_initial_browser_event(self):
        # 1. Without a model call yet: initial report omitting display_result (200),
        # then matching one-time confirmation with verified_answer (200, stays pending),
        # then idempotent duplicate (200), then conflicting update (409), then server corroborates.
        t_pending, body, headers, event = self._usage_turn()
        detail = f"{self.url}/{t_pending}"
        self.report(event)  # display_result omitted
        initial = self.get(detail)
        self.assertEqual(initial["state"], "insufficient")
        self.assertIsNone(initial["display_result"])
        self.assertFalse(initial["verified_answer"])
        self.assertEqual(
            self.client.patch(detail, {"helpful": True}, format="json").status_code,
            200,
        )

        confirmed = event | {"display_result": "verified_answer"}
        self.report(confirmed)  # one-time None -> verified_answer succeeds (200)
        after_confirm = self.get(detail)
        self.assertEqual(after_confirm["state"], "insufficient")
        self.assertEqual(after_confirm["display_result"], "verified_answer")
        self.assertFalse(after_confirm["verified_answer"])
        self.assertIs(after_confirm["helpful"], True)

        # Duplicate retry with same display_result stays idempotent (200).
        self.report(confirmed)
        # Conflicting updates (different display_result or omitted display_result) return 409.
        self.assertEqual(
            self.client.post(
                self.url,
                event | {"display_result": "insufficient"},
                format="json",
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.post(self.url, event, format="json").status_code,
            409,
        )

        # Server arrives later with available summary and promotes the confirmed turn.
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        promoted = self.get(detail)
        self.assertEqual(promoted["state"], "answered")
        self.assertEqual(promoted["server_state"], "insufficient")
        self.assertEqual(promoted["server_summary"], "available")
        self.assertEqual(promoted["display_result"], "verified_answer")
        self.assertTrue(promoted["verified_answer"])
        self.assertIs(promoted["helpful"], True)

        # 2. Server arrived first: initial browser event without display_result stays unpromoted,
        # then matching one-time confirmation promotes immediately.
        t_srv_first, body, headers, event = self._usage_turn()
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        self.report(event)
        before_confirm = self.get(f"{self.url}/{t_srv_first}")
        self.assertEqual(before_confirm["state"], "insufficient")
        self.assertIsNone(before_confirm["display_result"])
        self.assertFalse(before_confirm["verified_answer"])
        self.report(event | {"display_result": "verified_answer"})
        after_srv_confirm = self.get(f"{self.url}/{t_srv_first}")
        self.assertEqual(after_srv_confirm["state"], "answered")
        self.assertEqual(after_srv_confirm["display_result"], "verified_answer")
        self.assertTrue(after_srv_confirm["verified_answer"])

        # 3. Terminal stopped state is preserved and rejects non-matching confirmation.
        t_stopped, _, _, event = self._usage_turn()
        stopped_event = event | dict(
            state="stopped",
            steps=[*event["steps"][:2], step("model.request", 6, 24, "stopped")],
        )
        self.report(stopped_event)
        self.assertEqual(
            self.client.post(
                self.url,
                event | {"state": "answered", "display_result": "verified_answer"},
                format="json",
            ).status_code,
            409,
        )
        stopped_item = self.get(f"{self.url}/{t_stopped}")
        self.assertEqual(stopped_item["state"], "stopped")
        self.assertIsNone(stopped_item["display_result"])
        self.report(stopped_event | {"display_result": "stopped"})
        self.assertEqual(self.get(f"{self.url}/{t_stopped}")["display_result"], "stopped")

        # 4. Server-failed trace rejects late non-failed display confirmation.
        t_srv_fail, body, headers, event = self._usage_turn()
        self.trial.return_value.status_code = 502
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            502,
        )
        self.trial.return_value.status_code = 200
        self.report(event)
        self.assertEqual(
            self.client.post(
                self.url,
                event | {"display_result": "verified_answer"},
                format="json",
            ).status_code,
            409,
        )
        srv_fail = self.get(f"{self.url}/{t_srv_fail}")
        self.assertEqual(srv_fail["state"], "failed")
        self.assertIsNone(srv_fail["display_result"])

        # 5. Mismatched browser_steps are rejected with 409.
        t_steps, _, _, event = self._usage_turn()
        self.report(event)
        self.assertEqual(
            self.client.post(
                self.url,
                event
                | {
                    "display_result": "verified_answer",
                    "elapsed_ms": 105,
                    "steps": [
                        *event["steps"][:2],
                        step("model.request", 6, 99),
                    ],
                },
                format="json",
            ).status_code,
            409,
        )

        # 6. Non-terminal state flips without matching verified corroboration return 409:
        # 6a. Browser-only model turn (insufficient -> answered prose).
        t_flip_model, _, _, event = self._usage_turn()
        self.report(event)
        self.assertEqual(
            self.client.post(
                self.url,
                event | {"state": "answered", "display_result": "answered"},
                format="json",
            ).status_code,
            409,
        )
        flip_model = self.get(f"{self.url}/{t_flip_model}")
        self.assertEqual(flip_model["state"], "insufficient")
        self.assertIsNone(flip_model["display_result"])

        # 6b. Local turn (answered -> insufficient).
        local_event = self.event | {"trace_id": uuid4().hex}
        self.report(local_event)
        self.assertEqual(
            self.client.post(
                self.url,
                local_event | {"state": "insufficient", "display_result": "insufficient"},
                format="json",
            ).status_code,
            409,
        )
        flip_local = self.get(f"{self.url}/{local_event['trace_id']}")
        self.assertEqual(flip_local["state"], "answered")
        self.assertIsNone(flip_local["display_result"])

        # 6c. Server-first normal answer (server_state="answered", server_summary="none")
        # rejects a conflicting plain-prose insufficient confirmation.
        t_flip_srv, body, headers, event = self._usage_turn(
            question="Explain why the call succeeded",
            verdict="good",
            reason="Call [1] completed cleanly.",
        )
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        self.report(event | {"state": "answered"})
        self.assertEqual(
            self.client.post(
                self.url,
                event | {"state": "insufficient", "display_result": "insufficient"},
                format="json",
            ).status_code,
            409,
        )
        flip_srv = self.get(f"{self.url}/{t_flip_srv}")
        self.assertEqual(flip_srv["state"], "answered")
        self.assertIsNone(flip_srv["display_result"])

        # 6d. Conflicting verified_withheld follow-up against server_summary="available"
        # returns 409 and preserves answered state regardless of arrival order.
        for order in ("server_before_followup", "server_after_both"):
            t_mismatch, body, headers, event = self._usage_turn(
                verdict="good", reason="15 tokens [1]."
            )
            initial_browser = event | {"state": "answered"}
            conflicting_followup = event | {
                "state": "insufficient",
                "display_result": "verified_withheld",
            }
            if order == "server_before_followup":
                self.assertEqual(
                    self.client.post(
                        self.ask_url, body, format="json", **headers
                    ).status_code,
                    200,
                )
                self.report(initial_browser)
                self.assertEqual(
                    self.client.post(
                        self.url, conflicting_followup, format="json"
                    ).status_code,
                    409,
                )
            else:
                self.report(initial_browser)
                self.assertEqual(
                    self.client.post(
                        self.url, conflicting_followup, format="json"
                    ).status_code,
                    409,
                )
                self.assertEqual(
                    self.client.post(
                        self.ask_url, body, format="json", **headers
                    ).status_code,
                    200,
                )
            mismatch_item = self.get(f"{self.url}/{t_mismatch}")
            self.assertEqual(mismatch_item["state"], "answered", msg=order)
            self.assertIsNone(mismatch_item["display_result"], msg=order)
            self.assertFalse(mismatch_item["verified_answer"], msg=order)

        # 6e. Matching verified_withheld follow-up when server_summary="withheld" succeeds (200).
        overlap_rows = [
            dict(
                ref=1,
                parent_ref=None,
                name="parent",
                call_type="model",
                status="ok",
                start_ms=0,
                duration_ms=20,
                tokens=15,
                model="m",
            ),
            dict(
                ref=2,
                parent_ref=1,
                name="child",
                call_type="model",
                status="ok",
                start_ms=5,
                duration_ms=10,
                tokens=10,
                model="m",
            ),
        ]
        t_match_withheld, body, headers, event = self._usage_turn(
            rows=overlap_rows, verdict="good", reason="25 [1]."
        )
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        self.report(event | {"state": "answered"})
        self.report(
            event | {"state": "insufficient", "display_result": "verified_withheld"}
        )
        matched_withheld = self.get(f"{self.url}/{t_match_withheld}")
        self.assertEqual(matched_withheld["state"], "insufficient")
        self.assertEqual(matched_withheld["display_result"], "verified_withheld")
        self.assertFalse(matched_withheld["verified_answer"])

        # 6f. Same-state conflicting follow-up against server_summary="available" returns 409
        # and leaves the empty display_result slot open for a subsequent matching confirmation.
        t_slot, body, headers, event = self._usage_turn()
        self.assertEqual(
            self.client.post(self.ask_url, body, format="json", **headers).status_code,
            200,
        )
        self.report(event)  # state="insufficient", display_result omitted -> 200
        self.assertEqual(
            self.client.post(
                self.url,
                event | {"display_result": "verified_withheld"},
                format="json",
            ).status_code,
            409,
        )
        still_open = self.get(f"{self.url}/{t_slot}")
        self.assertEqual(still_open["state"], "insufficient")
        self.assertIsNone(still_open["display_result"])
        self.assertFalse(still_open["verified_answer"])
        # Matching retry now fills the open slot and promotes to verified_answer=True.
        self.report(event | {"display_result": "verified_answer"})
        confirmed_slot = self.get(f"{self.url}/{t_slot}")
        self.assertEqual(confirmed_slot["state"], "answered")
        self.assertEqual(confirmed_slot["display_result"], "verified_answer")
        self.assertTrue(confirmed_slot["verified_answer"])

        # 6g. Pre-0064 legacy model row (server_summary=None, display_result=None)
        # rejects a conflicting plain-prose state flip with 409 instead of matching None == None.
        t_legacy_flip, _, _, event = self._usage_turn()
        legacy_row = TraceAssistantTrace.objects.create(
            space=self.space,
            user=self.dev,
            trace_id=t_legacy_flip,
            session_id=event["session_id"],
            turn=event["turn"],
            mode="model",
            scope="spans",
            source="signoz",
            topic=event["topic"],
            state="insufficient",
            server_state="insufficient",
            server_summary=None,
            display_result=None,
            total_rows=event["total_rows"],
            sample_rows=event["sample_rows"],
            citation_count=0,
            elapsed_ms=event["elapsed_ms"],
            attached=False,
            browser_steps=event["steps"],
            server_steps=[step("model.trial", 0, 12), step("answer.validate", 12, 2)],
        )
        # Match hashed session_id used by _merge.
        from ..services.assistant_project import _session

        class _Ctx:
            space = self.space
            user = self.dev

        legacy_row.session_id = _session(_Ctx(), event["session_id"])
        legacy_row.save(update_fields=["session_id"])
        self.assertEqual(
            self.client.post(
                self.url,
                event | {"state": "answered", "display_result": "answered"},
                format="json",
            ).status_code,
            409,
        )
        legacy_after = self.get(f"{self.url}/{t_legacy_flip}")
        self.assertEqual(legacy_after["state"], "insufficient")
        self.assertIsNone(legacy_after["display_result"])
