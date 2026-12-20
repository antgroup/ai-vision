"""Read the persisted import journal through the job-scoped reporting contract."""

from collections import Counter

from django.db import OperationalError, transaction
from django.db.models import Count, F, Max, Min
from django.utils import timezone

from aivision_backend.build_info import read_build_info
from apps.core.models import TelemetryImportJob

from .contracts import KnownUsage, SourceNamespace, UsageCoverage
from .report import (
    BatchAuditStats,
    JobReportMetadata,
    TraceJournalRecord,
    build_compact_report,
    ensure_journal_available,
    normalize_persisted_delivery_state,
)

_REPLAY_JOB_PAGE_SIZE = 64
_ANOMALIES = (
    "end_time_missing",
    "end_time_before_start",
    "unresolved_media",
    "span_name_truncated",
    "malformed_trace_row",
    "missing_trace_id",
    "invalid_timestamp",
    "trace_io_placement:single_parentless",
    "trace_io_placement:earliest_parentless",
    "trace_io_placement:earliest_observation",
)


def report_metadata(job):
    build = read_build_info()
    settings = {"rate_limit_rps": job.rate_limit_rps}
    for key in ("api_generation", "scores_api_generation"):
        if key in job.source_config:
            settings[key] = job.source_config[key]

    # Only publish the bounded audit result. Reads must never contact the source.
    scores = job.report_summary.get("left_behind", {}).get("scores_left_behind")
    left_behind = {"window_bounded": True}
    if type(scores) is int and scores >= 0:
        left_behind["scores_left_behind"] = scores
    else:
        left_behind.update(scores_left_behind=None, reason="scores_count_unavailable")
    return JobReportMetadata(
        job_uuid=job.uuid,
        space_uuid=job.space.uuid,
        target_agent_uuid=job.target_agent.uuid,
        source_type=job.source_type,
        source_namespace=SourceNamespace.from_dict(job.source_namespace),
        mapping_version=job.mapping_version,
        id_scheme=job.id_scheme,
        job_state=job.state,
        closed_from=job.report_summary.get("execution_outcome"),
        window_from=job.window_from,
        window_to=job.window_to,
        finished_at=job.finished_at,
        closed_at=job.closed_at,
        journal_pruned_at=job.journal_pruned_at,
        aivision_version=build["product_version"] or build["component_version"] or "",
        job_settings=settings,
        left_behind=left_behind,
        anomalies={key: job.counters[key] for key in _ANOMALIES if key in job.counters},
    )


class DjangoJournalStore:
    """Bind every query to the already authorized job, including streaming pages."""

    def __init__(self, job):
        self.job = job

    def _rows(self, job_uuid):
        if job_uuid != self.job.uuid:
            raise ValueError("Journal job mismatch")
        return self.job.traces.all()

    def count_by_delivery_state(self, job_uuid):
        counts = Counter()
        rows = self._rows(job_uuid).order_by().values("delivery_state")
        for row in rows.annotate(total=Count("pk")):
            state = normalize_persisted_delivery_state(row["delivery_state"])
            counts[state] += row["total"]
        return dict(counts)

    def get_batch_stats(self, job_uuid):
        if job_uuid != self.job.uuid:
            raise ValueError("Journal job mismatch")
        counts = self.job.counters
        # The embedded worker counts these once per request, not per Trace.
        return [
            BatchAuditStats(
                batches_sent=counts.get("write_requests", 0),
                partial_acceptances=counts.get("partial_acceptance_batches", 0),
                rejected_spans=counts.get("rejected_spans", 0),
                timeouts=counts.get("write_timeouts", 0),
                retries=counts.get("trace_retries", 0),
                backoff_events=counts.get("write_backoffs", 0)
                + counts.get("readback_backoffs", 0),
            )
        ]

    def iter_trace_records(
        self,
        job_uuid,
        *,
        after_id=0,
        limit=None,
        delivery_states=None,
        mapped_session_id=None,
    ):
        rows = self._rows(job_uuid).filter(pk__gt=after_id).order_by("pk")
        if delivery_states is not None:
            states = set(delivery_states)
            if "pending" in states:
                states.update(("discovered", "pending_dispatch"))
            rows = rows.filter(delivery_state__in=states)
        if mapped_session_id is not None:
            rows = rows.filter(mapped_session_id=mapped_session_id)

        # Never materialize the digest map or multipart manifest. A full
        # expectation can be 512 KiB per Trace. Only reports need usage.
        usage = {}
        if delivery_states is None:
            usage = {
                "usage": F("verification_expectation__known_usage"),
                "coverage": F("verification_expectation__usage_coverage"),
            }
        records = rows.values(
            "id",
            "source_trace_id",
            "mapped_trace_id",
            "delivery_state",
            "source_completeness",
            "source_observation_count",
            "mapped_session_id",
            "expected_span_count",
            "observed_start_ns",
            "observed_end_ns",
            "verified_at",
            **usage,
        )[:limit]
        return [_journal_record(job_uuid, row) for row in records]


