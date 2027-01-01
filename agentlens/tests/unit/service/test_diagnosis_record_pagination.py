"""Tests for SQL-pushed diagnosis record dedup, filtering, and pagination beyond 50k rows."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.pool import StaticPool

from agentlens.domain.diagnosis_record import DiagnosisRecord, Execution, Metric
from agentlens.domain.enums import ReviewStatus, TargetType, Verdict
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.infra.signoz.dialect import (
    FlatColumnDialect,
    SignozObDialect,
    period_to_unix_nano,
)
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.service import diagnosis_record_store as store_module
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.web.deps import get_diagnoser_table, get_record_store
from agentlens.web.routes.diagnosis_record import router

_FLAT_COLUMNS = (
    "name",
    "period",
    "attributes.uuid",
    "attributes.task_uuid",
    "attributes.job_uuid",
    "attributes.diagnoser_uuid",
    "attributes.diagnoser_version",
    "attributes.target_type",
    "attributes.target_id",
    "attributes.owner_id",
    "attributes.exp_ver_id",
    "attributes.model",
    "attributes.verdict",
    "attributes.review_status",
    "attributes.summary",
    "attributes.reviewed_at",
    "attributes.diagnosed_at",
    "attributes.target_created_at",
    "attributes.attempt",
    "attributes.record.body",
)


class _RecordingSqliteReader:
    """Real SQLite executor over FlatColumnDialect tracking SQL and row counts."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.queries: list[tuple[str, dict[str, Any] | None, int]] = []

    def query(
        self,
        sql: str,
        *,
        log_sql: bool = True,
        parameters: dict[str, Any] | None = None,
        preserve_attribute_types: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        rows = [dict(row) for row in self._conn.execute(sql, parameters or {})]
        self.queries.append((sql, parameters, len(rows)))
        return rows


def _create_flat_sqlite_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    col_defs = ", ".join(
        f"`{col}` INTEGER" if col == "attributes.attempt" else f"`{col}` TEXT"
        for col in _FLAT_COLUMNS
    )
    conn.execute(f"CREATE TABLE agentlens_trace ({col_defs})")
    conn.execute(
        "CREATE INDEX idx_trace_job_uuid ON agentlens_trace "
        "(`name`, `attributes.job_uuid`, `attributes.uuid`)"
    )
    return conn


def _parse_json_key(path: Any) -> str | None:
    if not isinstance(path, str):
        return None
    if path.startswith('$."') and path.endswith('"'):
        return path[3:-1].replace('\\"', '"').replace("\\\\", "\\")
    if path.startswith("$."):
        return path[2:]
    return None


def _parse_offset_seconds(offset_text: str) -> int:
    sign = 1 if offset_text[0] == "+" else -1
    hours, minutes = offset_text[1:].split(":", 1)
    return sign * (int(hours) * 3600 + int(minutes) * 60)


def _register_mysql_ob_udfs(dbapi_conn: Any, _connection_record: Any) -> None:
    """Register OceanBase/MySQL-faithful JSON and datetime UDFs on SQLite.

    Critically, JSON_EXTRACT returns JSON text 'null' for JSON null (and SQL NULL for
    missing keys), so JSON_UNQUOTE(JSON_EXTRACT(..., null)) returns 'null' just like
    MySQL 8.0 / OceanBase while JSON_VALUE returns SQL NULL for both.
    """

    def _json_extract(doc: Any, path: Any) -> Any:
        if doc is None or path is None:
            return None
        key = _parse_json_key(path)
        if key is None:
            return None
        try:
            parsed = json.loads(doc) if isinstance(doc, (str, bytes)) else doc
        except ValueError:
            return None
        if not isinstance(parsed, dict) or key not in parsed:
            return None
        val = parsed[key]
        if val is None:
            return "null"
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, (int, float)):
            return str(val)
        return json.dumps(val, ensure_ascii=False)

    def _json_unquote(value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
                try:
                    decoded = json.loads(value)
                    if isinstance(decoded, str):
                        return decoded
                except ValueError:
                    pass
            return value
        return str(value)

    def _json_value(doc: Any, path: Any) -> Any:
        if doc is None or path is None:
            return None
        key = _parse_json_key(path)
        if key is None:
            return None
        try:
            parsed = json.loads(doc) if isinstance(doc, (str, bytes)) else doc
        except ValueError:
            return None
        if not isinstance(parsed, dict):
            return None
        val = parsed.get(key)
        if val is None:
            return None
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, (int, float)):
            return str(val)
        if isinstance(val, str):
            return val
        return None

    def _timestamp(dt_text: Any, add_text: Any) -> str | None:
        if dt_text is None or dt_text == "":
            return None
        try:
            parsed = datetime.fromisoformat(str(dt_text).strip())
        except ValueError:
            return None
        if add_text and str(add_text) != "00:00:00.000000":
            return None
        return parsed.isoformat(sep=" ", timespec="microseconds")

    def _convert_tz(dt_text: Any, from_tz: Any, to_tz: Any) -> str | None:
        if dt_text is None or from_tz is None or to_tz is None:
            return None
        try:
            parsed = datetime.fromisoformat(str(dt_text).strip())
            delta = _parse_offset_seconds(str(to_tz)) - _parse_offset_seconds(str(from_tz))
        except ValueError:
            return None
        return (parsed + timedelta(seconds=delta)).isoformat(sep=" ", timespec="microseconds")

    def _now() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _utc_timestamp() -> str:
        return datetime.now(UTC).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")

    def _timediff(left: Any, right: Any) -> str | None:
        if left is None or right is None:
            return None
        diff = int(
            (datetime.fromisoformat(str(left)) - datetime.fromisoformat(str(right))).total_seconds()
        )
        sign = "-" if diff < 0 else ""
        rem = abs(diff)
        hours, rem = divmod(rem, 3600)
        minutes, seconds = divmod(rem, 60)
        return f"{sign}{hours:02d}:{minutes:02d}:{seconds:02d}"

    def _subtime(dt_text: Any, diff_text: Any) -> str | None:
        if dt_text is None or diff_text is None:
            return None
        text_val = str(diff_text).strip()
        sign = -1 if text_val.startswith("-") else 1
        if text_val[0] in "+-":
            text_val = text_val[1:]
        hours, minutes, seconds = text_val.split(":")
        delta = sign * (int(hours) * 3600 + int(minutes) * 60 + float(seconds))
        parsed = datetime.fromisoformat(str(dt_text).strip())
        return (parsed - timedelta(seconds=delta)).isoformat(sep=" ", timespec="microseconds")

    dbapi_conn.create_function("JSON_EXTRACT", 2, _json_extract)
    dbapi_conn.create_function("JSON_UNQUOTE", 1, _json_unquote)
    dbapi_conn.create_function("JSON_VALUE", 2, _json_value)
    dbapi_conn.create_function("TIMESTAMP", 2, _timestamp)
    dbapi_conn.create_function("CONVERT_TZ", 3, _convert_tz)
    dbapi_conn.create_function("NOW", 0, _now)
    dbapi_conn.create_function("UTC_TIMESTAMP", 0, _utc_timestamp)
    dbapi_conn.create_function("TIMEDIFF", 2, _timediff)
    dbapi_conn.create_function("SUBTIME", 2, _subtime)


