"""Exercise both pinned embedded runtimes in separate Python processes."""

import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from test_personal_smoke import installer as aio


SOURCE = os.environ.get("AIV_SEEKDB_SOURCE_PYTHON")
TARGET = os.environ.get("AIV_SEEKDB_TARGET_PYTHON")

FIXTURE = r"""
from contextlib import closing
import json
import sys

import pylibseekdb
import pymysql

payload = {"media": "x" * (20 * 1024 * 1024)}
seed = sys.argv[2] == "seed"
with closing(pylibseekdb.open(sys.argv[1])) as instance:
    options = dict(instance.connection_options(), database="test", autocommit=True, charset="utf8mb4")
    if seed:
        with pymysql.connect(**options) as conn, conn.cursor() as cursor:
            cursor.execute("SET GLOBAL max_allowed_packet=67108864")
    with pymysql.connect(**options) as conn, conn.cursor() as cursor:
        if seed:
            for db in ("aivision", "signoz", "agentlens"):
                cursor.execute("CREATE DATABASE " + db)
            for db in ("aivision", "agentlens"):
                cursor.execute(f"CREATE TABLE {db}.markers (id INT AUTO_INCREMENT PRIMARY KEY, "
                               "name VARCHAR(32) NOT NULL UNIQUE)")
                cursor.execute(f"INSERT INTO {db}.markers (name) VALUES (%s)", (db,))
            cursor.execute("CREATE TABLE signoz.events (id INT PRIMARY KEY, label VARCHAR(32), "
                           "payload JSON, doubled INT GENERATED ALWAYS AS (id * 2) STORED) "
                           "DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci")
            cursor.execute("INSERT INTO signoz.events (id, label, payload) VALUES (7, 'Trace🌐', %s)",
                           (json.dumps(payload),))
            cursor.execute("CREATE VIEW signoz.results AS SELECT label, doubled, payload FROM signoz.events")
        else:
            for db in ("aivision", "agentlens"):
                cursor.execute(f"SELECT name FROM {db}.markers")
                assert cursor.fetchall() == ((db,),)
            cursor.execute("SELECT label, doubled, payload FROM signoz.results WHERE label='trace🌐'")
            label, doubled, restored = cursor.fetchone()
            assert label == "Trace🌐" and doubled == 14 and json.loads(restored) == payload
"""


@unittest.skipUnless(SOURCE and TARGET, "Set AIV_SEEKDB_SOURCE_PYTHON and AIV_SEEKDB_TARGET_PYTHON")
class NativeMigrationTests(unittest.TestCase):
    def test_logical_round_trip_and_nonempty_target_refusal(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, target = root / "source", root / "target"
            source.mkdir()
            target.mkdir()
            manifest, report = root / "export-manifest.json", root / "import-report.json"
            common = ("--dump", root / "migration.sql", "--manifest", manifest,
                      "--databases", ",".join(aio.MIGRATION_DATABASES))
            restore = ("import", "--db-dir", target, "--engine", aio.TARGET_ENGINE, "--report", report, *common)

            def run(python, script, *args, expected=0):
                result = subprocess.run([os.path.abspath(python), "-", *args], cwd=root, input=script,
                                        text=True, capture_output=True, timeout=300)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

            run(SOURCE, FIXTURE, source, "seed")
            run(SOURCE, aio.SEEKDB_MIGRATION_HELPER, "export", "--db-dir", source,
                "--engine", aio.SOURCE_ENGINE, *common)
            run(TARGET, aio.SEEKDB_MIGRATION_HELPER, *restore)
            before, after = json.loads(manifest.read_text()), json.loads(report.read_text())
            self.assertEqual(before["databases"], after["databases"])
            events = before["databases"]["signoz"]["tables"]["events"]
            self.assertEqual(events["rows"], 1)
            self.assertTrue(events["columns"][-1]["generated"])
            self.assertEqual(before["databases"]["signoz"]["views"], ["results"])
            run(TARGET, aio.SEEKDB_MIGRATION_HELPER, *restore, expected=2)
            run(TARGET, FIXTURE, target, "read")