def _journal_record(job_uuid, row):
    state = normalize_persisted_delivery_state(row["delivery_state"])
    usage = row.get("usage")
    coverage = row.get("coverage")
    return TraceJournalRecord(
        id=row["id"],
        job_uuid=job_uuid,
        source_trace_id=row["source_trace_id"],
        mapped_trace_id=row["mapped_trace_id"],
        delivery_state=state,
        source_completeness=row["source_completeness"] or None,
        fetched=row["source_observation_count"] is not None,
        mapped_session_id=row["mapped_session_id"] or None,
        expected_span_count=row["expected_span_count"] or 0,
        observed_start_ns=row["observed_start_ns"],
        observed_end_ns=row["observed_end_ns"],
        verified_at=row["verified_at"],
        known_usage=KnownUsage.from_dict(usage) if usage else None,
        usage_coverage=(
            UsageCoverage.from_dict(coverage)
            if coverage
            else UsageCoverage(unknown_reason="usage_missing")
        ),
    )


def compact_report(job):
    if job.state == TelemetryImportJob.State.CLOSED:
        snapshot = job.report_summary.get("compact_report")
        if snapshot is not None and snapshot.get("job_uuid") == job.uuid:
            return snapshot
    metadata = report_metadata(job)
    ensure_journal_available(metadata, now=timezone.now())
    return build_compact_report(metadata, DjangoJournalStore(job))


def has_execution_evidence(job):
    """Closing an untouched cancellation must not trigger a replay warning."""
    return bool(
        job.heartbeat_at
        or job.counters
        or job.report_summary
        or job.stages.exists()
        or job.traces.exists()
    )


def persist_closed_report(job_id):
    """Freeze the compact report after close, outside the Space transition lock."""
    # Retry a transient read/write failure once. Re-read the job in case the
    # first write committed before its connection failed.
    try:
        _save_snapshot(job_id)
    except OperationalError:
        _save_snapshot(job_id)


_PRE_DISPATCH_ONLY_STATES = frozenset(
    {
        "pending",
        "source_failed",
        "trace_without_observations",
        "span_too_large",
        "verification_limit_exceeded",
        "id_collision",
    }
)


def _is_zero(value):
    return type(value) is int and value == 0


def _nonneg_int(value):
    return type(value) is int and value >= 0


def _no_dispatch(snapshot):
    # A source failure can also follow a send. Require the frozen batch audit
    # and a complete pre-dispatch delivery breakdown before ruling out writes
    # from a legacy job with no journal left.
    counts = snapshot.get("counts")
    audit = snapshot.get("batch_audit")
    delivery = snapshot.get("delivery")
    if not (
        isinstance(counts, dict)
        and isinstance(audit, dict)
        and isinstance(delivery, dict)
    ):
        return False
    if not (
        _is_zero(audit.get("batches_sent"))
        and _is_zero(audit.get("partial_acceptances", 0))
        and _is_zero(audit.get("rejected_spans", 0))
        and _is_zero(audit.get("timeouts", 0))
        and _is_zero(audit.get("retries", 0))
        and _is_zero(counts.get("verified"))
        and _is_zero(counts.get("accepted_unverified"))
        and _is_zero(counts.get("already_present"))
    ):
        return False
    discovered = counts.get("discovered_traces")
    fetched = counts.get("fetched_traces")
    non_success = counts.get("non_success")
    if not (
        _nonneg_int(discovered)
        and _nonneg_int(fetched)
        and _nonneg_int(non_success)
        and fetched <= discovered
    ):
        return False
    total = 0
    for state, count in delivery.items():
        if not _nonneg_int(count):
            return False
        if count and state not in _PRE_DISPATCH_ONLY_STATES:
            return False
        total += count
    pending = delivery.get("pending", 0)
    # `pending` merges `discovered` and `pending_dispatch`; only allow it when
    # every fetched trace is accounted for by an explicit pre-dispatch failure.
    return (
        total == discovered
        and non_success == discovered - pending
        and fetched <= discovered - pending
    )


