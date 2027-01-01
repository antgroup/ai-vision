"""Exercise failure diagnostics through the same recovery path as an interrupted upgrade."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_personal_smoke import installer as aio


class UpgradeDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(TemporaryDirectory()))
        self.stderr = stack.enter_context(redirect_stderr(StringIO()))
        stack.enter_context(redirect_stdout(StringIO()))
        self.directory = stack.enter_context(patch.object(Path, "home", return_value=self.home))
        self.helper = {
            "Id": "stage",
            "Config": {"Labels": aio.upgrade_labels("personal", "original", "v0.9.0"), "Env": ["PASSWORD=private"]},
            "State": {"Status": "exited", "ExitCode": 1, "OOMKilled": False, "Error": "private",
                      "Health": {"Status": "unhealthy", "Log": [{"Output": "private"}]}},
        }
        containers = {
            "personal-upgrading": {"Id": "original", "State": {"Running": False}},
            "personal-upgrade-check": self.helper,
        }
        stack.enter_context(patch.object(aio, "container_info", side_effect=containers.get))
        stack.enter_context(patch.object(aio, "check_source", return_value=("v0.8.0", "personal-data")))
        stack.enter_context(patch.object(aio, "require_exclusive_volume"))
        self.logs = stack.enter_context(patch.object(subprocess, "run"))
        self.logs.return_value.stdout = (
            "2026/12/01 00:01:02 seekdb and application schemas ready\n"
            "Running migrations:\n"
            "  Applying core.0001_private...\n"
            "django.db.utils.OperationalError: SELECT private FROM users\n"
            "RuntimeError: AIV501_TEST_MIGRATION_ABORT\n"
            "2026/12/01 00:01:04 Django exited: exit status 1\n"
        )
        self.docker = stack.enter_context(patch.object(aio, "output", return_value=""))

    def recover(self):
        with patch.object(aio, "wait_healthy"):
            aio.recover_upgrade("personal", "linux/arm64", 60)
        self.docker.assert_any_call("docker", "container", "rm", "--force", "--volumes", "stage")
        self.docker.assert_any_call("docker", "start", "original")
        self.assertNotIn("private", self.stderr.getvalue())
        self.assertNotIn("AIV501_TEST_MIGRATION_ABORT", self.stderr.getvalue())

    def report(self):
        path, = self.home.glob("aiv-personal-upgrade-*.json")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertIn(f"Upgrade diagnostics saved to {path}.", self.stderr.getvalue())
        return json.loads(path.read_text())

    def test_private_report_is_complete_before_helper_removal(self):
        captured = []

        def docker(*command):
            if "rm" in command:
                captured.append(self.report())
            return ""

        self.docker.side_effect = docker
        self.recover()
        self.assertEqual(captured, [{
            "state": "exited", "exit_code": 1, "health": "unhealthy", "oom_killed": False,
            "events": ["seekdb and application schemas ready", "Running migrations", "Applying core",
                       "OperationalError", "RuntimeError", "Django exited"],
        }])
        self.assertEqual(self.logs.call_args.kwargs["stderr"], subprocess.STDOUT)
        self.assertEqual(self.logs.call_args.kwargs["stdout"], subprocess.PIPE)

    def test_running_timeout_has_no_exit_code_or_stale_log_advice(self):
        self.helper["State"].update(Status="running", ExitCode=0)
        migrated = subprocess.CompletedProcess([], 0, stdout=json.dumps({
            "server": "seekdb", "databases": {schema: {"t": {"rows": 1}} for schema in aio.DATABASES}}))
        logs, self.logs.side_effect = self.logs.return_value, lambda command, **_: (
            logs if command[1] == "logs" else migrated)
        with patch.object(aio, "upgrade_origin", return_value="original"), \
                patch.object(aio, "launch", return_value="stage"), \
                self.assertRaisesRegex(ValueError, "during migration") as error:
            aio.migrate_data("personal", "original", "personal-data", "old", "image", "v0.9.0", "linux/arm64", (), 0)
        self.assertNotIn("docker logs", str(error.exception))
        self.recover()
        self.assertIsNone(self.report()["exit_code"])

    def test_missing_logs_still_save_exit_status(self):
        self.logs.side_effect = subprocess.TimeoutExpired("docker logs", 10, output=b"private")
        self.helper["State"].update(ExitCode=137, OOMKilled=True)
        self.recover()
        report = self.report()
        self.assertTrue(report["oom_killed"])
        self.assertEqual(report["exit_code"], 137)
        self.assertEqual(report["events"], ["logs unavailable"])

    def test_interrupted_log_collection_cannot_prevent_recovery(self):
        self.logs.side_effect = KeyboardInterrupt
        self.recover()
        self.assertEqual(self.report()["exit_code"], 1)

    def test_unwritable_or_symlinked_destination_cannot_prevent_recovery(self):
        link = self.home / "link"
        link.symlink_to(self.home, target_is_directory=True)
        for directory in (link, self.home / "missing"):
            with self.subTest(directory=directory):
                self.directory.return_value = directory
                self.recover()
        self.assertFalse(list(self.home.glob("*.json")))
        self.assertIn("Could not save upgrade diagnostics", self.stderr.getvalue())
        self.assertNotIn("saved to", self.stderr.getvalue())

    def test_never_read_logs_from_a_foreign_helper(self):
        self.helper["Config"]["Labels"][aio.UPGRADE_FROM] = "other"
        with self.assertRaisesRegex(ValueError, "another upgrade"):
            aio.recover_upgrade("personal", "linux/arm64", 60)
        self.logs.assert_not_called()
        self.docker.assert_not_called()
