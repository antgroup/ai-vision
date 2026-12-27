"""Drive telemetry imports from durable, lease-fenced checkpoints."""

import hashlib
import inspect
import logging
import time
from collections import ChainMap, Counter, deque
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import timedelta
from threading import Event
from uuid import uuid4

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Count, F, Max, Min, Q
from django.utils import timezone
from google.protobuf.message import DecodeError

from apps.core.models import (
    Agent,
    PlatformConfig,
    TelemetryImportJob,
    TelemetryImportStage,
    TelemetryImportTrace,
    TraceDeletionCommand,
)
from apps.core.trace_query.types import TraceQueryServiceError

from .batching import (
    MAX_BATCH_BYTES,
    MAX_BATCH_SPANS,
    TraceBatchError,
    prepare_trace,
)
from .contracts import (
    AdapterContext,
    IdCollisionError,
    SourceConnectionError,
    SourceFetchError,
    SourceNamespace,
    TelemetryImportVerifier,
    UnsupportedSourceTypeError,
    VerificationExpectation,
    VerificationLimitExceededError,
    VerificationResult,
)
from .credentials import JobCredentialsError, decrypt_job_credentials
from .id_mapping import ID_SCHEME_V1, TelemetryIdMapper
from .journal import (
    ReplayBoundsUnavailable,
    has_execution_evidence,
    persist_closed_report,
    replay_inventory_bounds,
    retention_snapshot_ready,
)
from .preflight import target_error
from .reconciler import (
    _NON_RETRYABLE_MISMATCH_CATEGORIES,
    _PERMANENT_UNCERTAIN_GAPS,
    DEFAULT_CAPACITY_BACKOFF_BASE_SECONDS,
    DEFAULT_INITIAL_POLL_DELAY_SECONDS,
    DEFAULT_MAX_POLL_DELAY_SECONDS,
    DEFAULT_MAX_RETRIES,
    DEFAULT_MISMATCH_CIRCUIT_BREAKER_THRESHOLD,
    DEFAULT_SETTLING_TIMEOUT_SECONDS,
    DeliveryReconciler,
    TraceDeliveryState,
)
from .registry import get_default_registry
from .service import (
    FAILED_OUTCOMES,
    RETRYABLE_OUTCOMES,
    TERMINAL_STATES,
    _sqlite_transition_lock,
    from_contract_delivery_state,
    has_dispatch_evidence,
    reset_retryable_traces_on_claim,
    to_contract_delivery_state,
)
from .verifier import SignozTelemetryImportVerifier
from .writer import (
    MAX_BACKOFF_RETRIES,
    CollectorConfigurationError,
    CollectorWriter,
    backoff_seconds,
    import_job_key_id,
)

logger = logging.getLogger(__name__)
State = TelemetryImportJob.State
Stage = TelemetryImportStage.State
Delivery = TelemetryImportTrace.DeliveryState

LEASE_DURATION = timedelta(seconds=120)
LEASE_RENEWAL_INTERVAL = timedelta(seconds=20)
IDLE_DRAFT_STATES = (State.DRAFT, State.READY)
IDLE_DRAFT_RETENTION = timedelta(days=7)
TERMINAL_CLOSE_RETENTION = timedelta(days=7)
JOURNAL_PRUNE_RETENTION = timedelta(days=30)
STAGE_SIZE = timedelta(days=1)
MIN_STAGE_SIZE = timedelta(minutes=15)
STAGE_TRACE_LIMIT = 1000
INITIAL_SUB_BATCH_TRACES = 5
SUB_BATCH_TRACES = 100
INITIAL_BATCH_WAIT_SECONDS = 5.0
STEADY_BATCH_WAIT_SECONDS = 30.0
JOURNAL_CHUNK_SIZE = 250
MAX_RETENTION_SNAPSHOT_ATTEMPTS = 8
DISCOVERY_SUMMARY_PAGES = 4
MAX_RECEIPT_ATTEMPTS = 1 + DEFAULT_MAX_RETRIES
MISMATCH_LIMIT = DEFAULT_MISMATCH_CIRCUIT_BREAKER_THRESHOLD
ACTIVE_STATES = (State.RUNNING, State.PAUSING, State.CANCELLING)
RECONCILABLE = (Delivery.ACCEPTED_UNVERIFIED, Delivery.DELIVERY_UNCERTAIN)
SUCCESS = (Delivery.VERIFIED, Delivery.ALREADY_PRESENT)
FETCHABLE = (Delivery.DISCOVERED, Delivery.PENDING_DISPATCH)
CLAIM_LOCK = "telemetry_import_worker"
RETENTION_CURSOR = "retention_prune_after_pk"
NON_RETRYABLE_MISMATCHES = _NON_RETRYABLE_MISMATCH_CATEGORIES | {
    "root_mismatch",
    "session_mismatch",
    "usage_mismatch",
    "value_mismatch",
    "value_mismatch_with_job_key",
    "invalid_stored_trace",
}
PERMANENT_READBACK_GAPS = _PERMANENT_UNCERTAIN_GAPS | {
    "query_byte_budget_exceeded",
    "missing_ingest_key_id",
    "missing_span_scope",
}


class LeaseLost(Exception):
    pass


class JobHalted(Exception):
    pass


class _WorkerStopped(Exception):
    pass


class JobFailure(Exception):
    pass


class PendingVerifier:
    """Leave delivery pending when explicitly used without readback."""

    def check_already_present(
        self,
        space,
        agent,
        expectation,
        *,
        previous_bounds_ns=None,
        check_full_inventory: bool = False,
    ):
        return VerificationResult(to_contract_delivery_state(Delivery.DISCOVERED))

    def verify_trace(
        self,
        space,
        agent,
        job_key_id,
        expectation,
        *,
        part_span_ids=None,
        previous_bounds_ns=None,
        check_full_inventory: bool = False,
    ):
        return VerificationResult(to_contract_delivery_state(Delivery.PENDING_DISPATCH))


def worker_topology_supported() -> bool:
    return (
        settings.AIVISION_TELEMETRY_IMPORT_ENABLED
        and settings.AIVISION_TELEMETRY_IMPORT_WORKER_MODE == "embedded"
        and settings.AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS == 1
    )


@transaction.atomic
def _claim(now):
    if not worker_topology_supported():
        return None
    # A platform singleton serializes claims even when the active-job query is
    # empty. The write also takes a lock on backends without SELECT FOR UPDATE.
    PlatformConfig.objects.filter(platform_code=CLAIM_LOCK).update(status=F("status"))
    now = now()
    active = TelemetryImportJob.objects.filter(state__in=ACTIVE_STATES)
    if active.filter(lease_expires_at__gt=now).count() >= (
        settings.AIVISION_TELEMETRY_IMPORT_MAX_RUNNING
    ):
        return None
    expired = Q(lease_expires_at__lte=now) | Q(lease_expires_at__isnull=True)
    job = (
        TelemetryImportJob.objects.select_for_update()
        .filter(Q(state=State.QUEUED) | (Q(state__in=ACTIVE_STATES) & expired))
        .order_by("pk")
        .first()
    )
    if job is None or not worker_topology_supported():
        return None
    fields = [
        "state",
        "counters",
        "lease_owner",
        "lease_expires_at",
        "heartbeat_at",
        "gmt_modified",
    ]
    if job.state == State.QUEUED:
        # A queued retry keeps the previous terminal audit through pause and resume.
        if (job.report_summary or job.finished_at is not None) and job.traces.filter(
            delivery_state__in=RETRYABLE_OUTCOMES
        ).exists():
            reset_retryable_traces_on_claim(job, now=now)
        job.state = State.RUNNING
        job.finished_at = None
        job.last_error_code = ""
        job.last_error_message = ""
        fields.extend(("finished_at", "last_error_code", "last_error_message"))
        counters = dict(job.counters)
        counters["consecutive_verify_mismatches"] = 0
        job.counters = counters
    job.lease_owner = uuid4().hex
    job.lease_expires_at = now + LEASE_DURATION
    job.heartbeat_at = now
    job.save(update_fields=fields)
    return job


