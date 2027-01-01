import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from agentlens.domain.diagnosis_record import DiagnosisRecord, Execution, Metric
from agentlens.domain.enums import ReviewStatus, TargetType, Verdict
from agentlens.domain.errors import ExternalUnavailable, InvalidTimeRange
from agentlens.domain.trace_source import NativeTraceSource
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.signoz.client import InMemorySignozClient, SignozQueryError
from agentlens.service.datasource.record_snapshot import build_record_snapshot
from agentlens.service.datasource.trace import Trace
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from tests.unit.infra.signoz.test_dialect_sort_keys import fixed_offset_tz as fixed_offset_tz


def _make_store():
    store = defaultdict(list)
    return DiagnosisRecordStore(
        InMemorySignozClient(store),
        InMemoryAntcollectorClient(store),
        table="agentlens_trace",
    )


def _make(
    uuid="r-xx",
    verdict=Verdict.BAD,
    job_uuid="j-1",
    exp_ver_id="",
    model="",
) -> DiagnosisRecord:
    now = datetime.now()
    return DiagnosisRecord(
        uuid=uuid,
        task_uuid="t-1",
        job_uuid=job_uuid,
        diagnoser_uuid="dg-1",
        diagnoser_version="v1",
        target_type=TargetType.TRACE,
        target_id="trace-x",
        metrics=[
            Metric(
                name="m1",
                verdict=verdict,
                reason="below threshold" if verdict == Verdict.BAD else "",
            )
        ],
        execution=Execution.succeeded(),
        trace_snapshot={},
        review_status=ReviewStatus.PENDING,
        feedback=None,
        reviewed_by=None,
        reviewed_at=None,
        diagnosed_at=now,
        target_created_at="",
        owner_id="owner-1",
        exp_ver_id=exp_ver_id,
        model=model,
    )


def test_native_source_identity_survives_feedback_version():
    store = _make_store()
    source = NativeTraceSource("org", "space", "source-agent", "a" * 32, "42")
    record = replace(_make(), target_id=source.trace_id, space_uuid="space", source=source)
    store.write_record(record, attempt=3)
    restored = store.get_record(record.uuid)
    assert restored is not None
    assert restored.source == source
    store.write_record(replace(restored, feedback={"comment": "confirmed"}), attempt=3)
    rows = store.reader.query("SELECT * FROM agentlens_trace WHERE name = 'diagnosis_record'")
    for row in rows:
        assert json.loads(row["attributes.aivision.internal.source_refs"]) == [
            {
                "org_id": "org",
                "space_id": "space",
                "agent_id": "source-agent",
                "trace_id": "a" * 32,
                "source_id": "42",
            }
        ]


def test_native_source_identity_must_match_record_target():
    source = NativeTraceSource("org", "space", "agent", "a" * 32, "42")
    with pytest.raises(ValueError, match="source identity"):
        replace(_make(), target_id="b" * 32, space_uuid="space", source=source)


@pytest.mark.parametrize(
    "runtime_type",
    ["legacy", "legacy001", "legacyv2-2", "legacyagent", " LEGACY001 ", "cc", "unknown"],
)
def test_new_record_snapshot_has_no_retired_context_producer(runtime_type):
    from agentlens.service.datasource.projection import project_trace
    from tests.unit.diagnoser.test_shared_evidence_projection import row

    spans = [
        row(
            "root",
            "CHAT",
            **{
                "gen_ai.input.messages": [{"role": "user", "content": "synthetic query"}],
                "gen_ai.output.messages": [{"role": "assistant", "content": "synthetic answer"}],
            },
        )
    ]
    trace = project_trace(Trace("t", runtime_type, spans))
    record = _make()
    record.trace_snapshot = build_record_snapshot(trace)
    store = _make_store()
    store.write_record(record)
    saved = store.reader.query("SELECT * FROM agentlens_trace WHERE name = 'diagnosis_record'")[0]
    body = json.loads(saved["attributes.record.body"])
    assert "context" not in body
    assert "context" not in body["trace_snapshot"]
    assert "attributes.context" not in saved
    if runtime_type == "cc":
        assert body["trace_snapshot"]["user_query"] == "synthetic query"
    else:
        assert body["trace_snapshot"]["runtime_type"] == runtime_type
        assert body["trace_snapshot"]["spans"] == spans


def _write_legacy_body(
    store: DiagnosisRecordStore,
    *,
    uuid: str,
    results: list[dict],
    summary: str = "legacy summary",
    evidence: dict | None = None,
    attempt: int = 2,
) -> None:
    now = datetime.now().isoformat()
    store.writer.write_span(
        store.table,
        "diagnosis_record",
        {
            "uuid": uuid,
            "job_uuid": "j-1",
            "task_uuid": "t-1",
            "diagnoser_uuid": "dg-1",
            "diagnoser_version": "v1",
            "target_type": "trace",
            "target_id": "trace-legacy",
            "owner_id": "owner-1",
            "exp_ver_id": "|1001|",
            "verdict": "bad",
            "review_status": "pending",
            "summary": summary,
            "attempt": attempt,
            "reviewed_at": "",
            "diagnosed_at": now,
            "target_created_at": now,
        },
        {
            "uuid": uuid,
            "task_uuid": "t-1",
            "job_uuid": "j-1",
            "diagnoser_uuid": "dg-1",
            "diagnoser_version": "v1",
            "target_type": "trace",
            "target_id": "trace-legacy",
            "verdict": "bad",
            "confidence": 0.8,
            "summary": summary,
            "displayed_score": 0.2,
            "evidence": evidence or {},
            "trace_snapshot": {"input": "legacy"},
            "review_status": "pending",
            "feedback": None,
            "reviewed_by": None,
            "reviewed_at": None,
            "diagnosed_at": now,
            "target_created_at": now,
            "results": results,
            "owner_id": "owner-1",
            "exp_ver_id": "|1001|",
            "attempt": attempt,
        },
    )


def test_write_then_get_by_uuid():
    s = _make_store()
    s.write_record(_make(uuid="r-1", exp_ver_id="|1001|1002|"))
    rec = s.get_record("r-1")
    assert rec is not None
    assert rec.uuid == "r-1"
    assert rec.verdict == Verdict.BAD
    assert rec.owner_id == "owner-1"
    assert rec.exp_ver_id == "|1001|1002|"


def test_get_record_converts_legacy_results_to_metrics_and_execution():
    store = _make_store()
    _write_legacy_body(
        store,
        uuid="r-legacy-mixed",
        summary="legacy bad summary",
        evidence={"agent_run": {"rendered_prompt": "legacy prompt"}},
        results=[
            {
                "name": "bad_metric",
                "status": "evaluated",
                "score": 0.2,
                "raw_value": 12,
                "threshold": {"value": 20},
                "passed": False,
                "reason": "",
                "evidence": {"source": "legacy rule"},
            },
            {
                "name": "good_metric",
                "status": "evaluated",
                "score": 1.0,
                "passed": True,
                "reason": "",
                "evidence": {},
            },
            {
                "name": "failed_metric",
                "status": "failed",
                "score": None,
                "passed": None,
                "reason": "metric failed",
                "evidence": {},
            },
        ],
    )

    record = store.get_record("r-legacy-mixed")

    assert record is not None
    assert [metric.verdict for metric in record.metrics] == [
        Verdict.BAD,
        Verdict.GOOD,
        Verdict.FAILED,
    ]
    assert record.metrics[0].reason == "legacy bad summary"
    assert record.metrics[0].evidence == {"source": "legacy rule"}
    assert record.execution == Execution.succeeded(
        {"agent_run": {"rendered_prompt": "legacy prompt"}}
    )
    assert record.verdict == Verdict.BAD
    assert record.summary == "legacy bad summary；metric failed"
    assert getattr(record, "_attempt", None) == 2


