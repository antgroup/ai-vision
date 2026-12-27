"""Delivery state machine, settling poll, selective retry, and circuit breaker (RFC 0005 / #311).

Implements source-agnostic reconciliation between OTLP write outcomes and scoped
SigNoz readback verification:
- Distinct trace states: `pending`, `accepted_unverified`, `delivery_uncertain`,
  `verified`, `already_present`, `rejected`, `partially_rejected`,
  `verify_mismatch`, `absent_after_write`, `source_changed`.
- Batch-level outcome tracking (`BatchDeliveryOutcome`): `clean_accept`,
  `partial_acceptance` (batch-level `rejected_spans` count never attributed to
  individual traces), `write_timeout`, `interrupted_send`.
- Prioritization of the first eligible trace for immediate verification while
  later batches continue running.
- Settling poll with jittered exponential backoff up to configurable
  `settling_timeout_seconds=90.0`, backing off on `query_capacity_busy` (3037)
  and aborting immediately on cancellation.
- Selective bounded retry (default `max_retries=2` per trace) retrying ONLY
  affected traces and ONLY `retryable_part_indices` after a conclusive readback,
  with pre-send guards for frozen expectation, job lease, active target, and
  cancellation.
- Respect for independent RFC 0004 trace deletion (`absent_after_write` never
  increments the 5-consecutive `verify_mismatch` circuit breaker).
- Cancellation stops all future dispatch & retries while allowing read-only
  in-flight reconciliation and preserving all committed writes (zero deletion).
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from .contracts import (
    DELIVERY_STATE_VALUES,
    TelemetryImportVerifier,
    VerificationExpectation,
    VerificationResult,
)

BATCH_OUTCOME_VALUES = frozenset(
    {
        "clean_accept",
        "partial_acceptance",
        "write_timeout",
        "interrupted_send",
    }
)

DEFAULT_SETTLING_TIMEOUT_SECONDS = 90.0
DEFAULT_INITIAL_POLL_DELAY_SECONDS = 0.5
DEFAULT_MAX_POLL_DELAY_SECONDS = 10.0
DEFAULT_CAPACITY_BACKOFF_BASE_SECONDS = 1.0
DEFAULT_MAX_RETRIES = 2
DEFAULT_MISMATCH_CIRCUIT_BREAKER_THRESHOLD = 5

_ERROR_CATEGORY_RE = re.compile(r"[^a-zA-Z0-9_.:-]+")
_NON_RETRYABLE_MISMATCH_CATEGORIES = frozenset(
    {
        "unexpected_span_ids",
        "span_set_mismatch",
        "duplicate_span_ids",
        "scope_mismatch",
        "trace_id_mismatch",
    }
)
_PERMANENT_UNCERTAIN_GAPS = frozenset(
    {
        "missing_collector_key_id",
        "full_inventory_unavailable",
        "truncated_detail_response",
    }
)


def sanitize_error_category(raw: str | None, *, default: str) -> str:
    """Sanitize a batch/trace error category into a bounded machine-readable token."""
    if not raw or not isinstance(raw, str):
        return default
    cleaned = _ERROR_CATEGORY_RE.sub("_", raw.strip()).strip("_")
    if not cleaned:
        return default
    return cleaned[:64]


@dataclass(frozen=True)
class BatchDeliveryOutcome:
    """Batch-level OTLP write outcome (never assigns batch counts to individual traces)."""

    batch_id: str
    outcome: str
    trace_ids: tuple[str, ...]
    rejected_spans: int = 0
    error_category: str | None = None
    retry_after_seconds: float | None = None

    def __post_init__(self) -> None:
        if self.outcome not in BATCH_OUTCOME_VALUES:
            raise ValueError(
                f"Unknown BatchDeliveryOutcome.outcome: {self.outcome!r}"
            )
        if isinstance(self.rejected_spans, bool) or self.rejected_spans < 0:
            raise ValueError("BatchDeliveryOutcome.rejected_spans must be >= 0")
        if self.outcome == "clean_accept" and self.rejected_spans > 0:
            raise ValueError(
                "clean_accept outcome cannot carry rejected_spans > 0; use partial_acceptance"
            )
        if self.outcome == "partial_acceptance" and self.rejected_spans == 0:
            raise ValueError(
                "partial_acceptance outcome must carry rejected_spans > 0"
            )
        sanitized = (
            sanitize_error_category(self.error_category, default=self.outcome)
            if self.error_category is not None
            else None
        )
        object.__setattr__(self, "error_category", sanitized)


@dataclass
class ReconciliationStats:
    """Batch-level operational counters (never inflate logical trace counts)."""

    batches_sent: int = 0
    partial_acceptances: int = 0
    rejected_spans: int = 0
    timeouts: int = 0
    interrupted_sends: int = 0
    retries: int = 0
    backoff_events: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "batches_sent": self.batches_sent,
            "partial_acceptances": self.partial_acceptances,
            "rejected_spans": self.rejected_spans,
            "timeouts": self.timeouts,
            "interrupted_sends": self.interrupted_sends,
            "retries": self.retries,
            "backoff_events": self.backoff_events,
        }


@dataclass
class TraceDeliveryState:
    """Mutable per-trace reconciliation state tracked during a job run."""

    source_trace_id: str
    mapped_trace_id: str
    expectation: VerificationExpectation
    part_span_ids: tuple[tuple[str, ...], ...] = ()
    delivery_state: str = "pending"
    source_completeness: str = "complete"
    stage_id: str | None = None
    batch_reason: str | None = None
    ever_clean_accepted: bool = False
    previous_bounds_ns: tuple[int, int] | None = None
    check_full_inventory: bool = False
    attempts: int = 0
    retries_used: int = 0
    observed_start_ns: int | None = None
    observed_end_ns: int | None = None
    error_category: str | None = None
    evidence_gap: str | None = None
    verified_at: datetime | None = None
    accepted_parts: set[int] = field(default_factory=set)
    dispatched_parts: set[int] = field(default_factory=set)
    anomalies: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.delivery_state not in DELIVERY_STATE_VALUES:
            raise ValueError(f"Invalid delivery_state: {self.delivery_state!r}")
        if not self.part_span_ids:
            self.part_span_ids = (tuple(self.expectation.expected_span_ids),)
        else:
            self.part_span_ids = tuple(tuple(part) for part in self.part_span_ids)
        valid_part_count = len(self.part_span_ids)
        for part_idx in self.accepted_parts | self.dispatched_parts:
            if (
                isinstance(part_idx, bool)
                or not isinstance(part_idx, int)
                or not (0 <= part_idx < valid_part_count)
            ):
                raise ValueError(
                    f"Part index {part_idx!r} out of bounds for trace with {valid_part_count} part(s)"
                )
        self.dispatched_parts.update(self.accepted_parts)
        if not self.dispatched_parts and (
            self.delivery_state in {"accepted_unverified", "delivery_uncertain"}
            or (self.delivery_state == "pending" and self.attempts > 0)
        ):
            self.dispatched_parts = set(range(valid_part_count))


SendPartsFn = Callable[[TraceDeliveryState, tuple[int, ...]], BatchDeliveryOutcome]
CheckExpectationFn = Callable[[str, str], bool]
CheckTargetActiveFn = Callable[[], bool | tuple[bool, str | None]]


class DeliveryReconciler:
    """Reconciles OTLP batch deliveries against scoped SigNoz readback proofs."""

    def __init__(
        self,
        verifier: TelemetryImportVerifier,
        space: Any,
        agent: Any,
        job_key_id: str,
        *,
        settling_timeout_seconds: float = DEFAULT_SETTLING_TIMEOUT_SECONDS,
        initial_poll_delay_seconds: float = DEFAULT_INITIAL_POLL_DELAY_SECONDS,
        max_poll_delay_seconds: float = DEFAULT_MAX_POLL_DELAY_SECONDS,
        capacity_backoff_base_seconds: float = DEFAULT_CAPACITY_BACKOFF_BASE_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        mismatch_circuit_breaker_threshold: int = DEFAULT_MISMATCH_CIRCUIT_BREAKER_THRESHOLD,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        rng: Callable[[], float] = random.random,
        wall_clock: Callable[[], datetime] | None = None,
        check_lease: Callable[[], bool] | None = None,
        check_target_active: CheckTargetActiveFn | None = None,
        check_expectation: CheckExpectationFn | None = None,
        is_cancelled: Callable[[], bool] | None = None,
        is_deleted_trace: Callable[[str], bool] | None = None,
    ) -> None:
        if not isinstance(job_key_id, str) or not job_key_id.strip():
            raise ValueError("job_key_id must be a non-empty string")
        if settling_timeout_seconds < 0:
            raise ValueError("settling_timeout_seconds must be >= 0")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if mismatch_circuit_breaker_threshold < 1:
            raise ValueError("mismatch_circuit_breaker_threshold must be >= 1")

        self._verifier = verifier
        self._space = space
        self._agent = agent
        self._job_key_id = job_key_id
        self._settling_timeout_seconds = float(settling_timeout_seconds)
        self._initial_poll_delay_seconds = float(initial_poll_delay_seconds)
        self._max_poll_delay_seconds = float(max_poll_delay_seconds)
        self._capacity_backoff_base_seconds = float(capacity_backoff_base_seconds)
        self._max_retries = int(max_retries)
        self._mismatch_threshold = int(mismatch_circuit_breaker_threshold)
        self._clock = clock
        self._sleeper = sleeper
        self._rng = rng
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._check_lease = check_lease
        self._check_target_active = check_target_active
        self._check_expectation = check_expectation
        self._external_is_cancelled = is_cancelled
        self._is_deleted_trace = is_deleted_trace

        self._cancelled = False
        self.stats = ReconciliationStats()
        self.batch_outcomes: list[BatchDeliveryOutcome] = []
        self.consecutive_verify_mismatches: int = 0
        self.circuit_breaker_tripped: bool = False
        self.pause_reason: str | None = None

    def request_cancel(self) -> None:
        """Stop all further dispatch and retries while allowing in-flight reconciliation."""
        self._cancelled = True

    def is_cancelled(self) -> bool:
        if self._cancelled:
            return True
        if self._external_is_cancelled is not None and self._external_is_cancelled():
            self._cancelled = True
            return True
        return False

    def can_dispatch(self) -> bool:
        """Return True iff the reconciler is allowed to dispatch new writes or retries."""
        return not self.is_cancelled() and not self.circuit_breaker_tripped

    def check_pre_send(self, trace_state: TraceDeliveryState) -> VerificationResult:
        """Check before sending whether the exact expected Trace is already stored.

        Only promotes a Trace to `already_present` when proven pre-send; never
        inferred retrospectively after a send or timeout.
        """
        if (
            trace_state.attempts > 0
            or trace_state.delivery_state != "pending"
            or trace_state.dispatched_parts
            or trace_state.accepted_parts
        ):
            raise ValueError(
                "check_pre_send may only be called on an unsent pending trace"
            )
        result = self._verifier.check_already_present(
            self._space,
            self._agent,
            trace_state.expectation,
            previous_bounds_ns=trace_state.previous_bounds_ns,
            check_full_inventory=trace_state.check_full_inventory,
        )
        if result.delivery_state == "already_present":
            trace_state.delivery_state = "already_present"
            trace_state.observed_start_ns = result.observed_start_ns
            trace_state.observed_end_ns = result.observed_end_ns
            trace_state.error_category = None
            trace_state.evidence_gap = None
        return result

    def record_batch_outcome(
        self,
        outcome: BatchDeliveryOutcome,
        trace_states: Mapping[str, TraceDeliveryState],
        *,
        batch_parts: Mapping[str, Sequence[int]] | None = None,
    ) -> None:
        """Record a batch-level delivery outcome and transition affected trace states."""
        self._record_batch_stats(outcome)
        for trace_id in outcome.trace_ids:
            state = trace_states.get(trace_id)
            if state is None:
                continue
            parts_for_trace = (
                tuple(batch_parts[trace_id])
                if batch_parts is not None and trace_id in batch_parts
                else tuple(range(len(state.part_span_ids)))
            )
            state.attempts += 1
            self._apply_batch_outcome_to_trace(state, outcome, parts_for_trace)

    def _record_batch_stats(self, outcome: BatchDeliveryOutcome) -> None:
        self.batch_outcomes.append(outcome)
        self.stats.batches_sent += 1
        if outcome.outcome == "partial_acceptance":
            self.stats.partial_acceptances += 1
            self.stats.rejected_spans += outcome.rejected_spans
        elif outcome.outcome == "write_timeout":
            self.stats.timeouts += 1
        elif outcome.outcome == "interrupted_send":
            self.stats.interrupted_sends += 1

    @staticmethod
    def _apply_batch_outcome_to_trace(
        state: TraceDeliveryState,
        outcome: BatchDeliveryOutcome,
        parts_for_trace: Sequence[int],
    ) -> None:
        valid_part_count = len(state.part_span_ids)
        for part_idx in parts_for_trace:
            if isinstance(part_idx, bool) or not isinstance(part_idx, int) or not (0 <= part_idx < valid_part_count):
                raise ValueError(
                    f"Part index {part_idx!r} out of bounds for trace with {valid_part_count} part(s)"
                )

        state.dispatched_parts.update(parts_for_trace)

        if outcome.outcome == "clean_accept":
            state.accepted_parts.update(parts_for_trace)
            all_parts_accepted = len(state.accepted_parts) == valid_part_count
            if all_parts_accepted and state.delivery_state in {
                "pending",
                "delivery_uncertain",
                "accepted_unverified",
            }:
                state.ever_clean_accepted = True
                state.batch_reason = "clean_accept"
                state.delivery_state = "accepted_unverified"
                state.error_category = None
        elif outcome.outcome == "partial_acceptance":
            state.accepted_parts.difference_update(parts_for_trace)
            state.batch_reason = "partial_acceptance"
            state.delivery_state = "delivery_uncertain"
            # Never assign batch-level rejected_spans to an individual trace.
            state.error_category = outcome.error_category or "partial_acceptance"
        elif outcome.outcome == "write_timeout":
            state.accepted_parts.difference_update(parts_for_trace)
            state.batch_reason = "write_timeout"
            state.delivery_state = "delivery_uncertain"
            state.error_category = outcome.error_category or "write_timeout"
        elif outcome.outcome == "interrupted_send":
            state.accepted_parts.difference_update(parts_for_trace)
            state.batch_reason = "interrupted_send"
            state.delivery_state = "delivery_uncertain"
            state.error_category = outcome.error_category or "interrupted_send"

    @staticmethod
    def prioritize_verification_order(
        trace_states: Sequence[TraceDeliveryState],
    ) -> list[TraceDeliveryState]:
        """Prioritize the first eligible `accepted_unverified` trace ahead of others.

        Enables opening the first verified historical Trace from progress while
        subsequent batches are still pending or in flight.
        """
        first_eligible: list[TraceDeliveryState] = []
        rest: list[TraceDeliveryState] = []
        picked = False
        for state in trace_states:
            if not picked and state.delivery_state == "accepted_unverified":
                first_eligible.append(state)
                picked = True
            else:
                rest.append(state)
        return first_eligible + rest

    @staticmethod
    def _has_queued_parts(trace_state: TraceDeliveryState) -> bool:
        """Return True when at least one part of this trace has never been dispatched."""
        return len(trace_state.dispatched_parts) < len(trace_state.part_span_ids)

    @staticmethod
    def _is_untouched_pending(trace_state: TraceDeliveryState) -> bool:
        """Return True for a pending trace that has never had any part dispatched."""
        return (
            trace_state.delivery_state == "pending"
            and trace_state.attempts == 0
            and not trace_state.dispatched_parts
            and not trace_state.accepted_parts
        )

    @staticmethod
    def _is_awaiting_queued_parts(trace_state: TraceDeliveryState) -> bool:
        """Return True for a pending trace whose dispatched parts are clean while other parts remain queued."""
        return (
            trace_state.delivery_state == "pending"
            and DeliveryReconciler._has_queued_parts(trace_state)
        )

    @staticmethod
    def _only_queued_parts_unresolved(
        trace_state: TraceDeliveryState, result: VerificationResult
    ) -> bool:
        """Return True when all dispatched parts match and only queued parts are missing or stale."""
        if not DeliveryReconciler._has_queued_parts(trace_state):
            return False
        if result.delivery_state != "verify_mismatch":
            return False
        if result.unexpected_span_ids:
            return False
        if result.error_category not in {
            "missing_spans",
            "trace_absent",
            "stale_spans",
            "missing_and_stale_spans",
        }:
            return False
        queued_span_ids = {
            str(sid)
            for idx, part in enumerate(trace_state.part_span_ids)
            if idx not in trace_state.dispatched_parts
            for sid in part
        }
        unresolved_span_ids = set(result.missing_span_ids) | set(result.stale_span_ids)
        return bool(unresolved_span_ids) and unresolved_span_ids.issubset(
            queued_span_ids
        )

    def reconcile_in_flight(self, trace_state: TraceDeliveryState) -> TraceDeliveryState:
        """Read-only reconciliation for an already-dispatched trace during cancellation.

        Performs a single verification read without sleeping, retrying, or
        sending any new writes. Preserves committed writes and records
        unresolved deliveries explicitly as `delivery_uncertain`.
        """
        if (
            trace_state.delivery_state in {"verified", "already_present", "source_changed"}
            or self._is_untouched_pending(trace_state)
        ):
            return trace_state
        result = self._verifier.verify_trace(
            self._space,
            self._agent,
            self._job_key_id,
            trace_state.expectation,
            part_span_ids=trace_state.part_span_ids,
            previous_bounds_ns=trace_state.previous_bounds_ns,
            check_full_inventory=trace_state.check_full_inventory,
        )
        if result.delivery_state == "verified":
            self._mark_verified(trace_state, result)
            return trace_state

        trace_state.observed_start_ns = result.observed_start_ns
        trace_state.observed_end_ns = result.observed_end_ns
        trace_state.evidence_gap = result.evidence_gap
        trace_state.delivery_state = "delivery_uncertain"
        trace_state.error_category = result.error_category or "cancelled_before_settled"
        return trace_state

    def reconcile_trace(
        self,
        trace_state: TraceDeliveryState,
        *,
        send_parts: SendPartsFn | None = None,
        allow_retry: bool = True,
    ) -> TraceDeliveryState:
        """Settle and selectively retry one trace until verified or terminal."""
        if (
            trace_state.delivery_state in {"verified", "already_present", "source_changed"}
            or self._is_untouched_pending(trace_state)
        ):
            return trace_state

        if self.is_cancelled():
            return self.reconcile_in_flight(trace_state)

        if self._is_awaiting_queued_parts(trace_state):
            return trace_state

        last_result = self._poll_until_settled(trace_state)
        if last_result.delivery_state == "verified":
            self._mark_verified(trace_state, last_result)
            return trace_state

        if self.is_cancelled():
            self._apply_uncertain(
                trace_state,
                last_result,
                fallback_category="cancelled_before_settled",
            )
            return trace_state

        # Check independent RFC 0004 trace deletion before attempting retries.
        if self._is_trace_deleted(trace_state.mapped_trace_id) and self._is_all_absent(
            last_result, trace_state
        ):
            self._mark_absent_after_write(
                trace_state,
                last_result,
                error_category="deleted_trace_replay_marker",
            )
            return trace_state

        # Selective bounded retries: only affected *dispatched* parts, only after a conclusive read.
        while (
            allow_retry
            and send_parts is not None
            and trace_state.retries_used < self._max_retries
        ):
            retry_parts = self._retryable_dispatched_parts(trace_state, last_result)
            if not retry_parts:
                break
            guard_block = self._run_pre_send_guards(trace_state)
            if guard_block is not None:
                block_state, block_category = guard_block
                trace_state.observed_start_ns = last_result.observed_start_ns
                trace_state.observed_end_ns = last_result.observed_end_ns
                trace_state.evidence_gap = last_result.evidence_gap
                trace_state.delivery_state = block_state
                trace_state.error_category = block_category
                return trace_state

            retry_outcome = send_parts(trace_state, retry_parts)
            trace_state.retries_used += 1
            trace_state.attempts += 1
            trace_state.dispatched_parts.update(retry_parts)
            self.stats.retries += 1
            self._record_batch_stats(retry_outcome)

            if retry_outcome.outcome == "clean_accept":
                trace_state.accepted_parts.update(retry_parts)
                if len(trace_state.accepted_parts) == len(trace_state.part_span_ids):
                    trace_state.ever_clean_accepted = True
                trace_state.batch_reason = "clean_accept"
            else:
                trace_state.accepted_parts.difference_update(retry_parts)
                trace_state.batch_reason = retry_outcome.outcome

            if self.is_cancelled():
                return self.reconcile_in_flight(trace_state)

            last_result = self._poll_until_settled(trace_state)
            if last_result.delivery_state == "verified":
                self._mark_verified(trace_state, last_result)
                return trace_state

            if self.is_cancelled():
                self._apply_uncertain(
                    trace_state,
                    last_result,
                    fallback_category="cancelled_before_settled",
                )
                return trace_state

            if self._is_trace_deleted(trace_state.mapped_trace_id) and self._is_all_absent(
                last_result, trace_state
            ):
                self._mark_absent_after_write(
                    trace_state,
                    last_result,
                    error_category="deleted_trace_replay_marker",
                )
                return trace_state

        self._finalize_non_verified(trace_state, last_result)
        return trace_state

    def reconcile_batch(
        self,
        trace_states: Sequence[TraceDeliveryState],
        *,
        send_parts: SendPartsFn | None = None,
        stop_on_first_verified: bool = False,
    ) -> list[TraceDeliveryState]:
        """Reconcile a sequence of traces, prioritizing the first eligible trace."""
        ordered = self.prioritize_verification_order(trace_states)
        processed: list[TraceDeliveryState] = []
        for state in ordered:
            if self._is_untouched_pending(state):
                continue
            if self.circuit_breaker_tripped:
                break
            if self.is_cancelled():
                if state.delivery_state in {"accepted_unverified", "delivery_uncertain"} or (
                    state.delivery_state == "pending"
                    and (
                        state.attempts > 0
                        or bool(state.dispatched_parts)
                        or bool(state.accepted_parts)
                    )
                ):
                    self.reconcile_in_flight(state)
                    processed.append(state)
                continue
            if self._is_awaiting_queued_parts(state):
                continue
            self.reconcile_trace(state, send_parts=send_parts)
            processed.append(state)
            if stop_on_first_verified and state.delivery_state == "verified":
                break
        return processed

    def _poll_until_settled(
        self, trace_state: TraceDeliveryState
    ) -> VerificationResult:
        start_ts = self._clock()
        deadline = start_ts + self._settling_timeout_seconds
        poll_attempt = 0
        capacity_attempt = 0

        while True:
            result = self._verifier.verify_trace(
                self._space,
                self._agent,
                self._job_key_id,
                trace_state.expectation,
                part_span_ids=trace_state.part_span_ids,
                previous_bounds_ns=trace_state.previous_bounds_ns,
                check_full_inventory=trace_state.check_full_inventory,
            )
            if result.delivery_state == "verified":
                return result

            if self.is_cancelled():
                return result

            # Structural gaps or non-transient mismatches cannot resolve by waiting.
            if result.delivery_state == "delivery_uncertain":
                if (
                    result.error_category == "query_byte_budget_exceeded"
                    or result.evidence_gap in _PERMANENT_UNCERTAIN_GAPS
                    or (
                        result.evidence_gap is not None
                        and result.evidence_gap.startswith("non_full_detail_view:")
                    )
                ):
                    return result
                if result.error_category == "query_capacity_busy":
                    self.stats.backoff_events += 1
                    delay = self._jittered_backoff(
                        self._capacity_backoff_base_seconds, capacity_attempt
                    )
                    capacity_attempt += 1
                else:
                    delay = self._jittered_backoff(
                        self._initial_poll_delay_seconds, poll_attempt
                    )
                    poll_attempt += 1
            elif result.delivery_state == "verify_mismatch":
                if self._only_queued_parts_unresolved(trace_state, result):
                    return result
                if (
                    result.unexpected_span_ids
                    or result.error_category in _NON_RETRYABLE_MISMATCH_CATEGORIES
                ):
                    return result
                if (
                    self._is_trace_deleted(trace_state.mapped_trace_id)
                    and self._is_all_absent(result, trace_state)
                ):
                    return result
                delay = self._jittered_backoff(
                    self._initial_poll_delay_seconds, poll_attempt
                )
                poll_attempt += 1
            else:
                return result

            now = self._clock()
            remaining = deadline - now
            if remaining <= 0:
                return result
            sleep_for = min(delay, remaining)
            if sleep_for > 0:
                self._sleeper(sleep_for)
            if self.is_cancelled():
                return result

    def _jittered_backoff(self, base_seconds: float, attempt: int) -> float:
        raw = min(base_seconds * (2**attempt), self._max_poll_delay_seconds)
        # Equal jitter in [0.5 * raw, raw] so retries spread out while staying bounded.
        jitter_factor = 0.5 + 0.5 * max(0.0, min(1.0, float(self._rng())))
        return raw * jitter_factor

    def _check_dispatch_guards(self) -> tuple[str, str] | None:
        """Check cancellation, circuit breaker, worker lease, and active target.

        Enforces cancellation and lease ownership at the send boundary after
        potentially slow target checks so a stop triggered during a callback
        can never authorize a send.
        """
        if self.is_cancelled():
            return ("delivery_uncertain", "cancelled_before_retry")
        if self.circuit_breaker_tripped:
            return (
                "delivery_uncertain",
                self.pause_reason or "verify_mismatch_circuit_breaker",
            )
        if self._check_lease is not None and not self._check_lease():
            return ("delivery_uncertain", "lease_lost")
        if self.is_cancelled():
            return ("delivery_uncertain", "cancelled_before_retry")
        if self._check_target_active is not None:
            active = self._check_target_active()
            if isinstance(active, tuple):
                is_active, reason = active
                if not is_active:
                    return (
                        "delivery_uncertain",
                        sanitize_error_category(reason, default="target_inactive"),
                    )
            elif not active:
                return ("delivery_uncertain", "target_inactive")
            # Re-verify cancellation, breaker, and lease after the final slow target check.
            if self.is_cancelled():
                return ("delivery_uncertain", "cancelled_before_retry")
            if self.circuit_breaker_tripped:
                return (
                    "delivery_uncertain",
                    self.pause_reason or "verify_mismatch_circuit_breaker",
                )
            if self._check_lease is not None and not self._check_lease():
                return ("delivery_uncertain", "lease_lost")
            if self.is_cancelled():
                return ("delivery_uncertain", "cancelled_before_retry")
        return None

    def _run_pre_send_guards(
        self, trace_state: TraceDeliveryState
    ) -> tuple[str, str] | None:
        """Recheck dispatch guards and frozen expectation before and after source refresh."""
        pre_block = self._check_dispatch_guards()
        if pre_block is not None:
            return pre_block
        if self._check_expectation is not None:
            unchanged = self._check_expectation(
                trace_state.source_trace_id,
                trace_state.expectation.payload_digest,
            )
            if not unchanged:
                return ("source_changed", "source_changed")
            # Re-verify cancellation, breaker, lease, and active target immediately
            # after the source refresh so a stop triggered during refresh cannot send.
            post_block = self._check_dispatch_guards()
            if post_block is not None:
                return post_block
        return None

    def _is_trace_deleted(self, mapped_trace_id: str) -> bool:
        return bool(
            self._is_deleted_trace is not None
            and self._is_deleted_trace(mapped_trace_id)
        )

    @staticmethod
    def _is_all_absent(
        result: VerificationResult, trace_state: TraceDeliveryState
    ) -> bool:
        return (
            len(result.missing_span_ids) == len(trace_state.expectation.expected_span_ids)
            and not result.unexpected_span_ids
            and not result.stale_span_ids
        )

    @staticmethod
    def _is_retryable_result(result: VerificationResult) -> bool:
        if result.delivery_state != "verify_mismatch":
            return False
        if result.unexpected_span_ids:
            return False
        if result.error_category in _NON_RETRYABLE_MISMATCH_CATEGORIES:
            return False
        return bool(result.retryable_part_indices)

    @staticmethod
    def _retryable_dispatched_parts(
        trace_state: TraceDeliveryState, result: VerificationResult
    ) -> tuple[int, ...]:
        if not DeliveryReconciler._is_retryable_result(result):
            return ()
        return tuple(
            idx
            for idx in result.retryable_part_indices
            if idx in trace_state.dispatched_parts
        )

    def _mark_verified(
        self, trace_state: TraceDeliveryState, result: VerificationResult
    ) -> None:
        trace_state.delivery_state = "verified"
        trace_state.observed_start_ns = result.observed_start_ns
        trace_state.observed_end_ns = result.observed_end_ns
        trace_state.error_category = None
        trace_state.evidence_gap = None
        trace_state.verified_at = self._wall_clock()
        self.consecutive_verify_mismatches = 0

    @staticmethod
    def _mark_absent_after_write(
        trace_state: TraceDeliveryState,
        result: VerificationResult,
        *,
        error_category: str,
    ) -> None:
        # Independent RFC 0004 deletion / confirmed accepted write remaining
        # absent MUST NOT increment the consecutive verify_mismatch breaker.
        trace_state.delivery_state = "absent_after_write"
        trace_state.observed_start_ns = result.observed_start_ns
        trace_state.observed_end_ns = result.observed_end_ns
        trace_state.error_category = error_category
        trace_state.evidence_gap = None

    @staticmethod
    def _apply_uncertain(
        trace_state: TraceDeliveryState,
        result: VerificationResult,
        *,
        fallback_category: str,
    ) -> None:
        trace_state.delivery_state = "delivery_uncertain"
        trace_state.observed_start_ns = result.observed_start_ns
        trace_state.observed_end_ns = result.observed_end_ns
        trace_state.error_category = result.error_category or fallback_category
        trace_state.evidence_gap = result.evidence_gap

    def _record_verify_mismatch(
        self, trace_state: TraceDeliveryState, result: VerificationResult
    ) -> None:
        trace_state.delivery_state = "verify_mismatch"
        trace_state.observed_start_ns = result.observed_start_ns
        trace_state.observed_end_ns = result.observed_end_ns
        trace_state.error_category = result.error_category or "verify_mismatch"
        trace_state.evidence_gap = result.evidence_gap
        self.consecutive_verify_mismatches += 1
        if self.consecutive_verify_mismatches >= self._mismatch_threshold:
            self.circuit_breaker_tripped = True
            self.pause_reason = "verify_mismatch_circuit_breaker"

    def _finalize_non_verified(
        self, trace_state: TraceDeliveryState, result: VerificationResult
    ) -> None:
        if result.delivery_state == "delivery_uncertain":
            self._apply_uncertain(
                trace_state,
                result,
                fallback_category=trace_state.batch_reason or "delivery_uncertain",
            )
            return

        if self._only_queued_parts_unresolved(trace_state, result):
            trace_state.delivery_state = "pending"
            trace_state.accepted_parts.update(trace_state.dispatched_parts)
            trace_state.observed_start_ns = result.observed_start_ns
            trace_state.observed_end_ns = result.observed_end_ns
            trace_state.error_category = None
            trace_state.evidence_gap = None
            return

        all_absent = self._is_all_absent(result, trace_state)
        partial_missing = (
            bool(result.missing_span_ids)
            and not all_absent
            and not result.unexpected_span_ids
            and not result.stale_span_ids
        )

        # 1. Explicit RFC 0004 deletion marker
        if all_absent and self._is_trace_deleted(trace_state.mapped_trace_id):
            self._mark_absent_after_write(
                trace_state,
                result,
                error_category="deleted_trace_replay_marker",
            )
            return

        # 2. All spans absent after settling + bounded retries
        if all_absent:
            if trace_state.batch_reason == "clean_accept" or trace_state.ever_clean_accepted:
                self._mark_absent_after_write(
                    trace_state,
                    result,
                    error_category="absent_after_write",
                )
                return
            if trace_state.batch_reason == "partial_acceptance":
                trace_state.delivery_state = "rejected"
                trace_state.observed_start_ns = None
                trace_state.observed_end_ns = None
                trace_state.error_category = "rejected"
                trace_state.evidence_gap = None
                return
            # Unknown timeout / interrupted send with no confirmed accept
            self._apply_uncertain(
                trace_state,
                result,
                fallback_category=trace_state.batch_reason or "write_timeout",
            )
            return

        # 3. Partial presence after isolated partial_acceptance
        if partial_missing and trace_state.batch_reason == "partial_acceptance":
            trace_state.delivery_state = "partially_rejected"
            trace_state.observed_start_ns = result.observed_start_ns
            trace_state.observed_end_ns = result.observed_end_ns
            trace_state.error_category = "partially_rejected"
            trace_state.evidence_gap = None
            return

        # 4. Unknown timeout / interrupted send where storage still only holds
        # missing spans or an older job's spans (never confirmed B's write).
        if (
            trace_state.batch_reason in {"write_timeout", "interrupted_send"}
            and not trace_state.ever_clean_accepted
            and not result.unexpected_span_ids
            and result.error_category
            in {"missing_spans", "stale_spans", "missing_and_stale_spans", "trace_absent"}
        ):
            self._apply_uncertain(
                trace_state,
                result,
                fallback_category=trace_state.batch_reason,
            )
            return

        # 5. Confirmed discrepancy (unexpected IDs, duplicate IDs, scope mismatch,
        # value mismatch with this job's key, root/session/usage mismatch, or
        # stale/missing data after a confirmed clean accept).
        self._record_verify_mismatch(trace_state, result)
