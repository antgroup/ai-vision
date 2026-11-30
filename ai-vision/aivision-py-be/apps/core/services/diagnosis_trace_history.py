"""Page exact, owned selection receipts before reading execution evidence."""

import re
from datetime import datetime

from django.core import signing
from django.db.models import Q

from apps.core.models import DiagnosisRunTrace
from apps.core.permissions.constants import DIAGNOSIS_READ

from . import diagnosis_quick_run as quick
from .diagnosis_quick_input import QuickRunError


def trace_history(user, space_id, params):
    trace_id = params.get("trace_id", "")
    limit = params.get("limit", "5")
    if (
        not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", trace_id)
        or not re.fullmatch(r"[1-9][0-9]?", limit)
        or int(limit) > 20
    ):
        raise QuickRunError("QUICK_INPUT_INVALID")
    limit = int(limit)
    ctx, agent = quick.authorize(user, space_id, params.get("agent_uuid", ""))
    if DIAGNOSIS_READ not in ctx.permissions:
        raise QuickRunError("QUICK_PERMISSION_DENIED", 403)

    key = DiagnosisRunTrace.key(ctx.space.pk, user.pk, agent.pk, trace_id)
    rows = DiagnosisRunTrace.objects.select_related("receipt").filter(
        scope_trace_key=key,
        receipt__space=ctx.space,
        receipt__user=user,
        receipt__agent=agent,
        receipt__gmt_deleted__isnull=True,
    )
    if "before" in params:
        try:
            timestamp, pk = signing.loads(params["before"], salt=key)
            before = datetime.fromisoformat(timestamp)
        except (signing.BadSignature, ValueError, TypeError):
            raise QuickRunError("QUICK_INPUT_INVALID") from None
        rows = rows.filter(
            Q(submitted_at__lt=before) | Q(submitted_at=before, receipt_id__lt=pk)
        )
    page = list(
        rows.order_by("-submitted_at", "-receipt_id").only(
            "submitted_at",
            "receipt__uuid",
            "receipt__job_uuid",
            "receipt__task_uuid",
            "receipt__dataset_uuid",
            "receipt__canonical_input",
        )[: limit + 1]
    )
    next_cursor = None
    if len(page) > limit:
        page.pop()
        last = page[-1]
        next_cursor = signing.dumps(
            [last.submitted_at.isoformat(), last.receipt_id], salt=key
        )
    receipts = []
    for row in page:
        receipt = row.receipt
        ids = receipt.canonical_input["trace_ids"]
        if trace_id not in ids:
            raise QuickRunError("QUICK_PERMISSION_DENIED", 403)
        receipts.append(
            {
                "receipt_uuid": receipt.uuid,
                "job_uuid": receipt.job_uuid,
                "task_uuid": receipt.task_uuid,
                "dataset_uuid": receipt.dataset_uuid,
                "trace_ids": ids,
            }
        )
    items = []
    if receipts:
        summaries = quick.remote(
            "POST",
            "runs/trace-history",
            json={
                "space_uuid": str(ctx.space.uuid),
                "agent_uuid": str(agent.uuid),
                "trace_id": trace_id,
                "receipts": receipts,
            },
        )
        for row in page:
            result = summaries.get(row.receipt.task_uuid)
            if result is not None:
                items.append(
                    {
                        "task_uuid": row.receipt.task_uuid,
                        "job_uuid": row.receipt.job_uuid,
                        "submitted_at": row.submitted_at,
                        "status": result["status"],
                        "checks": result["checks"],
                    }
                )
    return {"items": items, "next_cursor": next_cursor}