def _create_ob_sqlite_engine():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    event.listen(engine, "connect", _register_mysql_ob_udfs)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE signoz_traces (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    org_id TEXT NOT NULL,
                    space_id TEXT,
                    span_name TEXT NOT NULL,
                    `timestamp` INTEGER NOT NULL,
                    attributes TEXT NOT NULL
                )
                """
            )
        )
        conn.execute(
            text("CREATE INDEX idx_ob_org_span ON signoz_traces (org_id, span_name, `timestamp`)")
        )
    return engine


def _body_json(
    *,
    uuid: str,
    job_uuid: str,
    task_uuid: str = "t-1",
    diagnoser_uuid: str = "dg-1",
    diagnoser_version: str = "v1",
    target_id: str,
    space_uuid: str = "space-1",
    category: str | None = None,
) -> str:
    snapshot: dict[str, Any] = {}
    if category is not None:
        snapshot = {
            "schema_version": 3,
            "score_policy_version": "lightweight-v1",
            "diagnoser_definition": {
                "uuid": diagnoser_uuid,
                "key": f"{category}-check",
                "name": f"{category.title()} check",
                "category": category,
                "weight": 1,
                "score_role": "quality",
                "metrics": [{"name": "m1", "desc": "Metric 1"}],
                "version": diagnoser_version,
                "revision": "1.0.0",
                "digest": "a" * 64,
            },
        }
    return json.dumps(
        {
            "uuid": uuid,
            "task_uuid": task_uuid,
            "job_uuid": job_uuid,
            "diagnoser_uuid": diagnoser_uuid,
            "diagnoser_version": diagnoser_version,
            "target_type": "trace",
            "target_id": target_id,
            "space_uuid": space_uuid,
            "trace_snapshot": snapshot,
        }
    )


def test_generated_sql_pushes_dedup_review_filter_tiebreak_and_bounded_paging():
    class CaptureReader:
        def __init__(self) -> None:
            self.sql = ""
            self.parameters: dict[str, Any] | None = None

        def query(self, sql: str, *, parameters: dict[str, Any] | None = None):
            self.sql = sql
            self.parameters = parameters
            return []

    ob_reader = CaptureReader()
    ob_store = DiagnosisRecordStore(
        ob_reader,
        InMemoryAntcollectorClient(),
        table="signoz_traces",
        dialect=SignozObDialect(org_id="org-main"),
    )
    ob_store.query_record_list(
        job_uuid=["j-1", "j-2"],
        review_status="pending",
        keyword="TimeOut_50%",
        limit=50,
        offset=0,
        sort_by="diagnosed_at",
        sort_order="desc",
        task_uuid="t-1",
    )
    sql = ob_reader.sql
    assert "LIMIT 50000" not in sql
    assert "record.body" not in sql
    assert "ROW_NUMBER() OVER (" in sql
    assert "PARTITION BY JSON_UNQUOTE(JSON_EXTRACT(`attributes`, '$.\"uuid\"'))" in sql
    expected_attempt = (
        "COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT(`attributes`, "
        "'$.\"attempt\"')) AS SIGNED), 0) DESC"
    )
    assert expected_attempt in sql
    assert "`timestamp` DESC" in sql
    assert "IN ('confirmed', 'falsePositive') THEN 2" in sql
    assert "IN ('cannotJudge', 'skipped') THEN 1" in sql
    assert "COUNT(*) OVER () AS `_total_count`" in sql
    assert "LIMIT 50 OFFSET 0" in sql
    assert "`org_id` = :org_id" in sql
    assert "CONVERT_TZ(" in sql
    assert "JSON_VALUE(`attributes`, '$.\"diagnosed_at\"') AS `attributes.diagnosed_at`" in sql
    assert "JSON_VALUE(`attributes`, '$.\"reviewed_at\"') AS `attributes.reviewed_at`" in sql
    assert (
        "CASE WHEN `attributes.diagnosed_at` IS NULL OR `attributes.diagnosed_at` = '' "
        "THEN 1 ELSE 0 END ASC"
    ) in sql
    assert "`attributes.uuid` ASC, `attributes.job_uuid` ASC" in sql

    # Authoritative version selection (_deduped) MUST happen BEFORE review_status/keyword filters.
    dedup_boundary = sql.index(") AS `_deduped`")
    inner_sql = sql[:dedup_boundary]
    outer_sql = sql[dedup_boundary:]
    assert "`attributes.review_status` = 'pending'" not in inner_sql
    assert "`_rn` = 1" in outer_sql
    assert "`attributes.review_status` = 'pending'" in outer_sql
    assert "LIKE :keyword_pattern ESCAPE '!'" in outer_sql
    assert ob_reader.parameters == {
        "org_id": "org-main",
        "keyword_pattern": "%timeout!_50!%%",
    }


def test_complete_deduplicated_pagination_with_60000_logical_and_40000_reviews():
    """Issue #675 scale test: 60,000 logical records + 40,000 appended reviews (100,000 rows)."""
    logical_count = 60_000
    review_count = 40_000
    jobs = ("j-1", "j-2", "j-3")
    base_time = datetime(2026, 7, 1, 0, 0, 0)

    with closing(_create_flat_sqlite_db()) as conn:
        placeholders = ", ".join("?" for _ in _FLAT_COLUMNS)
        insert_sql = f"INSERT INTO agentlens_trace VALUES ({placeholders})"

        initial_rows = []
        for idx in range(logical_count):
            uuid = f"r-{idx:05d}"
            job_uuid = jobs[idx % len(jobs)]
            # Include ties (groups of 10 share diagnosed_at) and NULL timestamps (every 1000th).
            diagnosed_at = (
                ""
                if idx % 1000 == 0
                else (base_time + timedelta(seconds=idx // 10)).isoformat(
                    sep=" ", timespec="microseconds"
                )
            )
            target_created_at = (base_time + timedelta(seconds=idx)).isoformat(
                sep=" ", timespec="microseconds"
            )
            period = (base_time + timedelta(seconds=idx)).isoformat(
                sep=" ", timespec="microseconds"
            )
            initial_rows.append(
                (
                    "diagnosis_record",
                    period,
                    uuid,
                    "t-1",
                    job_uuid,
                    "dg-1",
                    "v1",
                    "trace",
                    f"trace-{idx:05d}",
                    "owner-1",
                    "|1001|",
                    "model-a",
                    "bad",
                    "pending",
                    f"summary-{idx:05d}",
                    "",
                    diagnosed_at,
                    target_created_at,
                    1,
                    "{}",
                )
            )

        review_rows = []
        for idx in range(review_count):
            uuid = f"r-{idx:05d}"
            job_uuid = jobs[idx % len(jobs)]
            diagnosed_at = (
                ""
                if idx % 1000 == 0
                else (base_time + timedelta(seconds=idx // 10)).isoformat(
                    sep=" ", timespec="microseconds"
                )
            )
            target_created_at = (base_time + timedelta(seconds=idx)).isoformat(
                sep=" ", timespec="microseconds"
            )
            review_period = (base_time + timedelta(days=1, seconds=idx)).isoformat(
                sep=" ", timespec="microseconds"
            )
            reviewed_at = (base_time + timedelta(days=1, seconds=idx)).isoformat(
                sep=" ", timespec="microseconds"
            )
            review_rows.append(
                (
                    "diagnosis_record",
                    review_period,
                    uuid,
                    "t-1",
                    job_uuid,
                    "dg-1",
                    "v1",
                    "trace",
                    f"trace-{idx:05d}",
                    "owner-1",
                    "|1001|",
                    "model-a",
                    "bad",
                    "confirmed",
                    f"summary-{idx:05d}",
                    reviewed_at,
                    diagnosed_at,
                    target_created_at,
                    1,
                    "{}",
                )
            )

        conn.executemany(insert_sql, initial_rows)
        conn.executemany(insert_sql, review_rows)
        conn.commit()

        physical_rows = conn.execute("SELECT COUNT(*) FROM agentlens_trace").fetchone()[0]
        assert physical_rows == 100_000

        reader = _RecordingSqliteReader(conn)
        store = DiagnosisRecordStore(
            reader,
            InMemoryAntcollectorClient(),
            table="agentlens_trace",
            dialect=FlatColumnDialect(),
        )

        # Traverse every single one of the 60,000 logical records across pages.
        page_size = 10_000
        seen_uuids: list[str] = []
        seen_status: dict[str, ReviewStatus] = {}
        offset = 0
        while True:
            items, total = store.query_record_list(
                job_uuid=list(jobs),
                task_uuid="t-1",
                limit=page_size,
                offset=offset,
                sort_by="diagnosed_at",
                sort_order="desc",
            )
            assert total == 60_000
            if not items:
                break
            expected_len = min(page_size, 60_000 - offset)
            assert len(items) == expected_len
            for item in items:
                seen_uuids.append(item.uuid)
                seen_status[item.uuid] = item.review_status
            offset += len(items)

        assert len(seen_uuids) == 60_000
        assert len(set(seen_uuids)) == 60_000
        # Every reviewed record shows confirmed; every unreviewed record shows pending.
        assert all(seen_status[f"r-{i:05d}"] == ReviewStatus.CONFIRMED for i in range(review_count))
        assert all(
            seen_status[f"r-{i:05d}"] == ReviewStatus.PENDING
            for i in range(review_count, logical_count)
        )
        # Verify bounded reads: Python NEVER received more than page_size rows per SQL query,
        # and compact sort queries (_deduped) never materialized record.body.
        assert all(row_count <= page_size for _, _, row_count in reader.queries)
        dedup_queries = [sql for sql, _, _ in reader.queries if "AS `_deduped`" in sql]
        assert dedup_queries
        assert all("record.body" not in sql for sql in dedup_queries)

        # Also verify HTTP-sized 200-row pages crossing the old 50,000 boundary and beyond end.
        for boundary_offset, expected_count in (
            (49_900, 200),
            (50_000, 200),
            (59_900, 100),
            (60_000, 0),
        ):
            before_count = len(reader.queries)
            page_items, page_total = store.query_record_list(
                job_uuid=list(jobs),
                task_uuid="t-1",
                limit=200,
                offset=boundary_offset,
                sort_by="diagnosed_at",
                sort_order="desc",
            )
            assert page_total == 60_000
            assert len(page_items) == expected_count
            assert [it.uuid for it in page_items] == seen_uuids[
                boundary_offset : boundary_offset + expected_count
            ]
            # For non-empty HTTP pages (<= 200 rows), exactly 1 compact sort query + 1 bounded
            # body-hydration query (never more than 200 rows returned to Python).
            if expected_count > 0:
                new_queries = reader.queries[before_count:]
                assert len(new_queries) == 2
                assert "record.body" not in new_queries[0][0]
                assert "AS `_page_bodies`" in new_queries[1][0]
                assert new_queries[1][2] == expected_count

        # Authoritative version selection before review_status filter across all 100,000 rows.
        pending_items, pending_total = store.query_record_list(
            job_uuid=list(jobs),
            task_uuid="t-1",
            verdict=["bad"],
            review_status="pending",
            limit=200,
            offset=0,
            sort_by="uuid",
            sort_order="asc",
        )
        assert pending_total == 20_000
        assert [it.uuid for it in pending_items[:5]] == [
            f"r-{i:05d}" for i in range(40_000, 40_005)
        ]
        assert all(it.review_status == ReviewStatus.PENDING for it in pending_items)

        confirmed_items, confirmed_total = store.query_record_list(
            job_uuid=list(jobs),
            task_uuid="t-1",
            review_status="confirmed",
            limit=200,
            offset=39_900,
            sort_by="uuid",
            sort_order="asc",
        )
        assert confirmed_total == 40_000
        assert len(confirmed_items) == 100
        assert confirmed_items[-1].uuid == "r-39999"

        # limit=0 returns exact total via lightweight COUNT(*) without fetching record.body.
        zero_items, zero_total = store.query_record_list(
            job_uuid=list(jobs),
            task_uuid="t-1",
            limit=0,
            offset=0,
        )
        assert zero_items == []
        assert zero_total == 60_000
        last_sql, _, _ = reader.queries[-1]
        assert "record.body" not in last_sql
        assert "COUNT(*) AS `_total_count`" in last_sql


def test_review_status_tie_breaker_ranks_reviewed_states_above_pending_in_real_sql():
    """Major #1 regression: equal (attempt, period) & empty reviewed_at must NOT pick pending."""
    engine = _create_ob_sqlite_engine()
    try:
        store = DiagnosisRecordStore(
            SignozObClient("", engine=engine),
            InMemoryAntcollectorClient(),
            table="signoz_traces",
            dialect=SignozObDialect(org_id="org-main"),
        )
        tied_ts = period_to_unix_nano("2026-07-19 10:00:00")

        def add(uuid: str, status: str) -> None:
            attrs = {
                "space_id": "space-1",
                "uuid": uuid,
                "task_uuid": "t-1",
                "job_uuid": "j-1",
                "diagnoser_uuid": "dg-1",
                "diagnoser_version": "v1",
                "target_type": "trace",
                "target_id": f"trace-{uuid}",
                "owner_id": "",
                "exp_ver_id": "",
                "model": "",
                "verdict": "bad",
                "review_status": status,
                "summary": f"status-{status}",
                "attempt": 1,
                "reviewed_at": "",
                "diagnosed_at": "2026-07-19 10:00:00.000000",
                "target_created_at": "2026-07-19 09:00:00.000000",
                "record.body": _body_json(uuid=uuid, job_uuid="j-1", target_id=f"trace-{uuid}"),
            }
            with engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO signoz_traces
                            (org_id, space_id, span_name, `timestamp`, attributes)
                        VALUES ('org-main', 'space-1', 'diagnosis_record', :ts, :attrs)
                        """
                    ),
                    {"ts": tied_ts, "attrs": json.dumps(attrs)},
                )

        # Insert pending AFTER reviewed too so row insertion order cannot accidentally help.
        add("R-CONFIRMED", "confirmed")
        add("R-CONFIRMED", "pending")
        add("R-FP", "falsePositive")
        add("R-FP", "pending")
        add("R-CJ", "cannotJudge")
        add("R-CJ", "pending")
        add("R-SKIP", "skipped")
        add("R-SKIP", "pending")
        add("R-UPGRADE", "cannotJudge")
        add("R-UPGRADE", "confirmed")

        all_items, total = store.query_record_list(
            job_uuid="j-1", task_uuid="t-1", sort_by="uuid", sort_order="asc"
        )
        assert total == 5
        assert {it.uuid: it.review_status for it in all_items} == {
            "R-CONFIRMED": ReviewStatus.CONFIRMED,
            "R-FP": ReviewStatus.FALSE_POSITIVE,
            "R-CJ": ReviewStatus.CANNOT_JUDGE,
            "R-SKIP": ReviewStatus.SKIPPED,
            "R-UPGRADE": ReviewStatus.CONFIRMED,
        }

        pending_items, pending_total = store.query_record_list(
            job_uuid="j-1", task_uuid="t-1", review_status="pending"
        )
        assert pending_total == 0
        assert pending_items == []
    finally:
        engine.dispose()


def test_datetime_sorting_handles_utc_z_fractional_seconds_and_mixed_offsets_in_both_dialects():
    """Major #2 regression: Z vs .500000Z, naive vs .000000, and +08:00 vs +00:00 vs -04:00."""
    cases = [
        # (uuid, diagnosed_at)
        ("r-plus08", "2026-08-13T10:00:00+08:00"),  # 02:00:00 UTC
        ("r-plus00", "2026-08-13T03:00:00+00:00"),  # 03:00:00 UTC
        ("r-z-whole", "2026-08-13T10:00:00Z"),  # 10:00:00.000000 UTC
        ("r-z-frac", "2026-08-13T10:00:00.500000Z"),  # 10:00:00.500000 UTC
        ("r-minus04", "2026-08-13T10:00:00-04:00"),  # 14:00:00 UTC
    ]
    expected_asc = ["r-plus08", "r-plus00", "r-z-whole", "r-z-frac", "r-minus04"]
    expected_desc = list(reversed(expected_asc))

    # 1. FlatColumnDialect on real SQLite
    with closing(_create_flat_sqlite_db()) as conn:
        placeholders = ", ".join("?" for _ in _FLAT_COLUMNS)
        insert_sql = f"INSERT INTO agentlens_trace VALUES ({placeholders})"
        for idx, (uuid, diagnosed_at) in enumerate(cases):
            conn.execute(
                insert_sql,
                (
                    "diagnosis_record",
                    f"2026-08-13 10:00:0{idx}.000000",
                    uuid,
                    "t-1",
                    "j-1",
                    "dg-1",
                    "v1",
                    "trace",
                    f"trace-{uuid}",
                    "",
                    "",
                    "",
                    "bad",
                    "pending",
                    "s",
                    "",
                    diagnosed_at,
                    "2026-08-13 09:00:00.000000",
                    1,
                    "{}",
                ),
            )
        # Also test exact tie between "2026-08-13T10:00:00" and "2026-08-13 10:00:00.000000".
        for uuid, dt_str in (
            ("r-tie-b", "2026-08-13T10:00:00"),
            ("r-tie-a", "2026-08-13 10:00:00.000000"),
        ):
            conn.execute(
                insert_sql,
                (
                    "diagnosis_record",
                    "2026-08-13 10:00:00.000000",
                    uuid,
                    "t-tie",
                    "j-1",
                    "dg-1",
                    "v1",
                    "trace",
                    f"trace-{uuid}",
                    "",
                    "",
                    "",
                    "bad",
                    "pending",
                    "s",
                    "",
                    dt_str,
                    "2026-08-13 09:00:00.000000",
                    1,
                    "{}",
                ),
            )
        conn.commit()
        flat_store = DiagnosisRecordStore(
            _RecordingSqliteReader(conn),
            InMemoryAntcollectorClient(),
            table="agentlens_trace",
            dialect=FlatColumnDialect(),
        )
        asc_items, _ = flat_store.query_record_list(
            job_uuid="j-1", task_uuid="t-1", sort_by="diagnosed_at", sort_order="asc"
        )
        desc_items, _ = flat_store.query_record_list(
            job_uuid="j-1", task_uuid="t-1", sort_by="diagnosed_at", sort_order="desc"
        )
        assert [it.uuid for it in asc_items] == expected_asc
        assert [it.uuid for it in desc_items] == expected_desc

        for order in ("asc", "desc"):
            tie_items, tie_total = flat_store.query_record_list(
                job_uuid="j-1", task_uuid="t-tie", sort_by="diagnosed_at", sort_order=order
            )
            assert tie_total == 2
            assert [it.uuid for it in tie_items] == ["r-tie-a", "r-tie-b"]

    # 2. SignozObDialect + SignozObClient on real SQLite with MySQL/OB UDFs
    engine = _create_ob_sqlite_engine()
    try:
        ob_store = DiagnosisRecordStore(
            SignozObClient("", engine=engine),
            InMemoryAntcollectorClient(),
            table="signoz_traces",
            dialect=SignozObDialect(org_id="org-main"),
        )
        for idx, (uuid, diagnosed_at) in enumerate(cases):
            attrs = {
                "space_id": "space-1",
                "uuid": uuid,
                "task_uuid": "t-1",
                "job_uuid": "j-1",
                "diagnoser_uuid": "dg-1",
                "diagnoser_version": "v1",
                "target_type": "trace",
                "target_id": f"trace-{uuid}",
                "owner_id": "",
                "exp_ver_id": "",
                "model": "",
                "verdict": "bad",
                "review_status": "pending",
                "summary": "s",
                "attempt": 1,
                "reviewed_at": "",
                "diagnosed_at": diagnosed_at,
                "target_created_at": "2026-08-13 09:00:00.000000",
                "record.body": _body_json(uuid=uuid, job_uuid="j-1", target_id=f"trace-{uuid}"),
            }
            with engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO signoz_traces
                            (org_id, space_id, span_name, `timestamp`, attributes)
                        VALUES ('org-main', 'space-1', 'diagnosis_record', :ts, :attrs)
                        """
                    ),
                    {
                        "ts": period_to_unix_nano(f"2026-08-13 10:00:0{idx}"),
                        "attrs": json.dumps(attrs),
                    },
                )
        for uuid, dt_str in (
            ("r-tie-b", "2026-08-13T10:00:00"),
            ("r-tie-a", "2026-08-13 10:00:00.000000"),
        ):
            attrs = {
                "space_id": "space-1",
                "uuid": uuid,
                "task_uuid": "t-tie",
                "job_uuid": "j-1",
                "diagnoser_uuid": "dg-1",
                "diagnoser_version": "v1",
                "target_type": "trace",
                "target_id": f"trace-{uuid}",
                "owner_id": "",
                "exp_ver_id": "",
                "model": "",
                "verdict": "bad",
                "review_status": "pending",
                "summary": "s",
                "attempt": 1,
                "reviewed_at": "",
                "diagnosed_at": dt_str,
                "target_created_at": "2026-08-13 09:00:00.000000",
                "record.body": _body_json(
                    uuid=uuid, job_uuid="j-1", task_uuid="t-tie", target_id=f"trace-{uuid}"
                ),
            }
            with engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO signoz_traces
                            (org_id, space_id, span_name, `timestamp`, attributes)
                        VALUES ('org-main', 'space-1', 'diagnosis_record', :ts, :attrs)
                        """
                    ),
                    {
                        "ts": period_to_unix_nano("2026-08-13 10:00:00"),
                        "attrs": json.dumps(attrs),
                    },
                )

        asc_items, _ = ob_store.query_record_list(
            job_uuid="j-1", task_uuid="t-1", sort_by="diagnosed_at", sort_order="asc"
        )
        desc_items, _ = ob_store.query_record_list(
            job_uuid="j-1", task_uuid="t-1", sort_by="diagnosed_at", sort_order="desc"
        )
        assert [it.uuid for it in asc_items] == expected_asc
        assert [it.uuid for it in desc_items] == expected_desc

        for order in ("asc", "desc"):
            tie_items, tie_total = ob_store.query_record_list(
                job_uuid="j-1", task_uuid="t-tie", sort_by="diagnosed_at", sort_order=order
            )
            assert tie_total == 2
            assert [it.uuid for it in tie_items] == ["r-tie-a", "r-tie-b"]
    finally:
        engine.dispose()


