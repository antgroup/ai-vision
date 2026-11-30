"""Populate trace history ordering keys from retained AgentLens Tasks."""

from django.core.management.base import BaseCommand
from django.db.models import Case, DateTimeField, Exists, OuterRef, Value, When

from apps.core.models import DiagnosisQuickRunRequest, DiagnosisRunTrace
from apps.core.services import diagnosis_quick_run as quick


class Command(BaseCommand):
    help = (
        "Fill missing schedules for accepted explicit diagnosis runs in batches of 100."
    )

    def handle(self, **options):
        memberships = DiagnosisRunTrace.objects.filter(scheduled_at__isnull=True)
        pending = DiagnosisQuickRunRequest.objects.filter(
            Exists(memberships.filter(receipt_id=OuterRef("pk"))),
            provisioning_step="accepted",
            gmt_deleted__isnull=True,
        )
        last = filled = missing = 0
        while batch := list(
            pending.filter(pk__gt=last)
            .order_by("pk")
            .values_list("pk", "task_uuid")[:100]
        ):
            schedules = quick.remote(
                "POST",
                "runs/task-schedules",
                json={"task_uuids": [uuid for _, uuid in batch]},
            )
            updates = {
                pk: quick.parse_task_schedule(schedules[uuid])
                for pk, uuid in batch
                if uuid in schedules
            }
            if updates:
                memberships.filter(receipt_id__in=updates).update(
                    scheduled_at=Case(
                        *(
                            When(receipt_id=pk, then=Value(at))
                            for pk, at in updates.items()
                        ),
                        output_field=DateTimeField(),
                    )
                )
            filled += len(updates)
            missing += len(batch) - len(updates)
            last = batch[-1][0]
        self.stdout.write(f"Indexed {filled} accepted runs. Missing Tasks: {missing}.")
