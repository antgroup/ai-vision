"""Record list reads against the supported OceanBase / seekdb SigNoz schema."""

import json
import os
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from agentlens.domain.enums import ReviewStatus
from agentlens.infra.signoz.dialect import SignozObDialect
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from tests.unit.infra.signoz import test_dialect_sort_keys as sort_keys

fixed_offset_tz = sort_keys.fixed_offset_tz

_TABLE = "record_list_native"


@pytest.fixture
def record_list_table(engine):
    with engine.begin() as conn:
        conn.execute(
            text(f"""CREATE TABLE {_TABLE} (
            id BIGINT AUTO_INCREMENT PRIMARY KEY, org_id VARCHAR(64),
            space_id VARCHAR(64), span_name VARCHAR(64),
            `timestamp` BIGINT, attributes JSON)""")
        )
    try:
        yield engine
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"DROP TABLE {_TABLE}"))


def _store(engine):
    return DiagnosisRecordStore(
        SignozObClient("", engine=engine),
        Mock(),
        table=_TABLE,
        dialect=SignozObDialect(org_id="local"),
    )


def _nanos(value: datetime) -> int:
    return int(value.timestamp()) * 1_000_000_000 + value.microsecond * 1_000


def _row(uuid, written: datetime, *, org="local", **attributes):
    values = {
        "uuid": uuid,
        "task_uuid": "t-1",
        "job_uuid": "j-1",
        "diagnoser_uuid": "dg-1",
        "diagnoser_version": "v1",
        "target_type": "trace",
        "target_id": f"trace-{uuid}",
        "owner_id": "owner-1",
        "exp_ver_id": "",
        "model": "",
        "verdict": "bad",
        "review_status": "pending",
        "summary": f"summary {uuid}",
        "reviewed_at": "",
        "diagnosed_at": (datetime.now() - timedelta(hours=2)).isoformat(),
        "target_created_at": (datetime.now() - timedelta(days=1)).isoformat(
            sep=" ", timespec="microseconds"
        ),
        "attempt": 1,
    }
    values.update(attributes)
    values["record.body"] = json.dumps(values)
    return {
        "org_id": org,
        "space_id": "space-1",
        "span_name": "diagnosis_record",
        "timestamp": _nanos(written),
        "attributes": json.dumps(values),
    }


def _insert(engine, rows):
    with engine.begin() as conn:
        conn.execute(
            text(
                f"INSERT INTO {_TABLE} (org_id, space_id, span_name, `timestamp`, attributes) "
                "VALUES (:org_id, :space_id, :span_name, :timestamp, :attributes)"
            ),
            rows,
        )


def test_native_record_list_dedups_filters_and_pages(record_list_table):
    logical = int(os.environ.get("RECORD_LIST_TEST_LOGICAL", "6000"))
    revisions = logical * 2 // 3
    base = datetime.now() - timedelta(days=2)
    jobs = [f"j-{i}" for i in range(5)]
    uuids = ["R001"] + [f"r-{i:05d}" for i in range(1, logical)]

    def version(i, *, reviewed=False):
        written = base + timedelta(seconds=logical + revisions - i if reviewed else i)
        return _row(
            uuids[i],
            written,
            job_uuid=jobs[i % len(jobs)],
            diagnosed_at=base.isoformat(),
            target_created_at=base.isoformat(sep=" "),
            review_status="confirmed" if reviewed else "pending",
            reviewed_at=written.isoformat() if reviewed else "",
        )

    rows = [version(i) for i in range(logical)]
    rows.extend(version(i, reviewed=True) for i in reversed(range(revisions)))
    _insert(record_list_table, rows)
    store = _store(record_list_table)

    limit = 200
    for offset in range(0, logical + limit, limit):
        items, total = store.query_record_list(job_uuid=jobs, limit=limit, offset=offset)
        assert total == logical
        assert [item.uuid for item in items] == uuids[offset : offset + limit]
        for i, item in enumerate(items, offset):
            assert item.review_status == (
                ReviewStatus.CONFIRMED if i < revisions else ReviewStatus.PENDING
            )

    pending = uuids[revisions:]
    for offset in range(0, len(pending) + limit, limit):
        items, total = store.query_record_list(
            job_uuid=jobs, review_status="pending", limit=limit, offset=offset
        )
        assert total == len(pending)
        assert [item.uuid for item in items] == pending[offset : offset + limit]
    items, total = store.query_record_list(
        job_uuid=jobs, review_status="confirmed", keyword="trace-R001"
    )
    assert total == 1
    assert [(item.uuid, item.review_status) for item in items] == [("R001", ReviewStatus.CONFIRMED)]

    items, total = store.query_record_list(
        job_uuid=jobs,
        category="process",
        frozen_diagnoser_by_task={"t-1": ["dg-1"]},
        offset=logical - 1,
        limit=1,
    )
    assert total == logical
    assert [item.uuid for item in items] == uuids[-1:]