def test_write_record_promotes_canonical_local_timestamps_for_all_datetime_fields():
    """Major #2.1 regression: reviewed_at, diagnosed_at, and target_created_at share one format."""
    shared: dict[str, list[dict[str, Any]]] = defaultdict(list)
    store = DiagnosisRecordStore(
        InMemorySignozClient(shared),
        InMemoryAntcollectorClient(shared),
        table="agentlens_trace",
    )
    aware = datetime(2026, 8, 13, 10, 0, 0, 500_000, tzinfo=UTC)
    expected = aware.astimezone().replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
    rec = DiagnosisRecord(
        uuid="r-canon",
        task_uuid="t-1",
        job_uuid="j-1",
        diagnoser_uuid="dg-1",
        diagnoser_version="v1",
        target_type=TargetType.TRACE,
        target_id="trace-canon",
        metrics=[Metric(name="m1", verdict=Verdict.BAD, reason="bad")],
        execution=Execution.succeeded(),
        trace_snapshot={},
        review_status=ReviewStatus.CONFIRMED,
        feedback=None,
        reviewed_by="alice",
        reviewed_at=aware,
        diagnosed_at=aware,
        target_created_at=aware,
    )
    store.write_record(rec, attempt=1)
    row = shared["agentlens_trace"][0]
    assert row["attributes.reviewed_at"] == expected
    assert row["attributes.diagnosed_at"] == expected
    assert row["attributes.target_created_at"] == expected


