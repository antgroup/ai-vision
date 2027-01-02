"""Exercise actual revision windows and the bounded application-filter path."""

import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from agentlens.domain.enums import ReviewStatus
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.signoz.client import InMemorySignozClient, SignozQueryError
from agentlens.infra.signoz.dialect import SignozObDialect
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.service import diagnosis_record_store as records
from agentlens.web.deps import get_record_store
from tests.unit.service.test_diagnosis_record_store import _make

_TIME = "2026-07-01 10:00:00"


def _attributes(uuid, job="a", attempt=1, state="pending", diagnosed=_TIME):
    identity = dict(
        uuid=uuid,
        task_uuid="task",
        job_uuid=job,
        diagnoser_uuid="d",
        diagnoser_version="v1",
        target_type="trace",
        target_id=uuid,
    )
    return {
        **identity,
        "attempt": attempt,
        "verdict": "bad",
        "review_status": state,
        "diagnosed_at": diagnosed,
        "summary": "Straße",
        "record.body": json.dumps(dict(identity, space_uuid="allowed")),
    }


def _flat(**kwargs):
    fields = _attributes(**kwargs)
    return {
        "name": "diagnosis_record",
        "period": _TIME,
        **{f"attributes.{k}": v for k, v in fields.items()},
    }


def test_batch_cut_inside_one_uuid_and_last_match(monkeypatch):
    monkeypatch.setattr(records, "_LIST_BATCH_SIZE", 2)
    table = [_flat(uuid="A", attempt=1) for _ in range(5)]
    table += [
        _flat(uuid="A", attempt=2, state="confirmed"),
        _flat(uuid="a"),
        _flat(uuid="Z", job="b"),
        _flat(uuid="z", job="hidden"),
    ]
    store = records.DiagnosisRecordStore(
        InMemorySignozClient({"spans": table}), InMemoryAntcollectorClient(), table="spans"
    )
    items, total = store.query_record_list(
        ["a", "b"],
        task_uuid="task",
        keyword="STRASSE",
        review_status="pending",
        limit=1,
        offset=1,
    )
    assert total == 2
    assert [item.uuid for item in items] == ["a"]


def test_cursor_must_advance(monkeypatch):
    monkeypatch.setattr(records, "_LIST_BATCH_SIZE", 1)

    class Stalled:
        def query(self, sql, **kwargs):
            return [_flat(uuid="same")]

    store = records.DiagnosisRecordStore(Stalled(), InMemoryAntcollectorClient(), table="spans")
    with pytest.raises(SignozQueryError, match="did not advance"):
        store.query_record_list("a", task_uuid="task")


@pytest.fixture
def record_store(engine):
    with engine.begin() as conn:
        conn.exec_driver_sql("""CREATE TABLE page_records (
            org_id VARCHAR(32), space_id VARCHAR(32), trace_id VARCHAR(32), span_id VARCHAR(16),
            span_name VARCHAR(64), `timestamp` BIGINT, attributes JSON,
            PRIMARY KEY(org_id, space_id, trace_id, span_id))""")

    def append(seq, org="org", stamp=None, attrs=None, **fields):
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO page_records VALUES (%s,'allowed','tr',%s,'diagnosis_record',%s,%s)",
                (
                    org,
                    str(seq),
                    stamp or 1_800_000_000_000_000_000 + seq,
                    json.dumps(attrs or _attributes(**fields)),
                ),
            )

    try:
        yield (
            records.DiagnosisRecordStore(
                SignozObClient("", engine=engine),
                InMemoryAntcollectorClient(),
                table="page_records",
                dialect=SignozObDialect(org_id="org"),
            ),
            append,
        )
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE page_records")


def _version(state, reviewed=None, attempt=2, job="j-1"):
    body = records._dict_from_record(_make(uuid="equal", job_uuid=job))
    body.update(space_uuid="allowed", attempt=attempt, review_status=state, reviewed_at=reviewed)
    return {**records._promoted_attributes(body), "record.body": json.dumps(body)}


