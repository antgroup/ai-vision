import io
import json
from unittest.mock import patch

import requests
from urllib3.response import HTTPResponse
from django.test import SimpleTestCase, override_settings

from apps.core.trace_query.signoz.provider import _SigNozClient
from apps.core.trace_query.types import TraceQueryServiceError


def response(body, headers=None, status=200):
    result = requests.Response()
    result.status_code = status
    result.headers.update(headers or {})
    result.raw = HTTPResponse(body=io.BytesIO(body), preload_content=False)
    return result


@override_settings(AIVISION_TRACE_RESPONSE_MAX_BYTES=1024)
class TraceResponseMemoryTests(SimpleTestCase):
    def test_large_response_rejected_without_content_length(self):
        with self.assertRaises(TraceQueryServiceError) as raised:
            _SigNozClient._decode(response(json.dumps({'value': 'x' * 2048}).encode()))
        self.assertEqual(raised.exception.code, 3036)

    def test_declared_large_response_is_not_read(self):
        raw = response(b'', {'Content-Length': '2048'})
        with patch.object(raw, 'iter_content', side_effect=AssertionError('body read')):
            with self.assertRaises(TraceQueryServiceError):
                _SigNozClient._decode(raw)

    def test_small_response_keeps_exact_int64_and_closes(self):
        raw = response(b'{"status":"success","data":{"id":1790985600000000001}}')
        self.assertEqual(_SigNozClient._decode(raw), {'id': 1790985600000000001})
        self.assertTrue(raw.raw.closed)

    def test_old_provider_recovery_budget_is_capacity_error(self):
        body = {"status": "error", "error": {"code": "invalid_input", "message":
            "complete recovery window exceeds resource bound (512 MiB source); narrow the time range"}}
        raw = response(json.dumps(body).encode(), status=400)
        with self.assertRaises(TraceQueryServiceError) as raised:
            _SigNozClient._decode(raw)
        self.assertEqual(raised.exception.code, 3036)
        self.assertIn("narrow the time range", str(raised.exception))
        self.assertTrue(raw.raw.closed)

    def test_arbitrary_400_and_oversized_error_are_not_capacity_errors(self):
        for body in (b'{"error":{"code":"invalid_input","message":"invalid filter"}}',
                     b'not json', b'[]', b'x' * 9000):
            with self.subTest(body_length=len(body)):
                raw = response(body, status=400)
                with self.assertRaises(requests.HTTPError):
                    _SigNozClient._decode(raw)
                self.assertTrue(raw.raw.closed)

    def test_http_failure_closes_response(self):
        raw = response(b'error', status=500)
        with self.assertRaises(requests.HTTPError):
            _SigNozClient._decode(raw)
        self.assertTrue(raw.raw.closed)

    def test_busy_response_preserves_upstream_retry_after_only_when_present(self):
        for retry_after in ('7', 'Tue, 15 Dec 2026 00:01:05 GMT'):
            with self.subTest(retry_after=retry_after):
                raw = response(b'', {'Retry-After': retry_after}, status=429)
                with self.assertRaises(TraceQueryServiceError) as raised:
                    _SigNozClient._decode(raw)
                self.assertEqual(raised.exception.code, 3037)
                self.assertEqual(raised.exception.retry_after, retry_after)
                self.assertTrue(raised.exception.retry_after_from_upstream)
                self.assertEqual(raised.exception.public_retry_after(), retry_after)
                self.assertTrue(raw.raw.closed)

        raw = response(b'', status=429)
        with self.assertRaises(TraceQueryServiceError) as raised:
            _SigNozClient._decode(raw)
        self.assertEqual(raised.exception.code, 3037)
        self.assertIsNone(raised.exception.retry_after)
        self.assertIsNone(raised.exception.public_retry_after())
        self.assertTrue(raw.raw.closed)

        capacity = response(b'', {'Retry-After': '7'}, status=413)
        with self.assertRaises(TraceQueryServiceError) as raised:
            _SigNozClient._decode(capacity)
        self.assertEqual(raised.exception.code, 3036)
        self.assertIsNone(raised.exception.reason)
        self.assertEqual(raised.exception.details, {})
        self.assertIsNone(raised.exception.public_retry_after())
        self.assertTrue(capacity.raw.closed)

    def test_413_extracts_safe_capacity_reasons_and_budget_details(self):
        cases = (
            (
                {"status": "error", "error": {"code": "resource_exhausted", "message": "page and facets exceed 24 MiB encoded budget"}},
                "page_encoded_limit",
                {"limit_bytes": 24 * 1024 * 1024},
            ),
            (
                {
                    "status": "error",
                    "error": {
                        "code": "resource_exhausted",
                        "message": "complete recovery window exceeds resource bound (50000 Traces, 500000 spans, 512 MiB source, 16 MiB per span)",
                    },
                },
                "window_source_limit",
                {
                    "limit_bytes": 512 * 1024 * 1024,
                    "limit_traces": 50000,
                    "limit_spans": 500000,
                    "limit_span_bytes": 16 * 1024 * 1024,
                },
            ),
            (
                {
                    "status": "error",
                    "error": {
                        "reason": "source_trace_payload_limit",
                        "message": "single trace exceeds 128 MiB payload limit",
                    },
                },
                "single_trace_limit",
                {"limit_bytes": 128 * 1024 * 1024},
            ),
            (
                {
                    "status": "error",
                    "error": {
                        "reason": "span_payload_limit",
                        "message": "single span exceeds 16 MiB payload limit",
                    },
                },
                "single_span_limit",
                {"limit_bytes": 16 * 1024 * 1024},
            ),
        )
        for body, expected_reason, expected_details in cases:
            with self.subTest(reason=expected_reason):
                raw = response(json.dumps(body).encode(), status=413)
                with self.assertRaises(TraceQueryServiceError) as raised:
                    _SigNozClient._decode(raw)
                self.assertEqual(raised.exception.code, 3036)
                self.assertEqual(raised.exception.reason, expected_reason)
                self.assertEqual(raised.exception.details, expected_details)
                self.assertEqual(
                    raised.exception.public_data(),
                    {**expected_details, "reason": expected_reason},
                )
                self.assertTrue(raw.raw.closed)

    def test_413_error_body_is_bounded_and_never_leaks_upstream_secrets(self):
        sensitive = (
            "https://admin:topsecret@signoz.internal:8080/query "
            "SELECT * FROM signoz_traces WHERE space_id = 'secret-space'"
        )
        raw = response(
            json.dumps(
                {
                    "status": "error",
                    "error": {
                        "code": "payload_too_large",
                        "message": f"complete recovery window exceeds resource bound (512 MiB source) {sensitive}",
                        "details": {
                            "limit_bytes": 536870912,
                            "sql": sensitive,
                            "url": sensitive,
                            "invalid_bool": True,
                        },
                    },
                }
            ).encode(),
            status=413,
        )
        with self.assertRaises(TraceQueryServiceError) as raised:
            _SigNozClient._decode(raw)
        self.assertEqual(raised.exception.code, 3036)
        self.assertEqual(raised.exception.reason, "window_source_limit")
        self.assertEqual(raised.exception.details, {"limit_bytes": 536870912})
        serialized = json.dumps(
            {"message": raised.exception.message, "data": raised.exception.public_data()}
        )
        for leaked in ("topsecret", "signoz.internal", "SELECT", "secret-space"):
            self.assertNotIn(leaked, serialized)
        self.assertTrue(raw.raw.closed)

        oversized = response(
            json.dumps(
                {
                    "error": {
                        "reason": "page_encoded_limit",
                        "padding": "x" * 9000,
                    }
                }
            ).encode(),
            status=413,
        )
        with self.assertRaises(TraceQueryServiceError) as raised:
            _SigNozClient._decode(oversized)
        self.assertEqual(raised.exception.code, 3036)
        self.assertIsNone(raised.exception.reason)
        self.assertEqual(raised.exception.details, {})
        self.assertTrue(oversized.raw.closed)

    def test_413_error_body_reader_strictly_caps_reads_at_8_kib(self):
        class CountingBytesIO(io.BytesIO):
            def __init__(self, data: bytes):
                super().__init__(data)
                self.bytes_read = 0

            def read(self, size: int = -1) -> bytes:
                chunk = super().read(size)
                self.bytes_read += len(chunk)
                return chunk

        # 99,999-byte fixture without Content-Length: reads at most 8,192 bytes and skips parsing.
        large_payload = json.dumps(
            {"error": {"reason": "page_encoded_limit", "padding": "x" * 99940}}
        ).encode()
        self.assertGreater(len(large_payload), 99000)
        buf = CountingBytesIO(large_payload)
        raw = response(b"", status=413)
        raw.raw = HTTPResponse(body=buf, preload_content=False)
        with self.assertRaises(TraceQueryServiceError) as raised:
            _SigNozClient._decode(raw)
        self.assertEqual(raised.exception.code, 3036)
        self.assertIsNone(raised.exception.reason)
        self.assertLessEqual(buf.bytes_read, 8192)
        self.assertTrue(raw.raw.closed)

        # Declared Content-Length > 8 KiB without Content-Encoding skips reading altogether.
        buf_declared = CountingBytesIO(large_payload)
        raw_declared = response(
            b"",
            headers={"Content-Length": str(len(large_payload))},
            status=413,
        )
        raw_declared.raw = HTTPResponse(body=buf_declared, preload_content=False)
        with self.assertRaises(TraceQueryServiceError) as raised:
            _SigNozClient._decode(raw_declared)
        self.assertEqual(raised.exception.code, 3036)
        self.assertIsNone(raised.exception.reason)
        self.assertEqual(buf_declared.bytes_read, 0)
        self.assertTrue(raw_declared.raw.closed)

        # Exact 8,192-byte valid JSON error body parses cleanly.
        prefix = b'{"error":{"reason":"page_encoded_limit","padding":"'
        suffix = b'"}}'
        exact_payload = prefix + (b"a" * (8192 - len(prefix) - len(suffix))) + suffix
        self.assertEqual(len(exact_payload), 8192)
        buf_exact = CountingBytesIO(exact_payload)
        raw_exact = response(b"", status=413)
        raw_exact.raw = HTTPResponse(body=buf_exact, preload_content=False)
        with self.assertRaises(TraceQueryServiceError) as raised:
            _SigNozClient._decode(raw_exact)
        self.assertEqual(raised.exception.code, 3036)
        self.assertEqual(raised.exception.reason, "page_encoded_limit")
        self.assertEqual(buf_exact.bytes_read, 8192)
        self.assertTrue(raw_exact.raw.closed)

    def test_413_distinguishes_metadata_window_encoded_page_and_single_trace_outline(self):
        client = _SigNozClient({"endpoint": "https://fixture.invalid"})
        cases = (
            (
                "/api/v1/ai-vision/traces/page",
                {"page": 1, "limit": 20},
                {
                    "status": "error",
                    "error": {
                        "code": "payload_too_large",
                        "message": "trace page exceeds resource budget: metadata window exceeds 200000 spans, 16 MiB metadata or 64 KiB per span; narrow the time range",
                    },
                },
                "window_source_limit",
                {
                    "limit_spans": 200000,
                    "limit_bytes": 16 * 1024 * 1024,
                    "limit_span_bytes": 64 * 1024,
                },
            ),
            (
                "/api/v1/ai-vision/traces/page",
                {"page": 1, "limit": 20},
                {
                    "status": "error",
                    "error": {
                        "code": "payload_too_large",
                        "message": "trace page exceeds resource budget: page and facets exceed 24 MiB encoded budget; reduce page size or narrow the time range",
                    },
                },
                "page_encoded_limit",
                {"limit_bytes": 24 * 1024 * 1024},
            ),
            (
                "/api/v1/ai-vision/traces/page",
                {"page": 1, "limit": 20},
                {
                    "status": "error",
                    "error": {
                        "code": "payload_too_large",
                        "message": "trace page exceeds resource budget: decoded page exceeds 24 MiB encoded budget; reduce page size or narrow the time range",
                    },
                },
                "page_encoded_limit",
                {"limit_bytes": 24 * 1024 * 1024},
            ),
            (
                "/api/v1/ai-vision/traces/00000000000000000000000000000027",
                {"view": "outline"},
                {
                    "status": "error",
                    "error": {
                        "code": "payload_too_large",
                        "message": "complete recovery window exceeds response byte budget; narrow the time range",
                    },
                },
                "single_trace_limit",
                {},
            ),
            (
                "/api/v1/ai-vision/traces/00000000000000000000000000000027",
                {"view": "preview"},
                {
                    "status": "error",
                    "error": {
                        "code": "payload_too_large",
                        "message": "complete recovery window exceeds response byte budget; narrow the time range",
                    },
                },
                "single_trace_limit",
                {},
            ),
            (
                "/api/v1/ai-vision/traces/00000000000000000000000000000027",
                {"view": "outline"},
                {
                    "status": "error",
                    "error": {
                        "code": "payload_too_large",
                        "message": "single span exceeds 16 MiB payload limit",
                    },
                },
                "single_span_limit",
                {"limit_bytes": 16 * 1024 * 1024},
            ),
            (
                "/api/v1/ai-vision/traces/read-model/window",
                {"from": 1, "to": 2},
                {
                    "status": "error",
                    "error": {
                        "code": "payload_too_large",
                        "message": "complete recovery window exceeds response byte budget; narrow the time range",
                    },
                },
                "window_source_limit",
                {},
            ),
        )
        for path, params, body, expected_reason, expected_details in cases:
            with self.subTest(path=path, view=params.get("view"), reason=expected_reason):
                raw = response(json.dumps(body).encode(), status=413)
                with patch(
                    "apps.core.trace_query.signoz.provider.requests.get",
                    return_value=raw,
                ):
                    with self.assertRaises(TraceQueryServiceError) as raised:
                        client.get(path, params=params)
                self.assertEqual(raised.exception.code, 3036)
                self.assertEqual(raised.exception.reason, expected_reason)
                self.assertEqual(raised.exception.details, expected_details)
                self.assertTrue(raw.raw.closed)

        # Legacy 400 recovery budget error on a single trace outline also attributes to single_trace_limit.
        raw_400 = response(
            json.dumps(
                {
                    "status": "error",
                    "error": {
                        "code": "invalid_input",
                        "message": "complete recovery window exceeds response byte budget; narrow the time range",
                    },
                }
            ).encode(),
            status=400,
        )
        with patch(
            "apps.core.trace_query.signoz.provider.requests.get",
            return_value=raw_400,
        ):
            with self.assertRaises(TraceQueryServiceError) as raised:
                client.get(
                    "/api/v1/ai-vision/traces/00000000000000000000000000000027",
                    params={"view": "outline"},
                )
        self.assertEqual(raised.exception.code, 3036)
        self.assertEqual(raised.exception.reason, "single_trace_limit")
        self.assertTrue(raw_400.raw.closed)

    def test_429_extracts_known_busy_reason_and_keeps_retry_after(self):
        raw = response(
            json.dumps(
                {"error": {"reason": "concurrency_limit", "message": "query concurrency limit reached"}}
            ).encode(),
            {"Retry-After": "4"},
            status=429,
        )
        with self.assertRaises(TraceQueryServiceError) as raised:
            _SigNozClient._decode(raw)
        self.assertEqual(raised.exception.code, 3037)
        self.assertEqual(raised.exception.reason, "query_capacity_busy")
        self.assertEqual(raised.exception.public_data(), {"reason": "query_capacity_busy"})
        self.assertEqual(raised.exception.public_retry_after(), "4")
        self.assertTrue(raw.raw.closed)

