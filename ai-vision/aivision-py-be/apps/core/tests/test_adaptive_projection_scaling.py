from unittest.mock import MagicMock, patch
import unittest
import requests

from apps.core.trace_query.signoz.managed_projection import ManagedProjector, ProjectionTarget
from apps.core.trace_query.signoz.read_model_projection import _publish_chunk
from apps.core.trace_query.types import TraceQueryServiceError


class AdaptiveProjectionScalingTests(unittest.TestCase):
    def test_scales_up_on_backlog_and_scales_down_when_idle(self):
        target = ProjectionTarget(key="k1", space_id="space-1", client=MagicMock(), prices=[])
        projector = ManagedProjector(limit=100, min_workers=1, max_workers=3, scale_up_threshold=10)
        seen_workers = []

        def fake_project_batch(client, *, space_id, prices, limit, after_trace_id, backfill, workers=1):
            seen_workers.append(workers)
            # First 3 iterations have backlog, next 3 are idle
            if len(seen_workers) <= 3:
                return {"published": 50, "deferred": 0, "conflicts": 0, "errors": 0, "seen": 50, "afterTraceId": "t50"}
            return {"published": 0, "deferred": 0, "conflicts": 0, "errors": 0, "seen": 0, "afterTraceId": ""}

        with patch("apps.core.trace_query.signoz.managed_projection.discover_targets", return_value=[target]), \
             patch("apps.core.trace_query.signoz.managed_projection.close_old_connections"), \
             patch.object(ManagedProjector, "_prepare_batch", return_value=0), \
             patch("apps.core.trace_query.signoz.managed_projection.project_batch", side_effect=fake_project_batch):
            for _ in range(6):
                projector.iteration()

        self.assertEqual(seen_workers, [1, 2, 3, 3, 2, 1])
        self.assertEqual(projector.current_workers, 1)
        self.assertFalse(projector._has_backlog)

    def test_publish_chunk_retries_without_operation_previews_on_validation_error(self):
        client = MagicMock()
        calls = []

        def fake_post(path, payload=None):
            calls.append(payload)
            if len(calls) == 1:
                raise TraceQueryServiceError("invalid projection operation preview", 3035)
            return {
                "supported": True,
                "contract": "native-trace-publish-batch-v1",
                "data": [{"trace_id": "t1", "supported": True, "published": True, "source_revision": 1}],
            }

        client.post.side_effect = fake_post
        payload = {"trace_id": "t1", "source_revision": 1, "row": {"_operation_previews": {"op": {"bad": True}}}}
        res = _publish_chunk(client, [payload])
        self.assertEqual(len(calls), 2)
        self.assertNotIn("_operation_previews", calls[1]["projections"][0]["row"])
        self.assertEqual(res[0]["trace_id"], "t1")

    def test_publish_chunk_retries_without_operation_previews_on_http_error(self):
        client = MagicMock()
        calls = []

        def fake_post(path, payload=None):
            calls.append(payload)
            if len(calls) == 1:
                raise requests.HTTPError("400 Client Error: Bad Request")
            return {
                "supported": True,
                "contract": "native-trace-publish-batch-v1",
                "data": [{"trace_id": "t2", "supported": True, "published": True, "source_revision": 2}],
            }

        client.post.side_effect = fake_post
        payload = {"trace_id": "t2", "source_revision": 2, "row": {"_operation_previews": {"op": {"bad": True}}}}
        res = _publish_chunk(client, [payload])
        self.assertEqual(len(calls), 2)
        self.assertNotIn("_operation_previews", calls[1]["projections"][0]["row"])
        self.assertEqual(res[0]["trace_id"], "t2")