def test_inmemory_signoz_client_handles_multi_task_frozen_diagnoser_or_predicate():
    """Major #3 regression: multi-task frozen_diagnoser_by_task works on InMemorySignozClient."""
    shared: dict[str, list[dict[str, Any]]] = defaultdict(list)
    store = DiagnosisRecordStore(
        InMemorySignozClient(shared),
        InMemoryAntcollectorClient(shared),
        table="agentlens_trace",
    )
    now = datetime.now()
    for uuid, task_uuid, diag_uuid in (
        ("r-t1-dg1", "t-1", "dg-1"),
        ("r-t1-dg2", "t-1", "dg-2"),
        ("r-t2-dg1", "t-2", "dg-1"),
        ("r-t2-dg2", "t-2", "dg-2"),
    ):
        store.write_record(
            DiagnosisRecord(
                uuid=uuid,
                task_uuid=task_uuid,
                job_uuid="j-1",
                diagnoser_uuid=diag_uuid,
                diagnoser_version="v1",
                target_type=TargetType.TRACE,
                target_id=f"trace-{uuid}",
                metrics=[Metric(name="m1", verdict=Verdict.BAD, reason="bad")],
                execution=Execution.succeeded(),
                trace_snapshot={},
                review_status=ReviewStatus.PENDING,
                feedback=None,
                reviewed_by=None,
                reviewed_at=None,
                diagnosed_at=now,
                target_created_at=now,
            )
        )

    items, total = store.query_record_list(
        job_uuid="j-1",
        frozen_diagnoser_by_task={"t-1": ["dg-1"], "t-2": ["dg-2"]},
        sort_by="uuid",
        sort_order="asc",
    )
    assert total == 2
    assert [it.uuid for it in items] == ["r-t1-dg1", "r-t2-dg2"]


