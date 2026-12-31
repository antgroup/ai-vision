import io
import json
from unittest.mock import MagicMock, patch
import unittest
from django.test import override_settings
import requests

from apps.core.trace_query.signoz.managed_projection import ManagedProjector, ProjectionTarget
from apps.core.trace_query.signoz.provider import _SigNozClient
from apps.core.trace_query.signoz.read_model_projection import _publish_chunk, project_batch
from apps.core.trace_query.types import TraceQueryServiceError


def _make_streaming_response(status_code: int, body_bytes: bytes) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status_code
    resp.url = "http://127.0.0.1:8080/api/v1/ai-vision/traces/read-model/batch-publish"
    resp.raw = io.BytesIO(body_bytes)
    resp.headers["Content-Type"] = "application/json"
    return resp


class AdaptiveProjectionScalingTests(unittest.TestCase):
    def test_scales_up_on_backlog_and_scales_down_when_idle(self):
        target = ProjectionTarget(key="k1", space_id="space-1", client=MagicMock(), prices=[])
        projector = ManagedProjector(limit=100, min_workers=1, max_workers=3, scale_up_threshold=10)
        seen_workers = []
        cursors = []
        projector.cursors[target.key] = "repair"

        def fake_project_batch(client, *, space_id, prices, limit, after_trace_id, backfill,
                               pending_after_trace_id, workers=1):
            cursors.append((after_trace_id, pending_after_trace_id))
            seen_workers.append(workers)
            if len(seen_workers) <= 3:
                return {"published": 50, "seen": 50, "pendingOnly": True, "pendingHasMore": True,
                        "alreadyProjected": 0, "afterTraceId": f"t{len(seen_workers)}"}
            return {"published": 0, "deferred": 0, "conflicts": 0, "errors": 0, "seen": 0, "afterTraceId": ""}

        with patch("apps.core.trace_query.signoz.managed_projection.discover_targets", return_value=[target]), \
             patch("apps.core.trace_query.signoz.managed_projection.close_old_connections"), \
             patch.object(ManagedProjector, "_prepare_batch", return_value=0), \
             patch("apps.core.trace_query.signoz.managed_projection.project_batch", side_effect=fake_project_batch):
            for _ in range(6):
                projector.iteration()

        self.assertEqual(seen_workers, [1, 2, 3, 3, 2, 1])
        self.assertEqual(cursors, [("repair", ""), ("repair", "t1"), ("repair", "t2"),
                                   ("repair", None), ("", "t3"), ("", "")])
        self.assertEqual(projector.current_workers, 1)
        self.assertFalse(projector._has_backlog)

    def test_all_deferred_does_not_scale_up(self):
        target = ProjectionTarget(key="k1", space_id="space-1", client=MagicMock(), prices=[])
        projector = ManagedProjector(limit=100, min_workers=1, max_workers=4, scale_up_threshold=10)

        with patch("apps.core.trace_query.signoz.managed_projection.discover_targets", return_value=[target]), \
             patch("apps.core.trace_query.signoz.managed_projection.close_old_connections"), \
             patch.object(ManagedProjector, "_prepare_batch", return_value=0), \
             patch("apps.core.trace_query.signoz.managed_projection.project_batch",
                   return_value={"published": 0, "deferred": 50, "conflicts": 0, "errors": 0, "seen": 50, "afterTraceId": "t50"}):
            projector.iteration()

        self.assertEqual(projector.current_workers, 1)
        self.assertFalse(projector._has_backlog)

    def test_decode_real_streaming_400_preview_unrelated_and_empty(self):
        client = _SigNozClient({"endpoint": "http://127.0.0.1:8080", "api_key": "k"})
        # 1. Preview validation 400 -> TraceQueryServiceError with reason, no RuntimeError
        preview_body = json.dumps({"status": "error", "error": {"code": "invalid_input", "message": "invalid projection operation preview"}}).encode()
        with self.assertRaises(TraceQueryServiceError) as ctx:
            client._decode(_make_streaming_response(400, preview_body), path="/api/v1/ai-vision/traces/read-model/batch-publish")
        self.assertEqual(ctx.exception.reason, "invalid_projection_operation_preview")

        # 2. Unrelated 400 -> requests.HTTPError, no RuntimeError
        unrelated_body = json.dumps({"status": "error", "error": {"code": "invalid_input", "message": "some other validation error"}}).encode()
        with self.assertRaises(requests.HTTPError):
            client._decode(_make_streaming_response(400, unrelated_body), path="/api/v1/ai-vision/traces/read-model/batch-publish")

        # 3. Empty body 400 -> requests.HTTPError, no RuntimeError
        with self.assertRaises(requests.HTTPError):
            client._decode(_make_streaming_response(400, b""), path="/api/v1/ai-vision/traces/read-model/batch-publish")

    def test_publish_chunk_isolates_preview_degradation_per_chunk(self):
        client = MagicMock()
        calls = []

        def fake_post(path, payload=None):
            calls.append(payload)
            if len(calls) == 1:
                raise TraceQueryServiceError("invalid projection operation preview", 3035, reason="invalid_projection_operation_preview")
            return {
                "supported": True,
                "contract": "native-trace-publish-batch-v1",
                "data": [{"trace_id": payload["projections"][0]["trace_id"], "supported": True, "published": True, "source_revision": 1}],
            }

        client.post.side_effect = fake_post
        bad_payload = {"trace_id": "t1", "source_revision": 1, "row": {"_operation_previews": {"op": {"bad": True}}}}
        res1 = list(_publish_chunk(client, [bad_payload]))
        self.assertEqual(len(calls), 2)
        self.assertNotIn("_operation_previews", calls[1]["projections"][0]["row"])
        self.assertEqual(res1[0]["trace_id"], "t1")

        # Subsequent healthy chunk on the same shared client MUST still include _operation_previews
        good_payload = {"trace_id": "t2", "source_revision": 1, "row": {"_operation_previews": {"op": {"ok": True}}}}
        res2 = list(_publish_chunk(client, [good_payload]))
        self.assertEqual(len(calls), 3)
        self.assertIn("_operation_previews", calls[2]["projections"][0]["row"])
        self.assertEqual(res2[0]["trace_id"], "t2")

    def test_per_route_error_backoff_and_scale_down_after_threshold(self):
        t1 = ProjectionTarget(key="k1", space_id="space-1", client=MagicMock(), prices=[])
        t2 = ProjectionTarget(key="k2", space_id="space-2", client=MagicMock(), prices=[])
        projector = ManagedProjector(limit=100, min_workers=1, max_workers=4, scale_up_threshold=10)
        projector.current_workers = 3

        def fake_batch(client, *, space_id, **kw):
            if space_id == "space-1":
                raise requests.ReadTimeout("timeout")
            return {"published": 0, "deferred": 0, "conflicts": 0, "errors": 0, "seen": 0, "afterTraceId": ""}

        with patch("apps.core.trace_query.signoz.managed_projection.discover_targets", return_value=[t1, t2]), \
             patch("apps.core.trace_query.signoz.managed_projection.close_old_connections"), \
             patch.object(ManagedProjector, "_prepare_batch", return_value=0), \
             patch("apps.core.trace_query.signoz.managed_projection.project_batch", side_effect=fake_batch):
            projector.iteration()
            self.assertEqual(projector._route_errors.get("k1"), 1)
            self.assertNotIn("k2", projector._route_errors)
            self.assertEqual(projector.current_workers, 3)
            projector.iteration()
            projector.iteration()
            self.assertEqual(projector._route_errors.get("k1"), 3)
            self.assertEqual(projector.current_workers, 2)

        # Backoff when configured interval > 60s must never be shorter than interval
        stopped = MagicMock()
        stopped.is_set.return_value = False
        waited = []
        stopped.wait.side_effect = lambda d: waited.append(d)
        projector.wait_for_next_iteration(stopped, interval=120.0)
        self.assertTrue(waited and waited[0] >= 119.0, f"expected wait >= 120s, got {waited}")

    def test_project_batch_parallel_slices_capped_at_100(self):
        client = MagicMock()
        ids = [f"{i:032x}" for i in range(250)]
        client.get.return_value = {"supported": True, "data": [{"trace_id": tid} for tid in ids]}
        slice_sizes = []

        def fake_chunks(_client, _space_id, chunk):
            slice_sizes.append(len(chunk))
            yield chunk, [{"trace_id": tid} for tid in chunk]

        with patch("apps.core.trace_query.signoz.read_model_projection._bounded_snapshot_chunks", side_effect=fake_chunks), \
             patch("apps.core.trace_query.signoz.read_model_projection.build_projection", side_effect=lambda snap, **kw: {"trace_id": snap["trace_id"], "source_revision": 1, "row": {}}), \
             patch("apps.core.trace_query.signoz.read_model_projection._publish_chunk", side_effect=lambda _c, payloads, _s=None: [{"trace_id": p["trace_id"], "supported": True, "published": True, "source_revision": 1} for p in payloads]):
            res = project_batch(client, space_id="s1", prices=[], limit=500, workers=2)

        self.assertEqual(res["published"], 250)
        self.assertTrue(all(sz <= 100 for sz in slice_sizes), f"slice sizes exceeded 100: {slice_sizes}")

    def test_expired_retry_deadline_on_discovery_failure_does_not_spin_zero_wait(self):
        target = ProjectionTarget(key="k1", space_id="space-1", client=MagicMock(), prices=[])
        projector = ManagedProjector(limit=100, min_workers=1, max_workers=4, scale_up_threshold=10)
        clock = [0.0]

        def fake_monotonic():
            return clock[0]

        stopped = MagicMock()
        stopped.is_set.return_value = False
        waits = []
        stopped.wait.side_effect = lambda d: waits.append(d)

        with patch("apps.core.trace_query.signoz.managed_projection.monotonic", side_effect=fake_monotonic), \
             patch("apps.core.trace_query.signoz.managed_projection.discover_targets", return_value=[target]), \
             patch("apps.core.trace_query.signoz.managed_projection.close_old_connections"), \
             patch.object(ManagedProjector, "_prepare_batch", return_value=0), \
             patch("apps.core.trace_query.signoz.managed_projection.project_batch", side_effect=requests.ReadTimeout("timeout")):
            projector.iteration()
            projector.wait_for_next_iteration(stopped, interval=2.0)

        # Simulate discovery DatabaseError at t=2, 3, 4 after the t=2.0 deadline expired
        for t in (2.0, 3.0, 4.0):
            clock[0] = t
            with patch("apps.core.trace_query.signoz.managed_projection.monotonic", side_effect=fake_monotonic), \
                 patch("apps.core.trace_query.signoz.managed_projection.discover_targets", side_effect=RuntimeError("db down")), \
                 patch("apps.core.trace_query.signoz.managed_projection.close_old_connections"):
                with self.assertRaises(RuntimeError):
                    projector.iteration()
                projector.wait_for_next_iteration(stopped, interval=2.0)

        # All 4 waits (t=0, 2, 3, 4) must be strictly positive, never zero-wait spin
        # At t=0: new deadline 2.0 -> wait 2.0; at t=2: expired -> refreshed to 4.0 -> wait 2.0;
        # at t=3: active deadline 4.0 -> wait 1.0; at t=4: expired -> refreshed to 6.0 -> wait 2.0.
        self.assertEqual(waits, [2.0, 2.0, 1.0, 2.0])

    def test_busy_route_does_not_bypass_or_extend_neighbour_backoff(self):
        targets = [ProjectionTarget(key=k, space_id=k, client=MagicMock(), prices=[])
                   for k in ("busy", "failed")]
        attempts = []
        worker = ManagedProjector()
        stopped = MagicMock()
        stopped.is_set.return_value = False

        def publish(client, *, space_id, **kwargs):
            if space_id == "failed":
                attempts.append(now)
                raise requests.ReadTimeout()
            return {"seen": 100, "published": 100, "afterTraceId": "abc"}

        with (patch("apps.core.trace_query.signoz.managed_projection.discover_targets", return_value=targets),
              patch("apps.core.trace_query.signoz.managed_projection.close_old_connections"),
              patch("apps.core.trace_query.signoz.managed_projection.monotonic", side_effect=lambda: now),
              patch.object(worker, "_prepare_batch", return_value=0),
              patch("apps.core.trace_query.signoz.managed_projection.project_batch", side_effect=publish)):
            for now in (0, 0.1, 1, 2, 3, 4, 5, 6):
                worker.iteration()
                worker.wait_for_next_iteration(stopped, 2)
        self.assertEqual(attempts, [0, 2, 6])

    def test_streaming_validation_only_strips_the_rejected_trace(self):
        client = _SigNozClient({"endpoint": "http://localhost", "api_key": "test"})
        rows = [{"trace_id": tid, "row": {"_operation_previews": {"op": {}}}}
                for tid in ("bad", "good")]
        accepted = []

        def post(url, **kwargs):
            batch = kwargs["json"]["projections"]
            if any(p["trace_id"] == "bad" and "_operation_previews" in p["row"] for p in batch):
                return _make_streaming_response(400, json.dumps({"error": {
                    "code": "invalid_input", "message": "invalid projection operation preview"}}).encode())
            accepted.extend(batch)
            return _make_streaming_response(200, json.dumps({
                "supported": True, "contract": "native-trace-publish-batch-v1",
                "data": [{"trace_id": p["trace_id"]} for p in batch]}).encode())

        with patch("requests.post", side_effect=post):
            receipts = list(_publish_chunk(client, rows))
        self.assertEqual([r["trace_id"] for r in receipts], ["bad", "good"])
        self.assertNotIn("_operation_previews", accepted[0]["row"])
        self.assertIn("_operation_previews", accepted[1]["row"])
        self.assertIn("_operation_previews", rows[0]["row"])

    def test_legacy_publish_retries_only_explicit_preview_errors(self):
        client = _SigNozClient({"endpoint": "http://localhost", "api_key": "test"})
        client._projection_batch_publish = False
        row = {"trace_id": "abc", "row": {"_operation_previews": {"op": {}}}}
        for message, retry in (("invalid projection operation previews", True),
                               ("unrelated error mentioning invalid projection operation preview", False)):
            error = {"error": {"code": "invalid_input", "message": message}}
            responses = [_make_streaming_response(400, json.dumps(error).encode()),
                         _make_streaming_response(200, b'{"published":true}')]
            with self.subTest(message=message), patch("requests.post", side_effect=responses) as post:
                if retry:
                    self.assertEqual(list(_publish_chunk(client, [row])), [{"published": True}])
                    self.assertNotIn("_operation_previews", post.call_args.kwargs["json"]["row"])
                else:
                    with self.assertRaises(requests.HTTPError):
                        list(_publish_chunk(client, [row]))
                    self.assertEqual(post.call_count, 1)

    @override_settings(AIVISION_SIGNOZ_TRACE_QUERY_CAPACITY=5)
    def test_parallel_slices_share_single_admission_slot_and_preserve_online_capacity(self):
        import threading
        from apps.core.trace_query.memory_budget import query_memory_scope

        client = MagicMock()
        trace_ids = [f"{i:032x}" for i in range(1, 9)]
        client.get.return_value = {
            "supported": True,
            "data": [{"trace_id": tid} for tid in trace_ids],
        }
        barrier = threading.Barrier(4, timeout=5)
        online_admitted = []
        online_errors = []

        def fake_snapshot_chunk(_client, _space_id, ids, recover=True):
            barrier.wait()
            # While all 4 projection slices are concurrently in-flight,
            # a separate online trace query thread must still admit under default concurrency=2.
            if ids[0] == trace_ids[0]:
                def online_query():
                    try:
                        with query_memory_scope():
                            online_admitted.append(True)
                    except Exception as exc:
                        online_errors.append(exc)
                t = threading.Thread(target=online_query)
                t.start()
                t.join(timeout=5)
            return [{"trace_id": tid, "source_revision": 1, "spans": []} for tid in ids]

        def fake_publish_chunk(_client, payloads, payload_sizes=None):
            return [{"supported": True, "published": True, "source_revision": p["source_revision"], "trace_id": p["trace_id"]}
                    for p in payloads]

        with (patch("apps.core.trace_query.signoz.read_model_projection._snapshot_chunk", side_effect=fake_snapshot_chunk),
              patch("apps.core.trace_query.signoz.read_model_projection._publish_chunk", side_effect=fake_publish_chunk),
              patch("apps.core.trace_query.signoz.read_model_projection.build_projection",
                    side_effect=lambda snap, **kw: {"trace_id": snap["trace_id"], "source_revision": 1, "row": {}})):
            counts = project_batch(client, space_id="space-1", prices=[], limit=8, workers=4)

        self.assertEqual(counts["published"], 8)
        self.assertEqual(counts["seen"], 8)
        self.assertEqual(online_admitted, [True])

    def test_pure_conflict_page_does_not_trigger_route_backoff_or_scale_up(self):
        target = ProjectionTarget(key="hot", space_id="hot", client=MagicMock(), prices=[])
        worker = ManagedProjector(min_workers=1, max_workers=4, scale_up_threshold=50)
        with (patch("apps.core.trace_query.signoz.managed_projection.discover_targets", return_value=[target]),
              patch("apps.core.trace_query.signoz.managed_projection.close_old_connections"),
              patch.object(worker, "_prepare_batch", return_value=0),
              patch("apps.core.trace_query.signoz.managed_projection.project_batch",
                    return_value={"seen": 50, "published": 0, "conflicts": 50, "deferred": 0, "errors": 0, "afterTraceId": "abc"})):
            worker.iteration()
        self.assertNotIn("hot", worker._route_errors)
        self.assertEqual(worker.current_workers, 1)
        self.assertFalse(worker._has_backlog)

    def test_snapshot_concurrency_aligned_to_signoz_capacity_and_429_degrades_gracefully(self):
        import threading
        from apps.core.trace_query.types import TraceQueryServiceError

        client = MagicMock()
        trace_ids = [f"{i:032x}" for i in range(1, 13)]
        client.get.return_value = {
            "supported": True,
            "data": [{"trace_id": tid} for tid in trace_ids],
        }
        in_flight = 0
        max_in_flight = 0
        lock = threading.Lock()
        busy_once = set()

        def fake_snapshot_chunk(_client, _space_id, ids, recover=True):
            nonlocal in_flight, max_in_flight
            with lock:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
            try:
                # Simulate transient server 429 (3037) on first slice once
                if ids[0] == trace_ids[0] and ids[0] not in busy_once:
                    busy_once.add(ids[0])
                    raise TraceQueryServiceError("Trace query capacity is busy; retry shortly", 3037)
                return [{"trace_id": tid, "source_revision": 1, "spans": []} for tid in ids]
            finally:
                with lock:
                    in_flight -= 1

        def fake_publish_chunk(_client, payloads, payload_sizes=None):
            return [{"supported": True, "published": True, "source_revision": p["source_revision"], "trace_id": p["trace_id"]}
                    for p in payloads]

        with (patch("apps.core.trace_query.signoz.read_model_projection._snapshot_chunk", side_effect=fake_snapshot_chunk),
              patch("apps.core.trace_query.signoz.read_model_projection._publish_chunk", side_effect=fake_publish_chunk),
              patch("apps.core.trace_query.signoz.read_model_projection.build_projection",
                    side_effect=lambda snap, **kw: {"trace_id": snap["trace_id"], "source_revision": 1, "row": {}}),
              patch("apps.core.trace_query.signoz.read_model_projection.time.sleep")):
            # Default AIVISION_SIGNOZ_TRACE_QUERY_CAPACITY=2 -> max 1 concurrent snapshot, reserving 1 for online
            counts = project_batch(client, space_id="space-1", prices=[], limit=12, workers=6)

        self.assertEqual(max_in_flight, 1)
        self.assertEqual(counts["published"], 12)
        self.assertEqual(counts["capacity_busy"], 0)

        # Persistent 429 (3037) must not trigger route backoff in ManagedProjector
        target = ProjectionTarget(key="cap", space_id="cap", client=MagicMock(), prices=[])
        worker = ManagedProjector(min_workers=1, max_workers=6)
        with (patch("apps.core.trace_query.signoz.managed_projection.discover_targets", return_value=[target]),
              patch("apps.core.trace_query.signoz.managed_projection.close_old_connections"),
              patch.object(worker, "_prepare_batch", return_value=0),
              patch("apps.core.trace_query.signoz.managed_projection.project_batch",
                    side_effect=TraceQueryServiceError("Trace query capacity is busy; retry shortly", 3037))):
            worker.iteration()
        self.assertNotIn("cap", worker._route_errors)

    @override_settings(AIVISION_TRACE_PROJECTION_MAX_BYTES=1000, AIVISION_SIGNOZ_TRACE_QUERY_CAPACITY=5)
    def test_large_trace_completes_via_serial_retry_under_total_cap_with_sustained_small_traces(self):
        from apps.core.trace_query.memory_budget import consume_bytes

        client = MagicMock()
        small_ids = [f"{i:032x}" for i in range(1, 26)]
        large_id = f"{26:032x}"
        all_ids = small_ids + [large_id]
        client.get.return_value = {"supported": True, "data": [{"trace_id": tid} for tid in all_ids]}

        def fake_snapshot_chunk(_client, _space_id, ids, recover=True):
            # Large trace needs 600 bytes (> 250B per-worker cap at workers=4, <= 1000B total cap)
            for tid in ids:
                consume_bytes(600 if tid == large_id else 10)
            return [{"trace_id": tid, "source_revision": 1, "spans": []} for tid in ids]

        published_ids = []

        def fake_publish_chunk(_client, payloads, payload_sizes=None):
            published_ids.extend(p["trace_id"] for p in payloads)
            return [{"supported": True, "published": True, "source_revision": p["source_revision"], "trace_id": p["trace_id"]}
                    for p in payloads]

        with (patch("apps.core.trace_query.signoz.read_model_projection._snapshot_chunk", side_effect=fake_snapshot_chunk),
              patch("apps.core.trace_query.signoz.read_model_projection._publish_chunk", side_effect=fake_publish_chunk),
              patch("apps.core.trace_query.signoz.read_model_projection.build_projection",
                    side_effect=lambda snap, **kw: {"trace_id": snap["trace_id"], "source_revision": 1, "row": {}})):
            counts = project_batch(client, space_id="space-1", prices=[], limit=26, workers=4)

        self.assertEqual(counts["published"], 26)
        self.assertEqual(counts["seen"], 26)
        self.assertEqual(counts["deferred"], 0)
        self.assertEqual(sorted(published_ids), all_ids)

    def test_429_retry_skips_already_confirmed_ids_across_split_and_fallback(self):
        client = MagicMock()
        id_a, id_b = f"{1:032x}", f"{2:032x}"
        client.get.return_value = {"supported": True, "data": [{"trace_id": id_a}, {"trace_id": id_b}]}

        b_failed_once = [False]
        published_seq = []

        def fake_bounded_chunks(_client, _space_id, ids):
            # Yield A first, then B (simulating split batch or paged source where A publishes before B hits 429)
            for tid in ids:
                if tid == id_b and not b_failed_once[0]:
                    b_failed_once[0] = True
                    raise TraceQueryServiceError("Trace query capacity is busy; retry shortly", 3037)
                yield [tid], [{"trace_id": tid, "source_revision": 1, "spans": []}]

        def fake_publish_chunk(_client, payloads, payload_sizes=None):
            published_seq.extend(p["trace_id"] for p in payloads)
            return [{"supported": True, "published": True, "source_revision": p["source_revision"], "trace_id": p["trace_id"]}
                    for p in payloads]

        with (patch("apps.core.trace_query.signoz.read_model_projection._bounded_snapshot_chunks", side_effect=fake_bounded_chunks),
              patch("apps.core.trace_query.signoz.read_model_projection._publish_chunk", side_effect=fake_publish_chunk),
              patch("apps.core.trace_query.signoz.read_model_projection.build_projection",
                    side_effect=lambda snap, **kw: {"trace_id": snap["trace_id"], "source_revision": 1, "row": {}}),
              patch("apps.core.trace_query.signoz.read_model_projection.time.sleep")):
            counts = project_batch(client, space_id="space-1", prices=[], limit=2, workers=1)

        self.assertEqual(published_seq, [id_a, id_b])
        self.assertEqual(counts["seen"], 2)
        self.assertEqual(counts["published"], 2)

    def test_pending_guard_survives_batch_splits_preview_retries_and_legacy_publish(self):
        payloads = [{"trace_id": tid, "row": {"_operation_previews": {"op": {}}}} for tid in ("a", "b")]
        for mode, expected_calls in (("batch", 1), ("size", 2), ("preview", 4), ("legacy", 4)):
            with self.subTest(mode=mode):
                client = MagicMock()

                def post(path, *, payload, headers):
                    self.assertEqual(headers, {"X-AIVision-Require-Dirty": "1"})
                    batch = path.endswith("/batch-publish")
                    if batch and mode == "legacy":
                        raise TraceQueryServiceError("missing", 3019)
                    items = payload["projections"] if batch else [payload]
                    if mode in ("preview", "legacy") and any(
                            p["trace_id"] == "a" and "_operation_previews" in p["row"] for p in items):
                        raise TraceQueryServiceError("preview", 3035, reason="invalid_projection_operation_preview")
                    receipts = [{"trace_id": p["trace_id"]} for p in items]
                    if not batch:
                        return receipts[0]
                    return {"supported": True, "contract": "native-trace-publish-batch-v1", "data": receipts}

                client.post.side_effect = post
                sizes = [9 * 1024 * 1024] * 2 if mode == "size" else None
                receipts = list(_publish_chunk(client, payloads, sizes, pending_only=True))
                self.assertEqual([item["trace_id"] for item in receipts], ["a", "b"])
                self.assertEqual(client.post.call_count, expected_calls)

    def test_slow_neighbour_cannot_renew_an_expired_retry(self):
        targets = [ProjectionTarget(key=k, space_id=k, client=MagicMock(), prices=[]) for k in ("a", "b")]
        worker = ManagedProjector(limit=1)
        clock = 0.0
        attempts = []
        stopped = MagicMock()
        stopped.is_set.return_value = False

        def publish(client, *, space_id, **kwargs):
            nonlocal clock
            if space_id == "a":
                attempts.append(turn)
                if turn == 1:
                    raise requests.ReadTimeout()
            else:
                clock += 2.1
            return {"seen": 1, "published": 1, "afterTraceId": "01"}

        def wait(delay):
            nonlocal clock
            clock += delay

        stopped.wait.side_effect = wait
        with (patch("apps.core.trace_query.signoz.managed_projection.discover_targets", return_value=targets),
              patch("apps.core.trace_query.signoz.managed_projection.close_old_connections"),
              patch("apps.core.trace_query.signoz.managed_projection.monotonic", side_effect=lambda: clock),
              patch.object(worker, "_prepare_batch", return_value=0),
              patch("apps.core.trace_query.signoz.managed_projection.project_batch", side_effect=publish)):
            for turn in range(1, 4):
                worker.iteration()
                worker.wait_for_next_iteration(stopped, 2)
        self.assertEqual(attempts, [1, 3])

    def test_exhausted_snapshot_retry_keeps_pending_cursor_until_recovery(self):
        client = MagicMock()
        target = ProjectionTarget(key="k", space_id="k", client=client, prices=[])
        worker = ManagedProjector(limit=1)
        worker.worker_id = "8" * 32
        worker._pending_pages["k"] = ("00", 0)
        cursors = []
        snapshots = []
        published = []

        def dirty(path, *, params):
            cursor = params.get("pending_after_trace_id")
            cursors.append(cursor)
            if cursor is None or cursor >= "02":
                raise requests.ReadTimeout()
            return {"supported": True, "pending_only": True, "has_more": cursor < "01",
                    "data": [{"trace_id": "01" if cursor < "01" else "02"}]}

        def chunks(client, space_id, ids):
            snapshots.extend(ids)
            if len(snapshots) <= 3:
                raise TraceQueryServiceError("busy", 3037)
            yield ids, [{"trace_id": ids[0], "source_revision": 1, "row": {}}]

        def post(path, *, payload, **kwargs):
            if path.endswith("/backfill"):
                return {"supported": True}
            tid = payload["projections"][0]["trace_id"]
            published.append(tid)
            return {"supported": True, "contract": "native-trace-publish-batch-v1",
                    "data": [{"trace_id": tid, "supported": True, "published": True, "source_revision": 1}]}

        client.get.side_effect = dirty
        client.post.side_effect = post
        with (patch("apps.core.trace_query.signoz.managed_projection.discover_targets", return_value=[target]),
              patch("apps.core.trace_query.signoz.managed_projection.close_old_connections"),
              patch.object(worker, "_prepare_batch", return_value=0),
              patch("apps.core.trace_query.signoz.read_model_projection._bounded_snapshot_chunks", side_effect=chunks),
              patch("apps.core.trace_query.signoz.read_model_projection.build_projection", side_effect=lambda s, **kw: s),
              patch("apps.core.trace_query.signoz.read_model_projection.time.sleep")):
            first = worker.iteration()[0]
            for _ in range(3):
                worker.iteration()
        self.assertEqual((first["capacity_busy"], first["seen"], first["alreadyProjected"]), (1, 0, 0))
        self.assertEqual(cursors, ["00", "00", "01", None])
        self.assertEqual(published, ["01", "02"])

    def test_throttled_second_write_keeps_first_receipt(self):
        for pending in (False, True):
            for legacy in (False, True):
                with self.subTest(pending=pending, legacy=legacy):
                    client = MagicMock()
                    client._projection_batch_publish = not legacy
                    client.get.return_value = {"supported": True, "pending_only": pending,
                                               "data": [{"trace_id": t} for t in ("a", "b")]}
                    accepted = []
                    reads = []
                    throttled = False

                    def chunks(client, space_id, ids):
                        reads.append(ids)
                        yield ids, [{"trace_id": t, "source_revision": 1, "row": {"_operation_previews": {}}}
                                    for t in ids]

                    def post(path, *, payload, headers=None):
                        nonlocal throttled
                        self.assertEqual(headers, {"X-AIVision-Require-Dirty": "1"} if pending else None)
                        items = [payload] if legacy else payload["projections"]
                        if any(p["trace_id"] == "b" and "_operation_previews" in p["row"] for p in items):
                            raise TraceQueryServiceError("preview", 3035, reason="invalid_projection_operation_preview")
                        tid = items[0]["trace_id"]
                        if tid == "b" and not throttled:
                            throttled = True
                            raise TraceQueryServiceError("busy", 3037)
                        if pending and tid in accepted:
                            receipt = {"trace_id": tid, "supported": False, "reason": "source_already_projected"}
                        else:
                            accepted.append(tid)
                            receipt = {"trace_id": tid, "supported": True, "published": True, "source_revision": 1}
                        if legacy:
                            return receipt
                        return {"supported": True, "contract": "native-trace-publish-batch-v1", "data": [receipt]}

                    client.post.side_effect = post
                    with (patch("apps.core.trace_query.signoz.read_model_projection._bounded_snapshot_chunks",
                                side_effect=chunks),
                          patch("apps.core.trace_query.signoz.read_model_projection.build_projection",
                                side_effect=lambda s, **kw: s),
                          patch("apps.core.trace_query.signoz.read_model_projection.time.sleep")):
                        counts = project_batch(client, space_id="k", prices=[], limit=2,
                                               pending_after_trace_id="" if pending else None)
                    self.assertEqual(reads, [["a", "b"], ["b"]])
                    self.assertEqual(accepted, ["a", "b"])
                    self.assertEqual((counts["seen"], counts["published"], counts["conflicts"]), (2, 2, 0))
