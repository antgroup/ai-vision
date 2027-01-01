import json
import re
import sqlite3
from contextlib import closing
from time import perf_counter

import pytest

from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.signoz.client import SignozQueryError
from agentlens.infra.signoz.dialect import FlatColumnDialect, SignozObDialect, period_to_unix_nano
from agentlens.infra.signoz.ob_client import flatten_signoz_row
from agentlens.service.diagnosis_record_store import _RECORD_LIST_BATCH_SIZE, DiagnosisRecordStore

_STAMP = "2026-07-01 10:00:00"
_LATER = "2026-07-01 11:00:00"
_IDENTITY_FIELDS = (
    "uuid",
    "task_uuid",
    "job_uuid",
    "diagnoser_uuid",
    "diagnoser_version",
    "target_type",
    "target_id",
)
_FIELDS = (
    *_IDENTITY_FIELDS,
    "verdict",
    "summary",
    "attempt",
    "review_status",
    "owner_id",
    "exp_ver_id",
    "model",
    "reviewed_at",
    "diagnosed_at",
    "target_created_at",
    "record.body",
)


class _SQLReader:
    def __init__(self, connection, *, json_store, missing=()):
        self.db = connection
        self.db.row_factory = sqlite3.Row
        self.dialect = SignozObDialect(org_id="org") if json_store else FlatColumnDialect()
        self.json_store = json_store
        self.reads = 0
        self.max_rows = 0
        self.next_span = 0
        self.fields = tuple(field for field in _FIELDS if field not in missing)
        if json_store:
            # SQLite's JSON_EXTRACT returns a scalar unquoted. It already has
            # the value that MySQL's enclosing JSON_UNQUOTE would produce.
            self.db.create_function("JSON_UNQUOTE", 1, lambda value: value, deterministic=True)
            self.db.execute(
                "CREATE TABLE spans (span_name TEXT, timestamp INTEGER, org_id TEXT, "
                "trace_id TEXT, span_id TEXT, attributes TEXT)"
            )
            self.db.execute(
                "CREATE INDEX spans_write_order ON spans (org_id, span_name, "
                "timestamp DESC, trace_id DESC, span_id DESC)"
            )
        else:
            columns = ", ".join(f"`attributes.{field}` TEXT" for field in self.fields)
            self.db.execute(f"CREATE TABLE spans (name TEXT, period TEXT, {columns})")

    def seed(self, records):
        stamp_nanos = {
            None: None,
            _STAMP: period_to_unix_nano(_STAMP),
            _LATER: period_to_unix_nano(_LATER),
        }
        if self.json_store:
            self.db.executemany(
                "INSERT INTO spans VALUES (?, ?, ?, ?, ?, ?)",
                (
                    (
                        "diagnosis_record",
                        stamp_nanos[period],
                        org,
                        record["uuid"] or f"trace-{i}",
                        f"{i:016x}",
                        json.dumps({key: record[key] for key in self.fields if key in record}),
                    )
                    for i, (period, org, record) in enumerate(records, start=self.next_span)
                ),
            )
            self.next_span = self.db.execute("SELECT COUNT(*) FROM spans").fetchone()[0]
        else:
            placeholders = ", ".join("?" for _ in range(len(self.fields) + 2))
            self.db.executemany(
                f"INSERT INTO spans VALUES ({placeholders})",
                (
                    ("diagnosis_record", period, *(record.get(key) for key in self.fields))
                    for period, _, record in records
                ),
            )

    def index_uuid(self):
        name = self.dialect.col("name")
        uuid = self.dialect.col("attributes.uuid")
        tenant = "org_id, " if self.json_store else ""
        self.db.execute(f"CREATE INDEX spans_uuid ON spans ({tenant}{name}, HEX({uuid}))")
        if not self.json_store:
            self.db.execute(
                f"CREATE INDEX spans_write_order ON spans ({name}, period DESC, HEX({uuid}) DESC)"
            )

    def query(self, sql, *, parameters=None):
        limits = [int(value) for value in re.findall(r"\bLIMIT (\d+)\b", sql)]
        assert limits and max(limits) <= _RECORD_LIST_BATCH_SIZE, sql
        try:
            rows = self.db.execute(sql.replace("JSON_VALUE(", "JSON_EXTRACT("), parameters or {})
            rows = [flatten_signoz_row(row) for row in map(dict, rows)]
        except sqlite3.OperationalError as error:
            raise SignozQueryError(str(error)) from error
        assert len(rows) <= limits[-1]
        self.reads += 1
        self.max_rows = max(self.max_rows, len(rows))
        return rows

    def store(self):
        return DiagnosisRecordStore(
            self, InMemoryAntcollectorClient(), table="spans", dialect=self.dialect
        )


