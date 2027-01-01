"""List pagination through the production reader, dialect and SQL.

The ``sqlite`` store runs everywhere. The ``database`` store needs the isolated
OceanBase/seekdb configuration described in ``tests/conftest.py``.
"""

import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import (
    BigInteger,
    Column,
    Index,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    event,
    insert,
)
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.pool import StaticPool

import agentlens.service.diagnosis_record_store as record_store
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.ob.engine import make_engine
from agentlens.infra.signoz.client import SignozQueryError
from agentlens.infra.signoz.dialect import SignozObDialect
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore

# The columns and keys of the SigNoz trace table that record reads depend on.
SPANS = Table(
    "record_page_traces",
    MetaData(),
    Column("org_id", String(255), primary_key=True),
    Column("space_id", String(255), primary_key=True),
    Column("trace_id", String(32), primary_key=True),
    Column("span_id", String(16), primary_key=True),
    Column("timestamp", BigInteger, nullable=False),
    Column("span_name", String(255), nullable=False),
    Column("attributes", Text().with_variant(LONGTEXT(), "mysql"), nullable=False),
    Index("idx_record_page_start", "timestamp"),
)
START = datetime.now().replace(microsecond=0) - timedelta(days=2)
START_NS = int(START.timestamp()) * 1_000_000_000
JOBS = ["job-a", "job-b"]


def _sqlite_engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def add_mysql_functions(connection, _record):
        # SQLite already returns a JSON string without quotes.
        connection.create_function("JSON_UNQUOTE", 1, lambda value: value, deterministic=True)

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def use_sqlite_json(_conn, _cursor, statement, parameters, _context, _many):
        return statement.replace("JSON_VALUE(", "JSON_EXTRACT("), parameters

    return engine


@pytest.fixture(params=["sqlite", "database"])
def spans(request):
    if request.param == "sqlite":
        engine = _sqlite_engine()
    else:
        engine = make_engine(request.getfixturevalue("mysql_url"))
    SPANS.create(engine)
    try:
        yield engine
    finally:
        SPANS.drop(engine)
        engine.dispose()


def _store(engine, org_id="org"):
    return DiagnosisRecordStore(
        SignozObClient("", engine=engine),
        InMemoryAntcollectorClient(),
        table=SPANS.name,
        dialect=SignozObDialect(org_id=org_id),
    )


def _version(number, uuid, *, at=0, org="org", space="space", body=None, **attributes):
    """One physical row. ``number`` is unique and ``at`` is the write time in nanoseconds."""
    values = {
        "uuid": uuid,
        "job_uuid": "job-a",
        "task_uuid": "task",
        "diagnoser_uuid": "diagnoser",
        "diagnoser_version": "v1",
        "target_type": "trace",
        "target_id": f"target-{uuid}",
        "verdict": "bad",
        "review_status": "pending",
        "summary": "repeated retrieval",
        "attempt": 1,
        "reviewed_at": "",
        "diagnosed_at": START.isoformat(),
        "target_created_at": START.isoformat(sep=" ", timespec="microseconds"),
        "record.body": json.dumps(body or {}),
    } | attributes
    return {
        "org_id": org,
        "space_id": space,
        "trace_id": f"{number:032x}",
        "span_id": f"{number:016x}",
        "timestamp": START_NS + at,
        "span_name": "diagnosis_record",
        "attributes": json.dumps({k: v for k, v in values.items() if v is not ...}),
    }


def _add(engine, rows):
    with engine.begin() as connection:
        for start in range(0, len(rows), 1_000):
            connection.execute(insert(SPANS), rows[start : start + 1_000])


def _read_all(store, page_size, **options):
    """Read pages until one is empty. Every page must agree on the total."""
    seen, totals, offset = [], set(), 0
    while True:
        items, total = store.query_record_list(limit=page_size, offset=offset, **options)
        totals.add(total)
        assert len(items) == min(page_size, max(0, total - offset))
        if not items:
            assert len(totals) == 1
            return seen, total
        seen += items
        offset += page_size