def test_feedback_collision_uses_one_winner_before_filter_detail_and_post(
    record_store, monkeypatch, client, app
):
    store, append = record_store
    monkeypatch.setitem(app.dependency_overrides, get_record_store, lambda: store)
    monkeypatch.setattr(records, "_LIST_BATCH_SIZE", 1)
    stamp = time.time_ns() - 120_000_000_000
    append(1, stamp=stamp, attrs=_version("pending"))
    append(2, stamp=stamp, attrs=_version("confirmed", "2026-07-01T03:00:00Z", job="j-2"))
    # Lexical order would incorrectly prefer the wall time 10:00 over 03:00 UTC.
    append(3, stamp=stamp, attrs=_version("skipped", "2026-07-01T10:00:00+08:00"))
    append(4, stamp=stamp, attrs=_version("pending", attempt=3), org="other")
    other = _attributes(uuid="other", job="j-1")
    other["task_uuid"] = "t-1"
    append(5, stamp=stamp, attrs=other)
    options = dict(job_uuid=["j-1", "j-2"], sort_by="reviewed_at", limit=1)
    # A different request scope must not let the latest review leak into a single Job.
    assert store.query_record_list("j-1", task_uuid="t-1")[0][0].review_status.value == "skipped"
    for keyword in (None, "TRACE"):
        rows, total = store.query_record_list(
            **options, keyword=keyword, review_status="confirmed", task_uuid="t-1"
        )
        assert (total, [(r.uuid, r.review_status.value) for r in rows]) == (
            1,
            [("equal", "confirmed")],
        )
        pending, count = store.query_record_list(
            **options, keyword=keyword, review_status="pending", task_uuid="t-1"
        )
        assert (count, [r.uuid for r in pending]) == ((0, []) if keyword else (1, ["other"]))
        assert store.query_record_list(
            **options, keyword=keyword, review_status="confirmed", task_uuid="t-1", offset=1
        ) == ([], 1)
    assert store.get_record("equal").review_status == ReviewStatus.CONFIRMED
    path = "/api/v1/diagnosis-record/equal"
    assert client.get(path).json()["review_status"] == "confirmed"
    assert client.post(path + "/feedback", json={"review_status": "skipped"}).status_code == 409


@pytest.mark.parametrize(
    ("older", "newer", "expected"),
    [
        (None, None, "falsePositive"),
        ("²" * 18, None, "falsePositive"),
        ("2026-07-01T11:00:00+08:00", "2026-07-01T03:00:00Z", "falsePositive"),
        ("2026-07-01T03:00:00Z", "1800000000000", "cannotJudge"),
        ("1800000000000000000", "1800000000000000001", "cannotJudge"),
    ],
)
def test_review_instant_then_terminal_state_only_break_exact_ties(
    record_store, older, newer, expected
):
    store, append = record_store
    stamp = (time.time_ns() - 120_000_000_000) // 1000 * 1000
    append(9, stamp=stamp, attrs=_version("falsePositive", older))
    append(1, stamp=stamp, attrs=_version("cannotJudge", newer))

    def check(status):
        items, total = store.query_record_list("j-1", task_uuid="t-1")
        assert (total, [r.review_status.value for r in items]) == (1, [status])
        assert store.get_record("equal").review_status.value == status

    check(expected)
    append(2, stamp=stamp + 1, attrs=_version("pending"))
    check("pending")
    append(3, stamp=stamp - 1, attrs=_version("skipped", attempt=3))
    check("skipped")


def test_equal_terminal_reviews_have_a_stable_span_key_and_version(record_store):
    store, append = record_store
    reviewed = datetime.now() - timedelta(seconds=20)
    instant = reviewed.isoformat(timespec="microseconds")
    stamp = time.time_ns() - 10_000_000_000
    append(9, stamp=stamp, attrs=_version("confirmed", instant))
    append(1, stamp=stamp, attrs=_version("falsePositive", instant))
    for order in ("asc", "desc"):
        items, total = store.query_record_list("j-1", task_uuid="t-1", sort_order=order)
        assert (total, [r.review_status.value for r in items]) == (1, ["confirmed"])
    assert store.get_record("equal").review_status == ReviewStatus.CONFIRMED
    version = store.get_record_version("equal", attempt=2, reviewed_at=reviewed)
    assert version.review_status == ReviewStatus.CONFIRMED


