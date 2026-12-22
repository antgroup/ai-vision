"""Thorough tests for SignozTelemetryImportVerifier (RFC 0005 / #311)."""

from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from apps.core.telemetry_import.adapters.langfuse_v3 import LangfuseImportAdapter
from apps.core.telemetry_import.contracts import (
    AdapterContext,
    SourceNamespace,
    TelemetryImportVerifier,
)
from apps.core.telemetry_import.expectation import (
    build_verification_expectation_from_detail,
    otlp_bytes_to_trace_detail,
)
from apps.core.telemetry_import.fixtures.langfuse_v3_sample import (
    DEFAULT_AGENT_UUID,
    PRIMARY_WINDOW_FROM,
    PRIMARY_WINDOW_TO,
    build_langfuse_v3_sample_dataset,
)
from apps.core.telemetry_import.fixtures.langfuse_v3_server import LocalLangfuseV3Server
from apps.core.telemetry_import.id_mapping import (
    TelemetryIdMapper,
    canonicalize_source_origin,
)
from apps.core.telemetry_import.registry import create_source_http_client
from apps.core.telemetry_import.verifier import (
    MAX_QUERY_WINDOW_MS,
    SignozTelemetryImportVerifier,
    bounds_ns_to_query_window_ms,
    merge_query_intervals_ms,
    split_window_ms,
    subtract_intervals_ms,
)
from apps.core.trace_query.memory_budget import consume_bytes
from apps.core.trace_query.types import TraceDetailQuery

SPACE_UUID = "space-verify-test-uuid"
AGENT_PRODUCT = "langfuse-agent"
JOB_KEY_A = "langfuse-import:job-aaa"
JOB_KEY_B = "langfuse-import:job-bbb"


def _make_space_and_agent(
    *,
    space_uuid: str = SPACE_UUID,
    agent_uuid: str = DEFAULT_AGENT_UUID,
    agent_product: str = AGENT_PRODUCT,
) -> tuple[Any, Any]:
    space = SimpleNamespace(uuid=space_uuid, pk=1, type=2)
    agent = SimpleNamespace(
        uuid=agent_uuid,
        agent_product=agent_product,
        space=space,
    )
    return space, agent


def _stamp_detail(
    normalized_otlp_bytes: bytes,
    *,
    space_uuid: str = SPACE_UUID,
    agent_uuid: str = DEFAULT_AGENT_UUID,
    agent_product: str = AGENT_PRODUCT,
    job_key_id: str | None = JOB_KEY_B,
) -> dict[str, Any]:
    detail = otlp_bytes_to_trace_detail(normalized_otlp_bytes)
    for idx, span in enumerate(detail["spans"]):
        res = span["resource_attributes"]
        res["aivision.space.id"] = space_uuid
        res["aivision.agent.id"] = agent_uuid
        res["ant.agent.product"] = agent_product
        if job_key_id is not None:
            res["aivision.ingest.key_id"] = job_key_id
        span["resource"] = dict(res)
        span["source_row_revision"] = f"rev-{idx}"
    detail["meta"] = {
        "complete": True,
        "expectedSpanCount": len(detail["spans"]),
        "timeBoundary": "fromInclusiveToExclusive",
    }
    return detail