def test_60000_records_with_40000_reviews_are_listed_completely():
    engine = _sqlite_engine()
    SPANS.create(engine)
    names = [f"R{number:05}" for number in range(1, 60_001)]
    diagnosed = {
        name: (START + timedelta(seconds=i % 997)).isoformat() if i % 11 else ""
        for i, name in enumerate(names)
    }

    def version(number, i, name, **review):
        return _version(
            number,
            name,
            job_uuid=JOBS[i % 2],
            diagnosed_at=diagnosed[name],
            **review,
        )

    _add(engine, [version(i, i, name, at=i) for i, name in enumerate(names)])
    _add(
        engine,
        [
            version(
                100_000 + i,
                i,
                name,
                at=100_000 + i,
                review_status="confirmed",
                reviewed_at=(START + timedelta(microseconds=i)).isoformat(),
            )
            for i, name in enumerate(names[:40_000])
        ],
    )
    with engine.begin() as connection:
        # Without statistics, SQLite scans the table to read each batch of keys.
        connection.exec_driver_sql("ANALYZE")
    store = _store(engine)
    query = {"job_uuid": JOBS, "task_uuid": "task"}

    items, total = _read_all(store, 10_000, **query)

    assert total == 60_000
    by_time = sorted(names, key=lambda name: diagnosed[name], reverse=True)
    assert [item.uuid for item in items] == by_time
    reviewed = set(names[:40_000])
    assert all(
        (item.review_status.value == "confirmed") == (item.uuid in reviewed) for item in items
    )

    # The largest public page, at the start, in the middle and across the end.
    for offset in (0, 30_100, 59_900):
        page, total = store.query_record_list(limit=200, offset=offset, **query)
        assert total == 60_000
        assert [item.uuid for item in page] == by_time[offset : offset + 200]

    pending, total = _read_all(store, 10_000, review_status="pending", **query)
    assert total == 20_000
    assert {item.uuid for item in pending} == set(names[40_000:])
    engine.dispose()


def test_confirmed_record_leaves_the_pending_list(spans):
    _add(spans, [_version(1, "R001"), _version(2, "R002")])
    store = _store(spans)
    query = {"job_uuid": JOBS, "task_uuid": "task"}
    assert store.query_record_list(review_status="pending", **query)[1] == 2

    _add(spans, [_version(3, "R001", at=1, review_status="confirmed")])

    pending, total = store.query_record_list(review_status="pending", **query)
    assert ([item.uuid for item in pending], total) == (["R002"], 1)
    confirmed, total = store.query_record_list(review_status="confirmed", **query)
    assert ([item.uuid for item in confirmed], total) == (["R001"], 1)
    # A late write of an older attempt does not replace the current one.
    _add(spans, [_version(4, "R001", at=2, attempt=0)])
    assert store.query_record_list(review_status="pending", **query)[1] == 1
    # Attempts compare as numbers.
    _add(spans, [_version(5, "R002", attempt=9), _version(6, "R002", attempt=10, summary="ten")])
    items, _ = store.query_record_list(sort_by="uuid", sort_order="asc", **query)
    assert [item.summary for item in items] == ["repeated retrieval", "ten"]


def test_review_saved_in_the_current_second_is_visible_in_a_time_window(spans, monkeypatch):
    now = START.replace(microsecond=900_000)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(record_store, "datetime", Clock)
    created = (START - timedelta(hours=1)).isoformat(sep=" ", timespec="microseconds")
    _add(
        spans,
        [
            _version(1, "R001", at=-(10**10), target_created_at=created),
            _version(2, "R001", at=10**8, target_created_at=created, review_status="confirmed"),
        ],
    )
    store = _store(spans)

    assert store.query_record_list(job_uuid=JOBS, review_status="pending") == ([], 0)
    assert store.query_record_list(job_uuid=JOBS, review_status="confirmed")[1] == 1