def test_flat_boundary_does_not_discard_late_peer(monkeypatch):
    monkeypatch.setattr(records, "_LIST_BATCH_SIZE", 2)
    table = []
    for attrs in [_version("pending") for _ in range(5)] + [_version("confirmed")]:
        table.append(
            {
                "name": "diagnosis_record",
                "period": _TIME,
                **{f"attributes.{k}": v for k, v in attrs.items()},
            }
        )
    store = records.DiagnosisRecordStore(
        InMemorySignozClient({"spans": table}), InMemoryAntcollectorClient(), table="spans"
    )
    for _ in range(2):
        assert store.query_record_list("j-1", task_uuid="t-1", review_status="pending") == ([], 0)
        assert store.get_record("equal").review_status == ReviewStatus.CONFIRMED
        table.reverse()


def test_sqlite_flat_boundary_and_detail_use_the_same_version(monkeypatch):
    monkeypatch.setattr(records, "_LIST_BATCH_SIZE", 2)
    period = (datetime.now() - timedelta(minutes=1)).isoformat(sep=" ")
    versions = [_version("pending") for _ in range(5)] + [_version("confirmed")]
    fields = ", ".join(f"`attributes.{k}`" for k in versions[0])
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute(f"CREATE TABLE spans (name, period, {fields})")
        for attrs in versions:
            placeholders = ", ".join("?" for _ in attrs)
            db.execute(
                f"INSERT INTO spans VALUES ('diagnosis_record', ?, {placeholders})",
                (period, *attrs.values()),
            )

        class Reader:
            def query(self, sql, *, parameters=None):
                rows = [dict(row) for row in db.execute(sql, parameters or {})]
                assert len(rows) <= 2
                return rows

        store = records.DiagnosisRecordStore(Reader(), InMemoryAntcollectorClient(), table="spans")
        assert store.query_record_list("j-1", task_uuid="t-1", review_status="pending") == ([], 0)
        assert store.get_record("equal").review_status == ReviewStatus.CONFIRMED


def test_rank_before_review_across_jobs_and_requery_after_feedback(record_store):
    store, append = record_store
    append(1, uuid="r1", attempt=2)
    append(2, uuid="r2", job="b", diagnosed="2026-07-01T10:00:00.0")
    append(3, uuid="r3", diagnosed=None)
    append(4, uuid="r4", job="b", diagnosed="")
    append(5, uuid="r5", diagnosed=_TIME + ".01")
    append(6, uuid="r1", attempt=1, state="skipped")
    append(7, uuid="r1", attempt=3, org="other", state="skipped")
    append(8, uuid="other", job="hidden")
    query = dict(job_uuid=["b", "a"], task_uuid="task", review_status="pending", limit=2)

    def page(offset, order="desc"):
        items, total = store.query_record_list(**query, offset=offset, sort_order=order)
        assert all(item.space_uuid == "allowed" and item.model == "" for item in items)
        return [item.uuid for item in items], total

    assert page(0) == (["r5", "r1"], 5)
    assert page(2) == (["r2", "r3"], 5)
    assert page(4) == (["r4"], 5)
    assert page(0, "asc") == (["r1", "r2"], 5)
    # Only 8ns newer than the original. A later write of attempt 1 must not win.
    append(9, uuid="r1", attempt=2, state="confirmed")
    append(10, uuid="r1", attempt=1)
    assert page(0) == (["r5", "r2"], 4)
    assert page(2) == (["r3", "r4"], 4)
    assert page(4) == page(8) == ([], 4)
    query["review_status"] = "confirmed"
    assert page(0) == (["r1"], 1)
    query["review_status"] = "skipped"
    assert page(0) == ([], 0)