def _summarize_bounds(job, snapshot):
    """Freeze private extrema while every journal row is still available."""
    # Include frozen expectations even when a send lost its acknowledgement.
    values = job.traces.aggregate(
        rows=Count("pk"),
        expected_start=Min("expected_start_ns"),
        observed_start=Min("observed_start_ns"),
        expected_end=Max("expected_end_ns"),
        observed_end=Max("observed_end_ns"),
    )
    # An older worker may already have deleted the first page. Its remaining
    # rows cannot reconstruct the extrema of the original journal.
    counts = snapshot.get("counts")
    if (
        not isinstance(counts, dict)
        or counts.get("discovered_traces") != values["rows"]
    ):
        if _no_dispatch(snapshot):
            return {"version": 1, "empty": True}
        return {"version": 1, "incomplete": True}
    starts = (values["expected_start"], values["observed_start"])
    ends = (values["expected_end"], values["observed_end"])
    start = min((v for v in starts if v is not None), default=None)
    end = max((v for v in ends if v is not None), default=None)
    if (
        start is None
        and end is None
        and not job.counters.get("write_requests")
        and not counts.get("verified")
    ):
        return {"version": 1, "empty": True}
    if start is None or end is None or not (0 <= start <= end < 2**63):
        return {"version": 1, "incomplete": True}
    return {"version": 1, "start_ns": start, "end_ns": end}


def _valid_bounds(bounds):
    if not isinstance(bounds, dict) or bounds.get("version") != 1:
        return False
    start, end = bounds.get("start_ns"), bounds.get("end_ns")
    return type(start) is int and type(end) is int and 0 <= start <= end < 2**63


def retention_snapshot_ready(job):
    bounds = job.report_summary.get("replay_bounds")
    snapshot = job.report_summary.get("compact_report")
    return (
        isinstance(snapshot, dict)
        and snapshot.get("job_uuid") == job.uuid
        and (
            _valid_bounds(bounds)
            or bounds
            in ({"version": 1, "empty": True}, {"version": 1, "incomplete": True})
        )
    )


def _save_snapshot(job_id):
    closed = TelemetryImportJob.objects.filter(
        pk=job_id,
        state=TelemetryImportJob.State.CLOSED,
        journal_pruned_at__isnull=True,
    )
    job = closed.select_related("space", "target_agent").first()
    if job is None or retention_snapshot_ready(job) or not has_execution_evidence(job):
        return
    # Internal recovery may read an expired journal before the first prune.
    # Public reads still enforce expiry in compact_report().
    snapshot = job.report_summary.get("compact_report")
    if not isinstance(snapshot, dict) or snapshot.get("job_uuid") != job.uuid:
        snapshot = build_compact_report(report_metadata(job), DjangoJournalStore(job))
    bounds = _summarize_bounds(job, snapshot)
    with transaction.atomic():
        current = closed.select_for_update().first()
        if current is not None and not retention_snapshot_ready(current):
            closed.update(
                report_summary={
                    **current.report_summary,
                    "compact_report": snapshot,
                    "replay_bounds": bounds,
                }
            )


class ReplayBoundsUnavailable(Exception):
    """An overlapping historical import lost its evidence before upgrade."""


def _closed_bounds(peer, on_step):
    summary = peer.report_summary
    bounds = summary.get("replay_bounds")
    if bounds is None:
        snapshot = summary.get("compact_report")
        if not snapshot:
            # A missed close callback leaves the journal intact. Untouched
            # cancellations never produce a snapshot or any replay evidence.
            if peer.journal_pruned_at is None or not has_execution_evidence(peer):
                return None
            raise ReplayBoundsUnavailable
        if not isinstance(snapshot, dict) or snapshot.get("job_uuid") != peer.uuid:
            raise ReplayBoundsUnavailable
        if peer.journal_pruned_at is not None:
            if _no_dispatch(snapshot):
                return None
            raise ReplayBoundsUnavailable
        on_step()
        bounds = _summarize_bounds(peer, snapshot)
    if bounds == {"version": 1, "empty": True}:
        return None
    if not _valid_bounds(bounds):
        raise ReplayBoundsUnavailable
    return bounds["start_ns"], bounds["end_ns"]


def replay_inventory_bounds(job, on_step):
    """Collect only the inventory horizon. Detail reads remain Trace-scoped."""
    peers = TelemetryImportJob.objects.filter(
        state=TelemetryImportJob.State.CLOSED,
        space_id=job.space_id,
        target_agent_id=job.target_agent_id,
        source_type=job.source_type,
        source_host=job.source_host,
        source_project_id=job.source_project_id,
    ).only(
        "uuid",
        "source_namespace",
        "report_summary",
        "journal_pruned_at",
        "heartbeat_at",
        "counters",
    )
    after = 0
    inventory = None
    while page := list(
        peers.filter(pk__gt=after).order_by("pk")[:_REPLAY_JOB_PAGE_SIZE]
    ):
        on_step()
        for peer in page:
            if peer.source_namespace != job.source_namespace:
                continue
            bounds = _closed_bounds(peer, on_step)
            if bounds is not None:
                inventory = (
                    bounds
                    if inventory is None
                    else (min(inventory[0], bounds[0]), max(inventory[1], bounds[1]))
                )
        after = page[-1].pk
    return inventory