def test_ob_dialect_review_transition_isolation_ties_and_null_timestamps():
    """Execute real SignozObDialect + SignozObClient SQL on JSON attributes schema."""
    engine = _create_ob_sqlite_engine()
    try:
        # Minor #6 proof: verify the SQLite test UDF faithfully returns 'null' for
        # JSON_UNQUOTE(JSON_EXTRACT(..., null)) while JSON_VALUE returns SQL NULL.
        with engine.connect() as conn:
            probe = conn.execute(
                text(
                    "SELECT JSON_UNQUOTE(JSON_EXTRACT('{\"reviewed_at\": null}', "
                    "'$.\"reviewed_at\"')), "
                    "JSON_VALUE('{\"reviewed_at\": null}', '$.\"reviewed_at\"')"
                )
            ).one()
            assert probe == ("null", None)

        store = DiagnosisRecordStore(
            SignozObClient("", engine=engine),
            InMemoryAntcollectorClient(),
            table="signoz_traces",
            dialect=SignozObDialect(org_id="org-main"),
        )

        def insert_span(
            *,
            org_id: str = "org-main",
            space_id: str = "space-1",
            timestamp_text: str,
            attrs: dict[str, Any],
        ) -> None:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO signoz_traces
                            (org_id, space_id, span_name, `timestamp`, attributes)
                        VALUES (:org_id, :space_id, 'diagnosis_record', :ts, :attrs)
                        """
                    ),
                    {
                        "org_id": org_id,
                        "space_id": space_id,
                        "ts": period_to_unix_nano(timestamp_text),
                        "attrs": json.dumps(attrs),
                    },
                )

        def make_attrs(
            uuid: str,
            *,
            job_uuid: str = "j-auth-1",
            space_uuid: str = "space-1",
            attempt: int = 1,
            review_status: str = "pending",
            reviewed_at: str | None = "",
            diagnosed_at: str | None = "2026-07-19T10:00:00",
            target_created_at: str | None = "2026-07-19 09:00:00.000000",
            summary: str = "bad case",
            target_id: str | None = None,
            category: str | None = "outcome",
        ) -> dict[str, Any]:
            tid = target_id or f"trace-{uuid}"
            return {
                "space_id": space_uuid,
                "uuid": uuid,
                "task_uuid": "t-1",
                "job_uuid": job_uuid,
                "diagnoser_uuid": "dg-1",
                "diagnoser_version": "v1",
                "target_type": "trace",
                "target_id": tid,
                "owner_id": "owner-1",
                "exp_ver_id": "|1001|",
                "model": "model-a",
                "verdict": "bad",
                "review_status": review_status,
                "summary": summary,
                "attempt": attempt,
                "reviewed_at": reviewed_at,
                "diagnosed_at": diagnosed_at,
                "target_created_at": target_created_at,
                "record.body": _body_json(
                    uuid=uuid,
                    job_uuid=job_uuid,
                    target_id=tid,
                    space_uuid=space_uuid,
                    category=category,
                ),
            }

        # R001 starts pending, then moves to confirmed via appended review revision.
        insert_span(timestamp_text="2026-07-19 10:00:00", attrs=make_attrs("R001"))
        # R002 stays pending, with the SAME diagnosed_at as R001 across a different authorized Job.
        insert_span(
            timestamp_text="2026-07-19 10:00:00",
            attrs=make_attrs("R002", job_uuid="j-auth-2", reviewed_at=None),
        )
        # R003 has JSON null diagnosed_at and JSON null reviewed_at.
        insert_span(
            timestamp_text="2026-07-19 10:00:00",
            attrs=make_attrs("R003", job_uuid="j-auth-1", diagnosed_at=None, reviewed_at=None),
        )
        # R004 has empty-string diagnosed_at and reviewed_at (must tie identically with NULL).
        insert_span(
            timestamp_text="2026-07-19 10:00:00",
            attrs=make_attrs("R004", job_uuid="j-auth-2", diagnosed_at="", reviewed_at=""),
        )
        # R005 ties on period between unreviewed and reviewed rows; reviewed_at breaks the tie.
        insert_span(
            timestamp_text="2026-07-19 10:05:00",
            attrs=make_attrs("R005", review_status="pending", reviewed_at=""),
        )
        insert_span(
            timestamp_text="2026-07-19 10:05:00",
            attrs=make_attrs(
                "R005",
                review_status="confirmed",
                reviewed_at="2026-07-19T10:05:00",
            ),
        )
        # R006 has higher attempt=2 with an earlier period than attempt=1; higher attempt must win.
        insert_span(
            timestamp_text="2026-07-19 10:10:00",
            attrs=make_attrs("R006", attempt=1, summary="old attempt summary"),
        )
        insert_span(
            timestamp_text="2026-07-19 10:01:00",
            attrs=make_attrs("R006", attempt=2, summary="winning attempt summary"),
        )
        # Unauthorized Space/Job and foreign org records MUST be excluded from items AND total.
        insert_span(
            space_id="space-other",
            timestamp_text="2026-07-19 10:00:00",
            attrs=make_attrs("R-UNAUTH-JOB", job_uuid="j-unauth", space_uuid="space-other"),
        )
        insert_span(
            org_id="org-other",
            timestamp_text="2026-07-19 10:00:00",
            attrs=make_attrs("R-OTHER-ORG", job_uuid="j-auth-1"),
        )

        # Before R001 is reviewed: R001 appears in pending.
        pending_before, pending_total_before = store.query_record_list(
            job_uuid=["j-auth-1", "j-auth-2"],
            task_uuid="t-1",
            review_status="pending",
            sort_by="uuid",
            sort_order="asc",
        )
        assert pending_total_before == 5
        assert [it.uuid for it in pending_before] == ["R001", "R002", "R003", "R004", "R006"]

        # Append R001 review transition: pending -> confirmed.
        insert_span(
            timestamp_text="2026-07-19 12:00:00",
            attrs=make_attrs(
                "R001",
                review_status="confirmed",
                reviewed_at="2026-07-19T12:00:00",
            ),
        )

        # R001's old pending version MUST NOT be returned under review_status=pending.
        pending_after, pending_total_after = store.query_record_list(
            job_uuid=["j-auth-1", "j-auth-2"],
            task_uuid="t-1",
            review_status="pending",
            sort_by="uuid",
            sort_order="asc",
        )
        assert pending_total_after == 4
        assert [it.uuid for it in pending_after] == ["R002", "R003", "R004", "R006"]

        # R001 and R005 appear under review_status=confirmed; unauthorized records excluded.
        confirmed_after, confirmed_total_after = store.query_record_list(
            job_uuid=["j-auth-1", "j-auth-2"],
            task_uuid="t-1",
            review_status="confirmed",
            sort_by="reviewed_at",
            sort_order="desc",
        )
        assert confirmed_total_after == 2
        assert [it.uuid for it in confirmed_after] == ["R001", "R005"]
        assert confirmed_after[0].space_uuid == "space-1"
        assert confirmed_after[0].diagnoser_definition is not None
        assert confirmed_after[0].diagnoser_definition["category"] == "outcome"

        # Deterministic total order across Jobs with ties and NULL/empty timestamps (asc & desc).
        for sort_by in ("diagnosed_at", "reviewed_at"):
            for sort_order in ("asc", "desc"):
                collected: list[str] = []
                for offset in range(0, 8, 2):
                    page, total = store.query_record_list(
                        job_uuid=["j-auth-1", "j-auth-2"],
                        task_uuid="t-1",
                        limit=2,
                        offset=offset,
                        sort_by=sort_by,
                        sort_order=sort_order,
                    )
                    assert total == 6
                    collected.extend(it.uuid for it in page)
                assert len(collected) == 6
                assert len(set(collected)) == 6
                if sort_by == "diagnosed_at":
                    # Non-null ties (R001, R002, R005, R006) precede NULL/empty (R003, R004),
                    # and ties break by uuid ASC in BOTH asc and desc.
                    assert collected == ["R001", "R002", "R005", "R006", "R003", "R004"]
                else:
                    # R001 (12:00) and R005 (10:05) precede NULL/empty (R002, R003, R004, R006).
                    expected_prefix = ["R005", "R001"] if sort_order == "asc" else ["R001", "R005"]
                    assert collected == expected_prefix + ["R002", "R003", "R004", "R006"]

        # Keyword search runs AFTER authoritative version selection and escapes LIKE wildcards.
        old_kw, old_kw_total = store.query_record_list(
            job_uuid=["j-auth-1", "j-auth-2"],
            task_uuid="t-1",
            keyword="old attempt",
        )
        assert old_kw_total == 0
        assert old_kw == []

        win_kw, win_kw_total = store.query_record_list(
            job_uuid=["j-auth-1", "j-auth-2"],
            task_uuid="t-1",
            keyword="WINNING ATTEMPT",
        )
        assert win_kw_total == 1
        assert [it.uuid for it in win_kw] == ["R006"]

        # Special LIKE characters (% and _) must be matched literally, not as wildcards.
        insert_span(
            timestamp_text="2026-07-19 13:00:00",
            attrs=make_attrs("R-SPECIAL", summary="rate 50%_drop!ok"),
        )
        special_items, special_total = store.query_record_list(
            job_uuid=["j-auth-1", "j-auth-2"],
            task_uuid="t-1",
            keyword="50%_drop!ok",
        )
        assert special_total == 1
        assert [it.uuid for it in special_items] == ["R-SPECIAL"]

        # frozen_diagnoser_by_task without category pushes (task, diagnoser) pairs into SQL.
        frozen_items, frozen_total = store.query_record_list(
            job_uuid=["j-auth-1", "j-auth-2"],
            task_uuid="t-1",
            frozen_diagnoser_by_task={"t-1": ["dg-1"]},
            sort_by="uuid",
            sort_order="asc",
        )
        assert frozen_total == 7
        assert len(frozen_items) == 7

        empty_frozen_items, empty_frozen_total = store.query_record_list(
            job_uuid=["j-auth-1", "j-auth-2"],
            task_uuid="t-1",
            frozen_diagnoser_by_task={"t-1": ["dg-missing"]},
        )
        assert empty_frozen_total == 0
        assert empty_frozen_items == []

        # Minor #2 regression: org_id containing ":prod" + keyword must bind cleanly.
        colon_store = DiagnosisRecordStore(
            SignozObClient("", engine=engine),
            InMemoryAntcollectorClient(),
            table="signoz_traces",
            dialect=SignozObDialect(org_id="org :prod"),
        )
        insert_span(
            org_id="org :prod",
            timestamp_text="2026-07-19 14:00:00",
            attrs=make_attrs("R-COLON-ORG", summary="timeout in prod"),
        )
        colon_items, colon_total = colon_store.query_record_list(
            job_uuid="j-auth-1",
            task_uuid="t-1",
            keyword="timeout",
        )
        assert colon_total == 1
        assert [it.uuid for it in colon_items] == ["R-COLON-ORG"]
    finally:
        engine.dispose()


def test_category_filter_scans_deduplicated_batches_over_1000_rows_without_count_window():
    """Major #4 regression: category omits COUNT(*) OVER (), pre-filters in SQL, scales >1000."""
    with closing(_create_flat_sqlite_db()) as conn:
        placeholders = ", ".join("?" for _ in _FLAT_COLUMNS)
        insert_sql = f"INSERT INTO agentlens_trace VALUES ({placeholders})"
        base_time = datetime(2026, 7, 1, 0, 0, 0)
        rows = []
        # 2,500 logical records: 1,250 outcome + 1,250 process; plus 500 appended reviews.
        for idx in range(2_500):
            uuid = f"r-{idx:04d}"
            cat = "outcome" if idx % 2 == 0 else "process"
            body = _body_json(
                uuid=uuid,
                job_uuid="j-1",
                target_id=f"trace-{idx:04d}",
                category=cat,
            )
            rows.append(
                (
                    "diagnosis_record",
                    (base_time + timedelta(seconds=idx)).isoformat(
                        sep=" ", timespec="microseconds"
                    ),
                    uuid,
                    "t-1",
                    "j-1",
                    "dg-1",
                    "v1",
                    "trace",
                    f"trace-{idx:04d}",
                    "owner-1",
                    "",
                    "",
                    "bad",
                    "pending",
                    f"summary-{idx:04d}",
                    "",
                    (base_time + timedelta(seconds=idx)).isoformat(
                        sep=" ", timespec="microseconds"
                    ),
                    (base_time + timedelta(seconds=idx)).isoformat(
                        sep=" ", timespec="microseconds"
                    ),
                    1,
                    body,
                )
            )
        # Upgrade r-0000 from outcome (attempt=1) to process (attempt=2): must leave outcome set.
        rows.append(
            (
                "diagnosis_record",
                (base_time + timedelta(days=1)).isoformat(sep=" ", timespec="microseconds"),
                "r-0000",
                "t-1",
                "j-1",
                "dg-1",
                "v1",
                "trace",
                "trace-0000",
                "owner-1",
                "",
                "",
                "bad",
                "confirmed",
                "summary-0000",
                (base_time + timedelta(days=1)).isoformat(sep=" ", timespec="microseconds"),
                base_time.isoformat(sep=" ", timespec="microseconds"),
                base_time.isoformat(sep=" ", timespec="microseconds"),
                2,
                _body_json(
                    uuid="r-0000",
                    job_uuid="j-1",
                    target_id="trace-0000",
                    category="process",
                ),
            )
        )
        conn.executemany(insert_sql, rows)
        conn.commit()

        reader = _RecordingSqliteReader(conn)
        store = DiagnosisRecordStore(
            reader,
            InMemoryAntcollectorClient(),
            table="agentlens_trace",
            dialect=FlatColumnDialect(),
        )

        # 1,250 outcome minus r-0000 = 1,249 matching records (> _CATEGORY_SCAN_BATCH_SIZE).
        expected_ids = [f"r-{idx:04d}" for idx in range(2, 2_500, 2)]
        page, total = store.query_record_list(
            job_uuid="j-1",
            task_uuid="t-1",
            category="outcome",
            frozen_diagnoser_by_task={},
            legacy_diagnoser_uuids=[],
            limit=50,
            offset=1_200,
            sort_by="uuid",
            sort_order="asc",
        )
        assert total == 1_249
        assert [it.uuid for it in page] == expected_ids[1_200:]
        # SQL pre-filter dropped the 1,251 process rows: only 2 batches (1000 + 249), not 3!
        assert len(reader.queries) == 2
        assert all("COUNT(*) OVER ()" not in sql for sql, _, _ in reader.queries)
        assert all("1 AS `_sql_paged`" in sql for sql, _, _ in reader.queries)
        assert all(
            row_count <= store_module._CATEGORY_SCAN_BATCH_SIZE
            for _, _, row_count in reader.queries
        )

        # Unknown category with no task/legacy match short-circuits without querying SQL.
        before = len(reader.queries)
        unknown_items, unknown_total = store.query_record_list(
            job_uuid="j-1",
            task_uuid="t-1",
            category="unknown",
            frozen_diagnoser_by_task={},
            legacy_diagnoser_uuids=[],
        )
        assert unknown_items == []
        assert unknown_total == 0
        assert len(reader.queries) == before


