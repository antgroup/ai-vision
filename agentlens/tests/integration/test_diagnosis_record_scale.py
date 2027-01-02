"""Opt-in API traversal using an empty loopback test database (see README)."""

import json
import os
from datetime import datetime, timedelta
from statistics import median
from time import monotonic

import pytest

from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.signoz.dialect import SignozObDialect
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.web.deps import get_record_store

_RECORDS = 60_000
_REVIEWS = 40_000
_LIMIT = 197  # End with a partial page.


def _span(seq, *, org="org", outside=False):
    n = (seq - 1) % _RECORDS + 1
    identity = dict(
        uuid=f"R{n:03d}",
        task_uuid="task",
        job_uuid="private" if outside else f"job-{n % 3}",
        diagnoser_uuid="d",
        diagnoser_version="v1",
        target_type="trace",
        target_id=f"trace-{n}",
    )
    when = datetime(2026, 1, 1) + timedelta(seconds=n % 19)
    attributes = dict(
        identity,
        attempt=1,
        verdict="bad",
        review_status="confirmed" if seq > _RECORDS else "pending",
        summary=f"Result {n}",
        diagnosed_at=when.isoformat() if n % 5 else "",
    )
    space = "other" if outside or org != "org" else "allowed"
    attributes["record.body"] = json.dumps(dict(identity, space_uuid=space))
    return (
        org,
        space,
        f"{n:032x}",
        f"{seq:016x}",
        # Exact Task reads must also keep a legacy row lacking a write time.
        None if seq == _RECORDS else 1_800_000_000_000_000_000 + seq,
        json.dumps(attributes),
    )


@pytest.fixture
def scale_records(engine, app, monkeypatch):
    with engine.begin() as conn:
        conn.exec_driver_sql("""CREATE TABLE scale_records (
            org_id VARCHAR(16), space_id VARCHAR(16), trace_id VARCHAR(32), span_id VARCHAR(16),
            span_name VARCHAR(64), `timestamp` BIGINT, attributes JSON,
            PRIMARY KEY (org_id, space_id, trace_id, span_id))""")
    try:
        store = DiagnosisRecordStore(
            SignozObClient("", engine=engine),
            InMemoryAntcollectorClient(),
            table="scale_records",
            dialect=SignozObDialect(org_id="org"),
        )
        monkeypatch.setitem(app.dependency_overrides, get_record_store, lambda: store)
        insert = "INSERT INTO scale_records VALUES (%s,%s,%s,%s,'diagnosis_record',%s,%s)"
        for start in range(1, _RECORDS + _REVIEWS + 1, 500):
            if start == _RECORDS + 1:
                rows, total = store.query_record_list(
                    ["job-0", "job-1", "job-2"],
                    task_uuid="task",
                    review_status="pending",
                    sort_by="uuid",
                    sort_order="asc",
                    limit=1,
                )
                assert total == _RECORDS and rows[0].uuid == "R001"
            with engine.begin() as conn:
                conn.exec_driver_sql(insert, [_span(i) for i in range(start, start + 500)])
        # Newer revisions of R001 in another organization and an unrequested Job.
        with engine.begin() as conn:
            conn.exec_driver_sql(
                insert,
                [_span(120001, org="other"), _span(120001, outside=True)],
            )
            assert (
                conn.exec_driver_sql("SELECT COUNT(*) FROM scale_records").scalar_one() == 100_002
            )
        yield insert
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE scale_records")


@pytest.mark.skipif(
    os.getenv("AGENTLENS_RUN_SCALE") != "1", reason="opt in to a full 100k-row walk"
)
def test_complete_cross_job_pages(client, engine, scale_records):
    def page(**options):
        response = client.get(
            "/api/v1/diagnosis-records",
            params=dict(
                job_uuid=["job-2", "job-0", "job-1"], task_uuid="task", limit=_LIMIT, **options
            ),
        )
        assert response.status_code == 200
        data = response.json()
        assert all(row["space_uuid"] == "allowed" for row in data["items"])
        return data["items"], data["total"]

    expected = sorted(
        range(1, _RECORDS + 1),
        key=lambda n: (n % 5 == 0, 0 if n % 5 == 0 else -(n % 19), f"R{n:03d}"),
    )
    times = []
    for offset in range(0, _RECORDS, _LIMIT):
        start = monotonic()
        rows, total = page(offset=offset)
        times.append(monotonic() - start)
        assert total == _RECORDS
        assert [(row["uuid"], row["review_status"]) for row in rows] == [
            (f"R{n:03d}", "confirmed" if n <= _REVIEWS else "pending")
            for n in expected[offset : offset + _LIMIT]
        ]
    assert page(offset=_RECORDS) == ([], _RECORDS)
    for state, count, first in [("confirmed", 40_000, "R001"), ("pending", 20_000, "R40001")]:
        rows, total = page(review_status=state, sort_by="uuid", sort_order="asc")
        assert (total, rows[0]["uuid"]) == (count, first)
    rows, total = page(keyword="reSULT", offset=_RECORDS - 2)
    assert total == _RECORDS
    assert [row["uuid"] for row in rows] == [f"R{n:03d}" for n in expected[-2:]]
    print(
        f"{len(times)} pages, first {times[0]:.3f}s, last {times[-1]:.3f}s, "
        f"median {median(times):.3f}s, maximum {max(times):.3f}s"
    )

    # Now make the top write of R001 span more than two 2,048-row fetches.
    # The only later review is in the middle, not at either physical extreme.
    org, space, trace, _, stamp, raw = _span(_RECORDS + 1)
    peers = []
    for index in range(4097):
        state = "falsePositive" if index == 2048 else "confirmed"
        instant = "2026-07-01T12:16:00Z" if index == 2048 else "2026-07-01T18:00:00+05:45"
        attrs = dict(json.loads(raw), review_status=state, reviewed_at=instant)
        peers.append((org, space, trace, f"{200000 + index:016x}", stamp, json.dumps(attrs)))
    with engine.begin() as conn:
        for start in range(0, len(peers), 500):
            conn.exec_driver_sql(scale_records, peers[start : start + 500])
    rows, total = page(review_status="falsePositive")
    assert (total, [row["uuid"] for row in rows]) == (1, ["R001"])
    rows, total = page(review_status="confirmed", sort_by="uuid", sort_order="asc")
    assert (total, rows[0]["uuid"]) == (39_999, "R002")
