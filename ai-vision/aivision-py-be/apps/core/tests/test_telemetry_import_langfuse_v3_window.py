"""Millisecond Langfuse v3 lists queried with sub-millisecond window boundaries."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

from django.test import SimpleTestCase

from apps.core.telemetry_import.adapters.langfuse_v3 import LangfuseImportAdapter
from apps.core.telemetry_import.contracts import AdapterContext
from apps.core.telemetry_import.fixtures.langfuse_v3_server import (
    FaultRule,
    LocalLangfuseV3Server,
    ProjectDataset,
)
from apps.core.telemetry_import.registry import create_source_http_client
from apps.core.trace_query.semantics.observations import timestamp_ns

TICK = datetime(2026, 1, 1, 1, tzinfo=UTC)
MS = timedelta(milliseconds=1)
CUT = TICK + MS / 2


class _ExclusiveServer(LocalLangfuseV3Server):
    """Use Langfuse's strict upper bound in place of the fixture's inclusive one."""

    @staticmethod
    def _filter_by_timestamp(items, *, field_name, from_ts, to_ts):
        rows = LocalLangfuseV3Server._filter_by_timestamp(
            items, field_name=field_name, from_ts=from_ts, to_ts=to_ts
        )
        end = timestamp_ns(to_ts)
        return [row for row in rows if timestamp_ns(row[field_name]) != end]


class _MillisExclusiveServer(_ExclusiveServer):
    """Model JavaScript Date precision before applying the half-open filter."""

    @staticmethod
    def _filter_by_timestamp(items, *, field_name, from_ts, to_ts):
        def truncate(value):
            if value is None:
                return None
            return datetime.fromisoformat(value).isoformat(timespec="milliseconds")

        return _ExclusiveServer._filter_by_timestamp(
            items,
            field_name=field_name,
            from_ts=truncate(from_ts),
            to_ts=truncate(to_ts),
        )


class LangfuseWindowTests(SimpleTestCase):
    def setUp(self):
        self.adapter = LangfuseImportAdapter()
        self.project = ProjectDataset("project", "Test", "pk-test", "sk-test")
        for offset in (-1, 0, 1, 2):
            instant = TICK + offset * MS
            stamp = instant.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            self.project.traces.append({"id": str(offset), "timestamp": stamp})
            self.project.scores.append({"traceId": str(offset), "timestamp": stamp})
        self.project.traces[-1]["input"] = "@@@langfuseMedia:outside@@@"

    def context(self, server, start, end, limit=100):
        return AdapterContext(
            source_type="langfuse",
            source_host=server.base_url,
            credentials={
                "public_key": self.project.public_key,
                "secret_key": self.project.secret_key,
            },
            source_config={"initial_page_limit": limit},
            http_client=create_source_http_client(
                "langfuse", allowed_hosts=["http://127.0.0.1"]
            ),
            window_from=start,
            window_to=end,
            rate_limit_rps=100,
        )

    def test_adjacent_stages_match_whole_window(self):
        start, end = CUT - MS, TICK + 2 * MS
        for server_type in (_ExclusiveServer, LocalLangfuseV3Server):
            with (
                self.subTest(server=server_type),
                server_type([self.project]) as server,
            ):
                ctx = self.context(server, start, end)
                whole = self.adapter.discover_stage(ctx, start, end)
                left = self.adapter.discover_stage(ctx, start, CUT)
                right = self.adapter.discover_stage(ctx, CUT, end)
                self.assertEqual(whole.source_trace_ids, ("0", "1"))
                self.assertEqual(left.source_trace_ids, ("0",))
                self.assertEqual(right.source_trace_ids, ("1",))

    def test_scores_use_same_window_on_v2_and_v1_fallback(self):
        for server_type in (_ExclusiveServer, LocalLangfuseV3Server):
            for v2 in (True, False):
                with (
                    self.subTest(server=server_type, v2=v2),
                    server_type([self.project], scores_v2_enabled=v2) as server,
                ):
                    ctx = self.context(server, CUT - MS, CUT)
                    lookup = Mock(side_effect=set)

                    result = self.adapter.audit_left_behind(ctx, lookup)
                    self.assertEqual(result["scores_left_behind"], 1)
                    lookup.assert_called_once_with(["0"])

    def test_sampling_excludes_outside_media_and_shared_slice_endpoints(self):
        start, end = CUT - MS, CUT + MS
        for server_type in (_ExclusiveServer, LocalLangfuseV3Server):
            with (
                self.subTest(server=server_type),
                server_type([self.project]) as server,
            ):
                ctx = self.context(server, start, end)
                estimate = self.adapter.estimate_window(ctx, start, end)
                self.assertEqual(estimate.sampled_traces, 2)
                self.assertFalse(estimate.media_references_detected)
                self.assertEqual(estimate.sample_slices, len(server.request_log))
                if server_type is _ExclusiveServer:
                    self.assertEqual(estimate.estimated_traces, 2)

    def test_estimate_excludes_out_of_window_rows_beyond_first_page(self):
        # Newest first. A rounded-down lower bound adds an eleventh row
        # to totalItems that the first ten sampled records cannot reveal.
        self.project.traces = [
            {"id": str(i), "timestamp": (TICK + timedelta(seconds=i)).isoformat()}
            for i in range(10, -1, -1)
        ]
        end = TICK + timedelta(hours=5)
        with _MillisExclusiveServer([self.project]) as server:
            for start in (CUT, TICK + MS):
                with self.subTest(start=start):
                    ctx = self.context(server, start, end)
                    estimate = self.adapter.estimate_window(ctx, start, end)
                    page = self.adapter.discover_stage(ctx, start, end)
                    self.assertEqual(len(page.source_trace_ids), 10)
                    self.assertNotIn("0", page.source_trace_ids)
                    self.assertEqual(estimate.estimated_traces, 10)
                    self.assertEqual(estimate.sampled_traces, 10)

    def test_estimate_preserves_traces_at_fractional_slice_boundaries(self):
        # The first third of 59 seconds ends at 19.666667 seconds.
        self.project.traces = [
            {"id": "later", "timestamp": (TICK + timedelta(seconds=20)).isoformat()},
            {"id": "edge", "timestamp": (TICK + 19666 * MS).isoformat()},
        ]
        with _MillisExclusiveServer([self.project]) as server:
            for seconds in (59, 60):
                with self.subTest(seconds=seconds):
                    end = TICK + timedelta(seconds=seconds)
                    ctx = self.context(server, TICK, end)
                    estimate = self.adapter.estimate_window(ctx, TICK, end)
                    page = self.adapter.discover_stage(ctx, TICK, end)
                    self.assertCountEqual(page.source_trace_ids, ["edge", "later"])
                    self.assertEqual(estimate.estimated_traces, 2)
                    self.assertEqual(estimate.sampled_traces, 2)

    def test_estimate_handles_inconsistent_total_items(self):
        rows = [
            {"id": "before", "timestamp": TICK.isoformat()},
            {"id": "inside", "timestamp": (TICK + MS).isoformat()},
        ]
        end = TICK + timedelta(minutes=1)
        self.project.traces = []
        with LocalLangfuseV3Server([self.project]) as server:
            for total, expected in (
                (0, 1),
                (1, 1),
                (2, 1),
                (12, 11),
                (True, 1),
                (None, 1),
            ):
                with self.subTest(total=total):
                    server.faults.append(
                        FaultRule(
                            "/api/public/traces",
                            200,
                            body={"data": rows, "meta": {"totalItems": total}},
                            remaining=1,
                        )
                    )
                    ctx = self.context(server, CUT, end)
                    estimate = self.adapter.estimate_window(ctx, CUT, end)
                    self.assertEqual(estimate.sampled_traces, 1)
                    self.assertEqual(estimate.estimated_traces, expected)
                    self.assertGreater(estimate.estimated_raw_bytes, 0)

    def test_inclusive_upper_bound_does_not_crowd_out_sample(self):
        self.project.traces = [
            {"id": str(i), "timestamp": (TICK + MS).isoformat()} for i in range(1000)
        ]
        self.project.traces.append(
            {
                "id": "inside",
                "timestamp": TICK.isoformat(),
                "input": "@@@langfuseMedia:inside@@@",
            }
        )
        with LocalLangfuseV3Server([self.project]) as server:
            # The first page is full even when the server omits or understates
            # its total. The bounded retry should still see the interior row.
            for meta in (
                None,  # Use the fixture's actual total of 1,001.
                {"totalItems": 0},
                {"totalItems": 1},
                {"totalItems": True},
                {"totalItems": None},
                {},
            ):
                with self.subTest(meta=meta):
                    if meta is not None:
                        server.faults.append(
                            FaultRule(
                                "/api/public/traces",
                                200,
                                body={"data": self.project.traces[:10], "meta": meta},
                                remaining=1,
                            )
                        )
                    before = len(server.request_log)
                    ctx = self.context(server, TICK, CUT)
                    estimate = self.adapter.estimate_window(ctx, TICK, CUT)
                    self.assertEqual(estimate.estimated_traces, 1)
                    self.assertEqual(estimate.sampled_traces, 1)
                    self.assertGreater(estimate.estimated_raw_bytes, 0)
                    self.assertTrue(estimate.media_references_detected)
                    self.assertLessEqual(len(server.request_log) - before, 2)

    def test_last_fractional_millisecond_is_sampled_on_exclusive_server(self):
        with _ExclusiveServer([self.project]) as server:
            ctx = self.context(server, TICK, CUT)
            estimate = self.adapter.estimate_window(ctx, TICK, CUT)
            self.assertEqual(estimate.estimated_traces, 1)
            self.assertEqual(estimate.sampled_traces, 1)

    def test_empty_millisecond_range_needs_no_requests(self):
        end = TICK + MS
        with LocalLangfuseV3Server([self.project]) as server:
            ctx = self.context(server, CUT, end)
            page = self.adapter.discover_stage(ctx, CUT, end)
            self.assertEqual(page.source_trace_ids, ())
            self.assertIsNone(page.next_cursor)
            audit = self.adapter.audit_left_behind(ctx, set)
            self.assertEqual(audit["scores_left_behind"], 0)
            estimate = self.adapter.estimate_window(ctx, CUT, end)
            self.assertEqual(estimate.estimated_traces, 0)
            self.assertEqual(estimate.sample_slices, 0)
            self.assertEqual(server.request_log, [])

    def test_cursor_restores_only_for_the_original_precise_stage(self):
        start, end = CUT - MS, CUT + MS
        with _ExclusiveServer([self.project]) as server:
            ctx = self.context(server, start, end, limit=1)
            first = self.adapter.discover_stage(ctx, start, end)
            self.assertEqual(first.source_trace_ids, ("0",))
            self.assertIsNotNone(first.next_cursor)
            with self.assertRaisesRegex(ValueError, "stage"):
                self.adapter.discover_stage(ctx, start, end + MS / 4, first.next_cursor)
            restored = self.context(server, start, end, limit=1)
            second = self.adapter.discover_stage(
                restored, start, end, first.next_cursor
            )
            self.assertEqual(second.source_trace_ids, ("1",))
            self.assertIsNone(second.next_cursor)

    def test_legacy_offset_cannot_skip_rows_when_query_bounds_change(self):
        # The old first page covered the preceding millisecond, now outside the query.
        start, end = CUT - MS, CUT + MS
        with _ExclusiveServer([self.project]) as server:
            ctx = self.context(server, start, end, limit=1)
            legacy = '{"page":2,"limit":1,"offset":1,"seen":["-1"]}'
            first = self.adapter.discover_stage(ctx, start, end, legacy)
            self.assertEqual(first.source_trace_ids, ("0",))
            self.assertIsNotNone(first.next_cursor)

    def test_legacy_offset_still_resumes_aligned_stage(self):
        end = TICK + 2 * MS
        with _ExclusiveServer([self.project]) as server:
            ctx = self.context(server, TICK, end, limit=1)
            legacy = '{"page":2,"limit":1,"offset":1,"seen":["0"]}'
            second = self.adapter.discover_stage(ctx, TICK, end, legacy)
            self.assertEqual(second.source_trace_ids, ("1",))
            self.assertIsNone(second.next_cursor)
