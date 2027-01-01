"""Deterministic evaluation checkpointing, fencing, and 100-sample crash-resume parity."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import BigInteger, create_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker

from agentlens.diagnoser.base import Executor
from agentlens.diagnoser.registry import ExecutorRegistry
from agentlens.domain.dataset import TraceQuerySpec
from agentlens.domain.diagnosis_record import DiagnosisResult, Execution, Metric
from agentlens.domain.enums import (
    DatasetType,
    DiagnoserMode,
    DiagnoserType,
    TaskStatus,
    Verdict,
)
from agentlens.domain.task import Task
from agentlens.infra.ob.models import Base, TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.ob.task_checkpoint import (
    CheckpointConflictError,
    CheckpointExpiredError,
    CheckpointMismatchError,
    TaskCheckpointStore,
    build_checkpoint_payload,
    compute_inputs_digest,
    compute_snapshot_digest,
    is_deterministic_rule_task,
    validate_checkpoint,
)
from agentlens.kernel.worker.runner import Runner


class _CrashAfter(RuntimeError):
    pass


class _DeterministicRuleExecutor(Executor):
    """Emits BAD for indices matching ``bad_predicate`` and tracks every evaluated trace ID."""

    def __init__(self, spec: dict, *, evaluated: list[str], bad_indices: set[int], crash_at=None):
        super().__init__(spec)
        self.evaluated = evaluated
        self.bad_indices = bad_indices
        self.crash_at = crash_at

    def evaluate(self, trace):
        idx = int(trace.trace_id.split("-")[1])
        self.evaluated.append(trace.trace_id)
        if self.crash_at is not None and len(self.evaluated) == self.crash_at:
            raise _CrashAfter(f"simulated crash after sample {idx}")
        verdict = Verdict.BAD if idx in self.bad_indices else Verdict.GOOD
        return DiagnosisResult(
            metrics=[Metric(name="rule_ok", verdict=verdict, reason=f"sample {idx}")],
            execution=Execution.succeeded({}),
        )


class _FakeTraceStore:
    def __init__(self, trace_ids: list[str]) -> None:
        self.trace_ids = list(trace_ids)
        self.hydrated_ids: list[str] = []

    def read_trace_targets(self, spec, fields, span_names):
        rows = [
            {
                "trace_id": tid,
                "span_id": f"s-{tid}",
                "name": "root",
                "start_time_unix_nano": "2026-12-01T00:00:00.000Z",
            }
            for tid in self.trace_ids
        ]
        return list(self.trace_ids), rows

    def read_trace_spans_batch_range(self, spec, hydrate_ids, start, end):
        self.hydrated_ids.extend(hydrate_ids)
        return [
            {
                "trace_id": tid,
                "span_id": f"s-{tid}",
                "name": "root",
                "start_time_unix_nano": "2026-12-01T00:00:00.000Z",
                "end_time_unix_nano": "2026-12-01T00:00:00.100Z",
                "status_code": "OK",
                "attributes_string": {},
            }
            for tid in hydrate_ids
        ]


class _FakeRecordStore:
    def __init__(self, *, fail_flush_on: int | None = None) -> None:
        self.by_uuid: dict[str, object] = {}
        self.writes = 0
        self.flushes = 0
        self.fail_flush_on = fail_flush_on

    def write_record(self, record, *, attempt: int = 0) -> str:
        self.writes += 1
        self.by_uuid[record.uuid] = (
            record.target_id,
            record.diagnoser_uuid,
            record.verdict.value,
            [(m.name, m.verdict.value, m.reason) for m in record.metrics],
        )
        return record.uuid

    def force_flush(self) -> bool:
        self.flushes += 1
        if self.fail_flush_on is not None and self.flushes == self.fail_flush_on:
            return False
        return True


@compiles(BigInteger, "sqlite")
def _sqlite_bigint(type_, compiler, **kw):
    return "INTEGER"


def _make_sqlite_env():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine)
    return engine, sf


def _seed_task(sf, task_uuid: str, job_uuid: str = "job-1", worker: str = "w1", attempt: int = 1):
    now = datetime(2026, 12, 1, 12, 0, 0)
    with sf() as session:
        table = TaskTable(session)
        table.insert(
            Task(
                uuid=task_uuid,
                job_uuid=job_uuid,
                status=TaskStatus.RUNNING,
                worker=worker,
                scheduled_at=now,
                started_at=now,
                finished_at=None,
                attempt=attempt,
                msg="",
                gmt_create=now,
                gmt_modified=now,
                creator="test",
                modifier="test",
                execution_snapshot=None,
            )
        )


def _make_fixture(badcase_only: bool):
    trace_ids = [f"trace-{i:03d}" for i in range(1, 101)]
    job = SimpleNamespace(
        uuid="job-1",
        space_uuid="space-1",
        spec={"save_badcase_only": badcase_only},
    )
    dataset = SimpleNamespace(
        uuid="ds-1",
        type=DatasetType.SIGNOZ,
        spec={"table": "traces", "time_range": "1h", "limit": 200},
        query_spec=lambda: {"group_batch_size": 100, "time_offset": "0m"},
    )
    diagnoser = SimpleNamespace(
        uuid="diag-rule-1",
        name="det_rule",
        version=1,
        type=DiagnoserType.CUSTOM,
        mode=DiagnoserMode.RULE,
        spec={"executor": "test_det_cp", "metrics": [{"name": "rule_ok"}]},
    )
    spec = TraceQuerySpec(
        table="traces",
        where="1=1",
        time_range="1h",
        start_time="2026-12-01 11:00:00",
        end_time="2026-12-01 12:00:00",
        limit=200,
    )
    return trace_ids, job, dataset, [diagnoser], spec


def _run_with_runner(
    *,
    sf,
    task_uuid: str,
    worker: str,
    attempt: int,
    job,
    dataset,
    diagnosers,
    spec,
    traces: _FakeTraceStore,
    records: _FakeRecordStore,
    bad_indices: set[int],
    crash_at: int | None = None,
    monkeypatch,
    checkpoints_seen: list[int] | None = None,
):
    evaluated: list[str] = []
    store = TaskCheckpointStore(sf)
    orig_commit = store.commit

    def spy_commit(tu, wu, ta, cp):
        if checkpoints_seen is not None:
            checkpoints_seen.append(cp["completed_samples"])
        return orig_commit(tu, wu, ta, cp)

    if checkpoints_seen is not None:
        store.commit = spy_commit

    def fake_create(mode, name, runtime_spec):
        return _DeterministicRuleExecutor(
            runtime_spec,
            evaluated=evaluated,
            bad_indices=bad_indices,
        )

    def fake_project(trace):
        if crash_at is not None and trace.trace_id == f"trace-{crash_at + 1:03d}":
            raise _CrashAfter(f"simulated worker crash after sample {crash_at}")
        return trace

    monkeypatch.setattr(ExecutorRegistry, "create", staticmethod(fake_create))
    monkeypatch.setattr(
        "agentlens.kernel.worker.runner.project_trace",
        fake_project,
    )
    monkeypatch.setattr(
        "agentlens.kernel.worker.runner.resolve_executor_name",
        lambda *args, **kwargs: "test_det_cp",
    )

    with sf() as session:
        task_table = TaskTable(session)
        task = task_table.get_by_uuid(task_uuid)
        assert task is not None
        runner = Runner(
            task_table=task_table,
            job_table=None,
            dataset_table=None,
            diagnoser_table=None,
            trace_store=traces,
            record_store=records,
            self_uuid=worker,
            session_factory=sf,
            checkpoint_store=store,
            checkpoint_interval=10,
        )
        runner._run_signoz(task, job, dataset, diagnosers, spec, "generic")
        finished = task_table.get_by_uuid(task_uuid)
    return evaluated, finished


@pytest.mark.parametrize(
    ("name", "badcase_only", "bad_indices", "expected_saved"),
    [
        ("dense_100", False, {i for i in range(1, 101) if i % 5 == 0}, 100),
        ("sparse_20", True, {i for i in range(1, 101) if i % 5 == 0}, 20),
        ("zero_0", True, set(), 0),
    ],
)
def test_interrupt_after_67_resumes_at_61_and_matches_uninterrupted_run(
    monkeypatch, name, badcase_only, bad_indices, expected_saved
):
    trace_ids, job, dataset, diagnosers, spec = _make_fixture(badcase_only)

    # 1. Uninterrupted 100-sample control run
    _, sf_ctrl = _make_sqlite_env()
    _seed_task(sf_ctrl, f"task-{name}", worker="w-ctrl", attempt=1)
    ctrl_traces = _FakeTraceStore(trace_ids)
    ctrl_records = _FakeRecordStore()
    ctrl_eval, ctrl_task = _run_with_runner(
        sf=sf_ctrl,
        task_uuid=f"task-{name}",
        worker="w-ctrl",
        attempt=1,
        job=job,
        dataset=dataset,
        diagnosers=diagnosers,
        spec=spec,
        traces=ctrl_traces,
        records=ctrl_records,
        bad_indices=bad_indices,
        monkeypatch=monkeypatch,
    )
    assert len(ctrl_eval) == 100
    assert len(ctrl_records.by_uuid) == expected_saved
    assert ctrl_task.status == TaskStatus.SUCCEEDED

    # 2. Interrupted run: crash Worker 1 right after sample 67
    _, sf_res = _make_sqlite_env()
    task_uuid = f"task-{name}"
    _seed_task(sf_res, task_uuid, worker="w1", attempt=1)
    res_traces_1 = _FakeTraceStore(trace_ids)
    res_records = _FakeRecordStore()
    cp_commits: list[int] = []
    with pytest.raises(_CrashAfter, match="sample 67"):
        _run_with_runner(
            sf=sf_res,
            task_uuid=task_uuid,
            worker="w1",
            attempt=1,
            job=job,
            dataset=dataset,
            diagnosers=diagnosers,
            spec=spec,
            traces=res_traces_1,
            records=res_records,
            bad_indices=bad_indices,
            crash_at=67,
            monkeypatch=monkeypatch,
            checkpoints_seen=cp_commits,
        )
    # Checkpoints committed at every 10 input samples regardless of record count!
    assert cp_commits == [10, 20, 30, 40, 50, 60]
    assert TaskCheckpointStore(sf_res).load(task_uuid)["completed_samples"] == 60
    assert res_records.flushes == 6

    # Simulate rescue + reassignment to Worker 2 (attempt=2); checkpoint MUST survive.
    with sf_res() as session:
        tt = TaskTable(session)
        rescued, failed = tt.reset_orphaned_by_worker("w1", max_task_attempts=2)
        assert (rescued, failed) == (1, 0)
        assert tt.cas_dispatch(task_uuid, "w2")
        assert tt.cas_start_running(task_uuid, "w2")
        t2 = tt.get_by_uuid(task_uuid)
        assert t2.attempt == 2 and t2.task_checkpoint["completed_samples"] == 60

    # Replacement Worker resumes at sample 61 without repeating samples 1..60!
    res_traces_2 = _FakeTraceStore(trace_ids)
    res_eval_2, res_task = _run_with_runner(
        sf=sf_res,
        task_uuid=task_uuid,
        worker="w2",
        attempt=2,
        job=job,
        dataset=dataset,
        diagnosers=diagnosers,
        spec=spec,
        traces=res_traces_2,
        records=res_records,
        bad_indices=bad_indices,
        monkeypatch=monkeypatch,
        checkpoints_seen=cp_commits,
    )
    assert res_eval_2 == [f"trace-{i:03d}" for i in range(61, 101)]
    assert res_traces_2.hydrated_ids == [f"trace-{i:03d}" for i in range(61, 101)]
    assert cp_commits == [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
    assert res_task.status == TaskStatus.SUCCEEDED
    assert f"saved_records={expected_saved}" in res_task.msg
    assert res_records.by_uuid == ctrl_records.by_uuid
    assert res_task.stats == ctrl_task.stats


def test_mismatched_inputs_snapshot_task_and_stale_worker_are_rejected():
    _, sf = _make_sqlite_env()
    _seed_task(sf, "task-a", worker="w1", attempt=1)
    store = TaskCheckpointStore(sf)
    trace_ids, job, dataset, diagnosers, _ = _make_fixture(False)
    inputs_digest = compute_inputs_digest(trace_ids)
    snapshot_digest = compute_snapshot_digest(
        task=SimpleNamespace(execution_snapshot=None),
        job=job,
        diagnosers=diagnosers,
        save_badcase_only=False,
    )
    cp = build_checkpoint_payload(
        task_uuid="task-a",
        worker_uuid="w1",
        task_attempt=1,
        inputs_digest=inputs_digest,
        snapshot_digest=snapshot_digest,
        total_samples=100,
        completed_samples=60,
        last_trace_id="trace-060",
        saved_records=60,
        acc_state={"stats": {"source": {"total": 100}, "diagnosers": {}}},
    )
    store.commit("task-a", "w1", 1, cp)

    # Task mismatch
    with pytest.raises(CheckpointMismatchError, match="task_uuid"):
        validate_checkpoint(
            cp,
            task_uuid="task-other",
            inputs_digest=inputs_digest,
            snapshot_digest=snapshot_digest,
            total_samples=100,
        )
    # Input suffix change mismatch
    changed_ids = list(trace_ids)
    changed_ids[-1] = "trace-999"
    with pytest.raises(CheckpointMismatchError, match="inputs_digest"):
        validate_checkpoint(
            cp,
            task_uuid="task-a",
            inputs_digest=compute_inputs_digest(changed_ids),
            snapshot_digest=snapshot_digest,
            total_samples=100,
        )
    # Frozen config mismatch
    with pytest.raises(CheckpointMismatchError, match="snapshot_digest"):
        validate_checkpoint(
            cp,
            task_uuid="task-a",
            inputs_digest=inputs_digest,
            snapshot_digest="deadbeef",
            total_samples=100,
        )
    # Expired checkpoint rejected
    expired_cp = deepcopy(cp)
    expired_cp["expires_at"] = (datetime.now() - timedelta(seconds=1)).isoformat()
    with pytest.raises(CheckpointExpiredError):
        validate_checkpoint(
            expired_cp,
            task_uuid="task-a",
            inputs_digest=inputs_digest,
            snapshot_digest=snapshot_digest,
            total_samples=100,
        )

    # Stale worker rejected on commit
    with sf() as session:
        row = session.query(TaskModel).filter_by(uuid="task-a").one()
        row.worker = "w2"
        row.attempt = 2
        session.commit()
    with pytest.raises(CheckpointConflictError, match="stale worker"):
        store.commit("task-a", "w1", 1, {**cp, "completed_samples": 70})

    # Non-monotonic rollback rejected on commit even for active owner
    with pytest.raises(CheckpointConflictError, match="backwards"):
        store.commit("task-a", "w2", 2, {**cp, "completed_samples": 50})

    # Progress still at 60
    assert store.load("task-a")["completed_samples"] == 60


def test_flush_failure_prevents_checkpoint_from_advancing(monkeypatch):
    trace_ids, job, dataset, diagnosers, spec = _make_fixture(False)
    _, sf = _make_sqlite_env()
    _seed_task(sf, "task-flush", worker="w1", attempt=1)
    traces = _FakeTraceStore(trace_ids)
    records = _FakeRecordStore(fail_flush_on=2)
    with pytest.raises(RuntimeError, match="returned False"):
        _run_with_runner(
            sf=sf,
            task_uuid="task-flush",
            worker="w1",
            attempt=1,
            job=job,
            dataset=dataset,
            diagnosers=diagnosers,
            spec=spec,
            traces=traces,
            records=records,
            bad_indices=set(),
            monkeypatch=monkeypatch,
        )
    # First checkpoint (10) committed; second flush failed before committing 20.
    assert TaskCheckpointStore(sf).load("task-flush")["completed_samples"] == 10


def test_eligibility_requires_all_rule_diagnosers_and_attempt_limit_preserved():
    rule_d = SimpleNamespace(mode=DiagnoserMode.RULE)
    llm_d = SimpleNamespace(mode=DiagnoserMode.LLM)
    assert is_deterministic_rule_task([rule_d]) is True
    assert is_deterministic_rule_task([rule_d, llm_d]) is False
    assert is_deterministic_rule_task([]) is False

    _, sf = _make_sqlite_env()
    _seed_task(sf, "task-limit", worker="w1", attempt=2)
    with sf() as session:
        rescued, failed = TaskTable(session).reset_orphaned_by_worker("w1", max_task_attempts=2)
        assert (rescued, failed) == (0, 1)
        assert TaskTable(session).get_by_uuid("task-limit").status == TaskStatus.FAILED


@pytest.mark.parametrize(
    ("failure", "confirmed"),
    [("rejected", 10), ("exception", 10), ("dropped", 10), ("tail", 90), ("dry-run", 0)],
)
def test_sdk_queue_drain_does_not_acknowledge_missing_records(monkeypatch, failure, confirmed):
    from opentelemetry.sdk.trace.export import SpanExportResult

    from agentlens.infra.antcollector.client import HttpAntcollectorClient, OTLPSpanExporter
    from agentlens.infra.signoz.client import InMemorySignozClient
    from agentlens.service.diagnosis_record_store import DiagnosisRecordStore

    monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    received = []
    missing = f"trace-{confirmed + 1:03d}"

    def export(_exporter, spans):
        if any(s.attributes["target_id"] == missing for s in spans):
            if failure in ("rejected", "tail"):
                return SpanExportResult.FAILURE
            if failure == "exception":
                raise RuntimeError("collector unavailable")
        received.extend(s.attributes["target_id"] for s in spans)
        return SpanExportResult.SUCCESS

    monkeypatch.setattr(OTLPSpanExporter, "export", export)
    endpoint = "" if failure == "dry-run" else "http://collector.invalid/v1/traces"
    writer = HttpAntcollectorClient(endpoint)
    if failure == "dropped":
        # A span dropped before export cannot be recovered by force_flush().
        write = writer.write_span

        def drop_one(table, name, attributes, body):
            if attributes["target_id"] != missing:
                write(table, name, attributes, body)

        monkeypatch.setattr(writer, "write_span", drop_one)
    records = DiagnosisRecordStore(InMemorySignozClient(), writer, table="traces")
    trace_ids, job, dataset, diagnosers, spec = _make_fixture(False)
    _, sf = _make_sqlite_env()
    _seed_task(sf, "task-sdk-flush")
    try:
        with pytest.raises(RuntimeError, match="unconfirmed diagnosis records"):
            _run_with_runner(
                sf=sf,
                task_uuid="task-sdk-flush",
                worker="w1",
                attempt=1,
                job=job,
                dataset=dataset,
                diagnosers=diagnosers,
                spec=spec,
                traces=_FakeTraceStore(trace_ids[:95]),
                records=records,
                bad_indices=set(),
                monkeypatch=monkeypatch,
            )
        assert received[:confirmed] == trace_ids[:confirmed]
        assert missing not in received
        checkpoint = TaskCheckpointStore(sf).load("task-sdk-flush")
        if confirmed:
            assert checkpoint["completed_samples"] == confirmed
        else:
            assert checkpoint is None
    finally:
        writer.close()
