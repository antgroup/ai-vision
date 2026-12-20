"""Scoped SigNoz readback verifier for historical telemetry imports (RFC 0005 / #311).

Proves imported Traces directly against stored data using full native detail
(`SignozTraceProvider.get_trace_detail` with `view=None`) inside
`query_memory_scope`, enforcing:
- Exact Span ID set equality (rejecting missing, unexpected, and duplicate IDs)
- Trusted collector-stamped Space, Agent, and per-job `aivision.ingest.key_id`
- Per-Span SHA-256 canonical digest equality + root/session/usage invariants
- Narrow single-window reads for fresh imports (zero extra outside-window scans)
- Union-bounds + lightweight `view="count"` outside-window inventory proofs on
  replays with changed or unknown previous bounds
- Multi-window 31-day splitting, deduplication, and slice consistency checks
- Immediate release of raw span payloads after digesting
"""

from __future__ import annotations

import hashlib
import inspect
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import requests
from django.conf import settings

from apps.core.trace_query.memory_budget import query_memory_scope
from apps.core.trace_query.semantics.observations import timestamp_ns
from apps.core.trace_query.types import TraceDetailQuery, TraceQueryServiceError

from .contracts import (
    VerificationExpectation,
    VerificationLimitExceededError,
    VerificationResult,
)
from .expectation import (
    DEFAULT_MAX_EXPECTATION_BYTES,
    DEFAULT_MAX_EXPECTATION_SPANS,
    build_verification_expectation_from_detail,
    canonical_json_bytes,
)

MAX_QUERY_WINDOW_MS = 31 * 86_400_000
_NS_PER_MS = 1_000_000

SpanCounterFn = Callable[[Any, Any, str, int, int], int]


class _InconclusiveReadError(Exception):
    """Internal control-flow signal for inconclusive readback responses."""

    def __init__(
        self,
        error_category: str,
        *,
        evidence_gap: str | None = None,
    ) -> None:
        super().__init__(error_category)
        self.error_category = error_category
        self.evidence_gap = evidence_gap


class _VerifyMismatchError(Exception):
    """Internal control-flow signal for definitive structural mismatches."""

    def __init__(self, error_category: str) -> None:
        super().__init__(error_category)
        self.error_category = error_category