@override_settings(AIVISION_TRACE_QUERY_CONCURRENCY=1, AIVISION_TRACE_REQUEST_MAX_BYTES=100)
class TraceAdmissionTests(SimpleTestCase):
    def test_slot_covers_rendering_until_response_close(self):
        from django.http import HttpResponse
        from apps.core.trace_query.memory_budget import TraceQueryMemoryMiddleware, admit_query

        def view(request):
            admit_query()
            return HttpResponse('rendered')

        middleware = TraceQueryMemoryMiddleware(view)
        first = middleware(object())
        try:
            with self.assertRaises(TraceQueryServiceError) as error:
                middleware(object())
            self.assertEqual(error.exception.code, 3037)
        finally:
            first.close()
        second = middleware(object())
        second.close()
        second.close()  # cleanup is idempotent

    def test_cumulative_bytes_and_failed_requests_release_slot(self):
        from apps.core.trace_query.memory_budget import TraceQueryMemoryMiddleware, admit_query, consume_bytes

        def failing_view(request):
            admit_query()
            consume_bytes(60)
            consume_bytes(60)

        for _ in range(2):
            with self.assertRaises(TraceQueryServiceError) as error:
                TraceQueryMemoryMiddleware(failing_view)(object())
            self.assertEqual(error.exception.code, 3036)

    def test_control_plane_requests_do_not_take_a_slot(self):
        from django.http import HttpResponse
        from apps.core.trace_query.memory_budget import TraceQueryMemoryMiddleware
        middleware = TraceQueryMemoryMiddleware(lambda request: HttpResponse('ok'))
        first, second = middleware(object()), middleware(object())
        first.close()
        second.close()

