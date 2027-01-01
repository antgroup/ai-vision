"""Permission, scope isolation, input validation, audit, and state tests for task cancel proxy (#673)."""

from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from apps.core.models import Space
from apps.core.tests.helpers import create_local_user, create_test_space_member
from apps.core.views.agentlens_proxy import DiagnoseTaskCancelView
from apps.core.views.common import success_response


class TaskCancelProxyTests(TestCase):
    def setUp(self):
        self.admin = create_local_user("cancel_admin")
        self.member = create_local_user("cancel_member")
        self.outsider = create_local_user("cancel_outsider")
        self.space = Space.objects.create(
            name="Team Cancel Space", type=2, creator=self.admin
        )
        self.other_space = Space.objects.create(
            name="Other Team Space", type=2, creator=self.admin
        )
        create_test_space_member(space=self.space, user=self.admin, role=1)
        create_test_space_member(space=self.space, user=self.member, role=3)
        create_test_space_member(space=self.other_space, user=self.admin, role=1)
        self.url = f"/api/v1/spaces/{self.space.uuid}/diagnose/tasks/t-run-1/cancel"

    @patch("apps.core.views.agentlens_proxy._audit_log")
    @patch("apps.core.views.agentlens_proxy._forward_post")
    @patch("apps.core.views.agentlens_proxy._get_scoped_remote_task")
    def test_authorized_admin_can_cancel_running_task_and_receives_canceling_state(
        self, scoped_task, forward_post, audit_log
    ):
        scoped_task.return_value = ({"uuid": "t-run-1", "status": "running"}, None)
        forward_post.return_value = success_response(
            {
                "uuid": "t-run-1",
                "job_uuid": "j-1",
                "status": "canceling",
                "cancel_requested_at": "2027-01-01T02:00:00+08:00",
                "finished_at": None,
            }
        )
        client = APIClient()
        client.force_authenticate(user=self.admin)
        resp = client.post(self.url, {}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["data"]["status"], "canceling")
        self.assertIsNotNone(resp.data["data"]["cancel_requested_at"])
        self.assertIsNone(resp.data["data"]["finished_at"])
        forward_post.assert_called_once_with("/api/v1/task/t-run-1/cancel")
        audit_log.assert_called_once()
        self.assertEqual(audit_log.call_args.kwargs["space_id"], str(self.space.uuid))
        self.assertEqual(audit_log.call_args.kwargs["action"], "task.cancel")
        self.assertEqual(audit_log.call_args.kwargs["target"], "task/t-run-1")

    @patch("apps.core.views.agentlens_proxy._audit_log")
    @patch("apps.core.views.agentlens_proxy._forward_post")
    @patch("apps.core.views.agentlens_proxy._get_scoped_remote_task")
    def test_read_only_member_and_outsider_rejected_before_remote_cancel(
        self, scoped_task, forward_post, audit_log
    ):
        # Read-only team member (role=3) lacks diagnosis.job.manage.
        member_client = APIClient()
        member_client.force_authenticate(user=self.member)
        resp = member_client.post(self.url, {}, format="json")
        self.assertEqual(resp.status_code, 403, resp.data)

        # Outsider not in Space (hidden as 404 SPACE_NOT_FOUND).
        outsider_client = APIClient()
        outsider_client.force_authenticate(user=self.outsider)
        resp_out = outsider_client.post(self.url, {}, format="json")
        self.assertIn(resp_out.status_code, (403, 404), resp_out.data)

        # Unauthenticated caller.
        anon_client = APIClient()
        resp_anon = anon_client.post(self.url, {}, format="json")
        self.assertIn(resp_anon.status_code, (401, 403), resp_anon.data)

        scoped_task.assert_not_called()
        forward_post.assert_not_called()
        audit_log.assert_not_called()

    @patch("apps.core.views.agentlens_proxy._audit_log")
    @patch("apps.core.views.agentlens_proxy._forward_post")
    @patch("apps.core.views.agentlens_proxy._forward_get")
    def test_cross_space_task_cancel_is_rejected_before_remote_cancel(
        self, forward_get, forward_post, audit_log
    ):
        def fake_get(path, *_args, **_kwargs):
            if path == "/api/v1/task/t-foreign":
                return success_response({"uuid": "t-foreign", "job_uuid": "j-foreign"})
            if path == "/api/v1/job/j-foreign":
                return success_response(
                    {"uuid": "j-foreign", "space_uuid": str(self.other_space.uuid)}
                )
            raise AssertionError(f"unexpected GET {path}")

        forward_get.side_effect = fake_get
        client = APIClient()
        client.force_authenticate(user=self.admin)
        resp = client.post(
            f"/api/v1/spaces/{self.space.uuid}/diagnose/tasks/t-foreign/cancel",
            {},
            format="json",
        )
        self.assertIn(resp.status_code, (403, 404), resp.data)
        forward_post.assert_not_called()
        audit_log.assert_not_called()

    @patch("apps.core.views.agentlens_proxy._audit_log")
    @patch("apps.core.views.agentlens_proxy._forward_post")
    @patch("apps.core.views.agentlens_proxy._forward_get")
    def test_invalid_task_uuid_path_injection_rejected_with_400(
        self, forward_get, forward_post, audit_log
    ):
        factory = APIRequestFactory()
        view = DiagnoseTaskCancelView.as_view()
        for bad_uuid in ("..", "t-valid#", "t-valid?foo=1", "../admin", "a" * 65):
            request = factory.post(
                f"/api/v1/spaces/{self.space.uuid}/diagnose/tasks/invalid/cancel",
                {},
                format="json",
            )
            force_authenticate(request, user=self.admin)
            resp = view(request, space_id=str(self.space.uuid), task_uuid=bad_uuid)
            self.assertEqual(resp.status_code, 400, f"expected 400 for {bad_uuid!r}, got {resp.data}")

        # Also verify URL-encoded path/fragment/query injection via full URL routing.
        client = APIClient()
        client.force_authenticate(user=self.admin)
        for encoded in ("%2e%2e", "t-valid%23", "t-valid%3Ffoo=1"):
            resp = client.post(
                f"/api/v1/spaces/{self.space.uuid}/diagnose/tasks/{encoded}/cancel",
                {},
                format="json",
            )
            self.assertEqual(resp.status_code, 400, f"expected 400 for {encoded!r}, got {resp.data}")

        forward_get.assert_not_called()
        forward_post.assert_not_called()
        audit_log.assert_not_called()
