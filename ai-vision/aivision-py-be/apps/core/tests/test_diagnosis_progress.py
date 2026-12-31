from unittest.mock import patch

import requests
from django.test import SimpleTestCase, override_settings
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory

from apps.core.views.agentlens_proxy import DiagnoseTaskDetailView, DiagnoseTaskListView


class DiagnosisProgressTests(SimpleTestCase):
    def setUp(self):
        self.remote = self.enterContext(
            patch("apps.core.views.agentlens_proxy._forward_get")
        )
        self.space = self.enterContext(
            patch("apps.core.views.agentlens_proxy._check_space")
        )
        self.space.return_value = (object(), None)
        self.job_space = "space"
        self.progress = {"attempt": 2, "sequence": 1, "completed_samples": 40}
        self.task = {
            "uuid": "task",
            "job_uuid": "job",
            "status": "running",
            "progress": self.progress,
            "stats": None,
        }

        def fetch(path, params=None):
            if path == "/api/v1/job/job":
                data = {"space_uuid": self.job_space}
            elif path == "/api/v1/tasks":
                self.assertEqual(params, {"job_uuid": "job"})
                data = {"items": [dict(self.task)], "total": 1}
            else:
                self.assertEqual(path, "/api/v1/task/task")
                data = dict(self.task)
            return Response({"code": 0, "data": data})

        self.remote.side_effect = fetch

    def read(self, collection):
        view = DiagnoseTaskListView() if collection else DiagnoseTaskDetailView()
        request = view.initialize_request(
            APIRequestFactory().get("/", {"job_uuid": "job"})
        )
        view.quick_receipts = {}
        args = () if collection else ("task",)
        response = view.get(request, "space", *args)
        if response.status_code == 200:
            view._decorate(response.data["data"], request)
        return response

    def test_scoped_reads_preserve_progress_separately_from_stats(self):
        for collection in (False, True):
            data = self.read(collection).data["data"]
            task = data["items"][0] if collection else data
            self.assertEqual(task["progress"], self.progress)
            self.assertIsNone(task["stats"])
            self.assertIsNone(task["quick_run"])

    def test_foreign_job_never_exposes_progress(self):
        self.job_space = "other"
        for collection in (False, True):
            response = self.read(collection)
            self.assertEqual(response.status_code, 404)
            self.assertNotIn("progress", str(response.data))

    def test_denied_space_does_not_forward(self):
        self.space.return_value = (None, Response({}, status=403))
        for collection in (False, True):
            self.assertEqual(self.read(collection).status_code, 403)
        self.remote.assert_not_called()


class DiagnosisProgressTransportTests(SimpleTestCase):
    @override_settings(
        AGENTLENS_BASE_URL="https://synthetic.invalid",
        AGENTLENS_TOKEN="synthetic-token",
    )
    @patch(
        "apps.core.views.agentlens_proxy._check_space", return_value=(object(), None)
    )
    @patch("apps.core.views.agentlens_proxy.http_requests.get")
    def test_task_detail_disconnect_envelope(self, get, _space):
        get.side_effect = requests.ConnectionError()
        view = DiagnoseTaskDetailView()
        request = view.initialize_request(APIRequestFactory().get("/"))
        response = view.get(request, "space", "task")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"code": 5001, "message": "AgentLens request failed", "data": None},
        )