@override_settings(AIVISION_TRACE_RESPONSE_MAX_BYTES=1024)
class TraceStreamingEdgeTests(SimpleTestCase):
    def test_external_call_metrics_include_stream_consumption_and_failures(self):
        from apps.core import metrics

        for method in ('get', 'post'):
            for failure in (False, True):
                with self.subTest(method=method, failure=failure):
                    clock = [0.0]
                    durations, errors = [], []

                    class DelayedBody(io.BytesIO):
                        def read(self, *args, **kwargs):
                            clock[0] += 2.0
                            if failure:
                                raise OSError('upstream body interrupted')
                            return super().read(*args, **kwargs)

                    raw = response(b'{}')
                    raw.raw = HTTPResponse(body=DelayedBody(b'{}'), preload_content=False)
                    client = _SigNozClient({'endpoint': 'https://fixture.invalid'})
                    with patch(f'apps.core.trace_query.signoz.provider.requests.{method}', return_value=raw), \
                         patch.object(metrics.time, 'monotonic', side_effect=lambda: clock[0]), \
                         patch.object(metrics.external_call_duration, 'record', side_effect=lambda value, attrs: durations.append((value, attrs))), \
                         patch.object(metrics.external_call_errors, 'add', side_effect=lambda value, attrs: errors.append((value, attrs))):
                        if failure:
                            with self.assertRaises(requests.exceptions.ChunkedEncodingError):
                                getattr(client, method)('/page', **({'payload': {}} if method == 'post' else {}))
                        else:
                            self.assertEqual(getattr(client, method)('/page', **({'payload': {}} if method == 'post' else {})), {})
                    self.assertEqual(len(durations), 1)
                    self.assertGreaterEqual(durations[0][0], 2.0)
                    self.assertEqual(durations[0][1]['status'], 'error' if failure else 'success')
                    self.assertEqual(sum(value for value, _ in errors), 1 if failure else 0)
                    self.assertTrue(raw.raw.closed)

    def test_gzip_is_limited_by_decoded_bytes(self):
        import gzip
        body = gzip.compress(json.dumps({'value': 'x' * 10000}).encode())
        raw = response(body, {'Content-Encoding': 'gzip', 'Content-Length': str(len(body))})
        raw.raw.headers['Content-Encoding'] = 'gzip'
        with self.assertRaises(TraceQueryServiceError) as error:
            _SigNozClient._decode(raw)
        self.assertEqual(error.exception.code, 3036)
        self.assertTrue(raw.raw.closed)

    def test_small_declared_length_cannot_bypass_decoded_limit(self):
        with self.assertRaises(TraceQueryServiceError):
            _SigNozClient._decode(response(b'{"value":"' + b'x' * 2048 + b'"}', {'Content-Length': '10'}))

    def test_get_and_post_request_streaming(self):
        client = _SigNozClient({'endpoint': 'https://fixture.invalid'})
        for method in ('get', 'post'):
            with patch(f'apps.core.trace_query.signoz.provider.requests.{method}', return_value=response(b'{}')) as request:
                getattr(client, method)('/page', **({'payload': {}} if method == 'post' else {}))
            self.assertIs(request.call_args.kwargs['stream'], True)

