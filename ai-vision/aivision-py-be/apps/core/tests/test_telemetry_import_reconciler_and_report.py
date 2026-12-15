"""Thorough tests for DeliveryReconciler, verified navigation, compact report, and NDJSON export (#311)."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

from django.test import SimpleTestCase

from apps.core.telemetry_import.adapters.langfuse_v3 import LangfuseImportAdapter
from apps.core.telemetry_import.contracts import (
    AdapterContext,
    BuiltTrace,
    KnownUsage,
    SourceNamespace,
    UsageCoverage,
    VerificationResult,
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
from apps.core.telemetry_import.reconciler import (
    BatchDeliveryOutcome,
    DeliveryReconciler,
    TraceDeliveryState,
)
from apps.core.telemetry_import.registry import create_source_http_client
from apps.core.telemetry_import.report import (
    JOURNAL_EXPIRED_ERROR_CODE,
    BatchAuditStats,
    InMemoryJournalStore,
    JobReportMetadata,
    JournalExpiredError,
    TraceJournalRecord,
    build_audit_export_response,
    build_compact_report,
    derive_mapped_session_filter,
    iter_imported_trace_ids_ndjson,
    list_verified_traces,
    navigation_bounds_ms,
    normalize_persisted_delivery_state,
)
from apps.core.telemetry_import.verifier import SignozTelemetryImportVerifier
from apps.core.trace_query.types import TraceDetailQuery, TraceQueryServiceError

SPACE_UUID = "space-reconcile-test-uuid"
AGENT_PRODUCT = "langfuse-agent"
JOB_KEY_A = "langfuse-import:job-aaa"
JOB_KEY_B = "langfuse-import:job-bbb"


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(0.0, seconds)


def _make_space_and_agent() -> tuple[Any, Any]:
    space = SimpleNamespace(uuid=SPACE_UUID, pk=1, type=2)
    agent = SimpleNamespace(
        uuid=DEFAULT_AGENT_UUID, agent_product=AGENT_PRODUCT, space=space
    )
    return space, agent


def _stamp_detail(
    normalized_otlp_bytes: bytes,
    *,
    job_key_id: str,
) -> dict[str, Any]:
    detail = otlp_bytes_to_trace_detail(normalized_otlp_bytes)
    for idx, span in enumerate(detail["spans"]):
        res = span["resource_attributes"]
        res["aivision.space.id"] = SPACE_UUID
        res["aivision.agent.id"] = DEFAULT_AGENT_UUID
        res["ant.agent.product"] = AGENT_PRODUCT
        res["aivision.ingest.key_id"] = job_key_id
        span["resource"] = dict(res)
        span["source_row_revision"] = f"rev-{idx}"
    detail["meta"] = {"complete": True, "expectedSpanCount": len(detail["spans"])}
    return detail


class _MutableStorageProvider:
    """Simulated OceanBase/SigNoz store supporting upserts, mutations, and zero deletions."""

    def __init__(self) -> None:
        self.spans_by_trace: dict[str, dict[str, dict[str, Any]]] = {}
        self.deleted_traces: set[str] = set()
        self.delete_calls: list[str] = []
        self.injected_errors: list[Exception] = []

    def upsert_spans(self, trace_id: str, spans: list[dict[str, Any]]) -> None:
        if trace_id in self.deleted_traces:
            # RFC 0004 replay marker discards subsequent writes for deleted trace IDs!
            return
        bucket = self.spans_by_trace.setdefault(trace_id, {})
        for span in spans:
            bucket[span["span_id"]] = copy.deepcopy(span)

    def get_trace_detail(
        self, query: TraceDetailQuery, *, _prices: Any = None
    ) -> dict[str, Any]:
        if self.injected_errors:
            raise self.injected_errors.pop(0)
        from_ns = int(query.get_param("from")) * 1_000_000
        to_ns = int(query.get_param("to")) * 1_000_000
        bucket = self.spans_by_trace.get(query.trace_id, {})
        matched = [
            copy.deepcopy(span)
            for span in bucket.values()
            if from_ns <= int(span["start_time_unix_nano"]) < to_ns
        ]
        if not matched:
            return {"traceId": query.trace_id, "spans": []}
        return {
            "traceId": query.trace_id,
            "spans": matched,
            "meta": {"complete": True, "expectedSpanCount": len(matched)},
        }


class _SampleFixtureMixin:
    @classmethod
    def _build_sample_traces(cls) -> tuple[SourceNamespace, dict[str, BuiltTrace]]:
        alpha, beta = build_langfuse_v3_sample_dataset()
        server = LocalLangfuseV3Server([alpha, beta]).start()
        try:
            ns = SourceNamespace(
                source_type="langfuse",
                canonical_source_origin=canonicalize_source_origin(server.base_url),
                source_project_id=alpha.project_id,
                target_agent_uuid=DEFAULT_AGENT_UUID,
            )
            mapper = TelemetryIdMapper(ns)
            adapter = LangfuseImportAdapter()
            http_client = create_source_http_client(
                "langfuse", allowed_hosts=["http://127.0.0.1"]
            )
            ctx = AdapterContext(
                source_type="langfuse",
                source_host=server.base_url,
                credentials={
                    "host": server.base_url,
                    "public_key": alpha.public_key,
                    "secret_key": alpha.secret_key,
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
            built: dict[str, BuiltTrace] = {}
            for trace in alpha.traces:
                if trace["id"] == "trace-high-turn-2":
                    continue
                built[trace["id"]] = adapter.fetch_and_build_trace(
                    ctx, trace["id"], window, mapper
                )
            return ns, built
        finally:
            server.stop()


class DeliveryReconcilerTests(SimpleTestCase, _SampleFixtureMixin):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.namespace, cls.built = cls._build_sample_traces()

    def _state_for(
        self,
        source_trace_id: str,
        *,
        part_span_ids: tuple[tuple[str, ...], ...] = (),
    ) -> TraceDeliveryState:
        bt = self.built[source_trace_id]
        assert bt.expectation is not None
        return TraceDeliveryState(
            source_trace_id=bt.source_trace_id,
            mapped_trace_id=bt.mapped_trace_id,
            expectation=bt.expectation,
            part_span_ids=part_span_ids,
            source_completeness=bt.completeness,
            anomalies=dict(bt.anomalies),
        )

    def test_first_eligible_trace_verified_while_later_batches_remain_pending(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        storage = _MutableStorageProvider()
        t1 = self._state_for("trace-high-turn-1")
        t2 = self._state_for("trace-boundary-crossing")
        t3 = self._state_for("trace-billing-and-media")

        # Batch 1 accepted t1; later batches (t2, t3) are still pending!
        assert self.built["trace-high-turn-1"].normalized_otlp_bytes is not None
        detail1 = _stamp_detail(
            self.built["trace-high-turn-1"].normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )
        storage.upsert_spans(t1.mapped_trace_id, detail1["spans"])

        clock = _FakeClock()
        reconciler = DeliveryReconciler(
            SignozTelemetryImportVerifier(storage),
            space,
            agent,
            JOB_KEY_B,
            clock=clock.clock,
            sleeper=clock.sleep,
            rng=lambda: 0.5,
        )
        reconciler.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="batch-1",
                outcome="clean_accept",
                trace_ids=(t1.mapped_trace_id,),
            ),
            {t1.mapped_trace_id: t1, t2.mapped_trace_id: t2, t3.mapped_trace_id: t3},
        )
        self.assertEqual(t1.delivery_state, "accepted_unverified")
        self.assertEqual(t2.delivery_state, "pending")
        self.assertEqual(t3.delivery_state, "pending")

        # Prioritize first eligible trace and stop after first verified while t2/t3 are pending
        reconciler.reconcile_batch(
            [t2, t1, t3], stop_on_first_verified=True
        )
        self.assertEqual(t1.delivery_state, "verified")
        self.assertIsNotNone(t1.verified_at)
        self.assertEqual(t2.delivery_state, "pending")
        self.assertEqual(t3.delivery_state, "pending")

    def test_settling_backoff_on_3037_and_async_visibility(self) -> None:
        space, agent = _make_space_and_agent()
        storage = _MutableStorageProvider()
        t1 = self._state_for("trace-high-turn-1")
        assert self.built["trace-high-turn-1"].normalized_otlp_bytes is not None
        detail1 = _stamp_detail(
            self.built["trace-high-turn-1"].normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )

        # First poll hits 3037 (capacity busy), second poll sees data not yet flushed, third sees full write!
        poll_count = {"n": 0}
        orig_get = storage.get_trace_detail

        def _delayed_get(query: TraceDetailQuery, *, _prices: Any = None) -> dict[str, Any]:
            poll_count["n"] += 1
            if poll_count["n"] == 1:
                raise TraceQueryServiceError("busy", 3037)
            if poll_count["n"] == 3:
                storage.upsert_spans(t1.mapped_trace_id, detail1["spans"])
            return orig_get(query, _prices=_prices)

        storage.get_trace_detail = _delayed_get  # type: ignore[method-assign]
        clock = _FakeClock()
        reconciler = DeliveryReconciler(
            SignozTelemetryImportVerifier(storage),
            space,
            agent,
            JOB_KEY_B,
            clock=clock.clock,
            sleeper=clock.sleep,
            rng=lambda: 0.5,
        )
        reconciler.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="batch-1",
                outcome="clean_accept",
                trace_ids=(t1.mapped_trace_id,),
            ),
            {t1.mapped_trace_id: t1},
        )
        reconciler.reconcile_trace(t1)
        self.assertEqual(t1.delivery_state, "verified")
        self.assertEqual(reconciler.stats.backoff_events, 1)
        self.assertGreaterEqual(len(clock.sleeps), 2)

    def test_job_a_wrote_x_job_b_times_out_writing_y_stays_unverified_until_b_proven(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        storage = _MutableStorageProvider()
        assert self.built["trace-high-turn-1"].normalized_otlp_bytes is not None

        # Job A previously stored version X
        detail_x = _stamp_detail(
            self.built["trace-high-turn-1"].normalized_otlp_bytes, job_key_id=JOB_KEY_A
        )
        storage.upsert_spans(detail_x["traceId"], detail_x["spans"])

        # Job B wants to write updated output Y to the exact same mapped Trace & Span IDs
        detail_y = copy.deepcopy(detail_x)
        for span in detail_y["spans"]:
            span["resource_attributes"]["aivision.ingest.key_id"] = JOB_KEY_B
            span["resource"]["aivision.ingest.key_id"] = JOB_KEY_B
        detail_y["spans"][0]["attributes"]["langfuse.observation.output"] = "updated-output-Y"
        exp_y = build_verification_expectation_from_detail(
            detail_y, project_id=SPACE_UUID
        )
        state_b = TraceDeliveryState(
            source_trace_id="trace-high-turn-1",
            mapped_trace_id=exp_y.mapped_trace_id,
            expectation=exp_y,
        )

        # Pre-send check must NOT report already_present (X != Y)
        clock = _FakeClock()
        reconciler = DeliveryReconciler(
            SignozTelemetryImportVerifier(storage),
            space,
            agent,
            JOB_KEY_B,
            settling_timeout_seconds=1.0,
            max_retries=2,
            clock=clock.clock,
            sleeper=clock.sleep,
            rng=lambda: 0.5,
        )
        pre = reconciler.check_pre_send(state_b)
        self.assertEqual(pre.delivery_state, "pending")
        self.assertEqual(state_b.delivery_state, "pending")

        # Job B write times out -> delivery_uncertain; never inferred as already_present or verified!
        reconciler.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="batch-b-1",
                outcome="write_timeout",
                trace_ids=(state_b.mapped_trace_id,),
                error_category="gateway_timeout",
            ),
            {state_b.mapped_trace_id: state_b},
        )
        self.assertEqual(state_b.delivery_state, "delivery_uncertain")
        # Calling check_pre_send after a send is forbidden (never retrospective already_present!)
        with self.assertRaises(ValueError):
            reconciler.check_pre_send(state_b)

        # Even if Job B's retry only updates 2 of 3 spans (1 still carries A's key / X), stays unverified!
        retry_calls: list[tuple[int, ...]] = []

        def _send_retry(st: TraceDeliveryState, parts: tuple[int, ...]) -> BatchDeliveryOutcome:
            retry_calls.append(parts)
            if len(retry_calls) == 1:
                # Partial overwrite: 2 spans get B's key & Y, 1 span still has A's key & X
                storage.upsert_spans(detail_y["traceId"], detail_y["spans"][:2])
                return BatchDeliveryOutcome(
                    batch_id="retry-1",
                    outcome="write_timeout",
                    trace_ids=(st.mapped_trace_id,),
                )
            # Second retry writes all spans with B's key & Y
            storage.upsert_spans(detail_y["traceId"], detail_y["spans"])
            return BatchDeliveryOutcome(
                batch_id="retry-2",
                outcome="clean_accept",
                trace_ids=(st.mapped_trace_id,),
            )

        reconciler.reconcile_trace(state_b, send_parts=_send_retry)
        self.assertEqual(state_b.delivery_state, "verified")
        self.assertEqual(len(retry_calls), 2)
        self.assertEqual(reconciler.stats.retries, 2)

    def test_unchanged_replay_detected_pre_send_as_already_present(self) -> None:
        space, agent = _make_space_and_agent()
        storage = _MutableStorageProvider()
        t1 = self._state_for("trace-high-turn-1")
        assert self.built["trace-high-turn-1"].normalized_otlp_bytes is not None
        detail_a = _stamp_detail(
            self.built["trace-high-turn-1"].normalized_otlp_bytes, job_key_id=JOB_KEY_A
        )
        storage.upsert_spans(t1.mapped_trace_id, detail_a["spans"])

        reconciler = DeliveryReconciler(
            SignozTelemetryImportVerifier(storage), space, agent, JOB_KEY_B
        )
        pre = reconciler.check_pre_send(t1)
        self.assertEqual(pre.delivery_state, "already_present")
        self.assertEqual(t1.delivery_state, "already_present")
        self.assertEqual(reconciler.stats.batches_sent, 0)

    def test_partial_acceptance_isolates_traces_and_selective_part_retry_bounded(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        storage = _MutableStorageProvider()
        bt1 = self.built["trace-high-turn-1"]
        bt2 = self.built["trace-boundary-crossing"]
        bt3 = self.built["trace-billing-and-media"]
        assert bt1.normalized_otlp_bytes and bt2.normalized_otlp_bytes and bt3.normalized_otlp_bytes
        assert bt1.expectation and bt2.expectation and bt3.expectation

        # Split t1 into 3 explicit parts (1 span per part)
        sids1 = bt1.expectation.expected_span_ids
        t1 = self._state_for(
            "trace-high-turn-1",
            part_span_ids=((sids1[0],), (sids1[1],), (sids1[2],)),
        )
        t2 = self._state_for("trace-boundary-crossing")
        t3 = self._state_for("trace-billing-and-media")

        d1 = _stamp_detail(bt1.normalized_otlp_bytes, job_key_id=JOB_KEY_B)
        d2 = _stamp_detail(bt2.normalized_otlp_bytes, job_key_id=JOB_KEY_B)
        d3 = _stamp_detail(bt3.normalized_otlp_bytes, job_key_id=JOB_KEY_B)

        # In storage after partial_acceptance (rejected_spans=4):
        # - t1 has parts 0 & 2, missing ONLY part 1!
        # - t2 has all spans rejected (0 present)
        # - t3 has 1 of 2 spans present (partial rejection)
        spans1_by_id = {s["span_id"]: s for s in d1["spans"]}
        storage.upsert_spans(t1.mapped_trace_id, [spans1_by_id[sids1[0]], spans1_by_id[sids1[2]]])
        storage.upsert_spans(t3.mapped_trace_id, [d3["spans"][0]])

        clock = _FakeClock()
        reconciler = DeliveryReconciler(
            SignozTelemetryImportVerifier(storage),
            space,
            agent,
            JOB_KEY_B,
            settling_timeout_seconds=1.0,
            max_retries=2,
            clock=clock.clock,
            sleeper=clock.sleep,
            rng=lambda: 0.5,
        )
        states = {
            t1.mapped_trace_id: t1,
            t2.mapped_trace_id: t2,
            t3.mapped_trace_id: t3,
        }
        reconciler.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="batch-partial",
                outcome="partial_acceptance",
                trace_ids=(t1.mapped_trace_id, t2.mapped_trace_id, t3.mapped_trace_id),
                rejected_spans=4,
                error_category="collector_span_validation_error\nraw secret payload",
            ),
            states,
        )
        # Batch-level count recorded once, error_category sanitized, never assigned to individual traces!
        self.assertEqual(reconciler.stats.partial_acceptances, 1)
        self.assertEqual(reconciler.stats.rejected_spans, 4)
        self.assertNotIn("\n", reconciler.batch_outcomes[0].error_category or "")
        for st in (t1, t2, t3):
            self.assertEqual(st.delivery_state, "delivery_uncertain")
            self.assertFalse(hasattr(st, "rejected_spans"))

        retried_log: list[tuple[str, tuple[int, ...]]] = []

        def _selective_send(
            st: TraceDeliveryState, parts: tuple[int, ...]
        ) -> BatchDeliveryOutcome:
            retried_log.append((st.source_trace_id, parts))
            if st.source_trace_id == "trace-high-turn-1":
                # Only part 1 was requested -> write ONLY part 1!
                storage.upsert_spans(t1.mapped_trace_id, [spans1_by_id[sids1[1]]])
                return BatchDeliveryOutcome(
                    batch_id="retry-t1",
                    outcome="clean_accept",
                    trace_ids=(st.mapped_trace_id,),
                )
            # t2 and t3 keep getting rejected by collector
            return BatchDeliveryOutcome(
                batch_id=f"retry-{st.source_trace_id}",
                outcome="partial_acceptance",
                trace_ids=(st.mapped_trace_id,),
                rejected_spans=1,
            )

        reconciler.reconcile_batch([t1, t2, t3], send_parts=_selective_send)
        self.assertEqual(t1.delivery_state, "verified")
        self.assertEqual(t2.delivery_state, "rejected")
        self.assertEqual(t3.delivery_state, "partially_rejected")
        # t1 retried ONLY part (1,) once! t2 & t3 each bounded to max_retries=2!
        t1_retries = [p for tid, p in retried_log if tid == "trace-high-turn-1"]
        t2_retries = [p for tid, p in retried_log if tid == "trace-boundary-crossing"]
        t3_retries = [p for tid, p in retried_log if tid == "trace-billing-and-media"]
        self.assertEqual(t1_retries, [(1,)])
        self.assertEqual(len(t2_retries), 2)
        self.assertEqual(len(t3_retries), 2)

    def test_pre_send_guards_block_retry_on_source_changed_lease_target_and_cancel(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        storage = _MutableStorageProvider()

        for scenario, kwargs, expected_state, expected_cat in [
            (
                "source_changed",
                {"check_expectation": lambda sid, digest: False},
                "source_changed",
                "source_changed",
            ),
            (
                "lease_lost",
                {"check_lease": lambda: False},
                "delivery_uncertain",
                "lease_lost",
            ),
            (
                "target_inactive",
                {"check_target_active": lambda: (False, "target_agent_unavailable")},
                "delivery_uncertain",
                "target_agent_unavailable",
            ),
        ]:
            t = self._state_for("trace-high-turn-1")
            clock = _FakeClock()
            reconciler = DeliveryReconciler(
                SignozTelemetryImportVerifier(storage),
                space,
                agent,
                JOB_KEY_B,
                settling_timeout_seconds=0.0,
                clock=clock.clock,
                sleeper=clock.sleep,
                rng=lambda: 0.5,
                **kwargs,
            )
            reconciler.record_batch_outcome(
                BatchDeliveryOutcome(
                    batch_id=f"b-{scenario}",
                    outcome="clean_accept",
                    trace_ids=(t.mapped_trace_id,),
                ),
                {t.mapped_trace_id: t},
            )
            send_called = {"n": 0}

            def _should_not_send(st: TraceDeliveryState, parts: tuple[int, ...]) -> BatchDeliveryOutcome:
                send_called["n"] += 1
                raise AssertionError("send_parts must not be called when guard fails")

            reconciler.reconcile_trace(t, send_parts=_should_not_send)
            self.assertEqual(send_called["n"], 0, msg=scenario)
            self.assertEqual(t.delivery_state, expected_state, msg=scenario)
            self.assertEqual(t.error_category, expected_cat, msg=scenario)

    def test_five_mismatch_circuit_breaker_and_rfc0004_absent_after_write_exemption(
        self,
    ) -> None:
        space, agent = _make_space_and_agent()
        storage = _MutableStorageProvider()
        clock = _FakeClock()
        reconciler = DeliveryReconciler(
            SignozTelemetryImportVerifier(storage),
            space,
            agent,
            JOB_KEY_B,
            settling_timeout_seconds=0.0,
            max_retries=0,
            clock=clock.clock,
            sleeper=clock.sleep,
            rng=lambda: 0.5,
            is_deleted_trace=lambda tid: tid in storage.deleted_traces,
        )

        # 1. Six consecutive RFC 0004 deleted / absent_after_write traces MUST NOT trip circuit breaker!
        for idx in range(6):
            st = self._state_for("trace-missing-usage")
            if idx < 3:
                storage.deleted_traces.add(st.mapped_trace_id)
            else:
                storage.deleted_traces.discard(st.mapped_trace_id)
            reconciler.record_batch_outcome(
                BatchDeliveryOutcome(
                    batch_id=f"del-{idx}",
                    outcome="clean_accept",
                    trace_ids=(st.mapped_trace_id,),
                ),
                {st.mapped_trace_id: st},
            )
            reconciler.reconcile_trace(st)
            self.assertEqual(st.delivery_state, "absent_after_write")
        self.assertEqual(reconciler.consecutive_verify_mismatches, 0)
        self.assertFalse(reconciler.circuit_breaker_tripped)

        # 2. Four verify_mismatches -> verified resets streak to 0 -> four more mismatches -> NOT tripped!
        assert self.built["trace-high-turn-1"].normalized_otlp_bytes is not None
        good_detail = _stamp_detail(
            self.built["trace-high-turn-1"].normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )
        bad_spans = copy.deepcopy(good_detail["spans"])
        extra = copy.deepcopy(bad_spans[0])
        extra["span_id"] = "ff00ff00ff00ff00"
        bad_spans.append(extra)

        def _run_mismatch() -> TraceDeliveryState:
            st = self._state_for("trace-high-turn-1")
            storage.spans_by_trace[st.mapped_trace_id] = {
                s["span_id"]: copy.deepcopy(s) for s in bad_spans
            }
            reconciler.record_batch_outcome(
                BatchDeliveryOutcome(
                    batch_id="mm", outcome="clean_accept", trace_ids=(st.mapped_trace_id,)
                ),
                {st.mapped_trace_id: st},
            )
            reconciler.reconcile_trace(st)
            return st

        for _ in range(4):
            self.assertEqual(_run_mismatch().delivery_state, "verify_mismatch")
        self.assertEqual(reconciler.consecutive_verify_mismatches, 4)
        self.assertFalse(reconciler.circuit_breaker_tripped)

        # One verified resets streak to 0!
        ok_state = self._state_for("trace-high-turn-1")
        storage.spans_by_trace[ok_state.mapped_trace_id] = {
            s["span_id"]: copy.deepcopy(s) for s in good_detail["spans"]
        }
        reconciler.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="ok", outcome="clean_accept", trace_ids=(ok_state.mapped_trace_id,)
            ),
            {ok_state.mapped_trace_id: ok_state},
        )
        reconciler.reconcile_trace(ok_state)
        self.assertEqual(ok_state.delivery_state, "verified")
        self.assertEqual(reconciler.consecutive_verify_mismatches, 0)

        # Five consecutive mismatches trip circuit breaker!
        for _ in range(5):
            self.assertEqual(_run_mismatch().delivery_state, "verify_mismatch")
        self.assertEqual(reconciler.consecutive_verify_mismatches, 5)
        self.assertTrue(reconciler.circuit_breaker_tripped)
        self.assertEqual(reconciler.pause_reason, "verify_mismatch_circuit_breaker")
        self.assertFalse(reconciler.can_dispatch())

    def test_overlapping_jobs_cancellation_preserves_committed_writes_and_zero_deletes(
        self,
    ) -> None:
        """Job A imports T; Job B imports T and U. Cancel B across all 4 points."""
        space, agent = _make_space_and_agent()
        storage = _MutableStorageProvider()

        bt_t = self.built["trace-high-turn-1"]
        bt_u = self.built["trace-boundary-crossing"]
        assert bt_t.normalized_otlp_bytes and bt_u.normalized_otlp_bytes
        assert bt_t.expectation and bt_u.expectation

        # Job A imports T cleanly first
        detail_t_a = _stamp_detail(bt_t.normalized_otlp_bytes, job_key_id=JOB_KEY_A)
        storage.upsert_spans(bt_t.mapped_trace_id, detail_t_a["spans"])

        # Scenario 1: Cancel B before dispatch
        rec_before = DeliveryReconciler(
            SignozTelemetryImportVerifier(storage), space, agent, JOB_KEY_B
        )
        rec_before.request_cancel()
        self.assertFalse(rec_before.can_dispatch())
        # T from Job A untouched
        self.assertEqual(
            storage.spans_by_trace[bt_t.mapped_trace_id][bt_t.expectation.expected_span_ids[0]][
                "resource_attributes"
            ]["aivision.ingest.key_id"],
            JOB_KEY_A,
        )

        # Scenario 2: Cancel B between parts of U (part 0 committed, part 1 never sent)
        sids_u = bt_u.expectation.expected_span_ids
        state_u_parts = self._state_for(
            "trace-boundary-crossing", part_span_ids=((sids_u[0],), (sids_u[1],))
        )
        detail_u_b = _stamp_detail(bt_u.normalized_otlp_bytes, job_key_id=JOB_KEY_B)
        u_by_id = {s["span_id"]: s for s in detail_u_b["spans"]}
        storage.upsert_spans(bt_u.mapped_trace_id, [u_by_id[sids_u[0]]])

        rec_parts = DeliveryReconciler(
            SignozTelemetryImportVerifier(storage),
            space,
            agent,
            JOB_KEY_B,
            settling_timeout_seconds=1.0,
            clock=_FakeClock().clock,
            sleeper=_FakeClock().sleep,
        )
        rec_parts.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="u-part-0",
                outcome="clean_accept",
                trace_ids=(state_u_parts.mapped_trace_id,),
            ),
            {state_u_parts.mapped_trace_id: state_u_parts},
            batch_parts={state_u_parts.mapped_trace_id: (0,)},
        )
        rec_parts.request_cancel()
        sends_after_cancel = {"n": 0}

        def _forbid_send(st: TraceDeliveryState, parts: tuple[int, ...]) -> BatchDeliveryOutcome:
            sends_after_cancel["n"] += 1
            raise AssertionError("Must not send after cancellation")

        rec_parts.reconcile_trace(state_u_parts, send_parts=_forbid_send)
        self.assertEqual(sends_after_cancel["n"], 0)
        self.assertEqual(state_u_parts.delivery_state, "delivery_uncertain")
        # Committed part 0 of U AND Job A's T remain intact!
        self.assertIn(sids_u[0], storage.spans_by_trace[bt_u.mapped_trace_id])
        self.assertIn(bt_t.mapped_trace_id, storage.spans_by_trace)

        # Scenario 3: Cancel B during in-flight write (U finishes committing while cancelled)
        storage.upsert_spans(bt_u.mapped_trace_id, [u_by_id[sids_u[1]]])
        state_u_inflight = self._state_for("trace-boundary-crossing")
        rec_inflight = DeliveryReconciler(
            SignozTelemetryImportVerifier(storage), space, agent, JOB_KEY_B
        )
        rec_inflight.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="u-full",
                outcome="clean_accept",
                trace_ids=(state_u_inflight.mapped_trace_id,),
            ),
            {state_u_inflight.mapped_trace_id: state_u_inflight},
        )
        rec_inflight.request_cancel()
        rec_inflight.reconcile_in_flight(state_u_inflight)
        self.assertEqual(state_u_inflight.delivery_state, "verified")

        # Scenario 4: Restart during cancellation (`interrupted_send` on T while B never overwrote A)
        state_t_restart = self._state_for("trace-high-turn-1")
        rec_restart = DeliveryReconciler(
            SignozTelemetryImportVerifier(storage), space, agent, JOB_KEY_B
        )
        rec_restart.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="t-interrupted",
                outcome="interrupted_send",
                trace_ids=(state_t_restart.mapped_trace_id,),
            ),
            {state_t_restart.mapped_trace_id: state_t_restart},
        )
        rec_restart.request_cancel()
        rec_restart.reconcile_trace(state_t_restart, send_parts=_forbid_send)
        self.assertEqual(state_t_restart.delivery_state, "delivery_uncertain")
        self.assertEqual(sends_after_cancel["n"], 0)
        # Zero deletion calls across every cancellation path; A's T & committed U intact!
        self.assertEqual(storage.delete_calls, [])
        self.assertEqual(len(storage.spans_by_trace[bt_t.mapped_trace_id]), 3)
        self.assertEqual(len(storage.spans_by_trace[bt_u.mapped_trace_id]), 2)

        # Scenario 5: reconcile_batch when cancelled reconciles partially-dispatched trace
        # (`pending` with attempts > 0) to `delivery_uncertain` while leaving untouched trace `pending`.
        state_partial = self._state_for(
            "trace-boundary-crossing", part_span_ids=((sids_u[0],), (sids_u[1],))
        )
        state_untouched = self._state_for("trace-missing-usage")
        storage_partial = _MutableStorageProvider()
        storage_partial.upsert_spans(bt_u.mapped_trace_id, [u_by_id[sids_u[0]]])
        rec_batch_cancel = DeliveryReconciler(
            SignozTelemetryImportVerifier(storage_partial), space, agent, JOB_KEY_B
        )
        rec_batch_cancel.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="u-p0-only",
                outcome="clean_accept",
                trace_ids=(state_partial.mapped_trace_id,),
            ),
            {state_partial.mapped_trace_id: state_partial},
            batch_parts={state_partial.mapped_trace_id: (0,)},
        )
        self.assertEqual(state_partial.delivery_state, "pending")
        self.assertEqual(state_partial.attempts, 1)
        rec_batch_cancel.request_cancel()
        rec_batch_cancel.reconcile_batch(
            [state_partial, state_untouched], send_parts=_forbid_send
        )
        self.assertEqual(state_partial.delivery_state, "delivery_uncertain")
        self.assertEqual(state_untouched.delivery_state, "pending")

    def test_write_timeout_with_job_key_value_mismatch_and_missing_span_is_verify_mismatch(
        self,
    ) -> None:
        """If Job B's key already landed with wrong values alongside missing spans, fail as verify_mismatch."""
        space, agent = _make_space_and_agent()
        storage = _MutableStorageProvider()
        bt = self.built["trace-high-turn-1"]
        assert bt.normalized_otlp_bytes is not None
        detail_b = _stamp_detail(bt.normalized_otlp_bytes, job_key_id=JOB_KEY_B)
        # Write only 2 of 3 spans (1 missing) AND corrupt span 0's output with Job B's key!
        corrupt_span = copy.deepcopy(detail_b["spans"][0])
        corrupt_span["attributes"]["langfuse.observation.output"] = "corrupted-value"
        storage.upsert_spans(bt.mapped_trace_id, [corrupt_span, detail_b["spans"][1]])

        st = self._state_for("trace-high-turn-1")
        reconciler = DeliveryReconciler(
            SignozTelemetryImportVerifier(storage),
            space,
            agent,
            JOB_KEY_B,
            settling_timeout_seconds=0.0,
            max_retries=0,
            clock=_FakeClock().clock,
            sleeper=_FakeClock().sleep,
        )
        reconciler.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="timeout-corrupt",
                outcome="write_timeout",
                trace_ids=(st.mapped_trace_id,),
            ),
            {st.mapped_trace_id: st},
        )
        reconciler.reconcile_trace(st)
        self.assertEqual(st.delivery_state, "verify_mismatch")
        self.assertEqual(st.error_category, "value_mismatch_with_job_key")
        self.assertEqual(reconciler.consecutive_verify_mismatches, 1)


