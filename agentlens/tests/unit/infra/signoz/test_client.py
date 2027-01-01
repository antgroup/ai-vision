import sqlite3
from collections import defaultdict
from contextlib import closing
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import DBAPIError

from agentlens.infra.antcollector import (
    AntcollectorClient,
    InMemoryAntcollectorClient,
)
from agentlens.infra.signoz.client import (
    InMemorySignozClient,
    SignozClient,
    SignozQueryError,
)
from agentlens.infra.signoz.ob_client import SignozObClient


def test_signoz_protocol_has_query():
    assert hasattr(SignozClient, "query")


def test_antcollector_protocol_has_generic_span_operations():
    assert hasattr(AntcollectorClient, "write_span")
    assert hasattr(AntcollectorClient, "force_flush")


def test_in_memory_seed_then_query():
    c = InMemorySignozClient()
    c.seed("t1", [{"k": "v1"}, {"k": "v2"}])
    rows = c.query("SELECT * FROM t1")
    assert [r["k"] for r in rows] == ["v1", "v2"]


def test_in_memory_shared_store_write_then_query():
    store = defaultdict(list)
    reader = InMemorySignozClient(store)
    writer = InMemoryAntcollectorClient(store)
    writer.write_span("t1", "diagnosis_record", {"uuid": "a"}, {"uuid": "a"})
    writer.write_span("t1", "diagnosis_record", {"uuid": "b"}, {"uuid": "b"})
    rows = reader.query("SELECT * FROM t1 WHERE `attributes.uuid` = 'b'")
    assert len(rows) == 1
    assert rows[0]["attributes.uuid"] == "b"


def test_in_memory_unknown_table_returns_empty():
    c = InMemorySignozClient()
    assert c.query("SELECT * FROM does_not_exist") == []


def test_in_memory_query_not_null_and_not_equal():
    c = InMemorySignozClient()
    c.seed(
        "trace",
        [
            {"trace_id": None},
            {"trace_id": ""},
            {"trace_id": "t1"},
        ],
    )

    rows = c.query("SELECT * FROM trace WHERE `trace_id` IS NOT NULL AND `trace_id` != '' LIMIT 10")

    assert rows == [{"trace_id": "t1"}]


def test_in_memory_distinct_trace_budget_is_applied_after_ordering_and_deduplication():
    client = InMemorySignozClient()
    client.seed("trace", [{"trace_id": key} for key in ["c", "b", "b", "a", "a", "a"]])

    assert client.query(
        "SELECT DISTINCT `trace_id` FROM trace ORDER BY `trace_id` ASC LIMIT 2"
    ) == [{"trace_id": "a"}, {"trace_id": "b"}]


def test_in_memory_grouped_conjunctions_preserve_parentheses_in_literals_and_in_lists():
    client = InMemorySignozClient()
    expected = {"trace_id": "trace-2)", "name": "terminal (end)", "space_id": "space-1"}
    client.seed("trace", [expected, {**expected, "space_id": "outside"}])

    assert client.query(
        "SELECT * FROM trace WHERE ((`name` = 'terminal (end)' AND "
        "`trace_id` IN ('trace-1', 'trace-2)')) AND `space_id` = 'space-1')"
    ) == [expected]


def test_in_memory_with_statement_runs_on_sqlite_with_native_parameters():
    c = InMemorySignozClient()
    value = "back\\slash 'quote'"
    c.seed(
        "t1",
        [
            {"k": value, "n": 1, "payload": {"a": 1}, "period": "2020-01-01T00:00:00"},
            {"k": "other", "n": 2, "period": "2020-01-01T00:00:00"},
        ],
    )

    rows = c.query(
        "WITH x AS (SELECT * FROM t1 WHERE `k` = :k) SELECT * FROM x", parameters={"k": value}
    )

    assert [(row["k"], row["n"], row["payload"]) for row in rows] == [(value, 1, '{"a": 1}')]


def test_in_memory_with_statement_strips_record_time_bounds():
    c = InMemorySignozClient()
    c.seed("unrelated", [{"A": "a", "a": "b"}])
    row = {"period": "2020-01-01T00:00:00", "attributes.target_created_at": ""}
    c.seed("test-ns_trace", [{"name": "task_stats", **row}])

    sql = (
        "WITH x AS (SELECT LOWER(`attributes.uuid`) AS id FROM `test-ns_trace` "
        "WHERE `name` = 'diagnosis_record' AND `period` >= '2099-01-01 00:00:00' "
        "AND `period` < '2099-01-02 00:00:00' "
        "AND `attributes.target_created_at` >= '2099-01-01 00:00:00' "
        "AND `attributes.target_created_at` < '2099-01-02 00:00:00') SELECT * FROM x"
    )

    assert c.query(sql) == []
    c.seed("test-ns_trace", [{"name": "diagnosis_record", "attributes.uuid": "CAFÉ", **row}])
    assert c.query(sql) == [{"id": "café"}]
    assert c.query(sql.replace("diagnosis_record", "task_stats")) == []


def test_in_memory_iter_query_yields_all_rows_and_keeps_simple_select_path():
    c = InMemorySignozClient()
    c.seed("t1", [{"k": "v1"}, {"k": "v2"}])

    assert [row["k"] for row in c.iter_query("WITH x AS (SELECT * FROM t1) SELECT * FROM x")] == [
        "v1",
        "v2",
    ]
    assert [row["k"] for row in c.iter_query("SELECT * FROM t1 WHERE k = 'v2'")] == ["v2"]
    assert list(c.iter_query("WITH x AS (SELECT * FROM missing) SELECT * FROM x")) == []


def test_stream_closes_cursor_on_early_exit():
    engine = create_engine("sqlite://")
    cursors = []

    @event.listens_for(engine, "after_cursor_execute")
    def capture_cursor(conn, cursor, *args):
        cursors.append(cursor)

    with closing(SignozObClient("", engine=engine)) as client:
        sql = "SELECT 'first' AS span_name UNION ALL SELECT 'second'"
        with closing(client.iter_query(sql, batch_size=1)) as stream:
            assert next(stream) == {"name": "first"}
        with pytest.raises(sqlite3.ProgrammingError, match="closed cursor"):
            cursors[0].fetchone()


def test_stream_translates_midstream_failure_and_closes_result():
    engine = MagicMock()
    conn = engine.connect.return_value.__enter__.return_value
    result = conn.execute.return_value

    def partitions(size):
        yield [{"span_name": "first"}]
        raise DBAPIError("SELECT 1", {}, ValueError("boom"))

    result.mappings.return_value.partitions.side_effect = partitions
    stream = SignozObClient("", engine=engine).iter_query("SELECT 1", log_sql=False)
    assert next(stream) == {"name": "first"}
    assert conn.execute.call_args.args[0].text == "SELECT /*+ QUERY_TIMEOUT(30000000) */ 1"
    with pytest.raises(SignozQueryError, match="^boom$"):
        next(stream)
    result.close.assert_called_once()
