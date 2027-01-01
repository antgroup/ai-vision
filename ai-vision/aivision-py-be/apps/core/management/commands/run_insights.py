"""Process queued and recurring Insights outside API request threads."""

import signal
import threading
from contextlib import suppress

from django.core.management.base import BaseCommand, CommandError
from django.db import Error, close_old_connections

from apps.core.services.insights import run_next

POLL_SECONDS = 5
MAX_BACKOFF_SECONDS = 60


class Command(BaseCommand):
    help = "Run due Insights, waiting for new work when the queue is empty."

    def add_arguments(self, parser):
        parser.add_argument(
            "--once", action="store_true", help="Process at most one due Insight."
        )

    def handle(self, *args, **options):
        stopped = threading.Event()
        previous = {}
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGTERM, signal.SIGINT):
                previous[signum] = signal.signal(signum, lambda *_: stopped.set())
        backoff = POLL_SECONDS
        try:
            while not stopped.is_set():
                try:
                    close_old_connections()
                    processed = run_next()
                except Exception:
                    # Database and model errors can contain questions, Trace text
                    # or credentials. Keep both stderr and --once failures safe.
                    if options["once"]:
                        raise CommandError("Insight worker unavailable") from None
                    self.stderr.write("Insight worker unavailable, retrying.")
                    stopped.wait(backoff)
                    backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
                    continue
                if options["once"]:
                    return
                backoff = POLL_SECONDS
                if not processed:
                    stopped.wait(POLL_SECONDS)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
            with suppress(Error):
                close_old_connections()
