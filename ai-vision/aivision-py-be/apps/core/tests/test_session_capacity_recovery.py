"""Verify canonical Session queries against bounded SigNoz recovery streams."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch
from urllib.parse import urlsplit

from django.test import SimpleTestCase, override_settings

from apps.core import metrics
from apps.core.tests.test_native_sessions import START, detail, span, usage
from apps.core.trace_query.memory_budget import query_memory_scope
from apps.core.trace_query.signoz import session_recovery
from apps.core.trace_query.signoz.provider import SignozTraceProvider, _SigNozClient
from apps.core.trace_query.types import (
    SessionDetailQuery,
    SessionIOBatchQuery,
    SessionListQuery,
    SessionUsageBatchQuery,
    TraceQueryServiceError,
)


READ_MODEL = "/api/v1/ai-vision/traces/read-model"
RECOVERY_METRIC_ATTRS = {"service": "signoz", "operation": READ_MODEL + "/sessions/recovery"}


@override_settings(AIVISION_QUERY_MODE="auto")
class SessionCapacityRecoveryTests(SimpleTestCase):
    def setUp(self):
        self.provider = SignozTraceProvider()
        self.space = SimpleNamespace(uuid="space-a", type=2)
        self.params = {
            "session_semantics": "canonical-trace-v1",
            "agent_uuid": "agent-a",
            "agent_product": "sdk-agent",
            "from": START // 1000000,
            "to": START // 1000000 + 60000,
        }
        first = detail("conversation", 0, attrs={
            **usage(4, 1, 5), "gen_ai.user.id": "alice", "langfuse.trace.tags": ["testing"],
            "langfuse.trace.input": [{"content": "中文" * 600 + " exact marker"}],
        })
        second = detail(None, 1, attrs={**usage(6, 2, 8), "langfuse.trace.output": "last output"})
        second["spans"].append(span(
            "trace-1", None, "child-alias", second=1, parent="span-1", kind="TOOL",
            attrs={"gen_ai.conversation.id": "conversation"},
        ))
        other = detail("other", 2, attrs=usage(10, 1, 11))
        other["spans"].append(span(
            "trace-2", "conversation", "other-alias", second=2, parent="span-2", kind="TOOL",
        ))
        self.details = [first, second, other]
        self.frames = [dict(kind="trace", **value) for value in self.details]
        self.footer = {
            "kind": "complete",
            "contract": "native-session-recovery-v1",
            "from": self.params["from"],
            "to": self.params["to"],
            "space_id": "space-a",
            "user": "",
            "agent_product": "sdk-agent",
            "agent_uuid": "agent-a",
            "traceCount": len(self.details),
            "spanCount": sum(len(value["spans"]) for value in self.details),
        }
        self.footer_scope = dict(self.footer)
        self.session_page_body = b'{"supported":false,"reason":"projection_coverage_stale"}'
        self.window_status = 413
        self.window_body = b""
        self.window_requests = []
        self.recovery_status = 200
        self.recovery_filters = []
        self.stream_responses = []
        config = {"endpoint": "https://sig.example.test", "agent_product_filter": "sdk-agent"}
        patchers = [
            patch.object(self.provider, "_context", return_value=(_SigNozClient(config), config)),
            patch("apps.core.trace_query.signoz.provider.requests.get", side_effect=self.request),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def response(status, raw=b"", content_type="application/json"):
        response = MagicMock(status_code=status, headers={"Content-Type": content_type})
        response.close.return_value = None
        response.__enter__.return_value = response
        response.__exit__.side_effect = lambda *_: response.close()
        # Exercise incremental parsing across frame and UTF-8 boundaries.
        response.iter_content.side_effect = lambda **_: (raw[i:i+41] for i in range(0, len(raw), 41))
        return response

    def request(self, url, *, params, **kwargs):
        action = urlsplit(url).path.removeprefix(READ_MODEL)
        if action == "/capabilities":
            return self.response(404)
        if action == "/sessions/page":
            return self.response(200, self.session_page_body)
        if action in ("/window", "/metrics-window"):
            self.window_requests.append(action)
            return self.response(self.window_status, self.window_body)
        if action == "/sessions/recovery":
            for key in ("space_id", "agent_uuid", "agent_product", "from", "to"):
                self.assertEqual(params[key], self.footer_scope[key])
            self.assertNotIn("username", params)
            if self.recovery_status != 200:
                return self.response(self.recovery_status)
            sessions = params.get("session_id", [])
            self.assertEqual(
                sessions, list(dict.fromkeys(sessions)),
                "SigNoz recovery rejects duplicate session_id values",
            )
            self.recovery_filters.append(sessions)
            footer = {**self.footer, "sessionIds": sessions} if sessions and self.footer is not None else self.footer
            frames = self.frames + ([footer] if footer is not None else [])
            raw = "".join(json.dumps(frame, ensure_ascii=False) + "\n" for frame in frames).encode()
            response = self.response(200, raw, "application/x-ndjson")
            self.stream_responses.append(response)
            return response
        self.fail(f"Unexpected SigNoz request {url}")

    def read_page(self, **params):
        return self.provider.list_sessions(SessionListQuery(self.space, None, {**self.params, **params}))

    def test_recovery_pages_match_raw_with_totals_facets_and_previews(self):
        recovered = [self.read_page(page=page, limit=1) for page in (1, 2)]
        with override_settings(AIVISION_QUERY_MODE="raw"), patch(
            "apps.core.trace_query.signoz.snapshot_window.query_snapshot_window", return_value=None,
        ), patch.object(self.provider, "collect_traces", return_value={"data": self.details, "meta": {"complete": True}}):
            raw = [self.read_page(page=page, limit=1) for page in (1, 2)]
        for a, b in zip(raw, recovered):
            self.assertEqual(a["data"], b["data"])
            self.assertEqual(a["facets"], b["facets"])
            self.assertEqual(b["meta"]["totalItems"], 2)
            self.assertEqual(b["meta"]["totalPages"], 2)
        self.assertEqual([page["data"][0]["session_id"] for page in recovered], ["other", "conversation"])
        self.assertEqual(recovered[1]["data"][0]["matched_trace_ids"], ["trace-0", "trace-1"])
        self.assertEqual(len(self.stream_responses), 2)
        for response in self.stream_responses:
            response.close.assert_called_once()

    def test_recovery_matches_full_content_but_keeps_unmatched_turns(self):
        selected = self.read_page(username="alice", keyword="exact marker", searchType="input")
        self.assertEqual(len(selected["data"]), 1)
        row = selected["data"][0]
        self.assertEqual(row["matched_trace_ids"], ["trace-0"])
        self.assertEqual(row["trace_count"], 2)
        self.assertEqual(row["total_tokens"], 13)
        self.assertTrue(row["ioPreview"]["inputTruncated"])
        self.assertNotIn("exact marker", row["ioPreview"]["input"])

    def test_detail_usage_and_io_recover_only_canonical_members(self):
        detail_query = SessionDetailQuery(self.space, None, self.params, "conversation")
        usage_query = SessionUsageBatchQuery(self.space, None, self.params, ["conversation"])
        io_query = SessionIOBatchQuery(self.space, None, self.params, ["conversation"])
        value = self.provider.get_session_detail(detail_query)
        self.assertEqual(value["traceIds"], ["trace-0", "trace-1"])
        self.assertEqual(value["timeRange"], {key: str(self.params[key]) for key in ("from", "to")})
        self.assertEqual(value["usage"]["totalTokens"], 13)
        self.assertEqual(self.provider.get_session_usage_batch(usage_query)["data"], [value["usage"]])
        io = self.provider.get_session_io_batch(io_query)["data"][0]
        self.assertEqual(io["inputSource"]["traceId"], "trace-0")
        self.assertEqual(io["outputSource"]["traceId"], "trace-1")
        self.assertEqual(io["inputValue"], self.details[0]["spans"][0]["attributes"]["langfuse.trace.input"])
        self.assertEqual(io["outputValue"], "last output")
        self.assertEqual(self.recovery_filters, [["conversation"]] * 3)

    def test_io_recovery_deduplicates_session_ids_in_request_order(self):
        ids = ["other", "conversation", "other", "conversation"]
        query = SessionIOBatchQuery(self.space, None, self.params, ids)

        result = self.provider.get_session_io_batch(query)

        self.assertEqual(self.recovery_filters, [["other", "conversation"]])
        self.assertEqual([item["id"] for item in result["data"]], ["other", "conversation"])
        self.assertEqual(result["data"][1]["outputValue"], "last output")

    def test_incomplete_or_wrong_scope_stream_never_returns_a_page(self):
        valid = self.footer
        for footer in (None, {**valid, "space_id": "space-b"}, {**valid, "user": "other"},
                       {**valid, "from": valid["from"] + 1}, {**valid, "traceCount": 99}):
            with self.subTest(footer=footer):
                self.footer = footer
                with self.assertRaises(TraceQueryServiceError) as error:
                    self.read_page()
                self.assertEqual(error.exception.code, 3035)
        for response in self.stream_responses:
            response.close.assert_called_once()

    def test_older_data_plane_keeps_original_capacity_response(self):
        self.recovery_status = 404
        with self.assertRaises(TraceQueryServiceError) as error:
            self.read_page()
        self.assertEqual(error.exception.code, 3036)

    def test_recovery_metrics_report_stream_outcomes(self):
        valid_frames, valid_footer = self.frames, self.footer
        for status, http_status, frames, footer, code in (
            ("capacity", 200, [valid_frames[0], {"kind": "error", "code": "capacity"}], None, 3036),
            ("invalid", 200, [*valid_frames, valid_footer, valid_frames[0]], None, 3035),
            ("unsupported", 404, valid_frames, valid_footer, 3036),
        ):
            with (
                self.subTest(status=status),
                patch.object(metrics, "external_call_duration") as durations,
                patch.object(metrics, "external_call_errors") as errors,
            ):
                self.recovery_status, self.frames, self.footer = http_status, frames, footer
                with self.assertRaises(TraceQueryServiceError) as error:
                    self.read_page()
                self.assertEqual(error.exception.code, code)
                self.assertEqual(self.recovery_metric_samples(durations), [status])
                self.assertEqual(self.recovery_metric_errors(errors), int(status != "unsupported"))

    def test_recovery_metrics_exclude_session_projection_time(self):
        now = 0.0
        project_trace = session_recovery.NativeTraceWindow

        def request(url, **kwargs):
            nonlocal now
            if url.endswith("/sessions/recovery"):
                now += 0.25
            return self.request(url, **kwargs)

        def project(*args, **kwargs):
            nonlocal now
            now += 2
            return project_trace(*args, **kwargs)

        with (
            patch.object(metrics.time, "monotonic", side_effect=lambda: now),
            patch.object(metrics, "external_call_duration") as durations,
            patch.object(metrics, "external_call_errors") as errors,
            patch("apps.core.trace_query.signoz.provider.requests.get", side_effect=request),
            patch.object(session_recovery, "NativeTraceWindow", side_effect=project),
        ):
            result = self.read_page()

        self.assertEqual(len(result["data"]), 2)
        self.assertEqual(self.recovery_metric_samples(durations), ["success"])
        self.assertIn(call(0.25, {**RECOVERY_METRIC_ATTRS, "status": "success"}), durations.record.call_args_list)
        self.assertEqual(self.recovery_metric_errors(errors), 0)

    def test_recovery_metrics_record_consumer_stop_and_close_response(self):
        with (
            patch.object(metrics, "external_call_duration") as durations,
            patch.object(metrics, "external_call_errors") as errors,
            patch.object(session_recovery, "NativeTraceWindow", side_effect=ValueError),
            self.assertRaises(TraceQueryServiceError) as error,
        ):
            self.read_page()

        self.assertEqual(error.exception.code, 3035)
        self.assertEqual(self.recovery_metric_samples(durations), ["cancelled"])
        self.assertEqual(self.recovery_metric_errors(errors), 0)
        self.stream_responses[0].close.assert_called_once()

    @staticmethod
    def recovery_metric_samples(durations):
        return [
            call.args[1]["status"] for call in durations.record.call_args_list
            if call.args[1]["operation"] == RECOVERY_METRIC_ATTRS["operation"]
        ]

    @staticmethod
    def recovery_metric_errors(errors):
        return sum(call.args[0] for call in errors.add.call_args_list if call.args[1] == RECOVERY_METRIC_ATTRS)

    def test_recovery_honors_cumulative_request_budget(self):
        with query_memory_scope(max_bytes=2048), self.assertRaises(TraceQueryServiceError) as error:
            self.read_page()
        self.assertEqual(error.exception.code, 3036)
        self.assertEqual(len(self.stream_responses), 1)
        self.stream_responses[0].close.assert_called_once()

    def test_exhausted_request_budget_does_not_start_recovery(self):
        self.window_status = 200
        # The window response fits by itself, but exceeds the budget after the
        # preceding read-model response has been counted.
        self.window_body = json.dumps({"fixture": "x" * 2000}).encode()
        detail_query = SessionDetailQuery(self.space, None, self.params, "conversation")
        for operation, load in (
            ("list", self.read_page),
            ("detail", lambda: self.provider.get_session_detail(detail_query)),
        ):
            with self.subTest(operation=operation):
                recovery_calls = len(self.recovery_filters)
                with query_memory_scope(max_bytes=2048), self.assertRaises(TraceQueryServiceError) as error:
                    load()
                self.assertEqual(error.exception.code, 3036)
                self.assertIn("Trace request exceeds the byte budget", str(error.exception))
                self.assertEqual(len(self.recovery_filters), recovery_calls)

    def test_exact_page_budget_exhaustion_stops_before_snapshot(self):
        self.session_page_body = json.dumps({"fixture": "x" * 2200}).encode()
        query = SessionDetailQuery(self.space, None, self.params, "conversation")

        with query_memory_scope(max_bytes=2048), self.assertRaises(TraceQueryServiceError) as error:
            self.provider.get_session_detail(query)

        self.assertEqual(error.exception.code, 3036)
        self.assertEqual(self.window_requests, [])
        self.assertEqual(self.recovery_filters, [])

    def test_over_budget_stream_aborts_even_after_reading_traces(self):
        self.footer = {"kind": "error", "code": "capacity"}
        with self.assertRaises(TraceQueryServiceError) as error:
            self.read_page()
        self.assertEqual(error.exception.code, 3036)

    def test_rate_limit_and_explicit_raw_do_not_restart_with_recovery(self):
        for mode, status, expected in (("auto", 429, 3037), ("raw", 413, 3036)):
            with self.subTest(mode=mode), override_settings(AIVISION_QUERY_MODE=mode):
                self.window_status = status
                with self.assertRaises(TraceQueryServiceError) as error:
                    self.read_page()
                self.assertEqual(error.exception.code, expected)
        self.assertEqual(self.stream_responses, [])
