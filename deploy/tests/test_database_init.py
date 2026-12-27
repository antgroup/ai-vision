"""Check shared SQL initialization deadlines and credential failure behavior."""
import importlib.util
import contextlib
import io
import os
from pathlib import Path
import types
import unittest
from unittest.mock import MagicMock, patch


class OperationalError(Exception):
    pass


class DatabaseInitializationTests(unittest.TestCase):
    def setUp(self):
        self.driver = types.SimpleNamespace(
            connect=MagicMock(),
            err=types.SimpleNamespace(OperationalError=OperationalError),
        )
        source = Path(__file__).resolve().parents[1] / "bootstrap/database-init.py"
        spec = importlib.util.spec_from_file_location("aivision_database_init", source)
        self.module = importlib.util.module_from_spec(spec)
        with patch.dict("sys.modules", {"pymysql": self.driver}):
            spec.loader.exec_module(self.module)
        self.environment = patch.dict(os.environ, {
            "OB_HOST": "database.invalid", "OB_HOST_PORT": "2881",
            "OB_USER": "root", "OB_TENANT_PASSWORD": "private_fixture_password",
            "OB_ATTEMPTS": "2",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_success_uses_bounded_connection_and_query_io(self):
        connection = self.driver.connect.return_value
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [("OceanBase seekdb",), ("ob_compatibility_mode", "MYSQL")]
        self.module.main()
        options = self.driver.connect.call_args.kwargs
        self.assertEqual({key: options[key] for key in ("connect_timeout", "read_timeout", "write_timeout")},
                         {"connect_timeout": 30, "read_timeout": 30, "write_timeout": 30})
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(sum(statement.startswith("CREATE DATABASE IF NOT EXISTS") for statement in statements), 3)

    def test_wrong_credentials_fail_without_retry_or_secret_output(self):
        self.driver.connect.side_effect = OperationalError(1045, "private_fixture_password")
        with patch.object(self.module.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "configured credentials") as raised:
                self.module.main()
        self.assertNotIn("private_fixture_password", str(raised.exception))
        self.assertEqual(self.driver.connect.call_count, 1)
        sleep.assert_not_called()

    def test_imported_native_entrypoint_preserves_sanitized_failures(self):
        self.driver.connect.side_effect = ValueError("private_fixture_password")
        output = io.StringIO()
        with contextlib.redirect_stderr(output), self.assertRaises(SystemExit) as raised:
            self.module.cli_main()
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("ValueError", output.getvalue())
        self.assertNotIn("private_fixture_password", output.getvalue())

    def test_deferred_connection_failures_report_prewrite(self):
        for sql_code in (2003, 1045):
            with self.subTest(sql_code=sql_code):
                self.driver.connect.side_effect = OperationalError(sql_code, "private_fixture_password")
                output = io.StringIO()
                with patch.dict(os.environ, {"AIVISION_DEFERRED_PROBE_PROTOCOL": "1"}), patch.object(self.module.time, "sleep"):
                    with contextlib.redirect_stderr(output), self.assertRaises(SystemExit) as raised:
                        self.module.cli_main()
                self.assertEqual(raised.exception.code, 42)
                self.assertTrue(output.getvalue().endswith("AIVISION_DATABASE_PROBE_PREWRITE_V1\n"))
                self.assertIn(f"SQL {sql_code}", output.getvalue())
                self.assertNotIn("private_fixture_password", output.getvalue())

    def test_deferred_result_tracks_first_possible_write(self):
        for name, rows, write_failure, expected in (
            ("wrong engine", [("MySQL",)], False, 42),
            ("wrong mode", [("OceanBase",), ("ob_compatibility_mode", "ORACLE")], False, 42),
            ("DDL may have executed", [("OceanBase",), None], True, 1),
        ):
            with self.subTest(name=name):
                cursor = self.driver.connect.return_value.cursor.return_value.__enter__.return_value
                cursor.reset_mock()
                cursor.fetchone.side_effect = rows
                def execute(sql):
                    if write_failure and sql.startswith("CREATE DATABASE"):
                        raise OperationalError(1045, "private_fixture_password")
                cursor.execute.side_effect = execute
                output = io.StringIO()
                with patch.dict(os.environ, {"AIVISION_DEFERRED_PROBE_PROTOCOL": "1"}):
                    with contextlib.redirect_stderr(output), self.assertRaises(SystemExit) as raised:
                        self.module.cli_main()
                statements = [call.args[0] for call in cursor.execute.call_args_list]
                self.assertEqual(any(s.startswith("CREATE DATABASE") for s in statements), write_failure)
                self.assertEqual(raised.exception.code, expected)
                self.assertEqual("AIVISION_DATABASE_PROBE_PREWRITE_V1" in output.getvalue(), not write_failure)
                self.assertEqual("AIVISION_DATABASE_PROBE_WRITE_POSSIBLE_V1" in output.getvalue(), write_failure)
                self.assertNotIn("private_fixture_password", output.getvalue())


if __name__ == "__main__":
    unittest.main()
