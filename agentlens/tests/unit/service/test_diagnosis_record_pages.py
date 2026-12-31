"""Exercise the HTTP list against an isolated SigNoz-shaped OceanBase/seekdb table."""

import json
import time
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.signoz.dialect import SignozObDialect, period_to_unix_nano
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.service.diagnosis_record_store import (
    DiagnosisRecordStore,
    _dict_from_record,
    _promoted_attributes,
)
from agentlens.web.deps import get_record_store
from tests.unit.service.test_diagnosis_record_store import _make, _make_store
from tests.unit.web.routes.test_record_category_retention import _definition

_CREATE_TABLE = """
CREATE TABLE record_pages (
    org_id VARCHAR(64) NOT NULL, space_id VARCHAR(64) NOT NULL,
    trace_id VARCHAR(64) NOT NULL, span_id VARCHAR(32) NOT NULL,
    span_name VARCHAR(64) NOT NULL, `timestamp` BIGINT, attributes JSON,
    PRIMARY KEY (org_id, space_id, trace_id, span_id)
)
"""
_INSERT = text("""
    INSERT INTO record_pages
    (org_id, space_id, trace_id, span_id, span_name, `timestamp`, attributes)
    VALUES (:org, :space, :trace, :span, :name, :ts, :attrs)
""")


def _span(number, created, *, reviewed=False, snapshot=None, **overrides):
    uuid = f"R{number:03d}"
    job = f"job-{number % 2}"
    identity = dict(
        uuid=uuid,
        job_uuid=job,
        task_uuid=f"task-{number % 2}",
        diagnoser_uuid="dg",
        diagnoser_version="v1",
        target_type="trace",
        target_id=f"trace-{uuid}",
    )
    body = {**identity, "space_uuid": "space"}
    if snapshot is not None:
        body["trace_snapshot"] = snapshot
    attrs = {
        **identity,
        "verdict": "bad",
        "review_status": "confirmed" if reviewed else "pending",
        "summary": uuid,
        "attempt": 1,
        "target_created_at": created.isoformat(sep=" ", timespec="microseconds"),
        "diagnosed_at": None if number % 5 == 0 else created.isoformat(),
        "reviewed_at": (created + timedelta(seconds=1)).isoformat() if reviewed else "",
        "record.body": json.dumps(body),
        **overrides,
    }
    return {
        "org": "org",
        "space": "space",
        "trace": uuid,
        "span": "review" if reviewed else "original",
        "name": "diagnosis_record",
        "ts": period_to_unix_nano(created.isoformat()) + int(reviewed),
        "attrs": json.dumps(attrs),
    }


def _insert(engine, rows):
    with engine.begin() as conn:
        conn.execute(_INSERT, rows)


@pytest.fixture
def native_store(client, engine):
    with engine.begin() as conn:
        conn.execute(text(_CREATE_TABLE))
    reader = SignozObClient("", engine=engine)
    store = DiagnosisRecordStore(
        reader,
        InMemoryAntcollectorClient(),
        table="record_pages",
        dialect=SignozObDialect(org_id="org"),
    )
    client.app.dependency_overrides[get_record_store] = lambda: store
    try:
        yield store
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE record_pages"))


