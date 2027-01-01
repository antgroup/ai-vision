"""Persistent, owner-scoped topic reports and incremental classification."""

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from functools import wraps
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import DatabaseError, transaction
from django.utils import timezone

from apps.core.models import Insight, InsightTrace
from apps.core.permissions.constants import (
    MODEL_CONNECTION_READ,
    TELEMETRY_TRACE_READ_SENSITIVE,
)

from .diagnosis_authorization import authorize_diagnosis_agent
from .insight_analysis import (
    EXCERPT_LENGTH,
    MODEL_BATCH_SIZE,
    UNMATCHED,
    InsightAnalysisError,
    analyze_traces,
    assess_tasks,
)
from .insight_cohort import (
    assessment_batches,
    audit,
    contrasts,
    order_related,
)
from .insight_cohort import (
    batches as _batches,
)
from .insight_cohort import (
    link_comparisons as _link_comparisons,
)
from .insight_decisions import (
    assessor_revision,
    decision_key,
    load_decisions,
    lock_decision_scope,
    verify_decisions,
)
from .insight_execution import (
    ExecutionStopped,
    ExecutionTrace,
    interrupt_running,
    observe,
)
from .insight_practices import consolidate
from .insight_source import InsightSourceError, sample_traces
from .trace_deletion import (
    TraceDeletionError,
    fence_native_trace_writes,
    native_trace_writer,
)

State = Insight.State
DAY_MS = 86_400_000
# Leave time for the collector to finish recent traces. This is sampling by
# start time, not a guarantee that every late-arriving span will be observed.
INGEST_LAG_MS = 120_000


class InsightError(Exception):
    def __init__(self, key, status=400):
        self.key = key
        self.status = status
        super().__init__(key)


def calendar_window(period, days, time_zone):
    """Use two local midnights, including when the UTC offset changes."""
    if not isinstance(time_zone, str) or not 1 <= len(time_zone) <= 64:
        raise InsightError("invalid_config")
    try:
        zone = ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise InsightError("invalid_config") from None
    today = timezone.now().astimezone(zone).date()
    if period == Insight.Period.YESTERDAY and days == 1:
        end = today
    elif period == Insight.Period.PREVIOUS_WEEK and days == 7:
        end = today - timedelta(days=today.weekday())
    else:
        raise InsightError("invalid_config")
    start = end - timedelta(days=days)
    return {
        "window_start_ms": int(
            datetime.combine(start, time.min, zone).timestamp() * 1000
        ),
        "window_end_ms": int(datetime.combine(end, time.min, zone).timestamp() * 1000),
    }


def authorize(user, space_id, agent_uuid):
    # Same Agent ownership and paid model execution boundary as a quick run.
    ctx, agent = authorize_diagnosis_agent(
        user, space_id, agent_uuid, error_type=InsightError, prefix="INSIGHT"
    )
    if not {TELEMETRY_TRACE_READ_SENSITIVE, MODEL_CONNECTION_READ} <= ctx.permissions:
        raise InsightError("INSIGHT_PERMISSION_DENIED", 403)
    return ctx, agent


def change_state(insight, action):
    """The caller locks the row. Invalidating the claim fences late results."""
    if (
        action == "pause"
        and insight.interval_minutes
        and insight.state in (State.QUEUED, State.RUNNING, State.ACTIVE)
    ):
        interrupt_running(insight)
        insight.state = State.PAUSED
        insight.due_at = None
    elif (action, insight.state) in {
        ("resume", State.PAUSED),
        ("retry", State.FAILED),
        ("update", State.ACTIVE),
    }:
        insight.state = State.QUEUED
        insight.due_at = timezone.now()
    else:
        raise InsightError("invalid_transition", 409)
    insight.claim = None
    insight.error = ""
    insight.save(update_fields=["state", "due_at", "claim", "error", "gmt_modified"])


def _build_evidence(job, samples, keys, decisions, labels):
    """Attach target labels by Trace ID while retaining every non-target."""
    rows = []
    for sample in samples:
        trace_id = sample["trace_id"]
        key = keys.get(trace_id)
        decision = decisions[key] if key else {}
        category, subcategory = labels.get(trace_id, ("", ""))
        row = InsightTrace(
            insight=job,
            trace_id=sample["trace_id"],
            start_ms=sample["start_ms"],
            end_ms=sample["end_ms"],
            duration_ms=sample["duration_ms"],
            is_error=sample["is_error"],
            total_tokens=sample["total_tokens"],
            truncated=sample["truncated"]
            or any(len(sample[key]) > EXCERPT_LENGTH for key in ("input", "output")),
            outcome=decision.get("outcome", ""),
            reason=decision.get("reason", ""),
            decision_key=key,
            category=category,
            subcategory=subcategory,
        )
        rows.append(row)
    return rows


