"""Unit tests and optional real pylibseekdb 1.4.0.post2 -> 1.4.1.post3 migration rehearsal."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seekdb_migrate as sm  # noqa: E402


class SeekdbMigrateUnitTests(unittest.TestCase):
    def test_ensure_empty_target_rejects_nonempty_and_symlink(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty = root / "empty"
            self.assertFalse(empty.exists())
            sm.ensure_empty_target(empty)
            self.assertTrue(empty.is_dir())
            sm.ensure_empty_target(empty)

            (empty / "existing.db").write_text("data", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "not empty"):
                sm.ensure_empty_target(empty)

            link = root / "link"
            link.symlink_to(empty)
            with self.assertRaisesRegex(ValueError, "symlink"):
                sm.ensure_empty_target(link)

    def test_assert_distinct_paths_blocks_same_nested_and_parent(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "source"
            nested = src / "sub"
            other = root / "target"
            src.mkdir()
            nested.mkdir()
            other.mkdir()
            sm.assert_distinct_paths(src, other)
            for bad_target in (src, nested, root):
                with self.subTest(target=str(bad_target)):
                    with self.assertRaisesRegex(ValueError, "disjoint"):
                        sm.assert_distinct_paths(src, bad_target)

    def test_value_encoding_roundtrip(self) -> None:
        samples = [
            None,
            True,
            False,
            0,
            42,
            3.14159,
            "hello-世界",
            b"\x00\x01\xffraw",
            Decimal("12.3450"),
            date(2027, 1, 1),
            datetime(2027, 1, 1, 4, 30, 15),
        ]
        for value in samples:
            self.assertEqual(sm.decode_value(sm.encode_value(value)), value)

    def test_non_table_objects_still_fail_closed(self):
        cursor = Mock()
        cursor.fetchall.return_value = [("view1", "VIEW")]
        with self.assertRaisesRegex(ValueError, "non-table"):
            sm._list_tables(cursor, "aivision")

    def test_generated_columns_are_verified_but_not_inserted(self):
        ddl = ("CREATE TABLE projections (id INT, billable INT AS (calls > 0) STORED, "
               "calls INT, doubled INT AS (calls * 2) VIRTUAL)")
        version, databases, tables = [("seekdb",)], [("signoz",)], [("projections", "BASE TABLE")]
        columns = [
            ("id", "int", "NO", "", None, "auto_increment"),
            ("billable", "int", "YES", "", None, "STORED GENERATED"),
            ("calls", "int", "NO", "", None, "DEFAULT_GENERATED"),
            ("doubled", "int", "YES", "", None, "virtual generated"),
        ]
        rows = [(7, 1, 3, 6)]
        source = Mock()
        source.cursor.return_value.fetchall.side_effect = [
            version, databases, tables, [("projections", ddl)], columns, rows,
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            dump = root / "export"
            manifest = sm.export_databases(
                root / "old", dump, databases=("signoz",), opener=lambda _: (None, source, "1.4.0.post2")
            )
            spec = manifest["databases"]["signoz"]["tables"]["projections"]
            self.assertEqual(spec["columns"], ["id", "billable", "calls", "doubled"])
            self.assertEqual(spec["generated_columns"], ["billable", "doubled"])
            self.assertEqual(spec["create_sql"], ddl)

            def restore(path, layout, observed):
                target = Mock()
                target.cursor.return_value.fetchall.side_effect = [version, databases, tables, layout, observed]
                sm.import_databases(dump, root / path, root / "old", opener=lambda _: (None, target, "1.4.1.post3"))
                return target.cursor.return_value.execute

            execute = restore("new", columns, rows)
            execute.assert_any_call(ddl)
            execute.assert_any_call("INSERT INTO `signoz`.`projections` (`id`, `calls`) VALUES (7, 3)")
            with self.assertRaisesRegex(ValueError, "Row digest mismatch"):
                restore("wrong-value", columns, [(7, 0, 3, 6)])
            with self.assertRaisesRegex(ValueError, "Generated column mismatch"):
                restore("wrong-schema", [(row[0],) for row in columns], rows)

    def test_wrong_engine_rejected_before_opening_the_source_working_copy(self):
        driver = Mock()
        with TemporaryDirectory() as tmp, patch.dict(sys.modules, {"pylibseekdb": driver}), \
                patch.object(sm.importlib.metadata, "version", return_value="1.4.1.post3"):
            root = Path(tmp)
            work = root / "working-copy"
            work.mkdir()
            for options in ([], ["--expected-version", "1.4.0.post2"]):
                with self.subTest(options=options):
                    with self.assertRaisesRegex(ValueError, "Expected pylibseekdb"):
                        sm.main(["export", "--data-dir", str(work), "--export-dir", str(root / "dump"), *options])
                    driver.open.assert_not_called()

    def test_opened_instance_owns_connection_and_closes_on_failure(self):
        driver = Mock()
        instance = driver.open.return_value
        instance.connect.side_effect = RuntimeError("unavailable")
        with patch.dict(sys.modules, {"pylibseekdb": driver}), \
                patch.object(sm.importlib.metadata, "version", return_value="1.4.1.post3"):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                sm._default_open_seekdb(Path("isolated"))
        instance.close.assert_called_once_with()
        driver.connect.assert_not_called()

    def test_version_mismatch_and_sql_failure_release_instance(self):
        for version in ("1.4.0.post20", "1.4.0.post2"):
            with self.subTest(version=version):
                released = []
                instance, conn, cursor = Mock(), Mock(), Mock()
                instance.close.side_effect = lambda: released.append("instance")
                conn.close.side_effect = lambda: released.append("connection")
                cursor.close.side_effect = lambda: released.append("cursor")
                conn.cursor.return_value = cursor
                with patch.object(sm.importlib.metadata, "version") as installed:
                    with self.assertRaisesRegex(ValueError, "Expected pylibseekdb|query failure"):
                        with sm._session(lambda _: (instance, conn, version), Path("test"), "1.4.0.post2"):
                            raise ValueError("query failure")
                    installed.assert_not_called()
                expected = ["connection", "instance"]
                if version == "1.4.0.post2":
                    expected.insert(0, "cursor")
                self.assertEqual(released, expected)

    def test_fake_logical_migration_and_pre_cutover_failure(self) -> None:
        class FakeCursor:
            def __init__(self, store: dict[str, dict[str, tuple[list[str], str, list[tuple]]]], version: str):
                self.store = store
                self.version = version
                self.active_db = ""
                self.description = None
                self._rows: list[tuple] = []

            def execute(self, sql: str, params=()):
                s = sql.strip()
                up = s.upper()
                if up == "SELECT VERSION()":
                    self._rows = [(self.version,)]
                elif up == "SHOW DATABASES":
                    self._rows = [(name,) for name in sorted(self.store)]
                elif up.startswith("USE `"):
                    self.active_db = s.split("`")[1]
                    self._rows = []
                elif up == "SHOW FULL TABLES":
                    self._rows = [(t, "BASE TABLE") for t in sorted(self.store[self.active_db])]
                elif up.startswith("SHOW CREATE TABLE"):
                    parts = s.split("`")
                    db, tbl = parts[1], parts[3]
                    self._rows = [(tbl, self.store[db][tbl][1])]
                elif up.startswith("SHOW COLUMNS FROM"):
                    parts = s.split("`")
                    db, tbl = parts[1], parts[3]
                    self._rows = [(c,) for c in self.store[db][tbl][0]]
                elif up.startswith("SELECT "):
                    parts = s.split("`")
                    db, tbl = parts[-4], parts[-2]
                    cols, _, rows = self.store[db][tbl]
                    self.description = [(c,) for c in cols]
                    self._rows = list(rows)
                elif up.startswith("CREATE DATABASE"):
                    db = s.split("`")[1]
                    self.store.setdefault(db, {})
                    self._rows = []
                elif up.startswith("CREATE TABLE"):
                    tbl = s.split("`")[1]
                    inner = s[s.index("(") + 1 : s.rindex(")")]
                    cols = [item.strip().split()[0].strip("`") for item in inner.split(",")]
                    self.store[self.active_db][tbl] = (cols, s, [])
                    self._rows = []
                elif up.startswith("INSERT INTO"):
                    parts = s.split("`")
                    db, tbl = parts[1], parts[3]
                    cols, ddl, rows = self.store[db][tbl]
                    if params:
                        rows.append(tuple(params))
                    else:
                        vals_raw = s[s.upper().index("VALUES") + 6 :].strip().strip("()")
                        parsed = [
                            int(v.strip()) if v.strip().isdigit() else v.strip().strip("'")
                            for v in vals_raw.split(",")
                        ]
                        rows.append(tuple(parsed))
                    self.store[db][tbl] = (cols, ddl, rows)
                    self._rows = []
                else:
                    self._rows = []

            def fetchall(self):
                return list(self._rows)

            def close(self):
                pass

        class FakeConn:
            def __init__(self, store, version):
                self._cursor = FakeCursor(store, version)

            def cursor(self):
                return self._cursor

            def commit(self):
                pass

            def close(self):
                pass

        src_store = {
            "aivision": {
                "projects": (
                    ["id", "space_key"],
                    "CREATE TABLE `projects` (`id` INT, `space_key` VARCHAR(64))",
                    [(1, "sk-orig-1")],
                )
            },
            "signoz": {
                "traces": (
                    ["trace_id", "op", "status"],
                    "CREATE TABLE `traces` (`trace_id` VARCHAR(64), `op` VARCHAR(64), `status` VARCHAR(16))",
                    [("trace-ok-001", "chat.complete", "OK"), ("trace-err-002", "retrieve_policy", "ERROR")],
                )
            },
            "agentlens": {
                "settings": (
                    ["id", "val"],
                    "CREATE TABLE `settings` (`id` INT, `val` VARCHAR(64))",
                    [(1, "strict")],
                )
            },
        }
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir, dump_dir, dst_dir, fail_dir = root / "src", root / "dump", root / "dst", root / "fail"
            src_dir.mkdir()
            manifest = sm.export_databases(
                src_dir,
                dump_dir,
                expected_version_prefix="1.4.0",
                opener=lambda _: (None, FakeConn(src_store, "1.4.0-seekdb"), "1.4.0.post2"),
            )
            self.assertEqual(sorted(manifest["databases"].keys()), ["agentlens", "aivision", "signoz"])
            self.assertNotIn("generated_columns", manifest["databases"]["signoz"]["tables"]["traces"])

            # Pre-cutover failure leaves source intact
            fail_store: dict = {}
            with self.assertRaisesRegex(RuntimeError, "Simulated pre-cutover"):
                sm.import_databases(
                    dump_dir,
                    fail_dir,
                    src_dir,
                    expected_version_prefix="1.4.1",
                    fail_after_tables=1,
                    opener=lambda _: (None, FakeConn(fail_store, "1.4.1-seekdb"), "1.4.1.post3"),
                )
            self.assertEqual(len(src_store["signoz"]["traces"][2]), 2)

            # Successful import into empty target
            dst_store: dict = {}
            receipt = sm.import_databases(
                dump_dir,
                dst_dir,
                src_dir,
                expected_version_prefix="1.4.1",
                opener=lambda _: (None, FakeConn(dst_store, "1.4.1-seekdb"), "1.4.1.post3"),
            )
            self.assertEqual(receipt["source_package_version"], "1.4.0.post2")
            self.assertEqual(receipt["target_package_version"], "1.4.1.post3")
            self.assertEqual(receipt["databases"]["signoz"]["traces"]["row_count"], 2)


@unittest.skipUnless(
    os.environ.get("SEEKDB_OLD_PYTHON") and os.environ.get("SEEKDB_NEW_PYTHON"),
    "Set SEEKDB_OLD_PYTHON and SEEKDB_NEW_PYTHON to run pinned pylibseekdb rehearsal",
)
class SeekdbNativeRehearsalTests(unittest.TestCase):
    def test_real_pylibseekdb_140_to_141_logical_migration(self) -> None:
        old_py = os.environ["SEEKDB_OLD_PYTHON"]
        new_py = os.environ["SEEKDB_NEW_PYTHON"]
        script = str(Path(__file__).resolve().with_name("seekdb_migrate.py"))
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "seekdb-140"
            work_copy = root / "seekdb-140-work"
            dump_dir = root / "logical-dump"
            fail_dir = root / "seekdb-141-fail"
            dst_dir = root / "seekdb-141-target"
            nonempty_dir = root / "seekdb-nonempty"
            nonempty_dir.mkdir()
            (nonempty_dir / "sentinel").write_text("do-not-touch", encoding="utf-8")

            # Seed source instance with 1.4.0.post2 (account, project, settings, SpaceKey, 2 traces)
            seed_code = """
