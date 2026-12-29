"""Recover accepted explicit selections from rolling upgrades in bounded batches."""

from datetime import datetime

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.core.models import DiagnosisQuickRunRequest, DiagnosisRunTrace

from .diagnosis_quick_input import QuickRunError
from .trace_deletion import (
    TraceDeletionError,
    fence_native_trace_writes,
    native_trace_writer,
    retryable_writer_ids,
    trace_deletion_visibility_required,
    writer_trace_ids,
)

BATCH_SIZE = 100  # AgentLens task-schedules API limit


def parse_task_schedule(value):
    try:
        scheduled_at = datetime.fromisoformat(value)
        if timezone.is_aware(scheduled_at):
            return scheduled_at
    except (ValueError, TypeError):
        pass
    raise QuickRunError("QUICK_UPSTREAM_UNAVAILABLE", 503, True)


def pending_receipts(**scope):
    return DiagnosisQuickRunRequest.objects.filter(
        trace_indexed_at__isnull=True,
        provisioning_step="accepted",
        gmt_deleted__isnull=True,
        **scope,
    )


def pending_pages(pending, *fields):
    """Walk a finite backlog without skipping rows when earlier repairs finish."""
    end = pending.order_by("-pk").values_list("pk", flat=True).first()
    if end is None:
        return
    rows = pending.filter(pk__lte=end).order_by("pk").values_list("pk", *fields)
    next_page = rows
    while True:
        page = list(next_page[:BATCH_SIZE])
        if not page:
            return
        yield page
        last_pk = page[-1][0]
        if len(page) < BATCH_SIZE or last_pk == end:
            return
        next_page = rows.filter(pk__gt=last_pk)


def pending_history_receipts(trace_id, **scope):
    pending = pending_receipts(**scope)
    if not trace_deletion_visibility_required():
        return pending
    # Index membership comes from canonical_input only. Skip proven unrelated
    # selections, retain unknown ones, and bound both memory and the IN clause.
    candidates = []
    for page in pending_pages(pending, "canonical_input"):
        for pk, intent in page:
            ids = intent.get("trace_ids") if isinstance(intent, dict) else None
            selected = writer_trace_ids(ids)
            if not selected or trace_id in selected:
                candidates.append(pk)
                if len(candidates) == BATCH_SIZE:
                    return pending.filter(pk__in=candidates)
    return pending.filter(pk__in=candidates)


def index_locked_receipts(receipts, schedules):
    """Caller holds the receipt locks. Publish complete selections and marker together."""
    ids = [r.pk for r in receipts]
    DiagnosisRunTrace.objects.filter(receipt_id__in=ids).delete()
    DiagnosisRunTrace.objects.bulk_create(
        [
            DiagnosisRunTrace(
                receipt_id=r.pk,
                scope_trace_key=DiagnosisRunTrace.key(
                    r.space_id, r.user_id, r.agent_id, trace
                ),
                submitted_at=r.gmt_create,
                scheduled_at=schedules[r.task_uuid],
            )
            for r in receipts
            if r.task_uuid in schedules
            for trace in r.canonical_input["trace_ids"]
        ],
        batch_size=250,
    )
    DiagnosisQuickRunRequest.objects.filter(pk__in=ids).update(
        trace_indexed_at=timezone.now()
    )


def receipt_writer_trace_ids(intent, selected, comparison, selection):
    """Only a matching, frozen, explicit selection can narrow a task writer."""
    if (
        not isinstance(intent, dict)
        or intent.get("trace_ids") != selected
        or not isinstance(selection, dict)
        or selection.get("mode") != "explicit"
        or selection.get("trace_ids") != selected
    ):
        return None
    before = intent.get("before_task_uuid")
    if not before and comparison is None:
        return writer_trace_ids(selected)
    if (
        not before
        or not isinstance(comparison, dict)
        or comparison.get("before_task_uuid") != before
    ):
        return None
    return writer_trace_ids(selected, comparison.get("before_trace_ids"))