def test_get_record_converts_all_legacy_failures_to_failed_execution():
    store = _make_store()
    _write_legacy_body(
        store,
        uuid="r-legacy-failed",
        summary="legacy execution failed",
        evidence={"run": {"duration_ms": 10}},
        results=[
            {
                "name": "quality",
                "status": "failed",
                "score": None,
                "passed": None,
                "reason": "model response invalid",
                "evidence": {},
            }
        ],
    )

    record = store.get_record("r-legacy-failed")

    assert record is not None
    assert record.metrics[0].verdict == Verdict.FAILED
    assert record.execution == Execution.failed(
        "legacy_execution_failed",
        "legacy execution failed",
        {"run": {"duration_ms": 10}},
    )
    assert record.summary == "legacy execution failed"


def test_writing_converted_legacy_record_replaces_old_body_shape():
    store = _make_store()
    _write_legacy_body(
        store,
        uuid="r-legacy-rewrite",
        results=[
            {
                "name": "quality",
                "status": "evaluated",
                "score": 0.2,
                "passed": False,
                "reason": "legacy bad",
                "evidence": {},
            }
        ],
    )
    record = store.get_record("r-legacy-rewrite")
    assert record is not None

    store.write_record(record, attempt=2)

    body = json.loads(store.writer.records[store.table][-1]["attributes.record.body"])
    assert "metrics" in body
    assert "execution" in body
    assert "results" not in body
    assert "displayed_score" not in body


def test_diagnosis_queries_ignore_task_stats_spans():
    store = _make_store()
    store.write_record(_make(uuid="r-1"))
    store.writer.write_span(
        store.table,
        "task_stats",
        {
            "task_uuid": "t-1",
            "job_uuid": "j-1",
            "attempt": 1,
            "status": "succeeded",
            "stats_scope": "global",
            "owner_id": "",
        },
        {
            "task_uuid": "t-1",
            "job_uuid": "j-1",
            "attempt": 1,
            "status": "succeeded",
            "stats_scope": "global",
            "owner_id": "",
            "stats": {"source": {}, "diagnosers": {}},
        },
    )

    records = store.query_records("j-1")

    assert [record.uuid for record in records] == ["r-1"]


def test_write_then_read_preserves_metrics_and_execution():
    store = _make_store()
    record = _make(uuid="r-results")
    record.metrics = [
        Metric(
            name="m1",
            verdict=Verdict.BAD,
            reason="below threshold",
            evidence={"source": "rule"},
        ),
        Metric(
            name="m2",
            verdict=Verdict.GOOD,
            reason="not applicable",
        ),
        Metric(
            name="m3",
            verdict=Verdict.FAILED,
            reason="executor failed",
        ),
    ]

    store.write_record(record)
    restored = store.get_record("r-results")

    assert restored is not None
    assert restored.metrics == record.metrics
    assert restored.execution == record.execution


def test_get_record_not_found():
    s = _make_store()
    assert s.get_record("nope") is None


def test_get_record_reads_a_result_written_earlier_in_the_same_second(monkeypatch):
    import re

    import agentlens.service.diagnosis_record_store as module

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 28, 16, 10, 40, 996129)

    class TimeBoundedReader(InMemorySignozClient):
        def query(self, sql, **kwargs):
            rows = super().query(sql, **kwargs)
            upper = re.search(r"`period` < '([^']+)'", sql).group(1)
            return [
                row
                for row in rows
                if datetime.fromisoformat(row["period"]) < datetime.fromisoformat(upper)
            ]

    storage = defaultdict(list)
    store = DiagnosisRecordStore(
        TimeBoundedReader(storage), InMemoryAntcollectorClient(storage), table="records"
    )
    store.write_record(_make(uuid="fresh"))
    storage["records"][0]["period"] = "2026-10-28 16:10:40.116882"
    monkeypatch.setattr(module, "datetime", Clock)

    assert store.get_record("fresh").uuid == "fresh"


def test_write_record_returns_uuid():
    s = _make_store()
    uid = s.write_record(_make(uuid="r-abc"))
    assert uid == "r-abc"


def test_write_record_and_wait_visible_returns_persisted_feedback_version():
    store = _make_store()
    record = _make(uuid="r-feedback")
    record.review_status = ReviewStatus.CONFIRMED
    record.feedback = {"remark": "confirmed by reviewer"}
    record.reviewed_by = "alice"
    record.reviewed_at = datetime.now()
    record.exp_ver_id = "|1001|"

    visible = store.write_record_and_wait_visible(
        record,
        attempt=2,
        visibility_timeout_seconds=0,
    )

    assert visible is not None
    assert visible is not record
    assert visible.review_status == ReviewStatus.CONFIRMED
    assert visible.feedback == {"remark": "confirmed by reviewer"}
    assert visible.reviewed_by == "alice"
    assert visible.reviewed_at == record.reviewed_at
    assert visible.exp_ver_id == "|1001|"
    assert getattr(visible, "_attempt", None) == 2


def test_write_record_and_wait_visible_retries_until_exact_version_is_visible():
    store = _make_store()
    expected = _make(uuid="r-delayed")
    expected.review_status = ReviewStatus.SKIPPED
    expected.feedback = {"remark": "review later"}
    expected.reviewed_by = "alice"
    expected.reviewed_at = datetime.now()

    persisted = deepcopy(expected)
    persisted._attempt = 3
    reads = iter([None, persisted])
    store.get_record_version = (  # type: ignore[method-assign]
        lambda _uuid, *, attempt, reviewed_at: next(reads)
    )

    visible = store.write_record_and_wait_visible(
        expected,
        attempt=3,
        visibility_timeout_seconds=1,
        poll_interval_seconds=0,
    )

    assert visible is persisted


def test_write_record_and_wait_visible_returns_none_after_poll_exhaustion():
    store = _make_store()
    expected = _make(uuid="r-timeout")
    expected.review_status = ReviewStatus.CONFIRMED
    expected.feedback = {"remark": "confirmed by reviewer"}
    expected.reviewed_by = "alice"
    expected.reviewed_at = datetime.now()

    store.get_record_version = (  # type: ignore[method-assign]
        lambda _uuid, *, attempt, reviewed_at: None
    )

    visible = store.write_record_and_wait_visible(
        expected,
        attempt=1,
        visibility_timeout_seconds=0,
    )

    assert visible is None


def test_write_record_and_wait_visible_uses_deadline(monkeypatch):
    store = _make_store()
    expected = _make(uuid="r-deadline")
    expected.review_status = ReviewStatus.CONFIRMED
    expected.reviewed_at = datetime.now()

    read_count = 0

    def get_missing_version(_uuid, *, attempt, reviewed_at):
        nonlocal read_count
        read_count += 1
        return None

    clock = {"now": 0.0}
    monkeypatch.setattr(store, "get_record_version", get_missing_version)
    monkeypatch.setattr(
        "agentlens.service.diagnosis_record_store.time.monotonic",
        lambda: clock["now"],
    )
    monkeypatch.setattr(
        "agentlens.service.diagnosis_record_store.time.sleep",
        lambda delay: clock.__setitem__("now", clock["now"] + delay),
    )

    visible = store.write_record_and_wait_visible(
        expected,
        attempt=1,
        visibility_timeout_seconds=2.5,
        poll_interval_seconds=1,
    )

    assert visible is None
    assert clock["now"] == 2.5
    assert read_count == 4


def test_write_record_and_wait_visible_distinguishes_flush_failure():
    import pytest

    class FlushFailingWriter(InMemoryAntcollectorClient):
        def force_flush(self, timeout_millis: int = 30_000) -> bool:
            return False

    shared = defaultdict(list)
    store = DiagnosisRecordStore(
        InMemorySignozClient(shared),
        FlushFailingWriter(shared),
        table="agentlens_trace",
    )
    record = _make(uuid="r-flush-failed")
    record.review_status = ReviewStatus.CONFIRMED
    record.reviewed_at = datetime.now()

    with pytest.raises(ExternalUnavailable, match="failed to flush"):
        store.write_record_and_wait_visible(record, visibility_timeout_seconds=0)