import json, sys, pylibseekdb
instance = pylibseekdb.open(db_dir=sys.argv[1])
conn = instance.connect()
cur = conn.cursor()
for db in ("aivision", "signoz", "agentlens"):
    cur.execute(f"CREATE DATABASE IF NOT EXISTS `{db}` DEFAULT CHARACTER SET utf8mb4")
cur.execute("USE `aivision`")
cur.execute("CREATE TABLE `accounts` (`id` INT PRIMARY KEY AUTO_INCREMENT, `email` VARCHAR(128))")
cur.execute("INSERT INTO `accounts` (`email`) VALUES ('admin@example.invalid')")
cur.execute("CREATE TABLE `projects` (`id` INT PRIMARY KEY AUTO_INCREMENT, `name` VARCHAR(128), `space_key` VARCHAR(128), `agent_mode` VARCHAR(64))")
cur.execute("INSERT INTO `projects` (`name`, `space_key`, `agent_mode`) VALUES ('demo-space', 'sk-orig-678', 'enhanced')")
cur.execute("USE `signoz`")
cur.execute("CREATE TABLE `traces` (`trace_id` VARCHAR(64) PRIMARY KEY, `operation_name` VARCHAR(128), `status` VARCHAR(32), `space_key` VARCHAR(128))")
cur.execute("INSERT INTO `traces` VALUES ('trace-ok-001', 'chat.complete', 'OK', 'sk-orig-678')")
cur.execute("INSERT INTO `traces` VALUES ('trace-err-002', 'retrieve_policy', 'ERROR', 'sk-orig-678')")
cur.execute("USE `agentlens`")
cur.execute("CREATE TABLE `diagnosis_rules` (`id` INT PRIMARY KEY AUTO_INCREMENT, `rule_name` VARCHAR(128))")
cur.execute("INSERT INTO `diagnosis_rules` (`rule_name`) VALUES ('tool-success')")
conn.commit()
import importlib.metadata
print(json.dumps({"version": importlib.metadata.version("pylibseekdb")}))
cur.close(); conn.close(); instance.close()
"""
            subprocess.run([old_py, "-c", seed_code, str(src_dir)], check=True)
            shutil.copytree(src_dir, work_copy)

            # Export with OLD engine from working copy (original untouched)
            export_res = subprocess.run(
                [
                    old_py, script, "export",
                    "--data-dir", str(work_copy),
                    "--export-dir", str(dump_dir),
                    "--expected-version", "1.4.0",
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(export_res.returncode, 0, f"export failed:\nSTDOUT: {export_res.stdout}\nSTDERR: {export_res.stderr}")
            export_manifest = json.loads(export_res.stdout)
            self.assertTrue(export_manifest["package_version"].startswith("1.4.0"))

            # Reject nonempty target with NEW engine
            bad_nonempty = subprocess.run(
                [
                    new_py, script, "import",
                    "--export-dir", str(dump_dir),
                    "--target-dir", str(nonempty_dir),
                    "--source-dir", str(src_dir),
                    "--expected-version", "1.4.1",
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(bad_nonempty.returncode, 0)
            self.assertIn("not empty", bad_nonempty.stderr)

            # Simulate pre-cutover import failure and confirm original 1.4.0 remains readable & writable
            fail_res = subprocess.run(
                [
                    new_py, script, "import",
                    "--export-dir", str(dump_dir),
                    "--target-dir", str(fail_dir),
                    "--source-dir", str(src_dir),
                    "--expected-version", "1.4.1",
                    "--fail-after-tables", "1",
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(fail_res.returncode, 0)
            self.assertIn("Simulated pre-cutover import failure after 1 table(s).", fail_res.stderr)
            orig_check = """