def test_http_route_preserves_legacy_fields_and_pagination_over_sql_store():
    engine = _create_ob_sqlite_engine()
    try:
        store = DiagnosisRecordStore(
            SignozObClient("", engine=engine),
            InMemoryAntcollectorClient(),
            table="signoz_traces",
            dialect=SignozObDialect(org_id="org-main"),
        )
        now = datetime(2026, 7, 19, 10, 0, 0)
        for idx in range(3):
            uuid = f"r-{idx}"
            attrs = {
                "space_id": "space-1",
                "uuid": uuid,
                "task_uuid": "t-1",
                "job_uuid": "j-1",
                "diagnoser_uuid": "dg-1",
                "diagnoser_version": "v1",
                "target_type": "trace",
                "target_id": f"trace-{idx}",
                "owner_id": "owner-legacy",
                "exp_ver_id": "|1001|1002|",
                "model": "legacy-model",
                "verdict": "bad",
                "review_status": "pending",
                "summary": f"summary-{idx}",
                "attempt": 1,
                "reviewed_at": "",
                "diagnosed_at": (now + timedelta(minutes=idx)).isoformat(
                    sep=" ", timespec="microseconds"
                ),
                "target_created_at": now.isoformat(sep=" ", timespec="microseconds"),
                "record.body": _body_json(
                    uuid=uuid,
                    job_uuid="j-1",
                    target_id=f"trace-{idx}",
                    space_uuid="space-1",
                    category="outcome",
                ),
            }
            with engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO signoz_traces
                            (org_id, space_id, span_name, `timestamp`, attributes)
                        VALUES ('org-main', 'space-1', 'diagnosis_record', :ts, :attrs)
                        """
                    ),
                    {
                        "ts": period_to_unix_nano(
                            (now + timedelta(minutes=idx)).strftime("%Y-%m-%d %H:%M:%S")
                        ),
                        "attrs": json.dumps(attrs),
                    },
                )

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_record_store] = lambda: store
        app.dependency_overrides[get_diagnoser_table] = lambda: SimpleNamespace(list=lambda: [])
        client = TestClient(app)

        resp = client.get(
            "/api/v1/diagnosis-records",
            params={
                "job_uuid": "j-1",
                "task_uuid": "t-1",
                "limit": 2,
                "offset": 1,
                "sort_by": "diagnosed_at",
                "sort_order": "desc",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 3
        assert [it["uuid"] for it in body["items"]] == ["r-1", "r-0"]
        first = body["items"][0]
        assert first["owner_id"] == "owner-legacy"
        assert first["exp_ver_id"] == "|1001|1002|"
        assert first["model"] == "legacy-model"
        assert first["space_uuid"] == "space-1"
        assert first["diagnoser_definition"]["category"] == "outcome"
        assert set(first) == {
            "space_uuid",
            "diagnoser_definition",
            "uuid",
            "task_uuid",
            "job_uuid",
            "diagnoser_uuid",
            "diagnoser_version",
            "target_type",
            "target_id",
            "owner_id",
            "exp_ver_id",
            "model",
            "verdict",
            "review_status",
            "summary",
            "reviewed_at",
            "diagnosed_at",
            "target_created_at",
        }
    finally:
        engine.dispose()