def bounds_ns_to_query_window_ms(start_ns: int, end_ns: int) -> tuple[int, int]:
    """Convert nanosecond bounds to half-open `[from_ms, to_ms)` covering all span starts.

    Because SigNoz filters `timestamp >= from AND timestamp < to`, advancing
    `to_ms` to `(end_ns // 1_000_000) + 1` guarantees any span starting at
    `end_ns` (including 0-duration spans at exact millisecond boundaries) falls
    strictly inside `[from_ms, to_ms)`.
    """
    if isinstance(start_ns, bool) or isinstance(end_ns, bool):
        raise ValueError("Nanosecond bounds must be integers")
    if start_ns > end_ns:
        raise ValueError(
            f"start_ns ({start_ns}) must be <= end_ns ({end_ns})"
        )
    from_ms = start_ns // _NS_PER_MS
    to_ms = (end_ns // _NS_PER_MS) + 1
    return from_ms, to_ms


def split_window_ms(
    from_ms: int, to_ms: int, *, max_window_ms: int = MAX_QUERY_WINDOW_MS
) -> list[tuple[int, int]]:
    """Split a half-open `[from_ms, to_ms)` interval into `<= max_window_ms` slices."""
    if max_window_ms <= 0:
        raise ValueError("max_window_ms must be positive")
    if from_ms >= to_ms:
        return []
    slices: list[tuple[int, int]] = []
    cursor = from_ms
    while cursor < to_ms:
        stop = min(cursor + max_window_ms, to_ms)
        slices.append((cursor, stop))
        cursor = stop
    return slices


def merge_query_intervals_ms(
    intervals: Sequence[tuple[int, int]],
    *,
    coalesce_gap_ms: int = MAX_QUERY_WINDOW_MS,
) -> list[tuple[int, int]]:
    """Merge overlapping or near-adjacent `[from_ms, to_ms)` intervals.

    When two intervals fit together inside a single `<= 31d` query window
    (`max_end - min_start <= coalesce_gap_ms`), coalesce them so replay bounds
    close in time execute in one detail request. Widely separated intervals stay
    disjoint so empty months in between are never fetched as full detail bodies.
    """
    valid = sorted((a, b) for a, b in intervals if a < b)
    if not valid:
        return []
    merged: list[tuple[int, int]] = [valid[0]]
    for start, end in valid[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end or (max(prev_end, end) - prev_start) <= coalesce_gap_ms:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def subtract_intervals_ms(
    horizon: tuple[int, int],
    covered: Sequence[tuple[int, int]],
) -> list[tuple[int, int]]:
    """Return sub-intervals of `horizon` not covered by any interval in `covered`."""
    h_start, h_end = horizon
    if h_start >= h_end:
        return []
    clipped = sorted(
        (max(a, h_start), min(b, h_end))
        for a, b in covered
        if b > h_start and a < h_end
    )
    if not clipped:
        return [(h_start, h_end)]
    # Merge clipped intervals first.
    normalized: list[tuple[int, int]] = [clipped[0]]
    for start, end in clipped[1:]:
        prev_start, prev_end = normalized[-1]
        if start <= prev_end:
            normalized[-1] = (prev_start, max(prev_end, end))
        else:
            normalized.append((start, end))

    outside: list[tuple[int, int]] = []
    cursor = h_start
    for start, end in normalized:
        if cursor < start:
            outside.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < h_end:
        outside.append((cursor, h_end))
    return outside


def _extract_span_resource(span: Mapping[str, Any]) -> dict[str, Any]:
    """Extract trusted collector-stamped resource attributes matching SignozTraceProvider."""
    resource: dict[str, Any] = {}
    raw_resource = span.get("resource")
    if isinstance(raw_resource, Mapping):
        inner = raw_resource.get("attributes")
        if isinstance(inner, Mapping):
            resource.update(inner)
        else:
            resource.update(raw_resource)
    raw_resource_attrs = span.get("resource_attributes")
    if isinstance(raw_resource_attrs, Mapping):
        resource.update(raw_resource_attrs)
    for key, value in span.items():
        if isinstance(key, str) and key.startswith("resource.attributes."):
            resource[key[len("resource.attributes.") :]] = value
    return resource


def _span_slice_fingerprint(span: Mapping[str, Any]) -> str:
    """Compute a deterministic fingerprint of a raw span for cross-slice consistency."""
    resource = _extract_span_resource(span)
    status = span.get("status")
    status_repr = (
        dict(status)
        if isinstance(status, Mapping)
        else {
            "code": span.get("status_code"),
            "message": span.get("status_message"),
        }
    )
    canonical = {
        "trace_id": span.get("trace_id") or span.get("traceId"),
        "span_id": span.get("span_id") or span.get("spanId") or span.get("id"),
        "parent_span_id": span.get("parent_span_id") or span.get("parentSpanId"),
        "name": span.get("name"),
        "start_time_unix_nano": timestamp_ns(
            span.get("start_time_unix_nano") or span.get("startTime")
        ),
        "end_time_unix_nano": timestamp_ns(
            span.get("end_time_unix_nano") or span.get("endTime")
        ),
        "status": status_repr,
        "attributes": (
            dict(span.get("attributes") or {})
            if isinstance(span.get("attributes"), Mapping)
            else {}
        ),
        "resource_identity": {
            "space_id": resource.get("aivision.space.id"),
            "agent_id": resource.get("aivision.agent.id"),
            "key_id": resource.get("aivision.ingest.key_id"),
            "import_source": resource.get("aivision.import.source"),
            "mapping_version": resource.get("aivision.import.mapping_version"),
        },
        "source_row_revision": span.get("source_row_revision"),
    }
    return hashlib.sha256(canonical_json_bytes(canonical)).hexdigest()


def _resolve_history_horizon_ms(
    now_ms: int,
    inventory_bounds_ns: tuple[int, int] | None = None,
    covered_intervals_ms: Sequence[tuple[int, int]] = (),
) -> tuple[int, int]:
    """Resolve deployment `[history_start_ms, now + future_skew)` matching NativeLangfuseService."""
    origin = getattr(settings, "AIVISION_NATIVE_TRACE_HISTORY_START", "")
    if hasattr(origin, "isoformat"):
        origin = origin.isoformat()
    start_ns = timestamp_ns(origin)
    if start_ns is None or start_ns < 0:
        raise _InconclusiveReadError(
            "history_origin_unconfigured",
            evidence_gap="full_inventory_unavailable",
        )
    skew = getattr(settings, "AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS", 300)
    maximum = getattr(settings, "AIVISION_NATIVE_TRACE_MAX_WINDOWS", 120)
    if (
        isinstance(skew, bool)
        or not isinstance(skew, int)
        or not 0 <= skew <= 86400
        or isinstance(maximum, bool)
        or not isinstance(maximum, int)
        or maximum < 1
    ):
        raise _InconclusiveReadError(
            "history_origin_invalid",
            evidence_gap="full_inventory_unavailable",
        )
    start_ms = start_ns // _NS_PER_MS
    end_ms = now_ms + skew * 1000
    if (
        start_ms >= end_ms
        or (end_ms - start_ms) > maximum * MAX_QUERY_WINDOW_MS
    ):
        raise _InconclusiveReadError(
            "history_window_limit_exceeded",
            evidence_gap="full_inventory_unavailable",
        )
    if inventory_bounds_ns is not None:
        # Archived Job bounds widen only the count probes, never the initial
        # detail fetch or the deployment's configured history origin.
        lower, upper = bounds_ns_to_query_window_ms(*inventory_bounds_ns)
        start_ms, end_ms = min(start_ms, lower), max(end_ms, upper)
        # Subtract intervals already covered by the full detail read before
        # enforcing the window cap on the remaining outside inventory.
        outside = subtract_intervals_ms((start_ms, end_ms), covered_intervals_ms)
        outside_ms = sum(out_end - out_start for out_start, out_end in outside)
        if outside_ms > maximum * MAX_QUERY_WINDOW_MS:
            raise _InconclusiveReadError(
                "history_window_limit_exceeded",
                evidence_gap="full_inventory_unavailable",
            )
    return start_ms, end_ms


def _compute_retryable_parts(
    part_span_ids: Sequence[Sequence[str]] | None,
    missing_span_ids: Sequence[str],
    stale_span_ids: Sequence[str],
) -> tuple[int, ...]:
    if not part_span_ids:
        return ()
    affected = set(missing_span_ids) | set(stale_span_ids)
    if not affected:
        return ()
    return tuple(
        idx
        for idx, part_ids in enumerate(part_span_ids)
        if any(str(sid) in affected for sid in part_ids)
    )


def _map_trace_query_error(exc: TraceQueryServiceError) -> _InconclusiveReadError:
    if exc.code == 3037:
        return _InconclusiveReadError("query_capacity_busy")
    if exc.code == 3036:
        return _InconclusiveReadError("query_byte_budget_exceeded")
    if exc.code == 3038:
        return _InconclusiveReadError(
            "history_window_limit_exceeded",
            evidence_gap="full_inventory_unavailable",
        )
    if exc.reason == "snapshot_changed":
        return _InconclusiveReadError(
            "snapshot_changed",
            evidence_gap="snapshot_changed",
        )
    if exc.reason in {"invalid_snapshot", "span_count_mismatch"}:
        return _InconclusiveReadError(
            "incomplete_detail_response",
            evidence_gap=exc.reason,
        )
    return _InconclusiveReadError("readback_query_error")


def _provider_accepts_prices_kwarg(provider: Any) -> bool:
    method = getattr(provider, "get_trace_detail", None)
    if not callable(method):
        return False
    try:
        sig = inspect.signature(method)
    except (TypeError, ValueError):
        return False
    return "_prices" in sig.parameters or any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        for param in sig.parameters.values()
    )


class SignozTelemetryImportVerifier:
    """Verifies imported Traces against stored SigNoz/OceanBase full native detail.

    Conforms to `TelemetryImportVerifier` in `contracts.py`.
    """

    def __init__(
        self,
        provider: Any | None = None,
        *,
        span_counter: SpanCounterFn | None = None,
        max_query_bytes: int | None = None,
        now_ms_fn: Callable[[], int] | None = None,
    ) -> None:
        if provider is None:
            # The standalone sample CLI imports this package before Django is configured.
            from apps.core.trace_query.signoz.provider import SignozTraceProvider

            provider = SignozTraceProvider()
        self._provider = provider
        self._accepts_prices_kwarg = _provider_accepts_prices_kwarg(self._provider)
        self._span_counter = span_counter
        self._max_query_bytes = max_query_bytes
        self._now_ms_fn = now_ms_fn or (lambda: time.time_ns() // _NS_PER_MS)

    def check_already_present(
        self,
        space: Any,
        agent: Any,
        expectation: VerificationExpectation,
        *,
        previous_bounds_ns: tuple[int, int] | None = None,
        check_full_inventory: bool = False,
        inventory_bounds_ns: tuple[int, int] | None = None,
        on_step: Callable[[], None] | None = None,
    ) -> VerificationResult:
        """Prove before sending whether the exact expected Trace is already stored.

        Requires exact Span ID set equality, matching Space & Agent, and exact
        canonical per-Span digests + root/session/usage invariants, WITHOUT
        requiring the current job's `aivision.ingest.key_id`.
        """
        return self._evaluate(
            space=space,
            agent=agent,
            expectation=expectation,
            job_key_id=None,
            part_span_ids=None,
            previous_bounds_ns=previous_bounds_ns,
            check_full_inventory=check_full_inventory,
            inventory_bounds_ns=inventory_bounds_ns,
            on_step=on_step,
        )

    def verify_trace(
        self,
        space: Any,
        agent: Any,
        job_key_id: str,
        expectation: VerificationExpectation,
        *,
        part_span_ids: Sequence[Sequence[str]] | None = None,
        previous_bounds_ns: tuple[int, int] | None = None,
        check_full_inventory: bool = False,
        inventory_bounds_ns: tuple[int, int] | None = None,
        read_target_last: bool = False,
        on_step: Callable[[], None] | None = None,
    ) -> VerificationResult:
        """Prove post-write that every expected Span was stored by this job.

        Requires exact Span ID set equality, trusted Space & Agent identity,
        collector-stamped `aivision.ingest.key_id == job_key_id` on EVERY
        expected span, and exact canonical per-Span digests + root/session/usage
        invariants.

        With full inventory enabled, `read_target_last` keeps target evidence
        recent for retry decisions after a potentially slow outside-window scan.
        """
        if not isinstance(job_key_id, str) or not job_key_id.strip():
            raise ValueError("job_key_id must be a non-empty string")
        return self._evaluate(
            space=space,
            agent=agent,
            expectation=expectation,
            job_key_id=job_key_id,
            part_span_ids=part_span_ids,
            previous_bounds_ns=previous_bounds_ns,
            check_full_inventory=check_full_inventory,
            inventory_bounds_ns=inventory_bounds_ns,
            read_target_last=read_target_last,
            on_step=on_step,
        )

    def _evaluate(
        self,
        *,
        space: Any,
        agent: Any,
        expectation: VerificationExpectation,
        job_key_id: str | None,
        part_span_ids: Sequence[Sequence[str]] | None,
        previous_bounds_ns: tuple[int, int] | None,
        check_full_inventory: bool,
        inventory_bounds_ns: tuple[int, int] | None = None,
        read_target_last: bool = False,
        on_step: Callable[[], None] | None = None,
    ) -> VerificationResult:
        if not expectation.expected_span_ids:
            raise ValueError("VerificationExpectation must contain at least one span ID")
        space_uuid = str(getattr(space, "uuid", "") or "").strip()
        agent_uuid = str(getattr(agent, "uuid", "") or "").strip()
        if not space_uuid or not agent_uuid:
            raise ValueError("space.uuid and agent.uuid are required for verification")

        pre_send = job_key_id is None
        intervals_ms = self._planned_detail_intervals(expectation, previous_bounds_ns)
        detail_slices: list[tuple[int, int]] = []
        for interval_start, interval_end in intervals_ms:
            detail_slices.extend(split_window_ms(interval_start, interval_end))

        try:
            with query_memory_scope(max_bytes=self._max_query_bytes):
                merged_spans: dict[str, dict[str, Any]] = {}
                fingerprints: dict[str, str] = {}

                def fetch_target() -> None:
                    self._fetch_detail_slices(
                        space=space,
                        agent=agent,
                        trace_id=expectation.mapped_trace_id,
                        slices=detail_slices,
                        merged_spans=merged_spans,
                        fingerprints=fingerprints,
                        on_step=on_step,
                    )

                target_last = read_target_last and check_full_inventory
                if not target_last:
                    fetch_target()

                if check_full_inventory:
                    horizon_ms = _resolve_history_horizon_ms(
                        self._now_ms_fn(),
                        inventory_bounds_ns,
                        covered_intervals_ms=intervals_ms,
                    )
                    outside_intervals = subtract_intervals_ms(horizon_ms, intervals_ms)
                    outside_slices: list[tuple[int, int]] = []
                    for out_start, out_end in outside_intervals:
                        outside_slices.extend(split_window_ms(out_start, out_end))
                    self._probe_outside_slices(
                        space=space,
                        agent=agent,
                        trace_id=expectation.mapped_trace_id,
                        outside_slices=outside_slices,
                        merged_spans=merged_spans,
                        fingerprints=fingerprints,
                        on_step=on_step,
                    )
                if target_last:
                    fetch_target()
        except _InconclusiveReadError as exc:
            return VerificationResult(
                delivery_state="delivery_uncertain",
                error_category=exc.error_category,
                evidence_gap=exc.evidence_gap,
            )
        except _VerifyMismatchError as exc:
            return VerificationResult(
                delivery_state="pending" if pre_send else "verify_mismatch",
                error_category=exc.error_category,
            )
        except TraceQueryServiceError as exc:
            mapped = _map_trace_query_error(exc)
            return VerificationResult(
                delivery_state="delivery_uncertain",
                error_category=mapped.error_category,
                evidence_gap=mapped.evidence_gap,
            )
        except requests.RequestException:
            return VerificationResult(
                delivery_state="delivery_uncertain",
                error_category="readback_transport_error",
            )

        # Extract trusted resource identities and compute canonical digests,
        # then drop all raw span payloads immediately.
        return self._compare_and_drop_payloads(
            merged_spans=merged_spans,
            space_uuid=space_uuid,
            agent_uuid=agent_uuid,
            job_key_id=job_key_id,
            expectation=expectation,
            part_span_ids=part_span_ids,
        )

    @staticmethod
    def _planned_detail_intervals(
        expectation: VerificationExpectation,
        previous_bounds_ns: tuple[int, int] | None,
    ) -> list[tuple[int, int]]:
        raw_intervals = [
            bounds_ns_to_query_window_ms(
                expectation.expected_start_ns,
                expectation.expected_end_ns,
            )
        ]
        if previous_bounds_ns is not None:
            prev_start_ns, prev_end_ns = previous_bounds_ns
            raw_intervals.append(
                bounds_ns_to_query_window_ms(prev_start_ns, prev_end_ns)
            )
        return merge_query_intervals_ms(raw_intervals)

    def _build_detail_query(
        self,
        *,
        space: Any,
        agent: Any,
        trace_id: str,
        from_ms: int,
        to_ms: int,
    ) -> TraceDetailQuery:
        params: dict[str, Any] = {
            "from": from_ms,
            "to": to_ms,
            "agent_uuid": str(agent.uuid),
        }
        agent_product = getattr(agent, "agent_product", None)
        if agent_product:
            params["agent_product"] = str(agent_product)
        return TraceDetailQuery(
            space=space,
            user=None,
            query_params=params,
            trace_id=trace_id,
        )

    def _fetch_single_detail_slice(
        self,
        *,
        space: Any,
        agent: Any,
        trace_id: str,
        from_ms: int,
        to_ms: int,
    ) -> list[dict[str, Any]]:
        query = self._build_detail_query(
            space=space,
            agent=agent,
            trace_id=trace_id,
            from_ms=from_ms,
            to_ms=to_ms,
        )
        try:
            if self._accepts_prices_kwarg:
                detail = self._provider.get_trace_detail(query, _prices=[])
            else:
                detail = self._provider.get_trace_detail(query)
        except TraceQueryServiceError as exc:
            if exc.code == 3019:
                return []
            raise _map_trace_query_error(exc) from exc

        return self._validate_full_detail_response(detail, trace_id=trace_id)

    @staticmethod
    def _validate_full_detail_response(
        detail: Any,
        *,
        trace_id: str,
    ) -> list[dict[str, Any]]:
        if not isinstance(detail, Mapping):
            raise _InconclusiveReadError(
                "incomplete_detail_response",
                evidence_gap="invalid_detail_payload",
            )
        view = detail.get("view")
        if view is not None:
            raise _InconclusiveReadError(
                "incomplete_detail_response",
                evidence_gap=f"non_full_detail_view:{view}",
            )
        if detail.get("truncated") is True:
            raise _InconclusiveReadError(
                "incomplete_detail_response",
                evidence_gap="truncated_detail_response",
            )
        meta = detail.get("meta")
        if meta is not None:
            if not isinstance(meta, Mapping):
                raise _InconclusiveReadError(
                    "incomplete_detail_response",
                    evidence_gap="invalid_detail_meta",
                )
            if meta.get("truncated") is True:
                raise _InconclusiveReadError(
                    "incomplete_detail_response",
                    evidence_gap="truncated_detail_response",
                )
            if meta.get("complete") is not True:
                raise _InconclusiveReadError(
                    "incomplete_detail_response",
                    evidence_gap="incomplete_detail_response",
                )

        spans = detail.get("spans")
        if not isinstance(spans, list):
            raise _InconclusiveReadError(
                "incomplete_detail_response",
                evidence_gap="invalid_detail_spans",
            )
        if not spans:
            return []

        # Non-empty full detail MUST prove completeness explicitly via meta.complete == True.
        if meta is None:
            raise _InconclusiveReadError(
                "incomplete_detail_response",
                evidence_gap="incomplete_detail_response",
            )
        detail_trace_id = detail.get("traceId")
        if detail_trace_id is not None and str(detail_trace_id) != trace_id:
            raise _InconclusiveReadError(
                "trace_id_mismatch",
                evidence_gap="trace_id_mismatch",
            )
        expected_span_count = meta.get("expectedSpanCount")
        if (
            isinstance(expected_span_count, int)
            and not isinstance(expected_span_count, bool)
            and expected_span_count != len(spans)
        ):
            raise _InconclusiveReadError(
                "incomplete_detail_response",
                evidence_gap="span_count_mismatch",
            )

        # Reject duplicate span IDs within a single slice immediately.
        seen_in_slice: set[str] = set()
        validated: list[dict[str, Any]] = []
        for raw_span in spans:
            if not isinstance(raw_span, Mapping):
                raise _InconclusiveReadError(
                    "incomplete_detail_response",
                    evidence_gap="invalid_span_object",
                )
            span_trace_id = raw_span.get("trace_id") or raw_span.get("traceId")
            if span_trace_id is not None and str(span_trace_id) != trace_id:
                raise _VerifyMismatchError("trace_id_mismatch")
            sid = raw_span.get("span_id") or raw_span.get("spanId") or raw_span.get("id")
            if not isinstance(sid, str) or not sid:
                raise _InconclusiveReadError(
                    "incomplete_detail_response",
                    evidence_gap="invalid_span_identity",
                )
            if sid in seen_in_slice:
                raise _VerifyMismatchError("duplicate_span_ids")
            seen_in_slice.add(sid)
            validated.append(dict(raw_span))
        return validated

    def _merge_slice_spans(
        self,
        slice_spans: Sequence[dict[str, Any]],
        merged_spans: dict[str, dict[str, Any]],
        fingerprints: dict[str, str],
    ) -> None:
        for span in slice_spans:
            sid = str(span.get("span_id") or span.get("spanId") or span.get("id"))
            fp = _span_slice_fingerprint(span)
            existing_fp = fingerprints.get(sid)
            if existing_fp is not None:
                if existing_fp != fp:
                    raise _InconclusiveReadError(
                        "inconsistent_window_slices",
                        evidence_gap="inconsistent_window_slices",
                    )
                continue
            merged_spans[sid] = span
            fingerprints[sid] = fp

    def _fetch_detail_slices(
        self,
        *,
        space: Any,
        agent: Any,
        trace_id: str,
        slices: Sequence[tuple[int, int]],
        merged_spans: dict[str, dict[str, Any]],
        fingerprints: dict[str, str],
        on_step: Callable[[], None] | None = None,
    ) -> None:
        for from_ms, to_ms in slices:
            if on_step is not None:
                on_step()
            slice_spans = self._fetch_single_detail_slice(
                space=space,
                agent=agent,
                trace_id=trace_id,
                from_ms=from_ms,
                to_ms=to_ms,
            )
            self._merge_slice_spans(slice_spans, merged_spans, fingerprints)

    def _count_slice_spans(
        self,
        *,
        space: Any,
        agent: Any,
        trace_id: str,
        from_ms: int,
        to_ms: int,
    ) -> int:
        if self._span_counter is not None:
            try:
                count = self._span_counter(space, agent, trace_id, from_ms, to_ms)
            except TraceQueryServiceError as exc:
                if exc.code == 3019:
                    return 0
                raise _map_trace_query_error(exc) from exc
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise _InconclusiveReadError(
                    "invalid_span_count",
                    evidence_gap="full_inventory_unavailable",
                )
            return count

        query = self._build_detail_query(
            space=space,
            agent=agent,
            trace_id=trace_id,
            from_ms=from_ms,
            to_ms=to_ms,
        )
        count_method = getattr(self._provider, "count_trace_spans", None)
        if callable(count_method):
            try:
                count = count_method(query)
            except TraceQueryServiceError as exc:
                if exc.code == 3019:
                    return 0
                raise _map_trace_query_error(exc) from exc
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise _InconclusiveReadError(
                    "invalid_span_count",
                    evidence_gap="full_inventory_unavailable",
                )
            return count

        context_fn = getattr(self._provider, "_context", None)
        params_fn = getattr(self._provider, "_params", None)
        if callable(context_fn) and callable(params_fn):
            try:
                client, config = context_fn(query)
                params = params_fn(query, config, agent_filter=True)
                count_params = {
                    k: v
                    for k, v in params.items()
                    if k not in ("fields", "orderBy", "trace_id", "page", "limit", "media_view")
                }
                count_result = client.get(
                    f"/api/v1/ai-vision/traces/{trace_id}",
                    params={**count_params, "view": "count"},
                )
            except TraceQueryServiceError as exc:
                if exc.code == 3019:
                    return 0
                raise _map_trace_query_error(exc) from exc
            if (
                not isinstance(count_result, Mapping)
                or count_result.get("view") != "count"
                or count_result.get("traceId") != trace_id
            ):
                raise _InconclusiveReadError(
                    "invalid_span_count",
                    evidence_gap="full_inventory_unavailable",
                )
            count = count_result.get("spanCount")
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise _InconclusiveReadError(
                    "invalid_span_count",
                    evidence_gap="full_inventory_unavailable",
                )
            return count

        raise _InconclusiveReadError(
            "full_inventory_unavailable",
            evidence_gap="full_inventory_unavailable",
        )

    def _probe_outside_slices(
        self,
        *,
        space: Any,
        agent: Any,
        trace_id: str,
        outside_slices: Sequence[tuple[int, int]],
        merged_spans: dict[str, dict[str, Any]],
        fingerprints: dict[str, str],
        on_step: Callable[[], None] | None = None,
    ) -> None:
        for from_ms, to_ms in outside_slices:
            if on_step is not None:
                on_step()
            span_count = self._count_slice_spans(
                space=space,
                agent=agent,
                trace_id=trace_id,
                from_ms=from_ms,
                to_ms=to_ms,
            )
            if span_count == 0:
                continue
            # Extra spans exist outside expected/previous bounds: fetch full detail
            # for ONLY this non-empty slice to surface exact unexpected span IDs.
            if on_step is not None:
                on_step()
            slice_spans = self._fetch_single_detail_slice(
                space=space,
                agent=agent,
                trace_id=trace_id,
                from_ms=from_ms,
                to_ms=to_ms,
            )
            if len(slice_spans) != span_count:
                raise _InconclusiveReadError(
                    "inconsistent_window_slices",
                    evidence_gap="inconsistent_window_slices",
                )
            self._merge_slice_spans(slice_spans, merged_spans, fingerprints)

    @staticmethod
    def _compare_and_drop_payloads(
        *,
        merged_spans: dict[str, dict[str, Any]],
        space_uuid: str,
        agent_uuid: str,
        job_key_id: str | None,
        expectation: VerificationExpectation,
        part_span_ids: Sequence[Sequence[str]] | None,
    ) -> VerificationResult:
        pre_send = job_key_id is None
        expected_ids = expectation.expected_span_ids
        expected_set = set(expected_ids)

        if not merged_spans:
            retryable_parts = _compute_retryable_parts(
                part_span_ids, expected_ids, ()
            )
            return VerificationResult(
                delivery_state="pending" if pre_send else "verify_mismatch",
                observed_start_ns=None,
                observed_end_ns=None,
                error_category="trace_absent",
                missing_span_ids=expected_ids,
                stale_span_ids=(),
                unexpected_span_ids=(),
                retryable_part_indices=retryable_parts,
            )

        # Extract trusted collector-stamped identity fields for every span before
        # building digests and dropping raw payloads.
        span_key_ids: dict[str, str | None] = {}
        scope_mismatch = False
        for sid, span in merged_spans.items():
            res = _extract_span_resource(span)
            res_space = str(res.get("aivision.space.id") or "").strip()
            res_agent = str(res.get("aivision.agent.id") or "").strip()
            if res_space != space_uuid or res_agent != agent_uuid:
                scope_mismatch = True
            raw_key = res.get("aivision.ingest.key_id")
            if isinstance(raw_key, str) and raw_key.strip():
                span_key_ids[sid] = raw_key.strip()
            else:
                span_key_ids[sid] = None

        raw_spans_list = list(merged_spans.values())
        merged_spans.clear()

        try:
            observed = build_verification_expectation_from_detail(
                {"traceId": expectation.mapped_trace_id, "spans": raw_spans_list},
                project_id=space_uuid,
                max_spans=max(len(raw_spans_list), DEFAULT_MAX_EXPECTATION_SPANS),
                max_bytes=max(
                    DEFAULT_MAX_EXPECTATION_BYTES,
                    len(raw_spans_list) * 512 + 65536,
                ),
            )
        except (ValueError, VerificationLimitExceededError):
            raw_spans_list.clear()
            return VerificationResult(
                delivery_state="pending" if pre_send else "verify_mismatch",
                error_category="invalid_stored_trace",
            )
        finally:
            # Drop raw span payloads immediately after canonical digest computation.
            raw_spans_list.clear()

        observed_start_ns = observed.expected_start_ns
        observed_end_ns = observed.expected_end_ns
        observed_set = set(observed.expected_span_ids)

        missing_span_ids = tuple(sorted(expected_set - observed_set))
        unexpected_span_ids = tuple(sorted(observed_set - expected_set))
        present_expected_ids = sorted(expected_set & observed_set)

        if scope_mismatch:
            return VerificationResult(
                delivery_state="pending" if pre_send else "verify_mismatch",
                observed_start_ns=observed_start_ns,
                observed_end_ns=observed_end_ns,
                error_category="scope_mismatch",
                missing_span_ids=missing_span_ids,
                unexpected_span_ids=unexpected_span_ids,
            )

        # In post-write verification, EVERY present expected span must expose a
        # collector-stamped `aivision.ingest.key_id`. Missing evidence is never
        # silently accepted or misclassified as a fake pass.
        missing_key_id = (
            not pre_send
            and any(span_key_ids.get(sid) is None for sid in present_expected_ids)
        )

        stale_list: list[str] = []
        value_mismatch_with_job_key = False
        for sid in present_expected_ids:
            digest_matches = observed.span_digests.get(sid) == expectation.span_digests.get(sid)
            key_val = span_key_ids.get(sid)
            key_matches = pre_send or (key_val == job_key_id)
            if not digest_matches and not pre_send and key_val == job_key_id:
                value_mismatch_with_job_key = True
            if not digest_matches or (not key_matches and key_val is not None):
                stale_list.append(sid)
        stale_span_ids = tuple(stale_list)
        retryable_parts = _compute_retryable_parts(
            part_span_ids, missing_span_ids, stale_span_ids
        )

        if missing_key_id:
            return VerificationResult(
                delivery_state="delivery_uncertain",
                observed_start_ns=observed_start_ns,
                observed_end_ns=observed_end_ns,
                error_category="missing_collector_key_id",
                missing_span_ids=missing_span_ids,
                stale_span_ids=stale_span_ids,
                unexpected_span_ids=unexpected_span_ids,
                retryable_part_indices=retryable_parts,
                evidence_gap="missing_collector_key_id",
            )

        if missing_span_ids or unexpected_span_ids or stale_span_ids:
            if unexpected_span_ids and missing_span_ids:
                error_category = "span_set_mismatch"
            elif unexpected_span_ids:
                error_category = "unexpected_span_ids"
            elif value_mismatch_with_job_key:
                error_category = "value_mismatch_with_job_key"
            elif missing_span_ids and stale_span_ids:
                error_category = "missing_and_stale_spans"
            elif missing_span_ids:
                error_category = "missing_spans"
            else:
                error_category = "stale_spans"
            return VerificationResult(
                delivery_state="pending" if pre_send else "verify_mismatch",
                observed_start_ns=observed_start_ns,
                observed_end_ns=observed_end_ns,
                error_category=error_category,
                missing_span_ids=missing_span_ids,
                stale_span_ids=stale_span_ids,
                unexpected_span_ids=unexpected_span_ids,
                retryable_part_indices=retryable_parts,
            )

        # Trace-level invariants: root, root selection reason, session, usage & coverage.
        if (
            observed.root_span_id != expectation.root_span_id
            or observed.root_selection_reason != expectation.root_selection_reason
        ):
            return VerificationResult(
                delivery_state="pending" if pre_send else "verify_mismatch",
                observed_start_ns=observed_start_ns,
                observed_end_ns=observed_end_ns,
                error_category="root_mismatch",
            )
        if observed.mapped_session_id != expectation.mapped_session_id:
            return VerificationResult(
                delivery_state="pending" if pre_send else "verify_mismatch",
                observed_start_ns=observed_start_ns,
                observed_end_ns=observed_end_ns,
                error_category="session_mismatch",
            )
        if (
            observed.known_usage != expectation.known_usage
            or observed.usage_coverage != expectation.usage_coverage
        ):
            return VerificationResult(
                delivery_state="pending" if pre_send else "verify_mismatch",
                observed_start_ns=observed_start_ns,
                observed_end_ns=observed_end_ns,
                error_category="usage_mismatch",
            )

        return VerificationResult(
            delivery_state="already_present" if pre_send else "verified",
            observed_start_ns=observed_start_ns,
            observed_end_ns=observed_end_ns,
        )