import json, sys, pylibseekdb
instance = pylibseekdb.open(db_dir=sys.argv[1])
conn = instance.connect(); cur = conn.cursor()
cur.execute("USE `signoz`")
cur.execute("SELECT `trace_id`, `operation_name`, `status` FROM `traces` ORDER BY `trace_id`")
rows = cur.fetchall()
cur.execute("INSERT INTO `traces` VALUES ('rollback-check', 'probe', 'OK', 'sk-orig-678')")
conn.commit()
cur.execute("SELECT COUNT(*) FROM `traces` WHERE trace_id = 'rollback-check'")
assert int(cur.fetchone()[0]) == 1
print(json.dumps(rows))
cur.close(); conn.close(); instance.close()
"""
            orig_rows = json.loads(
                subprocess.run([old_py, "-c", orig_check, str(src_dir)], check=True, capture_output=True, text=True).stdout
            )
            self.assertEqual(orig_rows, [
                ["trace-err-002", "retrieve_policy", "ERROR"],
                ["trace-ok-001", "chat.complete", "OK"],
            ])

            # Real logical import into empty target with NEW engine (1.4.1.post3)
            import_res = subprocess.run(
                [
                    new_py, script, "import",
                    "--export-dir", str(dump_dir),
                    "--target-dir", str(dst_dir),
                    "--source-dir", str(src_dir),
                    "--expected-version", "1.4.1",
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(import_res.returncode, 0, f"import failed:\nSTDOUT: {import_res.stdout}\nSTDERR: {import_res.stderr}")
            receipt = json.loads(import_res.stdout)
            self.assertTrue(receipt["target_package_version"].startswith("1.4.1"))
            self.assertEqual(receipt["databases"]["signoz"]["traces"]["row_count"], 2)

            # Write third trace with original SpaceKey, close, reopen, verify account/project/settings/3 traces
            write_third = """