def _samples(job, ctx, agent, start, end):
    rows, matched = sample_traces(
        space=ctx.space,
        user=ctx.user,
        agent=agent,
        start_ms=start,
        end_ms=end,
        limit=job.sample_size,
        errors_only=job.errors_only,
    )
    seen = set(
        job.traces.filter(trace_id__in=[s["trace_id"] for s in rows]).values_list(
            "trace_id", flat=True
        )
    )
    samples = []
    for row in rows:
        if row["trace_id"] in seen or not (
            row["input"].strip() or row["output"].strip()
        ):
            continue
        seen.add(row["trace_id"])
        samples.append(row)

    return samples, matched, len(rows)


@dataclass(repr=False)
class AnalysisWindow:
    """Private working set for one claim. Publish only after the graph returns."""

    job: Insight
    start: int
    end: int
    trace: ExecutionTrace | None
    samples: list = field(default_factory=list)
    batches: list = field(default_factory=list)
    evidence: list = field(default_factory=list)

    revision: str = ""
    keys: dict = field(default_factory=dict)
    decisions: dict = field(default_factory=dict)
    unpublished: dict = field(default_factory=dict)
    missing: list = field(default_factory=list)
    unresolved: list = field(default_factory=list)
    rechecking: bool = False
    targets: list = field(default_factory=list)
    labels: dict = field(default_factory=dict)
    incremental: bool = False

    def renew(self, *, checkpoint=False):
        # Fence every additional model call and tool read, including comparisons.
        job = self.job
        with transaction.atomic():
            fence_native_trace_writes(ttl=timedelta(minutes=4))
            updates = {"due_at": timezone.now() + timedelta(minutes=5)}
            if checkpoint and self.unpublished:
                # All judgments passed validation. Commit them once, under the
                # current lease and deletion fence, before paid topic work.
                updates["pending_decisions"] = self.unpublished
            if not Insight.objects.filter(pk=job.pk, claim=job.claim).update(**updates):
                raise ExecutionStopped()
            return authorize(job.user, job.space.uuid, job.agent.uuid)

    def sample(self):
        job, trace = self.job, self.trace
        ctx, agent = self.renew()
        with observe(
            trace, "sample", {"insight.from_ms": self.start, "insight.to_ms": self.end}
        ) as attrs:
            self.samples, matched, sampled = _samples(
                job, ctx, agent, self.start, self.end
            )
            if trace:
                trace.run.matched, trace.run.sampled = matched, sampled
                attrs.update(
                    {
                        "insight.matched": matched,
                        "insight.sampled": sampled,
                        "insight.sample_count": len(self.samples),
                    }
                )
        job.through_ms = self.end
        job.matched += matched
        job.sampled += sampled

    def reuse(self):
        with observe(self.trace, "reuse", {}) as attrs:
            self.revision = assessor_revision(self.job)
            self.keys = {
                s["trace_id"]: decision_key(self.job, s, revision=self.revision)
                for s in self.samples
            }
            self.decisions = load_decisions(self.job, self.keys.values())
            # Re-read the source on every attempt. Only this job can resume
            # its exact snapshots, and another publication takes precedence.
            pending = self.job.pending_decisions or {}
            self.unpublished = {
                key: pending[key]
                for key in self.keys.values()
                if key in pending and key not in self.decisions
            }
            self.decisions.update(self.unpublished)
            self.missing = assessment_batches(
                [
                    s
                    for s in self.samples
                    if self.keys[s["trace_id"]] not in self.decisions
                ]
            )
            attrs["insight.reused_count"] = len(self.decisions)

    def assess(self, index):
        self.renew()
        batch = self.missing[index]
        with observe(
            self.trace, "assess", {"insight.sample_count": len(batch)}
        ) as attrs:
            if self.rechecking:
                attrs["insight.recheck"] = True
            judgments = assess_tasks(
                space_id=self.job.space.uuid,
                model_connection_uuid=self.job.connection_for("assess"),
                samples=batch,
                execution_trace=self.trace,
                defer_invalid=not self.rechecking
                and len(self.samples) > MODEL_BATCH_SIZE,
            )
            # A connection can be edited in place while an assessment runs.
            # Do not checkpoint or publish results under a stale configuration.
            if assessor_revision(self.job) != self.revision:
                raise InsightAnalysisError("model_unavailable")
            for sample, result in zip(batch, judgments, strict=True):
                if result is None:
                    self.unresolved.append(sample)
                else:
                    key = self.keys[sample["trace_id"]]
                    self.decisions[key] = self.unpublished[key] = result
            if len(self.unresolved) > MODEL_BATCH_SIZE:
                raise InsightAnalysisError()
            if self.unresolved and index + 1 == len(self.missing):
                # A full batch of known non-targets guarantees one unused topic
                # request even if all unresolved rows later become targets.
                excluded = sum(
                    d["outcome"] != self.target_outcome for d in self.decisions.values()
                )
                if excluded < MODEL_BATCH_SIZE:
                    raise InsightAnalysisError()
                # The graph schedules this as a regular assess step, renewing
                # authorization and the lease. No new prompt or fallback model.
                self.missing.append(self.unresolved)
                self.unresolved = []
                self.rechecking = True

    @property
    def target_outcome(self):
        return (
            "problem" if self.job.direction == Insight.Direction.NEGATIVE else "success"
        )

    def focus(self):
        with observe(self.trace, "focus", {}) as attrs:
            outcome = self.target_outcome
            for sample in self.samples:
                decision = self.decisions[self.keys[sample["trace_id"]]]
                if decision["outcome"] == outcome:
                    self.targets.append({**sample, "observation": decision["reason"]})
            attrs["insight.target_count"] = len(self.targets)
            # Do not carry a previous window's summary into a zero-target report.
            self.job.summary = ""

    def stratify(self):
        with observe(self.trace, "stratify", {}) as attrs:
            # Only a taxonomy published by an earlier window may grow.
            self.incremental = bool(
                self.job.interval_minutes
                and self.job.categories
                and self.job.direction != Insight.Direction.USAGE
            )
            self.batches = list(
                _batches(
                    (
                        self.samples
                        if self.job.direction == Insight.Direction.USAGE
                        else self.targets
                    ),
                    discover=not self.job.categories,
                    compact=self.job.direction != Insight.Direction.USAGE,
                    balance=self.job.direction == Insight.Direction.POSITIVE,
                )
            )
            if self.job.direction != Insight.Direction.USAGE:
                start = 0 if self.job.categories else 1
                self.batches[start:] = [
                    order_related(batch) for batch in self.batches[start:]
                ]
            attrs["insight.batch_count"] = len(self.batches)
            attrs["insight.contrast_count"] = sum(1 for _ in contrasts(self.samples))

    def process(self, index):
        job, trace = self.job, self.trace
        batch = self.batches[index]
        self.renew(checkpoint=index == 0 and bool(self.missing))
        phase = "classify" if job.categories else "discover"
        with observe(trace, phase, {"insight.sample_count": len(batch)}):
            result = analyze_traces(
                space_id=job.space.uuid,
                model_connection_uuid=job.connection_for(phase),
                question=job.question,
                direction=job.direction,
                samples=batch,
                categories=job.categories or None,
                continuous=self.incremental
                or bool(job.interval_minutes and not job.categories),
                execution_trace=trace,
            )
            for topic in result["categories"]:
                for group in topic["subcategories"]:
                    for i in group["indices"]:
                        self.labels[batch[i]["trace_id"]] = (
                            topic["name"],
                            group["name"],
                        )
            if not job.categories or self.incremental:
                # Membership only belongs to this batch. Never persist its indices
                # or mutate the validated model result when freezing the taxonomy.
                job.categories = [
                    {
                        **topic,
                        "subcategories": [
                            {k: v for k, v in group.items() if k != "indices"}
                            for group in topic["subcategories"]
                        ],
                    }
                    for topic in result["categories"]
                    if topic["name"] != UNMATCHED
                ]
            job.summary = (
                result["summary"] if len(self.samples) <= MODEL_BATCH_SIZE else ""
            )

    def aggregate(self):
        job = self.job
        with observe(self.trace, "aggregate", {}) as attrs:
            attrs["insight.merged_count"] = consolidate(self)
            self.evidence = _build_evidence(
                job, self.samples, self.keys, self.decisions, self.labels
            )
            attrs.update(
                audit(self.samples, self.evidence, job.direction, job.categories)
            )
            if self.trace:
                self.trace.run.analyzed = len(self.evidence)
            job.analyzed += len(self.evidence)
            job.summary_at = timezone.now()

    def pair(self):
        _link_comparisons(self.samples, self.evidence)