def test_write_promotes_compact_list_fields_to_attributes():
    shared = defaultdict(list)
    store = DiagnosisRecordStore(
        InMemorySignozClient(shared),
        InMemoryAntcollectorClient(shared),
        table="agentlens_trace",
    )
    record = _make(uuid="r-promoted")
    record.metrics[0].reason = "compact summary"
    record.target_created_at = datetime(2026, 7, 19, 8, 30, tzinfo=UTC)

    store.write_record(record, attempt=3)

    row = shared["agentlens_trace"][0]
    assert row["attributes.uuid"] == "r-promoted"
    assert row["attributes.diagnoser_uuid"] == "dg-1"
    assert row["attributes.diagnoser_version"] == "v1"
    assert row["attributes.target_type"] == "trace"
    assert row["attributes.target_id"] == "trace-x"
    assert row["attributes.owner_id"] == "owner-1"
    assert row["attributes.review_status"] == "pending"
    assert row["attributes.summary"] == "compact summary"
    assert row["attributes.attempt"] == 3
    expected_target_time = (
        datetime(2026, 7, 19, 8, 30, tzinfo=UTC)
        .astimezone()
        .replace(tzinfo=None)
        .isoformat(sep=" ", timespec="microseconds")
    )
    assert row["attributes.target_created_at"] == expected_target_time


def test_query_record_list_filters_sorts_and_pages_promoted_rows():
    store = _make_store()
    first = _make(uuid="r-a")
    first.target_id = "trace-a"
    first.diagnosed_at = datetime(2026, 7, 19, 9, 0)
    second = _make(uuid="r-b")
    second.target_id = "trace-b"
    second.diagnosed_at = datetime(2026, 7, 19, 10, 0)
    ignored = _make(uuid="r-good", verdict=Verdict.GOOD)
    ignored.diagnosed_at = datetime(2026, 7, 19, 11, 0)
    for record in (first, second, ignored):
        store.write_record(record)

    items, total = store.query_record_list(
        job_uuid="j-1",
        verdict=["bad"],
        limit=1,
        offset=1,
        sort_by="diagnosed_at",
        sort_order="desc",
        start_time="2026-07-01 00:00:00",
        end_time="2026-07-19 23:59:59",
    )

    assert total == 2
    assert [item.uuid for item in items] == ["r-a"]


def test_query_record_list_pages_globally_across_multiple_jobs():
    store = _make_store()
    oldest = _make(uuid="r-oldest", job_uuid="j-1")
    oldest.diagnosed_at = datetime(2026, 7, 19, 9, 0)
    middle = _make(uuid="r-middle", job_uuid="j-1")
    middle.diagnosed_at = datetime(2026, 7, 19, 10, 0)
    newest = _make(uuid="r-newest", job_uuid="j-2")
    newest.diagnosed_at = datetime(2026, 7, 19, 11, 0)
    for record in (oldest, middle, newest):
        store.write_record(record)

    items, total = store.query_record_list(
        job_uuid=["j-1", "j-2"],
        verdict=["bad"],
        limit=2,
        offset=0,
        sort_by="diagnosed_at",
        sort_order="desc",
        start_time="2026-07-01 00:00:00",
        end_time="2026-07-19 23:59:59",
    )

    assert total == 3
    assert [item.uuid for item in items] == ["r-newest", "r-middle"]


def test_query_record_list_filters_owner_id():
    store = _make_store()
    owned = _make(uuid="r-owned")
    other = _make(uuid="r-other")
    other.owner_id = "owner-2"
    store.write_record(owned)
    store.write_record(other)

    items, total = store.query_record_list(
        job_uuid="j-1",
        owner_id="owner-1",
        start_time="2026-07-01 00:00:00",
        end_time="2026-07-19 23:59:59",
    )

    assert total == 1
    assert [item.uuid for item in items] == ["r-owned"]


def test_query_record_list_filters_experiment_groups_with_or_and_exact_tokens():
    store = _make_store()
    store.write_record(_make(uuid="r-1001", exp_ver_id="|1001|"))
    store.write_record(_make(uuid="r-1002", exp_ver_id="|1002|2000|"))
    store.write_record(_make(uuid="r-10010", exp_ver_id="|10010|"))

    items, total = store.query_record_list(
        job_uuid="j-1",
        exp_ver_id=["1001", "1002", "1001"],
    )

    assert total == 2
    assert {item.uuid for item in items} == {"r-1001", "r-1002"}
    assert all(item.exp_ver_id for item in items)


def test_query_record_list_filters_models_and_missing_model():
    store = _make_store()
    store.write_record(_make(uuid="r-a", model="model-a"))
    store.write_record(_make(uuid="r-b", model="model-b"))
    store.write_record(_make(uuid="r-missing"))

    items, total = store.query_record_list(job_uuid="j-1", model="model-a")
    assert total == 1
    assert items[0].uuid == "r-a"

    items, total = store.query_record_list(job_uuid="j-1", model="missing_model")
    assert total == 1
    assert items[0].uuid == "r-missing"


def test_model_filters_match_exact_ids_and_include_null_in_the_union():
    # Run the actual SQL so a predicate that drops NULL before row conversion is visible.
    store = _make_store()
    for uuid, model in [
        ("dotted", "gpt-4.1"),
        ("similar", "gpt-4x1"),
        ("named", "model-a"),
        ("empty", ""),
        ("legacy", ""),
        ("quoted", "provider's/model:1.0"),
    ]:
        store.write_record(_make(uuid=uuid, model=model))
    rows = store.reader.query("SELECT * FROM agentlens_trace WHERE name = 'diagnosis_record'")
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        columns = list(rows[0])
        db.execute("CREATE TABLE agentlens_trace (" + ", ".join(f"`{c}`" for c in columns) + ")")
        for row in rows:
            if row["attributes.uuid"] == "legacy":
                row["attributes.model"] = None
            db.execute(
                "INSERT INTO agentlens_trace VALUES (" + ", ".join("?" for _ in columns) + ")",
                [row[c] for c in columns],
            )

        class Reader:
            def iter_query(self, sql, *, parameters=None, **kwargs):
                return (dict(row) for row in db.execute(sql, parameters or {}))

        store.reader = Reader()
        for model, expected in [
            ("gpt-4.1", {"dotted"}),
            (["gpt-4.1", "provider's/model:1.0"], {"dotted", "quoted"}),
            ("missing_model", {"empty", "legacy"}),
            (["missing_model", "model-a"], {"named", "empty", "legacy"}),
            (["model-a", "missing_model", "model-a"], {"named", "empty", "legacy"}),
        ]:
            items, total = store.query_record_list(job_uuid="j-1", task_uuid="t-1", model=model)
            assert {item.uuid for item in items} == expected
            assert total == len(expected)


