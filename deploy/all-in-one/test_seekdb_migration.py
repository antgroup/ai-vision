"""Run the standalone migration program against disposable files and a fake SQL session."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from test_personal_smoke import installer as aio


class DatabaseError(Exception):
    pass


class MigrationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.db, self.dump = root / "seekdb", root / "migration.sql"
        self.db.mkdir()
        self.manifest, self.report = root / "manifest.json", root / "report.json"

        self.open = Mock()
        self.open.return_value.connection_options.return_value = {"unix_socket": "/unused"}
        self.connection = MagicMock()
        self.connection.__enter__.return_value = self.connection
        self.connection.escape.side_effect = repr
        cursor = self.connection.cursor.return_value.__enter__.return_value
        cursor.connection = self.connection
        cursor.execute.side_effect = self.execute
        cursor.fetchall.side_effect = lambda: self.results
        cursor.fetchone.side_effect = lambda: self.results[0]
        cursor.__iter__.return_value = [(1, "private-row", b"\x00\xff")]
        self.cursor = cursor
        self.helper = ModuleType("migration")
        mysql = SimpleNamespace(connect=Mock(return_value=self.connection), cursors=SimpleNamespace(SSCursor=object),
                                err=SimpleNamespace(DatabaseError=DatabaseError))
        with patch.dict(sys.modules, pylibseekdb=SimpleNamespace(open=self.open), pymysql=mysql):
            exec(aio.SEEKDB_MIGRATION_HELPER, self.helper.__dict__)

        self.statements = []
        self.databases = set(aio.MIGRATION_DATABASES)
        self.objects = [("events", "BASE TABLE"), ("summary", "VIEW")]
        self.id_extra = "auto_increment"
        self.table = ("CREATE TABLE events (\n id int AUTO_INCREMENT PRIMARY KEY, "
                      "label varchar(32) NOT NULL DEFAULT 'private-default', blob binary(2),\n"
                      " computed int AS (id * 2) STORED, UNIQUE KEY (label)\n"
                      ") AUTO_INCREMENT=2 COLLATE=utf8mb4_unicode_ci")
        self.view = "CREATE VIEW summary AS SELECT id FROM events"
        self.count = 1
        self.packet = 16 * 1024 ** 2
        self.allow_packet_change = True
        self.sql_version = None
        self.fail_insert = False

    def execute(self, sql, params=None):
        self.statements.append(sql)
        if sql == "SELECT VERSION()":
            version = self.sql_version or self.engine.partition(".post")[0]
            self.results = [(f"5.7.25-OceanBase seekdb-v{version}.0",)]
        elif sql == "SELECT OB_VERSION()":
            self.results = [(self.engine,)]
        elif sql == "SELECT @@max_allowed_packet":
            self.results = [(self.packet,)]
        elif sql.startswith("SET GLOBAL max_allowed_packet=") and self.allow_packet_change:
            self.packet = int(sql.split("=")[1])
        elif sql == "SHOW DATABASES":
            self.results = [(db,) for db in self.databases | {"test", "mysql", "oceanbase", "sys_external_tbs"}]
        elif sql.startswith("SHOW FULL TABLES"):
            self.results = self.objects if sql.split("`")[1] in aio.MIGRATION_DATABASES else []
        elif sql.startswith("SELECT COLUMN_NAME"):
            self.results = [("id", "int", self.id_extra), ("label", "varchar(32)", ""), ("blob", "binary(2)", ""),
                            ("computed", "int", "STORED GENERATED")]
        elif sql.startswith("SELECT COUNT(*)"):
            self.results = [(self.count,)]
        elif sql.startswith("SHOW CREATE TABLE"):
            self.results = [("events", self.table)]
        elif sql.startswith("SHOW CREATE VIEW"):
            self.results = [("summary", self.view)]
        elif sql.startswith("CREATE DATABASE"):
            self.databases.add(sql.split("`")[1])
        elif sql.startswith("INSERT INTO") and self.fail_insert:
            raise DatabaseError(1064, "private-error " + sql)

    def invoke(self, phase, expected=0, wheel=None):
        self.engine = aio.SOURCE_ENGINE if phase == "export" else aio.TARGET_ENGINE
        self.helper.version = Mock(return_value=wheel or self.engine)
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = self.helper.main([phase, "--db-dir", str(self.db), "--dump", str(self.dump),
                                       "--manifest", str(self.manifest), "--report", str(self.report),
                                       "--databases", ",".join(aio.MIGRATION_DATABASES), "--engine", self.engine])
        self.assertEqual(result, expected, stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")
        self.assertNotRegex(stdout.getvalue(), "private-|INSERT INTO|CREATE TABLE")
        return json.loads(stdout.getvalue())

    def export(self):
        record = self.invoke("export")
        self.assertEqual(record, json.loads(self.manifest.read_text()))
        self.open.return_value.close.assert_called_once()
        self.open.reset_mock()
        self.databases.clear()
        return record

    def test_export_and_import_preserve_inventory_and_skip_generated_values(self):
        before = self.export()
        sql = self.dump.read_text()
        self.assertIn("INSERT INTO `events` (`id`,`label`,`blob`) VALUES (1,'private-row',X'00ff')", sql)
        self.assertLess(sql.index("INSERT INTO"), sql.index("CREATE VIEW"))
        self.assertIn("START TRANSACTION WITH CONSISTENT SNAPSHOT", self.statements)
        self.assertIn(self.table, sql)
        self.table = self.table.replace("AUTO_INCREMENT=2", "AUTO_INCREMENT=30")
        self.packet = 16 * 1024 ** 2
        after = self.invoke("import")
        self.assertEqual(self.packet, 64 * 1024 ** 2)
        self.assertEqual(after, json.loads(self.report.read_text()))
        self.assertEqual(before["databases"], after["databases"])
        self.assertIn("CREATE VIEW summary AS SELECT id FROM events", self.statements)
        self.open.return_value.close.assert_called_once()

    def test_import_refuses_nonempty_dir_before_open(self):
        self.export()
        for path in (self.db / "old", self.db / ".hidden", self.db / "nested"):
            with self.subTest(name=path.name):
                if path.name == "nested":
                    path.mkdir()
                else:
                    path.touch()
                self.invoke("import", 2)
                self.open.assert_not_called()
                if path.is_file():
                    path.unlink()

    def test_import_refuses_missing_trailer_or_checksum_before_open(self):
        record = self.export()
        raw = self.dump.read_bytes()
        for corrupted in (raw[:10], raw.replace(b"private-row", b"changed-row"), raw[:-1]):
            with self.subTest(size=len(corrupted)):
                self.dump.write_bytes(corrupted)
                if corrupted == raw[:-1]:
                    record.update(sql_bytes=len(corrupted), sql_sha256=hashlib.sha256(corrupted).hexdigest())
                    self.manifest.write_text(json.dumps(record))
                self.invoke("import", 5)
                self.open.assert_not_called()

    def test_engine_version_must_match_exactly(self):
        self.invoke("export", 3, "1.4.0.post1")
        self.export()
        self.invoke("import", 3, "1.4.1.post2")
        self.open.assert_not_called()
        self.sql_version = "1.4.10"
        self.invoke("import", 3)
        self.assertFalse(any(sql.startswith("INSERT") for sql in self.statements))

    def test_import_rejects_malformed_manifest_before_open(self):
        record = self.export()
        self.manifest.write_text("{")
        self.invoke("import", 3)
        for field in ("sql_bytes", "sql_sha256"):
            self.manifest.write_text(json.dumps({k: v for k, v in record.items() if k != field}))
            self.invoke("import", 5)
        record["engine"]["pylibseekdb"] = "1.4.0.post1"
        self.manifest.write_text(json.dumps(record))
        self.invoke("import", 3)
        self.open.assert_not_called()

    def test_packet_limit_must_take_effect_before_import(self):
        self.export()
        self.packet = 16 * 1024 ** 2
        self.allow_packet_change = False
        self.invoke("import", 4)
        self.assertFalse(any(sql.startswith("INSERT") for sql in self.statements))

    def test_export_rejects_unexpected_database(self):
        self.databases.add("unexpected")
        self.invoke("export", 3)
        self.assertFalse(self.manifest.exists())

    def test_export_rejects_database_without_tables(self):
        self.objects = [("summary", "VIEW")]
        self.invoke("export", 3)
        self.assertFalse(self.manifest.exists())

    def test_large_row_starts_a_new_insert(self):
        self.cursor.__iter__.return_value = [(1, "a", b"\x00"), (2, "b", b"\x01" * 600 * 1024)]
        self.export()
        sql = self.dump.read_text()
        self.assertIn("VALUES (1,'a',X'00');\n", sql)
        self.assertIn("VALUES (2,'b',X'", sql)

    def test_import_rejects_existing_tables_and_unknown_databases(self):
        self.export()
        for db in ("signoz", "unexpected"):
            self.databases = {db}
            self.invoke("import", 2)
            self.assertFalse(any(sql.startswith("INSERT") for sql in self.statements))

    def test_import_detects_row_count_and_table_set_mismatch(self):
        self.export()
        for change in ("rows", "table", "view"):
            with self.subTest(change=change):
                self.databases.clear()
                self.count = 2 if change == "rows" else 1
                self.objects = [("events", "BASE TABLE"), ("summary", "VIEW")]
                if change != "rows":
                    self.objects.pop(0 if change == "table" else 1)
                self.invoke("import", 3)
                self.assertFalse(self.report.exists())

    def test_import_rejects_schema_changes_with_identical_column_types_and_counts(self):
        self.export()
        changes = [("table", self.table.replace(clause, "")) for clause in (
            "AUTO_INCREMENT ", "NOT NULL ", "DEFAULT 'private-default'", "PRIMARY KEY",
            ", UNIQUE KEY (label)", " COLLATE=utf8mb4_unicode_ci",
        )]
        changes.extend([("view", self.view + " WHERE id > 10"), ("id_extra", "")])
        for field, value in changes:
            with self.subTest(field=field, value=value), patch.object(self, field, value):
                self.databases.clear()
                self.invoke("import", 3)
                self.assertFalse(self.report.exists())

    def test_errors_never_echo_sql_or_row_values(self):
        self.export()
        self.fail_insert = True
        result = self.invoke("import", 4)
        self.assertGreater(result["statement_index"], 1)
        self.assertEqual(result["errno"], 1064)
        self.assertEqual(result["error"], "DatabaseError")
        self.open.return_value.close.assert_called_once()
