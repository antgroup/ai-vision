"""Logical upgrade boundaries exercised without Docker or an embedded database."""

import json
import stat
import subprocess
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from seekdb_migration_smoke import Project
from smoke import QualificationError
from test_personal_smoke import installer


def inventory(version):
    return {
        "pylibseekdb": version,
        "engine": "5.7.25-OceanBase seekdb-v" + version.partition(".post")[0] + ".0",
        "schemas": {name: {"ddl": "c" * 64, "tables": {
            "events": {"ddl": "a" * 64, "rows": 11},
            "sessions": {"ddl": "b" * 64, "rows": 0},
        }} for name in installer.DATABASES},
    }


class LogicalMigrationTests(unittest.TestCase):
    def setUp(self):
        self.old = inventory("1.4.0.post2")
        self.new = inventory("1.4.1.post3")
        self.enterContext(redirect_stdout(StringIO()))
        self.report = Path(self.enterContext(TemporaryDirectory())) / "inventory.json"

    def test_wheel_and_sql_versions_must_agree(self):
        for field in ("engine", "pylibseekdb"):
            with self.subTest(field=field):
                wrong = {**self.new, field: self.old[field]}
                with self.assertRaisesRegex(ValueError, "engine version"):
                    installer.verify_migration(self.old, wrong, self.report)
                self.assertFalse(self.report.exists())

    def test_schema_and_every_table_are_compared_even_when_totals_match(self):
        for name in installer.DATABASES:
            for change in ("missing", "empty", "renamed", "ddl", "rows"):
                with self.subTest(name=name, change=change):
                    new = inventory("1.4.1.post3")
                    tables = new["schemas"][name]["tables"]
                    if change == "missing":
                        del new["schemas"][name]
                    elif change == "empty":
                        tables.clear()
                    elif change == "renamed":
                        tables["other"] = tables.pop("events")
                    elif change == "ddl":
                        tables["sessions"]["ddl"] = "f" * 64
                    else:
                        tables["events"]["rows"] -= 1
                        tables["sessions"]["rows"] += 1
                    with self.assertRaises(ValueError):
                        installer.verify_migration(self.old, new, self.report)
                    self.assertFalse(self.report.exists())

    def test_report_is_private_and_cannot_overwrite_an_earlier_inventory(self):
        installer.verify_migration(self.old, self.new, self.report)
        self.assertEqual(stat.S_IMODE(self.report.stat().st_mode), 0o600)
        self.assertEqual(json.loads(self.report.read_text()), {"source": self.old, "target": self.new})
        with self.assertRaises(FileExistsError):
            installer.verify_migration(self.old, self.new, self.report)

    def migrate(self, run, source_volume="test-data"):
        with patch.object(installer, "output"), patch.object(installer, "upgrade_origin", return_value="source"), \
                patch.object(subprocess, "run", side_effect=run):
            installer.migrate_databases("test", "source", source_volume, "old-image", "new-image", "linux/amd64",
                                        "v0.8.1", self.report)

    def test_original_and_physical_copy_cannot_be_opened_by_the_new_engine(self):
        mounts = {}

        def run(args, **kwargs):
            phase = args[args.index("--name") + 1].removeprefix("test-upgrade-")
            image = args[args.index("--entrypoint") + 1]
            self.assertEqual(image, "sh")
            volumes = {}
            for index, value in enumerate(args):
                if value == "--mount":
                    fields = args[index + 1].split(",")
                    self.assertIn("volume-nocopy", fields)
                    source = next(f.partition("=")[2] for f in fields if f.startswith("source="))
                    volumes[source] = "readonly" in fields
            mounts[phase] = (args[args.index("-ec") - 1], volumes)
            record = {"copy": {}, "export": self.old, "import": self.new}[phase]
            return subprocess.CompletedProcess(args, 0, json.dumps(record))

        for volume in ("test-data", "test-data-v0-8-1"):
            with self.subTest(volume=volume):
                self.report.unlink(missing_ok=True)
                mounts.clear()
                self.migrate(run, volume)
                self.assertEqual(mounts, {
                    "copy": ("old-image", {volume: True, "test-upgrade-work": False, "test-upgrade-dump": False}),
                    "export": ("old-image", {"test-upgrade-work": False, "test-upgrade-dump": False}),
                    "import": ("new-image", {"test-upgrade-dump": True, "test-data-seekdb-1-4-1": False}),
                })

    def test_export_failure_has_no_import_or_sql_diagnostic(self):
        phases = []

        def run(args, **kwargs):
            phases.append(args[args.index("--name") + 1])
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            self.assertEqual(args[args.index("--log-driver") + 1], "none")
            return subprocess.CompletedProcess(args, len(phases) - 1, "INSERT INTO secret VALUES (...)")

        with self.assertRaisesRegex(ValueError, "logical export failed") as error:
            self.migrate(run)
        self.assertNotIn("secret", str(error.exception))
        self.assertEqual(phases, ["test-upgrade-copy", "test-upgrade-export"])
        self.assertFalse(self.report.exists())

    def test_old_same_release_volume_cannot_be_reopened_with_new_image(self):
        old = {installer.RELEASE: "v0.8.1", installer.OWNER: "test"}
        with patch.object(installer, "output", side_effect=["test-data", json.dumps(old)]), \
                self.assertRaisesRegex(ValueError, "different seekdb format"):
            installer.verify_resource("volume", "test-data", {**old, installer.SEEKDB: "1.4.1.post3"})

    def test_legacy_recreation_preserves_its_volume_and_fails_on_ambiguity(self):
        volumes = "test-data\ntest-data-v0-8-1"
        with patch.object(installer, "output", side_effect=[volumes, volumes + "\ntest-data-seekdb-1-4-1"]), \
                patch.object(installer, "container_info", return_value=None):
            self.assertEqual(installer.instance_volume("test"), "test-data-v0-8-1")
            with self.assertRaisesRegex(ValueError, "Multiple"):
                installer.instance_volume("test")


class ReadbackTests(unittest.TestCase):
    def test_same_trace_id_cannot_hide_a_changed_status_or_operation(self):
        project = Project.__new__(Project)
        project.web, project.email, project.password, project.user = 5174, "unused", "unused", "account"
        project.space, project.scope = "space", "/spaces/space"
        project.agent = {"agent_uuid": "agent", "agent_product": "langfuse"}
        project.traces = [{"trace_id": "1" * 32, "span_id": "2" * 16, "name": "read", "status": "ERROR"}]
        span = {"trace_id": "1" * 32, "span_id": "2" * 16, "name": "read", "status": {"code": "ERROR"}}
        detail = {"traceId": "1" * 32, "meta": {"complete": True, "expectedSpanCount": 1}, "spans": [span]}
        with patch("seekdb_migration_smoke.Platform") as platform:
            client = platform.return_value
            client.login.return_value = {"user_uuid": "account"}
            for change in ({"name": "write"}, {"status": {"code": "OK"}}, {"span_id": "3" * 16}):
                client.api.side_effect = [{"items": [{"space_id": "space", "type": 1}]}, [project.agent],
                                          {**detail, "spans": [{**span, **change}]}]
                with self.subTest(change=change), self.assertRaisesRegex(QualificationError, "operation or status"):
                    project.read()