def test_native_datetime_sort_key_matches_python_rank(record_list_table, fixed_offset_tz):
    dialect = SignozObDialect(org_id="local")
    values = sort_keys.DATETIME_CORPUS
    _insert(
        record_list_table,
        [
            {
                "org_id": "local",
                "space_id": str(i),
                "span_name": "corpus",
                "timestamp": i,
                "attributes": json.dumps({"v": value}),
            }
            for i, value in enumerate(values)
        ],
    )
    key = dialect.datetime_sort_key(dialect.col("attributes.v"), offset_param="offset")
    with record_list_table.connect() as conn:
        original = conn.scalar(text("SELECT @@SESSION.sql_mode"))
        try:
            conn.execute(text("SET SESSION sql_mode = 'STRICT_ALL_TABLES,NO_ZERO_DATE'"))
            keys = conn.execute(
                text(f"SELECT {key} AS k FROM {_TABLE} ORDER BY `timestamp`"),
                {"offset": sort_keys.local_offset_us()},
            ).scalars()
            sort_keys.assert_sort_keys_match(values, [None if k is None else int(k) for k in keys])
        finally:
            conn.execute(text("SET SESSION sql_mode = :mode"), {"mode": original})


def test_native_record_list_ignores_malformed_attempts(record_list_table):
    now = datetime.now() - timedelta(hours=1)
    rows = [_row("r", now - timedelta(hours=1), summary="valid")]
    for attempt in ("15oops", "1.2", "2147483648", "999999999999999999999999"):
        rows.append(_row("r", now, attempt=attempt, summary="invalid"))
    _insert(record_list_table, rows)
    items, total = _store(record_list_table).query_record_list(job_uuid="j-1")
    assert total == 1
    assert [item.summary for item in items] == ["valid"]


def test_native_record_list_isolates_org_and_exact_text(record_list_table):
    written = datetime.now() - timedelta(hours=3)
    _insert(
        record_list_table,
        [
            _row("r-A", written, summary="plain cafe", model="model-a"),
            _row("r-a", written, owner_id="Owner-1", summary="café", model="Model-A"),
            _row(
                "r-A",
                written,
                org="foreign",
                review_status="confirmed",
                reviewed_at=written.isoformat(),
                summary="foreign",
            ),
            _row("r-null", written, attempt=None, model="old"),
            _row(
                "r-null",
                written + timedelta(hours=1),
                attempt=None,
                model=None,
                summary="newer null attempt",
            ),
        ],
    )
    store = _store(record_list_table)

    items, total = store.query_record_list(job_uuid="j-1", sort_by="uuid", sort_order="asc")
    assert total == 3
    assert [(item.uuid, item.review_status.value, item.summary) for item in items] == [
        ("r-A", "pending", "plain cafe"),
        ("r-a", "pending", "café"),
        ("r-null", "pending", "newer null attempt"),
    ]
    items, total = store.query_record_list(job_uuid="j-1", owner_id="owner-1")
    assert {item.uuid for item in items} == {"r-A", "r-null"}
    items, total = store.query_record_list(job_uuid="j-1", owner_id="Owner-1")
    assert [item.uuid for item in items] == ["r-a"]
    items, total = store.query_record_list(job_uuid="j-1", keyword="cafe")
    assert [item.uuid for item in items] == ["r-A"]
    items, total = store.query_record_list(job_uuid="j-1", keyword="CAFÉ")
    assert [item.uuid for item in items] == ["r-a"]
    items, total = store.query_record_list(job_uuid="j-1", review_status="confirmed")
    assert (items, total) == ([], 0)
    items, total = store.query_record_list(job_uuid="j-1", model="model-a")
    assert total == 1
    assert [item.uuid for item in items] == ["r-A"]
    items, total = store.query_record_list(job_uuid="j-1", model="missing_model")
    assert total == 1
    assert [(item.uuid, item.model) for item in items] == [("r-null", "")]