def claim_job(now=timezone.now):
    if not worker_topology_supported():
        return None
    PlatformConfig.objects.get_or_create(
        platform_code=CLAIM_LOCK, defaults={"platform_name": "Telemetry import worker"}
    )
    return _claim(now)


def _persist_retention_report(job_id):
    try:
        persist_closed_report(job_id)
    except Exception as exc:
        logger.warning(
            "Telemetry import job %s report snapshot failed (%s)",
            job_id,
            type(exc).__name__,
        )


def _get_retention_cursor():
    config = (
        PlatformConfig.objects.filter(platform_code=CLAIM_LOCK)
        .values_list("config", flat=True)
        .first()
    )
    cursor = config.get(RETENTION_CURSOR) if isinstance(config, dict) else None
    return cursor if type(cursor) is int and cursor > 0 else 0


@transaction.atomic
def _save_retention_cursor(cursor):
    lock, _ = PlatformConfig.objects.select_for_update().get_or_create(
        platform_code=CLAIM_LOCK, defaults={"platform_name": "Telemetry import worker"}
    )
    config = lock.config if isinstance(lock.config, dict) else {}
    lock.config = {**config, RETENTION_CURSOR: cursor}
    lock.save(update_fields=["config", "gmt_modified"])


def sweep_retention(now):
    """Expire idle drafts, close terminal jobs, and prune one page of journal rows."""
    lock = _sqlite_transition_lock if connection.vendor == "sqlite" else nullcontext()
    stale_drafts = TelemetryImportJob.objects.filter(
        state__in=IDLE_DRAFT_STATES,
        gmt_modified__lte=now - IDLE_DRAFT_RETENTION,
    ).filter(
        Q(source_request_not_before__isnull=True)
        | Q(source_request_not_before__lte=now)
    )
    stale_ids = list(
        stale_drafts.order_by("pk").values_list("pk", flat=True)[:JOURNAL_CHUNK_SIZE]
    )
    expired_drafts = False
    for job_id in stale_ids:
        with lock, transaction.atomic():
            eligible = stale_drafts.filter(pk=job_id)
            if eligible.select_for_update().first() is None:
                continue
            if eligible.update(
                state=State.CANCELLED,
                finished_at=now,
                credentials_ciphertext="",
                gmt_modified=now,
            ):
                expired_drafts = True

    old = TelemetryImportJob.objects.filter(
        state__in=TERMINAL_STATES, finished_at__lte=now - TERMINAL_CLOSE_RETENTION
    )
    ids = list(old.order_by("pk").values_list("pk", flat=True)[:JOURNAL_CHUNK_SIZE])
    closed = False
    for job_id in ids:
        with lock, transaction.atomic():
            eligible = old.filter(pk=job_id)
            job = eligible.select_for_update().first()
            if job is None:
                continue
            executed = job.state != State.CANCELLED or has_execution_evidence(job)
            summary = job.report_summary
            if executed:
                summary = {**summary, "execution_outcome": job.state}
            eligible.update(
                state=State.CLOSED,
                closed_at=now,
                credentials_ciphertext="",
                report_summary=summary,
                gmt_modified=now,
            )
            closed = True
            if executed:
                transaction.on_commit(
                    lambda job_id=job_id: _persist_retention_report(job_id)
                )

    expired = TelemetryImportJob.objects.filter(
        state=State.CLOSED,
        closed_at__lte=now - JOURNAL_PRUNE_RETENTION,
        journal_pruned_at__isnull=True,
    )
    cursor = _get_retention_cursor()
    candidates = list(expired.filter(pk__gt=cursor).order_by("pk")[:JOURNAL_CHUNK_SIZE])
    remaining = JOURNAL_CHUNK_SIZE - len(candidates)
    if cursor and remaining:
        candidates.extend(expired.filter(pk__lte=cursor).order_by("pk")[:remaining])

    last_checked_pk = cursor
    snapshot_attempts = 0
    skipped_snapshot = pruned = False
    for candidate in candidates:
        if not retention_snapshot_ready(candidate) and has_execution_evidence(
            candidate
        ):
            if snapshot_attempts >= MAX_RETENTION_SNAPSHOT_ATTEMPTS:
                # Still allow a ready journal to be pruned, but resume at the
                # first unattempted snapshot even if a later prune succeeds.
                skipped_snapshot = True
                continue
            snapshot_attempts += 1
            _persist_retention_report(candidate.pk)
        if not skipped_snapshot:
            last_checked_pk = candidate.pk
        with transaction.atomic():
            job = expired.select_for_update().filter(pk=candidate.pk).first()
            if job is None or (
                not retention_snapshot_ready(job) and has_execution_evidence(job)
            ):
                continue
            ids = list(
                job.traces.order_by("pk").values_list("pk", flat=True)[
                    :JOURNAL_CHUNK_SIZE
                ]
            )
            job.traces.filter(pk__in=ids).delete()
            if not job.traces.exists():
                job.journal_pruned_at = now
                job.save(update_fields=["journal_pruned_at", "gmt_modified"])
        pruned = True
        break
    if last_checked_pk != cursor:
        _save_retention_cursor(last_checked_pk)
    return pruned or closed or expired_drafts


def _add_counters(job, changes):
    counters = Counter(job.counters)
    counters.update(changes)
    job.counters = dict(counters)
    job.save(update_fields=["counters", "gmt_modified"])


def _record_fetch(job, trace, anomalies):
    TelemetryImportStage.objects.filter(pk=trace.stage_id).update(
        fetched_count=F("fetched_count") + 1,
    )
    _add_counters(job, {**anomalies, "fetched": 1})


def _journal_rows(query):
    last_pk = 0
    while rows := list(
        query.filter(pk__gt=last_pk).order_by("pk")[:JOURNAL_CHUNK_SIZE]
    ):
        yield from rows
        last_pk = rows[-1].pk


def _part_state(part):
    return part.get("state", "ready")


def _part_inventory(manifest):
    return [{"index": part["index"], "span_ids": part["span_ids"]} for part in manifest]


def _needs_readback(trace):
    # A claimed retry may have cleared the only dispatch evidence (attempts).
    return (
        trace.delivery_state == Delivery.ACCEPTED_UNVERIFIED
        or has_dispatch_evidence(trace)
        or (
            trace.delivery_state == Delivery.DELIVERY_UNCERTAIN
            and not trace.error_category
        )
    )


def _previous_bounds(job, trace):
    # Observations fetched by Trace ID can predate the configured inventory
    # horizon. Include frozen bounds even when a prior dispatch lost its readback.
    prior = (
        TelemetryImportTrace.objects.filter(
            job__space_id=job.space_id,
            job__target_agent_id=job.target_agent_id,
            mapped_trace_id=trace.mapped_trace_id,
        )
        .exclude(pk=trace.pk)
        .exclude(delivery_state=Delivery.ID_COLLISION)
        .aggregate(
            observed_start=Min("observed_start_ns"),
            expected_start=Min("expected_start_ns"),
            observed_end=Max("observed_end_ns"),
            expected_end=Max("expected_end_ns"),
        )
    )
    starts = (trace.observed_start_ns, prior["observed_start"], prior["expected_start"])
    ends = (trace.observed_end_ns, prior["observed_end"], prior["expected_end"])
    start = min((v for v in starts if v is not None), default=None)
    end = max((v for v in ends if v is not None), default=None)
    return (start, end) if start is not None and end is not None else None


def _non_retryable_mismatch(result):
    return (
        result.evidence_gap
        or result.unexpected_span_ids
        or result.error_category in NON_RETRYABLE_MISMATCHES
    )