@pytest.mark.parametrize("review_first", [False, True])
@pytest.mark.parametrize("index_order", ["ASC", "DESC"])
def test_tied_versions_resolve_the_same_way(spans, review_first, index_order):
    """The same write time cannot let the physical row order choose the state."""
    reviewed = (START + timedelta(seconds=1)).isoformat()
    rows = []
    for number, name in enumerate(["R001", "R002", "R003"]):
        numbers = (number, number + 100) if review_first else (number + 100, number)
        rows.append(_version(numbers[0], name, review_status="confirmed", reviewed_at=reviewed))
        rows.append(_version(numbers[1], name))
    # Without a review time, the primary key still picks one version.
    rows += [_version(200, "R004"), _version(201, "R004", review_status="confirmed")]
    _add(spans, rows if review_first else rows[::-1])
    with spans.begin() as connection:
        connection.exec_driver_sql(
            f"CREATE INDEX record_page_order ON {SPANS.name} (org_id, trace_id {index_order})"
        )
    store = _store(spans)

    pending, total = _read_all(
        store, 1, job_uuid=JOBS, task_uuid="task", review_status="pending", sort_by="uuid"
    )

    assert ([item.uuid for item in pending], total) == (["R004"], 1)


@pytest.mark.parametrize("sort_order", ["asc", "desc"])
@pytest.mark.parametrize(
    "sort_by",
    [
        "uuid",
        "target_id",
        "verdict",
        "review_status",
        "reviewed_at",
        "diagnosed_at",
        "target_created_at",
    ],
)
def test_pages_across_jobs_have_one_stable_order(spans, sort_by, sort_order):
    values = {
        "uuid": None,
        "target_id": ["t-2", "t-1"],
        "verdict": ["bad", "good", "failed"],
        "review_status": ["pending", "confirmed"],
    }.get(
        sort_by,
        [
            "",
            "2026-06-01T10:00:00",
            None,
            "2026-06-01T09:00:00.500000",
            "2026-06-01T09:00:00",
            ...,
            "2026-06-01T10:00:00",
        ],
    )
    expected = {}
    rows = []
    for number in range(23):
        name = f"R{number * 7 % 23:03}"
        value = values[number % len(values)] if values else name
        expected[name] = value if value not in ("", None, ...) else None
        row = {"uuid": name, sort_by: value}
        rows.append(_version(at=number, job_uuid=JOBS[number % 2], number=number, **row))
    _add(spans, rows)

    items, total = _read_all(
        _store(spans),
        4,
        job_uuid=JOBS,
        task_uuid="task",
        sort_by=sort_by,
        sort_order=sort_order,
    )

    present = sorted(name for name in expected if expected[name] is not None)
    present.sort(key=lambda name: expected[name], reverse=sort_order == "desc")
    missing = sorted(name for name in expected if expected[name] is None)
    assert [item.uuid for item in items] == present + missing
    assert total == 23


def test_other_spaces_and_organizations_are_not_listed(spans):
    _add(
        spans,
        [
            _version(1, "mine"),
            _version(2, "other-space", space="space-2", job_uuid="job-private"),
            _version(3, "other-org", org="org-2"),
            # The same primary key and UUID in another organization, with a newer review.
            _version(1, "mine", org="org-2", at=5, review_status="confirmed", summary="secret"),
        ],
    )

    items, total = _store(spans).query_record_list(job_uuid=JOBS, task_uuid="task")

    assert [(item.uuid, item.review_status.value) for item in items] == [("mine", "pending")]
    assert total == 1


def test_records_without_later_fields_keep_their_defaults(spans):
    absent = dict.fromkeys(("attempt", "reviewed_at", "target_created_at", "record.body"), ...)
    _add(spans, [_version(1, "old", **absent), _version(2, "old", at=1, attempt=0, summary="new")])
    _add(spans, [_version(3, "older", model=None, **absent)])

    items, total = _store(spans).query_record_list(
        job_uuid=JOBS, task_uuid="task", sort_by="uuid", sort_order="asc", model="missing_model"
    )

    assert total == 2
    assert [item.summary for item in items] == ["new", "repeated retrieval"]
    assert [(item.owner_id, item.exp_ver_id, item.model) for item in items] == [(None, "", "")] * 2
    assert items[1].reviewed_at is None and items[1].target_created_at is None


