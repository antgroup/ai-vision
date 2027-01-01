#!/usr/bin/env python3
"""Logical export, import, and verification for seekdb Personal Edition migrations.

This helper uses only the Python standard library and the active environment's
``pylibseekdb`` package so the source engine exports from a working copy while
the target engine imports into a separate, empty directory without ever opening
the source directory or its physical copy.
"""

from __future__ import annotations

import argparse
import base64
from contextlib import ExitStack, contextmanager
from datetime import date, datetime, time as dt_time
from decimal import Decimal
import hashlib
import importlib.metadata
import json
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable


MIGRATION_DATABASES = ("aivision", "signoz", "agentlens")
MIGRATION_FORMAT_VERSION = 1
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_]+$")


def quote_ident(name: str) -> str:
    if not IDENTIFIER_RE.fullmatch(name):
        raise ValueError(f"Unsupported SQL identifier: {name!r}")
    return f"`{name}`"


def assert_distinct_paths(source_dir: Path, target_dir: Path) -> None:
    """Reject target paths equal to, inside, or containing the source directory."""
    src = source_dir.resolve()
    dst = target_dir.resolve()
    if src == dst or src in dst.parents or dst in src.parents:
        raise ValueError(
            f"Target seekdb directory ({dst}) must be disjoint from source ({src}); "
            "refusing to open the source directory or its copy with the target engine."
        )


def ensure_empty_target(target_dir: Path) -> None:
    """Ensure the migration target directory is absent or completely empty."""
    if target_dir.is_symlink():
        raise ValueError(f"Target seekdb directory must not be a symlink: {target_dir}")
    if target_dir.exists():
        if not target_dir.is_dir():
            raise ValueError(f"Target seekdb path is not a directory: {target_dir}")
        if any(target_dir.iterdir()):
            raise ValueError(
                f"Target seekdb directory is not empty: {target_dir}. Refusing to overwrite."
            )
    else:
        target_dir.mkdir(parents=True, mode=0o700)


def encode_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return {"__t__": "float", "v": repr(value)}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"__t__": "bytes", "v": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, Decimal):
        return {"__t__": "decimal", "v": str(value)}
    if isinstance(value, datetime):
        return {"__t__": "datetime", "v": value.isoformat(sep=" ")}
    if isinstance(value, date):
        return {"__t__": "date", "v": value.isoformat()}
    if isinstance(value, dt_time):
        return {"__t__": "time", "v": value.isoformat()}
    return {"__t__": "str", "v": str(value)}


def decode_value(value: Any) -> Any:
    if not isinstance(value, dict) or "__t__" not in value:
        return value
    kind = value["__t__"]
    raw = value["v"]
    if kind == "float":
        return float(raw)
    if kind == "bytes":
        return base64.b64decode(raw.encode("ascii"))
    if kind == "decimal":
        return Decimal(raw)
    if kind == "datetime":
        return datetime.fromisoformat(raw)
    if kind == "date":
        return date.fromisoformat(raw)
    if kind == "time":
        return dt_time.fromisoformat(raw)
    return raw


