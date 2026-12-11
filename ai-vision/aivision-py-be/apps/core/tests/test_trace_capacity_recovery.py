"""Ordinary Trace lists must survive a page containing a large-context Trace."""

import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

from django.test import SimpleTestCase, override_settings

from apps.core.tests.test_native_sessions import START, detail, span, usage
from apps.core.trace_query.memory_budget import query_memory_scope
from apps.core.trace_query.signoz.provider import SignozTraceProvider, _SigNozClient
from apps.core.trace_query.types import TraceListQuery, TraceQueryServiceError


PATH = "/api/v1/ai-vision/traces/read-model"


@override_settings(AIVISION_QUERY_MODE="auto")
class TraceCapacityRecoveryTests(SimpleTestCase):
    def setUp(self):
        self.provider = SignozTraceProvider()
        self.space = SimpleNamespace(uuid="space-a", type=2)
        self.params = {
            "from": START // 1000000, "to": START // 1000000 + 60000,
            "agent_uuid": "agent-a", "agent_product": "sdk-agent",
            "fields": ["trace_id", "span_count", "total_tokens", "ioPreview"],
            "limit": 5,
        }
        self.details = [detail("conversation", i, attrs={
            **usage(i + 1, 1, i + 2), "gen_ai.user.id": "alice",
            "gen_ai.input.messages": "hello", "langfuse.trace.tags": ["testing"],
        }) for i in range(3)]
        self.footer_changes = {}
        self.frame_transform = lambda frames: frames
        self.truncate = False
        self.recovery_status = 200
        self.failure_status = 413
        self.calls = []
        self.responses = []
        config = {"endpoint": "https://sig.example.test", "agent_product_filter": "sdk-agent"}
        for patcher in (
            patch.object(self.provider, "_context", return_value=(_SigNozClient(config), config)),
            patch("apps.core.trace_query.signoz.provider.requests.get", side_effect=self.request),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def response(self, status, body=b"", content_type="application/json"):
        response = MagicMock(status_code=status, headers={"Content-Type": content_type})
        response.close.return_value = None
        response.__enter__.return_value = response
        response.__exit__.side_effect = lambda *_: response.close()
        response.iter_content.side_effect = lambda **_: (body[i:i+65536] for i in range(0, len(body), 65536))
        self.responses.append(response)
        return response

    def request(self, url, *, params, **kwargs):
        path = urlsplit(url).path
        self.calls.append((path, params))
        if path == PATH + "/page":
            return self.response(200, b'{"supported":false,"reason":"projection_coverage_stale"}')
        if path in (PATH + "/window", "/api/v1/ai-vision/traces/page"):
            return self.response(self.failure_status)
        if path == PATH + "/recovery":
            self.assertEqual(params, {
                "from": self.params["from"], "to": self.params["to"],
                "space_id": "space-a", "agent_product": "sdk-agent", "agent_uuid": "agent-a",
            })
            if self.recovery_status != 200:
                return self.response(self.recovery_status)
            frames = [{"kind": "span", "traceId": value["traceId"], "span": item}
                      for value in sorted(self.details, key=lambda value: value["traceId"])
                      for item in value["spans"]]
            if not self.truncate:
                frames.append({
                    "kind": "complete", "contract": "native-trace-recovery-v1",
                    "from": self.params["from"], "to": self.params["to"],
                    "space_id": "space-a", "user": "", "agent_product": "sdk-agent", "agent_uuid": "agent-a",
                    "traceCount": len(self.details), "spanCount": sum(len(value["spans"]) for value in self.details),
                    **self.footer_changes,
                })
            body = b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in self.frame_transform(frames))
            return self.response(200, body, "application/x-ndjson")
        self.fail(f"Unexpected request {path}")

    def read(self, **params):
        return self.provider.query_traces(TraceListQuery(self.space, None, {**self.params, **params}))

    def test_large_trace_keeps_list_usable_at_both_page_sizes(self):
        # 360 spans with >24 MiB encoded attributes: a smaller page cannot fix
        # the old whole-Trace response. The stream has small individual records.
        large = self.details[-1]
        large["spans"] = [span(large["traceId"], "conversation", f"large-{i}", second=2,
            parent="large-0" if i else None,
            attrs={**usage(1, 1, 2), "gen_ai.input.messages": "x" * (70 * 1024)}) for i in range(360)]
        for limit in (20, 5):
            with self.subTest(limit=limit), query_memory_scope():
                result = self.read(limit=limit)
            self.assertEqual(result["meta"]["totalItems"], 3)
            self.assertEqual([row["trace_id"] for row in result["data"]], ["trace-2", "trace-1", "trace-0"])
            self.assertEqual(result["data"][0]["span_count"], 360)
            self.assertTrue(result["data"][0]["ioPreview"]["inputTruncated"])
            self.assertLess(len(json.dumps(result)), 10000)
            self.assertEqual(result["meta"]["queryMode"], "streamed_trace_recovery")
            self.assertTrue(result["meta"]["singleSnapshot"])
            self.assertEqual(result["meta"]["timeBoundary"], "fromInclusiveToExclusive")

    def test_recovery_preserves_global_order_filters_facets_and_preview(self):
        self.details[1]["spans"][0]["attributes"]["gen_ai.input.messages"] = "x" * 2000 + " needle"
        result = self.read(keyword="needle", searchType="input", username="alice", orderBy="total_tokens.desc")
        self.assertEqual([row["trace_id"] for row in result["data"]], ["trace-1"])
        self.assertEqual(result["meta"]["totalItems"], 1)
        self.assertEqual(result["facets"]["username"], [{"value": "alice", "count": 1}])
        self.assertEqual(result["facets"]["tags"], [{"value": "testing", "count": 1}])
        self.assertNotIn("needle", result["data"][0]["ioPreview"]["input"])
        page = self.read(orderBy="total_tokens.desc", page=2, limit=1)
        self.assertEqual([row["trace_id"] for row in page["data"]], ["trace-1"])
        self.assertEqual(page["meta"]["totalItems"], 3)
        self.assertEqual(page["meta"]["totalPages"], 3)

    def test_incomplete_or_wrong_scope_never_returns_partial_success(self):
        for changes in ({"spanCount": 99}, {"traceCount": 99}, {"space_id": "foreign"}, {"from": 0}):
            with self.subTest(changes=changes):
                self.footer_changes = changes
                with self.assertRaises(TraceQueryServiceError) as error:
                    self.read()
                self.assertEqual(error.exception.code, 3035)
        self.footer_changes = {}
        self.truncate = True
        with self.assertRaises(TraceQueryServiceError) as error:
            self.read()
        self.assertEqual(error.exception.code, 3035)

    def test_foreign_scope_and_duplicate_span_are_rejected(self):
        original = deepcopy(self.details)
        self.details[0]["spans"].append(deepcopy(self.details[0]["spans"][0]))
        with self.assertRaises(TraceQueryServiceError) as error:
            self.read()
        self.assertEqual(error.exception.code, 3035)
        self.details = original
        self.details[0]["spans"][0]["resource_attributes"]["aivision.space.id"] = "foreign"
        with self.assertRaises(TraceQueryServiceError) as error:
            self.read()
        self.assertEqual(error.exception.code, 3019)

    def test_unsupported_recovery_keeps_capacity_and_busy_does_not_retry(self):
        self.recovery_status = 404
        with self.assertRaises(TraceQueryServiceError) as error:
            self.read()
        self.assertEqual(error.exception.code, 3036)
        self.calls.clear()
        self.failure_status = 429
        with self.assertRaises(TraceQueryServiceError) as error:
            self.read()
        self.assertEqual(error.exception.code, 3037)
        self.assertFalse(any(path == PATH + "/recovery" for path, _ in self.calls))

    def test_stream_rejects_reordered_traces_and_records_after_completion(self):
        for transform in (
            lambda frames: [frames[1], frames[0], *frames[2:]],
            lambda frames: [*frames, frames[0]],
            lambda frames: [{"kind": "trace", "traceId": "trace-0", "spans": self.details[0]["spans"]}, *frames[1:]],
        ):
            with self.subTest(transform=transform):
                self.frame_transform = transform
                with self.assertRaises(TraceQueryServiceError) as error:
                    self.read()
                self.assertEqual(error.exception.code, 3035)

    def test_scope_and_window_validation_precede_filtering(self):
        original = deepcopy(self.details)
        self.details[0]["spans"][0]["start_time_unix_nano"] = str(START - 1)
        with self.assertRaises(TraceQueryServiceError) as error:
            self.read(trace_id="trace-1")
        self.assertEqual(error.exception.code, 3035)
        self.details = deepcopy(original)
        self.details[0]["spans"][0]["resource_attributes"]["aivision.agent.id"] = "agent-b"
        result = self.read()
        self.assertEqual(result["meta"]["totalItems"], 2)
        self.assertEqual([row["trace_id"] for row in result["data"]], ["trace-2", "trace-1"])
        child = deepcopy(original[0]["spans"][0])
        child["span_id"] = "mixed-agent-child"
        self.details[0]["spans"].append(child)
        with self.assertRaises(TraceQueryServiceError) as error:
            self.read()
        self.assertEqual(error.exception.code, 3035)

    def test_raw_mode_does_not_recover_and_stream_obeys_request_budget(self):
        with override_settings(AIVISION_QUERY_MODE="raw"):
            with self.assertRaises(TraceQueryServiceError) as error:
                self.read()
        self.assertEqual(error.exception.code, 3036)
        self.assertFalse(any(path == PATH + "/recovery" for path, _ in self.calls))
        with query_memory_scope(max_bytes=500):
            with self.assertRaises(TraceQueryServiceError) as error:
                self.read()
        self.assertEqual(error.exception.code, 3036)
        self.assertTrue(all(response.close.called for response in self.responses))
