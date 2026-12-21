"""Container startup and supervisor lifecycle, using isolated child processes."""

import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from apps.core.management.commands import serve_with_projector

BACKEND = Path(__file__).resolve().parents[3]

CHILD = r"""
import json
import os
from pathlib import Path
import signal
import sys
import time

role, mode, directory = sys.argv[1:]
def record(event, **extra):
    with (Path(directory) / (role + '.jsonl')).open('a') as stream:
        stream.write(json.dumps(dict(event=event, pid=os.getpid(), **extra)) + '\n')
def stop(signum, frame):
    record('signal', signal=signum)
    if mode != 'stubborn':
        time.sleep(0.05)
        record('drained')
        sys.exit(0)
for signum in (signal.SIGTERM, signal.SIGINT):
    signal.signal(signum, stop)
record('started')
if mode == 'fail':
    time.sleep(0.15)
    sys.exit(7)
if mode == 'once':
    sys.exit(0)
while True:
    time.sleep(0.01)
"""

RUNNER = r"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
import django
from django.conf import settings
from django.core.management.base import CommandError

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "aivision_backend.settings")
# CoreConfig.ready() checks the cache version. Keep this fixture off the host database.
settings.DATABASES = {"default": {"ENGINE": "django.db.backends.dummy"}}
django.setup()
from apps.core.management.commands import serve_with_projector as supervisor

directory = Path(sys.argv[1])
api_mode, projector_mode, catalog_mode, recovery_mode, admission, epoch, importing, importer_mode = sys.argv[2:]
if settings.AIVISION_DIAGNOSIS_MAINTENANCE:
    from aivision_backend.urls import urlpatterns
    (directory / 'routes.json').write_text(json.dumps([str(route.pattern) for route in urlpatterns]))
supervisor.settings = SimpleNamespace(
    AIVISION_DIAGNOSIS_MAINTENANCE=settings.AIVISION_DIAGNOSIS_MAINTENANCE,
    AIVISION_NATIVE_TRACE_DELETE_ENABLED=admission == 'on',
    AIVISION_TRACE_DELETION_EPOCH=epoch,
    AIVISION_PILOT_CATALOG_REFRESH_ENABLED=False,
    TIME_ZONE='Asia/Shanghai',
)
settings.AIVISION_TELEMETRY_IMPORT_ENABLED = importing == 'on'
settings.AIVISION_TELEMETRY_IMPORT_WORKER_MODE = 'embedded'
settings.AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS = 1
def wake_path():
    (directory / 'wake-polled').touch()
    return directory / 'wake'
supervisor.resolve_wake_path = wake_path
supervisor.IMPORTER_WAKE_POLL_SECONDS = 0.025
original_popen = subprocess.Popen
importer_starts = 0
def launch(argv):
    global importer_starts
    role = {
        'maintain_trace_read_model': 'projector',
        'recover_native_trace_deletions': 'recovery',
    }.get(argv[-1], 'catalog' if 'sync_model_pricing' in argv else 'api')
    if 'run_telemetry_imports' in argv:
        role = 'importer'
    with (directory / 'argv.jsonl').open('a') as stream:
        stream.write(json.dumps(dict(role=role, argv=argv)) + '\n')
    if role == 'api' and api_mode == 'spawn-error':
        raise OSError('fixture API spawn failed')
    mode = {
        'api': api_mode, 'projector': projector_mode, 'catalog': catalog_mode,
        'recovery': recovery_mode, 'importer': importer_mode,
    }[role]
    if role == 'importer':
        importer_starts += 1
        if importer_starts > 1:
            mode = 'normal'
    child = original_popen([sys.executable, str(directory / 'child.py'), role, mode, str(directory)])
    deadline = time.monotonic() + 2
    while not (directory / (role + '.jsonl')).exists():
        if child.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError('Fixture child failed to start')
        time.sleep(0.01)
    return child
supervisor.subprocess.Popen = launch
supervisor.SHUTDOWN_TIMEOUT_SECONDS = 0.3
supervisor.CATALOG_BOOTSTRAP_TIMEOUT_SECONDS = 0.4
try:
    supervisor.Command().handle(address='127.0.0.1:8123')