def _record(uuid, **changes):
    attributes = {
        "uuid": uuid,
        "job_uuid": "job-a",
        "task_uuid": "task-1",
        "diagnoser_uuid": "diagnoser-1",
        "diagnoser_version": "1",
        "target_type": "trace",
        "target_id": uuid,
        "verdict": "bad",
        "summary": "old",
        "attempt": 1,
        "review_status": "pending",
        "diagnosed_at": _STAMP,
        "target_created_at": _STAMP,
        **changes,
    }
    body = {field: attributes[field] for field in _IDENTITY_FIELDS}
    body["trace_snapshot"] = attributes.pop("trace_snapshot", {})
    body["space_uuid"] = attributes.pop("space_uuid", "space-a")
    attributes["record.body"] = json.dumps(body, separators=(",", ":"))
    return attributes


@pytest.fixture(params=[False, True], ids=["flat", "oceanbase-json"])
def sql_reader(request):
    with closing(sqlite3.connect(":memory:")) as connection:
        yield _SQLReader(connection, json_store=request.param)


def test_complete_traversal_of_100k_physical_rows(sql_reader):
    expected = [f"R{number:05}" for number in range(60_000)]
    # R00001's old physical row is among the first inserts; R59999's
    # old row is inserted after the first 50,000.
    sql_reader.seed(
        (_STAMP, "org", _record(uuid, job_uuid=f"job-{'ab'[i % 2]}"))
        for i, uuid in enumerate(expected)
    )
    sql_reader.seed(
        (
            _LATER,
            "org",
            _record(expected[i], job_uuid=f"job-{'ab'[i % 2]}", review_status="confirmed"),
        )
        for i in [*range(39_999), 59_999]
    )
    assert sql_reader.db.execute("SELECT COUNT(*) FROM spans").fetchone()[0] == 100_000
    sql_reader.index_uuid()
    store = sql_reader.store()
    scope = {"job_uuid": ["job-a", "job-b"], "task_uuid": "task-1"}
    started = perf_counter()
    all_ids = []
    page_size = 2_003
    for offset in range(0, len(expected), page_size):
        page, total = store.query_record_list(
            **scope, sort_by="uuid", sort_order="asc", limit=page_size, offset=offset
        )
        assert total == 60_000
        assert len(page) == min(page_size, len(expected) - offset)
        all_ids.extend(item.uuid for item in page)
    assert all_ids == expected
    for size in (50, 100):
        page, total = store.query_record_list(
            **scope, sort_by="uuid", sort_order="asc", limit=size, offset=59_870
        )
        assert total == 60_000
        assert [item.uuid for item in page] == expected[59_870 : 59_870 + size]
        tail, total = store.query_record_list(
            **scope, sort_by="uuid", sort_order="asc", limit=size, offset=59_970
        )
        assert total == 60_000
        assert [item.uuid for item in tail] == expected[-30:]
    empty, total = store.query_record_list(**scope, sort_by="uuid", limit=50, offset=60_000)
    assert empty == [] and total == 60_000
    print(
        f"{type(sql_reader.dialect).__name__}: 100000 physical, 60000 logical,"
        f" {sql_reader.reads} reads, largest fetch {sql_reader.max_rows},"
        f" {perf_counter() - started:.2f}s traversal and boundary checks"
    )

    reads = sql_reader.reads
    default_page, default_total = store.query_record_list(**scope)
    assert default_total == 60_000
    assert [item.uuid for item in default_page] == expected[:50]
    pending, pending_total = store.query_record_list(**scope, review_status="pending", limit=20_000)
    assert pending_total == 20_000
    assert {item.uuid for item in pending} == set(expected[39_999:-1])
    confirmed, confirmed_total = store.query_record_list(
        **scope, review_status="confirmed", sort_by="uuid", sort_order="asc", offset=39_999
    )
    assert confirmed_total == 40_000
    assert [(item.uuid, item.review_status) for item in confirmed] == [("R59999", "confirmed")]
    assert sql_reader.reads - reads > 2