def canonical_row_digest(rows: list[list[Any]]) -> str:
    encoded = [json.dumps(row, sort_keys=True, separators=(",", ":")) for row in rows]
    encoded.sort()
    digest = hashlib.sha256()
    for line in encoded:
        digest.update(line.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def sql_literal(value: Any) -> str:
    """Format a typed Python value as a safe MySQL/seekdb SQL literal."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "X'" + bytes(value).hex() + "'"
    if isinstance(value, datetime):
        return "'" + value.isoformat(sep=" ") + "'"
    if isinstance(value, (date, dt_time)):
        return "'" + value.isoformat() + "'"
    text = str(value)
    escaped = (
        text.replace("\\", "\\\\")
        .replace("\x00", "\\0")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("'", "\\'")
        .replace('"', '\\"')
        .replace("\x1a", "\\Z")
    )
    return "'" + escaped + "'"


def normalize_create_sql(create_sql: str) -> str:
    """Remove engine-version-specific table compression clauses (e.g. zstd_1.3.8 in 1.4.0)."""
    return re.sub(r"\s+COMPRESSION\s*=\s*'zstd_1\.3\.8'", "", create_sql, flags=re.IGNORECASE)


def _extract_auto_increment(create_sql: str) -> int | None:
    match = re.search(r"\bAUTO_INCREMENT\s*=\s*(\d+)", create_sql, flags=re.IGNORECASE)
    return int(match.group(1)) if match else None


def _check_version(version: str, expected: str | None) -> None:
    if expected and version != expected and not version.startswith(expected + "."):
        raise ValueError(f"Expected pylibseekdb {expected}, got {version}")


def _default_open_seekdb(data_dir: Path, expected: str | None = None) -> tuple[Any, Any, str]:
    # A mismatched engine can alter the storage format just by opening a working copy.
    pkg_version = importlib.metadata.version("pylibseekdb")
    _check_version(pkg_version, expected)
    import pylibseekdb  # type: ignore[import-not-found]

    instance = pylibseekdb.open(db_dir=str(data_dir))
    try:
        return instance, instance.connect(), pkg_version
    except BaseException:
        instance.close()
        raise


@contextmanager
def _session(opener, directory: Path, expected: str | None = None):
    # Keep the instance alive until its connection and cursor have closed.
    with ExitStack() as stack:
        if opener is _default_open_seekdb:
            instance, conn, version = _default_open_seekdb(directory, expected)
        else:
            instance, conn, version = opener(directory)
        if instance is not None:
            stack.callback(instance.close)
        stack.callback(conn.close)
        # An injected opener supplies its own version, independent of the host install.
        _check_version(version, expected)
        cursor = conn.cursor()
        stack.callback(cursor.close)
        cursor.execute("SET SESSION time_zone = '+00:00'")
        yield conn, cursor, version


def _query_all(cursor: Any, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    if params:
        cursor.execute(sql, params)
    else:
        cursor.execute(sql)
    rows = cursor.fetchall()
    return [tuple(r) for r in rows] if rows else []


def _server_version(cursor: Any) -> str:
    rows = _query_all(cursor, "SELECT VERSION()")
    return str(rows[0][0]) if rows and rows[0] else "unknown"


def _list_databases(cursor: Any) -> set[str]:
    return {str(row[0]) for row in _query_all(cursor, "SHOW DATABASES")}


def _table_columns(cursor: Any, db_name: str, table: str) -> tuple[list[str], list[str]]:
    rows = _query_all(cursor, f"SHOW COLUMNS FROM {quote_ident(db_name)}.{quote_ident(table)}")
    # SigNoz stores computed projections. Retain them in SELECT and in the
    # digest, but let the destination engine compute them from the original DDL.
    generated = [
        str(row[0]) for row in rows
        if len(row) >= 6 and re.search(r"\b(?:STORED|VIRTUAL)\s+GENERATED\b", str(row[5]), re.I)
    ]
    return [str(row[0]) for row in rows], generated


def _list_tables(cursor: Any, db_name: str) -> list[str]:
    cursor.execute(f"USE {quote_ident(db_name)}")
    rows = _query_all(cursor, "SHOW FULL TABLES")
    if any(len(row) < 2 or str(row[1]).upper() != "BASE TABLE" for row in rows):
        raise ValueError(f"Cannot migrate a non-table object in {db_name}")
    return sorted(str(row[0]) for row in rows)


def export_databases(
    data_dir: Path,
    export_dir: Path,
    *,
    databases: tuple[str, ...] = MIGRATION_DATABASES,
    expected_version_prefix: str | None = None,
    opener: Callable[[Path], tuple[Any, Any, str]] = _default_open_seekdb,
    allow_missing_db: bool = False,
) -> dict[str, Any]:
    started = time.monotonic()
    export_dir.mkdir(parents=True, exist_ok=True)
    if opener is _default_open_seekdb and not expected_version_prefix:
        expected_version_prefix = "1.4.0.post2"
    with _session(opener, data_dir, expected_version_prefix) as (conn, cursor, pkg_version):
        srv_version = _server_version(cursor)
        existing_dbs = _list_databases(cursor)
        manifest_dbs: dict[str, Any] = {}
        for db_name in databases:
            if db_name not in existing_dbs:
                if allow_missing_db:
                    continue
                raise ValueError(f"Required database {db_name!r} is missing from source seekdb.")
            db_dir = export_dir / db_name
            db_dir.mkdir(parents=True, exist_ok=True)
            tables_meta: dict[str, Any] = {}
            for table in _list_tables(cursor, db_name):
                ddl_rows = _query_all(
                    cursor, f"SHOW CREATE TABLE {quote_ident(db_name)}.{quote_ident(table)}"
                )
                create_sql = str(ddl_rows[0][1])
                columns, generated = _table_columns(cursor, db_name, table)
                col_list = ", ".join(quote_ident(c) for c in columns)
                cursor.execute(
                    f"SELECT {col_list} FROM {quote_ident(db_name)}.{quote_ident(table)}"
                )
                raw_rows = cursor.fetchall() or []
                encoded_rows = [[encode_value(cell) for cell in row] for row in raw_rows]
                row_path = db_dir / f"{table}.jsonl"
                with row_path.open("w", encoding="utf-8") as handle:
                    for row in encoded_rows:
                        handle.write(json.dumps(row, separators=(",", ":")) + "\n")
                tables_meta[table] = {
                    "create_sql": create_sql,
                    "columns": columns,
                    **({"generated_columns": generated} if generated else {}),
                    "row_count": len(encoded_rows),
                    "row_sha256": canonical_row_digest(encoded_rows),
                    "next_auto_increment": _extract_auto_increment(create_sql),
                    "data_file": f"{db_name}/{table}.jsonl",
                }
            manifest_dbs[db_name] = {"tables": tables_meta}

        manifest: dict[str, Any] = {
            "format_version": MIGRATION_FORMAT_VERSION,
            "package_version": pkg_version,
            "server_version": srv_version,
            "databases": manifest_dbs,
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
        (export_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return manifest


def _verify_loaded_databases(
    cursor: Any, manifest: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    summary: dict[str, dict[str, Any]] = {}
    existing_dbs = _list_databases(cursor)
    for db_name, db_spec in manifest["databases"].items():
        if db_name not in existing_dbs:
            raise ValueError(f"Target database {db_name!r} missing after import.")
        expected_tables = sorted(db_spec["tables"].keys())
        actual_tables = _list_tables(cursor, db_name)
        if actual_tables != expected_tables:
            raise ValueError(
                f"Schema table mismatch in {db_name}: got {actual_tables}, want {expected_tables}"
            )
        db_summary: dict[str, Any] = {}
        for table in expected_tables:
            spec = db_spec["tables"][table]
            columns, generated = _table_columns(cursor, db_name, table)
            if generated != spec.get("generated_columns", []):
                raise ValueError(f"Generated column mismatch in {db_name}.{table}")
            if columns != spec["columns"]:
                raise ValueError(
                    f"Column mismatch in {db_name}.{table}: got {columns}, want {spec['columns']}"
                )
            col_list = ", ".join(quote_ident(c) for c in columns)
            cursor.execute(
                f"SELECT {col_list} FROM {quote_ident(db_name)}.{quote_ident(table)}"
            )
            raw_rows = cursor.fetchall() or []
            encoded_rows = [[encode_value(cell) for cell in row] for row in raw_rows]
            if len(encoded_rows) != spec["row_count"]:
                raise ValueError(
                    f"Row count mismatch in {db_name}.{table}: "
                    f"got {len(encoded_rows)}, want {spec['row_count']}"
                )
            actual_sha = canonical_row_digest(encoded_rows)
            if actual_sha != spec["row_sha256"]:
                raise ValueError(
                    f"Row digest mismatch in {db_name}.{table}: got {actual_sha}, want {spec['row_sha256']}"
                )
            db_summary[table] = {"row_count": len(encoded_rows), "row_sha256": actual_sha}
        summary[db_name] = db_summary
    return summary


def import_databases(
    export_dir: Path,
    target_dir: Path,
    source_dir: Path,
    *,
    expected_version_prefix: str | None = None,
    fail_after_tables: int | None = None,
    opener: Callable[[Path], tuple[Any, Any, str]] = _default_open_seekdb,
) -> dict[str, Any]:
    started = time.monotonic()
    assert_distinct_paths(source_dir, target_dir)
    ensure_empty_target(target_dir)

    manifest_path = export_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("format_version") != MIGRATION_FORMAT_VERSION:
        raise ValueError(f"Unsupported export format version: {manifest.get('format_version')}")

    if opener is _default_open_seekdb and not expected_version_prefix:
        expected_version_prefix = "1.4.1.post3"
    with _session(opener, target_dir, expected_version_prefix) as (conn, cursor, pkg_version):
        loaded_tables = 0
        srv_version = _server_version(cursor)
        cursor.execute("SET SESSION sql_mode = CONCAT_WS(',', NULLIF(@@sql_mode, ''), 'NO_AUTO_VALUE_ON_ZERO')")
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
        for db_name, db_spec in manifest["databases"].items():
            cursor.execute(
                f"CREATE DATABASE IF NOT EXISTS {quote_ident(db_name)} "
                "DEFAULT CHARACTER SET utf8mb4"
            )
            cursor.execute(f"USE {quote_ident(db_name)}")
            for table, spec in sorted(db_spec["tables"].items()):
                cursor.execute(normalize_create_sql(spec["create_sql"]))
                columns = spec["columns"]
                data_path = export_dir / spec["data_file"]
                lines = [
                    line for line in data_path.read_text(encoding="utf-8").splitlines() if line
                ]
                if lines:
                    # Earlier v1 exports rejected generated columns, so absent
                    # metadata means every column was writable.
                    generated = set(spec.get("generated_columns", []))
                    writable = [i for i, column in enumerate(columns) if column not in generated]
                    col_list = ", ".join(quote_ident(columns[i]) for i in writable)
                    for line in lines:
                        values = json.loads(line)
                        if len(values) != len(columns):
                            raise ValueError(f"Row width mismatch in {db_name}.{table}")
                        literals = ", ".join(sql_literal(decode_value(values[i])) for i in writable)
                        insert_sql = (
                            f"INSERT INTO {quote_ident(db_name)}.{quote_ident(table)} "
                            f"({col_list}) VALUES ({literals})"
                        )
                        cursor.execute(insert_sql)
                next_id = spec.get("next_auto_increment")
                if isinstance(next_id, int) and next_id > 0:
                    cursor.execute(
                        f"ALTER TABLE {quote_ident(db_name)}.{quote_ident(table)} "
                        f"AUTO_INCREMENT = {next_id}"
                    )
                if hasattr(conn, "commit"):
                    conn.commit()
                loaded_tables += 1
                if fail_after_tables is not None and loaded_tables >= fail_after_tables:
                    raise RuntimeError(
                        f"Simulated pre-cutover import failure after {loaded_tables} table(s)."
                    )
        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
        verified = _verify_loaded_databases(cursor, manifest)
        return {
            "source_package_version": manifest.get("package_version"),
            "source_server_version": manifest.get("server_version"),
            "target_package_version": pkg_version,
            "target_server_version": srv_version,
            "databases": verified,
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }


def verify_databases(
    target_dir: Path,
    manifest_path: Path,
    *,
    opener: Callable[[Path], tuple[Any, Any, str]] = _default_open_seekdb,
) -> dict[str, Any]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    with _session(opener, target_dir) as (conn, cursor, pkg_version):
        srv_version = _server_version(cursor)
        verified = _verify_loaded_databases(cursor, manifest)
        return {
            "package_version": pkg_version,
            "server_version": srv_version,
            "databases": verified,
        }


def _write_receipt(path: Path | None, payload: dict[str, Any]) -> None:
    if path is None:
        return
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    exp = sub.add_parser("export", help="Export aivision, signoz and agentlens logically.")
    exp.add_argument("--data-dir", type=Path, required=True)
    exp.add_argument("--export-dir", type=Path, required=True)
    exp.add_argument("--expected-version", default=None)
    exp.add_argument("--allow-missing-db", action="store_true")
    exp.add_argument("--receipt", type=Path, default=None)

    imp = sub.add_parser("import", help="Import logical dump into a separate empty target.")
    imp.add_argument("--export-dir", type=Path, required=True)
    imp.add_argument("--target-dir", type=Path, required=True)
    imp.add_argument("--source-dir", type=Path, required=True)
    imp.add_argument("--expected-version", default=None)
    imp.add_argument("--fail-after-tables", type=int, default=None)
    imp.add_argument("--receipt", type=Path, default=None)

    ver = sub.add_parser("verify", help="Verify schemas, row counts and digests against manifest.")
    ver.add_argument("--data-dir", type=Path, required=True)
    ver.add_argument("--manifest", type=Path, required=True)
    ver.add_argument("--receipt", type=Path, default=None)

    args = parser.parse_args(argv)
    if args.command == "export":
        result = export_databases(
            args.data_dir,
            args.export_dir,
            expected_version_prefix=args.expected_version,
            allow_missing_db=args.allow_missing_db,
        )
    elif args.command == "import":
        result = import_databases(
            args.export_dir,
            args.target_dir,
            args.source_dir,
            expected_version_prefix=args.expected_version,
            fail_after_tables=args.fail_after_tables,
        )
    else:
        result = verify_databases(args.data_dir, args.manifest)
    _write_receipt(args.receipt, result)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
