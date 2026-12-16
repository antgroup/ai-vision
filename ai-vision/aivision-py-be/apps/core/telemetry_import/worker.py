"""Drive telemetry imports from durable, lease-fenced checkpoints."""

import hashlib
import logging
from collections import ChainMap, Counter, deque
from contextlib import contextmanager
from datetime import timedelta
from threading import Event
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.db.models import Count, F, Q
from django.utils import timezone
from google.protobuf.message import DecodeError

from apps.core.models import (
    Agent,
    PlatformConfig,
    TelemetryImportJob,
    TelemetryImportStage,
    TelemetryImportTrace,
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
from .preflight import target_error
from .registry import get_default_registry
from .service import (
    FAILED_OUTCOMES,
    RETRYABLE_OUTCOMES,
    TERMINAL_STATES,
    from_contract_delivery_state,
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
STAGE_SIZE = timedelta(days=1)
MIN_STAGE_SIZE = timedelta(minutes=15)
STAGE_TRACE_LIMIT = 1000
JOURNAL_CHUNK_SIZE = 250
DISCOVERY_SUMMARY_PAGES = 4
MAX_RECEIPT_ATTEMPTS = 3
MISMATCH_LIMIT = 5
ACTIVE_STATES = (State.RUNNING, State.PAUSING, State.CANCELLING)
RECONCILABLE = (Delivery.ACCEPTED_UNVERIFIED, Delivery.DELIVERY_UNCERTAIN)
SUCCESS = (Delivery.VERIFIED, Delivery.ALREADY_PRESENT)
FETCHABLE = (Delivery.DISCOVERED, Delivery.PENDING_DISPATCH)
CLAIM_LOCK = "telemetry_import_worker"


class LeaseLost(Exception):
    pass


class JobHalted(Exception):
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


@transaction.atomic
def _claim(now):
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
    if job is None:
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
    PlatformConfig.objects.get_or_create(
        platform_code=CLAIM_LOCK, defaults={"platform_name": "Telemetry import worker"}
    )
    return _claim(now)


def sweep_retention(now):
    """Close one page of jobs and prune at most one page of journal rows."""
    old = TelemetryImportJob.objects.filter(
        state__in=TERMINAL_STATES, finished_at__lte=now - timedelta(days=7)
    )
    ids = list(old.order_by("pk").values_list("pk", flat=True)[:JOURNAL_CHUNK_SIZE])
    closed = old.filter(pk__in=ids).update(
        state=State.CLOSED,
        credentials_ciphertext="",
        closed_at=now,
        gmt_modified=now,
    )
    with transaction.atomic():
        job = (
            TelemetryImportJob.objects.select_for_update()
            .filter(
                state=State.CLOSED,
                closed_at__lte=now - timedelta(days=30),
                journal_pruned_at__isnull=True,
            )
            .order_by("pk")
            .first()
        )
        if job is None:
            return bool(closed)
        ids = list(
            job.traces.order_by("pk").values_list("pk", flat=True)[:JOURNAL_CHUNK_SIZE]
        )
        job.traces.filter(pk__in=ids).delete()
        if not job.traces.exists():
            job.journal_pruned_at = now
            job.save(update_fields=["journal_pruned_at", "gmt_modified"])
    return True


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


def _previous_bounds(trace):
    if trace.observed_start_ns is not None and trace.observed_end_ns is not None:
        return (trace.observed_start_ns, trace.observed_end_ns)
    return None


def _retryable_parts(trace, result):
    if result.evidence_gap:
        return set()
    if result.retryable_part_indices:
        return set(result.retryable_part_indices) & {
            part["index"] for part in trace.part_manifest
        }
    retry_ids = set(result.missing_span_ids) | set(result.stale_span_ids)
    return {
        part["index"]
        for part in trace.part_manifest
        if retry_ids.intersection(part["span_ids"])
    }


def _verification_state(result):
    try:
        return from_contract_delivery_state(result.delivery_state, fetched=True)
    except ValueError:
        raise JobFailure("invalid_verification_result") from None


class TelemetryImportWorker:
    def __init__(
        self,
        *,
        registry=None,
        writer=None,
        verifier: TelemetryImportVerifier | None = None,
        stopped=None,
        now=timezone.now,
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

    def run_once(self) -> bool:
        if not settings.AIVISION_TELEMETRY_IMPORT_ENABLED or self.stopped.is_set():
            return False
        cleaned = sweep_retention(self.now())
        job = claim_job(self.now)
        if job is None:
            return cleaned
        self.run_claimed_job(job)
        return True

    @contextmanager
    def _checkpoint(self, job):
        with transaction.atomic():
            now = self.now()
            owned = TelemetryImportJob.objects.filter(
                pk=job.pk, lease_owner=job.lease_owner, lease_expires_at__gt=now
            )
            if not owned.update(
                lease_expires_at=now + LEASE_DURATION, heartbeat_at=now
            ):
                raise LeaseLost
            yield owned.get()

    def _check_running(self, current):
        if current.state != State.RUNNING or self.stopped.is_set():
            raise JobHalted

    def _boundary(self, job):
        with self._checkpoint(job) as current:
            self._check_running(current)
        if job.space.type != 2 and job.creator_id is None:
            raise JobFailure("target_agent_unavailable")
        if error := target_error(job, job.creator):
            raise JobFailure(error)

    def _backoff(self, job, delay, category):
        with self._checkpoint(job) as current:
            self._check_running(current)
            _add_counters(current, {category: 1})
        while delay > 0:
            self._boundary(job)
            pause = min(delay, 1.0)
            self.writer.sleep(pause)
            delay -= pause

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
                    ),
                    rate_limit_rps=job.rate_limit_rps,
                    window_from=job.window_from,
                    window_to=job.window_to,
                    project_id=job.source_project_id,
                )
                for trace in _journal_rows(
                    job.traces.filter(delivery_state__in=RECONCILABLE)
                ):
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
                    if can_split and discovered > STAGE_TRACE_LIMIT:
                        break
                if can_split and discovered > STAGE_TRACE_LIMIT:
                    break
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
                self._write_stage(
                    job,
                    ctx,
                    adapter,
                    mapper,
                    traces.select_related("stage"),
                    trace_summaries,
                )
            with self._checkpoint(job) as current:
                self._check_running(current)
                self._finish_stage(stage)

    def _write_stage(self, job, ctx, adapter, mapper, traces, trace_summaries):
        batch = []
        size = count = 0

        def flush():
            if batch:
                self._send_batch(job, batch)
                for trace, _, _ in batch:
                    self._reconcile(job, ctx, adapter, mapper, trace)

        for trace in _journal_rows(traces):
            trace_data = (
                trace_summaries.get(trace.source_trace_id)
                if trace.source_observation_count is None
                else None
            )
            prepared = self._prepare(
                job, ctx, adapter, mapper, trace, trace_data=trace_data
            )
            if prepared is None:
                continue
            if trace.delivery_state == Delivery.DISCOVERED and self._already_present(
                job, trace, prepared.expectation
            ):
                continue
            if len(prepared.parts) != 1:
                flush()
                batch = []
                size = count = 0
                self._send_pending_parts(job, trace, prepared)
                self._reconcile(job, ctx, adapter, mapper, trace)
                continue
            part = prepared.parts[0]
            if (
                size + len(part.payload) > MAX_BATCH_BYTES
                or count + len(part.span_ids) > MAX_BATCH_SPANS
            ):
                flush()
                batch = []
                size = count = 0
            batch.append((trace, 0, part))
            size += len(part.payload)
            count += len(part.span_ids)
        flush()

    def _send_pending_parts(self, job, trace, prepared):
        for index, part in enumerate(prepared.parts):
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
                for trace, index, _ in entries:
                    trace.part_manifest[index]["state"] = "ready"
                    trace.save(update_fields=["part_manifest", "gmt_modified"])
            self._backoff(job, delay, "write_backoffs")

        try:
            outcome = self.writer.write(
                job,
                job.target_agent,
                payload,
                before_send=admit,
                wait_for_retry=wait_for_retry,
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
                self._save_outcome(
                    trace,
                    Delivery.DELIVERY_UNCERTAIN,
                    "interrupted_dispatch",
                    "part_manifest",
                )

    def _query_verifier(self, job, query, *, cancelling=False):
        for attempt in range(MAX_BACKOFF_RETRIES + 1):
            if cancelling:
                with self._checkpoint(job):
                    pass
                if self.stopped.is_set():
                    return None
            else:
                self._boundary(job)
            try:
                return query()
            except TraceQueryServiceError as exc:
                if exc.code != 3037:
                    raise
                if cancelling or attempt == MAX_BACKOFF_RETRIES:
                    return None
                self._backoff(
                    job,
                    backoff_seconds(attempt, jitter=self.writer.jitter),
                    "readback_backoffs",
                )
        return None

    def _already_present(self, job, trace, expectation):
        result = self._query_verifier(
            job,
            lambda: self.verifier.check_already_present(
                job.space,
                job.target_agent,
                expectation,
                previous_bounds_ns=_previous_bounds(trace),
                check_full_inventory=trace.delivery_state
                == Delivery.DELIVERY_UNCERTAIN,
            ),
        )
        if result is None:
            return False
        if _verification_state(result) == Delivery.ALREADY_PRESENT:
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

    def _readback(self, job, trace, *, cancelling):
        expectation = VerificationExpectation.from_dict(trace.verification_expectation)
        return self._query_verifier(
            job,
            lambda: self.verifier.verify_trace(
                job.space,
                job.target_agent,
                import_job_key_id(job),
                expectation,
                part_span_ids=tuple(
                    tuple(part["span_ids"]) for part in trace.part_manifest
                ),
                previous_bounds_ns=_previous_bounds(trace),
                check_full_inventory=trace.delivery_state
                == Delivery.DELIVERY_UNCERTAIN,
            ),
            cancelling=cancelling,
        )

    def _reconcile(self, job, ctx, adapter, mapper, trace):
        while trace.delivery_state in RECONCILABLE and trace.verification_expectation:
            result = self._readback(job, trace, cancelling=False)
            if result is None:
                return
            retrying, breaker = self._record_verification(job, trace, result)
            if breaker:
                raise JobHalted
            if not retrying:
                return
            if prepared := self._prepare(job, ctx, adapter, mapper, trace):
                self._send_pending_parts(job, trace, prepared)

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
        retrying = breaker = False
        with self._checkpoint(job) as current:
            if not cancelling:
                self._check_running(current)
            counters = current.counters
            mismatches = counters.get("consecutive_verify_mismatches", 0)
            if state == Delivery.VERIFY_MISMATCH:
                mismatches += 1
            else:
                mismatches = 0
            breaker = mismatches >= MISMATCH_LIMIT and not cancelling
            counters["consecutive_verify_mismatches"] = mismatches
            current.save(update_fields=["counters", "gmt_modified"])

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
            if result.observed_start_ns is not None:
                trace.observed_start_ns = result.observed_start_ns
            if result.observed_end_ns is not None:
                trace.observed_end_ns = result.observed_end_ns

            category = result.error_category or result.evidence_gap
            if state in (*RECONCILABLE, Delivery.PENDING_DISPATCH):
                state = trace.delivery_state
                category = category or trace.error_category
            elif state not in SUCCESS:
                category = category or result.delivery_state

            if (
                not cancelling
                and not breaker
                and state in (Delivery.VERIFY_MISMATCH, Delivery.ABSENT_AFTER_WRITE)
                and trace.attempts < MAX_RECEIPT_ATTEMPTS
            ):
                retry_indices = _retryable_parts(trace, result)
                if retry_indices:
                    for part in trace.part_manifest:
                        part["state"] = (
                            "retry" if part["index"] in retry_indices else "observed"
                        )
                    retrying = True
                    trace.attempts += 1
                    state = Delivery.PENDING_DISPATCH
                    _add_counters(current, {"trace_retries": 1})
            self._save_outcome(
                trace,
                state,
                category or "",
                "attempts",
                "observed_start_ns",
                "observed_end_ns",
                "verified_at",
                "part_manifest",
            )
            if breaker:
                current.state = State.PAUSING
                current.last_error_code = "verify_mismatch_circuit_breaker"
                current.save(update_fields=["state", "last_error_code", "gmt_modified"])
        return retrying, breaker

    def _halt(self, job):
        self._recover_pending(job)
        with self._checkpoint(job) as current:
            if current.state == State.PAUSING:
                current.state = State.PAUSED
                current.last_error_message = ""
                self._release_lease(current, "state", "last_error_message")
                return
            if current.state == State.RUNNING or self.stopped.is_set():
                # Leave interrupted work claimable as soon as the service restarts.
                self._release_lease(current)
                return
        for trace in _journal_rows(
            job.traces.filter(
                delivery_state__in=(*RECONCILABLE, Delivery.PENDING_DISPATCH)
            )
        ):
            if self.stopped.is_set():
                break
            if trace.delivery_state == Delivery.PENDING_DISPATCH:
                with self._checkpoint(job):
                    self._save_outcome(
                        trace, Delivery.DELIVERY_UNCERTAIN, "cancelled_partial_dispatch"
                    )
            if not trace.verification_expectation:
                continue
            try:
                result = self._readback(job, trace, cancelling=True)
                if self.stopped.is_set():
                    break
                if result is not None:
                    self._record_verification(job, trace, result, cancelling=True)
            except LeaseLost:
                raise
            except Exception as exc:
                logger.warning(
                    "Telemetry import %s cancellation readback failed (%s)",
                    job.uuid,
                    type(exc).__name__,
                )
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
        with self._checkpoint(job) as current:
            if self.stopped.is_set() and current.state in (
                State.RUNNING,
                State.CANCELLING,
            ):
                self._release_lease(current)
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
                current.finished_at = self.now()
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
            )

    @staticmethod
    def _release_lease(current, *fields):
        current.lease_owner = ""
        current.lease_expires_at = None
        current.save(
            update_fields=[*fields, "lease_owner", "lease_expires_at", "gmt_modified"]
        )
