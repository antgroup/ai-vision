"""Eagerly warm the same resumable index used by ordinary history reads."""

from django.core.management.base import BaseCommand

from apps.core.services import diagnosis_quick_run as quick
from apps.core.services.diagnosis_trace_index import pending_receipts, repair_batch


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
            while True:
                count, expired = repair_batch(scoped, quick.remote, skip_busy=True)
                if not count:
                    if scoped.exists():
                        skipped += 1
                    break
                checked += count
                missing += expired
        self.stdout.write(f"Checked {checked} accepted runs. Missing Tasks: {missing}.")
        if skipped:
            self.stdout.write(f"Skipped busy Agents: {skipped}.")