def _execute(job, trace):
    # Keep the graph runtime out of API and idle queue startup.
    from .insight_agent import run_agent

    authorize(job.user, job.space.uuid, job.agent.uuid)
    first = job.through_ms is None
    if job.period != Insight.Period.ROLLING:
        start, end = job.window_start_ms, job.window_end_ms
    else:
        end = (
            job.pending_end_ms
            if job.interval_minutes
            else int(job.gmt_create.timestamp() * 1000)
        )
        start = end - job.days * DAY_MS if first else job.through_ms
    with native_trace_writer(space_uuid=job.space.uuid, agent_uuid=job.agent.uuid):
        window = AnalysisWindow(job, start, end, trace)
        if start < end:
            run_agent(window)
        _publish(window, job.claim)


def atomic_insight_snapshot(operation):
    """Retry one aborted OceanBase transaction with a fresh snapshot."""

    @wraps(operation)
    def run(*args, **kwargs):
        for attempt in range(2):
            try:
                with transaction.atomic():
                    return operation(*args, **kwargs)
            except DatabaseError as exc:
                # A REPEATABLE READ waiter can get a serialization failure
                # instead of the latest row when the lock holder commits.
                if attempt or exc.args[:1] != (6235,):
                    raise

    return run


@atomic_insight_snapshot
def _publish(window, claim):
    # Keep the original lease across retries, even if an aborted save cleared
    # the in-memory job's claim. Never rerun the graph or a model call here.
    job, evidence, trace = window.job, window.evidence, window.trace
    fence_native_trace_writes()
    lock_decision_scope(job, evidence)
    if not Insight.objects.select_for_update().filter(pk=job.pk, claim=claim).first():
        raise ExecutionStopped()
    authorize(job.user, job.space.uuid, job.agent.uuid)
    with observe(trace, "publish", {"insight.analyzed": len(evidence)}):
        verify_decisions(job, evidence)
        InsightTrace.objects.bulk_create(evidence)
        job.claim = None
        job.pending_end_ms = None
        job.pending_decisions = None
        job.state = State.COMPLETE
        job.due_at = None
        if job.interval_minutes:
            job.state = State.ACTIVE
            job.due_at = timezone.now() + timedelta(minutes=job.interval_minutes)
        job.save(
            update_fields=[
                "state",
                "claim",
                "due_at",
                "through_ms",
                "pending_end_ms",
                "pending_decisions",
                "matched",
                "sampled",
                "analyzed",
                "categories",
                "summary",
                "summary_at",
                "investigation",
                "gmt_modified",
            ]
        )
    if trace:
        trace.finish()