def _trace_delivery(job, trace):
    parts = trace.part_manifest
    metadata = parts[0] if parts else {}
    accepted = {
        part["index"] for part in parts if _part_state(part) in ("accepted", "observed")
    }
    batch_reason = metadata.get("batch_reason")
    if batch_reason is None:
        # Older journals kept the write outcome on the trace itself.
        if trace.error_category == "interrupted_dispatch":
            batch_reason = "interrupted_send"
        elif trace.error_category in ("partial_acceptance", "write_timeout"):
            batch_reason = trace.error_category
        elif trace.delivery_state == Delivery.ACCEPTED_UNVERIFIED:
            batch_reason = "clean_accept"
    dispatched = {part["index"] for part in parts if _part_state(part) != "ready"}
    delivery = TraceDeliveryState(
        stage_id=str(trace.stage_id) if trace.stage_id is not None else None,
        source_trace_id=trace.source_trace_id,
        mapped_trace_id=trace.mapped_trace_id,
        expectation=VerificationExpectation.from_dict(trace.verification_expectation),
        part_span_ids=tuple(tuple(part["span_ids"]) for part in parts),
        delivery_state=to_contract_delivery_state(trace.delivery_state),
        batch_reason=batch_reason,
        ever_clean_accepted=metadata.get(
            "ever_clean_accepted", bool(parts) and len(accepted) == len(parts)
        ),
        previous_bounds_ns=_previous_bounds(job, trace),
        check_full_inventory=True,
        attempts=trace.attempts,
        accepted_parts=accepted,
        dispatched_parts=dispatched,
    )
    if parts:
        # The reconciler assumes all parts were sent when no evidence is
        # supplied. A persisted manifest can explicitly show all parts ready.
        delivery.dispatched_parts = dispatched
    return delivery


def _verification_state(result):
    try:
        return from_contract_delivery_state(result.delivery_state, fetched=True)
    except ValueError:
        raise JobFailure("invalid_verification_result") from None


def _lease_renewal_interval() -> timedelta:
    return min(LEASE_RENEWAL_INTERVAL, LEASE_DURATION / 2)


def _lease_renewal_due(current: TelemetryImportJob, now) -> bool:
    interval = _lease_renewal_interval()
    if interval <= timedelta(0):
        return True
    if current.heartbeat_at is None or current.lease_expires_at is None:
        return True
    if now - current.heartbeat_at >= interval:
        return True
    return current.lease_expires_at - now <= LEASE_DURATION - interval