def repair_batch(pending, remote, *, skip_busy=False):
    """Repair one Agent's receipts. An absent Task in a successful lookup has expired."""
    fields = ()
    if trace_deletion_visibility_required():
        # Avoid loading arbitrary job snapshots or dataset bodies.
        fields = (
            "canonical_input",
            "resolved_plan__trace_ids",
            "resolved_plan__comparison",
            "resolved_plan__dataset_spec__trace_selection",
        )
    candidates = list(
        pending.order_by("space_id", "user_id", "agent_id", "pk").values_list(
            "pk",
            "task_uuid",
            "space__uuid",
            "agent__uuid",
            *fields,
        )[:BATCH_SIZE]
    )
    if not candidates:
        return 0, 0
    space_uuid, agent_uuid = candidates[0][2:4]
    batch, scopes = {}, {}
    for pk, task_uuid, space, agent, *selection in candidates:
        if (space, agent) == (space_uuid, agent_uuid):
            batch[pk] = task_uuid
            scopes[pk] = receipt_writer_trace_ids(*selection) if fields else None

    def repair(tasks):
        ids = writer_trace_ids(*(scopes[pk] for pk in tasks))
        with native_trace_writer(
            space_uuid=space_uuid,
            agent_uuid=agent_uuid,
            trace_ids=ids,
        ) as admitted:
            return _repair_admitted(
                pending, tasks, remote, scopes if admitted else None
            )

    try:
        try:
            return repair(batch)
        except TraceDeletionError as exc:
            if exc.code != "source_busy" or len(batch) == 1 or not any(scopes.values()):
                raise
            available = retryable_writer_ids(
                space_uuid=space_uuid,
                agent_uuid=agent_uuid,
                trace_ids={tid for ids in scopes.values() if ids for tid in ids},
            )
            # Keep each receipt atomic, and retry the disjoint receipts once.
            ready = {
                pk: task
                for pk, task in batch.items()
                if scopes[pk] and available.issuperset(scopes[pk])
            }
            if not ready or ready == batch:
                raise
            return repair(ready)
    except TraceDeletionError as exc:
        if skip_busy and exc.code == "source_busy":
            return 0, 0
        raise QuickRunError("QUICK_UPSTREAM_UNAVAILABLE", exc.status, True) from exc


def _repair_admitted(pending, batch, remote, scopes):
    # No database locks across HTTP. Failures leave every receipt eligible for retry.
    schedules = remote(
        "POST", "runs/task-schedules", json={"task_uuids": list(batch.values())}
    )
    if not isinstance(schedules, dict) or not schedules.keys() <= set(batch.values()):
        raise QuickRunError("QUICK_UPSTREAM_UNAVAILABLE", 503, True)
    schedules = {uuid: parse_task_schedule(at) for uuid, at in schedules.items()}
    with transaction.atomic():
        fence_native_trace_writes()
        locked = (
            pending.filter(pk__in=batch)
            .order_by("pk")
            .select_for_update()
            .only(
                "pk",
                "task_uuid",
                "gmt_create",
                "canonical_input",
                "space_id",
                "user_id",
                "agent_id",
            )
        )
        if scopes:
            locked = locked.annotate(
                selected=F("resolved_plan__trace_ids"),
                comparison=F("resolved_plan__comparison"),
                selection=F("resolved_plan__dataset_spec__trace_selection"),
            )
        receipts = list(locked)
        if scopes:
            for r in receipts:
                if (
                    r.task_uuid != batch[r.pk]
                    or receipt_writer_trace_ids(
                        r.canonical_input, r.selected, r.comparison, r.selection
                    )
                    != scopes[r.pk]
                ):
                    raise TraceDeletionError("deletion_unavailable")
        index_locked_receipts(receipts, schedules)
    return len(batch), sum(r.task_uuid not in schedules for r in receipts)
