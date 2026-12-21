from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.core.models.observation import PilotHttpReceipt


class Command(BaseCommand):
    help = "Resolve a partial Pilot HTTP receipt after verifying the collector record."

    def add_arguments(self, parser):
        parser.add_argument("uid", help="Collector log.record.uid, not the Pilot event.id")
        parser.add_argument("--attempt", type=UUID, required=True, help="UUID from the current unresolved entry")
        parser.add_argument("--result", required=True, choices=("delivered", "missing"))

    def handle(self, *args, **options):
        uid = options["uid"]
        result = options["result"]
        delivered = result == "delivered"
        updated = PilotHttpReceipt.objects.filter(
            uid=uid, attempt=options["attempt"], partial_unknown=True
        ).update(
            attempt=None,
            evidence_pending=delivered,
            partial_unknown=False,
            delivered=delivered,
            lease_until=None if delivered else timezone.now(),
        )
        if not updated:
            raise CommandError("No unresolved Pilot HTTP receipt for this UID and attempt.")
        self.stdout.write(f"Reconciled Pilot HTTP receipt {uid}: {result}")