class TelemetryImportWorker:
    def __init__(
        self,
        *,
        registry=None,
        writer=None,
        verifier: TelemetryImportVerifier | None = None,
        stopped=None,
        now=timezone.now,
        clock=time.monotonic,
        sleeper=None,
        settling_timeout_seconds=DEFAULT_SETTLING_TIMEOUT_SECONDS,
        initial_poll_delay_seconds=DEFAULT_INITIAL_POLL_DELAY_SECONDS,
        max_poll_delay_seconds=DEFAULT_MAX_POLL_DELAY_SECONDS,
        capacity_backoff_base_seconds=DEFAULT_CAPACITY_BACKOFF_BASE_SECONDS,
        is_trace_deleted=None,
        initial_sub_batch_traces=INITIAL_SUB_BATCH_TRACES,
        sub_batch_traces=SUB_BATCH_TRACES,
        initial_batch_wait_seconds=INITIAL_BATCH_WAIT_SECONDS,
        steady_batch_wait_seconds=STEADY_BATCH_WAIT_SECONDS,
    ):
        self.registry = registry if registry is not None else get_default_registry()
        self.stopped = stopped if stopped is not None else Event()
        self.writer = (
            writer if writer is not None else CollectorWriter(sleep=self.stopped.wait)
        )
        self.verifier = (
            verifier if verifier is not None else SignozTelemetryImportVerifier()
        )
        self.now = now
        self.clock = clock
        self.sleeper = sleeper if sleeper is not None else self.stopped.wait
        self.settling_timeout_seconds = settling_timeout_seconds
        self.initial_poll_delay_seconds = initial_poll_delay_seconds
        self.max_poll_delay_seconds = max_poll_delay_seconds
        self.capacity_backoff_base_seconds = capacity_backoff_base_seconds
        self.is_trace_deleted = is_trace_deleted
        self.initial_sub_batch_traces = initial_sub_batch_traces
        self.sub_batch_traces = sub_batch_traces
        self.initial_batch_wait_seconds = initial_batch_wait_seconds
        self.steady_batch_wait_seconds = steady_batch_wait_seconds
        self._inventory_key = None
        self._inventory_bounds = None
        self._inventory_gap = False

    def run_once(self) -> bool:
        if not worker_topology_supported() or self.stopped.is_set():
            return False
        cleaned = sweep_retention(self.now())
        job = claim_job(self.now)
        if job is None:
            return cleaned
        self.run_claimed_job(job)
        return True

    @staticmethod
    def _renew_lease_if_due(current: TelemetryImportJob, now) -> bool:
        if not _lease_renewal_due(current, now):
            return False
        new_expiry = now + LEASE_DURATION
        updated = TelemetryImportJob.objects.filter(
            pk=current.pk,
            lease_owner=current.lease_owner,
            lease_expires_at__gt=now,
        ).update(
            lease_expires_at=new_expiry,
            heartbeat_at=now,
        )
        if not updated:
            raise LeaseLost
        current.lease_expires_at = new_expiry
        current.heartbeat_at = now
        return True

    @contextmanager
    def _checkpoint_session(self, job, *, renew: bool = True):
        with transaction.atomic():
            now = self.now()
            current = (
                TelemetryImportJob.objects.select_for_update()
                .filter(
                    pk=job.pk,
                    lease_owner=job.lease_owner,
                    lease_expires_at__gt=now,
                )
                .first()
            )
            if current is None:
                raise LeaseLost
            if renew:
                self._renew_lease_if_due(current, now)
            yield current, now

    @contextmanager
    def _checkpoint(self, job, *, renew: bool = True):
        with self._checkpoint_session(job, renew=renew) as (current, _):
            yield current

    def _check_running(self, current):
        if (
            current.state != State.RUNNING
            or self.stopped.is_set()
            or not worker_topology_supported()
        ):
            raise JobHalted

    def _boundary(self, job):
        with self._checkpoint_session(job, renew=False) as (current, now):
            self._check_running(current)
            self._renew_lease_if_due(current, now)
        if job.space.type != 2 and job.creator_id is None:
            raise JobFailure("target_agent_unavailable")
        if error := target_error(job, job.creator):
            raise JobFailure(error)

    def _backoff(self, job, delay, category):
        with self._checkpoint(job) as current:
            self._check_running(current)
            _add_counters(current, {category: 1})
        self._sleep(job, delay, self.writer.sleep)

    def _sleep(self, job, delay, sleeper):
        slept = False
        while delay > 0:
            self._boundary(job)
            pause = min(delay, 1.0)
            sleeper(pause)
            delay -= pause
            slept = True
        if slept:
            self._boundary(job)

    def run_claimed_job(self, job):
        try:
            try:
                self._recover_pending(job)
                self._boundary(job)
                if job.id_scheme != ID_SCHEME_V1:
                    raise JobFailure("unsupported_id_scheme")
                mapper = TelemetryIdMapper(
                    SourceNamespace.from_dict(job.source_namespace)
                )
                adapter = self.registry.get(job.source_type)
                credentials = decrypt_job_credentials(job.credentials_ciphertext)
                ctx = AdapterContext(
                    source_type=job.source_type,
                    source_host=job.source_host,
                    credentials=credentials,
                    source_config=job.source_config,
                    http_client=self.registry.create_http_client(
                        adapter.source_type,
                        allowed_hosts=settings.AIVISION_TELEMETRY_IMPORT_ALLOWED_HOSTS,
                        before_request=lambda: self._boundary(job),
                        on_progress=lambda: self._boundary(job),
                    ),
                    rate_limit_rps=job.rate_limit_rps,
                    window_from=job.window_from,
                    window_to=job.window_to,
                    project_id=job.source_project_id,
                    clock=self.clock,
                    sleeper=lambda delay: self._sleep(job, delay, self.sleeper),
                )
                for trace in _journal_rows(
                    job.traces.filter(
                        delivery_state__in=(*RECONCILABLE, Delivery.PENDING_DISPATCH)
                    )
                ):
                    if _needs_readback(trace):
                        self._reconcile(job, ctx, adapter, mapper, trace)
                trace_summaries = self._discover(job, ctx, adapter, mapper)
                self._fetch(job, ctx, adapter, mapper, trace_summaries)
                self._boundary(job)
                left_behind = self._audit_left_behind(job, ctx, adapter)
                self._finish(job, left_behind=left_behind)
            except JobHalted:
                self._halt(job)
            except LeaseLost:
                raise
            except Exception as exc:
                codes = {
                    JobFailure: str,
                    CollectorConfigurationError: str,
                    JobCredentialsError: str,
                    UnsupportedSourceTypeError: lambda exc: exc.code,
                    SourceConnectionError: lambda exc: exc.code,
                    SourceFetchError: lambda exc: exc.code,
                    IdCollisionError: lambda exc: exc.code,
                    VerificationLimitExceededError: lambda exc: exc.code,
                }
                error = codes.get(type(exc))
                if error is None:
                    logger.error(
                        "Telemetry import %s failed (%s)", job.uuid, type(exc).__name__
                    )
                self._recover_pending(job)
                try:
                    self._finish(
                        job,
                        State.FAILED,
                        error(exc) if error else "telemetry_import_worker_error",
                    )
                except JobHalted:
                    self._halt(job)
        except LeaseLost:
            logger.info("Telemetry import %s lease lost", job.uuid)

    def _audit_left_behind(self, job, ctx, adapter):
        def lookup_imported_traces(source_ids):
            self._boundary(job)
            imported_traces = set()
            for offset in range(0, len(source_ids), JOURNAL_CHUNK_SIZE):
                chunk = source_ids[offset : offset + JOURNAL_CHUNK_SIZE]
                imported_traces.update(
                    job.traces.filter(
                        delivery_state__in=SUCCESS, source_trace_id__in=chunk
                    ).values_list("source_trace_id", flat=True)
                )
            return imported_traces

        try:
            audit = adapter.audit_left_behind(ctx, lookup_imported_traces)
            count = audit.get("scores_left_behind")
            # Persist only the bounded count and fixed report fields.
            if (
                audit.get("window_bounded") is True
                and type(count) is int
                and count >= 0
            ):
                return {"scores_left_behind": count, "window_bounded": True}
        except (JobHalted, LeaseLost, JobFailure):
            raise
        except Exception:
            logger.warning("Telemetry import %s scores audit failed", job.uuid)
        return {
            "scores_left_behind": None,
            "window_bounded": True,
            "reason": "scores_count_unavailable",
        }

    def _discover(self, job, ctx, adapter, mapper):
        # Keep recent source summaries in memory only. Older pages and resumed
        # work use the adapter's individual trace lookup.
        summary_pages = deque(maxlen=DISCOVERY_SUMMARY_PAGES)
        with self._checkpoint(job) as current:
            self._check_running(current)
            if not job.stages.exists():
                start = job.window_from
                stages = []
                while start < job.window_to:
                    end = min(start + STAGE_SIZE, job.window_to)
                    stages.append(
                        TelemetryImportStage(job=job, stage_from=start, stage_to=end)
                    )
                    start = end
                TelemetryImportStage.objects.bulk_create(stages)

        while (
            stage := job.stages.filter(state__in=(Stage.PENDING, Stage.DISCOVERING))
            .order_by("stage_from", "pk")
            .first()
        ):
            self._boundary(job)
            cursor = stage.cursor if stage.state == Stage.DISCOVERING else None
            page = adapter.discover_stage(ctx, stage.stage_from, stage.stage_to, cursor)
            if page.next_cursor is not None and page.next_cursor == cursor:
                raise JobFailure("source_cursor_stalled")
            self._save_discovery_page(job, stage, mapper, page)
            if page.trace_summaries and stage.state != Stage.SPLIT:
                summary_pages.appendleft(page.trace_summaries)

        with self._checkpoint(job) as current:
            self._check_running(current)
            # If a trace disappeared while the parent was being rescanned,
            # retain its discovery evidence without fetching from a split stage.
            job.traces.filter(
                stage__state=Stage.SPLIT, delivery_state=Delivery.DISCOVERED
            ).update(
                delivery_state=Delivery.SOURCE_CHANGED,
                error_category="source_changed",
                gmt_modified=self.now(),
            )
            self._merge_empty_stages(job)
        return ChainMap(*summary_pages)

    def _save_discovery_page(self, job, stage, mapper, page):
        with self._checkpoint(job) as current:
            self._check_running(current)
            inserts = []
            collisions = set()
            discovered = stage.discovered_count
            new_by_mapped = {}
            if "discovered" not in current.counters:
                current.counters["discovered"] = job.traces.count()
            total = current.counters["discovered"]
            source_ids = list(dict.fromkeys(page.source_trace_ids))
            can_split = stage.stage_to - stage.stage_from >= 2 * MIN_STAGE_SIZE
            rehomed = []
            for offset in range(0, len(source_ids), JOURNAL_CHUNK_SIZE):
                ids = source_ids[offset : offset + JOURNAL_CHUNK_SIZE]
                existing = {
                    trace.source_trace_id: trace
                    for trace in job.traces.filter(
                        source_trace_id__in=ids
                    ).select_related("stage")
                }
                mapped = {
                    source_id: mapper.map_trace_id(source_id)
                    for source_id in ids
                    if source_id not in existing
                }
                original = {
                    trace.mapped_trace_id: trace
                    for trace in job.traces.filter(mapped_trace_id__in=mapped.values())
                }
                for source_id in ids:
                    previous = existing.get(source_id)
                    if previous is not None:
                        parent = previous.stage
                        if (
                            parent
                            and parent.state == Stage.SPLIT
                            and (
                                parent.stage_from <= stage.stage_from
                                and stage.stage_to <= parent.stage_to
                            )
                        ):
                            previous.stage = stage
                            rehomed.append(previous.pk)
                            discovered += 1
                    else:
                        mapped_id = mapped[source_id]
                        conflict = new_by_mapped.get(mapped_id) or original.get(
                            mapped_id
                        )
                        trace = TelemetryImportTrace(
                            job=job,
                            stage=stage,
                            source_trace_id=source_id,
                            mapped_trace_id=mapped_id,
                        )
                        if conflict is not None:
                            # Keep both source IDs in the journal. Reserve a
                            # non-OTLP key for the row that cannot own the hash.
                            trace.mapped_trace_id = (
                                "!"
                                + hashlib.sha256(source_id.encode()).hexdigest()[:31]
                            )
                            trace.delivery_state = conflict.delivery_state = (
                                Delivery.ID_COLLISION
                            )
                            trace.error_category = conflict.error_category = (
                                "id_collision"
                            )
                            if conflict.pk is not None:
                                collisions.add(conflict.pk)
                        else:
                            new_by_mapped[mapped_id] = trace
                        inserts.append(trace)
                        discovered += 1
                        if (
                            total + len(inserts)
                            > settings.AIVISION_TELEMETRY_IMPORT_MAX_TRACES
                        ):
                            raise JobFailure("trace_limit_exceeded")
            job.traces.filter(pk__in=collisions).update(
                delivery_state=Delivery.ID_COLLISION,
                error_category="id_collision",
                gmt_modified=self.now(),
            )
            for offset in range(0, len(rehomed), JOURNAL_CHUNK_SIZE):
                job.traces.filter(
                    pk__in=rehomed[offset : offset + JOURNAL_CHUNK_SIZE]
                ).update(stage=stage, gmt_modified=self.now())
            TelemetryImportTrace.objects.bulk_create(
                inserts, batch_size=JOURNAL_CHUNK_SIZE
            )
            stage.discovered_count = discovered
            stage.cursor = page.next_cursor or ""
            if can_split and discovered > STAGE_TRACE_LIMIT:
                stage.state = Stage.SPLIT
                intervals = (stage.stage_to - stage.stage_from) // MIN_STAGE_SIZE
                midpoint = stage.stage_from + (intervals // 2) * MIN_STAGE_SIZE
                TelemetryImportStage.objects.bulk_create(
                    [
                        TelemetryImportStage(
                            job=job, stage_from=stage.stage_from, stage_to=midpoint
                        ),
                        TelemetryImportStage(
                            job=job, stage_from=midpoint, stage_to=stage.stage_to
                        ),
                    ]
                )
            elif page.next_cursor is not None:
                stage.state = Stage.DISCOVERING
            else:
                stage.state = Stage.DISCOVERED
            stage.save(
                update_fields=["discovered_count", "cursor", "state", "gmt_modified"]
            )
            skipped = Counter(record["reason"] for record in page.skipped_records)
            skipped["discovered"] = len(inserts)
            _add_counters(current, skipped)

    def _merge_empty_stages(self, job):
        empty = job.stages.filter(
            state=Stage.DISCOVERED,
            discovered_count=0,
        ).order_by("stage_from", "pk")
        previous = None
        for stage in empty:
            if previous is not None and previous.stage_to == stage.stage_from:
                previous.stage_to = stage.stage_to
                previous.save(update_fields=["stage_to", "gmt_modified"])
                stage.delete()
            else:
                stage.state = Stage.SKIPPED
                stage.save(update_fields=["state", "gmt_modified"])
                previous = stage

    def _prepare(self, job, ctx, adapter, mapper, trace, *, trace_data=None):
        built = None
        first_fetch = trace.source_observation_count is None
        self._boundary(job)
        try:
            built = adapter.fetch_and_build_trace(
                ctx,
                trace.source_trace_id,
                (trace.stage.stage_from, trace.stage.stage_to),
                mapper,
                agent=job.target_agent,
                trace_data=trace_data,
            )
            prepared = prepare_trace(
                built, adapter, job.target_agent, ctx, trace.mapped_trace_id
            )
        except (
            TraceBatchError,
            SourceConnectionError,
            SourceFetchError,
            IdCollisionError,
            VerificationLimitExceededError,
            DecodeError,
        ) as exc:
            if isinstance(exc, (IdCollisionError, VerificationLimitExceededError)):
                state = category = exc.code
            elif isinstance(exc, (SourceConnectionError, SourceFetchError)):
                state, category = Delivery.SOURCE_FAILED, exc.code
            elif isinstance(exc, TraceBatchError):
                state = category = str(exc)
                if trace.verification_expectation and state in (
                    Delivery.SPAN_TOO_LARGE,
                    Delivery.TRACE_WITHOUT_OBSERVATIONS,
                ):
                    state = category = Delivery.SOURCE_CHANGED
            else:
                state = category = Delivery.SOURCE_FAILED
            with self._checkpoint(job) as current:
                self._check_running(current)
                if built is not None and first_fetch:
                    trace.source_observation_count = built.source_observation_count
                    trace.source_completeness = built.completeness
                    trace.mapped_session_id = built.mapped_session_id or ""
                    _record_fetch(current, trace, built.anomalies)
                    self._save_outcome(
                        trace,
                        state,
                        category,
                        "source_observation_count",
                        "source_completeness",
                        "mapped_session_id",
                    )
                else:
                    self._save_outcome(trace, state, category)
            return None

        expectation = prepared.expectation.to_dict()
        if trace.verification_expectation:
            if (
                expectation != trace.verification_expectation
                or prepared.payload_digest != trace.payload_digest
                or prepared.manifest() != _part_inventory(trace.part_manifest)
            ):
                with self._checkpoint(job) as current:
                    self._check_running(current)
                    self._save_outcome(trace, Delivery.SOURCE_CHANGED, "source_changed")
                return None
        else:
            with self._checkpoint(job) as current:
                self._check_running(current)
                trace.verification_expectation = expectation
                trace.part_manifest = prepared.manifest()
                trace.payload_digest = prepared.payload_digest
                trace.expected_span_count = len(prepared.expectation.expected_span_ids)
                trace.expected_start_ns = prepared.expectation.expected_start_ns
                trace.expected_end_ns = prepared.expectation.expected_end_ns
                trace.source_observation_count = built.source_observation_count
                trace.source_completeness = built.completeness
                trace.mapped_session_id = built.mapped_session_id or ""
                trace.save(
                    update_fields=[
                        "verification_expectation",
                        "part_manifest",
                        "payload_digest",
                        "expected_span_count",
                        "expected_start_ns",
                        "expected_end_ns",
                        "source_observation_count",
                        "source_completeness",
                        "mapped_session_id",
                        "gmt_modified",
                    ]
                )
                if first_fetch:
                    _record_fetch(current, trace, built.anomalies)
        return prepared

    def _fetch(self, job, ctx, adapter, mapper, trace_summaries):
        first_batch_flushed = job.traces.filter(
            delivery_state=Delivery.VERIFIED
        ).exists()
        stages = job.stages.filter(
            state__in=(Stage.DISCOVERED, Stage.FETCHING, Stage.COMPLETED),
        ).order_by("stage_from", "pk")
        for stage in stages:
            self._boundary(job)
            traces = job.traces.filter(stage=stage, delivery_state__in=FETCHABLE)
            if traces.exists():
                with self._checkpoint(job) as current:
                    self._check_running(current)
                    stage.state = Stage.FETCHING
                    stage.save(update_fields=["state", "gmt_modified"])
                first_batch_flushed = self._write_stage(
                    job,
                    ctx,
                    adapter,
                    mapper,
                    traces.select_related("stage"),
                    trace_summaries,
                    first_batch_flushed=first_batch_flushed,
                )
            with self._checkpoint(job) as current:
                self._check_running(current)
                self._finish_stage(stage)

    def _write_stage(
        self,
        job,
        ctx,
        adapter,
        mapper,
        traces,
        trace_summaries,
        *,
        first_batch_flushed=False,
    ):
        batch = []
        size = count = 0
        batch_started = None

        def flush():
            nonlocal size, count, batch_started, first_batch_flushed
            if batch:
                entries = list(batch)
                batch.clear()
                size = count = 0
                batch_started = None
                self._send_batch(job, entries)
                first_batch_flushed = True
                for trace, _, _ in entries:
                    self._reconcile(job, ctx, adapter, mapper, trace)

        def flush_if_expired():
            wait_limit = (
                self.steady_batch_wait_seconds
                if first_batch_flushed
                else self.initial_batch_wait_seconds
            )
            if batch_started is not None and self.clock() - batch_started >= wait_limit:
                flush()

        for trace in _journal_rows(traces):
            if (
                trace.delivery_state == Delivery.PENDING_DISPATCH
                and has_dispatch_evidence(trace)
            ):
                self._reconcile(job, ctx, adapter, mapper, trace)
                flush_if_expired()
                continue
            trace_data = (
                trace_summaries.get(trace.source_trace_id)
                if trace.source_observation_count is None
                else None
            )
            fetch_started = self.clock()
            prepared = self._prepare(
                job, ctx, adapter, mapper, trace, trace_data=trace_data
            )
            if prepared is None or (
                trace.delivery_state == Delivery.DISCOVERED
                and self._already_present(job, trace, prepared.expectation)
            ):
                flush_if_expired()
                continue
            if len(prepared.parts) != 1:
                flush()
                self._send_pending_parts(job, trace, prepared)
                self._reconcile(job, ctx, adapter, mapper, trace)
                first_batch_flushed = True
                continue
            part = prepared.parts[0]
            if batch and (
                size + len(part.payload) > MAX_BATCH_BYTES
                or count + len(part.span_ids) > MAX_BATCH_SPANS
            ):
                flush()
                batch_started = self.clock()
            elif batch_started is None:
                batch_started = fetch_started
            batch.append((trace, 0, part))
            size += len(part.payload)
            count += len(part.span_ids)
            trace_limit = (
                self.sub_batch_traces
                if first_batch_flushed
                else self.initial_sub_batch_traces
            )
            if len(batch) >= trace_limit:
                flush()
            else:
                flush_if_expired()
        flush()
        return first_batch_flushed

    def _send_pending_parts(self, job, trace, prepared, *, indices=None):
        for index, part in enumerate(prepared.parts):
            if indices is not None and index not in indices:
                continue
            status = _part_state(trace.part_manifest[index])
            if status not in ("ready", "retry"):
                continue
            outcome = self._send_batch(job, [(trace, index, part)])
            if outcome != Delivery.ACCEPTED_UNVERIFIED:
                break

    def _send_batch(self, job, entries):
        # Repeated field encodings concatenate into one OTLP request. The
        # exact sum of the serialized parts is also its on-wire byte size.
        payload = b"".join(part.payload for _, _, part in entries)
        self._boundary(job)
        previous_states = [
            _part_state(trace.part_manifest[index]) for trace, index, _ in entries
        ]

        def admit():
            self._boundary(job)
            with self._checkpoint(job) as current:
                # Commit the in-flight admission before calling the collector.
                # Cancellation can then settle this request without admitting
                # any later request or retry.
                self._check_running(current)
                for trace, index, _ in entries:
                    trace.part_manifest[index]["state"] = "sending"
                    trace.attempts = max(trace.attempts, 1)
                    trace.delivery_state = Delivery.PENDING_DISPATCH
                    trace.save(
                        update_fields=[
                            "part_manifest",
                            "attempts",
                            "delivery_state",
                            "gmt_modified",
                        ]
                    )
                _add_counters(current, {"write_requests": 1})

        def wait_for_retry(delay):
            # An explicit overload rejected this request. Checkpoint it before
            # waiting so a pause or restart can safely resume the unsent part.
            with self._checkpoint(job):
                for (trace, index, _), status in zip(
                    entries, previous_states, strict=True
                ):
                    trace.part_manifest[index]["state"] = status
                    trace.save(update_fields=["part_manifest", "gmt_modified"])
            self._backoff(job, delay, "write_backoffs")

        try:
            outcome = self.writer.write(
                job,
                job.target_agent,
                payload,
                before_send=admit,
                wait_for_retry=wait_for_retry,
                wait=lambda delay: self._sleep(job, delay, self.writer.sleep),
            )
        except CollectorConfigurationError as exc:
            with self._checkpoint(job):
                for trace, index, _ in entries:
                    self._save_part(trace, index, Delivery.REJECTED, str(exc))
            raise
        with self._checkpoint(job) as current:
            changes = {}
            if outcome.rejected_spans:
                changes = {
                    "partial_acceptance_batches": 1,
                    "rejected_spans": outcome.rejected_spans,
                }
            if outcome.error_category == "write_timeout":
                changes["write_timeouts"] = 1
            if changes:
                _add_counters(current, changes)
            state = from_contract_delivery_state(outcome.state, fetched=True)
            for trace, index, _ in entries:
                self._save_part(trace, index, state, outcome.error_category)
        return state

    def _save_part(self, trace, index, result, error):
        statuses = {
            Delivery.ACCEPTED_UNVERIFIED: "accepted",
            Delivery.DELIVERY_UNCERTAIN: "uncertain",
            Delivery.REJECTED: "rejected",
        }
        trace.part_manifest[index]["state"] = statuses[result]
        parts = {_part_state(part) for part in trace.part_manifest}
        metadata = trace.part_manifest[0]
        if result == Delivery.DELIVERY_UNCERTAIN:
            metadata["batch_reason"] = error
        elif result == Delivery.ACCEPTED_UNVERIFIED and parts <= {
            "accepted",
            "observed",
        }:
            metadata["batch_reason"] = "clean_accept"
            metadata["ever_clean_accepted"] = True
        if result == Delivery.DELIVERY_UNCERTAIN or "uncertain" in parts:
            state = Delivery.DELIVERY_UNCERTAIN
        elif "rejected" in parts:
            state = (
                Delivery.PARTIALLY_REJECTED
                if parts & {"accepted", "observed"}
                else Delivery.REJECTED
            )
        elif parts <= {"accepted", "observed"}:
            state = Delivery.ACCEPTED_UNVERIFIED
        else:
            state = Delivery.PENDING_DISPATCH
        self._save_outcome(
            trace,
            state,
            error
            or (trace.error_category if state == Delivery.DELIVERY_UNCERTAIN else ""),
            "part_manifest",
        )

    @staticmethod
    def _save_outcome(trace, state, error, *fields):
        trace.delivery_state = state
        trace.error_category = error
        trace.save(
            update_fields=["delivery_state", "error_category", "gmt_modified", *fields]
        )

    def _recover_pending(self, job):
        pending = job.traces.filter(delivery_state=Delivery.PENDING_DISPATCH)
        for trace in _journal_rows(pending):
            if not has_dispatch_evidence(trace):
                continue
            states = {_part_state(part) for part in trace.part_manifest}
            if (
                states & {"accepted", "observed", "ready", "retry"}
                and "sending" not in states
            ):
                continue
            with self._checkpoint(job):
                for part in trace.part_manifest:
                    if _part_state(part) == "sending":
                        part["state"] = "uncertain"
                if trace.part_manifest:
                    trace.part_manifest[0]["batch_reason"] = "interrupted_send"
                self._save_outcome(
                    trace,
                    Delivery.DELIVERY_UNCERTAIN,
                    "interrupted_dispatch",
                    "part_manifest",
                )

    def _query_verifier(self, job, query):
        for attempt in range(MAX_BACKOFF_RETRIES + 1):
            self._boundary(job)
            try:
                result = query()
            except TraceQueryServiceError as exc:
                if exc.code != 3037:
                    raise
                result = VerificationResult(
                    Delivery.DELIVERY_UNCERTAIN, error_category="query_capacity_busy"
                )
            if (
                _verification_state(result) != Delivery.DELIVERY_UNCERTAIN
                or result.error_category != "query_capacity_busy"
                or attempt == MAX_BACKOFF_RETRIES
            ):
                return result
            delay = self.capacity_backoff_base_seconds * backoff_seconds(
                attempt, jitter=self.writer.jitter
            )
            self._backoff(job, delay, "readback_backoffs")

    def _call_verifier(
        self, job, query, *args, on_step, read_target_last=False, **kwargs
    ):
        # Closed jobs cannot acquire new writes. Reuse one bounded lookup across
        # this lease's pre-send checks, polls and retries, never across claims.
        key = (job.pk, job.lease_owner)
        if self._inventory_key != key:
            try:
                self._inventory_bounds = replay_inventory_bounds(job, on_step)
                self._inventory_gap = False
            except ReplayBoundsUnavailable:
                self._inventory_bounds = None
                self._inventory_gap = True
            self._inventory_key = key
        if self._inventory_gap:
            return VerificationResult(
                Delivery.DELIVERY_UNCERTAIN,
                error_category="replay_bounds_unavailable",
                evidence_gap="replay_bounds_unavailable",
            )
        try:
            parameters = inspect.signature(query).parameters
        except (TypeError, ValueError):
            parameters = {}
        accepts_kwargs = any(
            param.kind == inspect.Parameter.VAR_KEYWORD for param in parameters.values()
        )
        keyword_parameters = {
            name
            for name, param in parameters.items()
            if param.kind
            in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            )
        }
        optional = {"on_step": on_step}
        if read_target_last:
            optional["read_target_last"] = True
        if self._inventory_bounds is not None:
            if not accepts_kwargs and "inventory_bounds_ns" not in keyword_parameters:
                return VerificationResult(
                    Delivery.DELIVERY_UNCERTAIN,
                    evidence_gap="full_inventory_unavailable",
                )
            kwargs["inventory_bounds_ns"] = self._inventory_bounds
        for name, value in optional.items():
            if accepts_kwargs or name in keyword_parameters:
                kwargs[name] = value
        result = query(*args, **kwargs)
        if result.evidence_gap:
            return replace(result, delivery_state=Delivery.DELIVERY_UNCERTAIN)
        return result

    def _already_present(self, job, trace, expectation):
        """Skip dispatch if readback proves a match or leaves coverage uncertain."""
        result = self._query_verifier(
            job,
            lambda: self._call_verifier(
                job,
                self.verifier.check_already_present,
                job.space,
                job.target_agent,
                expectation,
                previous_bounds_ns=_previous_bounds(job, trace),
                check_full_inventory=True,
                on_step=lambda: self._boundary(job),
            ),
        )
        if _verification_state(result) in (
            Delivery.ALREADY_PRESENT,
            Delivery.DELIVERY_UNCERTAIN,
        ):
            self._record_verification(job, trace, result, pre_dispatch=True)
            return True
        if result.observed_start_ns is not None and result.observed_end_ns is not None:
            with self._checkpoint(job) as current:
                self._check_running(current)
                trace.observed_start_ns = result.observed_start_ns
                trace.observed_end_ns = result.observed_end_ns
                trace.save(
                    update_fields=[
                        "observed_start_ns",
                        "observed_end_ns",
                        "gmt_modified",
                    ]
                )
        return False

    def _readback(self, job, delivery, *, cancelling=False, read_target_last=False):
        def on_step():
            if cancelling:
                with self._checkpoint(job):
                    if self.stopped.is_set():
                        raise _WorkerStopped
            else:
                self._boundary(job)

        on_step()
        try:
            result = self._call_verifier(
                job,
                self.verifier.verify_trace,
                job.space,
                job.target_agent,
                import_job_key_id(job),
                delivery.expectation,
                part_span_ids=delivery.part_span_ids,
                previous_bounds_ns=delivery.previous_bounds_ns,
                check_full_inventory=delivery.check_full_inventory,
                read_target_last=read_target_last,
                on_step=on_step,
            )
        except TraceQueryServiceError as exc:
            if exc.code != 3037:
                raise
            result = VerificationResult(
                Delivery.DELIVERY_UNCERTAIN, error_category="query_capacity_busy"
            )
        with self._checkpoint(job) as current:
            if cancelling:
                if self.stopped.is_set():
                    raise _WorkerStopped
            else:
                self._check_running(current)
        return result

    def _trace_deleted(self, job, mapped_trace_id):
        if self.is_trace_deleted is not None:
            return self.is_trace_deleted(mapped_trace_id)
        # Only sources confirmed by storage have replay markers. A command's
        # submitted trace IDs may include IDs that were already absent.
        phase = TraceDeletionCommand.Phase
        sources = TraceDeletionCommand.objects.filter(
            space_uuid=job.space.uuid,
            agent_uuid=job.target_agent.uuid,
            phase__in=(phase.COMMITTED, phase.WITHDRAWN),
        ).values_list("sources", flat=True)
        return any(
            source.get("trace_id") == mapped_trace_id
            for command_sources in sources.iterator()
            for source in command_sources
        )

    def _settle(self, job, delivery, reconciler):
        deadline = self.clock() + self.settling_timeout_seconds
        poll_attempt = capacity_attempt = 0
        final_pass = False
        while True:
            read_started = self.clock()
            is_final = final_pass or read_started >= deadline
            result = self._readback(job, delivery, read_target_last=is_final)
            state = _verification_state(result)
            if state == Delivery.VERIFY_MISMATCH:
                if (
                    _non_retryable_mismatch(result)
                    or reconciler._only_queued_parts_unresolved(delivery, result)
                    or (
                        reconciler._is_all_absent(result, delivery)
                        and reconciler._is_trace_deleted(delivery.mapped_trace_id)
                    )
                ):
                    return result
            elif state == Delivery.DELIVERY_UNCERTAIN:
                if (
                    result.evidence_gap
                    or result.error_category in PERMANENT_READBACK_GAPS
                    or (result.error_category or "").startswith("non_full_detail_view:")
                ):
                    return result
            else:
                return result

            if (
                state == Delivery.DELIVERY_UNCERTAIN
                and result.error_category == "query_capacity_busy"
            ):
                with self._checkpoint(job) as current:
                    self._check_running(current)
                    _add_counters(current, {"readback_backoffs": 1})
                delay = reconciler._jittered_backoff(
                    self.capacity_backoff_base_seconds, capacity_attempt
                )
                capacity_attempt += 1
            else:
                delay = reconciler._jittered_backoff(
                    self.initial_poll_delay_seconds, poll_attempt
                )
                poll_attempt += 1
            remaining = deadline - self.clock()
            if remaining <= 0:
                # The detail read can predate a slow outside-window scan. Confirm
                # missing or stale spans once more if the target was read first.
                if state == Delivery.VERIFY_MISMATCH and not is_final:
                    final_pass = True
                    continue
                return result
            if delay >= remaining:
                final_pass = True
            self._sleep(job, min(delay, remaining), self.sleeper)

    def _reconcile(self, job, ctx, adapter, mapper, trace):
        deleted = False

        def check_deleted(trace_id):
            nonlocal deleted
            # A completed deletion can clear its command while we are settling.
            if not deleted:
                deleted = self._trace_deleted(job, trace_id)
            return deleted

        reconciler = DeliveryReconciler(
            self.verifier,
            job.space,
            job.target_agent,
            import_job_key_id(job),
            max_poll_delay_seconds=self.max_poll_delay_seconds,
            rng=lambda: self.writer.jitter(0, 1),
            is_deleted_trace=check_deleted,
        )
        while (
            trace.delivery_state in (*RECONCILABLE, Delivery.PENDING_DISPATCH)
            and trace.verification_expectation
        ):
            delivery = _trace_delivery(job, trace)
            result = self._settle(job, delivery, reconciler)
            if (
                result.delivery_state == Delivery.VERIFY_MISMATCH
                and not _non_retryable_mismatch(result)
            ):
                deleted_and_absent = reconciler._is_all_absent(
                    result, delivery
                ) and reconciler._is_trace_deleted(delivery.mapped_trace_id)
                if not deleted_and_absent:
                    queued = reconciler._only_queued_parts_unresolved(delivery, result)
                    retries = ()
                    if not queued:
                        eligible = reconciler._retryable_dispatched_parts(
                            delivery, result
                        )
                        scheduled = {
                            part["index"]
                            for part in trace.part_manifest
                            if _part_state(part) == "retry"
                        }
                        retries = tuple(
                            index for index in eligible if index in scheduled
                        )
                        if not retries and trace.attempts < MAX_RECEIPT_ATTEMPTS:
                            retries = eligible
                    if queued or retries:
                        self._queue_parts(job, trace, delivery, result, retries)
                        if prepared := self._prepare(job, ctx, adapter, mapper, trace):
                            self._send_pending_parts(
                                job, trace, prepared, indices=retries or None
                            )
                        continue
                reconciler._finalize_non_verified(delivery, result)
                result = replace(
                    result,
                    delivery_state=delivery.delivery_state,
                    error_category=(
                        delivery.batch_reason or "write_timeout"
                        if delivery.delivery_state == Delivery.DELIVERY_UNCERTAIN
                        else delivery.error_category
                    ),
                )
            if self._record_verification(job, trace, result):
                raise JobHalted
            return

    def _queue_parts(self, job, trace, delivery, result, retries):
        with self._checkpoint(job) as current:
            self._check_running(current)
            if trace.part_manifest:
                metadata = trace.part_manifest[0]
                metadata["batch_reason"] = delivery.batch_reason
                metadata["ever_clean_accepted"] = delivery.ever_clean_accepted
            scheduled = {
                part["index"]
                for part in trace.part_manifest
                if _part_state(part) == "retry"
            }
            for part in trace.part_manifest:
                if _part_state(part) != "ready":
                    part["state"] = "retry" if part["index"] in retries else "observed"
            if not scheduled.issuperset(retries):
                trace.attempts += 1
                _add_counters(current, {"trace_retries": 1})
            self._set_observed_bounds(trace, result)
            self._save_outcome(
                trace,
                Delivery.PENDING_DISPATCH,
                "",
                "attempts",
                "observed_start_ns",
                "observed_end_ns",
                "part_manifest",
            )

    @staticmethod
    def _set_observed_bounds(trace, result):
        if result.observed_start_ns is not None:
            trace.observed_start_ns = result.observed_start_ns
        if result.observed_end_ns is not None:
            trace.observed_end_ns = result.observed_end_ns

    def _record_verification(
        self, job, trace, result, *, cancelling=False, pre_dispatch=False
    ):
        state = _verification_state(result)
        if state in SUCCESS:
            if (
                (state == Delivery.ALREADY_PRESENT) != pre_dispatch
                or result.evidence_gap
                or result.missing_span_ids
                or result.stale_span_ids
                or result.unexpected_span_ids
            ):
                raise JobFailure("invalid_verification_result")
        elif state not in (
            *RECONCILABLE,
            Delivery.PENDING_DISPATCH,
            Delivery.VERIFY_MISMATCH,
            Delivery.ABSENT_AFTER_WRITE,
            Delivery.REJECTED,
            Delivery.PARTIALLY_REJECTED,
        ):
            raise JobFailure("invalid_verification_result")
        with self._checkpoint(job) as current:
            if not cancelling:
                self._check_running(current)
            breaker = False
            if state in SUCCESS:
                current.counters["consecutive_verify_mismatches"] = 0
            elif state == Delivery.VERIFY_MISMATCH and not cancelling:
                _add_counters(current, {"consecutive_verify_mismatches": 1})
                breaker = (
                    current.counters["consecutive_verify_mismatches"] >= MISMATCH_LIMIT
                )

            if state in SUCCESS:
                trace.verified_at = self.now()
                _add_counters(current, {to_contract_delivery_state(state): 1})
            if state == Delivery.VERIFIED:
                TelemetryImportStage.objects.filter(pk=trace.stage_id).update(
                    verified_count=F("verified_count") + 1,
                    gmt_modified=self.now(),
                )
                Agent.objects.filter(
                    pk=job.target_agent_id, status=2, gmt_deleted__isnull=True
                ).update(
                    status=1,
                    gmt_modified=self.now(),
                )
            self._set_observed_bounds(trace, result)

            category = result.error_category or result.evidence_gap
            if state in (Delivery.ACCEPTED_UNVERIFIED, Delivery.PENDING_DISPATCH):
                state = trace.delivery_state
                category = category or trace.error_category
            elif state not in SUCCESS:
                category = category or result.delivery_state

            self._save_outcome(
                trace,
                state,
                category or "",
                "observed_start_ns",
                "observed_end_ns",
                "verified_at",
            )
            if breaker:
                current.state = State.PAUSING
                current.last_error_code = "verify_mismatch_circuit_breaker"
                current.save(update_fields=["state", "last_error_code", "gmt_modified"])
        return breaker

    def _halt(self, job):
        self._recover_pending(job)
        with self._checkpoint_session(job, renew=False) as (current, now):
            if current.state == State.PAUSING:
                current.state = State.PAUSED
                current.last_error_message = ""
                self._release_lease(
                    current, "state", "last_error_message", heartbeat_at=now
                )
                return
            if current.state == State.RUNNING or self.stopped.is_set():
                # Leave interrupted work claimable as soon as the service restarts.
                self._release_lease(current, heartbeat_at=now)
                return
            self._renew_lease_if_due(current, now)
        for trace in _journal_rows(
            job.traces.filter(
                delivery_state__in=(*RECONCILABLE, Delivery.PENDING_DISPATCH)
            )
        ):
            if self.stopped.is_set():
                break
            if not _needs_readback(trace):
                continue
            result = VerificationResult(Delivery.DELIVERY_UNCERTAIN)
            try:
                if trace.verification_expectation:
                    result = self._readback(
                        job, _trace_delivery(job, trace), cancelling=True
                    )
            except _WorkerStopped:
                break
            except LeaseLost:
                raise
            except Exception as exc:
                logger.warning(
                    "Telemetry import %s cancellation readback failed (%s)",
                    job.uuid,
                    type(exc).__name__,
                )
            if self.stopped.is_set():
                break
            if result.delivery_state != Delivery.VERIFIED:
                result = replace(
                    result,
                    delivery_state=Delivery.DELIVERY_UNCERTAIN,
                    error_category=result.error_category or "cancelled_before_settled",
                )
            self._record_verification(job, trace, result, cancelling=True)
        self._finish(job, State.CANCELLED)

    def _finish_stage(self, stage):
        traces = TelemetryImportTrace.objects.filter(stage=stage)
        stats = dict(
            traces.values_list("delivery_state").annotate(total=Count("pk")).order_by()
        )
        stage.fetched_count = traces.filter(
            source_observation_count__isnull=False
        ).count()
        stage.verified_count = stats.get(Delivery.VERIFIED, 0)
        stage.failed_count = sum(stats.get(state, 0) for state in FAILED_OUTCOMES)
        stage.state = Stage.COMPLETED
        stage.save(
            update_fields=[
                "state",
                "fetched_count",
                "verified_count",
                "failed_count",
                "gmt_modified",
            ]
        )

    def _finish(self, job, state=None, code="", *, left_behind=None):
        with self._checkpoint_session(job, renew=False) as (current, now):
            if self.stopped.is_set() and current.state in (
                State.RUNNING,
                State.CANCELLING,
            ):
                self._release_lease(current, heartbeat_at=now)
                return
            if current.state == State.CANCELLING and state != State.CANCELLED:
                raise JobHalted
            if state is None:
                self._check_running(current)
            if state == State.FAILED and current.state == State.PAUSING:
                state, code = State.PAUSED, ""
            if state != State.PAUSED:
                delivery = dict(
                    job.traces.values_list("delivery_state")
                    .annotate(total=Count("pk"))
                    .order_by()
                )
                if state is None:
                    state = (
                        State.COMPLETED_WITH_ERRORS
                        if set(delivery) - set(SUCCESS)
                        else State.COMPLETED
                    )
                current.counters = {
                    **current.counters,
                    "failed": sum(delivery.get(state, 0) for state in FAILED_OUTCOMES),
                }
                current.report_summary = {
                    "delivery_breakdown": delivery,
                    "counters": current.counters,
                }
                if left_behind is not None:
                    current.report_summary["left_behind"] = left_behind
                current.finished_at = now
            if state == State.CANCELLED:
                current.credentials_ciphertext = ""
            current.state = state
            current.last_error_code = code
            current.last_error_message = ""
            self._release_lease(
                current,
                "state",
                "credentials_ciphertext",
                "finished_at",
                "counters",
                "last_error_code",
                "last_error_message",
                "report_summary",
                heartbeat_at=now,
            )

    @staticmethod
    def _release_lease(current, *fields, heartbeat_at):
        current.lease_owner = ""
        current.lease_expires_at = None
        current.heartbeat_at = heartbeat_at
        current.save(
            update_fields=[
                *fields,
                "lease_owner",
                "lease_expires_at",
                "heartbeat_at",
                "gmt_modified",
            ]
        )
