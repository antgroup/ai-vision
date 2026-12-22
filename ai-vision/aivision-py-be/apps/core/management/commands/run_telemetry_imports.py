"""Run the bounded telemetry import worker independently of the API."""

import math
import signal
import threading
import time
from contextlib import suppress

from django.core.management.base import BaseCommand, CommandError
from django.db import Error, close_old_connections

from apps.core.telemetry_import.worker import (
    TelemetryImportWorker,
    worker_topology_supported,
)


class Command(BaseCommand):
    help = "Process queued telemetry history imports and sweep expired journals."

    def add_arguments(self, parser):
        parser.add_argument(
            "--once", action="store_true", help="Run one job and cleanup sweep."
        )
        parser.add_argument("--idle-exit", type=float, default=300)
        parser.add_argument("--poll-interval", type=float, default=1.0)

    def handle(self, *args, **options):
        idle_exit = options["idle_exit"]
        interval = options["poll_interval"]
        if not (
            math.isfinite(idle_exit)
            and idle_exit >= 0
            and math.isfinite(interval)
            and interval > 0
        ):
            raise CommandError("Invalid telemetry import idle exit or poll interval")
        if not worker_topology_supported():
            return

        stopped = threading.Event()
        previous = {}
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGTERM, signal.SIGINT):
                previous[signum] = signal.signal(signum, lambda *_: stopped.set())
        try:
            worker = TelemetryImportWorker(stopped=stopped)
            idle_since = time.monotonic()
            while not stopped.is_set() and worker_topology_supported():
                try:
                    close_old_connections()
                    worked = worker.run_once()
                except Error as exc:
                    if options["once"]:
                        raise CommandError(
                            "Telemetry import worker database unavailable"
                        ) from None
                    self.stderr.write(
                        f"Telemetry import worker database unavailable ({type(exc).__name__})"
                    )
                    worked = False
                if options["once"]:
                    break
                if worked:
                    idle_since = time.monotonic()
                    continue
                remaining = idle_exit - (time.monotonic() - idle_since)
                if remaining <= 0:
                    break
                stopped.wait(min(interval, remaining))
        finally:
            try:
                with suppress(Error):
                    close_old_connections()
            finally:
                for signum, handler in previous.items():
                    signal.signal(signum, handler)