class TelemetryImportReportAndNavigationTests(SimpleTestCase, _SampleFixtureMixin):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.namespace, cls.built = cls._build_sample_traces()

    def _make_job(
        self,
        *,
        job_uuid: str = "job-report-001",
        job_state: str = "completed_with_errors",
        closed_at: datetime | None = None,
        journal_pruned_at: datetime | None = None,
        job_settings: dict[str, Any] | None = None,
        left_behind: dict[str, Any] | None = None,
    ) -> JobReportMetadata:
        return JobReportMetadata(
            job_uuid=job_uuid,
            space_uuid=SPACE_UUID,
            target_agent_uuid=DEFAULT_AGENT_UUID,
            source_type="langfuse",
            source_namespace=self.namespace,
            mapping_version=1,
            id_scheme=1,
            job_state=job_state,
            window_from=PRIMARY_WINDOW_FROM,
            window_to=PRIMARY_WINDOW_TO,
            started_at=datetime(2026, 11, 12, 10, 0, 0, tzinfo=timezone.utc),
            finished_at=datetime(2026, 11, 12, 10, 2, 0, tzinfo=timezone.utc),
            closed_at=closed_at,
            journal_pruned_at=journal_pruned_at,
            aivision_version="0.8.0-test",
            job_settings=job_settings
            or {
                "rate_limit_rps": 5.0,
                "secret_key": "sk-must-be-stripped",
                "credentials_ciphertext": "enc-must-be-stripped",
                "nested": {"api_key": "strip-me", "batch_max_spans": 500},
            },
            left_behind=left_behind
            or {"scores_left_behind": 2, "window_bounded": True},
        )

    def test_navigation_bounds_ms_outward_rounding_zero_duration_and_stage_edge(
        self,
    ) -> None:
        # Exact 0-duration span at exact ms -> advances exclusive upper bound by +1 ms!
        self.assertEqual(
            navigation_bounds_ms(1_794_300_000_000_000_000, 1_794_300_000_000_000_000),
            (1_794_300_000_000, 1_794_300_000_001),
        )
        # Sub-millisecond start floored, sub-millisecond end ceiled outward
        self.assertEqual(
            navigation_bounds_ms(1_000_000_450, 1_005_000_001),
            (1000, 1006),
        )
        # Multi-span trace ending in a zero-duration span at an exact ms boundary:
        # exclusive upper bound advances +1 ms so `timestamp < to_ms` includes it.
        self.assertEqual(
            navigation_bounds_ms(1_700_000_000_000_000_000, 1_700_000_005_000_000_000),
            (1_700_000_000_000, 1_700_000_005_001),
        )
        # Stage-edge crossing trace (trace-boundary-crossing extends past PRIMARY_WINDOW_TO)
        bt_boundary = self.built["trace-boundary-crossing"]
        assert bt_boundary.expectation is not None
        nav_from, nav_to = navigation_bounds_ms(
            bt_boundary.expectation.expected_start_ns,
            bt_boundary.expectation.expected_end_ns,
        )
        self.assertLess(nav_from, int(PRIMARY_WINDOW_TO.timestamp() * 1000))
        self.assertGreater(nav_to, int(PRIMARY_WINDOW_TO.timestamp() * 1000))

    def test_verified_traces_pagination_session_filter_missing_parent_and_statuses(
        self,
    ) -> None:
        store = InMemoryJournalStore()
        job = self._make_job()
        verified_at = datetime(2026, 11, 12, 10, 1, 0, tzinfo=timezone.utc)

        # Add 3 verified traces (including missing_parent and boundary-crossing) + 1 already_present + 1 unrelated job
        records = [
            TraceJournalRecord(
                id=1,
                job_uuid=job.job_uuid,
                source_trace_id="trace-high-turn-1",
                mapped_trace_id=self.built["trace-high-turn-1"].mapped_trace_id,
                delivery_state="verified",
                source_completeness="complete",
                mapped_session_id=self.built["trace-high-turn-1"].mapped_session_id,
                expected_span_count=3,
                observed_start_ns=self.built["trace-high-turn-1"].expectation.expected_start_ns,  # type: ignore[union-attr]
                observed_end_ns=self.built["trace-high-turn-1"].expectation.expected_end_ns,  # type: ignore[union-attr]
                verified_at=verified_at,
            ),
            TraceJournalRecord(
                id=2,
                job_uuid=job.job_uuid,
                source_trace_id="trace-missing-parent",
                mapped_trace_id=self.built["trace-missing-parent"].mapped_trace_id,
                delivery_state="verified",
                source_completeness="missing_parent",
                mapped_session_id=None,
                expected_span_count=1,
                observed_start_ns=self.built["trace-missing-parent"].expectation.expected_start_ns,  # type: ignore[union-attr]
                observed_end_ns=self.built["trace-missing-parent"].expectation.expected_end_ns,  # type: ignore[union-attr]
                verified_at=verified_at,
            ),
            TraceJournalRecord(
                id=3,
                job_uuid=job.job_uuid,
                source_trace_id="trace-boundary-crossing",
                mapped_trace_id=self.built["trace-boundary-crossing"].mapped_trace_id,
                delivery_state="verified",
                source_completeness="complete",
                mapped_session_id=self.built["trace-boundary-crossing"].mapped_session_id,
                expected_span_count=2,
                observed_start_ns=self.built["trace-boundary-crossing"].expectation.expected_start_ns,  # type: ignore[union-attr]
                observed_end_ns=self.built["trace-boundary-crossing"].expectation.expected_end_ns,  # type: ignore[union-attr]
                verified_at=verified_at,
            ),
            TraceJournalRecord(
                id=4,
                job_uuid=job.job_uuid,
                source_trace_id="trace-iso-alpha",
                mapped_trace_id=self.built["trace-iso-alpha"].mapped_trace_id,
                delivery_state="already_present",
                source_completeness="complete",
                expected_span_count=1,
            ),
            # Unrelated job record must NEVER appear in this job's navigation!
            TraceJournalRecord(
                id=5,
                job_uuid="other-job-999",
                source_trace_id="other-trace",
                mapped_trace_id="ff" * 16,
                delivery_state="verified",
                observed_start_ns=1_000_000_000,
                observed_end_ns=2_000_000_000,
                verified_at=verified_at,
            ),
        ]
        store.add_trace_records(records)

        # Page 1 (limit=2)
        p1 = list_verified_traces(job, store, limit=2)
        self.assertEqual(p1["target_agent_uuid"], DEFAULT_AGENT_UUID)
        self.assertEqual(p1["status"], "verified_available")
        self.assertTrue(p1["has_more"])
        self.assertEqual(p1["next_cursor"], "2")
        self.assertEqual(len(p1["items"]), 2)
        # missing_parent warning retained on verified write!
        self.assertEqual(p1["items"][1]["source_completeness"], "missing_parent")
        self.assertTrue(p1["items"][1]["incomplete_source_warning"])

        # Page 2 via cursor
        p2 = list_verified_traces(job, store, cursor=p1["next_cursor"], limit=2)
        self.assertFalse(p2["has_more"])
        self.assertIsNone(p2["next_cursor"])
        self.assertEqual(len(p2["items"]), 1)
        self.assertEqual(
            p2["items"][0]["mapped_trace_id"],
            self.built["trace-boundary-crossing"].mapped_trace_id,
        )

        # Exact mapped_session_id filter derived from raw session ID
        derived = derive_mapped_session_filter(self.namespace, "sess-high-token-01")
        filtered = list_verified_traces(job, store, mapped_session_id=derived)
        self.assertEqual(len(filtered["items"]), 1)
        self.assertEqual(
            filtered["items"][0]["mapped_trace_id"],
            self.built["trace-high-turn-1"].mapped_trace_id,
        )

        # Status variants: unchanged_only, pending_verification, no_verified_writes
        unchanged_job = self._make_job(job_uuid="job-unchanged", job_state="completed")
        store.add_trace_record(
            TraceJournalRecord(
                id=10,
                job_uuid="job-unchanged",
                source_trace_id="trace-iso-alpha",
                mapped_trace_id=self.built["trace-iso-alpha"].mapped_trace_id,
                delivery_state="already_present",
            )
        )
        self.assertEqual(
            list_verified_traces(unchanged_job, store)["status"], "unchanged_only"
        )

        pending_job = self._make_job(job_uuid="job-running", job_state="running")
        self.assertEqual(
            list_verified_traces(pending_job, store)["status"], "pending_verification"
        )

        empty_job = self._make_job(job_uuid="job-failed", job_state="failed")
        self.assertEqual(
            list_verified_traces(empty_job, store)["status"], "no_verified_writes"
        )

    def test_compact_report_excludes_unrelated_data_preserves_unknown_and_caps_failures(
        self,
    ) -> None:
        store = InMemoryJournalStore()
        job = self._make_job()
        verified_at = datetime(2026, 11, 12, 10, 1, 0, tzinfo=timezone.utc)

        # Seed primary-window sample traces into job journal:
        # Verified: high-turn-1 (3 spans, 6200 tokens), missing-usage (1 span, None tokens!),
        #           boundary-crossing (2 spans, 400 tokens), missing-parent (1 span, no billable),
        #           degraded-timing (2 spans, no billable), billing-and-media (2 spans, 1000 tokens)
        # Already present: iso-alpha (1 span, 4000 tokens - MUST NOT enter verified_totals!)
        # Non-success: zero-observations (trace_without_observations) + 3 synthetic source_failed (cap=2 -> truncated!)
        # Unrelated live/other-job trace: 99,999 tokens - MUST BE COMPLETELY EXCLUDED!
        next_id = 1
        for src_id in (
            "trace-high-turn-1",
            "trace-missing-usage",
            "trace-boundary-crossing",
            "trace-missing-parent",
            "trace-degraded-timing",
            "trace-billing-and-media",
        ):
            bt = self.built[src_id]
            assert bt.expectation is not None
            store.add_trace_record(
                TraceJournalRecord(
                    id=next_id,
                    job_uuid=job.job_uuid,
                    source_trace_id=src_id,
                    mapped_trace_id=bt.mapped_trace_id,
                    delivery_state="verified",
                    source_completeness=bt.completeness,
                    stage_id="stage-1",
                    mapped_session_id=bt.mapped_session_id,
                    expected_span_count=len(bt.expectation.expected_span_ids),
                    observed_start_ns=bt.expectation.expected_start_ns,
                    observed_end_ns=bt.expectation.expected_end_ns,
                    known_usage=bt.expectation.known_usage,
                    usage_coverage=bt.expectation.usage_coverage,
                    verified_at=verified_at,
                    anomalies=bt.anomalies,
                )
            )
            next_id += 1

        # Already-present trace (4,000 tokens) must stay separate from verified totals!
        bt_iso = self.built["trace-iso-alpha"]
        assert bt_iso.expectation is not None
        store.add_trace_record(
            TraceJournalRecord(
                id=next_id,
                job_uuid=job.job_uuid,
                source_trace_id="trace-iso-alpha",
                mapped_trace_id=bt_iso.mapped_trace_id,
                delivery_state="already_present",
                source_completeness=bt_iso.completeness,
                expected_span_count=1,
                known_usage=bt_iso.expectation.known_usage,
                usage_coverage=bt_iso.expectation.usage_coverage,
            )
        )
        next_id += 1

        # Zero-observation trace
        bt_zero = self.built["trace-zero-observations"]
        store.add_trace_record(
            TraceJournalRecord(
                id=next_id,
                job_uuid=job.job_uuid,
                source_trace_id="trace-zero-observations",
                mapped_trace_id=bt_zero.mapped_trace_id,
                delivery_state="trace_without_observations",
                source_completeness="trace_without_observations",
                expected_span_count=0,
            )
        )
        next_id += 1

        # 3 failed traces to exercise bounded per-category cap=2 + truncation flag
        for i in range(3):
            store.add_trace_record(
                TraceJournalRecord(
                    id=next_id,
                    job_uuid=job.job_uuid,
                    source_trace_id=f"trace-failed-{i}",
                    mapped_trace_id=f"{i:032x}",
                    delivery_state="source_failed",
                    source_completeness="complete",
                    fetched=False,
                )
            )
            next_id += 1

        # Duplicate mapped_trace_id row in journal must be counted ONCE!
        store.add_trace_record(
            TraceJournalRecord(
                id=next_id + 100,
                job_uuid=job.job_uuid,
                source_trace_id="trace-high-turn-1",
                mapped_trace_id=self.built["trace-high-turn-1"].mapped_trace_id,
                delivery_state="verified",
                source_completeness="complete",
                expected_span_count=3,
                known_usage=self.built["trace-high-turn-1"].expectation.known_usage,  # type: ignore[union-attr]
                usage_coverage=self.built["trace-high-turn-1"].expectation.usage_coverage,  # type: ignore[union-attr]
            )
        )

        # Unrelated other-job / live record with 99,999 tokens -> MUST NOT leak into report!
        store.add_trace_record(
            TraceJournalRecord(
                id=next_id,
                job_uuid="unrelated-live-job",
                source_trace_id="live-trace-unrelated",
                mapped_trace_id="ee" * 16,
                delivery_state="verified",
                expected_span_count=50,
                known_usage=KnownUsage(input=50000, output=49999, total=99999),
                usage_coverage=UsageCoverage(billable_calls=5, known_calls=5),
            )
        )

        # Batch audit stats (retries must NOT inflate logical counts!)
        store.add_batch_stats(
            job.job_uuid,
            BatchAuditStats(
                stage_id="stage-1",
                batches_sent=4,
                partial_acceptances=1,
                rejected_spans=2,
                timeouts=1,
                retries=3,
                backoff_events=2,
            ),
        )

        report = build_compact_report(job, store, non_success_id_cap=2)
        report_json = json.dumps(report)

        # Logical counts strictly job-scoped, uninflated by retries or unrelated traffic
        self.assertEqual(report["counts"]["discovered_traces"], 11)
        self.assertEqual(report["counts"]["fetched_traces"], 8)
        self.assertEqual(report["counts"]["verified"], 6)
        self.assertEqual(report["counts"]["already_present"], 1)
        self.assertEqual(report["counts"]["non_success"], 4)

        # Independent source_completeness breakdown (missing_parent verified trace counted in BOTH!)
        self.assertEqual(report["source_completeness"]["missing_parent"], 1)
        self.assertEqual(report["source_completeness"]["trace_without_observations"], 1)

        # Verified totals: ONLY the 6 verified traces (3+1+2+1+2+2 = 11 spans; 6200+400+1000 = 7600 known tokens)
        # Notice: iso-alpha (4000, already_present) & unrelated (99999) are EXCLUDED!
        self.assertEqual(report["verified_totals"]["traces"], 6)
        self.assertEqual(report["verified_totals"]["spans"], 11)
        self.assertEqual(report["verified_totals"]["known_usage"]["total"], 7600)
        self.assertEqual(report["verified_totals"]["known_usage"]["input"], 6100)
        self.assertEqual(report["verified_totals"]["known_usage"]["output"], 1500)
        self.assertEqual(report["verified_totals"]["known_usage"]["reasoning"], 0)
        self.assertEqual(report["verified_totals"]["usage_coverage"]["billable_calls"], 4)
        self.assertEqual(report["verified_totals"]["usage_coverage"]["known_calls"], 3)
        self.assertFalse(report["verified_totals"]["usage_coverage"]["complete"])
        self.assertEqual(
            report["verified_totals"]["usage_coverage"]["unknown_reason"],
            "usage_missing",
        )

        # Batch audit recorded separately
        self.assertEqual(report["batch_audit"]["partial_acceptances"], 1)
        self.assertEqual(report["batch_audit"]["rejected_spans"], 2)
        self.assertEqual(report["batch_audit"]["timeouts"], 1)
        self.assertEqual(report["batch_audit"]["retries"], 3)
        self.assertEqual(report["batch_audit"]["backoff_events"], 2)

        # Anomalies & left_behind preserved
        self.assertEqual(report["anomalies"]["end_time_missing"], 1)
        self.assertEqual(report["anomalies"]["end_time_before_start"], 1)
        self.assertEqual(report["anomalies"]["unresolved_media"], 2)
        self.assertEqual(report["left_behind"]["scores_left_behind"], 2)

        # Non-success IDs bounded to cap=2 with truncated=True
        self.assertTrue(report["non_success_ids_truncated"])
        sf = report["non_success_source_trace_ids"]["source_failed"]
        self.assertEqual(sf["count"], 3)
        self.assertEqual(len(sf["source_trace_ids"]), 2)
        self.assertTrue(sf["truncated"])

        # Succeeded trace IDs, credentials, and raw payloads NEVER appear in compact report!
        self.assertNotIn("trace-high-turn-1", report_json)
        self.assertNotIn("trace-iso-alpha", report_json)
        self.assertNotIn("sk-must-be-stripped", report_json)
        self.assertNotIn("enc-must-be-stripped", report_json)
        self.assertNotIn("strip-me", report_json)
        self.assertEqual(report["job_settings"]["rate_limit_rps"], 5.0)
        self.assertEqual(report["job_settings"]["nested"]["batch_max_spans"], 500)

    def test_compact_report_preserves_measured_zero_vs_unknown_none(self) -> None:
        store = InMemoryJournalStore()
        job_zero = self._make_job(job_uuid="job-zero-tokens")
        store.add_trace_record(
            TraceJournalRecord(
                id=1,
                job_uuid="job-zero-tokens",
                source_trace_id="t-zero",
                mapped_trace_id="01" * 16,
                delivery_state="verified",
                expected_span_count=1,
                known_usage=KnownUsage(input=0, output=0, total=0),
                usage_coverage=UsageCoverage(billable_calls=1, known_calls=1),
            )
        )
        rep_zero = build_compact_report(job_zero, store)
        self.assertEqual(rep_zero["verified_totals"]["known_usage"]["total"], 0)
        self.assertTrue(rep_zero["verified_totals"]["usage_coverage"]["complete"])

        job_unknown = self._make_job(job_uuid="job-unknown-tokens")
        store.add_trace_record(
            TraceJournalRecord(
                id=2,
                job_uuid="job-unknown-tokens",
                source_trace_id="t-unknown",
                mapped_trace_id="02" * 16,
                delivery_state="verified",
                expected_span_count=1,
                known_usage=KnownUsage(),
                usage_coverage=UsageCoverage(
                    billable_calls=1, known_calls=0, unknown_reason="usage_missing"
                ),
            )
        )
        rep_unknown = build_compact_report(job_unknown, store)
        self.assertIsNone(rep_unknown["verified_totals"]["known_usage"]["total"])
        self.assertFalse(rep_unknown["verified_totals"]["usage_coverage"]["complete"])
        self.assertEqual(
            rep_unknown["verified_totals"]["usage_coverage"]["unknown_reason"],
            "usage_missing",
        )

    def test_streaming_ndjson_audit_export_bounded_chunks_and_headers(self) -> None:
        store = InMemoryJournalStore()
        job = self._make_job(job_uuid="job-audit-stream")
        store.add_trace_records(
            [
                TraceJournalRecord(
                    id=1,
                    job_uuid=job.job_uuid,
                    source_trace_id="src-1",
                    mapped_trace_id="11" * 16,
                    delivery_state="verified",
                ),
                TraceJournalRecord(
                    id=2,
                    job_uuid=job.job_uuid,
                    source_trace_id="src-failed",
                    mapped_trace_id="22" * 16,
                    delivery_state="verify_mismatch",
                ),
                TraceJournalRecord(
                    id=3,
                    job_uuid=job.job_uuid,
                    source_trace_id="src-2",
                    mapped_trace_id="33" * 16,
                    delivery_state="already_present",
                ),
                TraceJournalRecord(
                    id=4,
                    job_uuid=job.job_uuid,
                    source_trace_id="src-3",
                    mapped_trace_id="44" * 16,
                    delivery_state="verified",
                ),
            ]
        )

        # Bounded chunk_size=2 yields 2 chunks covering the 3 confirmed/unchanged rows
        chunks = list(iter_imported_trace_ids_ndjson(job, store, chunk_size=2))
        self.assertEqual(len(chunks), 2)

        response = build_audit_export_response(job, store, chunk_size=2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/x-ndjson; charset=utf-8")
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(response["X-AIVision-Audit-Only"], "true")

        body = b"".join(response.streaming_content).decode("utf-8")
        rows = [json.loads(line) for line in body.strip().splitlines()]
        self.assertEqual(
            rows,
            [
                {"source_trace_id": "src-1", "mapped_trace_id": "11" * 16, "outcome": "verified"},
                {"source_trace_id": "src-2", "mapped_trace_id": "33" * 16, "outcome": "already_present"},
                {"source_trace_id": "src-3", "mapped_trace_id": "44" * 16, "outcome": "verified"},
            ],
        )

    def test_journal_expiry_410_both_pruned_and_delayed_cleanup_after_30_days(
        self,
    ) -> None:
        store = InMemoryJournalStore()
        closed_at = datetime(2026, 11, 1, 0, 0, 0, tzinfo=timezone.utc)

        # 1. Delayed physical pruning: closed_at + 30d reached, journal_pruned_at is still None -> 410!
        delayed_job = self._make_job(
            job_uuid="job-delayed-prune",
            job_state="closed",
            closed_at=closed_at,
            journal_pruned_at=None,
        )
        store.add_trace_record(
            TraceJournalRecord(
                id=1,
                job_uuid="job-delayed-prune",
                source_trace_id="src-1",
                mapped_trace_id="11" * 16,
                delivery_state="verified",
                observed_start_ns=1_000_000_000,
                observed_end_ns=2_000_000_000,
            )
        )

        # Still accessible 1 minute before 30-day mark
        before_expiry = closed_at + timedelta(days=29, hours=23, minutes=59)
        self.assertEqual(
            len(list_verified_traces(delayed_job, store, now=before_expiry)["items"]), 1
        )

        # At exact 30-day expiry -> HTTP 410 on BOTH verified-traces and NDJSON export (before streaming!)
        at_expiry = closed_at + timedelta(days=30)
        with self.assertRaises(JournalExpiredError) as err_nav:
            list_verified_traces(delayed_job, store, now=at_expiry)
        self.assertEqual(err_nav.exception.http_status, 410)
        self.assertEqual(err_nav.exception.code, JOURNAL_EXPIRED_ERROR_CODE)

        with self.assertRaises(JournalExpiredError) as err_stream:
            build_audit_export_response(delayed_job, store, now=at_expiry)
        self.assertEqual(err_stream.exception.http_status, 410)
        self.assertEqual(err_stream.exception.code, JOURNAL_EXPIRED_ERROR_CODE)

        # 2. Explicitly pruned job (`journal_pruned_at` set) -> HTTP 410 immediately!
        pruned_job = self._make_job(
            job_uuid="job-pruned",
            job_state="closed",
            closed_at=closed_at,
            journal_pruned_at=closed_at + timedelta(days=1),
        )
        with self.assertRaises(JournalExpiredError) as err_pruned:
            iter_imported_trace_ids_ndjson(
                pruned_job, store, now=closed_at + timedelta(days=2)
            )
        self.assertEqual(err_pruned.exception.http_status, 410)
        self.assertEqual(err_pruned.exception.to_api_error()["code"], 410)

    def test_untouched_pending_trace_skipped_in_reconcile_batch_and_direct_reconcile_trace(
        self,
    ) -> None:
        """Never-dispatched pending traces must stay pending and never be sent during reconciliation."""
        space, agent = _make_space_and_agent()
        clock = _FakeClock()
        bt1 = self.built["trace-high-turn-1"]
        bt2 = self.built["trace-missing-usage"]
        assert bt1.expectation is not None
        assert bt2.expectation is not None

        queried_trace_ids: list[str] = []

        class _TrackingProvider(_MutableStorageProvider):
            def get_trace_detail(
                self, query: TraceDetailQuery, *, _prices: Any = None
            ) -> dict[str, Any]:
                queried_trace_ids.append(query.trace_id)
                return super().get_trace_detail(query, _prices=_prices)

        # Storage is empty so T1 fails to verify after clean_accept
        provider = _TrackingProvider()
        reconciler = DeliveryReconciler(
            SignozTelemetryImportVerifier(provider),
            space,
            agent,
            JOB_KEY_B,
            settling_timeout_seconds=0.5,
            initial_poll_delay_seconds=0.25,
            max_retries=1,
            clock=clock.clock,
            sleeper=clock.sleep,
            rng=lambda: 0.5,
        )

        st1 = TraceDeliveryState(
            source_trace_id="trace-high-turn-1",
            mapped_trace_id=bt1.mapped_trace_id,
            expectation=bt1.expectation,
            part_span_ids=(bt1.expectation.expected_span_ids,),
        )
        st2 = TraceDeliveryState(
            source_trace_id="trace-missing-usage",
            mapped_trace_id=bt2.mapped_trace_id,
            expectation=bt2.expectation,
            part_span_ids=(bt2.expectation.expected_span_ids,),
        )
        # Only T1 was dispatched; T2 is untouched pending (attempts=0, accepted_parts=empty)
        reconciler.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="b-t1",
                outcome="clean_accept",
                trace_ids=(bt1.mapped_trace_id,),
            ),
            {bt1.mapped_trace_id: st1},
        )

        sent_trace_ids: list[str] = []

        def _send_parts(
            trace_state: TraceDeliveryState, part_indices: tuple[int, ...]
        ) -> BatchDeliveryOutcome:
            sent_trace_ids.append(trace_state.mapped_trace_id)
            return BatchDeliveryOutcome(
                batch_id="b-retry",
                outcome="clean_accept",
                trace_ids=(trace_state.mapped_trace_id,),
            )

        processed = reconciler.reconcile_batch(
            [st2, st1],
            send_parts=_send_parts,
            stop_on_first_verified=True,
        )
        self.assertEqual([s.source_trace_id for s in processed], ["trace-high-turn-1"])
        self.assertEqual(st1.delivery_state, "absent_after_write")
        self.assertEqual(st2.delivery_state, "pending")
        self.assertEqual(st2.attempts, 0)
        self.assertNotIn(bt2.mapped_trace_id, sent_trace_ids)
        self.assertNotIn(bt2.mapped_trace_id, queried_trace_ids)

        # Direct reconcile_trace and reconcile_in_flight on untouched pending trace also skip it
        reconciler.reconcile_trace(st2, send_parts=_send_parts)
        self.assertEqual(st2.delivery_state, "pending")
        self.assertEqual(st2.attempts, 0)
        reconciler.reconcile_in_flight(st2)
        self.assertEqual(st2.delivery_state, "pending")
        self.assertNotIn(bt2.mapped_trace_id, sent_trace_ids)
        self.assertNotIn(bt2.mapped_trace_id, queried_trace_ids)

        # Control: a multipart trace with ONLY part 0 accepted and part 1 still queued
        # must stay pending without sending queued part 1 as a retry, while a trace
        # with BOTH parts dispatched retries ONLY the missing part.
        bt_multi = self.built["trace-billing-and-media"]
        assert bt_multi.normalized_otlp_bytes is not None
        assert bt_multi.expectation is not None
        spans_all = bt_multi.expectation.expected_span_ids
        all_multi_spans = _stamp_detail(
            bt_multi.normalized_otlp_bytes, job_key_id=JOB_KEY_B
        )["spans"]
        part0_spans = [s for s in all_multi_spans if s["span_id"] == spans_all[0]]
        part1_spans = [s for s in all_multi_spans if s["span_id"] != spans_all[0]]

        st_partial = TraceDeliveryState(
            source_trace_id="trace-billing-and-media",
            mapped_trace_id=bt_multi.mapped_trace_id,
            expectation=bt_multi.expectation,
            part_span_ids=((spans_all[0],), spans_all[1:]),
        )
        reconciler.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="b-partial",
                outcome="clean_accept",
                trace_ids=(bt_multi.mapped_trace_id,),
            ),
            {bt_multi.mapped_trace_id: st_partial},
            batch_parts={bt_multi.mapped_trace_id: (0,)},
        )
        self.assertEqual(st_partial.delivery_state, "pending")
        self.assertEqual(st_partial.attempts, 1)
        self.assertEqual(st_partial.accepted_parts, {0})
        self.assertEqual(st_partial.dispatched_parts, {0})
        provider.upsert_spans(bt_multi.mapped_trace_id, part0_spans)
        reconciler.reconcile_trace(st_partial, send_parts=_send_parts)
        self.assertEqual(st_partial.delivery_state, "pending")
        self.assertEqual(st_partial.retries_used, 0)
        self.assertNotIn(bt_multi.mapped_trace_id, sent_trace_ids)

        # Now dispatch part 1 as well: only missing part 1 is retried and trace verifies
        reconciler.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="b-part1",
                outcome="clean_accept",
                trace_ids=(bt_multi.mapped_trace_id,),
            ),
            {bt_multi.mapped_trace_id: st_partial},
            batch_parts={bt_multi.mapped_trace_id: (1,)},
        )
        self.assertEqual(st_partial.delivery_state, "accepted_unverified")
        self.assertEqual(st_partial.dispatched_parts, {0, 1})
        retried_parts: list[tuple[int, ...]] = []

        def _send_missing_part(
            state: TraceDeliveryState, parts: tuple[int, ...]
        ) -> BatchDeliveryOutcome:
            retried_parts.append(parts)
            if 1 in parts:
                provider.upsert_spans(state.mapped_trace_id, part1_spans)
            return BatchDeliveryOutcome(
                batch_id="b-retry-part1",
                outcome="clean_accept",
                trace_ids=(state.mapped_trace_id,),
            )

        reconciler.reconcile_trace(st_partial, send_parts=_send_missing_part)
        self.assertEqual(retried_parts, [(1,)])
        self.assertEqual(st_partial.delivery_state, "verified")

    def test_cancellation_and_guard_loss_during_check_expectation_block_retry_send(
        self,
    ) -> None:
        """Cancellation or lease loss triggered inside check_expectation must block send_parts."""
        space, agent = _make_space_and_agent()
        bt = self.built["trace-high-turn-1"]
        assert bt.normalized_otlp_bytes is not None
        assert bt.expectation is not None

        for mode in ("cancel_during_refresh", "lease_lost_during_refresh"):
            with self.subTest(mode=mode):
                clock = _FakeClock()
                # Store only 2 of 3 spans so retryable missing_spans occurs
                partial_detail = _stamp_detail(
                    bt.normalized_otlp_bytes, job_key_id=JOB_KEY_B
                )
                provider = _MutableStorageProvider()
                provider.upsert_spans(bt.mapped_trace_id, partial_detail["spans"][:2])

                lease_ok = [True]
                send_calls = [0]
                reconciler_holder: list[DeliveryReconciler] = []

                def _check_expectation(
                    source_trace_id: str,
                    expected_digest: str,
                    m: str = mode,
                ) -> bool:
                    if m == "cancel_during_refresh":
                        reconciler_holder[0].request_cancel()
                    else:
                        lease_ok[0] = False
                    return True

                reconciler = DeliveryReconciler(
                    SignozTelemetryImportVerifier(provider),
                    space,
                    agent,
                    JOB_KEY_B,
                    settling_timeout_seconds=0.2,
                    initial_poll_delay_seconds=0.2,
                    max_retries=2,
                    clock=clock.clock,
                    sleeper=clock.sleep,
                    rng=lambda: 0.5,
                    check_lease=lambda: lease_ok[0],
                    check_expectation=_check_expectation,
                )
                reconciler_holder.append(reconciler)

                st = TraceDeliveryState(
                    source_trace_id="trace-high-turn-1",
                    mapped_trace_id=bt.mapped_trace_id,
                    expectation=bt.expectation,
                    part_span_ids=(bt.expectation.expected_span_ids,),
                )
                reconciler.record_batch_outcome(
                    BatchDeliveryOutcome(
                        batch_id="b-guard",
                        outcome="partial_acceptance",
                        trace_ids=(bt.mapped_trace_id,),
                        rejected_spans=1,
                    ),
                    {bt.mapped_trace_id: st},
                )

                def _send_parts(
                    trace_state: TraceDeliveryState, part_indices: tuple[int, ...]
                ) -> BatchDeliveryOutcome:
                    send_calls[0] += 1
                    return BatchDeliveryOutcome(
                        batch_id="b-guard-retry",
                        outcome="clean_accept",
                        trace_ids=(trace_state.mapped_trace_id,),
                    )

                reconciler.reconcile_trace(st, send_parts=_send_parts)
                self.assertEqual(send_calls[0], 0)
                self.assertEqual(st.retries_used, 0)
                self.assertEqual(reconciler.stats.retries, 0)
                self.assertEqual(st.delivery_state, "delivery_uncertain")
                if mode == "cancel_during_refresh":
                    self.assertFalse(reconciler.can_dispatch())
                    self.assertEqual(st.error_category, "cancelled_before_retry")
                else:
                    self.assertEqual(st.error_category, "lease_lost")

    def test_tripped_circuit_breaker_blocks_direct_reconcile_trace_retries(
        self,
    ) -> None:
        """Once 5 mismatches trip the breaker, direct reconcile_trace must not send retries."""
        space, agent = _make_space_and_agent()
        clock = _FakeClock()
        bt = self.built["trace-high-turn-1"]
        assert bt.normalized_otlp_bytes is not None
        assert bt.expectation is not None

        # Wrong value stamped with JOB_KEY_B forces non-retryable verify_mismatch
        tampered = _stamp_detail(bt.normalized_otlp_bytes, job_key_id=JOB_KEY_B)
        tampered["spans"][0]["name"] = "tampered-mismatch-name"
        provider = _MutableStorageProvider()
        provider.upsert_spans(bt.mapped_trace_id, tampered["spans"])

        reconciler = DeliveryReconciler(
            SignozTelemetryImportVerifier(provider),
            space,
            agent,
            JOB_KEY_B,
            settling_timeout_seconds=0.2,
            initial_poll_delay_seconds=0.2,
            max_retries=2,
            clock=clock.clock,
            sleeper=clock.sleep,
            rng=lambda: 0.5,
        )

        # Trip the 5-mismatch circuit breaker
        for idx in range(5):
            st = TraceDeliveryState(
                source_trace_id=f"mismatch-{idx}",
                mapped_trace_id=bt.mapped_trace_id,
                expectation=bt.expectation,
                part_span_ids=(bt.expectation.expected_span_ids,),
            )
            reconciler.record_batch_outcome(
                BatchDeliveryOutcome(
                    batch_id=f"b-mm-{idx}",
                    outcome="clean_accept",
                    trace_ids=(bt.mapped_trace_id,),
                ),
                {bt.mapped_trace_id: st},
            )
            reconciler.reconcile_trace(st)

        self.assertTrue(reconciler.circuit_breaker_tripped)
        self.assertFalse(reconciler.can_dispatch())

        # Now test direct reconcile_trace for a 6th trace with a retryable missing part
        bt6 = self.built["trace-billing-and-media"]
        assert bt6.normalized_otlp_bytes is not None
        assert bt6.expectation is not None
        partial6 = _stamp_detail(bt6.normalized_otlp_bytes, job_key_id=JOB_KEY_B)
        provider.upsert_spans(bt6.mapped_trace_id, partial6["spans"][:1])

        st6 = TraceDeliveryState(
            source_trace_id="trace-billing-and-media",
            mapped_trace_id=bt6.mapped_trace_id,
            expectation=bt6.expectation,
            part_span_ids=(bt6.expectation.expected_span_ids,),
        )
        reconciler.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="b-t6",
                outcome="partial_acceptance",
                trace_ids=(bt6.mapped_trace_id,),
                rejected_spans=1,
            ),
            {bt6.mapped_trace_id: st6},
        )
        send_calls = [0]

        def _send_parts(
            trace_state: TraceDeliveryState, part_indices: tuple[int, ...]
        ) -> BatchDeliveryOutcome:
            send_calls[0] += 1
            return BatchDeliveryOutcome(
                batch_id="b-t6-retry",
                outcome="clean_accept",
                trace_ids=(trace_state.mapped_trace_id,),
            )

        reconciler.reconcile_trace(st6, send_parts=_send_parts)
        self.assertEqual(send_calls[0], 0)
        self.assertEqual(st6.retries_used, 0)
        self.assertEqual(st6.delivery_state, "delivery_uncertain")
        self.assertEqual(st6.error_category, "verify_mismatch_circuit_breaker")

        # Read-only reconcile_in_flight still preserves already-committed writes!
        bt7 = self.built["trace-missing-usage"]
        assert bt7.normalized_otlp_bytes is not None
        assert bt7.expectation is not None
        provider.upsert_spans(
            bt7.mapped_trace_id,
            _stamp_detail(bt7.normalized_otlp_bytes, job_key_id=JOB_KEY_B)["spans"],
        )
        st7 = TraceDeliveryState(
            source_trace_id="trace-missing-usage",
            mapped_trace_id=bt7.mapped_trace_id,
            expectation=bt7.expectation,
            part_span_ids=(bt7.expectation.expected_span_ids,),
        )
        reconciler.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="b-t7",
                outcome="clean_accept",
                trace_ids=(bt7.mapped_trace_id,),
            ),
            {bt7.mapped_trace_id: st7},
        )
        reconciler.reconcile_in_flight(st7)
        self.assertEqual(st7.delivery_state, "verified")
        self.assertEqual(send_calls[0], 0)

    def test_list_verified_traces_mixed_failure_is_not_unchanged_only(self) -> None:
        """Terminal jobs with already_present + any non-success or failed state must not return unchanged_only."""
        for failure_state in ("verify_mismatch", "partially_rejected", "delivery_uncertain"):
            with self.subTest(failure_state=failure_state):
                store = InMemoryJournalStore()
                job = self._make_job(
                    job_uuid=f"job-mixed-{failure_state}",
                    job_state="completed_with_errors",
                )
                store.add_trace_records(
                    [
                        TraceJournalRecord(
                            id=1,
                            job_uuid=job.job_uuid,
                            source_trace_id="src-ap",
                            mapped_trace_id="aa" * 16,
                            delivery_state="already_present",
                        ),
                        TraceJournalRecord(
                            id=2,
                            job_uuid=job.job_uuid,
                            source_trace_id="src-fail",
                            mapped_trace_id="bb" * 16,
                            delivery_state=failure_state,
                        ),
                    ]
                )
                nav = list_verified_traces(job, store)
                self.assertEqual(nav["status"], "no_verified_writes")
                self.assertEqual(nav["already_present_count"], 1)
                self.assertEqual(nav["non_success_count"], 1)
                self.assertEqual(nav["items"], [])

        # Failed terminal job with 1 already_present and 0 recorded failure rows
        failed_store = InMemoryJournalStore()
        failed_job = self._make_job(job_uuid="job-failed-ap", job_state="failed")
        failed_store.add_trace_record(
            TraceJournalRecord(
                id=1,
                job_uuid=failed_job.job_uuid,
                source_trace_id="src-ap",
                mapped_trace_id="cc" * 16,
                delivery_state="already_present",
            )
        )
        failed_nav = list_verified_traces(failed_job, failed_store)
        self.assertEqual(failed_nav["status"], "no_verified_writes")
        self.assertEqual(failed_nav["already_present_count"], 1)

        # Pure unchanged replay control: completed with 2 already_present and 0 non-success
        pure_store = InMemoryJournalStore()
        pure_job = self._make_job(job_uuid="job-pure-unchanged", job_state="completed")
        pure_store.add_trace_records(
            [
                TraceJournalRecord(
                    id=1,
                    job_uuid=pure_job.job_uuid,
                    source_trace_id="src-ap-1",
                    mapped_trace_id="d1" * 16,
                    delivery_state="already_present",
                ),
                TraceJournalRecord(
                    id=2,
                    job_uuid=pure_job.job_uuid,
                    source_trace_id="src-ap-2",
                    mapped_trace_id="d2" * 16,
                    delivery_state="already_present",
                ),
            ]
        )
        pure_nav = list_verified_traces(pure_job, pure_store)
        self.assertEqual(pure_nav["status"], "unchanged_only")
        self.assertEqual(pure_nav["already_present_count"], 2)
        self.assertEqual(pure_nav["non_success_count"], 0)

    def test_normalize_persisted_delivery_state_boundary_and_recovery_distinction(
        self,
    ) -> None:
        """Persisted pre-dispatch states normalize to pending cleanly while preserving untouched vs interrupted recovery."""
        self.assertEqual(normalize_persisted_delivery_state("discovered"), "pending")
        self.assertEqual(normalize_persisted_delivery_state("pending_dispatch"), "pending")
        self.assertEqual(normalize_persisted_delivery_state("verified"), "verified")
        with self.assertRaises(ValueError):
            normalize_persisted_delivery_state("unknown_state")

        # Persisted rows mapped via boundary helper validate cleanly in TraceJournalRecord
        store = InMemoryJournalStore()
        job = self._make_job(job_uuid="job-boundary-map", job_state="running")
        store.add_trace_records(
            [
                TraceJournalRecord(
                    id=1,
                    job_uuid=job.job_uuid,
                    source_trace_id="src-discovered",
                    mapped_trace_id="e1" * 16,
                    delivery_state=normalize_persisted_delivery_state("discovered"),
                    attempts=0,
                ),
                TraceJournalRecord(
                    id=2,
                    job_uuid=job.job_uuid,
                    source_trace_id="src-pending-dispatch",
                    mapped_trace_id="e2" * 16,
                    delivery_state=normalize_persisted_delivery_state("pending_dispatch"),
                    attempts=1,
                ),
            ]
        )
        nav = list_verified_traces(job, store)
        self.assertEqual(nav["status"], "pending_verification")
        report = build_compact_report(job, store)
        self.assertEqual(report["delivery"]["pending"], 2)

        # Pre-send (attempts=0) stays untouched in reconciler; post-send (attempts=1) reconciles!
        space, agent = _make_space_and_agent()
        bt1 = self.built["trace-missing-usage"]
        bt2 = self.built["trace-billing-and-media"]
        assert bt1.normalized_otlp_bytes is not None
        assert bt1.expectation is not None
        assert bt2.normalized_otlp_bytes is not None
        assert bt2.expectation is not None
        provider = _MutableStorageProvider()
        provider.upsert_spans(
            bt2.mapped_trace_id,
            _stamp_detail(bt2.normalized_otlp_bytes, job_key_id=JOB_KEY_B)["spans"],
        )
        reconciler = DeliveryReconciler(
            SignozTelemetryImportVerifier(provider),
            space,
            agent,
            JOB_KEY_B,
            settling_timeout_seconds=0.1,
            initial_poll_delay_seconds=0.1,
        )
        untouched = TraceDeliveryState(
            source_trace_id="src-discovered",
            mapped_trace_id=bt1.mapped_trace_id,
            expectation=bt1.expectation,
            part_span_ids=(bt1.expectation.expected_span_ids,),
            delivery_state=normalize_persisted_delivery_state("discovered"),
            attempts=0,
        )
        interrupted = TraceDeliveryState(
            source_trace_id="src-pending-dispatch",
            mapped_trace_id=bt2.mapped_trace_id,
            expectation=bt2.expectation,
            part_span_ids=(bt2.expectation.expected_span_ids,),
            delivery_state=normalize_persisted_delivery_state("pending_dispatch"),
            attempts=1,
        )
        processed = reconciler.reconcile_batch([untouched, interrupted])
        self.assertEqual([s.source_trace_id for s in processed], ["src-pending-dispatch"])
        self.assertEqual(untouched.delivery_state, "pending")
        self.assertEqual(interrupted.delivery_state, "verified")

    def test_queued_multipart_never_retried_or_counted_as_mismatch_and_uncertain_part_isolated(
        self,
    ) -> None:
        """Queued parts must stay pending with zero retries/mismatches; uncertain dispatched parts retry only themselves."""
        space, agent = _make_space_and_agent()
        bt = self.built["trace-billing-and-media"]
        assert bt.normalized_otlp_bytes is not None
        assert bt.expectation is not None
        spans_all = bt.expectation.expected_span_ids
        self.assertGreaterEqual(len(spans_all), 2)

        def make_multipart_state(idx: int) -> tuple[TraceDeliveryState, list[dict[str, Any]], list[dict[str, Any]]]:
            detail = _stamp_detail(bt.normalized_otlp_bytes, job_key_id=JOB_KEY_B)
            fake_tid = f"{idx + 1:032x}"
            detail["traceId"] = fake_tid
            for span in detail["spans"]:
                span["trace_id"] = fake_tid
            exp = build_verification_expectation_from_detail(detail, project_id=SPACE_UUID)
            e_spans = exp.expected_span_ids
            p0 = [s for s in detail["spans"] if s["span_id"] == e_spans[0]]
            p1 = [s for s in detail["spans"] if s["span_id"] != e_spans[0]]
            st = TraceDeliveryState(
                source_trace_id=f"src-queued-{idx}",
                mapped_trace_id=fake_tid,
                expectation=exp,
                part_span_ids=((e_spans[0],), e_spans[1:]),
            )
            return st, p0, p1

        # 1. With zero settling time & a sender: 1 trace with only part 0 accepted + stored stays pending, 0 sends
        provider_sender = _MutableStorageProvider()
        reconciler_sender = DeliveryReconciler(
            SignozTelemetryImportVerifier(provider_sender),
            space,
            agent,
            JOB_KEY_B,
            settling_timeout_seconds=0.0,
        )
        st_q, p0_q, _p1_q = make_multipart_state(0)
        reconciler_sender.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="b-q0",
                outcome="clean_accept",
                trace_ids=(st_q.mapped_trace_id,),
            ),
            {st_q.mapped_trace_id: st_q},
            batch_parts={st_q.mapped_trace_id: (0,)},
        )
        provider_sender.upsert_spans(st_q.mapped_trace_id, p0_q)
        sent_parts_log: list[tuple[str, tuple[int, ...]]] = []

        def _recorder_send(state: TraceDeliveryState, parts: tuple[int, ...]) -> BatchDeliveryOutcome:
            sent_parts_log.append((state.mapped_trace_id, parts))
            return BatchDeliveryOutcome(
                batch_id="b-unexpected-retry",
                outcome="clean_accept",
                trace_ids=(state.mapped_trace_id,),
            )

        reconciler_sender.reconcile_batch([st_q], send_parts=_recorder_send)
        self.assertEqual(st_q.delivery_state, "pending")
        self.assertEqual(st_q.retries_used, 0)
        self.assertEqual(reconciler_sender.stats.retries, 0)
        self.assertEqual(sent_parts_log, [])

        # 2. Without a sender: 5 traces with only part 0 accepted + stored must NOT become verify_mismatch or trip breaker
        provider_nosender = _MutableStorageProvider()
        reconciler_nosender = DeliveryReconciler(
            SignozTelemetryImportVerifier(provider_nosender),
            space,
            agent,
            JOB_KEY_B,
            settling_timeout_seconds=0.0,
            mismatch_circuit_breaker_threshold=5,
        )
        queued_states: list[TraceDeliveryState] = []
        for idx in range(5):
            st_i, p0_i, _ = make_multipart_state(idx + 10)
            reconciler_nosender.record_batch_outcome(
                BatchDeliveryOutcome(
                    batch_id=f"b-ns-{idx}",
                    outcome="clean_accept",
                    trace_ids=(st_i.mapped_trace_id,),
                ),
                {st_i.mapped_trace_id: st_i},
                batch_parts={st_i.mapped_trace_id: (0,)},
            )
            provider_nosender.upsert_spans(st_i.mapped_trace_id, p0_i)
            queued_states.append(st_i)

        # 6th trace has both parts dispatched and stored -> MUST be processed and verified
        st_sixth, p0_6, p1_6 = make_multipart_state(99)
        reconciler_nosender.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="b-6th",
                outcome="clean_accept",
                trace_ids=(st_sixth.mapped_trace_id,),
            ),
            {st_sixth.mapped_trace_id: st_sixth},
            batch_parts={st_sixth.mapped_trace_id: (0, 1)},
        )
        provider_nosender.upsert_spans(st_sixth.mapped_trace_id, p0_6 + p1_6)

        processed_ns = reconciler_nosender.reconcile_batch(queued_states + [st_sixth])
        self.assertFalse(reconciler_nosender.circuit_breaker_tripped)
        self.assertEqual(reconciler_nosender.consecutive_verify_mismatches, 0)
        for st_i in queued_states:
            self.assertEqual(st_i.delivery_state, "pending")
        self.assertEqual(st_sixth.delivery_state, "verified")
        self.assertEqual([s.mapped_trace_id for s in processed_ns], [st_sixth.mapped_trace_id])

        # 3. Uncertain send on part 0 (write_timeout), part 1 still queued: preserves dispatched_parts={0},
        # retries ONLY part 0 (never part 1), and returns to pending once part 0 is confirmed.
        provider_unc = _MutableStorageProvider()
        reconciler_unc = DeliveryReconciler(
            SignozTelemetryImportVerifier(provider_unc),
            space,
            agent,
            JOB_KEY_B,
            settling_timeout_seconds=0.0,
        )
        st_unc, p0_unc, p1_unc = make_multipart_state(50)
        reconciler_unc.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="b-unc-p0",
                outcome="write_timeout",
                trace_ids=(st_unc.mapped_trace_id,),
            ),
            {st_unc.mapped_trace_id: st_unc},
            batch_parts={st_unc.mapped_trace_id: (0,)},
        )
        self.assertEqual(st_unc.delivery_state, "delivery_uncertain")
        self.assertEqual(st_unc.dispatched_parts, {0})
        self.assertEqual(st_unc.accepted_parts, set())

        unc_retries: list[tuple[int, ...]] = []

        def _send_unc_part(state: TraceDeliveryState, parts: tuple[int, ...]) -> BatchDeliveryOutcome:
            unc_retries.append(parts)
            if 0 in parts:
                provider_unc.upsert_spans(state.mapped_trace_id, p0_unc)
            return BatchDeliveryOutcome(
                batch_id="b-unc-retry-p0",
                outcome="clean_accept",
                trace_ids=(state.mapped_trace_id,),
            )

        reconciler_unc.reconcile_trace(st_unc, send_parts=_send_unc_part)
        self.assertEqual(unc_retries, [(0,)])
        self.assertEqual(st_unc.delivery_state, "pending")
        self.assertEqual(st_unc.dispatched_parts, {0})
        self.assertEqual(st_unc.accepted_parts, {0})
        self.assertFalse(st_unc.ever_clean_accepted)
        self.assertEqual(reconciler_unc.consecutive_verify_mismatches, 0)

        # Control: if part 1 subsequently hits write_timeout and is reconciled without a sender,
        # it must remain delivery_uncertain (not verify_mismatch) because all parts were never clean-accepted.
        reconciler_unc.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="b-unc-p1",
                outcome="write_timeout",
                trace_ids=(st_unc.mapped_trace_id,),
            ),
            {st_unc.mapped_trace_id: st_unc},
            batch_parts={st_unc.mapped_trace_id: (1,)},
        )
        self.assertEqual(st_unc.dispatched_parts, {0, 1})
        reconciler_unc.reconcile_trace(st_unc, send_parts=None)
        self.assertEqual(st_unc.delivery_state, "delivery_uncertain")
        self.assertEqual(st_unc.batch_reason, "write_timeout")
        self.assertEqual(st_unc.error_category, "missing_spans")
        self.assertEqual(reconciler_unc.consecutive_verify_mismatches, 0)

        # Now reconcile_batch with a sender retries ONLY missing part 1 and settles to verified.
        p1_retries: list[tuple[int, ...]] = []

        def _send_p1_only(state: TraceDeliveryState, parts: tuple[int, ...]) -> BatchDeliveryOutcome:
            p1_retries.append(parts)
            if 1 in parts:
                provider_unc.upsert_spans(state.mapped_trace_id, p1_unc)
            return BatchDeliveryOutcome(
                batch_id="b-unc-retry-p1",
                outcome="clean_accept",
                trace_ids=(state.mapped_trace_id,),
            )

        reconciler_unc.reconcile_batch([st_unc], send_parts=_send_p1_only)
        self.assertEqual(p1_retries, [(1,)])
        self.assertEqual(st_unc.delivery_state, "verified")
        self.assertTrue(st_unc.ever_clean_accepted)

    def test_cancellation_and_lease_loss_during_final_target_check_block_send_direct_and_batch(
        self,
    ) -> None:
        """Cancellation or lease loss triggered inside the final check_target_active must block send_parts."""
        space, agent = _make_space_and_agent()
        bt = self.built["trace-billing-and-media"]
        assert bt.normalized_otlp_bytes is not None
        assert bt.expectation is not None
        spans_all = bt.expectation.expected_span_ids
        all_spans = _stamp_detail(bt.normalized_otlp_bytes, job_key_id=JOB_KEY_B)["spans"]
        part0_spans = [s for s in all_spans if s["span_id"] == spans_all[0]]
        part1_spans = [s for s in all_spans if s["span_id"] != spans_all[0]]

        for caller in ("direct", "batch"):
            for stop_mode in ("cancel_during_target_check", "lease_lost_during_target_check"):
                with self.subTest(caller=caller, stop_mode=stop_mode):
                    provider = _MutableStorageProvider()
                    provider.upsert_spans(bt.mapped_trace_id, part0_spans)
                    lease_ok = [True]
                    target_calls = [0]
                    send_calls = [0]
                    reconciler_holder: list[DeliveryReconciler] = []

                    def _check_target_active(
                        sm: str = stop_mode,
                        tc: list[int] = target_calls,
                        lo: list[bool] = lease_ok,
                        rh: list[DeliveryReconciler] = reconciler_holder,
                    ) -> bool:
                        tc[0] += 1
                        if tc[0] == 2:
                            if sm == "cancel_during_target_check":
                                rh[0].request_cancel()
                            else:
                                lo[0] = False
                        return True

                    def _send_parts(
                        state: TraceDeliveryState,
                        parts: tuple[int, ...],
                        sc: list[int] = send_calls,
                    ) -> BatchDeliveryOutcome:
                        sc[0] += 1
                        return BatchDeliveryOutcome(
                            batch_id="b-should-not-send",
                            outcome="clean_accept",
                            trace_ids=(state.mapped_trace_id,),
                        )

                    reconciler = DeliveryReconciler(
                        SignozTelemetryImportVerifier(provider),
                        space,
                        agent,
                        JOB_KEY_B,
                        settling_timeout_seconds=0.0,
                        check_lease=lambda lo=lease_ok: lo[0],
                        check_target_active=_check_target_active,
                        check_expectation=lambda _sid, _dig: True,
                    )
                    reconciler_holder.append(reconciler)

                    state = TraceDeliveryState(
                        source_trace_id="trace-billing-and-media",
                        mapped_trace_id=bt.mapped_trace_id,
                        expectation=bt.expectation,
                        part_span_ids=((spans_all[0],), spans_all[1:]),
                    )
                    reconciler.record_batch_outcome(
                        BatchDeliveryOutcome(
                            batch_id="b-both",
                            outcome="clean_accept",
                            trace_ids=(bt.mapped_trace_id,),
                        ),
                        {bt.mapped_trace_id: state},
                        batch_parts={bt.mapped_trace_id: (0, 1)},
                    )

                    if caller == "direct":
                        reconciler.reconcile_trace(state, send_parts=_send_parts)
                    else:
                        reconciler.reconcile_batch([state], send_parts=_send_parts)

                    self.assertEqual(target_calls[0], 2)
                    self.assertEqual(send_calls[0], 0)
                    self.assertEqual(state.retries_used, 0)
                    self.assertEqual(reconciler.stats.retries, 0)
                    self.assertEqual(state.delivery_state, "delivery_uncertain")
                    if stop_mode == "cancel_during_target_check":
                        self.assertFalse(reconciler.can_dispatch())
                        self.assertEqual(state.error_category, "cancelled_before_retry")
                    else:
                        self.assertEqual(state.error_category, "lease_lost")

                    # Read-only in-flight settlement must still succeed once storage catches up
                    provider.upsert_spans(bt.mapped_trace_id, part1_spans)
                    reconciler.reconcile_in_flight(state)
                    self.assertEqual(state.delivery_state, "verified")
                    self.assertEqual(send_calls[0], 0)

    def test_list_verified_traces_keeps_cancelling_in_progress_vs_completed_replay(
        self,
    ) -> None:
        """running -> cancelling -> cancelled must yield pending_verification -> pending_verification -> no_verified_writes."""
        store = InMemoryJournalStore()
        job_uuid = "job-cancel-transition"
        store.add_trace_record(
            TraceJournalRecord(
                id=1,
                job_uuid=job_uuid,
                source_trace_id="src-ap-only",
                mapped_trace_id="ef" * 16,
                delivery_state="already_present",
            )
        )

        statuses = []
        for state in ("running", "cancelling", "cancelled"):
            nav = list_verified_traces(
                self._make_job(job_uuid=job_uuid, job_state=state), store
            )
            statuses.append(nav["status"])
            self.assertEqual(nav["already_present_count"], 1)
            self.assertEqual(nav["non_success_count"], 0)
        self.assertEqual(
            statuses,
            ["pending_verification", "pending_verification", "no_verified_writes"],
        )

        # Successful terminal replay control
        completed_nav = list_verified_traces(
            self._make_job(job_uuid=job_uuid, job_state="completed"), store
        )
        self.assertEqual(completed_nav["status"], "unchanged_only")
        self.assertEqual(completed_nav["already_present_count"], 1)
        self.assertEqual(completed_nav["non_success_count"], 0)

    def test_replay_queued_part_with_prior_job_data_stays_pending_without_tripping_breaker(
        self,
    ) -> None:
        """During replay, when dispatched part 0 matches Job B and queued part 1 still holds Job A's data, all 6 traces stay pending."""
        space, agent = _make_space_and_agent()
        bt = self.built["trace-billing-and-media"]
        assert bt.normalized_otlp_bytes is not None
        assert bt.expectation is not None
        self.assertGreaterEqual(len(bt.expectation.expected_span_ids), 2)

        provider = _MutableStorageProvider()
        reconciler = DeliveryReconciler(
            SignozTelemetryImportVerifier(provider),
            space,
            agent,
            JOB_KEY_B,
            settling_timeout_seconds=0.0,
            mismatch_circuit_breaker_threshold=5,
        )

        replay_states: list[TraceDeliveryState] = []
        job_b_parts_by_tid: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}

        for idx in range(6):
            fake_tid = f"{idx + 200:032x}"
            detail_a = _stamp_detail(bt.normalized_otlp_bytes, job_key_id=JOB_KEY_A)
            detail_a["traceId"] = fake_tid
            for span in detail_a["spans"]:
                span["trace_id"] = fake_tid
                span["attributes"]["langfuse.observation.output"] = f'"job-a-v{idx}"'
                span["attributes"].pop("gen_ai.output.messages", None)

            # Job A already stored BOTH part 0 and part 1
            provider.upsert_spans(fake_tid, detail_a["spans"])

            # Job B changes BOTH parts
            detail_b = _stamp_detail(bt.normalized_otlp_bytes, job_key_id=JOB_KEY_B)
            detail_b["traceId"] = fake_tid
            for span in detail_b["spans"]:
                span["trace_id"] = fake_tid
                span["attributes"]["langfuse.observation.output"] = f'"job-b-v{idx}"'
                span["attributes"].pop("gen_ai.output.messages", None)

            exp_b = build_verification_expectation_from_detail(
                detail_b, project_id=SPACE_UUID
            )
            e_spans = exp_b.expected_span_ids
            b_part0 = [s for s in detail_b["spans"] if s["span_id"] == e_spans[0]]
            b_part1 = [s for s in detail_b["spans"] if s["span_id"] != e_spans[0]]
            job_b_parts_by_tid[fake_tid] = (b_part0, b_part1)

            st = TraceDeliveryState(
                source_trace_id=f"src-replay-{idx}",
                mapped_trace_id=fake_tid,
                expectation=exp_b,
                part_span_ids=((e_spans[0],), e_spans[1:]),
            )
            # Job B sends ONLY part 0 and hits write_timeout; part 1 is still queued
            reconciler.record_batch_outcome(
                BatchDeliveryOutcome(
                    batch_id=f"b-replay-p0-{idx}",
                    outcome="write_timeout",
                    trace_ids=(fake_tid,),
                ),
                {fake_tid: st},
                batch_parts={fake_tid: (0,)},
            )
            replay_states.append(st)

        retried_log: list[tuple[str, tuple[int, ...]]] = []

        def _retry_part0_only(
            state: TraceDeliveryState, parts: tuple[int, ...]
        ) -> BatchDeliveryOutcome:
            retried_log.append((state.mapped_trace_id, parts))
            b_part0, b_part1 = job_b_parts_by_tid[state.mapped_trace_id]
            if 0 in parts:
                provider.upsert_spans(state.mapped_trace_id, b_part0)
            if 1 in parts:
                provider.upsert_spans(state.mapped_trace_id, b_part1)
            return BatchDeliveryOutcome(
                batch_id=f"b-retry-{state.mapped_trace_id[:6]}",
                outcome="clean_accept",
                trace_ids=(state.mapped_trace_id,),
            )

        processed = reconciler.reconcile_batch(replay_states, send_parts=_retry_part0_only)
        self.assertEqual(len(processed), 6)
        self.assertFalse(reconciler.circuit_breaker_tripped)
        self.assertEqual(reconciler.consecutive_verify_mismatches, 0)
        # Only part 0 was retried for each trace; queued part 1 was NEVER retried
        self.assertEqual(
            retried_log,
            [(st.mapped_trace_id, (0,)) for st in replay_states],
        )
        for st in replay_states:
            self.assertEqual(st.delivery_state, "pending")
            self.assertEqual(st.dispatched_parts, {0})
            self.assertEqual(st.accepted_parts, {0})
            self.assertFalse(st.ever_clean_accepted)

        # Control 1: once Job B sends part 1 and both parts match Job B, trace verifies cleanly
        st_verify = replay_states[0]
        _, b_part1_verify = job_b_parts_by_tid[st_verify.mapped_trace_id]
        provider.upsert_spans(st_verify.mapped_trace_id, b_part1_verify)
        reconciler.record_batch_outcome(
            BatchDeliveryOutcome(
                batch_id="b-replay-p1-0",
                outcome="clean_accept",
                trace_ids=(st_verify.mapped_trace_id,),
            ),
            {st_verify.mapped_trace_id: st_verify},
            batch_parts={st_verify.mapped_trace_id: (1,)},
        )
        reconciler.reconcile_trace(st_verify, send_parts=_retry_part0_only)
        self.assertEqual(st_verify.delivery_state, "verified")

        # Control 2: genuine value mismatch with Job B's key on dispatched part 0 still counts as verify_mismatch
        st_bad = replay_states[1]
        bad_part0 = copy.deepcopy(job_b_parts_by_tid[st_bad.mapped_trace_id][0])
        bad_part0[0]["attributes"]["langfuse.observation.output"] = '"corrupted-b-value"'
        provider.upsert_spans(st_bad.mapped_trace_id, bad_part0)
        st_bad.delivery_state = "delivery_uncertain"
        reconciler.reconcile_trace(st_bad, send_parts=None)
        self.assertEqual(st_bad.delivery_state, "verify_mismatch")
        self.assertEqual(st_bad.error_category, "value_mismatch_with_job_key")
        self.assertEqual(reconciler.consecutive_verify_mismatches, 1)