import json, sys, pylibseekdb
instance = pylibseekdb.open(db_dir=sys.argv[1])
conn = instance.connect(); cur = conn.cursor()
cur.execute("USE `aivision`")
cur.execute("SELECT `space_key`, `agent_mode` FROM `projects` LIMIT 1")
space_key, agent_mode = cur.fetchone()
assert space_key == "sk-orig-678" and agent_mode == "enhanced"
cur.execute("USE `signoz`")
cur.execute(f"INSERT INTO `traces` VALUES ('trace-post-003', 'verify.cutover', 'OK', '{space_key}')")
conn.commit()
cur.close(); conn.close(); instance.close()
"""
            subprocess.run([new_py, "-c", write_third, str(dst_dir)], check=True)
            reopen_verify = """
import json, sys, pylibseekdb
instance = pylibseekdb.open(db_dir=sys.argv[1])
conn = instance.connect(); cur = conn.cursor()
cur.execute("USE `aivision`")
cur.execute("SELECT `email` FROM `accounts`")
email = cur.fetchone()[0]
cur.execute("SELECT `name`, `space_key`, `agent_mode` FROM `projects`")
project = list(cur.fetchone())
cur.execute("USE `signoz`")
cur.execute("SELECT `trace_id`, `operation_name`, `status` FROM `traces` ORDER BY `trace_id`")
traces = [list(r) for r in cur.fetchall()]
print(json.dumps({"email": email, "project": project, "traces": traces}))
cur.close(); conn.close(); instance.close()
"""
            final_state = json.loads(
                subprocess.run([new_py, "-c", reopen_verify, str(dst_dir)], check=True, capture_output=True, text=True).stdout
            )
            self.assertEqual(final_state["email"], "admin@example.invalid")
            self.assertEqual(final_state["project"], ["demo-space", "sk-orig-678", "enhanced"])
            self.assertEqual(
                final_state["traces"],
                [
                    ["trace-err-002", "retrieve_policy", "ERROR"],
                    ["trace-ok-001", "chat.complete", "OK"],
                    ["trace-post-003", "verify.cutover", "OK"],
                ],
            )
            if os.environ.get("SEEKDB_RECEIPT_PATH"):
                Path(os.environ["SEEKDB_RECEIPT_PATH"]).write_text(
                    json.dumps({"export": export_manifest, "import": receipt, "post_reopen": final_state}, indent=2) + "\n",
                    encoding="utf-8",
                )


if __name__ == "__main__":
    unittest.main()