@pytest.fixture
def list_records(client, native_store, monkeypatch):
    reader = native_store.reader
    query = reader.query
    iter_query = reader.iter_query
    reads = []
    streams = []

    def measured_query(sql, **kwargs):
        result = query(sql, **kwargs)
        reads.append(len(result))
        return result

    def measured_stream(sql, **kwargs):
        streams.append((sql, kwargs["batch_size"]))
        yield from iter_query(sql, **kwargs)

    monkeypatch.setattr(reader, "query", measured_query)
    monkeypatch.setattr(reader, "iter_query", measured_stream)

    def fetch(**params):
        reads.clear()
        streams.clear()
        response = client.get(
            "/api/v1/diagnosis-records",
            params={"job_uuid": ["job-1", "job-0"], **params},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert len(data["items"]) <= params.get("limit", 50)
        if params.get("category") or params.get("keyword") or time.daylight:
            assert len(streams) == 1 and streams[0][1] <= 200
            if not params.get("category"):
                assert "record.body" not in streams[0][0]
            assert reads == ([len(data["items"])] if data["items"] else [])
        else:
            assert not streams
            assert len(reads) == 1 and reads[0] <= params.get("limit", 50), reads
        return data

    return fetch


@pytest.fixture(params=["native", "flat"])
def review_store(request, client, engine, native_store, monkeypatch):
    if request.param == "flat":
        store = _make_store()
        client.app.dependency_overrides[get_record_store] = lambda: store
        return store

    # Flush each synthetic append into the same SQL table the HTTP reader sees.
    writer = native_store.writer
    write_span = writer.write_span

    def append(table, name, attributes, body, *, start_time=None):
        write_span(table, name, attributes, body, start_time=start_time)
        row = _span(1, start_time or datetime.now())
        row["span"] = str(len(writer.records[table]))
        row["attrs"] = json.dumps({**attributes, "record.body": json.dumps(body)})
        _insert(engine, [row])

    monkeypatch.setattr(writer, "write_span", append)
    return native_store


def _write_review(store, written, status, reviewed_at, *, attempt=10):
    record = _make(uuid="R001", job_uuid="job-1")
    record.target_created_at = written
    body = _dict_from_record(record)
    body.update(attempt=attempt, review_status=status, reviewed_at=reviewed_at)
    # Keep the original Z, offset, empty string and JSON null representations.
    attrs = {**_promoted_attributes(body), "reviewed_at": reviewed_at}
    store.writer.write_span(store.table, "diagnosis_record", attrs, body, start_time=written)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    ("other", "winner", "expected_code"),
    [
        (("pending", None), ("confirmed", None), 409),
        (("skipped", "2026-12-01T10:00:00+08:00"), ("confirmed", "2026-12-01T03:00:00Z"), 409),
        (("skipped", "2026-11-30T18:59:59-08:00"), ("confirmed", "2026-12-01T03:00:00Z"), 409),
        (("skipped", "2026-12-01T10:00:00+08:00"), ("falsePositive", "2026-12-01T02:00:00Z"), 409),
        (("cannotJudge", ""), ("confirmed", None), 409),
        (("confirmed", None), ("falsePositive", None), 409),
        (("confirmed", None), ("skipped", "2026-12-01T03:00:00Z"), 200),
        (("skipped", "2026-12-01T03:00:00Z"), ("cannotJudge", "2026-12-01T03:00:00.000001Z"), 200),
    ],
)
def test_tied_review_versions(client, review_store, reverse, other, winner, expected_code):
    written = datetime.now() - timedelta(hours=1)
    versions = [winner, other] if reverse else [other, winner]
    for status, reviewed_at in versions:
        _write_review(review_store, written, status, reviewed_at)

    def listed(**filters):
        res = client.get(
            "/api/v1/diagnosis-records", params={"job_uuid": ["job-0", "job-1"], **filters}
        )
        assert res.status_code == 200, res.text
        return res.json()

    page = listed()
    assert page["total"] == 1
    assert [row["review_status"] for row in page["items"]] == [winner[0]]
    assert listed(review_status=other[0]) == {"items": [], "total": 0}
    assert listed(review_status=winner[0], keyword="trace") == page
    path = "/api/v1/diagnosis-record/R001"
    detail = client.get(path)
    assert detail.status_code == 200, detail.text
    feedback = client.post(path + "/feedback", json={"review_status": "confirmed"})
    assert (detail.json()["review_status"], feedback.status_code) == (winner[0], expected_code)
    assert detail.json()["reviewed_at"] == page["items"][0]["reviewed_at"]
    if expected_code == 200:
        assert feedback.json()["review_status"] == "confirmed"
        assert listed(review_status="confirmed")["total"] == 1
        assert (
            client.post(path + "/feedback", json={"review_status": "confirmed"}).status_code == 409
        )
    writes = review_store.writer.records[review_store.table]
    assert len(writes) == (2 if expected_code == 409 else 3)
    assert writes[-1]["attributes.attempt"] == 10


def test_review_ties_use_the_local_offset_at_review_time(review_store, monkeypatch):
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", "America/New_York")
            time.tzset()
            written = datetime.now() - timedelta(hours=1)
            # Noon in New York in July is 16:00Z, even in a winter process.
            _write_review(review_store, written, "skipped", "2026-07-15T12:00:00")
            _write_review(review_store, written, "confirmed", "2026-07-15T16:30:00Z")
            for sort_by in ("uuid", "reviewed_at"):
                items, total = review_store.query_record_list(
                    "job-1", review_status="confirmed", sort_by=sort_by
                )
                assert total == 1 and items[0].uuid == "R001"
            assert review_store.get_record("R001").review_status == "confirmed"
    finally:
        time.tzset()


def test_attempt_and_write_precede_review_state(review_store):
    written = datetime.now() - timedelta(hours=1)
    _write_review(review_store, written + timedelta(seconds=1), "confirmed", None, attempt=2)
    _write_review(review_store, written, "falsePositive", None)
    _write_review(review_store, written + timedelta(microseconds=1), "pending", None)
    items, total = review_store.query_record_list("job-1", review_status="pending")
    assert total == 1 and items[0].uuid == "R001"
    assert review_store.get_record("R001").review_status == "pending"


