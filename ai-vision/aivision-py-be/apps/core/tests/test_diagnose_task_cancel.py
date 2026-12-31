from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from apps.core.models import Space, SpaceMember, User


@patch("apps.core.views.agentlens_proxy.http_requests.get")
@patch("apps.core.views.agentlens_proxy.http_requests.post")
class DiagnoseTaskCancelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = cls.make_user("developer")
        cls.viewer = cls.make_user("viewer")
        cls.space = Space.objects.create(
            name="Evaluation", type=2, scope=1, creator=cls.manager, status=1
        )
        SpaceMember.objects.create(space=cls.space, user=cls.manager, role=2)
        SpaceMember.objects.create(space=cls.space, user=cls.viewer, role=3)

    @staticmethod
    def make_user(name):
        email = f"{name}@example.test"
        return User.objects.create(
            name=name, email=email, normalized_email=email, status=1
        )

    @staticmethod
    def upstream(payload):
        return SimpleNamespace(ok=True, status_code=200, json=lambda: payload)

    def cancel(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client.post(
            reverse(
                "diagnose_task_cancel",
                kwargs={"space_id": self.space.uuid, "task_uuid": "task-1"},
            )
        )

    def test_viewer_cannot_cancel(self, post, get):
        self.assertEqual(self.cancel(self.viewer).status_code, 403)
        get.assert_not_called()
        post.assert_not_called()

    def test_manager_receives_agentlens_acceptance(self, post, get):
        task = {"uuid": "task-1", "job_uuid": "job-1", "status": "running"}
        accepted = {
            **task,
            "finished_at": None,
            "cancel_requested_at": "2026-12-31T15:00:00+08:00",
        }
        get.side_effect = [
            self.upstream(task),
            self.upstream({"space_uuid": str(self.space.uuid)}),
        ]
        post.return_value = self.upstream(accepted)

        response = self.cancel(self.manager)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"], accepted)
        post.assert_called_once()
        self.assertTrue(post.call_args.args[0].endswith("/api/v1/task/task-1/cancel"))

    def test_manager_cannot_cancel_another_spaces_task(self, post, get):
        get.side_effect = [
            self.upstream({"uuid": "task-1", "job_uuid": "job-elsewhere"}),
            self.upstream({"space_uuid": "different-space"}),
        ]
        self.assertEqual(self.cancel(self.manager).status_code, 404)
        post.assert_not_called()
