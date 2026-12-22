from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from apps.core.models.observation import PilotHttpReceipt


class Command(BaseCommand):
    help = "Resolve an unknown or expired Pilot HTTP attempt after verifying the collector record."

    def add_arguments(self, parser):
        parser.add_argument("uid", help="Collector log.record.uid, not the Pilot event.id")
        parser.add_argument("--attempt", type=UUID, required=True, help="UUID from the current unresolved entry")
        parser.add_argument("--result", required=True, choices=("delivered", "missing"))

    def handle(self, *args, **options):
        uid = options["uid"]
        result = options["result"]
        delivered = result == "delivered"
        now = timezone.now()
        updated = PilotHttpReceipt.objects.filter(
            Q(partial_unknown=True, lease_until__isnull=True) | Q(lease_until__lte=now),
            uid=uid, attempt=options["attempt"], delivered=False, permanently_rejected=False,
            evidence_pending=False,
        ).update(
            attempt=None,
            evidence_pending=delivered,
            partial_unknown=False,
            delivered=delivered,
            lease_until=None if delivered else now,
        )
        if not updated:
            raise CommandError("No unresolved Pilot HTTP receipt for this UID and attempt.")
        self.stdout.write(f"Reconciled Pilot HTTP receipt {uid}: {result}")
