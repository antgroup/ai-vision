"""Eagerly warm the same resumable index used by ordinary history reads."""

from django.core.management.base import BaseCommand

from apps.core.services import diagnosis_quick_run as quick
from apps.core.services.diagnosis_trace_index import (
    pending_pages,
    pending_receipts,
    repair_batch,
)


class Command(BaseCommand):
    help = "Recover accepted diagnosis trace memberships and Task schedules in batches of 100."

    def handle(self, **options):
        pending = pending_receipts()
        scopes = pending.order_by("space_id", "agent_id").values_list(
            "space_id", "agent_id"
        ).distinct()
        checked = missing = skipped = 0
        for space_id, agent_id in scopes:
            scoped = pending.filter(space_id=space_id, agent_id=agent_id)
            busy = False
            # Advance past blocked pages. Only the blocked receipts stay
            # pending for a later invocation, even when a full page is busy.
            for page in pending_pages(scoped):
                batch = scoped.filter(pk__in=[pk for (pk,) in page])
                count, expired = repair_batch(batch, quick.remote, skip_busy=True)
                if count < len(page) and batch.exists():
                    busy = True
                checked += count
                missing += expired
            if busy:
                skipped += 1
        self.stdout.write(f"Checked {checked} accepted runs. Missing Tasks: {missing}.")
        if skipped:
            self.stdout.write(f"Skipped busy Agents: {skipped}.")
