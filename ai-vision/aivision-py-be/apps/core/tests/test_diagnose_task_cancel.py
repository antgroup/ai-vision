"""Team-space Task cancellation proxy: permission, scope, status and audit."""

from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.response import Response
from rest_framework.test import APIClient

from apps.core.models import Space, SpaceMember, User


def _agentlens(status, body):
    return SimpleNamespace(
        status_code=status, ok=status < 400, json=lambda: body, text=""
    )


class DiagnoseTaskCancelTests(TestCase):
    def setUp(self):
        self.manager = self._user("manager@example.com")
        self.viewer = self._user("viewer@example.com")
        self.space = Space.objects.create(
            name="Team", type=2, scope=1, creator=self.manager, status=1
        )
        self.other_space = Space.objects.create(
            name="Other", type=2, scope=1, creator=self.manager, status=1
        )
        SpaceMember.objects.create(space=self.space, user=self.manager, role=2)
        SpaceMember.objects.create(space=self.space, user=self.viewer, role=3)
        SpaceMember.objects.create(space=self.other_space, user=self.manager, role=2)
        self.client = APIClient()
        self.url = f"/api/v1/spaces/{self.space.uuid}/diagnose/tasks/t-1/cancel"

    @staticmethod
    def _user(email):
        return User.objects.create(
            name=email.split("@", 1)[0],
            email=email,
            normalized_email=email,
            status=1,
        )

    def _scope(self, space_uuid):
        def forward_get(path, *_args, **_kwargs):
            if path == "/api/v1/task/t-1":
                return Response({"code": 0, "data": {"uuid": "t-1", "job_uuid": "j-1"}})
            if path == "/api/v1/job/j-1":
                return Response({"code": 0, "data": {"space_uuid": space_uuid}})
            raise AssertionError(path)

        return forward_get

    @patch("apps.core.views.agentlens_proxy.http_requests.post")
    @patch("apps.core.views.agentlens_proxy._forward_get")
    def test_cancel_viewer_forbidden(self, get, post):
        self.client.force_authenticate(user=self.viewer)
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 403, response.data)
        get.assert_not_called()
        post.assert_not_called()

    @patch("apps.core.views.agentlens_proxy.http_requests.post")
    def test_personal_space_cannot_cancel(self, post):
        self.space.type = 1
        self.space.save(update_fields=["type"])
        self.client.force_authenticate(user=self.manager)
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 403, response.data)
        post.assert_not_called()

    @patch("apps.core.views.agentlens_proxy.http_requests.post")
    @patch("apps.core.views.diagnosis_quick_run.service.receipt_context")
    @patch("apps.core.views.diagnosis_quick_run.DiagnosisQuickRunRequest.objects")
    def test_manager_cannot_cancel_quick_run(self, receipts, context, post):
        receipt = SimpleNamespace(job_uuid="j-1", task_uuid="t-1")
        receipts.select_related.return_value.filter.return_value.first.return_value = receipt
        context.return_value = (None, {})
        self.client.force_authenticate(user=self.manager)
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 403, response.data)
        post.assert_not_called()

    @patch("apps.core.views.agentlens_proxy.http_requests.post")
    def test_cancel_unauthenticated_401(self, post):
        response = self.client.post(self.url, {}, format="json")
        self.assertIn(response.status_code, (401, 403))
        post.assert_not_called()

    @patch("apps.core.views.agentlens_proxy.http_requests.post")
    @patch("apps.core.views.agentlens_proxy._forward_get")
    def test_cancel_other_space_task_404(self, get, post):
        get.side_effect = self._scope(self.other_space.uuid)
        self.client.force_authenticate(user=self.manager)
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 404, response.data)
        post.assert_not_called()

    @patch("apps.core.views.agentlens_proxy._audit_log")
    @patch("apps.core.views.agentlens_proxy.http_requests.post")
    @patch("apps.core.views.agentlens_proxy._forward_get")
    def test_cancel_running_passes_202_envelope_without_visibility_meta(
        self, get, post, audit
    ):
        get.side_effect = self._scope(self.space.uuid)
        post.return_value = _agentlens(202, {"uuid": "t-1", "status": "canceling"})
        self.client.force_authenticate(user=self.manager)
        response = self.client.post(self.url, {"modifier": "spoofed"}, format="json")
        self.assertEqual(response.status_code, 202, response.data)
        self.assertEqual(
            response.data,
            {
                "code": 0,
                "message": "success",
                "data": {"uuid": "t-1", "status": "canceling"},
            },
        )
        # The operator comes from the authenticated user, never from the request body.
        self.assertEqual(post.call_args.kwargs["json"], {"modifier": str(self.manager.uuid)})
        self.assertTrue(post.call_args.args[0].endswith("/api/v1/task/t-1/cancel"))
        audit.assert_called_once()
        self.assertEqual(audit.call_args.kwargs["action"], "task.cancel")
        self.assertEqual(audit.call_args.kwargs["target"], "task/t-1")

    @patch("apps.core.views.agentlens_proxy.http_requests.post")
    @patch("apps.core.views.agentlens_proxy._forward_get")
    def test_cancel_pending_passes_200(self, get, post):
        get.side_effect = self._scope(self.space.uuid)
        post.return_value = _agentlens(200, {"uuid": "t-1", "status": "canceled"})
        self.client.force_authenticate(user=self.manager)
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["status"], "canceled")
        self.assertNotIn("meta", response.data)

    @patch("apps.core.views.agentlens_proxy.http_requests.post")
    @patch("apps.core.views.agentlens_proxy._forward_get")
    def test_cancel_conflict_passthrough_409(self, get, post):
        get.side_effect = self._scope(self.space.uuid)
        post.return_value = _agentlens(
            409, {"code": "conflict", "msg": "task in succeeded cannot be canceled"}
        )
        self.client.force_authenticate(user=self.manager)
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 409, response.data)