def test_filters_apply_to_every_batch_before_the_page_is_cut(spans, monkeypatch):
    monkeypatch.setattr(record_store, "_RECORD_LIST_BATCH_ROWS", 2)

    def row(number, name, category, **attributes):
        body = {
            "uuid": name,
            "job_uuid": "job-a",
            "task_uuid": "task",
            "diagnoser_uuid": "diagnoser",
            "trace_snapshot": {
                "diagnoser_definition": {"uuid": "diagnoser", "category": category},
            },
        }
        return _version(number, name, body=body, exp_ver_id="|12|", **attributes)

    rows = [row(i, f"R{i:03}", "safety" if i % 3 else "outcome", at=i) for i in range(20)]
    # The current version of R001 no longer mentions the keyword.
    rows.append(row(100, "R001", "safety", at=100, summary="Straße"))
    _add(spans, rows)
    store = _store(spans)
    query = {"job_uuid": JOBS, "task_uuid": "task", "sort_by": "uuid", "sort_order": "asc"}
    safety = [f"R{i:03}" for i in range(20) if i % 3]

    items, total = _read_all(store, 3, category="safety", **query)
    assert [item.uuid for item in items] == safety and total == len(safety)
    items, total = _read_all(store, 3, category="safety", keyword="RETRIEVAL", **query)
    assert [item.uuid for item in items] == safety[1:] and total == len(safety) - 1
    assert store.query_record_list(keyword="STRASSE", **query)[1] == 1
    assert store.query_record_list(exp_ver_id=["12"], **query)[1] == 20
    assert store.query_record_list(exp_ver_id=["1"], **query)[1] == 0


def test_version_deleted_after_selection_is_left_out_of_the_page(spans):
    _add(spans, [_version(1, "R001"), _version(2, "R002")])
    store = _store(spans)
    read = store.reader.query

    def delete_then_read(sql, **kwargs):
        with spans.begin() as connection:
            connection.execute(delete(SPANS).where(SPANS.c.trace_id == f"{1:032x}"))
        return read(sql, **kwargs)

    store.reader.query = delete_then_read

    items, _ = store.query_record_list(job_uuid=JOBS, task_uuid="task")

    assert [item.uuid for item in items] == ["R002"]


def test_reader_holds_one_batch_and_releases_its_connection(spans):
    _add(spans, [_version(number, f"R{number:03}") for number in range(7)])
    client = SignozObClient("", engine=spans)
    sql = f"SELECT trace_id FROM {SPANS.name} ORDER BY trace_id"

    batches = list(client.query_batches(sql, batch_size=3))
    assert [len(rows) for rows in batches] == [3, 3, 1]
    assert [row["trace_id"] for rows in batches for row in rows] == [f"{n:032x}" for n in range(7)]

    stopped = client.query_batches(sql, batch_size=3)
    next(stopped)
    stopped.close()
    assert len(client.query(sql)) == 7
    with pytest.raises(SignozQueryError):
        next(client.query_batches("SELECT missing_column FROM missing_table", batch_size=3))


@pytest.mark.parametrize("timeout_sec, completes", [(1, False), (30, True)])
def test_long_read_uses_the_configured_timeout(mysql_url, timeout_sec, completes):
    engine = make_engine(mysql_url)
    with engine.begin() as connection:
        connection.exec_driver_sql("SET SESSION ob_query_timeout = 2000000")
    client = SignozObClient("", engine=engine, timeout_sec=timeout_sec)
    try:
        batches = client.query_batches("SELECT SLEEP(4) AS slept", batch_size=1)
        if completes:
            assert list(batches) == [[{"slept": 0}]]
        else:
            with pytest.raises(SignozQueryError):
                list(batches)
    finally:
        engine.dispose()