def test_null_write_period_at_batch_boundary(sql_reader):
    stamped = [f"R{i:05}" for i in range(_RECORD_LIST_BATCH_SIZE)]
    expected = [*stamped, "null-period"]
    sql_reader.seed((_STAMP, "org", _record(uuid)) for uuid in stamped)
    sql_reader.seed(
        [
            (None, "org", _record("null-period")),
            (None, "org", _record(None)),
            (_LATER, "org", _record("")),
        ]
    )
    sql_reader.index_uuid()
    store = sql_reader.store()
    page_size = 2_500
    for field in (
        "diagnosed_at",
        "uuid",
        "target_created_at",
        "target_id",
        "review_status",
        "reviewed_at",
        "verdict",
    ):
        for order in ("asc", "desc"):
            seen = []
            for offset in range(0, len(expected), page_size):
                page, total = store.query_record_list(
                    "job-a",
                    task_uuid="task-1",
                    sort_by=field,
                    sort_order=order,
                    limit=page_size,
                    offset=offset,
                )
                assert total == 5_001, (field, order)
                assert len(page) == min(page_size, total - offset)
                seen.extend(item.uuid for item in page)
            assert sorted(seen) == expected, (field, order)
    assert sql_reader.max_rows == _RECORD_LIST_BATCH_SIZE


def test_null_write_period_tail_and_version_ranking(sql_reader, monkeypatch):
    monkeypatch.setattr("agentlens.service.diagnosis_record_store._RECORD_LIST_BATCH_SIZE", 2)
    sql_reader.seed(
        [
            (None, "org", _record("only-null")),
            (None, "org", _record("same-attempt", summary="missing timestamp")),
            (None, "org", _record("same-attempt", summary="another missing timestamp")),
            (None, "org", _record("same-attempt", summary="third missing timestamp")),
            (_STAMP, "org", _record("same-attempt", summary="known timestamp")),
            (None, "org", _record("higher-attempt", attempt=2, summary="higher attempt")),
            (_LATER, "org", _record("higher-attempt", summary="known timestamp")),
        ]
    )
    store = sql_reader.store()
    for sort_by in ("diagnosed_at", "uuid"):
        page, total = store.query_record_list("job-a", task_uuid="task-1", sort_by=sort_by)
        assert total == 3
        assert {item.uuid: item.summary for item in page} == {
            "higher-attempt": "higher attempt",
            "only-null": "old",
            "same-attempt": "known timestamp",
        }
    assert sql_reader.max_rows == 2


def test_append_review_between_offset_requests(sql_reader, monkeypatch):
    # Force version ties and duplicate logical IDs to straddle batch boundaries.
    monkeypatch.setattr("agentlens.service.diagnosis_record_store._RECORD_LIST_BATCH_SIZE", 2)
    sql_reader.seed(
        [
            (_STAMP, "org", _record(uuid))
            for uuid in ("R001", "R001", "R001", "R001", "R002", "R003")
        ]
    )
    store = sql_reader.store()
    args = {"job_uuid": "job-a", "task_uuid": "task-1", "sort_by": "uuid", "sort_order": "asc"}
    first, total = store.query_record_list(**args, review_status="pending", limit=1)
    assert total == 3 and [item.uuid for item in first] == ["R001"]
    sql_reader.seed([(_LATER, "org", _record("R001", review_status="confirmed"))])
    later, total = store.query_record_list(**args, review_status="pending", limit=1, offset=1)
    assert total == 2 and [item.uuid for item in later] == ["R003"]
    pending, total = store.query_record_list(**args, review_status="pending")
    assert total == 2 and [item.uuid for item in pending] == ["R002", "R003"]
    confirmed, total = store.query_record_list(**args, review_status="confirmed")
    assert total == 1 and [item.uuid for item in confirmed] == ["R001"]


