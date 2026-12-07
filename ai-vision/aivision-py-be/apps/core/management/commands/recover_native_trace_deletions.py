"""Recover durable native Trace deletions independently of projection work."""

import json
import signal
import threading
from contextlib import suppress
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import Error, close_old_connections

from apps.core.models import TraceDeletionCommand
from apps.core.services.trace_deletion import (
    TraceDeletionError,
    drive_native_trace_deletion,
    recover_native_trace_deletions,
)


class Command(BaseCommand):
    help = "Recover native Trace deletions and writer admissions."

    def add_arguments(self, parser):
        modes = parser.add_mutually_exclusive_group()
        modes.add_argument(
            "--once", action="store_true", help="Run one bounded recovery sweep."
        )
        modes.add_argument(
            "--request-id", help="Recover the exact durable deletion by X-Request-ID."
        )
        parser.add_argument(
            "--limit", type=int, default=2, help="Records per recovery sweep (1–8)."
        )
        parser.add_argument(
            "--interval", type=float, default=2.0, help="Seconds between sweeps."
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        interval = options["interval"]
        if not 1 <= limit <= 8 or not 0.1 <= interval <= 3600:
            raise CommandError("Invalid recovery limit or interval")
        request_id = options["request_id"]
        if request_id is not None or options["once"]:
            try:
                if request_id is not None:
                    self._recover_request(request_id)
                else:
                    recover_native_trace_deletions(limit=limit)
            except Error:
                raise CommandError(
                    "Native Trace deletion recovery unavailable"
                ) from None
            finally:
                # Preserve the recovery result even if the broken connection cannot close.
                with suppress(Error):
                    close_old_connections()
            return

        stopped = threading.Event()
        previous = {}
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGTERM, signal.SIGINT):
                previous[signum] = signal.signal(signum, lambda *_: stopped.set())
        try:
            while not stopped.is_set():
                try:
                    close_old_connections()
                    recover_native_trace_deletions(limit=limit, respect_backoff=True)
                except Error as exc:
                    self.stderr.write(
                        "Native Trace deletion recovery will retry: "
                        + type(exc).__name__
                    )
                stopped.wait(interval)
        finally:
            try:
                with suppress(Error):
                    close_old_connections()
            finally:
                for signum, handler in previous.items():
                    signal.signal(signum, handler)

    def _recover_request(self, value):
        try:
            request_id = UUID(value)
        except (ValueError, TypeError, AttributeError):
            raise CommandError("Invalid native Trace deletion request ID") from None
        try:
            command = TraceDeletionCommand.objects.only("phase").get(
                request_id=request_id
            )
        except TraceDeletionCommand.DoesNotExist:
            raise CommandError("Native Trace deletion request not found") from None
        try:
            result = drive_native_trace_deletion(command.pk)
        except TraceDeletionError as exc:
            command.refresh_from_db(fields=["phase"])
            raise CommandError(
                f"Native Trace deletion request {request_id.hex} remains {command.phase} ({exc.code})"
            ) from None
        self.stdout.write(
            json.dumps({"request_id": request_id.hex, "phase": result.phase})
        )