def test_query_record_list_pushes_or_experiment_filter_into_signoz_sql():
    reader = _ListReader([])
    store = DiagnosisRecordStore(
        reader,
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    store.query_record_list(job_uuid="j-1", exp_ver_id=["1001", "1002"])

    assert "`attributes.exp_ver_id` LIKE '%|1001|%'" in reader.sql
    assert "`attributes.exp_ver_id` LIKE '%|1002|%'" in reader.sql
    assert "ESCAPE" not in reader.sql
    assert " OR " in reader.sql


def test_query_record_list_rejects_non_numeric_experiment_group():
    store = _make_store()

    with pytest.raises(ValueError, match="digits only"):
        store.query_record_list(job_uuid="j-1", exp_ver_id=["10%_2"])


def test_query_record_list_filters_review_status_after_latest_version_wins():
    store = _make_store()
    reviewed = _make(uuid="r-reviewed")
    store.write_record(reviewed)
    reviewed.review_status = ReviewStatus.CONFIRMED
    reviewed.reviewed_at = datetime(2026, 7, 19, 12, 0)
    store.write_record(reviewed)
    store.write_record(_make(uuid="r-pending"))

    items, total = store.query_record_list(
        job_uuid="j-1",
        review_status="pending",
        start_time="2026-07-01 00:00:00",
        end_time="2026-07-19 23:59:59",
    )

    assert total == 1
    assert [item.uuid for item in items] == ["r-pending"]


def test_query_record_list_sorts_mixed_timezone_target_created_at_values():
    rows = [
        {
            "attributes.uuid": "r-utc",
            "attributes.task_uuid": "t-1",
            "attributes.job_uuid": "j-1",
            "attributes.diagnoser_uuid": "dg-1",
            "attributes.diagnoser_version": "v1",
            "attributes.target_type": "trace",
            "attributes.target_id": "trace-utc",
            "attributes.verdict": "bad",
            "attributes.review_status": "pending",
            "attributes.summary": "utc",
            "attributes.attempt": 1,
            "attributes.diagnosed_at": "2026-08-13T10:00:00",
            "attributes.target_created_at": "2026-08-13T10:00:00+08:00",
            "period": "2026-08-13 10:05:00",
        },
        {
            "attributes.uuid": "r-naive",
            "attributes.task_uuid": "t-1",
            "attributes.job_uuid": "j-1",
            "attributes.diagnoser_uuid": "dg-1",
            "attributes.diagnoser_version": "v1",
            "attributes.target_type": "trace",
            "attributes.target_id": "trace-naive",
            "attributes.verdict": "bad",
            "attributes.review_status": "pending",
            "attributes.summary": "naive",
            "attributes.attempt": 1,
            "attributes.diagnosed_at": "2026-08-13T10:00:00",
            "attributes.target_created_at": "2026-08-13T11:00:00",
            "period": "2026-08-13 10:06:00",
        },
    ]
    store = DiagnosisRecordStore(
        _SqliteReader(rows),
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    items, total = store.query_record_list(
        job_uuid="j-1",
        task_uuid="t-1",
        sort_by="target_created_at",
        sort_order="desc",
    )

    assert total == 2
    assert [item.uuid for item in items] == ["r-naive", "r-utc"]


def test_query_record_list_tolerates_unrepresentable_sort_timestamps():
    base = {
        "attributes.task_uuid": "t-1",
        "attributes.job_uuid": "j-1",
        "attributes.diagnoser_uuid": "dg-1",
        "attributes.diagnoser_version": "v1",
        "attributes.target_type": "trace",
        "attributes.verdict": "bad",
        "attributes.review_status": "pending",
        "attributes.attempt": 1,
        "period": "2026-08-13 10:05:00",
    }
    rows = [
        {
            **base,
            "attributes.uuid": "r-valid",
            "attributes.target_id": "trace-valid",
            "attributes.summary": "valid",
            "attributes.diagnosed_at": "2026-08-13T10:00:00",
        },
        {
            **base,
            "attributes.uuid": "r-bad-number",
            "attributes.target_id": "trace-bad-number",
            "attributes.summary": "bad-number",
            "attributes.diagnosed_at": "999999999999999999999999",
        },
        {
            **base,
            "attributes.uuid": "r-bad-float",
            "attributes.target_id": "trace-bad-float",
            "attributes.summary": "bad-float",
            "attributes.diagnosed_at": float("inf"),
        },
        {
            **base,
            "attributes.uuid": "r-superscript-digit",
            "attributes.target_id": "trace-superscript-digit",
            "attributes.summary": "superscript-digit",
            "attributes.diagnosed_at": "12²",
            "attributes.target_created_at": "12²",
        },
    ]
    store = DiagnosisRecordStore(
        _ListReader(rows),
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    items, total = store.query_record_list(
        job_uuid="j-1",
        sort_by="diagnosed_at",
        sort_order="desc",
    )

    assert total == 4
    assert items[0].uuid == "r-valid"


class _ListReader:
    def __init__(self, rows):
        self.rows = rows
        self.sql = ""

    def query(self, sql: str, *, parameters=None, log_sql=True):
        self.sql = sql
        return self.rows

    def iter_query(self, sql: str, **kwargs):
        return iter(self.query(sql))


_SQLITE_LIST_COLUMNS = (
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


class _SqliteReader:
    """Strict SQL reader: one persistent SQLite table, no predicate stripping."""

    def __init__(self, rows=()):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA temp_store = MEMORY")
        self.db.execute(
            "CREATE TABLE agentlens_trace ("
            + ", ".join(f"`{column}`" for column in _SQLITE_LIST_COLUMNS)
            + ")"
        )
        self.sql = ""
        self.statements = []
        self.add(rows)

    def add(self, rows):
        self.db.executemany(
            "INSERT INTO agentlens_trace VALUES ("
            + ", ".join("?" for _ in _SQLITE_LIST_COLUMNS)
            + ")",
            (
                ("diagnosis_record", *(row.get(column) for column in _SQLITE_LIST_COLUMNS[1:]))
                for row in rows
            ),
        )

    def iter_query(self, sql: str, *, parameters=None, batch_size=500, log_sql=True):
        self.sql = sql
        self.statements.append(sql)
        with closing(self.db.execute(sql, parameters or {})) as cursor:
            for row in cursor:
                yield dict(row)


class _MissingColumnReader(_SqliteReader):
    def __init__(self, column, message, rows=()):
        super().__init__(rows)
        self.column = column
        self.message = message
        self.calls = 0

    def iter_query(self, sql: str, **kwargs):
        self.calls += 1
        self.sql = sql
        if self.column in sql:
            raise SignozQueryError(self.message)
        return super().iter_query(sql, **kwargs)


def _missing_exp_ver_id_reader(rows=()):
    return _MissingColumnReader(
        "attributes.exp_ver_id", "unknown column attributes.exp_ver_id", rows
    )


def _missing_model_reader(rows=()):
    return _MissingColumnReader(
        "attributes.model",
        'Schema error: No field named "attributes.model". '
        'Valid fields are "attributes.owner_id", "attributes.exp_ver_id".',
        rows,
    )


def _period(value: datetime) -> str:
    return value.isoformat(sep=" ", timespec="microseconds")


def _list_row(uuid, **overrides):
    """One physical list row inside the default seven-day window."""
    row = {
        "period": _period(datetime.now() - timedelta(hours=1)),
        "attributes.uuid": uuid,
        "attributes.task_uuid": "t-1",
        "attributes.job_uuid": "j-1",
        "attributes.diagnoser_uuid": "dg-1",
        "attributes.diagnoser_version": "v1",
        "attributes.target_type": "trace",
        "attributes.target_id": f"trace-{uuid}",
        "attributes.owner_id": "owner-1",
        "attributes.exp_ver_id": "",
        "attributes.model": "",
        "attributes.verdict": "bad",
        "attributes.review_status": "pending",
        "attributes.summary": f"summary {uuid}",
        "attributes.reviewed_at": "",
        "attributes.diagnosed_at": (datetime.now() - timedelta(hours=2)).isoformat(),
        "attributes.target_created_at": _period(datetime.now() - timedelta(days=1)),
        "attributes.attempt": 1,
    }
    row.update(overrides)
    if "attributes.record.body" not in row:
        row["attributes.record.body"] = json.dumps(
            {
                key: row[f"attributes.{key}"]
                for key in (
                    "uuid",
                    "job_uuid",
                    "task_uuid",
                    "diagnoser_uuid",
                    "diagnoser_version",
                    "target_type",
                    "target_id",
                )
            }
            | {"space_uuid": "space-1"}
        )
    return row


def test_query_record_list_treats_missing_model_column_as_empty_without_filter():
    reader = _missing_model_reader([_list_row("r-1", **{"attributes.model": None})])
    store = DiagnosisRecordStore(reader, InMemoryAntcollectorClient(), table="agentlens_trace")

    items, total = store.query_record_list(job_uuid="j-1")

    assert [(item.uuid, item.model) for item in items] == [("r-1", "")]
    assert total == 1
    assert reader.calls == 2
    assert "attributes.model" not in reader.sql
    assert "attributes.owner_id" in reader.sql
    assert "attributes.exp_ver_id" in reader.sql


def test_query_record_list_preserves_model_without_filter():
    store = _make_store()
    store.write_record(_make(model="model-a"))

    items, total = store.query_record_list(job_uuid="j-1")

    assert total == 1
    assert items[0].model == "model-a"


def test_query_record_list_returns_empty_when_filtered_model_column_is_missing():
    reader = _missing_model_reader()
    store = DiagnosisRecordStore(reader, InMemoryAntcollectorClient(), table="agentlens_trace")

    items, total = store.query_record_list(job_uuid="j-1", model="model-a")

    assert items == []
    assert total == 0
    assert reader.calls == 1


def test_missing_model_includes_records_from_before_the_model_column():
    store = _make_store()
    store.write_record(_make(uuid="legacy"))
    rows = store.reader.query("SELECT * FROM agentlens_trace WHERE name = 'diagnosis_record'")
    rows[0].pop("attributes.model", None)
    store.reader = _missing_model_reader(rows)

    items, total = store.query_record_list(
        job_uuid="j-1", task_uuid="t-1", model=["model-a", "missing_model"]
    )

    assert total == 1
    assert [(item.uuid, item.model) for item in items] == [("legacy", "")]


def test_query_record_list_treats_missing_experiment_column_as_empty_without_filter():
    row = {
        "attributes.uuid": "r-old",
        "attributes.task_uuid": "t-1",
        "attributes.job_uuid": "j-1",
        "attributes.diagnoser_uuid": "dg-1",
        "attributes.diagnoser_version": "v1",
        "attributes.target_type": "trace",
        "attributes.target_id": "trace-old",
        "attributes.verdict": "bad",
        "attributes.review_status": "pending",
        "attributes.summary": "old",
        "attributes.attempt": 1,
        "attributes.diagnosed_at": "2026-08-13T10:00:00",
        "attributes.target_created_at": "2026-08-13T10:00:00",
        "period": "2026-08-13 10:01:00",
    }
    reader = _missing_exp_ver_id_reader([row])
    store = DiagnosisRecordStore(
        reader,
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    items, total = store.query_record_list(job_uuid="j-1", task_uuid="t-1")

    assert total == 1
    assert items[0].exp_ver_id == ""
    assert reader.calls == 2


def test_query_record_list_returns_empty_when_filtered_experiment_column_is_missing():
    reader = _missing_exp_ver_id_reader()
    store = DiagnosisRecordStore(
        reader,
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    items, total = store.query_record_list(job_uuid="j-1", exp_ver_id=["1001"])

    assert items == []
    assert total == 0
    assert reader.calls == 1


def test_query_record_list_keeps_promoted_fields_when_definition_body_is_invalid():
    rows = [
        {
            "attributes.uuid": "r-older-attempt",
            "attributes.task_uuid": "t-1",
            "attributes.job_uuid": "j-1",
            "attributes.diagnoser_uuid": "dg-1",
            "attributes.diagnoser_version": "v1",
            "attributes.target_type": "trace",
            "attributes.target_id": "trace-old",
            "attributes.verdict": "bad",
            "attributes.review_status": "pending",
            "attributes.summary": "late old attempt",
            "attributes.attempt": 1,
            "attributes.diagnosed_at": "2026-07-19T09:00:00",
            "attributes.target_created_at": "2026-07-19T07:00:00+00:00",
            "period": "2026-07-19 10:05:00",
            "attributes.record.body": "{not valid json",
        },
        {
            "attributes.uuid": "r-older-attempt",
            "attributes.task_uuid": "t-1",
            "attributes.job_uuid": "j-1",
            "attributes.diagnoser_uuid": "dg-1",
            "attributes.diagnoser_version": "v1",
            "attributes.target_type": "trace",
            "attributes.target_id": "trace-new",
            "attributes.verdict": "bad",
            "attributes.review_status": "pending",
            "attributes.summary": "winning attempt",
            "attributes.attempt": 2,
            "attributes.diagnosed_at": "2026-07-19T10:00:00",
            "attributes.target_created_at": "2026-07-19T08:00:00+00:00",
            "period": "2026-07-19 10:00:00",
            "attributes.record.body": "{also invalid json",
        },
        {
            "attributes.uuid": "r-latest",
            "attributes.task_uuid": "t-1",
            "attributes.job_uuid": "j-1",
            "attributes.diagnoser_uuid": "dg-2",
            "attributes.diagnoser_version": "v2",
            "attributes.target_type": "trace",
            "attributes.target_id": "trace-latest",
            "attributes.verdict": "bad",
            "attributes.review_status": "confirmed",
            "attributes.summary": "latest",
            "attributes.attempt": 1,
            "attributes.diagnosed_at": "2026-07-19T11:00:00",
            "attributes.target_created_at": None,
            "period": "2026-07-19 11:00:00",
            "attributes.record.body": "{still invalid json",
        },
    ]
    reader = _SqliteReader(rows)
    store = DiagnosisRecordStore(
        reader,
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    items, total = store.query_record_list(
        job_uuid="j-1",
        task_uuid="t-1",
        verdict=["bad"],
        limit=1,
        offset=1,
        sort_by="diagnosed_at",
        sort_order="desc",
    )

    assert total == 2
    assert [item.uuid for item in items] == ["r-older-attempt"]
    assert items[0].summary == "winning attempt"
    assert items[0].diagnosed_at == datetime(2026, 7, 19, 10, 0)
    assert items[0].space_uuid == ""
    assert items[0].diagnoser_definition is None
    (sql,) = reader.statements
    page_sql, hydrate_sql = sql.split("hydrated AS")
    assert "ROW_NUMBER()" in page_sql
    assert "`attributes.verdict` IN ('bad')" in page_sql
    assert "attributes.review_status" in page_sql
    assert "record.body" not in page_sql
    assert "LIMIT 50000" not in page_sql
    assert "record.body" in hydrate_sql


def test_query_record_list_filters_verdict_before_attempt_dedup():
    store = _make_store()
    old = _make(uuid="r-1", verdict=Verdict.BAD)
    old.metrics[0].reason = "old bad"
    new = _make(uuid="r-1", verdict=Verdict.GOOD)
    store.write_record(old, attempt=1)
    store.write_record(new, attempt=2)

    items, total = store.query_record_list(job_uuid="j-1", verdict=["bad"])

    assert [item.uuid for item in items] == ["r-1"]
    assert total == 1
    assert items[0].summary == "old bad"


@pytest.mark.parametrize("method", ["query_record_list", "query_records", "query_records_multi"])
@pytest.mark.parametrize(
    "time_params,expects_window",
    [
        ({"task_uuid": "t-1"}, False),
        ({}, True),
        ({"task_uuid": ""}, True),
        ({"task_uuid": "t-1", "start_time": "2020-01-01 00:00:00"}, True),
        ({"task_uuid": "t-1", "end_time": "2020-01-02 00:00:00"}, True),
    ],
)
def test_record_queries_only_omit_implicit_window_for_an_exact_task(
    method, time_params, expects_window
):
    reader = _ListReader([])
    store = DiagnosisRecordStore(reader, InMemoryAntcollectorClient(), table="agentlens_trace")
    job_params = {"job_uuids": ["j-1"]} if method == "query_records_multi" else {"job_uuid": "j-1"}

    getattr(store, method)(**job_params, **time_params)

    assert "`attributes.job_uuid`" in reader.sql
    assert "'j-1'" in reader.sql
    if time_params.get("task_uuid"):
        assert "`attributes.task_uuid` = 't-1'" in reader.sql
    assert ("`period` >=" in reader.sql) is expects_window
    assert ("`attributes.target_created_at` >=" in reader.sql) is expects_window
    assert ("`attributes.target_created_at` <" in reader.sql) is expects_window
    if time_params.get("start_time"):
        assert "`attributes.target_created_at` >= '2020-01-01 00:00:00'" in reader.sql
    if time_params.get("end_time"):
        assert "`attributes.target_created_at` < '2020-01-02 00:00:00'" in reader.sql


def test_query_record_list_task_filter_keeps_target_time_window():
    reader = _ListReader([])
    store = DiagnosisRecordStore(
        reader,
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    items, total = store.query_record_list(
        job_uuid="j-1",
        task_uuid="t-1",
        start_time="2020-01-01 00:00:00",
        end_time="2020-01-02 00:00:00",
    )

    assert items == []
    assert total == 0
    assert "`attributes.task_uuid` = 't-1'" in reader.sql
    assert "`period` >= '2020-01-01 00:00:00'" in reader.sql
    assert "`period` <" in reader.sql
    assert "`attributes.target_created_at` >= '2020-01-01 00:00:00'" in reader.sql
    assert "`attributes.target_created_at` < '2020-01-02 00:00:00'" in reader.sql


def test_query_records_task_filter_keeps_target_time_window():
    reader = _ListReader([])
    store = DiagnosisRecordStore(
        reader,
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    records = store.query_records(
        job_uuid="j-1",
        task_uuid="t-1",
        start_time="2020-01-01 00:00:00",
        end_time="2020-01-02 00:00:00",
    )

    assert records == []
    assert "`attributes.task_uuid` = 't-1'" in reader.sql
    assert "`period` >= '2020-01-01 00:00:00'" in reader.sql
    assert "`period` <" in reader.sql
    assert "`attributes.target_created_at` >= '2020-01-01 00:00:00'" in reader.sql
    assert "`attributes.target_created_at` < '2020-01-02 00:00:00'" in reader.sql


def test_query_records_multi_task_filter_keeps_target_and_scan_time_windows():
    reader = _ListReader([])
    store = DiagnosisRecordStore(
        reader,
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    records = store.query_records_multi(
        job_uuids=["j-1", "j-2"],
        task_uuid="t-1",
        start_time="2020-01-01 00:00:00",
        end_time="2020-01-02 00:00:00",
    )

    assert records == []
    assert "`attributes.task_uuid` = 't-1'" in reader.sql
    assert "`period` >= '2020-01-01 00:00:00'" in reader.sql
    assert "`period` <" in reader.sql
    assert "`attributes.target_created_at` >= '2020-01-01 00:00:00'" in reader.sql
    assert "`attributes.target_created_at` < '2020-01-02 00:00:00'" in reader.sql


def test_query_record_list_filters_by_target_created_at_without_task_uuid():
    reader = _ListReader([])
    store = DiagnosisRecordStore(
        reader,
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    store.query_record_list(
        job_uuid="j-1",
        start_time="2026-07-19 08:00:00",
        end_time="2026-07-19 09:00:00",
    )

    assert "`attributes.target_created_at` >= '2026-07-19 08:00:00'" in reader.sql
    assert "`attributes.target_created_at` < '2026-07-19 09:00:00'" in reader.sql
    assert "`period` >= '2026-07-19 08:00:00'" in reader.sql
    assert "`period` <" in reader.sql


def test_query_record_list_pushes_owner_id_into_signoz_sql():
    reader = _ListReader([])
    store = DiagnosisRecordStore(
        reader,
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    store.query_record_list(
        job_uuid="j-1",
        owner_id="owner-1",
    )

    assert "`attributes.owner_id` = 'owner-1'" in reader.sql


def test_query_record_list_filters_multiple_diagnosers_with_in():
    reader = _ListReader([])
    store = DiagnosisRecordStore(
        reader,
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    store.query_record_list(
        job_uuid="j-1",
        diagnoser_uuid=["dg-1", "dg-2", "dg-1"],
    )

    assert "`attributes.diagnoser_uuid` IN ('dg-1','dg-2')" in reader.sql


def test_query_record_list_returns_empty_without_query_for_empty_diagnoser_set():
    reader = _ListReader([])
    store = DiagnosisRecordStore(
        reader,
        InMemoryAntcollectorClient(),
        table="agentlens_trace",
    )

    items, total = store.query_record_list(
        job_uuid="j-1",
        diagnoser_uuid=[],
    )

    assert items == []
    assert total == 0
    assert reader.sql == ""


def test_detail_round_trip_normalizes_all_record_timestamps():
    store = _make_store()
    record = _make(uuid="r-times")
    record.reviewed_at = datetime(2026, 7, 19, 9, 10, tzinfo=UTC)
    record.diagnosed_at = datetime(2026, 7, 19, 9, 0, tzinfo=UTC)
    record.target_created_at = "2026-07-19T08:00:00+00:00"
    record.feedback = {"remark": "full detail"}
    record.exp_ver_id = "|1001|1002|"

    store.write_record(record)
    restored = store.get_record("r-times")

    assert restored is not None
    assert restored.reviewed_at == datetime(2026, 7, 19, 9, 10, tzinfo=UTC)
    assert restored.diagnosed_at == datetime(2026, 7, 19, 9, 0, tzinfo=UTC)
    assert restored.target_created_at == datetime(2026, 7, 19, 8, 0, tzinfo=UTC)
    assert restored.metrics == record.metrics
    assert restored.feedback == {"remark": "full detail"}
    assert restored.owner_id == "owner-1"
    assert restored.exp_ver_id == "|1001|1002|"


def test_esc_blocks_sql_injection():
    """_esc 拒绝含引号/分号等非法字符的输入。"""
    import pytest

    from agentlens.service.diagnosis_record_store import _SAFE_TS, _esc

    # 合法值通过
    assert _esc("j-abc12345") == "j-abc12345"
    assert _esc("good") == "good"
    assert _esc("2024-01-01 00:00:00", _SAFE_TS) == "2024-01-01 00:00:00"
    # 注入尝试被拒
    with pytest.raises(ValueError):
        _esc("'; DROP TABLE--")
    with pytest.raises(ValueError):
        _esc("bad OR 1=1")
    with pytest.raises(ValueError):
        _esc("2024-01-01'; DROP", _SAFE_TS)


def test_missing_optional_column_parses_signoz_no_field_message_only():
    from agentlens.service.diagnosis_record_store import _missing_optional_column

    error = SignozQueryError(
        "execute sql failed: Create logical plan failed, caused by: "
        'Schema error: No field named "attributes.model". '
        'Valid fields are "attributes.owner_id", "attributes.exp_ver_id".'
    )

    assert _missing_optional_column(error) == "attributes.model"


def test_missing_optional_column_keeps_legacy_error_formats():
    from agentlens.service.diagnosis_record_store import _missing_optional_column

    assert _missing_optional_column(SignozQueryError("unknown column attributes.model")) == (
        "attributes.model"
    )
    assert (
        _missing_optional_column(
            SignozQueryError("query validation failed for attributes.exp_ver_id")
        )
        == "attributes.exp_ver_id"
    )


def test_query_record_list_normalizes_offset_aware_iso_to_server_timezone(monkeypatch):
    import time

    def set_tz(tz: str) -> None:
        monkeypatch.setenv("TZ", tz)
        time.tzset()

    try:
        set_tz("UTC")
        reader = _ListReader([])
        store = DiagnosisRecordStore(
            reader,
            InMemoryAntcollectorClient(),
            table="agentlens_trace",
        )
        store.query_record_list(
            job_uuid="j-1",
            start_time="2026-12-15T17:06:38+08:00",
            end_time="2026-12-15T20:06:38+08:00",
        )
        assert "`period` >= '2026-12-15 09:06:38'" in reader.sql
        assert "`attributes.target_created_at` >= '2026-12-15 09:06:38'" in reader.sql
        assert "`attributes.target_created_at` < '2026-12-15 12:06:38'" in reader.sql

        store.query_record_list(
            job_uuid="j-1",
            start_time="2026-12-15T09:06:38Z",
            end_time="2026-12-15T12:06:38.500000Z",
        )
        assert "`period` >= '2026-12-15 09:06:38'" in reader.sql
        assert "`attributes.target_created_at` < '2026-12-15 12:06:38.500000'" in reader.sql

        # Valid 20-minute interval across America/New_York repeated DST hour on a UTC host.
        store.query_record_list(
            job_uuid="j-1",
            start_time="2026-11-01T01:50:00-04:00",
            end_time="2026-11-01T01:10:00-05:00",
        )
        assert "`attributes.target_created_at` >= '2026-11-01 05:50:00'" in reader.sql
        assert "`attributes.target_created_at` < '2026-11-01 06:10:00'" in reader.sql

        # Non-UTC fixed-offset host converts the same repeated-hour range unambiguously.
        set_tz("Asia/Shanghai")
        store.query_record_list(
            job_uuid="j-1",
            start_time="2026-11-01T01:50:00-04:00",
            end_time="2026-11-01T01:10:00-05:00",
        )
        assert "`attributes.target_created_at` >= '2026-11-01 13:50:00'" in reader.sql
        assert "`attributes.target_created_at` < '2026-11-01 14:10:00'" in reader.sql

        # Non-UTC DST host rejects ambiguous repeated-hour boundaries explicitly rather than
        # generating an inverted SQL predicate that silently returns an empty list.
        set_tz("America/New_York")
        reader.sql = ""
        with pytest.raises(InvalidTimeRange, match="ambiguous repeated local DST hour"):
            store.query_record_list(
                job_uuid="j-1",
                start_time="2026-11-01T01:50:00-04:00",
                end_time="2026-11-01T01:10:00-05:00",
            )
        assert reader.sql == ""

        # Non-ambiguous boundaries spanning the autumn fallback still execute normally.
        store.query_record_list(
            job_uuid="j-1",
            start_time="2026-11-01T00:00:00-04:00",
            end_time="2026-11-01T02:30:00-05:00",
        )
        assert "`attributes.target_created_at` >= '2026-11-01 00:00:00'" in reader.sql
        assert "`attributes.target_created_at` < '2026-11-01 02:30:00'" in reader.sql

        with pytest.raises(ValueError, match="unsafe SQL literal"):
            store.query_record_list(
                job_uuid="j-1",
                start_time="2026-12-15T17:06:38+08:00' OR '1'='1",
                end_time="2026-12-15T20:06:38+08:00",
            )
    finally:
        monkeypatch.undo()
        time.tzset()


_LOGICAL_RECORDS = 60_000
_REVIEW_REVISIONS = 40_000


def _expected_order(items, sort_by, sort_order):
    """The pre-#675 Python ordering, kept as the reference for SQL paging."""
    from agentlens.service.diagnosis_record_store import _datetime_rank

    items = sorted(items, key=lambda item: item.uuid)
    with_value = [item for item in items if getattr(item, sort_by) is not None]
    without_value = [item for item in items if getattr(item, sort_by) is None]
    if sort_by in {"reviewed_at", "diagnosed_at", "target_created_at"}:
        with_value.sort(
            key=lambda item: _datetime_rank(getattr(item, sort_by)),
            reverse=sort_order == "desc",
        )
    else:
        with_value.sort(key=lambda item: getattr(item, sort_by), reverse=sort_order == "desc")
    return with_value + without_value


@pytest.fixture(scope="module")
def large_record_list():
    base = datetime.now() - timedelta(days=2)
    jobs = [f"j-{i}" for i in range(5)]
    uuids = ["R001"] + [f"r-{i:05d}" for i in range(1, _LOGICAL_RECORDS)]
    template = _list_row("template", **{"attributes.record.body": "{}"})

    def version(i, reviewed=False):
        written = base + timedelta(
            seconds=_LOGICAL_RECORDS + _REVIEW_REVISIONS - i if reviewed else i
        )
        return {
            **template,
            "period": _period(written),
            "attributes.uuid": uuids[i],
            "attributes.job_uuid": jobs[i % len(jobs)],
            "attributes.target_id": f"trace-{uuids[i]}",
            "attributes.review_status": "confirmed" if reviewed else "pending",
            "attributes.reviewed_at": str(int(written.timestamp())) if reviewed else "",
        }

    reader = _SqliteReader(version(i) for i in range(_LOGICAL_RECORDS))
    with closing(reader.db):
        # The initial R001 is first and its appended review is the last physical row.
        reader.add(version(i, reviewed=True) for i in reversed(range(_REVIEW_REVISIONS)))
        reader.db.execute(
            "CREATE INDEX record_uuid ON agentlens_trace (COALESCE(`attributes.uuid`, ''))"
        )
        store = DiagnosisRecordStore(reader, InMemoryAntcollectorClient(), table="agentlens_trace")
        yield store, jobs, uuids


def test_record_list_counts_and_pages_60k_logical_records_over_100k_rows(large_record_list):
    store, jobs, uuids = large_record_list
    limit = 200
    for offset in range(0, _LOGICAL_RECORDS + limit, limit):
        items, total = store.query_record_list(
            job_uuid=jobs, limit=limit, offset=offset, sort_by="uuid", sort_order="asc"
        )
        assert total == _LOGICAL_RECORDS
        assert [item.uuid for item in items] == uuids[offset : offset + limit]
        for i, item in enumerate(items, offset):
            assert item.review_status == (
                ReviewStatus.CONFIRMED if i < _REVIEW_REVISIONS else ReviewStatus.PENDING
            )


def test_record_list_pending_filter_never_returns_superseded_r001(large_record_list):
    store, jobs, uuids = large_record_list
    items, total = store.query_record_list(job_uuid=jobs, review_status="pending")
    assert total == _LOGICAL_RECORDS - _REVIEW_REVISIONS
    assert [item.uuid for item in items] == uuids[_REVIEW_REVISIONS : _REVIEW_REVISIONS + 50]
    assert store.query_record_list(
        job_uuid=jobs, review_status="pending", keyword="trace-R001"
    ) == ([], 0)
    items, total = store.query_record_list(
        job_uuid=jobs, review_status="confirmed", keyword="trace-R001"
    )
    assert total == 1
    assert [(item.uuid, item.review_status) for item in items] == [("R001", ReviewStatus.CONFIRMED)]


def _ordering_rows():
    rows = []
    instants = [
        "2026-12-30T10:00:00Z",
        "2026-12-30T18:00:00+08:00",
        "2026-12-30 18:00:00",
        "2026-12-30T18:00:00.000001",
        "2026-12-30T09:59:59.999999+00:00",
        "1767088800",
        "1767088800000",
        "",
        None,
        "not-a-date",
        "2026-12-30T10:00:00Z",
        "2026-02-30T10:00:00",
    ]
    for i, instant in enumerate(instants):
        rows.append(
            _list_row(
                f"r-{i:02d}",
                **{
                    "attributes.job_uuid": f"j-{i % 2}",
                    "attributes.target_id": ["trace-b", "trace-a", ""][i % 3],
                    "attributes.verdict": ["bad", "good", "failed"][i % 3],
                    "attributes.review_status": ["pending", "confirmed"][i % 2],
                    "attributes.reviewed_at": instants[(i + 3) % len(instants)],
                    "attributes.diagnosed_at": instant,
                    "attributes.target_created_at": instants[(i + 7) % len(instants)],
                },
            )
        )
    # Older version of r-00 that must not appear.
    rows.append(_list_row("r-00", period=_period(datetime.now() - timedelta(hours=3))))
    return rows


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
def test_record_list_total_order_ties_and_null_datetimes_across_jobs(
    fixed_offset_tz, sort_by, sort_order
):
    store = DiagnosisRecordStore(
        _SqliteReader(_ordering_rows()), InMemoryAntcollectorClient(), table="agentlens_trace"
    )
    kwargs = {"job_uuid": ["j-0", "j-1"], "sort_by": sort_by, "sort_order": sort_order}

    paged = []
    for offset in range(0, 12, 3):
        items, total = store.query_record_list(task_uuid="t-1", offset=offset, limit=3, **kwargs)
        assert total == 12
        assert len(items) == 3
        paged.extend(items)
    everything, total = store.query_record_list(task_uuid="t-1", limit=200, **kwargs)

    assert total == len(paged) == 12
    assert [item.uuid for item in paged] == [
        item.uuid for item in _expected_order(everything, sort_by, sort_order)
    ]
    if sort_by in {"reviewed_at", "diagnosed_at", "target_created_at"}:
        values = [getattr(item, sort_by) for item in paged]
        assert values[-4:] == [None] * 4


def test_record_list_same_attempt_same_period_prefers_reviewed_version():
    period = _period(datetime.now() - timedelta(hours=1))
    reviewed = _list_row(
        "r-tie",
        period=period,
        **{
            "attributes.review_status": "confirmed",
            "attributes.reviewed_at": datetime.now().isoformat(),
        },
    )
    unreviewed = _list_row("r-tie", period=period)
    for rows in ([reviewed, unreviewed], [unreviewed, reviewed]):
        store = DiagnosisRecordStore(
            _SqliteReader(rows), InMemoryAntcollectorClient(), table="agentlens_trace"
        )
        items, total = store.query_record_list(job_uuid="j-1")
        assert total == 1
        assert [item.review_status for item in items] == [ReviewStatus.CONFIRMED]
        items, total = store.query_record_list(job_uuid="j-1", review_status="pending")
        assert (items, total) == ([], 0)


def test_record_list_keyword_is_post_dedup_and_escaped():
    old = _period(datetime.now() - timedelta(hours=2))
    rows = [
        _list_row("r-old", period=old, **{"attributes.summary": "Needle in old version"}),
        _list_row("r-old", **{"attributes.summary": "rewritten"}),
        _list_row("r-new", **{"attributes.summary": "has a NEEDLE"}),
        _list_row("r-percent", **{"attributes.summary": "100%_done!'s"}),
        _list_row("r-plain", **{"attributes.summary": "1000 done", "attributes.target_id": "x"}),
    ]
    reader = _SqliteReader(rows)
    store = DiagnosisRecordStore(reader, InMemoryAntcollectorClient(), table="agentlens_trace")

    def uuids(keyword):
        items, total = store.query_record_list(job_uuid="j-1", keyword=keyword)
        assert total == len(items)
        return {item.uuid for item in items}

    assert uuids("needle") == {"r-new"}
    assert "ESCAPE '!'" in reader.sql
    for keyword in ("%", "0%_d", "_", "!", "'s", "!'"):
        assert uuids(keyword) == {"r-percent"}
    assert uuids("trace-r-PLAIN") == set()
    assert uuids("TRACE-R-OLD") == {"r-old"}
    store.query_record_list(job_uuid="j-1")
    assert "ESCAPE" not in reader.sql


def test_record_list_excludes_unrequested_jobs_from_partitions_and_total():
    period = _period(datetime.now() - timedelta(hours=2))
    rows = [
        _list_row("r-shared", period=period),
        _list_row(
            "r-shared",
            period=period,
            **{"attributes.job_uuid": "j-foreign", "attributes.review_status": "confirmed"},
        ),
        _list_row("r-foreign", **{"attributes.job_uuid": "j-foreign"}),
    ]
    store = DiagnosisRecordStore(
        _SqliteReader(rows), InMemoryAntcollectorClient(), table="agentlens_trace"
    )

    items, total = store.query_record_list(job_uuid="j-1")
    assert total == 1
    assert [(item.uuid, item.job_uuid, item.review_status) for item in items] == [
        ("r-shared", "j-1", ReviewStatus.PENDING)
    ]
    items, total = store.query_record_list(job_uuid="j-1", review_status="confirmed")
    assert (items, total) == ([], 0)


def test_record_list_response_uses_one_snapshot_for_tied_reviews():
    class InterleavingReader(_SqliteReader):
        pending_rows = []

        def iter_query(self, sql, **kwargs):
            rows = list(super().iter_query(sql, **kwargs))
            if "_total_count" in sql and self.pending_rows:
                self.add(self.pending_rows)
                self.pending_rows = []
            return iter(rows)

    period = _period(datetime.now() - timedelta(hours=1))
    reader = InterleavingReader(
        [_list_row("r-a", period=period), _list_row("r-b"), _list_row("r-c")]
    )
    store = DiagnosisRecordStore(reader, InMemoryAntcollectorClient(), table="agentlens_trace")
    review = _list_row(
        "r-a",
        period=period,
        **{"attributes.review_status": "confirmed", "attributes.reviewed_at": period},
    )

    reader.pending_rows = [review]
    items, total = store.query_record_list(
        job_uuid="j-1", sort_by="uuid", sort_order="asc", review_status="pending"
    )
    assert len(reader.statements) == 1
    assert total == 3
    assert [(item.uuid, item.review_status.value) for item in items] == [
        ("r-a", "pending"),
        ("r-b", "pending"),
        ("r-c", "pending"),
    ]

    items, total = store.query_record_list(job_uuid="j-1", sort_by="uuid", sort_order="asc")
    assert items[0].review_status == ReviewStatus.CONFIRMED
    items, total = store.query_record_list(job_uuid="j-1", review_status="pending")
    assert total == 2
    assert {item.uuid for item in items} == {"r-b", "r-c"}


def test_record_list_strict_reader_enforces_time_windows():
    now = datetime.now()
    rows = [
        _list_row("r-inside", **{"attributes.target_created_at": _period(now - timedelta(days=3))}),
        _list_row(
            "r-old-target",
            **{"attributes.target_created_at": _period(now - timedelta(days=9))},
        ),
        _list_row(
            "r-future-target",
            **{"attributes.target_created_at": _period(now + timedelta(days=1))},
        ),
        _list_row(
            "r-old-period",
            period=_period(now - timedelta(days=8)),
            **{"attributes.target_created_at": _period(now - timedelta(days=3))},
        ),
    ]
    store = DiagnosisRecordStore(
        _SqliteReader(rows), InMemoryAntcollectorClient(), table="agentlens_trace"
    )

    items, total = store.query_record_list(job_uuid="j-1")
    assert total == 1
    assert [item.uuid for item in items] == ["r-inside"]
    items, total = store.query_record_list(
        job_uuid="j-1",
        start_time=(now - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S"),
        end_time=(now - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S"),
    )
    assert {item.uuid for item in items} == {"r-inside", "r-old-target", "r-old-period"}
    items, total = store.query_record_list(job_uuid="j-1", task_uuid="t-1")
    assert total == 4


def test_record_list_shows_feedback_committed_earlier_in_the_current_second(monkeypatch):
    import agentlens.service.diagnosis_record_store as module

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 28, 16, 10, 40, 996129)

    created = {"attributes.target_created_at": "2026-10-27 12:00:00.000000"}
    rows = [
        _list_row("R001", period="2026-10-28 15:00:00.000000", **created),
        _list_row(
            "R001",
            period="2026-10-28 16:10:40.116882",
            **created,
            **{
                "attributes.review_status": "confirmed",
                "attributes.reviewed_at": "2026-10-28T16:10:40.116882",
            },
        ),
    ]
    store = DiagnosisRecordStore(
        _SqliteReader(rows), InMemoryAntcollectorClient(), table="main.agentlens_trace"
    )
    monkeypatch.setattr(module, "datetime", Clock)

    assert store.query_record_list(job_uuid="j-1", review_status="pending") == ([], 0)
    items, total = store.query_record_list(job_uuid="j-1")
    assert total == 1
    assert [item.review_status for item in items] == [ReviewStatus.CONFIRMED]
    assert "FROM `main`.`agentlens_trace`" in store.reader.sql


def test_record_list_offset_past_end_returns_exact_total():
    reader = _SqliteReader([_list_row("r-a"), _list_row("r-b")])
    store = DiagnosisRecordStore(reader, InMemoryAntcollectorClient(), table="agentlens_trace")

    assert store.query_record_list(job_uuid="j-1", offset=5) == ([], 2)
    assert len(reader.statements) == 1
    assert store.query_record_list(job_uuid="j-1", offset=2**64) == ([], 2)
    assert store.query_record_list(job_uuid="j-1", limit=0) == ([], 2)
    with pytest.raises(ValueError, match="negative"):
        store.query_record_list(job_uuid="j-1", offset=-1)

    empty = _SqliteReader()
    store = DiagnosisRecordStore(empty, InMemoryAntcollectorClient(), table="agentlens_trace")
    assert store.query_record_list(job_uuid="j-1") == ([], 0)
    assert len(empty.statements) == 1
