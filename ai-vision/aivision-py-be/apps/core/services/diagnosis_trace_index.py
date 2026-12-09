"""Recover accepted explicit selections from rolling upgrades in bounded batches."""

from datetime import datetime

from django.db import transaction
from django.utils import timezone

from apps.core.models import DiagnosisQuickRunRequest, DiagnosisRunTrace

from .diagnosis_quick_input import QuickRunError
from .trace_deletion import TraceDeletionError, fence_native_trace_writes, native_trace_writer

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


def repair_batch(pending, remote, *, skip_busy=False):
    """Repair one Agent's receipts. An absent Task in a successful lookup has expired."""
    candidates = list(
        pending.order_by("space_id", "user_id", "agent_id", "pk").values_list(
            "pk", "task_uuid", "space__uuid", "agent__uuid",
        )[:BATCH_SIZE]
    )
    if not candidates:
        return 0, 0
    space_uuid, agent_uuid = candidates[0][2:]
    batch = {
        pk: task_uuid
        for pk, task_uuid, space, agent in candidates
        if (space, agent) == (space_uuid, agent_uuid)
    }
    try:
        with native_trace_writer(space_uuid=space_uuid, agent_uuid=agent_uuid):
            return _repair_admitted(pending, batch, remote)
    except TraceDeletionError as exc:
        if skip_busy and exc.code == "source_busy":
            return 0, 0
        raise QuickRunError("QUICK_UPSTREAM_UNAVAILABLE", exc.status, True) from exc


def _repair_admitted(pending, batch, remote):
    # No database locks across HTTP. Failures leave every receipt eligible for retry.
    schedules = remote(
        "POST", "runs/task-schedules", json={"task_uuids": list(batch.values())}
    )
    if not isinstance(schedules, dict) or not schedules.keys() <= set(batch.values()):
        raise QuickRunError("QUICK_UPSTREAM_UNAVAILABLE", 503, True)
    schedules = {uuid: parse_task_schedule(at) for uuid, at in schedules.items()}
    with transaction.atomic():
        fence_native_trace_writes()
        receipts = list(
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
        index_locked_receipts(receipts, schedules)
    return len(batch), sum(r.task_uuid not in schedules for r in receipts)
