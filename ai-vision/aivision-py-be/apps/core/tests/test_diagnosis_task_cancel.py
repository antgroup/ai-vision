"""Only job managers may request cancellation inside the task's actual space."""

from unittest.mock import Mock, patch

from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Space
from apps.core.services.local_session_service import create_session
from apps.core.tests.helpers import create_local_user, create_test_space_member


class TaskCancellationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.manager = create_local_user("cancel-manager")
        self.viewer = create_local_user("cancel-viewer")
        self.space = Space.objects.create(
            name="team", type=2, creator=self.manager, owner=self.manager
        )
        create_test_space_member(space=self.space, user=self.manager, role=2)
        create_test_space_member(space=self.space, user=self.viewer, role=3)
        self.url = f"/api/v1/spaces/{self.space.uuid}/diagnose/tasks/t-1/cancel"
        self.http = self.enterContext(
            patch("apps.core.views.agentlens_proxy.http_requests")
        )
        self.client.force_authenticate(user=self.manager)

    @staticmethod
    def reply(payload, status=200):
        response = Mock(status_code=status, ok=status < 400)
        response.json.return_value = payload
        return response

    def test_accepted_and_stopped_keep_their_http_status_and_payload(self):
        for status in (202, 200):
            task = {
                "uuid": "t-1",
                "job_uuid": "j-1",
                "status": "running" if status == 202 else "canceled",
                "cancel_requested_at": "2026-12-01T10:00:00",
            }
            self.http.get.side_effect = [
                self.reply(task),
                self.reply({"space_uuid": self.space.uuid}),
            ]
            self.http.post.return_value = self.reply(task, status)
            response = self.client.post(self.url, {"space_uuid": "outside"})
            self.assertEqual(response.status_code, status, response.data)
            self.assertEqual(response.data["code"], 0)
            self.assertEqual(response.data["data"], task)
            self.assertTrue(
                self.http.post.call_args.args[0].endswith("/api/v1/task/t-1/cancel")
            )
            self.assertEqual(self.http.post.call_args.kwargs["json"], {})

    def test_no_remote_lookup_for_readers_or_nonmembers(self):
        for user, status in ((self.viewer, 403), (create_local_user("outside"), 404)):
            self.client.force_authenticate(user=user)
            self.assertEqual(self.client.post(self.url).status_code, status)
        self.http.get.assert_not_called()
        self.http.post.assert_not_called()

    def test_foreign_job_cannot_be_canceled(self):
        self.http.get.side_effect = [
            self.reply({"uuid": "t-1", "job_uuid": "j-1"}),
            self.reply({"space_uuid": "outside"}),
        ]
        self.assertEqual(self.client.post(self.url).status_code, 404)
        self.http.post.assert_not_called()

    def test_cookie_session_requires_csrf_before_contacting_agentlens(self):
        browser = APIClient(enforce_csrf_checks=True)
        browser.cookies["aivision_access"] = create_session(self.manager).access_token
        self.assertEqual(browser.post(self.url).status_code, 403)
        self.http.get.assert_not_called()
        self.http.post.assert_not_called()
        self.http.get.side_effect = [
            self.reply({"uuid": "t-1", "job_uuid": "j-1"}),
            self.reply({"space_uuid": self.space.uuid}),
        ]
        self.http.post.return_value = self.reply({"status": "running"}, 202)
        browser.get("/api/v1/auth/csrf")
        response = browser.post(
            self.url, HTTP_X_CSRFTOKEN=browser.cookies["csrftoken"].value
        )
        self.assertEqual(response.status_code, 202)
        self.http.post.assert_called_once()