@pytest.mark.parametrize("review_first", [True, False])
def test_reviews_between_pages_and_equal_version_times(engine, list_records, review_first):
    created = datetime.now() - timedelta(hours=1)
    first = _span(1, created)
    first["span"] = "b" if review_first else "a"
    second = _span(2, created, attempt="10")
    stale = _span(2, created, reviewed=True, attempt="2", verdict="good")
    _insert(engine, [first, second, stale])
    pending = dict(review_status="pending", limit=1)
    page = list_records(**pending)
    assert page["total"] == 2
    assert page["items"][0]["uuid"] == "R001"

    # Commit an append on another connection between two HTTP reads. The exact
    # period tie must not resurrect the original even if it sorts first by span ID.
    definition = _definition("outcome", uuid="dg")
    snapshot = {
        "schema_version": 3,
        "score_policy_version": "lightweight-v1",
        "diagnoser_definition": {**definition, "spec": {"prompt": "private-prompt"}},
    }
    reviewed = _span(1, created, reviewed=True, snapshot=snapshot, reviewed_at="")
    reviewed["span"] = "a" if review_first else "b"
    reviewed["ts"] = first["ts"]
    _insert(engine, [reviewed])
    assert list_records(offset=1, **pending) == {"items": [], "total": 1}
    assert list_records(**pending)["items"][0]["uuid"] == "R002"
    confirmed = list_records(review_status="confirmed")
    assert confirmed["total"] == 1
    assert confirmed["items"][0]["uuid"] == "R001"
    assert confirmed["items"][0]["diagnoser_definition"] == definition
    assert "private-prompt" not in json.dumps(confirmed)
    # The verdict contract deliberately selects physical candidates first.
    assert list_records(verdict="good", review_status="confirmed")["items"][0]["uuid"] == "R002"


def test_append_between_keyword_scan_and_page_lookup(engine, list_records, client, monkeypatch):
    now = datetime.now().replace(microsecond=500000)
    created = now - timedelta(hours=1)

    class Clock(datetime):
        @classmethod
        def now(cls):
            return now

    monkeypatch.setattr("agentlens.service.diagnosis_record_store.datetime", Clock)
    _insert(engine, [_span(1, created)])
    reader = client.app.dependency_overrides[get_record_store]().reader
    scan = reader.iter_query

    def append_after_scan(*args, **kwargs):
        yield from scan(*args, **kwargs)
        review = _span(1, created, reviewed=True)
        # Feedback already visible in the current second must pass the write bound.
        review["ts"] = period_to_unix_nano(now.isoformat()) - 1
        _insert(engine, [review])

    with monkeypatch.context() as patch:
        patch.setattr(reader, "iter_query", append_after_scan)
        page = list_records(keyword="r001", review_status="pending")
    assert page["total"] == 1 and page["items"][0]["review_status"] == "pending"
    assert list_records(keyword="r001", review_status="pending") == {"items": [], "total": 0}
    assert list_records(keyword="r001", review_status="confirmed")["total"] == 1


def test_removed_span_during_filtered_read_fails_instead_of_returning_a_short_page(
    engine, list_records, client, monkeypatch
):
    created = datetime.now() - timedelta(hours=1)
    _insert(engine, [_span(1, created), _span(2, created)])
    reader = client.app.dependency_overrides[get_record_store]().reader
    scan = reader.iter_query

    def delete_after_scan(*args, **kwargs):
        yield from scan(*args, **kwargs)
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM record_pages WHERE trace_id = 'R001'"))

    monkeypatch.setattr(reader, "iter_query", delete_after_scan)
    response = client.get(
        "/api/v1/diagnosis-records",
        params={"job_uuid": ["job-0", "job-1"], "keyword": "trace"},
    )
    assert response.status_code == 503
    assert response.json()["code"] == "external_unavailable"


def test_exact_task_includes_legacy_null_times(engine, list_records):
    created = datetime.now() - timedelta(days=40)
    first = _span(1, created, target_created_at=None, attempt=None)
    first["ts"] = None
    _insert(engine, [first, _span(3, created, target_created_at="")])
    assert list_records()["total"] == 0
    for order in ("asc", "desc"):
        page = list_records(task_uuid="task-1", sort_by="target_created_at", sort_order=order)
        assert page["total"] == 2
        assert [(row["uuid"], row["target_created_at"]) for row in page["items"]] == [
            ("R001", None),
            ("R003", None),
        ]