def run_next():
    """Claim one due job without holding a database lock across network I/O."""
    now = timezone.now()
    due = Insight.objects.filter(due_at__lte=now)
    job_id = due.order_by("due_at", "id").values_list("id", flat=True).first()
    if job_id is None:
        return False
    claim = uuid4()
    with transaction.atomic():
        if not due.filter(pk=job_id).update(
            state=State.RUNNING,
            claim=claim,
            due_at=now + timedelta(minutes=5),
            gmt_modified=now,
        ):
            return False
        owned = Insight.objects.filter(pk=job_id, claim=claim)
        job = owned.select_related("user", "space", "agent").first()
        if not job:
            return True
        # Freeze the window in the claim transaction, before the first read.
        # A retry or a worker taking over an expired lease must not move it.
        if job.interval_minutes and job.pending_end_ms is None:
            job.pending_end_ms = int(now.timestamp() * 1000) - INGEST_LAG_MS
            job.save(update_fields=["pending_end_ms"])
        trace = None
        if job.record_execution:
            # The claim holds the job lock until its run exists. Close any
            # abandoned run before starting the replacement.
            interrupt_running(job)
            trace = ExecutionTrace(job)
    try:
        _execute(job, trace)
        return True
    except ExecutionStopped:
        return True
    except (InsightAnalysisError, InsightSourceError) as exc:
        error = exc.key
    except InsightError:
        error = "permission_denied"
    except TraceDeletionError:
        error = "source_unavailable"
    except Exception:
        # Do not let unexpected provider data or a poison job cause repeated
        # paid calls. Surface a safe failure and require an explicit retry.
        error = "analysis_failed"
    with transaction.atomic():
        updated = owned.update(
            state=State.FAILED,
            error=error,
            due_at=None,
            claim=None,
            gmt_modified=timezone.now(),
        )
        if updated and trace:
            trace.finish(error)
    return True