class BackgroundProjectionMemoryTests(SimpleTestCase):
    @override_settings(AIVISION_TRACE_PROJECTION_MAX_BYTES=100)
    def test_snapshot_recovery_shares_a_background_budget(self):
        from apps.core.trace_query.memory_budget import consume_bytes
        from apps.core.trace_query.signoz.read_model_projection import project_batch
        from unittest.mock import Mock
        client = Mock()
        client._projection_batch_sources = False
        client.get.side_effect = lambda path, params: (
            {'supported': True, 'data': [{'trace_id': 'a'}, {'trace_id': 'b'}]}
            if path.endswith('/dirty') else {'trace_id': params['trace_id'], 'supported': True})
        observed = []
        def recovery(client, space, identifier, snapshot):
            consume_bytes(60)
            observed.append(identifier)
            return snapshot
        with patch('apps.core.trace_query.signoz.read_model_projection._recover_source', side_effect=recovery), \
             patch('apps.core.trace_query.signoz.read_model_projection.build_projection', side_effect=lambda *a, **k: {'trace_id': a[0]['trace_id'], 'row': {}, 'source_revision': 1}), \
             patch('apps.core.trace_query.signoz.read_model_projection._publish_chunk', side_effect=lambda c, payloads, sizes: [{'supported': True, 'published': True, 'source_revision': 1} for _ in payloads]):
            result = project_batch(client, space_id='space', prices=[])
        self.assertEqual(result['published'], 2)
        # The combined 120-byte load must stop, drop references and retry bounded
        # halves; merely limiting individual HTTP responses would yield a,b once.
        self.assertEqual(observed, ['a', 'a', 'b'])

    @override_settings(AIVISION_TRACE_PROJECTION_MAX_BYTES=100)
    def test_oversized_source_stays_dirty_without_starving_next_trace(self):
        from apps.core.trace_query.memory_budget import consume_bytes
        from apps.core.trace_query.signoz.read_model_projection import project_batch, ProjectionDeferred
        from unittest.mock import Mock
        client = Mock()
        client._projection_batch_sources = False
        client.get.side_effect = lambda path, params: (
            {'supported': True, 'data': [{'trace_id': 'a'}, {'trace_id': 'b'}]}
            if path.endswith('/dirty') else {'trace_id': params['trace_id'], 'supported': True})
        def recovery(client, space, identifier, snapshot):
            consume_bytes(120 if identifier == 'a' else 20)
            return snapshot
        def build(snapshot, **kwargs):
            if snapshot.get('supported') is False:
                raise ProjectionDeferred(snapshot['reason'])
            return {'trace_id': snapshot['trace_id'], 'row': {}, 'source_revision': 1}
        with patch('apps.core.trace_query.signoz.read_model_projection._recover_source', side_effect=recovery), \
             patch('apps.core.trace_query.signoz.read_model_projection.build_projection', side_effect=build), \
             patch('apps.core.trace_query.signoz.read_model_projection._publish_chunk', side_effect=lambda c, payloads, sizes: [{'supported': True, 'published': True, 'source_revision': 1} for _ in payloads]):
            result = project_batch(client, space_id='space', prices=[], limit=2)
        self.assertEqual((result['seen'], result['deferred'], result['published']), (2, 1, 1))
        self.assertEqual(result['afterTraceId'], 'b')

    @override_settings(AIVISION_TRACE_PROJECTION_MAX_BYTES=6500)
    def test_real_fragment_decoding_is_bounded_across_background_traces(self):
        import base64
        from apps.core.trace_query.signoz.read_model_projection import project_batch
        source_reads, published = [], []
        def get(url, *, params, **kwargs):
            if url.endswith('/dirty'):
                data = {'supported': True, 'data': [{'trace_id': 'a'}, {'trace_id': 'b'}]}
            elif url.endswith('/batch-snapshot'):
                data = {'supported': True, 'contract': 'native-trace-source-batch-v1', 'data': [
                    {'supported': False, 'reason': 'source_snapshot_outside_batch_bounds', 'trace_id': identifier}
                    for identifier in json.loads(params['trace_ids'])]}
            else:
                self.assertTrue(url.endswith('/source-page'))
                identifier = params['trace_id']
                source_reads.append(identifier)
                span = {'trace_id': identifier, 'span_id': 'span', 'name': 'root', 'kind': 'internal',
                        'status_code': 1, 'start_time_unix_nano': '1790985600000000000',
                        'end_time_unix_nano': '1790985600001000000',
                        'resource_attributes': json.dumps({'aivision.space.id': 'space', 'aivision.agent.id': 'agent'}),
                        'attributes': json.dumps({'gen_ai.input.messages': 'x' * 2000}),
                        'payload': '{}', 'events': '[]', 'links': '[]'}
                encoded = json.dumps(span).encode()
                data = dict(supported=True, contract='native-trace-source-pages-v1', trace_id=identifier,
                            source_revision=3, maintenance_generation=7, source_user_id='owner',
                            source_agent_product='product', scope_valid=True, span_count=1, source_bytes=len(encoded),
                            min_timestamp='1790985600000000000', max_timestamp='1790985600000000000',
                            page_byte_limit=2 << 20, trace_byte_limit=128 << 20, complete=True, next_cursor='',
                            fragments=[{'span_id': 'span', 'offset': 0, 'total_bytes': len(encoded),
                                        'data_base64': base64.b64encode(encoded).decode()}])
            return response(json.dumps(data).encode())
        def post(url, *, json, **kwargs):
            entries = json['projections']
            published.extend(p['trace_id'] for p in entries)
            return response(__import__('json').dumps({'supported': True, 'contract': 'native-trace-publish-batch-v1',
                'data': [{'trace_id': p['trace_id'], 'supported': True, 'published': True, 'source_revision': 3} for p in entries]}).encode())
        with patch('apps.core.trace_query.signoz.provider.requests.get', side_effect=get), \
             patch('apps.core.trace_query.signoz.provider.requests.post', side_effect=post):
            result = project_batch(_SigNozClient({'endpoint': 'https://fixture.invalid'}), space_id='space', prices=[])
        self.assertEqual(result['published'], 2)
        self.assertEqual(published, ['a', 'b'])
        # Complete and release each paged Trace before reading the next.
        self.assertEqual(source_reads, ['a', 'b'])