class _FakeWindowedProvider:
    """In-memory SigNoz-like provider filtering spans strictly by [from, to) ms."""

    def __init__(self, spans_by_trace: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.spans_by_trace: dict[str, list[dict[str, Any]]] = spans_by_trace or {}
        self.detail_calls: list[TraceDetailQuery] = []
        self.count_calls: list[TraceDetailQuery] = []
        self.override_detail_fn: Any = None
        self.override_count_fn: Any = None

    def _matching_spans(self, query: TraceDetailQuery) -> list[dict[str, Any]]:
        from_ms = int(query.get_param("from"))
        to_ms = int(query.get_param("to"))
        from_ns = from_ms * 1_000_000
        to_ns = to_ms * 1_000_000
        matched: list[dict[str, Any]] = []
        for span in self.spans_by_trace.get(query.trace_id, []):
            start_ns = int(span["start_time_unix_nano"])
            if from_ns <= start_ns < to_ns:
                matched.append(copy.deepcopy(span))
        return matched

    def get_trace_detail(
        self, query: TraceDetailQuery, *, _prices: Any = None
    ) -> dict[str, Any]:
        self.detail_calls.append(query)
        if self.override_detail_fn is not None:
            return self.override_detail_fn(query)
        spans = self._matching_spans(query)
        if not spans:
            return {"traceId": query.trace_id, "spans": []}
        return {
            "traceId": query.trace_id,
            "spans": spans,
            "meta": {
                "complete": True,
                "expectedSpanCount": len(spans),
                "from": query.get_param("from"),
                "to": query.get_param("to"),
                "timeBoundary": "fromInclusiveToExclusive",
            },
        }

    def count_trace_spans(self, query: TraceDetailQuery) -> int:
        self.count_calls.append(query)
        if self.override_count_fn is not None:
            return self.override_count_fn(query)
        return len(self._matching_spans(query))


class SignozTelemetryImportVerifierTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.alpha, cls.beta = build_langfuse_v3_sample_dataset()
        cls.server = LocalLangfuseV3Server([cls.alpha, cls.beta]).start()
        cls.adapter = LangfuseImportAdapter()
        cls.namespace = SourceNamespace(
            source_type="langfuse",
            canonical_source_origin=canonicalize_source_origin(cls.server.base_url),
            source_project_id=cls.alpha.project_id,
            target_agent_uuid=DEFAULT_AGENT_UUID,
        )
        cls.mapper = TelemetryIdMapper(cls.namespace)
        http_client = create_source_http_client(
            "langfuse", allowed_hosts=["http://127.0.0.1"]
        )
        ctx = AdapterContext(
            source_type="langfuse",
            source_host=cls.server.base_url,
            credentials={
                "host": cls.server.base_url,
                "public_key": cls.alpha.public_key,
                "secret_key": cls.alpha.secret_key,
            },
            source_config={},
            http_client=http_client,
            rate_limit_rps=100.0,
            window_from=PRIMARY_WINDOW_FROM,
            window_to=PRIMARY_WINDOW_TO,
            build_version="0.8.0-test",
            project_id=SPACE_UUID,
        )
        window = (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO)
        cls.built_turn1 = cls.adapter.fetch_and_build_trace(
            ctx, "trace-high-turn-1", window, cls.mapper
        )
        cls.built_degraded = cls.adapter.fetch_and_build_trace(
            ctx, "trace-degraded-timing", window, cls.mapper
        )
        cls.built_missing_usage = cls.adapter.fetch_and_build_trace(
            ctx, "trace-missing-usage", window, cls.mapper
        )
        cls.built_boundary = cls.adapter.fetch_and_build_trace(
            ctx, "trace-boundary-crossing", window, cls.mapper
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.stop()
        super().tearDownClass()

    def test_protocol_and_fresh_import_uses_single_narrow_window_zero_extra_scans(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_turn1.normalized_otlp_bytes is not None
        assert self.built_turn1.expectation is not None
        detail = _stamp_detail(self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B)
        provider = _FakeWindowedProvider({detail["traceId"]: detail["spans"]})
        verifier = SignozTelemetryImportVerifier(provider)
        self.assertIsInstance(verifier, TelemetryImportVerifier)

        res = verifier.verify_trace(
            space,
            agent,
            JOB_KEY_B,
            self.built_turn1.expectation,
        )
        self.assertEqual(res.delivery_state, "verified")
        self.assertEqual(res.observed_start_ns, self.built_turn1.expectation.expected_start_ns)
        self.assertEqual(res.observed_end_ns, self.built_turn1.expectation.expected_end_ns)
        self.assertIsNone(res.error_category)
        self.assertIsNone(res.evidence_gap)

        # Performance contract: fresh import performs EXACTLY 1 narrow detail query and 0 count probes!
        self.assertEqual(len(provider.detail_calls), 1)
        self.assertEqual(len(provider.count_calls), 0)
        q = provider.detail_calls[0]
        self.assertIsNone(q.user)
        self.assertEqual(q.agent_uuid, DEFAULT_AGENT_UUID)
        self.assertEqual(q.agent_product, AGENT_PRODUCT)
        self.assertIsNone(q.get_param("allow_outline"))
        self.assertIsNone(q.get_param("small_preview"))
        expected_from_ms, expected_to_ms = bounds_ns_to_query_window_ms(
            self.built_turn1.expectation.expected_start_ns,
            self.built_turn1.expectation.expected_end_ns,
        )
        self.assertEqual(q.get_param("from"), expected_from_ms)
        self.assertEqual(q.get_param("to"), expected_to_ms)

    def test_zero_duration_and_degraded_timing_observed_bounds(self) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_degraded.normalized_otlp_bytes is not None
        assert self.built_degraded.expectation is not None
        detail = _stamp_detail(self.built_degraded.normalized_otlp_bytes, job_key_id=JOB_KEY_B)
        provider = _FakeWindowedProvider({detail["traceId"]: detail["spans"]})
        verifier = SignozTelemetryImportVerifier(provider)

        res = verifier.verify_trace(space, agent, JOB_KEY_B, self.built_degraded.expectation)
        self.assertEqual(res.delivery_state, "verified")
        # Covers both 0-duration span starts (min start .. max start/end)
        self.assertEqual(res.observed_start_ns, self.built_degraded.expectation.expected_start_ns)
        self.assertEqual(res.observed_end_ns, self.built_degraded.expectation.expected_end_ns)

    def test_check_already_present_passes_without_current_job_key_and_rejects_diff(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_turn1.normalized_otlp_bytes is not None
        assert self.built_turn1.expectation is not None

        # Stored by earlier Job A -> check_already_present succeeds WITHOUT needing Job B's key!
        detail_a = _stamp_detail(self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_A)
        provider = _FakeWindowedProvider({detail_a["traceId"]: detail_a["spans"]})
        verifier = SignozTelemetryImportVerifier(provider)

        pre = verifier.check_already_present(space, agent, self.built_turn1.expectation)
        self.assertEqual(pre.delivery_state, "already_present")
        self.assertEqual(pre.observed_start_ns, self.built_turn1.expectation.expected_start_ns)
        self.assertEqual(pre.observed_end_ns, self.built_turn1.expectation.expected_end_ns)

        # Mutate output in storage -> NOT already_present!
        mutated_spans = copy.deepcopy(detail_a["spans"])
        mutated_spans[0]["attributes"]["langfuse.observation.output"] = "different-output"
        provider_mut = _FakeWindowedProvider({detail_a["traceId"]: mutated_spans})
        pre_mut = SignozTelemetryImportVerifier(provider_mut).check_already_present(
            space, agent, self.built_turn1.expectation
        )
        self.assertEqual(pre_mut.delivery_state, "pending")
        self.assertEqual(len(pre_mut.stale_span_ids), 1)

    def test_equal_count_wrong_id_duplicate_id_and_unexpected_extra_span_rejected(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_turn1.normalized_otlp_bytes is not None
        assert self.built_turn1.expectation is not None
        detail = _stamp_detail(self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B)

        # 1. Equal span count (3 == 3), but one span ID is wrong
        wrong_id_spans = copy.deepcopy(detail["spans"])
        wrong_id_spans[0]["span_id"] = "deadbeefcafebabe"
        res_wrong = SignozTelemetryImportVerifier(
            _FakeWindowedProvider({detail["traceId"]: wrong_id_spans})
        ).verify_trace(space, agent, JOB_KEY_B, self.built_turn1.expectation)
        self.assertEqual(res_wrong.delivery_state, "verify_mismatch")
        self.assertEqual(res_wrong.error_category, "span_set_mismatch")
        self.assertEqual(res_wrong.unexpected_span_ids, ("deadbeefcafebabe",))
        self.assertEqual(len(res_wrong.missing_span_ids), 1)

        # 2. Duplicate span ID in stored response
        dup_spans = copy.deepcopy(detail["spans"])
        dup_spans.append(copy.deepcopy(dup_spans[0]))
        dup_provider = _FakeWindowedProvider()
        dup_provider.override_detail_fn = lambda q: {
            "traceId": detail["traceId"],
            "spans": dup_spans,
            "meta": {"complete": True, "expectedSpanCount": len(dup_spans)},
        }
        res_dup = SignozTelemetryImportVerifier(dup_provider).verify_trace(
            space, agent, JOB_KEY_B, self.built_turn1.expectation
        )
        self.assertEqual(res_dup.delivery_state, "verify_mismatch")
        self.assertEqual(res_dup.error_category, "duplicate_span_ids")

        # 3. Unexpected extra span (4 spans instead of 3)
        extra_spans = copy.deepcopy(detail["spans"])
        extra = copy.deepcopy(extra_spans[0])
        extra["span_id"] = "1122334455667788"
        extra_spans.append(extra)
        res_extra = SignozTelemetryImportVerifier(
            _FakeWindowedProvider({detail["traceId"]: extra_spans})
        ).verify_trace(space, agent, JOB_KEY_B, self.built_turn1.expectation)
        self.assertEqual(res_extra.delivery_state, "verify_mismatch")
        self.assertEqual(res_extra.error_category, "unexpected_span_ids")
        self.assertEqual(res_extra.unexpected_span_ids, ("1122334455667788",))

    def test_stale_key_a_wrong_value_with_key_b_and_part_mapping(self) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_turn1.normalized_otlp_bytes is not None
        assert self.built_turn1.expectation is not None
        exp = self.built_turn1.expectation
        all_ids = exp.expected_span_ids
        parts = [(all_ids[0],), (all_ids[1],), (all_ids[2],)]

        # 1. One span still carries Job A's key (even if content matches!) -> stale, maps to part 1
        detail_mixed_key = _stamp_detail(
            self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )
        for span in detail_mixed_key["spans"]:
            if span["span_id"] == all_ids[1]:
                span["resource_attributes"]["aivision.ingest.key_id"] = JOB_KEY_A
                span["resource"]["aivision.ingest.key_id"] = JOB_KEY_A
        res_old_key = SignozTelemetryImportVerifier(
            _FakeWindowedProvider({detail_mixed_key["traceId"]: detail_mixed_key["spans"]})
        ).verify_trace(space, agent, JOB_KEY_B, exp, part_span_ids=parts)
        self.assertEqual(res_old_key.delivery_state, "verify_mismatch")
        self.assertEqual(res_old_key.error_category, "stale_spans")
        self.assertEqual(res_old_key.stale_span_ids, (all_ids[1],))
        self.assertEqual(res_old_key.retryable_part_indices, (1,))

        # 2. All spans carry Job B's key, but span in part 2 has old output X -> stale!
        detail_wrong_val = _stamp_detail(
            self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )
        for span in detail_wrong_val["spans"]:
            if span["span_id"] == all_ids[2]:
                span["attributes"]["langfuse.observation.output"] = "stale-output-X"
        res_wrong_val = SignozTelemetryImportVerifier(
            _FakeWindowedProvider({detail_wrong_val["traceId"]: detail_wrong_val["spans"]})
        ).verify_trace(space, agent, JOB_KEY_B, exp, part_span_ids=parts)
        self.assertEqual(res_wrong_val.delivery_state, "verify_mismatch")
        self.assertEqual(res_wrong_val.error_category, "value_mismatch_with_job_key")
        self.assertEqual(res_wrong_val.stale_span_ids, (all_ids[2],))
        self.assertEqual(res_wrong_val.retryable_part_indices, (2,))

    def test_missing_collector_key_id_surfaces_evidence_gap_never_fakes_pass(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_turn1.normalized_otlp_bytes is not None
        assert self.built_turn1.expectation is not None
        detail = _stamp_detail(
            self.built_turn1.normalized_otlp_bytes, job_key_id=None
        )
        res = SignozTelemetryImportVerifier(
            _FakeWindowedProvider({detail["traceId"]: detail["spans"]})
        ).verify_trace(space, agent, JOB_KEY_B, self.built_turn1.expectation)
        self.assertEqual(res.delivery_state, "delivery_uncertain")
        self.assertEqual(res.evidence_gap, "missing_collector_key_id")
        self.assertEqual(res.error_category, "missing_collector_key_id")

    def test_outline_preview_truncated_and_incomplete_responses_rejected(self) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_turn1.normalized_otlp_bytes is not None
        assert self.built_turn1.expectation is not None
        base_detail = _stamp_detail(
            self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )

        bad_responses = [
            ({**base_detail, "view": "outline"}, "non_full_detail_view:outline"),
            ({**base_detail, "view": "preview"}, "non_full_detail_view:preview"),
            ({**base_detail, "truncated": True}, "truncated_detail_response"),
            (
                {**base_detail, "meta": {"complete": True, "truncated": True}},
                "truncated_detail_response",
            ),
            (
                {**base_detail, "meta": {"complete": False}},
                "incomplete_detail_response",
            ),
            (
                {k: v for k, v in base_detail.items() if k != "meta"},
                "incomplete_detail_response",
            ),
        ]
        for payload, expected_gap in bad_responses:
            provider = _FakeWindowedProvider()
            provider.override_detail_fn = lambda q, p=payload: copy.deepcopy(p)
            res = SignozTelemetryImportVerifier(provider).verify_trace(
                space, agent, JOB_KEY_B, self.built_turn1.expectation
            )
            self.assertEqual(res.delivery_state, "delivery_uncertain")
            self.assertEqual(res.evidence_gap, expected_gap)

    def test_changed_time_bounds_caught_via_previous_bounds_union(self) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_turn1.normalized_otlp_bytes is not None
        assert self.built_turn1.expectation is not None
        detail = _stamp_detail(self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B)

        # An old leftover span exists 2 days earlier in previous_bounds_ns!
        two_days_ns = 2 * 86_400 * 1_000_000_000
        old_span = copy.deepcopy(detail["spans"][0])
        old_span["span_id"] = "aaaa1111bbbb2222"
        old_span["start_time_unix_nano"] -= two_days_ns
        old_span["end_time_unix_nano"] -= two_days_ns
        stored = [*detail["spans"], old_span]

        prev_bounds = (
            old_span["start_time_unix_nano"],
            old_span["end_time_unix_nano"],
        )
        provider = _FakeWindowedProvider({detail["traceId"]: stored})
        res = SignozTelemetryImportVerifier(provider).verify_trace(
            space,
            agent,
            JOB_KEY_B,
            self.built_turn1.expectation,
            previous_bounds_ns=prev_bounds,
        )
        self.assertEqual(res.delivery_state, "verify_mismatch")
        self.assertEqual(res.unexpected_span_ids, ("aaaa1111bbbb2222",))
        # Fits within 31 days -> coalesced into 1 detail call, 0 count probes!
        self.assertEqual(len(provider.detail_calls), 1)
        self.assertEqual(len(provider.count_calls), 0)

    @override_settings(
        AIVISION_NATIVE_TRACE_HISTORY_START="2026-09-01T00:00:00Z",
        AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS=0,
        AIVISION_NATIVE_TRACE_MAX_WINDOWS=120,
    )
    def test_full_inventory_uses_lightweight_count_probes_and_catches_outside_span(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_turn1.normalized_otlp_bytes is not None
        assert self.built_turn1.expectation is not None
        detail = _stamp_detail(self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B)

        # Place an unexpected span 45 days earlier (outside expected window and >31d away)
        forty_five_days_ns = 45 * 86_400 * 1_000_000_000
        stray = copy.deepcopy(detail["spans"][0])
        stray["span_id"] = "9999888877776666"
        stray["start_time_unix_nano"] -= forty_five_days_ns
        stray["end_time_unix_nano"] -= forty_five_days_ns

        # Freeze "now" at 2026-12-15T00:00:00Z
        now_ms = int(PRIMARY_WINDOW_TO.timestamp() * 1000) + 35 * 86_400_000

        # Case A: Clean trace (no stray span) -> only 1 detail call, outside windows ONLY use view="count"!
        clean_provider = _FakeWindowedProvider({detail["traceId"]: detail["spans"]})
        verifier_clean = SignozTelemetryImportVerifier(
            clean_provider, now_ms_fn=lambda: now_ms
        )
        res_clean = verifier_clean.verify_trace(
            space,
            agent,
            JOB_KEY_B,
            self.built_turn1.expectation,
            check_full_inventory=True,
        )
        self.assertEqual(res_clean.delivery_state, "verified")
        self.assertEqual(len(clean_provider.detail_calls), 1)
        self.assertGreaterEqual(len(clean_provider.count_calls), 3)

        # Case B: Stray span exists outside window -> count detects it and fetches ONLY that 1 extra slice!
        dirty_provider = _FakeWindowedProvider(
            {detail["traceId"]: [*detail["spans"], stray]}
        )
        verifier_dirty = SignozTelemetryImportVerifier(
            dirty_provider, now_ms_fn=lambda: now_ms
        )
        res_dirty = verifier_dirty.verify_trace(
            space,
            agent,
            JOB_KEY_B,
            self.built_turn1.expectation,
            check_full_inventory=True,
        )
        self.assertEqual(res_dirty.delivery_state, "verify_mismatch")
        self.assertEqual(res_dirty.unexpected_span_ids, ("9999888877776666",))
        # 1 expected detail call + 1 non-empty outside detail call (empty outside windows never fetched!)
        self.assertEqual(len(dirty_provider.detail_calls), 2)
        self.assertGreaterEqual(len(dirty_provider.count_calls), 3)

    @override_settings(AIVISION_NATIVE_TRACE_HISTORY_START="2026-09-01T00:00:00Z")
    def test_target_last_preserves_outside_spans_and_cross_slice_conflicts(self):
        detail = _stamp_detail(self.built_turn1.normalized_otlp_bytes)
        stray = copy.deepcopy(detail["spans"][0])
        stray["start_time_unix_nano"] -= 45 * 86_400_000_000_000
        stray["end_time_unix_nano"] -= 45 * 86_400_000_000_000
        original_id = stray["span_id"]
        now_ms = int(PRIMARY_WINDOW_TO.timestamp() * 1000)
        for options, stray_id in (
            ({}, "9999888877776666"),
            ({"read_target_last": True}, "9999888877776666"),
            ({"read_target_last": True}, original_id),
        ):
            with self.subTest(options=options, stray_id=stray_id):
                stray["span_id"] = stray_id
                provider = _FakeWindowedProvider(
                    {detail["traceId"]: [*detail["spans"], stray]}
                )
                steps = []

                def on_step(provider=provider, steps=steps):
                    steps.append(
                        (len(provider.count_calls), len(provider.detail_calls))
                    )

                result = SignozTelemetryImportVerifier(
                    provider, now_ms_fn=lambda: now_ms
                ).verify_trace(
                    *_make_space_and_agent(),
                    JOB_KEY_B,
                    self.built_turn1.expectation,
                    check_full_inventory=True,
                    on_step=on_step,
                    **options,
                )
                counts = len(provider.count_calls)
                self.assertGreater(counts, 0)
                self.assertEqual(len(steps), counts + 2)
                self.assertEqual(steps[1], (1, 0) if options else (0, 1))
                if options:
                    self.assertEqual(steps[-1], (counts, 1))
                    self.assertGreater(
                        provider.detail_calls[-1].get_param("from"),
                        provider.detail_calls[0].get_param("from"),
                    )
                if stray_id == original_id:
                    self.assertEqual(result.evidence_gap, "inconsistent_window_slices")
                else:
                    self.assertEqual(result.unexpected_span_ids, (stray_id,))

    @override_settings(
        AIVISION_NATIVE_TRACE_HISTORY_START="2026-11-10T00:00:00Z",
        AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS=0,
        AIVISION_NATIVE_TRACE_MAX_WINDOWS=3,
    )
    def test_archived_bounds_extend_only_count_probes_within_the_window_budget(self):
        space, agent = _make_space_and_agent()
        detail = _stamp_detail(self.built_turn1.normalized_otlp_bytes)
        provider = _FakeWindowedProvider({detail["traceId"]: detail["spans"]})
        now_ms = int(PRIMARY_WINDOW_TO.timestamp() * 1000)
        verifier = SignozTelemetryImportVerifier(provider, now_ms_fn=lambda: now_ms)
        start = (now_ms - 65 * 86_400_000) * 1_000_000
        end = now_ms * 1_000_000
        steps = []
        result = verifier.check_already_present(
            space,
            agent,
            self.built_turn1.expectation,
            check_full_inventory=True,
            inventory_bounds_ns=(start, end),
            on_step=lambda: steps.append(1),
        )
        self.assertEqual(result.delivery_state, "already_present")
        self.assertEqual(len(provider.detail_calls), 1)
        self.assertEqual(provider.count_calls[0].get_param("from"), start // 1_000_000)
        self.assertEqual(provider.count_calls[-1].get_param("to"), now_ms + 1)
        self.assertEqual(len(steps), len(provider.count_calls) + 1)
        for read_target_last in (False, True):
            with self.subTest(read_target_last=read_target_last):
                provider.count_calls.clear()
                provider.detail_calls.clear()
                verified = verifier.verify_trace(
                    space,
                    agent,
                    JOB_KEY_B,
                    self.built_turn1.expectation,
                    check_full_inventory=True,
                    inventory_bounds_ns=(start, end),
                    read_target_last=read_target_last,
                )
                self.assertEqual(verified.delivery_state, "verified")
                self.assertEqual(len(provider.detail_calls), 1)
                self.assertEqual(
                    provider.count_calls[0].get_param("from"), start // 1_000_000
                )
                self.assertEqual(provider.count_calls[-1].get_param("to"), now_ms + 1)

        with self.settings(AIVISION_NATIVE_TRACE_MAX_WINDOWS=2):
            result = verifier.verify_trace(
                space,
                agent,
                JOB_KEY_B,
                self.built_turn1.expectation,
                check_full_inventory=True,
                inventory_bounds_ns=(start, end),
            )
        self.assertEqual(result.delivery_state, "delivery_uncertain")
        self.assertEqual(result.error_category, "history_window_limit_exceeded")

    def test_archived_bounds_covered_by_detail_read_do_not_exhaust_window_cap(self):
        space, agent = _make_space_and_agent()
        origin_ms = int(PRIMARY_WINDOW_FROM.timestamp() * 1000)
        # Base horizon is 61d 23h + 300s (<= 2 * 31d), right at cap 2.
        now_ms = origin_ms + (61 * 86_400 + 23 * 3600) * 1000
        child_ns = (origin_ms - 2 * 3600 * 1000) * 1_000_000
        root_ns = (origin_ms + 3600 * 1000) * 1_000_000
        detail = _stamp_detail(self.built_turn1.normalized_otlp_bytes)
        root_span = copy.deepcopy(detail["spans"][0])
        child_span = copy.deepcopy(detail["spans"][1])
        root_span["start_time_unix_nano"] = root_ns
        root_span["end_time_unix_nano"] = root_ns + 1_000_000
        child_span["start_time_unix_nano"] = child_ns
        child_span["end_time_unix_nano"] = child_ns + 1_000_000
        trace_id = detail["traceId"]
        full_expectation = build_verification_expectation_from_detail(
            {"traceId": trace_id, "spans": [root_span, child_span]},
            project_id=SPACE_UUID,
        )
        root_only_expectation = build_verification_expectation_from_detail(
            {"traceId": trace_id, "spans": [root_span]},
            project_id=SPACE_UUID,
        )
        with self.settings(
            AIVISION_NATIVE_TRACE_HISTORY_START=PRIMARY_WINDOW_FROM.isoformat(),
            AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS=300,
            AIVISION_NATIVE_TRACE_MAX_WINDOWS=2,
        ):
            provider = _FakeWindowedProvider({trace_id: [root_span, child_span]})
            verifier = SignozTelemetryImportVerifier(provider, now_ms_fn=lambda: now_ms)
            exact = verifier.check_already_present(
                space,
                agent,
                full_expectation,
                check_full_inventory=True,
                inventory_bounds_ns=(child_ns, root_ns),
            )
            self.assertEqual(exact.delivery_state, "already_present")
            self.assertEqual(len(provider.detail_calls), 1)
            self.assertEqual(len(provider.count_calls), 2)

            # When the detail read no longer covers the pre-origin extension,
            # the remaining outside inventory genuinely exceeds cap 2.
            narrow_provider = _FakeWindowedProvider({trace_id: [root_span, child_span]})
            narrow_verifier = SignozTelemetryImportVerifier(
                narrow_provider, now_ms_fn=lambda: now_ms
            )
            narrow = narrow_verifier.check_already_present(
                space,
                agent,
                root_only_expectation,
                check_full_inventory=True,
                inventory_bounds_ns=(child_ns, root_ns),
            )
            self.assertEqual(narrow.delivery_state, "delivery_uncertain")
            self.assertEqual(narrow.error_category, "history_window_limit_exceeded")
            self.assertEqual(len(narrow_provider.detail_calls), 1)
            self.assertEqual(len(narrow_provider.count_calls), 0)

    def test_split_outside_probes_exclude_covered_middle_detail_interval(self):
        space, agent = _make_space_and_agent()
        origin_ms = int(PRIMARY_WINDOW_FROM.timestamp() * 1000)
        # Base horizon is 61d 23h + 300s (<= 2 * 31d), right at cap 2.
        now_ms = origin_ms + (61 * 86_400 + 23 * 3600) * 1000
        archived_start_ns = (origin_ms - 2 * 3600 * 1000) * 1_000_000
        root_ns = (origin_ms + (30 * 86_400 + 21 * 3600) * 1000) * 1_000_000
        child_ns = (origin_ms + (31 * 86_400 + 1 * 3600) * 1000) * 1_000_000
        detail = _stamp_detail(self.built_turn1.normalized_otlp_bytes)
        root_span = copy.deepcopy(detail["spans"][0])
        child_span = copy.deepcopy(detail["spans"][1])
        root_span["start_time_unix_nano"] = root_ns
        root_span["end_time_unix_nano"] = root_ns + 1_000_000
        child_span["start_time_unix_nano"] = child_ns
        child_span["end_time_unix_nano"] = child_ns + 1_000_000
        trace_id = detail["traceId"]
        full_expectation = build_verification_expectation_from_detail(
            {"traceId": trace_id, "spans": [root_span, child_span]},
            project_id=SPACE_UUID,
        )
        root_only_expectation = build_verification_expectation_from_detail(
            {"traceId": trace_id, "spans": [root_span]},
            project_id=SPACE_UUID,
        )
        with self.settings(
            AIVISION_NATIVE_TRACE_HISTORY_START=PRIMARY_WINDOW_FROM.isoformat(),
            AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS=300,
            AIVISION_NATIVE_TRACE_MAX_WINDOWS=2,
        ):
            provider = _FakeWindowedProvider({trace_id: [root_span, child_span]})
            verifier = SignozTelemetryImportVerifier(provider, now_ms_fn=lambda: now_ms)
            exact = verifier.check_already_present(
                space,
                agent,
                full_expectation,
                check_full_inventory=True,
                inventory_bounds_ns=(archived_start_ns, child_ns),
            )
            self.assertEqual(exact.delivery_state, "already_present")
            self.assertEqual(len(provider.detail_calls), 1)
            self.assertEqual(len(provider.count_calls), 2)
            # First probe covers [S - 2h, S + 30d 21h) = 743h; second covers
            # [S + 31d 1h + 1ms, S + 61d 23h 5m) ~= 742h 5m; each fits <= 31d.
            for call in provider.count_calls:
                self.assertLessEqual(
                    call.get_param("to") - call.get_param("from"),
                    MAX_QUERY_WINDOW_MS,
                )

            # Removing the child shrinks the covered middle interval to 1ms so
            # the remaining outside inventory genuinely exceeds cap 2 (62d).
            narrow_provider = _FakeWindowedProvider({trace_id: [root_span, child_span]})
            narrow_verifier = SignozTelemetryImportVerifier(
                narrow_provider, now_ms_fn=lambda: now_ms
            )
            narrow = narrow_verifier.check_already_present(
                space,
                agent,
                root_only_expectation,
                check_full_inventory=True,
                inventory_bounds_ns=(archived_start_ns, child_ns),
            )
            self.assertEqual(narrow.delivery_state, "delivery_uncertain")
            self.assertEqual(narrow.error_category, "history_window_limit_exceeded")
            self.assertEqual(len(narrow_provider.detail_calls), 1)
            self.assertEqual(len(narrow_provider.count_calls), 0)

    @override_settings(AIVISION_NATIVE_TRACE_HISTORY_START="")
    def test_full_inventory_without_history_origin_returns_uncertain_never_passes(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_turn1.normalized_otlp_bytes is not None
        assert self.built_turn1.expectation is not None
        detail = _stamp_detail(self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B)
        provider = _FakeWindowedProvider({detail["traceId"]: detail["spans"]})
        res = SignozTelemetryImportVerifier(provider).verify_trace(
            space,
            agent,
            JOB_KEY_B,
            self.built_turn1.expectation,
            check_full_inventory=True,
        )
        self.assertEqual(res.delivery_state, "delivery_uncertain")
        self.assertEqual(res.evidence_gap, "full_inventory_unavailable")

    def test_over_31_day_trace_splits_merges_and_rejects_slice_inconsistency(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_turn1.normalized_otlp_bytes is not None
        detail = _stamp_detail(self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B)

        # Stretch span 2 by 40 days so the single trace spans > 31 days!
        forty_days_ns = 40 * 86_400 * 1_000_000_000
        stretched_spans = copy.deepcopy(detail["spans"])
        stretched_spans[0]["start_time_unix_nano"] += forty_days_ns
        stretched_spans[0]["end_time_unix_nano"] += forty_days_ns
        exp = build_verification_expectation_from_detail(
            {"traceId": detail["traceId"], "spans": stretched_spans},
            project_id=SPACE_UUID,
        )

        # 1. Clean merge across 2 slices (>31d)
        provider = _FakeWindowedProvider({detail["traceId"]: stretched_spans})
        res = SignozTelemetryImportVerifier(provider).verify_trace(
            space, agent, JOB_KEY_B, exp
        )
        self.assertEqual(res.delivery_state, "verified")
        self.assertEqual(len(provider.detail_calls), 2)

        # 2. Slice inconsistency: same span_id returned in both slices with differing content -> uncertain!
        inconsistent_provider = _FakeWindowedProvider()
        call_idx = {"n": 0}

        def _inconsistent_detail(q: TraceDetailQuery) -> dict[str, Any]:
            idx = call_idx["n"]
            call_idx["n"] += 1
            if idx == 0:
                s = copy.deepcopy(stretched_spans[1:])
            else:
                s = [copy.deepcopy(stretched_spans[0]), copy.deepcopy(stretched_spans[1])]
                # Mutate overlapping span in slice 2!
                s[1]["attributes"]["langfuse.observation.output"] = "mutated-mid-read"
            return {
                "traceId": detail["traceId"],
                "spans": s,
                "meta": {"complete": True, "expectedSpanCount": len(s)},
            }

        inconsistent_provider.override_detail_fn = _inconsistent_detail
        res_inc = SignozTelemetryImportVerifier(inconsistent_provider).verify_trace(
            space, agent, JOB_KEY_B, exp
        )
        self.assertEqual(res_inc.delivery_state, "delivery_uncertain")
        self.assertEqual(res_inc.evidence_gap, "inconsistent_window_slices")

    @override_settings(AIVISION_TRACE_QUERY_CONCURRENCY=1)
    def test_query_memory_scope_3037_capacity_and_3036_byte_budget_surface_uncertain(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_turn1.normalized_otlp_bytes is not None
        assert self.built_turn1.expectation is not None
        detail = _stamp_detail(self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B)

        # 1. Real query_memory_scope 3037 when concurrency slot is already held by another thread/context
        from apps.core.trace_query.memory_budget import QueryMemoryBudget

        blocker = QueryMemoryBudget()
        blocker.admit()
        try:
            provider = _FakeWindowedProvider({detail["traceId"]: detail["spans"]})
            res_busy = SignozTelemetryImportVerifier(provider).verify_trace(
                space, agent, JOB_KEY_B, self.built_turn1.expectation
            )
            self.assertEqual(res_busy.delivery_state, "delivery_uncertain")
            self.assertEqual(res_busy.error_category, "query_capacity_busy")
            # Failed at admission before hitting provider!
            self.assertEqual(len(provider.detail_calls), 0)
        finally:
            blocker.close()

        # 2. Real query_memory_scope 3036 byte budget exceeded
        budget_provider = _FakeWindowedProvider()

        def _over_budget(q: TraceDetailQuery) -> dict[str, Any]:
            consume_bytes(2048)
            return detail

        budget_provider.override_detail_fn = _over_budget
        res_budget = SignozTelemetryImportVerifier(
            budget_provider, max_query_bytes=1024
        ).verify_trace(space, agent, JOB_KEY_B, self.built_turn1.expectation)
        self.assertEqual(res_budget.delivery_state, "delivery_uncertain")
        self.assertEqual(res_budget.error_category, "query_byte_budget_exceeded")

    @override_settings(
        AIVISION_NATIVE_TRACE_HISTORY_START="2026-10-01T00:00:00Z",
        AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS=0,
        AIVISION_NATIVE_TRACE_MAX_WINDOWS=120,
    )
    def test_real_signoz_trace_provider_full_detail_and_view_count_wire_contract(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        assert self.built_missing_usage.normalized_otlp_bytes is not None
        assert self.built_missing_usage.expectation is not None
        detail = _stamp_detail(
            self.built_missing_usage.normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )
        trace_id = detail["traceId"]
        raw_spans = copy.deepcopy(detail["spans"])
        get_calls: list[tuple[str, dict[str, Any]]] = []

        def _fake_client_get(_self: Any, path: str, *, params: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
            p = dict(params or {})
            get_calls.append((path, p))
            from_ns = int(p["from"]) * 1_000_000
            to_ns = int(p["to"]) * 1_000_000
            matched = [
                copy.deepcopy(s)
                for s in raw_spans
                if from_ns <= int(s["start_time_unix_nano"]) < to_ns
            ]
            if p.get("view") == "count":
                return {"view": "count", "traceId": trace_id, "spanCount": len(matched)}
            if path == "/api/v1/ai-vision/traces":
                return {
                    "data": (
                        [{"trace_id": trace_id, "span_count": len(matched)}]
                        if matched
                        else []
                    )
                }
            return {"traceId": trace_id, "spans": matched}

        now_ms = int(PRIMARY_WINDOW_TO.timestamp() * 1000) + 5 * 86_400_000
        with (
            patch(
                "apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config",
                return_value={"endpoint": "http://signoz.internal:8080", "agent_product": AGENT_PRODUCT},
            ),
            patch(
                "apps.core.trace_query.signoz.provider._SigNozClient.get",
                new=_fake_client_get,
            ),
        ):
            verifier = SignozTelemetryImportVerifier(now_ms_fn=lambda: now_ms)
            res = verifier.verify_trace(
                space,
                agent,
                JOB_KEY_B,
                self.built_missing_usage.expectation,
                check_full_inventory=True,
            )

        self.assertEqual(res.delivery_state, "verified")
        count_requests = [
            (path, params)
            for path, params in get_calls
            if params.get("view") == "count"
        ]
        detail_requests = [
            (path, params)
            for path, params in get_calls
            if path == f"/api/v1/ai-vision/traces/{trace_id}" and "view" not in params
        ]
        self.assertEqual(len(detail_requests), 1)
        self.assertGreaterEqual(len(count_requests), 2)

    def test_window_math_helpers(self) -> None:
        self.assertEqual(bounds_ns_to_query_window_ms(1_000_000_000, 1_000_000_000), (1000, 1001))
        self.assertEqual(bounds_ns_to_query_window_ms(1_000_500_000, 1_005_000_000), (1000, 1006))
        slices = split_window_ms(0, MAX_QUERY_WINDOW_MS * 2 + 5)
        self.assertEqual(
            slices,
            [
                (0, MAX_QUERY_WINDOW_MS),
                (MAX_QUERY_WINDOW_MS, MAX_QUERY_WINDOW_MS * 2),
                (MAX_QUERY_WINDOW_MS * 2, MAX_QUERY_WINDOW_MS * 2 + 5),
            ],
        )
        # Widely separated intervals stay disjoint
        merged = merge_query_intervals_ms(
            [(0, 1000), (MAX_QUERY_WINDOW_MS * 2, MAX_QUERY_WINDOW_MS * 2 + 1000)]
        )
        self.assertEqual(len(merged), 2)
        outside = subtract_intervals_ms((0, 100), [(20, 40), (60, 80)])
        self.assertEqual(outside, [(0, 20), (40, 60), (80, 100)])

    def test_verifier_detects_non_dict_metadata_and_literal_null_io_across_pre_and_post_send(
        self,
    ) -> None:
        """Changed non-dict metadata or literal 'null' I/O must fail both pre-send and post-send checks."""
        space, agent = _make_space_and_agent()
        assert self.built_turn1.normalized_otlp_bytes is not None
        assert self.built_turn1.expectation is not None

        # 1. Array metadata reorder: ["a","b"] expected vs ["b","a"] stored
        expected_arr_detail = _stamp_detail(
            self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )
        expected_arr_detail["spans"][0]["attributes"]["langfuse.observation.metadata"] = '["a","b"]'
        expected_arr_exp = build_verification_expectation_from_detail(
            expected_arr_detail, project_id=SPACE_UUID
        )

        stored_reordered = copy.deepcopy(expected_arr_detail)
        stored_reordered["spans"][0]["attributes"]["langfuse.observation.metadata"] = '["b","a"]'
        provider = _FakeWindowedProvider({expected_arr_exp.mapped_trace_id: stored_reordered["spans"]})
        verifier = SignozTelemetryImportVerifier(provider)

        pre_arr = verifier.check_already_present(space, agent, expected_arr_exp)
        self.assertNotEqual(pre_arr.delivery_state, "already_present")
        post_arr = verifier.verify_trace(space, agent, JOB_KEY_B, expected_arr_exp)
        self.assertEqual(post_arr.delivery_state, "verify_mismatch")
        self.assertEqual(post_arr.error_category, "value_mismatch_with_job_key")

        # 2. Scalar metadata change: "v1" expected vs "v2" stored
        expected_scalar_detail = _stamp_detail(
            self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )
        expected_scalar_detail["spans"][0]["attributes"]["langfuse.observation.metadata"] = '"v1"'
        expected_scalar_exp = build_verification_expectation_from_detail(
            expected_scalar_detail, project_id=SPACE_UUID
        )
        stored_scalar = copy.deepcopy(expected_scalar_detail)
        stored_scalar["spans"][0]["attributes"]["langfuse.observation.metadata"] = '"v2"'
        provider_scalar = _FakeWindowedProvider({expected_scalar_exp.mapped_trace_id: stored_scalar["spans"]})
        verifier_scalar = SignozTelemetryImportVerifier(provider_scalar)

        self.assertNotEqual(
            verifier_scalar.check_already_present(space, agent, expected_scalar_exp).delivery_state,
            "already_present",
        )
        post_scalar = verifier_scalar.verify_trace(space, agent, JOB_KEY_B, expected_scalar_exp)
        self.assertEqual(post_scalar.delivery_state, "verify_mismatch")
        self.assertEqual(post_scalar.error_category, "value_mismatch_with_job_key")

        # 3. Missing observation input vs stored literal "null"
        expected_no_io = _stamp_detail(
            self.built_turn1.normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )
        expected_no_io["spans"][0]["attributes"].pop("langfuse.observation.input", None)
        expected_no_io["spans"][0]["attributes"].pop("gen_ai.input.messages", None)
        expected_no_io_exp = build_verification_expectation_from_detail(
            expected_no_io, project_id=SPACE_UUID
        )
        stored_literal_null = copy.deepcopy(expected_no_io)
        stored_literal_null["spans"][0]["attributes"]["langfuse.observation.input"] = "null"
        provider_io = _FakeWindowedProvider({expected_no_io_exp.mapped_trace_id: stored_literal_null["spans"]})
        verifier_io = SignozTelemetryImportVerifier(provider_io)

        self.assertNotEqual(
            verifier_io.check_already_present(space, agent, expected_no_io_exp).delivery_state,
            "already_present",
        )
        post_io = verifier_io.verify_trace(space, agent, JOB_KEY_B, expected_no_io_exp)
        self.assertEqual(post_io.delivery_state, "verify_mismatch")
        self.assertEqual(post_io.error_category, "value_mismatch_with_job_key")

    def test_verifier_accepts_signoz_empty_session_id_column_for_sessionless_traces(
        self,
    ) -> None:
        """SigNoz readback returning `session_id=''` for sessionless traces must verify cleanly."""
        space, agent = _make_space_and_agent()
        alpha, _beta = build_langfuse_v3_sample_dataset()
        with LocalLangfuseV3Server([alpha]) as server:
            adapter = LangfuseImportAdapter()
            ctx = AdapterContext(
                source_type="langfuse",
                source_host=server.base_url,
                credentials={
                    "host": server.base_url,
                    "public_key": alpha.public_key,
                    "secret_key": alpha.secret_key,
                },
                source_config={},
                http_client=create_source_http_client(
                    "langfuse", allowed_hosts=["http://127.0.0.1"]
                ),
                rate_limit_rps=1000.0,
                window_from=PRIMARY_WINDOW_FROM,
                window_to=PRIMARY_WINDOW_TO,
                build_version="0.8.0-test",
                project_id=SPACE_UUID,
            )
            mapper = TelemetryIdMapper(
                SourceNamespace(
                    source_type="langfuse",
                    canonical_source_origin=canonicalize_source_origin(server.base_url),
                    source_project_id=alpha.project_id,
                    target_agent_uuid=DEFAULT_AGENT_UUID,
                )
            )
            for trace_id in ("trace-missing-parent", "trace-degraded-timing"):
                with self.subTest(trace_id=trace_id):
                    built = adapter.fetch_and_build_trace(
                        ctx, trace_id, (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO), mapper
                    )
                    assert built.normalized_otlp_bytes is not None
                    assert built.expectation is not None
                    detail = _stamp_detail(
                        built.normalized_otlp_bytes, job_key_id=JOB_KEY_B
                    )
                    for span in detail["spans"]:
                        span["session_id"] = ""

                    verifier = SignozTelemetryImportVerifier(
                        _FakeWindowedProvider({built.mapped_trace_id: detail["spans"]})
                    )
                    pre = verifier.check_already_present(space, agent, built.expectation)
                    self.assertEqual(pre.delivery_state, "already_present")
                    post = verifier.verify_trace(
                        space, agent, JOB_KEY_B, built.expectation
                    )
                    self.assertEqual(post.delivery_state, "verified")

    def test_verifier_detects_stale_high_precision_float_and_handles_nan_infinity_and_long_span_names(
        self,
    ) -> None:
        """Both verifier entry points reject stale high-precision floats, accept matching controls, handle NaN/Infinity text, and verify 513-char truncated span names."""
        space, agent = _make_space_and_agent()
        assert self.built_missing_usage.normalized_otlp_bytes is not None

        # 1. High-precision float stale output: 9007199254740992.0 stored vs 9007199254740993.0 expected
        stored_992 = _stamp_detail(
            self.built_missing_usage.normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )
        stored_992["spans"][0]["attributes"]["langfuse.observation.output"] = (
            '{"total":9007199254740992.0}'
        )
        stored_992["spans"][0]["attributes"].pop("gen_ai.output.messages", None)

        expected_993 = copy.deepcopy(stored_992)
        expected_993["spans"][0]["attributes"]["langfuse.observation.output"] = (
            '{"total":9007199254740993.0}'
        )
        exp_993 = build_verification_expectation_from_detail(
            expected_993, project_id=SPACE_UUID
        )

        verifier_stale = SignozTelemetryImportVerifier(
            _FakeWindowedProvider({exp_993.mapped_trace_id: stored_992["spans"]})
        )
        pre_stale = verifier_stale.check_already_present(space, agent, exp_993)
        self.assertEqual(pre_stale.delivery_state, "pending")
        post_stale = verifier_stale.verify_trace(space, agent, JOB_KEY_B, exp_993)
        self.assertEqual(post_stale.delivery_state, "verify_mismatch")
        self.assertEqual(post_stale.error_category, "value_mismatch_with_job_key")

        # Matching-value control (equivalent JSON float with formatting/trailing-zero diff)
        expected_992_ctrl = copy.deepcopy(stored_992)
        expected_992_ctrl["spans"][0]["attributes"]["langfuse.observation.output"] = (
            '{ "total" : 9007199254740992.00 }'
        )
        exp_992_ctrl = build_verification_expectation_from_detail(
            expected_992_ctrl, project_id=SPACE_UUID
        )
        pre_ctrl = verifier_stale.check_already_present(space, agent, exp_992_ctrl)
        self.assertEqual(pre_ctrl.delivery_state, "already_present")
        post_ctrl = verifier_stale.verify_trace(space, agent, JOB_KEY_B, exp_992_ctrl)
        self.assertEqual(post_ctrl.delivery_state, "verified")

        # 2. Plain text NaN and Infinity freeze cleanly and verify/reject accurately at both entry points
        stored_nan = copy.deepcopy(stored_992)
        stored_nan["spans"][0]["attributes"]["langfuse.observation.output"] = "NaN"
        exp_nan = build_verification_expectation_from_detail(
            stored_nan, project_id=SPACE_UUID
        )
        expected_inf = copy.deepcopy(stored_992)
        expected_inf["spans"][0]["attributes"]["langfuse.observation.output"] = "Infinity"
        exp_inf = build_verification_expectation_from_detail(
            expected_inf, project_id=SPACE_UUID
        )

        verifier_nan = SignozTelemetryImportVerifier(
            _FakeWindowedProvider({exp_nan.mapped_trace_id: stored_nan["spans"]})
        )
        self.assertEqual(
            verifier_nan.check_already_present(space, agent, exp_nan).delivery_state,
            "already_present",
        )
        self.assertEqual(
            verifier_nan.verify_trace(space, agent, JOB_KEY_B, exp_nan).delivery_state,
            "verified",
        )
        self.assertEqual(
            verifier_nan.check_already_present(space, agent, exp_inf).delivery_state,
            "pending",
        )
        self.assertEqual(
            verifier_nan.verify_trace(space, agent, JOB_KEY_B, exp_inf).delivery_state,
            "verify_mismatch",
        )

        # 3. 513-char observation name truncated deterministically by adapter verifies cleanly against SigNoz 512-rune mapper
        alpha, _beta = build_langfuse_v3_sample_dataset()
        long_trace = copy.deepcopy(alpha.traces[0])
        long_trace["id"] = "trace-long-name-513"
        long_obs = copy.deepcopy(
            [o for o in alpha.observations if o["traceId"] == alpha.traces[0]["id"]][0]
        )
        long_obs["id"] = "obs-long-name-513"
        long_obs["traceId"] = "trace-long-name-513"
        long_obs["name"] = "x" * 512 + "Y"
        alpha.traces.append(long_trace)
        alpha.observations.append(long_obs)

        with LocalLangfuseV3Server([alpha]) as server:
            adapter = LangfuseImportAdapter()
            ctx = AdapterContext(
                source_type="langfuse",
                source_host=server.base_url,
                credentials={
                    "host": server.base_url,
                    "public_key": alpha.public_key,
                    "secret_key": alpha.secret_key,
                },
                source_config={},
                http_client=create_source_http_client(
                    "langfuse", allowed_hosts=["http://127.0.0.1"]
                ),
                rate_limit_rps=1000.0,
                window_from=PRIMARY_WINDOW_FROM,
                window_to=PRIMARY_WINDOW_TO,
                build_version="0.8.0-test",
                project_id=SPACE_UUID,
            )
            mapper = TelemetryIdMapper(
                SourceNamespace(
                    source_type="langfuse",
                    canonical_source_origin=canonicalize_source_origin(server.base_url),
                    source_project_id=alpha.project_id,
                    target_agent_uuid=DEFAULT_AGENT_UUID,
                )
            )
            built_long = adapter.fetch_and_build_trace(
                ctx,
                "trace-long-name-513",
                (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO),
                mapper,
            )
            assert built_long.normalized_otlp_bytes is not None
            assert built_long.expectation is not None
            self.assertEqual(built_long.anomalies.get("span_name_truncated"), 1)

            stored_long = _stamp_detail(
                built_long.normalized_otlp_bytes, job_key_id=JOB_KEY_B
            )
            for span in stored_long["spans"]:
                span["name"] = span["name"][:512]
            verifier_long = SignozTelemetryImportVerifier(
                _FakeWindowedProvider({built_long.mapped_trace_id: stored_long["spans"]})
            )
            self.assertEqual(
                verifier_long.check_already_present(
                    space, agent, built_long.expectation
                ).delivery_state,
                "already_present",
            )
            self.assertEqual(
                verifier_long.verify_trace(
                    space, agent, JOB_KEY_B, built_long.expectation
                ).delivery_state,
                "verified",
            )

    @override_settings(
        AIVISION_NATIVE_TRACE_HISTORY_START="2026-10-01T00:00:00Z",
        AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS=300,
        AIVISION_NATIVE_TRACE_MAX_WINDOWS=120,
    )
    def test_outside_slice_count_detail_mismatch_marks_inconsistent_window_slices(
        self,
    ) -> None:
        """When view='count' reports 2 spans in an outside slice but detail returns only 1, fail as inconsistent."""
        space, agent = _make_space_and_agent()
        assert self.built_missing_usage.normalized_otlp_bytes is not None
        assert self.built_missing_usage.expectation is not None
        base_detail = _stamp_detail(
            self.built_missing_usage.normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )
        extra_span = copy.deepcopy(base_detail["spans"][0])
        extra_span["span_id"] = "ff" * 8
        # Place extra_span 20 days earlier (inside history horizon, outside expected window)
        extra_span["start_time_unix_nano"] -= 20 * 86_400 * 1_000_000_000
        extra_span["end_time_unix_nano"] = extra_span["start_time_unix_nano"] + 1_000_000

        provider = _FakeWindowedProvider(
            {self.built_missing_usage.mapped_trace_id: base_detail["spans"] + [extra_span]}
        )

        def _drifting_counter(_sp, _ag, _tid, from_ms, to_ms) -> int:
            extra_ms = extra_span["start_time_unix_nano"] // 1_000_000
            if from_ms <= extra_ms < to_ms:
                # Report 2 spans while detail only has 1 span in that slice
                return 2
            return 0

        now_ms = (self.built_missing_usage.expectation.expected_end_ns // 1_000_000) + 60_000
        verifier = SignozTelemetryImportVerifier(
            provider,
            span_counter=_drifting_counter,
            now_ms_fn=lambda: now_ms,
        )
        res = verifier.verify_trace(
            space,
            agent,
            JOB_KEY_B,
            self.built_missing_usage.expectation,
            check_full_inventory=True,
        )
        self.assertEqual(res.delivery_state, "delivery_uncertain")
        self.assertEqual(res.error_category, "inconsistent_window_slices")
        self.assertEqual(res.evidence_gap, "inconsistent_window_slices")

    def test_verifier_table_rejects_duplicate_key_model_params_and_metadata_sentinel_collisions(
        self,
    ) -> None:
        """Both verifier entry points reject stale duplicate-key output, high-precision model params, and metadata sentinel collisions."""
        space, agent = _make_space_and_agent()
        assert self.built_missing_usage.normalized_otlp_bytes is not None

        cases = [
            (
                "duplicate-key-output",
                {"langfuse.observation.output": '{"answer":"A","answer":"B"}'},
                {"langfuse.observation.output": '{"answer":"C","answer":"B"}'},
            ),
            (
                "high-precision-model-parameters",
                {"langfuse.observation.model.parameters": '{"cost":9007199254740992.0}'},
                {"langfuse.observation.model.parameters": '{"cost":9007199254740993.0}'},
            ),
            (
                "metadata-decimal-sentinel-collision",
                {"langfuse.observation.metadata.cost": "1.2"},
                {"langfuse.observation.metadata.cost": '{"$aivision_decimal":"12e-1"}'},
            ),
        ]

        for name, stored_attrs, replacement_attrs in cases:
            with self.subTest(case=name):
                stored_detail = _stamp_detail(
                    self.built_missing_usage.normalized_otlp_bytes, job_key_id=JOB_KEY_B
                )
                stored_detail["spans"][0]["attributes"].pop("gen_ai.output.messages", None)
                stored_detail["spans"][0]["attributes"].update(stored_attrs)

                replacement_detail = copy.deepcopy(stored_detail)
                replacement_detail["spans"][0]["attributes"].update(replacement_attrs)

                exp_stored = build_verification_expectation_from_detail(
                    stored_detail, project_id=SPACE_UUID
                )
                exp_replacement = build_verification_expectation_from_detail(
                    replacement_detail, project_id=SPACE_UUID
                )

                verifier = SignozTelemetryImportVerifier(
                    _FakeWindowedProvider(
                        {exp_stored.mapped_trace_id: stored_detail["spans"]}
                    )
                )

                # Stale stored value vs changed expectation must fail both entry points
                pre_stale = verifier.check_already_present(space, agent, exp_replacement)
                self.assertEqual(pre_stale.delivery_state, "pending")
                post_stale = verifier.verify_trace(
                    space, agent, JOB_KEY_B, exp_replacement
                )
                self.assertEqual(post_stale.delivery_state, "verify_mismatch")
                self.assertEqual(post_stale.error_category, "value_mismatch_with_job_key")

                # Matching control passes both entry points
                self.assertEqual(
                    verifier.check_already_present(space, agent, exp_stored).delivery_state,
                    "already_present",
                )
                self.assertEqual(
                    verifier.verify_trace(space, agent, JOB_KEY_B, exp_stored).delivery_state,
                    "verified",
                )