def test_mixed_time_formats_use_global_domain_order(record_store, monkeypatch):
    store, append = record_store
    monkeypatch.setattr(records, "_LIST_BATCH_SIZE", 2)
    append(1, uuid="a", diagnosed="2026-07-01T10:00:00+08:00")
    append(2, uuid="b", diagnosed="2026-07-01T09:00:00Z")
    append(
        3, uuid="c", diagnosed=str(int(datetime.fromisoformat("2026-07-01T08:00:00Z").timestamp()))
    )
    append(4, uuid="d", diagnosed=None)
    for offset, expected in enumerate(["b", "c", "a", "d"]):
        items, total = store.query_record_list("a", task_uuid="task", limit=1, offset=offset)
        assert total == 4
        assert items[0].uuid == expected
        filtered, count = store.query_record_list(
            "a", task_uuid="task", keyword="STRASSE", limit=1, offset=offset
        )
        assert (filtered, count) == (items, total)


def test_feedback_during_filtered_read_affects_only_the_next_request(record_store, monkeypatch):
    """A page and its total must come from the same read even across a batch boundary."""
    store, append = record_store
    monkeypatch.setattr(records, "_LIST_BATCH_SIZE", 2)
    for i in range(6):
        append(i, uuid=f"r{i}", diagnosed=None if i >= 4 else _TIME)
    original = store.reader.query_batches
    updated = False

    def interleave(*args, **kwargs):
        nonlocal updated
        for batch in original(*args, **kwargs):
            if not updated:
                # A different connection commits feedback for a later batch.
                append(6, uuid="r5", diagnosed=None, state="confirmed")
                updated = True
            yield batch

    monkeypatch.setattr(store.reader, "query_batches", interleave)
    options = dict(task_uuid="task", keyword="STRASSE", review_status="pending", limit=1)
    items, total = store.query_record_list("a", offset=5, **options)
    assert updated
    assert ([item.uuid for item in items], total) == (["r5"], 6)
    assert store.query_record_list("a", offset=5, **options) == ([], 5)
    items, total = store.query_record_list("a", offset=4, sort_order="asc", **options)
    assert ([item.uuid for item in items], total) == (["r4"], 5)


def test_filtered_pages_stream_winners_in_bounded_batches(record_store, monkeypatch):
    store, append = record_store
    monkeypatch.setattr(records, "_LIST_BATCH_SIZE", 2)
    for i in range(8):
        append(i, uuid=f"item-{i}", job="a" if i % 2 else "b")
    append(9, uuid="item-0", job="b", state="confirmed")
    sizes = []
    materialized = []
    decode = records._list_item_from_row

    def track(row):
        item = decode(row)
        materialized.append(item.uuid)
        return item

    monkeypatch.setattr(records, "_list_item_from_row", track)
    original = store.reader.query_batches

    def observe(*args, **kwargs):
        for batch in original(*args, **kwargs):
            sizes.append(len(batch))
            yield batch

    monkeypatch.setattr(store.reader, "query_batches", observe)
    items, total = store.query_record_list(
        ["a", "b"],
        task_uuid="task",
        keyword="STRASSE",
        model="missing_model",
        review_status="pending",
        offset=5,
        limit=2,
    )
    assert total == 7
    assert [item.uuid for item in items] == ["item-6", "item-7"]
    assert sizes == [2, 2, 2, 1]
    assert materialized == ["item-6", "item-7"]


@pytest.mark.parametrize(
    "options", [{"sort_by": "body"}, {"sort_order": "random"}, {"offset": -1}, {"limit": 0}]
)
def test_invalid_paging_arguments_are_rejected_before_read(options):
    class UnexpectedRead:
        def query(self, *args, **kwargs):
            pytest.fail("invalid ordering or pagination must not reach SQL")

    store = records.DiagnosisRecordStore(
        UnexpectedRead(), InMemoryAntcollectorClient(), table="spans"
    )
    with pytest.raises(ValueError):
        store.query_record_list("a", **options)