except CommandError as exc:
    print(str(exc), flush=True)
    sys.exit(1)
"""


@override_settings(
    AIVISION_PILOT_CATALOG_REFRESH_ENABLED=False,
    AIVISION_NATIVE_TRACE_DELETE_ENABLED=False,
    AIVISION_TRACE_DELETION_EPOCH="",
    AIVISION_TELEMETRY_IMPORT_ENABLED=True,
    AIVISION_TELEMETRY_IMPORT_WORKER_MODE="embedded",
    AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS=1,
)
class ImporterScheduleTests(SimpleTestCase):
    def run_supervisor(self, times, outcomes, *, on_tick=None):
        now = 0.0
        times = iter(times)
        exits = iter(outcomes)
        starts = []
        daemons = {}

        def launch(argv):
            child = Mock()
            if "run_telemetry_imports" in argv:
                starts.append(now)
                child.poll.return_value = next(exits)
            elif "sync_model_pricing" in argv:
                child.poll.return_value = 0
            else:
                child.poll.return_value = None
                daemons["api" if "gunicorn" in argv else "projector"] = child
            return child

        def sleep(_delay):
            nonlocal now
            tick = next(times, None)
            if tick is None:
                handlers[signal.SIGTERM](signal.SIGTERM, None)
                return
            now = tick
            if on_tick is not None:
                on_tick(now)
            for child in daemons.values():
                child.send_signal.assert_not_called()

        handlers = {}

        def register(signum, handler):
            previous = handlers.get(signum, signal.SIG_DFL)
            handlers[signum] = handler
            return previous

        clock = SimpleNamespace(monotonic=lambda: now, sleep=sleep)
        command = serve_with_projector.Command()
        with (
            patch.object(serve_with_projector, "time", clock),
            patch.object(serve_with_projector.subprocess, "Popen", side_effect=launch),
            patch.object(serve_with_projector.signal, "signal", side_effect=register),
            patch.object(
                serve_with_projector, "resolve_wake_path", return_value="wake"
            ) as wake,
            patch.object(serve_with_projector, "_wake_mtime", return_value=123),
            patch.object(command.stderr, "write") as stderr,
        ):
            command.handle(address="127.0.0.1:8123")
        self.assertCountEqual(daemons, ["api", "projector"])
        for child in daemons.values():
            child.send_signal.assert_called_once_with(signal.SIGTERM)
        return starts, wake, stderr

    def test_importer_retries_repeated_crashes_after_cooldown_without_wake(self):
        cooldown = serve_with_projector.IMPORTER_CRASH_COOLDOWN_SECONDS
        second = 1 + cooldown
        third = second + 1 + cooldown
        starts, _, stderr = self.run_supervisor(
            [1, second - 1, second, second + 1, third - 1, third, third + 1, third + 2],
            [7, 7, 0],
        )
        self.assertEqual(starts, [0, second, third])
        self.assertEqual(
            [args.args[0] for args in stderr.call_args_list],
            ["Telemetry import worker exited with status 7."] * 2,
        )

    def test_clean_idle_exit_schedules_repeated_retention_wakes(self):
        interval = serve_with_projector.IMPORTER_RETENTION_WAKE_SECONDS
        first_wake = 1 + interval
        second_wake = first_wake + 1 + interval
        starts, _, stderr = self.run_supervisor(
            [
                1,
                2,
                first_wake - 1,
                first_wake,
                first_wake + 1,
                second_wake - 1,
                second_wake,
                second_wake + 1,
                second_wake + 2,
            ],
            [0, 0, 0],
        )
        self.assertEqual(starts, [0, first_wake, second_wake])
        stderr.assert_not_called()

    def test_unsupported_topology_never_polls_or_starts_importer(self):
        for topology in (
            {"AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS": 2},
            {"AIVISION_TELEMETRY_IMPORT_WORKER_MODE": "external"},
        ):
            with self.subTest(**topology), self.settings(**topology):
                starts, wake, _ = self.run_supervisor(
                    [1, serve_with_projector.IMPORTER_RETENTION_WAKE_SECONDS + 1], []
                )
                self.assertEqual(starts, [])
                wake.assert_not_called()

    def test_topology_is_rechecked_before_crash_restart(self):
        cooldown = serve_with_projector.IMPORTER_CRASH_COOLDOWN_SECONDS
        restart = 1 + cooldown

        def on_tick(now):
            if now == restart:
                settings.AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS = 2
            elif now == restart + 2:
                settings.AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS = 1

        starts, _, _ = self.run_supervisor(
            [1, restart, restart + 1, restart + 2, restart + 3], [7, 0], on_tick=on_tick
        )
        self.assertEqual(starts, [0, restart + 2])


@override_settings(
    AIVISION_PILOT_CATALOG_REFRESH_ENABLED=False,
    AIVISION_NATIVE_TRACE_DELETE_ENABLED=False,
    AIVISION_TRACE_DELETION_EPOCH="",
    AIVISION_TELEMETRY_IMPORT_ENABLED=False,
)
class SupervisorLifecycleTests(SimpleTestCase):
    def test_pilot_refresh_is_scheduled_for_next_local_four_am(self):
        before = datetime(2026, 12, 10, 3, 59, tzinfo=ZoneInfo("Asia/Shanghai"))
        scheduled = before.replace(hour=4, minute=0)
        self.assertEqual(serve_with_projector.next_pilot_refresh(before), scheduled)
        self.assertEqual(
            serve_with_projector.next_pilot_refresh(scheduled),
            scheduled.replace(day=11),
        )

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        (self.directory / "child.py").write_text(CHILD)
        (self.directory / "runner.py").write_text(RUNNER)
        self.process = None

    def events(self, role):
        path = self.directory / (role + ".jsonl")
        return (
            [json.loads(line) for line in path.read_text().splitlines()]
            if path.exists()
            else []
        )

    def launch(
        self,
        api="normal",
        projector="normal",
        catalog="normal",
        recovery="normal",
        admission="off",
        epoch="",
        importing="off",
        importer="normal",
        maintenance=False,
    ):
        self.process = subprocess.Popen(
            [
                sys.executable,
                str(self.directory / "runner.py"),
                str(self.directory),
                api,
                projector,
                catalog,
                recovery,
                admission,
                epoch,
                importing,
                importer,
            ],
            cwd=BACKEND,
            env={
                **os.environ,
                "PYTHONPATH": str(BACKEND),
                "AIVISION_DIAGNOSIS_MAINTENANCE": str(maintenance).lower(),
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(self.stop_fixture)

    def stop_fixture(self):
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.process.communicate(timeout=5)

    def await_children(self, *roles):
        roles = roles or ("api", "projector")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if all(self.events(role) for role in roles):
                return
            if self.process.poll() is not None:
                self.fail(
                    f"Supervisor exited before starting {', '.join(roles)}: "
                    + self.process.communicate()[0]
                )
            time.sleep(0.01)
        self.fail(f"Supervisor did not start {', '.join(roles)}")

    def assert_children_reaped(self):
        for role in ("api", "projector", "recovery", "catalog", "importer"):
            for event in self.events(role):
                if event["event"] != "started":
                    continue
                with self.assertRaises(
                    ProcessLookupError, msg=role + " was not reaped"
                ):
                    os.kill(event["pid"], 0)

    def await_importer_restart(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if (
                sum(event["event"] == "started" for event in self.events("importer"))
                == 2
            ):
                return
            time.sleep(0.01)
        self.fail("Wake file did not trigger a second importer")

    def test_upgrade_probe_serves_health_only_and_starts_no_workers(self):
        self.launch(maintenance=True, admission="on", epoch="old", importing="on")
        self.await_children("api")
        self.process.send_signal(signal.SIGTERM)
        self.process.communicate(timeout=5)
        self.assertEqual(self.process.returncode, 0)
        self.assertCountEqual(
            json.loads((self.directory / "routes.json").read_text()),
            ["api/v1/health", "api/v1/ready"],
        )
        self.assertFalse((self.directory / "wake-polled").exists())
        for role in ("projector", "recovery", "catalog", "importer"):
            self.assertEqual(self.events(role), [])
        self.assert_children_reaped()

    def test_disabled_import_never_polls_wake_path_or_spawns(self):
        (self.directory / "wake").touch()
        self.launch()
        self.await_children()
        self.process.send_signal(signal.SIGTERM)
        self.process.communicate(timeout=5)
        self.assertEqual(self.process.returncode, 0)
        self.assertFalse((self.directory / "wake-polled").exists())
        self.assertEqual(self.events("importer"), [])

    def test_importer_clean_exit_respawns_on_wake_mtime_without_restarting_api(self):
        wake = self.directory / "wake"
        wake.touch()
        self.launch(importing="on", importer="once")
        self.await_children("api", "projector", "importer")
        self.assertEqual(len(self.events("importer")), 1)
        mtime = wake.stat().st_mtime_ns + 1_000_000
        os.utime(wake, ns=(mtime, mtime))
        self.await_importer_restart()
        self.process.send_signal(signal.SIGTERM)
        output, _ = self.process.communicate(timeout=5)
        self.assertEqual(self.process.returncode, 0, output)
        self.assertNotIn("worker exited", output)
        self.assertEqual(
            sum(event["event"] == "started" for event in self.events("api")), 1
        )
        self.assertIn(
            signal.SIGTERM, [event.get("signal") for event in self.events("importer")]
        )
        self.assert_children_reaped()

    def test_shutdown_signals_and_reaps_importer(self):
        self.launch(importing="on")
        self.await_children("api", "projector", "importer")
        self.process.send_signal(signal.SIGTERM)
        output, _ = self.process.communicate(timeout=5)
        self.assertEqual(self.process.returncode, 0, output)
        events = self.events("importer")
        self.assertEqual(
            [event["event"] for event in events], ["started", "signal", "drained"]
        )
        self.assertEqual(events[1]["signal"], signal.SIGTERM)
        self.assert_children_reaped()

    def test_production_gunicorn_argv_uses_same_interpreter_and_address(self):
        self.launch()
        self.await_children("api", "projector", "catalog")
        self.process.send_signal(signal.SIGTERM)
        self.process.communicate(timeout=3)
        recorded = {
            entry["role"]: entry["argv"]
            for entry in map(
                json.loads, (self.directory / "argv.jsonl").read_text().splitlines()
            )
        }
        self.assertEqual(
            recorded["projector"],
            [sys.executable, str(BACKEND / "manage.py"), "maintain_trace_read_model"],
        )
        self.assertEqual(
            recorded["catalog"],
            [
                sys.executable,
                str(BACKEND / "manage.py"),
                "sync_model_pricing",
                "--bundled",
                "--if-missing",
            ],
        )
        self.assertEqual(
            recorded["api"],
            [
                sys.executable,
                "-m",
                "gunicorn",
                "aivision_backend.wsgi:application",
                "--bind",
                "127.0.0.1:8123",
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
        )
        self.assertNotIn("recovery", recorded)

    def test_recovery_starts_independently_with_admission_or_epoch(self):
        for admission, epoch in (("on", ""), ("off", "retained-epoch")):
            with self.subTest(admission=admission, epoch=epoch):
                for record in self.directory.glob("*.jsonl"):
                    record.unlink()
                self.launch(projector="stubborn", admission=admission, epoch=epoch)
                self.await_children("projector", "recovery")
                recorded = {
                    entry["role"]: entry["argv"]
                    for entry in map(
                        json.loads,
                        (self.directory / "argv.jsonl").read_text().splitlines(),
                    )
                }
                self.assertEqual(
                    recorded["recovery"],
                    [
                        sys.executable,
                        str(BACKEND / "manage.py"),
                        "recover_native_trace_deletions",
                    ],
                )
                self.process.send_signal(signal.SIGTERM)
                output, _ = self.process.communicate(timeout=3)
                self.assertEqual(self.process.returncode, 0, output)
                self.assertEqual(self.events("recovery")[1]["signal"], signal.SIGTERM)
                self.assertEqual(self.events("recovery")[-1]["event"], "drained")
                self.assert_children_reaped()

    def test_recovery_child_exit_restarts_all_supervised_services(self):
        self.launch(recovery="fail", epoch="retained-epoch")
        self.await_children("api", "projector", "recovery")
        output, _ = self.process.communicate(timeout=3)
        self.assertNotEqual(self.process.returncode, 0, output)
        self.assertIn("stopped for supervised restart", output)
        for role in ("api", "projector"):
            self.assertEqual(self.events(role)[1]["signal"], signal.SIGTERM)
            self.assertEqual(self.events(role)[-1]["event"], "drained")
        self.assert_children_reaped()

    def test_catalog_exit_or_timeout_leaves_api_and_projector_running(self):
        for mode in ("once", "fail", "stubborn"):
            with self.subTest(catalog=mode):
                for path in self.directory.glob("*.jsonl"):
                    path.unlink()
                self.launch(catalog=mode)
                self.await_children()
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    events = self.events("catalog")
                    if events:
                        try:
                            os.kill(events[0]["pid"], 0)
                        except ProcessLookupError:
                            break
                    if self.process.poll() is not None:
                        self.fail("Catalog bootstrap stopped the production services")
                    time.sleep(0.01)
                else:
                    self.fail(
                        "Catalog bootstrap did not start and exit within the deadline"
                    )
                self.assertIsNone(self.process.poll())
                self.assertEqual(
                    [event["event"] for event in self.events("api")], ["started"]
                )
                self.assertEqual(
                    [event["event"] for event in self.events("projector")], ["started"]
                )
                self.process.send_signal(signal.SIGTERM)
                output, _ = self.process.communicate(timeout=3)
                self.assertEqual(self.process.returncode, 0, output)
                self.assert_children_reaped()

    def test_term_and_int_are_forwarded_and_children_drain_before_success(self):
        for signum in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signal=signum):
                for path in self.directory.glob("*.jsonl"):
                    path.unlink()
                self.launch()
                self.await_children()
                self.process.send_signal(signum)
                output, _ = self.process.communicate(timeout=3)
                self.assertEqual(self.process.returncode, 0, output)
                for role in ("api", "projector"):
                    self.assertEqual(self.events(role)[1]["signal"], signum)
                    self.assertEqual(self.events(role)[-1]["event"], "drained")
                self.assert_children_reaped()

    def test_either_child_failure_stops_peer_and_requests_supervised_restart(self):
        for role in ("api", "projector"):
            with self.subTest(role=role):
                for path in self.directory.glob("*.jsonl"):
                    path.unlink()
                self.launch(**{role: "fail"})
                self.await_children()
                output, _ = self.process.communicate(timeout=3)
                self.assertNotEqual(self.process.returncode, 0, output)
                self.assertIn("stopped for supervised restart", output)
                peer = "projector" if role == "api" else "api"
                self.assertEqual(self.events(peer)[1]["signal"], signal.SIGTERM)
                self.assertEqual(self.events(peer)[-1]["event"], "drained")
                self.assert_children_reaped()

    def test_stubborn_children_are_killed_and_reaped_with_shared_deadline(self):
        self.launch(api="stubborn", projector="stubborn")
        self.await_children()
        started = time.monotonic()
        self.process.send_signal(signal.SIGTERM)
        output, _ = self.process.communicate(timeout=2)
        self.assertEqual(self.process.returncode, 0, output)
        self.assertLess(time.monotonic() - started, 1.5)
        for role in ("api", "projector"):
            self.assertEqual(self.events(role)[1]["signal"], signal.SIGTERM)
            self.assertNotIn("drained", [event["event"] for event in self.events(role)])
        self.assert_children_reaped()

    def test_spawn_failure_cleans_up_already_started_projector(self):
        self.launch(api="spawn-error")
        self.await_children("projector")
        output, _ = self.process.communicate(timeout=3)
        self.assertNotEqual(self.process.returncode, 0, output)
        self.assertIn("fixture API spawn failed", output)
        self.assertEqual(self.events("projector")[1]["signal"], signal.SIGTERM)
        self.assertEqual(self.events("projector")[-1]["event"], "drained")
        self.assert_children_reaped()

    def test_default_deadline_preserves_gunicorn_45_second_drain(self):
        class Child:
            def __init__(self, exits=False):
                self.exits = exits
                self.wait_timeout = None

            def poll(self):
                return 7 if self.exits else None

            def send_signal(self, signum):
                pass

            def terminate(self):
                pass

            def wait(self, timeout=None):
                if timeout is not None:
                    self.wait_timeout = timeout
                self.exits = True
                return 0

        projector, api, catalog = Child(), Child(exits=True), Child(exits=True)
        previous = {
            signum: signal.getsignal(signum)
            for signum in (signal.SIGTERM, signal.SIGINT)
        }
        with patch.object(
            serve_with_projector.subprocess,
            "Popen",
            side_effect=[projector, api, catalog],
        ):
            with self.assertRaisesMessage(
                CommandError, "stopped for supervised restart"
            ):
                serve_with_projector.Command().handle(address="0.0.0.0:8001")
        self.assertGreater(projector.wait_timeout, 45)
        self.assertLessEqual(projector.wait_timeout, 50)
        self.assertEqual(
            {signum: signal.getsignal(signum) for signum in previous}, previous
        )

    def test_native_launcher_selected_only_when_executable(self):
        native = self.directory / "manage"
        source = [sys.executable, str(self.directory / "manage.py")]
        self.assertEqual(
            serve_with_projector.management_command(self.directory), source
        )
        native.write_text("#!/bin/sh\nexit 0\n")
        self.assertEqual(
            serve_with_projector.management_command(self.directory), source
        )
        native.chmod(0o755)
        self.assertEqual(
            serve_with_projector.management_command(self.directory), [str(native)]
        )


class ContainerEntrypointTests(SimpleTestCase):
    def run_entrypoint(self, *arguments, port=None):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        recorder = directory / "python"
        recorder.write_text(
            "#!" + sys.executable + "\nimport json, os, sys\n"
            'with open(os.environ["STARTUP_RECORD"], "a") as stream:\n'
            '    stream.write(json.dumps(sys.argv[1:]) + "\\n")\n'
        )
        recorder.chmod(0o755)
        entrypoint = directory / "entrypoint.sh"
        entrypoint.write_text(
            (BACKEND / "docker-entrypoint.sh")
            .read_text()
            .replace("cd /app", "cd " + shlex.quote(str(directory)))
        )
        record = directory / "record.jsonl"
        environment = {
            **os.environ,
            "PATH": str(directory) + os.pathsep + os.environ["PATH"],
            "STARTUP_RECORD": str(record),
        }
        environment.pop("BE_PORT", None)
        if port is not None:
            environment["BE_PORT"] = port
        result = subprocess.run(
            ["bash", str(entrypoint), *arguments],
            env=environment,
            text=True,
            capture_output=True,
            timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return [json.loads(line) for line in record.read_text().splitlines()]

    def test_default_api_boot_starts_supervisor_after_existing_bootstrap(self):
        for port, address in ((None, "0.0.0.0:8001"), ("8123", "0.0.0.0:8123")):
            with self.subTest(port=port):
                self.assertEqual(
                    self.run_entrypoint(port=port),
                    [
                        ["manage.py", "migrate", "--noinput"],
                        ["manage.py", "ensure_platform_config"],
                        ["manage.py", "seed_data"],
                        ["manage.py", "serve_with_projector", "--address", address],
                    ],
                )

    def test_explicit_bootstrap_or_management_command_bypasses_supervisor(self):
        self.assertEqual(
            self.run_entrypoint(
                "python",
                "manage.py",
                "bootstrap_signoz_integration",
                "--org-id",
                "fixture",
            ),
            [
                ["manage.py", "migrate", "--noinput"],
                ["manage.py", "ensure_platform_config"],
                ["manage.py", "seed_data"],
                ["manage.py", "bootstrap_signoz_integration", "--org-id", "fixture"],
            ],
        )