@pytest.mark.parametrize(
    ("field", "ascending", "descending"),
    [
        ("uuid", "abcde", "edcba"),
        ("target_id", "abcde", "ecdab"),
        ("verdict", "bdeac", "acbde"),
        ("review_status", "bacde", "acdeb"),
        ("reviewed_at", "abcde", "cabde"),
        ("diagnosed_at", "abcde", "cabde"),
        ("target_created_at", "abcde", "cabde"),
    ],
)
def test_global_sort_pages(sql_reader, field, ascending, descending):
    sql_reader.seed(
        [
            (_STAMP, "org", _record("a", target_id="1", verdict="good", reviewed_at=_STAMP)),
            (
                _STAMP,
                "org",
                _record(
                    "b",
                    job_uuid="job-b",
                    target_id="1",
                    reviewed_at=_STAMP,
                    review_status="confirmed",
                ),
            ),
            (
                _STAMP,
                "org",
                _record(
                    "c",
                    target_id="2",
                    verdict="good",
                    reviewed_at=_LATER,
                    diagnosed_at=_LATER,
                    target_created_at=_LATER,
                ),
            ),
            (
                _STAMP,
                "org",
                _record(
                    "d", job_uuid="job-b", target_id="2", diagnosed_at=None, target_created_at=None
                ),
            ),
            (_STAMP, "org", _record("e", target_id="3", diagnosed_at="", target_created_at="")),
            (_LATER, "org", _record("a", job_uuid="unauthorized", space_uuid="space-b", attempt=9)),
            (_LATER, "org", _record("out-of-scope", job_uuid="unauthorized", space_uuid="space-b")),
        ]
    )
    if sql_reader.json_store:
        sql_reader.seed([(_LATER, "other-org", _record("wrong-tenant"))])
    store = sql_reader.store()
    for order, expected in (("asc", ascending), ("desc", descending)):
        ids = []
        for offset in range(0, 6, 2):
            page, total = store.query_record_list(
                ["job-a", "job-b"],
                task_uuid="task-1",
                limit=2,
                offset=offset,
                sort_by=field,
                sort_order=order,
            )
            assert total == 5
            ids.extend(item.uuid for item in page)
        assert ids == list(expected)


def test_version_precedes_keyword_category_and_review_filters(sql_reader):
    old_definition = {"diagnoser_definition": {"uuid": "diagnoser-1", "category": "outcome"}}
    new_definition = {"diagnoser_definition": {"uuid": "diagnoser-1", "category": "process"}}
    sql_reader.seed(
        [
            (_LATER, "org", _record("R001", target_id="old", trace_snapshot=old_definition)),
            (
                _STAMP,
                "org",
                _record(
                    "R001",
                    target_id="new",
                    attempt=2,
                    review_status="confirmed",
                    trace_snapshot=new_definition,
                ),
            ),
            (
                _STAMP,
                "org",
                _record(
                    "R001",
                    target_id="new",
                    attempt=2,
                    review_status="pending",
                    trace_snapshot=new_definition,
                ),
            ),
            (_STAMP, "org", _record("legacy", summary="Straße")),
        ]
    )
    store = sql_reader.store()
    args = {"job_uuid": "job-a", "task_uuid": "task-1"}
    assert store.query_record_list(**args, keyword="old", category="outcome") == ([], 0)
    assert store.query_record_list(**args, review_status="confirmed")[1] == 0
    page, total = store.query_record_list(**args, review_status="pending", sort_by="uuid")
    assert total == 2 and [item.uuid for item in page] == ["legacy", "R001"]
    # The tied versions are visible through the same deterministic choice in both paths.
    direct, _ = store.query_record_list(**args, sort_by="uuid")
    assert [item.review_status for item in direct] == [item.review_status for item in page]
    legacy, total = store.query_record_list(
        **args, keyword="STRASSE", category="outcome", legacy_diagnoser_uuids=["diagnoser-1"]
    )
    assert total == 1 and legacy[0].uuid == "legacy"


@pytest.mark.parametrize("json_store", [False, True], ids=["flat", "oceanbase-json"])
def test_missing_legacy_columns_and_unstamped_category(json_store):
    with closing(sqlite3.connect(":memory:")) as connection:
        reader = _SQLReader(
            connection,
            json_store=json_store,
            missing=("exp_ver_id", "model", "review_status", "reviewed_at"),
        )
        reader.seed([(_STAMP, "org", _record("legacy"))])
        page, total = reader.store().query_record_list(
            "job-a",
            task_uuid="task-1",
            category="outcome",
            legacy_diagnoser_uuids=["diagnoser-1"],
            review_status="pending",
            model="missing_model",
        )
        assert total == 1
        assert [(item.uuid, item.model, item.exp_ver_id, item.reviewed_at) for item in page] == [
            ("legacy", "", "", None)
        ]
