"""Supervise the production API server and native Trace workers."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.core.telemetry_import.wake import resolve_wake_path
from apps.core.telemetry_import.worker import worker_topology_supported

# Gunicorn gets its full 45-second graceful timeout, with time left to reap
# children before the container's 60-second termination grace expires.
SHUTDOWN_TIMEOUT_SECONDS = 50
CATALOG_BOOTSTRAP_TIMEOUT_SECONDS = 60
IMPORTER_WAKE_POLL_SECONDS = 1.0
IMPORTER_CRASH_COOLDOWN_SECONDS = 30.0
IMPORTER_RETENTION_WAKE_SECONDS = 3600.0


def _wake_mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except (OSError, ValueError):
        return None


def management_command(backend):
    """Use the native launcher in distributions and manage.py in checkouts."""
    native = backend / "manage"
    if native.is_file() and os.access(native, os.X_OK):
        return [str(native)]
    return [sys.executable, str(backend / "manage.py")]


class Command(BaseCommand):
    help = (
        "Run the API and native Trace workers, forwarding termination to all children."
    )

    def add_arguments(self, parser):
        parser.add_argument("--address", default="0.0.0.0:8001")

    def handle(self, *args, **options):
        manage = management_command(Path(__file__).resolve().parents[4])
        children = []
        catalog = None
        importer = None
        wake_path = None
        shutdown_signal = None

        def terminate(signum, _frame):
            nonlocal shutdown_signal
            shutdown_signal = signum

        previous = {
            signum: signal.signal(signum, terminate)
            for signum in (signal.SIGTERM, signal.SIGINT)
        }
        failed = False
        try:
            commands = [
                [*manage, "maintain_trace_read_model"],
                [
                    sys.executable,
                    "-m",
                    "gunicorn",
                    "aivision_backend.wsgi:application",
                    "--bind",
                    options["address"],
                    "--worker-class",
                    "gthread",
                    "--workers",
                    "1",
                    "--threads",
                    "4",
                    "--timeout",
                    "240",
                    "--graceful-timeout",
                    "45",
                ],
            ]
            if (
                settings.AIVISION_TRACE_DELETION_EPOCH
                or settings.AIVISION_NATIVE_TRACE_DELETE_ENABLED
            ):
                commands.append([*manage, "recover_native_trace_deletions"])
            for command in commands:
                if shutdown_signal is not None:
                    break
                children.append(subprocess.Popen(command))
            if shutdown_signal is None:
                try:
                    catalog = subprocess.Popen(
                        [*manage, "sync_model_pricing", "--bundled", "--if-missing"]
                    )
                    catalog_deadline = (
                        time.monotonic() + CATALOG_BOOTSTRAP_TIMEOUT_SECONDS
                    )
                except OSError:
                    self.stderr.write(
                        "Bundled models.dev catalog import could not start."
                    )
                if worker_topology_supported():
                    wake_path = resolve_wake_path()
                    last_mtime = _wake_mtime(wake_path)
                    now = time.monotonic()
                    next_poll = now + IMPORTER_WAKE_POLL_SECONDS
                    next_retention_at = now + IMPORTER_RETENTION_WAKE_SECONDS
                    restart_after = 0
                    import_requested = True
            while shutdown_signal is None:
                if any(child.poll() is not None for child in children):
                    failed = True
                    break
                if catalog is not None:
                    if catalog.poll() is not None:
                        catalog = None
                    elif time.monotonic() >= catalog_deadline:
                        catalog.kill()
                        catalog.wait()
                        catalog = None
                        self.stderr.write(
                            "Bundled models.dev catalog import timed out."
                        )
                if wake_path is not None:
                    now = time.monotonic()
                    if importer is not None and (status := importer.poll()) is not None:
                        importer = None
                        restart_after = 0
                        if status:
                            self.stderr.write(
                                f"Telemetry import worker exited with status {status}."
                            )
                            restart_after = now + IMPORTER_CRASH_COOLDOWN_SECONDS
                            import_requested = True
                        else:
                            next_retention_at = now + IMPORTER_RETENTION_WAKE_SECONDS
                    if now >= next_poll:
                        next_poll = now + IMPORTER_WAKE_POLL_SECONDS
                        if (mtime := _wake_mtime(wake_path)) is not None and (
                            last_mtime is None or mtime > last_mtime
                        ):
                            import_requested = True
                        last_mtime = mtime
                    if importer is None and now >= next_retention_at:
                        import_requested = True
                    if (
                        shutdown_signal is None
                        and import_requested
                        and importer is None
                        and now >= restart_after
                        and worker_topology_supported()
                    ):
                        try:
                            importer = subprocess.Popen(
                                [*manage, "run_telemetry_imports", "--idle-exit", "300"]
                            )
                            import_requested = False
                        except OSError:
                            self.stderr.write(
                                "Telemetry import worker could not start."
                            )
                            restart_after = now + IMPORTER_CRASH_COOLDOWN_SECONDS
                time.sleep(0.2)
        finally:
            try:
                shutdown_children = [
                    *children,
                    *(child for child in (catalog, importer) if child is not None),
                ]
                for child in shutdown_children:
                    if child.poll() is None:
                        try:
                            child.send_signal(shutdown_signal or signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                deadline = time.monotonic() + SHUTDOWN_TIMEOUT_SECONDS
                for child in shutdown_children:
                    try:
                        child.wait(timeout=max(0, deadline - time.monotonic()))
                    except subprocess.TimeoutExpired:
                        pass
                # Signal every survivor before reaping, so one stuck child
                # cannot add another shutdown budget for its peer.
                for child in shutdown_children:
                    if child.poll() is None:
                        child.kill()
                for child in shutdown_children:
                    child.wait()
            finally:
                for signum, handler in previous.items():
                    signal.signal(signum, handler)
        if failed:
            raise CommandError(
                "A backend child exited. All processes stopped for supervised restart."
            )
