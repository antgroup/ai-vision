"""Exercise actual revision windows and the bounded application-filter path."""

import json
from datetime import datetime

import pytest

from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.signoz.client import InMemorySignozClient, SignozQueryError
from agentlens.infra.signoz.dialect import SignozObDialect
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.service import diagnosis_record_store as records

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

    def append(seq, org="org", **fields):
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO page_records VALUES (%s,'allowed','tr',%s,'diagnosis_record',%s,%s)",
                (org, str(seq), 1_800_000_000_000_000_000 + seq, json.dumps(_attributes(**fields))),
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