def test_legacy_filters_and_physical_scope(engine, list_records):
    created = datetime.now() - timedelta(hours=2)
    model = "Provider's/Foo:2"
    legacy = _span(1, created)
    current = _span(2, created, owner_id="owner", model=model, exp_ver_id="|12|123|")
    nulls = _span(3, created, owner_id=None, model=None, exp_ver_id=None)
    long_tokens = "|" + "|".join(str(i) for i in range(1000, 1201)) + "|"
    _insert(
        engine,
        [
            legacy,
            current,
            nulls,
            _span(4, created, exp_ver_id=long_tokens, model="other"),
            {**_span(1, created, reviewed=True), "org": "foreign"},
            {**_span(1, created, job_uuid="other-job", summary="foreign"), "space": "other-space"},
            {**_span(5, created), "name": "task_stats"},
        ],
    )
    result = list_records(job_uuid=["job-0", "job-1", "job-0"])
    assert result["total"] == 4
    assert [row["summary"] for row in result["items"]] == ["R001", "R002", "R003", "R004"]
    first = result["items"][0]
    assert first["owner_id"] is None and first["model"] == first["exp_ver_id"] == ""
    assert first["review_status"] == "pending"
    assert result["items"][2]["exp_ver_id"] == ""
    assert list_records(exp_ver_id="12")["total"] == 1
    assert list_records(exp_ver_id="1200")["items"][0]["exp_ver_id"] == long_tokens
    assert list_records(owner_id="owner", model=model, exp_ver_id=["12", "19"])["total"] == 1
    assert list_records(owner_id="OWNER")["total"] == 0
    assert list_records(model=model.lower())["total"] == 0
    assert list_records(model="missing_model")["total"] == 2
    assert list_records(model=["missing_model", model])["total"] == 3


def test_time_sorts_use_instants_then_uuid_and_keep_nulls_last(engine, list_records):
    created = (datetime.now() - timedelta(hours=1)).replace(microsecond=0)
    instant = created.astimezone(UTC)
    values = [
        None,
        "",
        (instant - timedelta(seconds=1)).isoformat(),
        created.isoformat(),
        instant.isoformat().replace("+00:00", "Z"),
        str(int(instant.timestamp()) * 1000 + 1),
        instant.astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat(),
        (instant + timedelta(seconds=2)).astimezone(timezone(timedelta(hours=-7))).isoformat(),
    ]
    _insert(engine, [_span(i, created, diagnosed_at=value) for i, value in enumerate(values, 1)])
    for order, expected in (
        ("asc", [3, 4, 5, 7, 6, 8, 1, 2]),
        ("desc", [8, 6, 4, 5, 7, 3, 1, 2]),
    ):
        pages = [list_records(sort_order=order, offset=i, limit=1) for i in range(len(values))]
        assert all(page["total"] == len(values) for page in pages)
        assert [page["items"][0]["uuid"] for page in pages] == [f"R{i:03d}" for i in expected]


def test_local_sort_times_use_the_offset_at_the_record_date(engine, list_records, monkeypatch):
    created = datetime.now() - timedelta(days=1)
    _insert(
        engine,
        [
            _span(1, created, diagnosed_at="2026-01-15T12:00:00"),
            _span(2, created, diagnosed_at="2026-01-15T17:00:00Z"),
            _span(3, created, diagnosed_at="2026-07-15T12:00:00"),
            _span(4, created, diagnosed_at="2026-07-15T16:00:00Z"),
        ],
    )
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", "America/New_York")
            time.tzset()
            for direction, expected in (
                ("asc", ["R001", "R002", "R003", "R004"]),
                ("desc", ["R003", "R004", "R001", "R002"]),
            ):
                for filters in ({}, {"keyword": "trace"}):
                    page = list_records(sort_order=direction, **filters)
                    assert [item["uuid"] for item in page["items"]] == expected
    finally:
        time.tzset()


def test_keyword_and_historical_category_count_matching_winners(engine, list_records):
    created = datetime.now() - timedelta(days=1)
    snapshot = {
        "schema_version": 3,
        "score_policy_version": "lightweight-v1",
        "diagnoser_definition": _definition("safety", uuid="dg"),
        "spans": ["private-trace"],
    }
    rows = [_span(n, created, summary="Straße", snapshot=snapshot) for n in range(1, 131)]
    rows.append(_span(1, created, reviewed=True, summary="revised"))
    _insert(engine, rows)

    for filters in (
        {"keyword": "STRASSE"},
        {"category": "safety"},
        {"keyword": "trace-r", "category": "safety"},
    ):
        page = list_records(**filters, offset=127, limit=7, sort_by="uuid", sort_order="asc")
        assert page["total"] == 129
        assert [item["uuid"] for item in page["items"]] == ["R129", "R130"]
        assert page["items"][0]["diagnoser_definition"] == snapshot["diagnoser_definition"]
        assert "private-trace" not in json.dumps(page)
    assert list_records(keyword="STRASSE", review_status="confirmed") == {"items": [], "total": 0}
