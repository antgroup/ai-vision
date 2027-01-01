"""Unit and integration tests for deterministic evaluation batch checkpointing."""

from __future__ import annotations

import importlib.util
import json
import threading
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import BigInteger, create_engine, inspect, update
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agentlens.diagnoser.base import (
    ApplicabilitySkipped,
    Executor,
    PreEvaluateDecision,
    PreEvaluateInput,
    PreEvaluateSpanFields,
)
from agentlens.diagnoser.registry import ExecutorRegistry
from agentlens.domain.dataset import Dataset
from agentlens.domain.diagnoser import Diagnoser
from agentlens.domain.diagnosis_record import DiagnosisResult, Execution, Metric
from agentlens.domain.enums import (
    DatasetType,
    DiagnoserMode,
    DiagnoserType,
    JobStatus,
    JobTriggerType,
    ModelConnectionStatus,
    TaskStatus,
    Verdict,
)
from agentlens.domain.errors import Conflict
from agentlens.domain.execution_policy import bounded_diagnosis_execution_policy
from agentlens.domain.job import Job
from agentlens.domain.model_connection import ModelConnection
from agentlens.domain.task import Task
from agentlens.domain.task_checkpoint import (
    CHECKPOINT_SCHEMA_VERSION,
    TaskCheckpoint,
    compute_config_digest,
    compute_input_digest,
    is_deterministic_rule_evaluation,
    validate_checkpoint,
)
from agentlens.domain.trace_source import NativeTraceSource
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.ob.models import (
    Base,
    TaskCheckpointModel,
    TaskModel,
    TraceDeletionActivityModel,
)
from agentlens.infra.ob.tables.dataset_table import DatasetTable
from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.model_connection_table import ModelConnectionTable
from agentlens.infra.ob.tables.task_checkpoint_table import TaskCheckpointTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.master.task_cleanup_loop import TaskCleanupLoop
from agentlens.kernel.worker.runner import Runner
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.service.execution_snapshot import build_execution_snapshot
from agentlens.service.task_stats_store import TaskStatsStore
from agentlens.service.trace_deletion import TraceDeletionGate
from agentlens.utils.uuid_gen import (
    new_dataset_uuid,
    new_diagnoser_uuid,
    new_job_uuid,
    new_task_uuid,
)


@compiles(BigInteger, "sqlite")
def _compile_bigint_sqlite(_type, _compiler, **_kw):
    return "INTEGER"


class _WorkerLost(BaseException):
    """Simulates abrupt worker process loss (SIGKILL/OOM) without terminal mark_failed."""


@pytest.fixture
def db_sf():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    try:
        yield sf, engine
    finally:
        engine.dispose()


def _sample_pattern(index: int) -> str:
    """Deterministic per-sample outcome across 100 samples.

    Includes batches with 0 saved diagnosis records:
    - Batch 2 (11..20): all GOOD (0 saved records when save_badcase_only=True)
    - Batch 4 (31..40): all pre_evaluate GOOD (0 saved records, 0 hydration)
    - Batch 8 (71..80): all GOOD (0 saved records)
    - Batch 3 (21..30): includes applicability skips and BADs
    - Batch 5 (41..50): includes executor FAILED and BADs
    - Batch 7 (61..70): includes BADs both before (62, 65) and after (69) sample 67
    """
    if 11 <= index <= 20 or 71 <= index <= 80:
        return "good"
    if 31 <= index <= 40:
        return "pre_good"
    if index in {23, 27}:
        return "skip"
    if index == 45:
        return "failed"
    if index in {2, 5, 9, 22, 29, 41, 44, 48, 50, 53, 58, 62, 65, 69, 81, 83, 85, 87, 90, 94, 99}:
        return "bad"
    return "good"


def _seed_100_samples(signoz: InMemorySignozClient, count: int = 100) -> list[str]:
    trace_ids = [f"sample-{i:03d}" for i in range(1, count + 1)]
    rows = [
        {
            "trace_id": tid,
            "agent_uuid": "agent-1",
            "name": "Turn",
            "start_time_unix_nano": str(1_753_156_800_000_000_000 + idx * 1_000_000_000),
            "outcome_kind": _sample_pattern(idx),
            "payload_version": "v1",
        }
        for idx, tid in enumerate(trace_ids, start=1)
    ]
    signoz.seed("trace", rows)
    return trace_ids


def _register_deterministic_executor(
    monkeypatch,
    *,
    name: str,
    eval_counts: Counter[str],
    pre_eval_counts: Counter[str] | None = None,
    on_evaluate=None,
) -> None:
    class _DeterministicRuleExecutor(Executor):
        def pre_evaluate_span_fields(self) -> tuple[PreEvaluateSpanFields, ...]:
            return (PreEvaluateSpanFields(name="Turn", fields=("outcome_kind",)),)

        def pre_evaluate(self, data: PreEvaluateInput) -> PreEvaluateDecision:
            if pre_eval_counts is not None:
                pre_eval_counts[data.target_id] += 1
            kind = data.rows[0].get("outcome_kind") if data.rows else None
            if kind == "pre_good":
                return PreEvaluateDecision.final(
                    DiagnosisResult(
                        metrics=[Metric(name="rule_ok", verdict=Verdict.GOOD)],
                        execution=Execution.succeeded(),
                    )
                )
            return PreEvaluateDecision.continue_evaluation()

        def evaluate(self, trace) -> DiagnosisResult:
            eval_counts[trace.trace_id] += 1
            if on_evaluate is not None:
                on_evaluate(trace.trace_id, eval_counts[trace.trace_id])
            kind = trace.spans[0].get("outcome_kind") if trace.spans else "good"
            if kind == "skip":
                raise ApplicabilitySkipped("not_applicable", phase="evaluate")
            if kind == "failed":
                return DiagnosisResult(
                    metrics=[
                        Metric(name="rule_ok", verdict=Verdict.FAILED, reason="deterministic fail")
                    ],
                    execution=Execution.failed("rule_failed", "deterministic fail"),
                )
            verdict = Verdict.BAD if kind == "bad" else Verdict.GOOD
            return DiagnosisResult(
                metrics=[
                    Metric(
                        name="rule_ok",
                        verdict=verdict,
                        reason="matched bad pattern" if verdict == Verdict.BAD else "",
                    )
                ],
                execution=Execution.succeeded(),
            )

    monkeypatch.setitem(ExecutorRegistry._registry, ("rule", name), _DeterministicRuleExecutor)


def _create_frozen_rule_task(
    sf,
    *,
    executor_name: str,
    save_badcase_only: bool = True,
    worker: str = "worker-1/10.0.0.1",
    scheduled_at: datetime | None = None,
    diagnoser_version: str = "v1",
    extra_spec: dict[str, Any] | None = None,
    limit: int = 1000,
) -> tuple[Task, Job, Dataset, Diagnoser]:
    when = scheduled_at or datetime(2026, 12, 1, 12, 0, 0)
    spec = {
        "executor": executor_name,
        "category": "outcome",
        "weight": 1,
        "score_role": "quality",
        "metrics": [{"name": "rule_ok", "desc": "Deterministic rule check"}],
        **(extra_spec or {}),
    }
    diag = Diagnoser(
        uuid=new_diagnoser_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name=f"rule-{new_diagnoser_uuid()}",
        description="",
        type=DiagnoserType.BUILTIN,
        mode=DiagnoserMode.RULE,
        spec=spec,
        version=diagnoser_version,
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    ds = Dataset(
        uuid=new_dataset_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name=f"ds-{new_dataset_uuid()}",
        description="",
        type=DatasetType.SIGNOZ,
        spec={
            "runtime_type": "custom-runtime",
            "query": {
                "table": "trace",
                "where": "`agent_uuid` = 'agent-1'",
                "time_range": "1h",
                "time_offset": "1h",
                "limit": limit,
            },
        },
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    job = Job(
        uuid=new_job_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name=f"job-{new_job_uuid()}",
        description="",
        trigger_type=JobTriggerType.MANUAL,
        schedule_cron=None,
        status=JobStatus.ENABLED,
        dataset_uuid=ds.uuid,
        diagnoser_uuids=[diag.uuid],
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
        spec={"save_badcase_only": save_badcase_only},
    )
    snapshot = build_execution_snapshot(job, ds, [diag])
    task = Task(
        uuid=new_task_uuid(),
        job_uuid=job.uuid,
        status=TaskStatus.DISPATCHED,
        worker=worker,
        scheduled_at=when,
        started_at=None,
        finished_at=None,
        attempt=0,
        msg="",
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
        execution_snapshot=snapshot,
    )
    with sf() as session:
        DiagnoserTable(session).insert(diag)
        DatasetTable(session).insert(ds)
        JobTable(session).insert(job)
        TaskTable(session).insert(task)
    return task, job, ds, diag


def _make_runner(
    sf,
    signoz: InMemorySignozClient,
    antcollector: InMemoryAntcollectorClient,
    *,
    worker: str,
    batch_size: int = 10,
    ttl_sec: int = 3600,
) -> tuple[Runner, Any]:
    session = sf()
    runner = Runner(
        task_table=TaskTable(session),
        job_table=JobTable(session),
        dataset_table=DatasetTable(session),
        diagnoser_table=DiagnoserTable(session),
        model_connection_table=ModelConnectionTable(session),
        trace_store=TraceStore(signoz),
        record_store=DiagnosisRecordStore(signoz, antcollector, table="agentlens_trace"),
        task_stats_store=TaskStatsStore(signoz, antcollector, table="agentlens_trace"),
        self_uuid=worker,
        session_factory=sf,
        checkpoint_batch_size=batch_size,
        checkpoint_ttl_sec=ttl_sec,
    )
    return runner, session


def _normalize_records(antcollector: InMemoryAntcollectorClient) -> list[dict[str, Any]]:
    rows = [
        r
        for r in antcollector.records.get("agentlens_trace", [])
        if r.get("name") == "diagnosis_record"
    ]
    normalized = []
    for row in rows:
        body = json.loads(row["attributes.record.body"])
        normalized.append(
            {
                "target_id": body["target_id"],
                "target_type": body["target_type"],
                "verdict": row["attributes.verdict"],
                "summary": row["attributes.summary"],
                "metrics": body["metrics"],
                "execution": body["execution"],
                "target_created_at": body["target_created_at"],
                "review_status": body["review_status"],
            }
        )
    normalized.sort(key=lambda item: item["target_id"])
    return normalized


def _normalize_stats_for_parity(stats: dict[str, Any], diagnoser_uuid: str) -> dict[str, Any]:
    copied = json.loads(json.dumps(stats))
    copied["diagnosers"] = {"__diag__": copied["diagnosers"][diagnoser_uuid]}
    copied["skip_reasons"] = {"__diag__": copied["skip_reasons"].get(diagnoser_uuid, {})}
    copied["diagnoser_definitions"] = {
        "__diag__": {
            k: v
            for k, v in copied["diagnoser_definitions"][diagnoser_uuid].items()
            if k not in {"uuid", "name", "digest"}
        }
    }
    return copied


def _extract_saved_records_from_msg(msg: str) -> int:
    for token in msg.split():
        if token.startswith("saved_records="):
            return int(token.split("=", 1)[1])
    raise AssertionError(f"saved_records not found in msg: {msg!r}")


def _terminal_task_stats_spans(antcollector: InMemoryAntcollectorClient) -> list[dict[str, Any]]:
    return [
        r for r in antcollector.records.get("agentlens_trace", []) if r.get("name") == "task_stats"
    ]


def test_100_samples_interrupt_after_67_resumes_at_61_with_exact_parity(db_sf, monkeypatch):
    sf, _ = db_sf

    # --- Baseline uninterrupted 100-sample run ---
    baseline_store = defaultdict(list)
    baseline_signoz = InMemorySignozClient(baseline_store)
    baseline_ac = InMemoryAntcollectorClient(baseline_store)
    _seed_100_samples(baseline_signoz, 100)

    baseline_eval_counts: Counter[str] = Counter()
    _register_deterministic_executor(
        monkeypatch, name="det_checkpoint_rule", eval_counts=baseline_eval_counts
    )
    base_task, _, _, base_diag = _create_frozen_rule_task(
        sf, executor_name="det_checkpoint_rule", save_badcase_only=True
    )
    base_runner, base_sess = _make_runner(
        sf, baseline_signoz, baseline_ac, worker="worker-1/10.0.0.1", batch_size=10
    )
    try:
        base_runner._run_sync(base_task.uuid)
    finally:
        base_sess.close()

    with sf() as session:
        base_done = TaskTable(session).get_by_uuid(base_task.uuid)
        assert base_done is not None
        assert base_done.status == TaskStatus.SUCCEEDED
        assert TaskCheckpointTable(session=session).get_by_task_uuid(base_task.uuid) is None

    # --- Interrupted + resumed 100-sample run ---
    resumed_store = defaultdict(list)
    resumed_signoz = InMemorySignozClient(resumed_store)
    resumed_ac = InMemoryAntcollectorClient(resumed_store)
    trace_ids = _seed_100_samples(resumed_signoz, 100)

    worker1_eval_counts: Counter[str] = Counter()
    worker1_pre_counts: Counter[str] = Counter()
    committed_checkpoints: list[tuple[int, int]] = []

    original_commit = TaskCheckpointTable.commit_checkpoint

    def spy_commit(self, checkpoint: TaskCheckpoint) -> bool:
        ok = original_commit(self, checkpoint)
        if ok:
            committed_checkpoints.append((checkpoint.completed_count, checkpoint.saved_records))
        return ok

    monkeypatch.setattr(TaskCheckpointTable, "commit_checkpoint", spy_commit)

    def interrupt_after_67(target_id: str, _count: int) -> None:
        if target_id == "sample-067":
            raise _WorkerLost("simulated worker crash after sample 67")

    _register_deterministic_executor(
        monkeypatch,
        name="det_checkpoint_rule",
        eval_counts=worker1_eval_counts,
        pre_eval_counts=worker1_pre_counts,
        on_evaluate=interrupt_after_67,
    )
    task, job, _, diag = _create_frozen_rule_task(
        sf, executor_name="det_checkpoint_rule", save_badcase_only=True
    )

    runner1, sess1 = _make_runner(
        sf, resumed_signoz, resumed_ac, worker="worker-1/10.0.0.1", batch_size=10
    )
    try:
        with pytest.raises(_WorkerLost):
            runner1._run_sync(task.uuid)
    finally:
        sess1.close()

    # Verify batches 1..6 committed every 10 samples (including 0-record batches 2 and 4!)
    assert [c[0] for c in committed_checkpoints] == [10, 20, 30, 40, 50, 60]
    # Batch 2 (11..20) and Batch 4 (31..40) saved 0 records, yet committed checkpoints 20 and 40!
    assert committed_checkpoints[0][1] == committed_checkpoints[1][1]  # 10 -> 20: +0 records
    assert committed_checkpoints[2][1] == committed_checkpoints[3][1]  # 30 -> 40: +0 records

    with sf() as session:
        mid_task = TaskTable(session).get_by_uuid(task.uuid)
        assert mid_task is not None
        assert mid_task.status == TaskStatus.RUNNING
        assert mid_task.attempt == 1
        cp = TaskCheckpointTable(session=session).get_by_task_uuid(task.uuid)
        assert cp is not None
        assert cp.completed_count == 60
        assert cp.attempt == 1

    # Samples 61..67 were buffered in batch 7 and NEVER emitted before crash!
    mid_records = _normalize_records(resumed_ac)
    assert all(int(r["target_id"].split("-")[1]) <= 60 for r in mid_records)

    # Rescue dead worker-1 -> Task returns to PENDING, preserving checkpoint at 60!
    with sf() as session:
        rescue = RescueLoop(
            task_table=TaskTable(session),
            heartbeat_table=SimpleNamespace(list_alive=lambda _sec: []),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
            max_task_attempts=2,
        )
        rescue._rescue_running_dead_worker()
        rescued_task = TaskTable(session).get_by_uuid(task.uuid)
        assert rescued_task is not None
        assert rescued_task.status == TaskStatus.PENDING
        assert rescued_task.worker is None
        assert rescued_task.attempt == 1
        assert rescued_task.stats is None
        preserved_cp = TaskCheckpointTable(session=session).get_by_task_uuid(task.uuid)
        assert preserved_cp is not None
        assert preserved_cp.completed_count == 60
        assert TaskTable(session).cas_dispatch(task.uuid, worker="worker-2/10.0.0.2")

    # Replacement Worker 2 resumes from sample 61 without repeating samples 1..60!
    worker2_eval_counts: Counter[str] = Counter()
    worker2_pre_counts: Counter[str] = Counter()
    _register_deterministic_executor(
        monkeypatch,
        name="det_checkpoint_rule",
        eval_counts=worker2_eval_counts,
        pre_eval_counts=worker2_pre_counts,
        on_evaluate=None,
    )
    runner2, sess2 = _make_runner(
        sf, resumed_signoz, resumed_ac, worker="worker-2/10.0.0.2", batch_size=10
    )
    try:
        runner2._run_sync(task.uuid)
    finally:
        sess2.close()

    # Check exact execution counts per sample!
    for i, tid in enumerate(trace_ids, start=1):
        if i <= 60:
            # Samples 1..60: NEVER repeated on worker 2!
            assert worker2_pre_counts[tid] == 0, f"{tid} should not pre_evaluate on worker 2"
            assert worker2_eval_counts[tid] == 0, f"{tid} should not evaluate on worker 2"
            assert worker1_pre_counts[tid] == 1
            expected_eval = 0 if 31 <= i <= 40 else 1
            assert worker1_eval_counts[tid] == expected_eval
        elif i <= 67:
            # Samples 61..67: executed on worker 1 before crash, cleanly re-executed on worker 2
            assert worker1_eval_counts[tid] == 1
            assert worker2_eval_counts[tid] == 1
        else:
            # Samples 68..100: executed ONLY on worker 2 (exactly once)
            assert worker1_eval_counts[tid] == 0
            assert worker2_eval_counts[tid] == 1

    # Checkpaces 70, 80 (0-record batch!), 90, 100 all committed
    assert [c[0] for c in committed_checkpoints] == [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
    assert committed_checkpoints[6][1] == committed_checkpoints[7][1]  # 70 -> 80: +0 records

    with sf() as session:
        final_task = TaskTable(session).get_by_uuid(task.uuid)
        assert final_task is not None
        assert final_task.status == TaskStatus.SUCCEEDED
        assert final_task.attempt == 2
        # Checkpoint cleaned up on terminal completion!
        assert TaskCheckpointTable(session=session).get_by_task_uuid(task.uuid) is None

    # --- 100% EXACT OUTPUT PARITY WITH UNINTERRUPTED RUN ---
    baseline_records = _normalize_records(baseline_ac)
    resumed_records = _normalize_records(resumed_ac)
    assert len(resumed_records) == len(baseline_records) == 21
    assert resumed_records == baseline_records

    # Zero duplicate records even via DiagnosisRecordStore query!
    record_store = DiagnosisRecordStore(resumed_signoz, resumed_ac, table="agentlens_trace")
    queried = record_store.query_records(job.uuid, task_uuid=task.uuid)
    assert len(queried) == 21
    assert len({r.uuid for r in queried}) == 21

    # Exact stats parity
    assert _normalize_stats_for_parity(final_task.stats, diag.uuid) == _normalize_stats_for_parity(
        base_done.stats, base_diag.uuid
    )
    assert _extract_saved_records_from_msg(final_task.msg) == _extract_saved_records_from_msg(
        base_done.msg
    )

    # Exact terminal TaskStats snapshot parity
    base_ts = _terminal_task_stats_spans(baseline_ac)
    resumed_ts = _terminal_task_stats_spans(resumed_ac)
    assert len(base_ts) == len(resumed_ts) == 1
    base_body = json.loads(base_ts[0]["attributes.record.body"])
    resumed_body = json.loads(resumed_ts[0]["attributes.record.body"])
    assert _normalize_stats_for_parity(
        resumed_body["stats"], diag.uuid
    ) == _normalize_stats_for_parity(base_body["stats"], base_diag.uuid)
    assert resumed_body.get("check_examples") == base_body.get("check_examples")


def test_custom_rule_circuit_breaker_state_preserved_across_resume(db_sf, monkeypatch):
    """Consecutive failures carry across a checkpoint boundary so circuit breaker parity holds."""
    sf, _ = db_sf
    store = defaultdict(list)
    signoz = InMemorySignozClient(store)
    ac = InMemoryAntcollectorClient(store)
    # 15 samples: samples 7..15 fail -> threshold=5 opens right after sample 11 (in batch 2!).
    # Batch 1 (1..10) ends with 4 consecutive failures (samples 7, 8, 9, 10).
    # Worker 1 crashes on sample 13 -> Worker 2 resumes at sample 11 with consecutive_failures=4,
    # executes sample 11 (5th consecutive failure -> opens circuit), and skips 12..15 via breaker!
    rows = [
        {
            "trace_id": f"cb-{i:03d}",
            "agent_uuid": "agent-1",
            "name": "Turn",
            "start_time_unix_nano": str(1_753_156_800_000_000_000 + i * 1_000_000_000),
            "should_fail": i >= 7,
        }
        for i in range(1, 16)
    ]
    signoz.seed("trace", rows)

    called_1: list[str] = []
    called_2: list[str] = []

    def make_custom_executor(called: list[str], *, crash_on: str | None = None):
        class _FailingCustomRule(Executor):
            def evaluate(self, trace) -> DiagnosisResult:
                called.append(trace.trace_id)
                if crash_on and trace.trace_id == crash_on:
                    raise _WorkerLost("crash in batch 2")
                if trace.spans[0].get("should_fail"):
                    return DiagnosisResult(
                        metrics=[Metric(name="rule_ok", verdict=Verdict.FAILED, reason="timeout")],
                        execution=Execution.failed("timeout", "timeout"),
                    )
                return DiagnosisResult(
                    metrics=[Metric(name="rule_ok", verdict=Verdict.GOOD)],
                    execution=Execution.succeeded(),
                )

        return _FailingCustomRule

    monkeypatch.setitem(
        ExecutorRegistry._registry,
        ("rule", "rule_custom"),
        make_custom_executor(called_1, crash_on="cb-011"),
    )
    diag = Diagnoser(
        uuid=new_diagnoser_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name="custom-cb-rule",
        description="",
        type=DiagnoserType.CUSTOM,
        mode=DiagnoserMode.RULE,
        spec={
            "code": "def evaluate(trace): return True",
            "category": "outcome",
            "weight": 1,
            "score_role": "quality",
            "metrics": [{"name": "rule_ok"}],
        },
        version="v1",
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    ds = Dataset(
        uuid=new_dataset_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name="ds-cb",
        description="",
        type=DatasetType.SIGNOZ,
        spec={
            "runtime_type": "custom-runtime",
            "query": {"table": "trace", "where": "`agent_uuid` = 'agent-1'"},
        },
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    job = Job(
        uuid=new_job_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name="job-cb",
        description="",
        trigger_type=JobTriggerType.MANUAL,
        schedule_cron=None,
        status=JobStatus.ENABLED,
        dataset_uuid=ds.uuid,
        diagnoser_uuids=[diag.uuid],
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
        spec={"save_badcase_only": False},
    )
    snapshot = build_execution_snapshot(job, ds, [diag])
    task = Task(
        uuid=new_task_uuid(),
        job_uuid=job.uuid,
        status=TaskStatus.DISPATCHED,
        worker="worker-1/10.0.0.1",
        scheduled_at=datetime(2026, 12, 1, 12, 0, 0),
        started_at=None,
        finished_at=None,
        attempt=0,
        msg="",
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
        execution_snapshot=snapshot,
    )
    with sf() as session:
        DiagnoserTable(session).insert(diag)
        DatasetTable(session).insert(ds)
        JobTable(session).insert(job)
        TaskTable(session).insert(task)

    runner1, sess1 = _make_runner(sf, signoz, ac, worker="worker-1/10.0.0.1", batch_size=10)
    try:
        with pytest.raises(_WorkerLost):
            runner1._run_sync(task.uuid)
    finally:
        sess1.close()

    with sf() as session:
        cp = TaskCheckpointTable(session=session).get_by_task_uuid(task.uuid)
        assert cp is not None
        assert cp.completed_count == 10
        assert cp.state["consecutive_failures"][diag.uuid] == 4
        RescueLoop(
            task_table=TaskTable(session),
            heartbeat_table=SimpleNamespace(list_alive=lambda _sec: []),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
            max_task_attempts=2,
        )._rescue_running_dead_worker()
        assert TaskTable(session).cas_dispatch(task.uuid, worker="worker-2/10.0.0.2")

    monkeypatch.setitem(
        ExecutorRegistry._registry,
        ("rule", "rule_custom"),
        make_custom_executor(called_2, crash_on=None),
    )
    runner2, sess2 = _make_runner(sf, signoz, ac, worker="worker-2/10.0.0.2", batch_size=10)
    try:
        runner2._run_sync(task.uuid)
    finally:
        sess2.close()

    # Worker 2 resumes at cb-011 with consecutive_failures=4, fails once (hits 5),
    # and circuit-breaks cb-012..cb-015 without invoking evaluate!
    assert called_2 == ["cb-011"]
    with sf() as session:
        done = TaskTable(session).get_by_uuid(task.uuid)
        assert done is not None and done.status == TaskStatus.SUCCEEDED
        assert done.stats["diagnosers"][diag.uuid]["rule_ok"] == {
            "total": 15,
            "good": 6,
            "bad": 0,
            "failed": 9,
            "evaluate": 15,
        }


def test_resume_after_final_batch_committed_before_mark_succeeded(db_sf, monkeypatch):
    sf, _ = db_sf
    store = defaultdict(list)
    signoz = InMemorySignozClient(store)
    ac = InMemoryAntcollectorClient(store)
    _seed_100_samples(signoz, 20)

    eval_counts: Counter[str] = Counter()
    _register_deterministic_executor(monkeypatch, name="det_final_crash", eval_counts=eval_counts)
    task, _, _, _ = _create_frozen_rule_task(sf, executor_name="det_final_crash")

    runner1, sess1 = _make_runner(sf, signoz, ac, worker="worker-1/10.0.0.1", batch_size=10)
    monkeypatch.setattr(
        runner1.tasks,
        "mark_succeeded",
        lambda *_a, **_kw: (_ for _ in ()).throw(_WorkerLost("crash before mark_succeeded")),
    )
    try:
        with pytest.raises(_WorkerLost):
            runner1._run_sync(task.uuid)
    finally:
        sess1.close()

    assert sum(eval_counts.values()) == 20
    with sf() as session:
        cp = TaskCheckpointTable(session=session).get_by_task_uuid(task.uuid)
        assert cp is not None and cp.completed_count == 20
        RescueLoop(
            task_table=TaskTable(session),
            heartbeat_table=SimpleNamespace(list_alive=lambda _sec: []),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
            max_task_attempts=2,
        )._rescue_running_dead_worker()
        assert TaskTable(session).cas_dispatch(task.uuid, worker="worker-2/10.0.0.2")

    eval_counts_2: Counter[str] = Counter()
    _register_deterministic_executor(monkeypatch, name="det_final_crash", eval_counts=eval_counts_2)
    runner2, sess2 = _make_runner(sf, signoz, ac, worker="worker-2/10.0.0.2", batch_size=10)
    try:
        runner2._run_sync(task.uuid)
    finally:
        sess2.close()

    # Zero samples re-executed on worker 2!
    assert sum(eval_counts_2.values()) == 0
    with sf() as session:
        done = TaskTable(session).get_by_uuid(task.uuid)
        assert done is not None and done.status == TaskStatus.SUCCEEDED
        assert TaskCheckpointTable(session=session).get_by_task_uuid(task.uuid) is None


@pytest.mark.parametrize(
    "mutation",
    ["input_order", "input_content", "config_rule_version", "config_save_policy", "expired"],
)
def test_checkpoint_rejected_and_invalidated_on_binding_mismatch_or_expiry(
    db_sf, monkeypatch, mutation: str
):
    sf, _ = db_sf
    store = defaultdict(list)
    signoz = InMemorySignozClient(store)
    ac = InMemoryAntcollectorClient(store)
    _seed_100_samples(signoz, 20)

    eval_counts_1: Counter[str] = Counter()

    def crash_on_15(target_id: str, _count: int) -> None:
        if target_id == "sample-015":
            raise _WorkerLost("crash mid batch 2")

    _register_deterministic_executor(
        monkeypatch,
        name="det_reject_test",
        eval_counts=eval_counts_1,
        on_evaluate=crash_on_15,
    )
    task, _, _, _ = _create_frozen_rule_task(
        sf, executor_name="det_reject_test", save_badcase_only=True
    )

    runner1, sess1 = _make_runner(sf, signoz, ac, worker="worker-1/10.0.0.1", batch_size=10)
    try:
        with pytest.raises(_WorkerLost):
            runner1._run_sync(task.uuid)
    finally:
        sess1.close()

    with sf() as session:
        cp = TaskCheckpointTable(session=session).get_by_task_uuid(task.uuid)
        assert cp is not None and cp.completed_count == 10
        RescueLoop(
            task_table=TaskTable(session),
            heartbeat_table=SimpleNamespace(list_alive=lambda _sec: []),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
            max_task_attempts=2,
        )._rescue_running_dead_worker()

        if mutation == "input_order":
            # Reverse the returned trace order so input order changes!
            original_read = TraceStore.read_trace_targets

            def reversed_targets(self, spec, fields, span_names):
                keys, rows = original_read(self, spec, fields, span_names)
                return list(reversed(keys)), rows

            monkeypatch.setattr(TraceStore, "read_trace_targets", reversed_targets)
        elif mutation == "input_content":
            store["trace"][0]["payload_version"] = "v2-mutated"
        elif mutation == "config_rule_version":
            row = session.query(TaskModel).filter(TaskModel.uuid == task.uuid).one()
            snap = json.loads(json.dumps(row.execution_snapshot))
            snap["diagnosers"][0]["version"] = "v2"
            row.execution_snapshot = snap
            session.commit()
        elif mutation == "config_save_policy":
            row = session.query(TaskModel).filter(TaskModel.uuid == task.uuid).one()
            snap = json.loads(json.dumps(row.execution_snapshot))
            snap["job"]["spec"]["save_badcase_only"] = False
            row.execution_snapshot = snap
            session.commit()
        elif mutation == "expired":
            cp_row = (
                session.query(TaskCheckpointModel)
                .filter(TaskCheckpointModel.task_uuid == task.uuid)
                .one()
            )
            cp_row.expires_at = datetime.now() - timedelta(seconds=10)
            session.commit()

        assert TaskTable(session).cas_dispatch(task.uuid, worker="worker-2/10.0.0.2")

    eval_counts_2: Counter[str] = Counter()
    _register_deterministic_executor(monkeypatch, name="det_reject_test", eval_counts=eval_counts_2)
    runner2, sess2 = _make_runner(sf, signoz, ac, worker="worker-2/10.0.0.2", batch_size=10)
    try:
        runner2._run_sync(task.uuid)
    finally:
        sess2.close()

    # Incompatible/expired checkpoint MUST be rejected -> all 20 samples cleanly re-evaluated!
    assert len(eval_counts_2) == 20
    assert all(count == 1 for count in eval_counts_2.values())
    with sf() as session:
        done = TaskTable(session).get_by_uuid(task.uuid)
        assert done is not None and done.status == TaskStatus.SUCCEEDED
        assert done.stats["source"]["total"] == 20
        assert TaskCheckpointTable(session=session).get_by_task_uuid(task.uuid) is None


def test_validate_checkpoint_rejects_mismatched_task_and_bad_payloads():
    now = datetime(2026, 12, 1, 12, 0, 0)
    valid_state = {
        "stats": {"source": {"total": 20, "invalid": 0, "projection_failed": 0}, "diagnosers": {}},
        "owner_stats": {},
        "check_examples": {},
        "observed_window_ids": [],
        "consecutive_failures": {},
    }
    base = TaskCheckpoint(
        task_uuid="t-1",
        worker="w1",
        attempt=1,
        schema_version=CHECKPOINT_SCHEMA_VERSION,
        input_digest="a" * 64,
        config_digest="b" * 64,
        batch_size=10,
        total_inputs=20,
        completed_count=10,
        saved_records=2,
        state=valid_state,
        expires_at=now + timedelta(hours=1),
    )
    assert validate_checkpoint(
        base,
        task_uuid="t-1",
        input_digest="a" * 64,
        config_digest="b" * 64,
        total_inputs=20,
        now=now,
    ) == (True, None)

    assert validate_checkpoint(
        base,
        task_uuid="t-other",
        input_digest="a" * 64,
        config_digest="b" * 64,
        total_inputs=20,
        now=now,
    ) == (False, "task_uuid_mismatch")

    assert validate_checkpoint(
        TaskCheckpoint(**{**base.__dict__, "schema_version": 99}),
        task_uuid="t-1",
        input_digest="a" * 64,
        config_digest="b" * 64,
        total_inputs=20,
        now=now,
    ) == (False, "unsupported_schema_version")

    assert validate_checkpoint(
        TaskCheckpoint(**{**base.__dict__, "completed_count": 21}),
        task_uuid="t-1",
        input_digest="a" * 64,
        config_digest="b" * 64,
        total_inputs=20,
        now=now,
    ) == (False, "invalid_completed_count")

    assert validate_checkpoint(
        TaskCheckpoint(**{**base.__dict__, "state": {"stats": {}}}),
        task_uuid="t-1",
        input_digest="a" * 64,
        config_digest="b" * 64,
        total_inputs=20,
        now=now,
    ) == (False, "invalid_state_shape")


def test_stale_worker_fencing_blocks_overwrite_and_stale_record_writes(db_sf, monkeypatch):
    sf, _ = db_sf
    store = defaultdict(list)
    signoz = InMemorySignozClient(store)
    ac = InMemoryAntcollectorClient(store)
    _seed_100_samples(signoz, 30)

    # First verify persistence-level fencing directly
    task_direct, _, _, _ = _create_frozen_rule_task(sf, executor_name="test_fixed")
    with sf() as session:
        tasks = TaskTable(session)
        assert tasks.cas_start_running(task_direct.uuid, worker="worker-1/10.0.0.1")
    cp_table = TaskCheckpointTable(session_factory=sf)
    valid_state = {
        "stats": {"source": {"total": 30, "invalid": 0, "projection_failed": 0}, "diagnosers": {}},
        "owner_stats": {},
        "check_examples": {},
        "observed_window_ids": [],
        "consecutive_failures": {},
    }
    cp1 = TaskCheckpoint(
        task_uuid=task_direct.uuid,
        worker="worker-1/10.0.0.1",
        attempt=1,
        schema_version=CHECKPOINT_SCHEMA_VERSION,
        input_digest="a" * 64,
        config_digest="b" * 64,
        batch_size=10,
        total_inputs=30,
        completed_count=10,
        saved_records=1,
        state=valid_state,
        expires_at=datetime.now() + timedelta(hours=1),
    )
    assert cp_table.commit_checkpoint(cp1) is True
    # Non-advancing or regressive write in the same attempt is rejected
    assert cp_table.commit_checkpoint(cp1) is False
    assert (
        cp_table.commit_checkpoint(TaskCheckpoint(**{**cp1.__dict__, "completed_count": 5}))
        is False
    )

    # Rescue and let worker-2 take over at attempt=2 and commit completed_count=20
    with sf() as session:
        RescueLoop(
            task_table=TaskTable(session),
            heartbeat_table=SimpleNamespace(list_alive=lambda _sec: []),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
            max_task_attempts=2,
        )._rescue_running_dead_worker()
        assert TaskTable(session).cas_dispatch(task_direct.uuid, worker="worker-2/10.0.0.2")
        assert TaskTable(session).cas_start_running(task_direct.uuid, worker="worker-2/10.0.0.2")

    cp2 = TaskCheckpoint(
        **{
            **cp1.__dict__,
            "worker": "worker-2/10.0.0.2",
            "attempt": 2,
            "completed_count": 20,
            "saved_records": 2,
        }
    )
    assert cp_table.commit_checkpoint(cp2) is True

    # Stale worker-1 (attempt=1) MUST be rejected from overwriting or invalidating!
    stale_attempt1 = TaskCheckpoint(**{**cp1.__dict__, "completed_count": 30, "saved_records": 99})
    assert cp_table.commit_checkpoint(stale_attempt1) is False
    assert (
        cp_table.invalidate_if_owned(task_direct.uuid, worker="worker-1/10.0.0.1", attempt=1)
        is False
    )
    stored = cp_table.get_by_task_uuid(task_direct.uuid)
    assert stored is not None
    assert stored.worker == "worker-2/10.0.0.2"
    assert stored.attempt == 2
    assert stored.completed_count == 20

    # --- End-to-end Runner stale-worker race test ---
    reached_batch2 = threading.Event()
    release_stale_worker = threading.Event()
    eval_counts: Counter[str] = Counter()

    def pause_worker1_in_batch2(target_id: str, count: int) -> None:
        if target_id == "sample-015" and count == 1:
            reached_batch2.set()
            assert release_stale_worker.wait(timeout=10)

    _register_deterministic_executor(
        monkeypatch,
        name="det_stale_race",
        eval_counts=eval_counts,
        on_evaluate=pause_worker1_in_batch2,
    )
    race_task, _, _, _ = _create_frozen_rule_task(
        sf, executor_name="det_stale_race", save_badcase_only=False
    )

    runner1, sess1 = _make_runner(sf, signoz, ac, worker="worker-1/10.0.0.1", batch_size=10)
    t1 = threading.Thread(target=runner1._run_sync, args=(race_task.uuid,))
    t1.start()
    assert reached_batch2.wait(timeout=10)

    # While worker-1 is paused mid-batch 2 (after committing batch 1 at 10), rescue & run worker-2!
    with sf() as session:
        RescueLoop(
            task_table=TaskTable(session),
            heartbeat_table=SimpleNamespace(list_alive=lambda _sec: []),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
            max_task_attempts=2,
        )._rescue_running_dead_worker()
        assert TaskTable(session).cas_dispatch(race_task.uuid, worker="worker-2/10.0.0.2")

    runner2, sess2 = _make_runner(sf, signoz, ac, worker="worker-2/10.0.0.2", batch_size=10)
    try:
        runner2._run_sync(race_task.uuid)
    finally:
        sess2.close()

    records_after_worker2 = len(_normalize_records(ac))
    assert records_after_worker2 == 30  # All 30 samples saved (save_badcase_only=False)

    # Unblock stale worker-1: it MUST abort before writing stale records or mutating task/checkpoint
    release_stale_worker.set()
    t1.join(timeout=10)
    sess1.close()

    assert len(_normalize_records(ac)) == 30
    with sf() as session:
        final = TaskTable(session).get_by_uuid(race_task.uuid)
        assert final is not None
        assert final.status == TaskStatus.SUCCEEDED
        assert final.worker == "worker-2/10.0.0.2"
        assert final.attempt == 2
        assert TaskCheckpointTable(session=session).get_by_task_uuid(race_task.uuid) is None


@pytest.mark.asyncio
async def test_attempt_limits_terminal_cleanup_and_expiry_sweep(db_sf):
    sf, _ = db_sf
    cp_table = TaskCheckpointTable(session_factory=sf)
    valid_state = {
        "stats": {"source": {"total": 10, "invalid": 0, "projection_failed": 0}, "diagnosers": {}},
        "owner_stats": {},
        "check_examples": {},
        "observed_window_ids": [],
        "consecutive_failures": {},
    }

    def _seed_running_with_cp(attempt: int, worker: str, expires_delta: timedelta) -> str:
        task, _, _, _ = _create_frozen_rule_task(sf, executor_name="test_fixed", worker=worker)
        with sf() as session:
            tasks = TaskTable(session)
            assert tasks.cas_start_running(task.uuid, worker=worker)
            if attempt > 1:
                row = session.query(TaskModel).filter(TaskModel.uuid == task.uuid).one()
                row.attempt = attempt
                session.commit()
        assert cp_table.commit_checkpoint(
            TaskCheckpoint(
                task_uuid=task.uuid,
                worker=worker,
                attempt=attempt,
                schema_version=CHECKPOINT_SCHEMA_VERSION,
                input_digest="a" * 64,
                config_digest="b" * 64,
                batch_size=10,
                total_inputs=100,
                completed_count=10,
                saved_records=0,
                state=valid_state,
                expires_at=datetime.now() + expires_delta,
            )
        )
        return task.uuid

    # 1. Dead worker at attempt limit -> RescueLoop marks FAILED & deletes checkpoint
    u_limit = _seed_running_with_cp(2, "dead-1/1.1.1.1", timedelta(hours=1))
    with sf() as session:
        RescueLoop(
            task_table=TaskTable(session),
            heartbeat_table=SimpleNamespace(list_alive=lambda _sec: []),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
            max_task_attempts=2,
        )._rescue_running_dead_worker()
        failed_task = TaskTable(session).get_by_uuid(u_limit)
        assert failed_task is not None and failed_task.status == TaskStatus.FAILED
        assert cp_table.get_by_task_uuid(u_limit) is None

    # 2. Worker startup reset_orphaned_by_worker preserves < limit, deletes >= limit
    u_keep = _seed_running_with_cp(1, "restart-w/2.2.2.2", timedelta(hours=1))
    u_drop = _seed_running_with_cp(2, "restart-w/2.2.2.2", timedelta(hours=1))
    with sf() as session:
        assert TaskTable(session).reset_orphaned_by_worker(
            "restart-w/2.2.2.2", max_task_attempts=2
        ) == (1, 1)
        assert TaskTable(session).get_by_uuid(u_keep).status == TaskStatus.PENDING
        assert cp_table.get_by_task_uuid(u_keep) is not None
        assert TaskTable(session).get_by_uuid(u_drop).status == TaskStatus.FAILED
        assert cp_table.get_by_task_uuid(u_drop) is None

    # 3. Cancel & mark_failed clean up checkpoint immediately
    with sf() as session:
        assert TaskTable(session).cas_cancel(u_keep) is True
        assert cp_table.get_by_task_uuid(u_keep) is None

    u_fail = _seed_running_with_cp(1, "fail-w/3.3.3.3", timedelta(hours=1))
    with sf() as session:
        assert TaskTable(session).mark_failed(u_fail, worker="fail-w/3.3.3.3", attempt=1) is True
        assert cp_table.get_by_task_uuid(u_fail) is None

    # 4. TaskCleanupLoop sweeps expired checkpoints while preserving active non-expired ones
    u_expired = _seed_running_with_cp(1, "exp-w/4.4.4.4", timedelta(seconds=-60))
    u_active = _seed_running_with_cp(1, "act-w/5.5.5.5", timedelta(hours=1))
    with sf() as session:
        cleanup = TaskCleanupLoop(
            task_table=TaskTable(session),
            checkpoint_table=TaskCheckpointTable(session=session),
            retention_days=30,
            interval_sec=600,
            batch_size=100,
        )
        await cleanup.tick()
    assert cp_table.get_by_task_uuid(u_expired) is None
    assert cp_table.get_by_task_uuid(u_active) is not None


def test_non_deterministic_llm_task_does_not_create_checkpoints(db_sf, monkeypatch):
    sf, _ = db_sf
    store = defaultdict(list)
    signoz = InMemorySignozClient(store)
    ac = InMemoryAntcollectorClient(store)
    _seed_100_samples(signoz, 15)

    class _FakeLlmExecutor(Executor):
        def evaluate(self, trace) -> DiagnosisResult:
            return DiagnosisResult(
                metrics=[Metric(name="llm_score", verdict=Verdict.GOOD)],
                execution=Execution.succeeded(),
            )

    monkeypatch.setitem(ExecutorRegistry._registry, ("llm", "fake_llm_check"), _FakeLlmExecutor)

    conn = ModelConnection(
        uuid="mc-1",
        space_uuid="space-1",
        name="conn-1",
        endpoint="https://model.example/v1",
        model_name="m1",
        api_key="secret-key",
        status=ModelConnectionStatus.AVAILABLE,
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    diag = Diagnoser(
        uuid=new_diagnoser_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name="llm-check",
        description="",
        type=DiagnoserType.BUILTIN,
        mode=DiagnoserMode.LLM,
        spec={
            "executor": "fake_llm_check",
            "model_connection_uuid": conn.uuid,
            "prompt": "Check {{trace_id}}",
            "metrics": [{"name": "llm_score"}],
        },
        version="v1",
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    ds = Dataset(
        uuid=new_dataset_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name="ds-llm",
        description="",
        type=DatasetType.SIGNOZ,
        spec={
            "runtime_type": "custom-runtime",
            "query": {"table": "trace", "where": "`agent_uuid` = 'agent-1'"},
        },
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    job = Job(
        uuid=new_job_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name="job-llm",
        description="",
        trigger_type=JobTriggerType.MANUAL,
        schedule_cron=None,
        status=JobStatus.ENABLED,
        dataset_uuid=ds.uuid,
        diagnoser_uuids=[diag.uuid],
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
        spec={"save_badcase_only": False},
    )
    task = Task(
        uuid=new_task_uuid(),
        job_uuid=job.uuid,
        status=TaskStatus.DISPATCHED,
        worker="worker-1/10.0.0.1",
        scheduled_at=datetime(2026, 12, 1, 12, 0, 0),
        started_at=None,
        finished_at=None,
        attempt=0,
        msg="",
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    with sf() as session:
        ModelConnectionTable(session).insert(conn)
        DiagnoserTable(session).insert(diag)
        DatasetTable(session).insert(ds)
        JobTable(session).insert(job)
        TaskTable(session).insert(task)

    assert is_deterministic_rule_evaluation([diag]) is False

    commit_calls = []
    monkeypatch.setattr(
        TaskCheckpointTable,
        "commit_checkpoint",
        lambda self, cp: commit_calls.append(cp) or True,
    )
    runner, sess = _make_runner(sf, signoz, ac, worker="worker-1/10.0.0.1", batch_size=10)
    try:
        runner._run_sync(task.uuid)
    finally:
        sess.close()

    assert commit_calls == []
    with sf() as session:
        done = TaskTable(session).get_by_uuid(task.uuid)
        assert done is not None and done.status == TaskStatus.SUCCEEDED
        assert done.stats["diagnosers"][diag.uuid]["llm_score"]["good"] == 15


def test_digest_determinism_and_sensitivity():
    d1 = compute_input_digest(
        target_ids=["t1", "t2"],
        window=("2026-12-01 10:00:00", "2026-12-01 11:00:00"),
        phase1_rows_by_target={"t1": [{"a": 1, "b": 2}], "t2": [{"b": 3, "a": 4}]},
    )
    d2 = compute_input_digest(
        target_ids=["t1", "t2"],
        window=("2026-12-01 10:00:00", "2026-12-01 11:00:00"),
        phase1_rows_by_target={"t1": [{"b": 2, "a": 1}], "t2": [{"a": 4, "b": 3}]},
    )
    d_reordered = compute_input_digest(
        target_ids=["t2", "t1"],
        window=("2026-12-01 10:00:00", "2026-12-01 11:00:00"),
        phase1_rows_by_target={"t1": [{"a": 1, "b": 2}], "t2": [{"b": 3, "a": 4}]},
    )
    assert d1 == d2
    assert d1 != d_reordered

    cfg1 = compute_config_digest(
        execution_snapshot={"schema_version": 1, "diagnosers": [{"uuid": "d1", "version": "v1"}]},
        job=None,
        dataset=None,
        diagnosers=[],
    )
    cfg2 = compute_config_digest(
        execution_snapshot={"diagnosers": [{"version": "v1", "uuid": "d1"}], "schema_version": 1},
        job=None,
        dataset=None,
        diagnosers=[],
    )
    cfg_changed = compute_config_digest(
        execution_snapshot={"schema_version": 1, "diagnosers": [{"uuid": "d1", "version": "v2"}]},
        job=None,
        dataset=None,
        diagnosers=[],
    )
    assert cfg1 == cfg2
    assert cfg1 != cfg_changed


def test_migration_015_upgrade_and_downgrade():
    engine = create_engine("sqlite:///:memory:", future=True)
    path = (
        Path(__file__).resolve().parents[4] / "obschema/migrations/versions/015_task_checkpoint.py"
    )
    spec = importlib.util.spec_from_file_location("migration015", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    with engine.begin() as conn:
        migration.op = Operations(MigrationContext.configure(conn))
        migration.upgrade()
        assert "agentlens_task_checkpoint" in set(inspect(conn).get_table_names())
        indexes = {idx["name"] for idx in inspect(conn).get_indexes("agentlens_task_checkpoint")}
        assert "idx_task_checkpoint_expires_at" in indexes
        migration.downgrade()
        assert "agentlens_task_checkpoint" not in set(inspect(conn).get_table_names())
    engine.dispose()


def test_flush_records_runs_before_checkpoint_commit_and_failure_blocks_commit(db_sf, monkeypatch):
    """B1: Flush non-empty batches before commit, skip 0-record flush, block commit on error."""
    sf, _ = db_sf
    store = defaultdict(list)
    signoz = InMemorySignozClient(store)
    # 30 samples across 3 batches of 10:
    # Batch 1 (1..10): 3 BADs (non-empty) -> write -> force_flush -> commit_checkpoint
    # Batch 2 (11..20): 0 BADs (0-record batch) -> NO force_flush -> commit_checkpoint
    # Batch 3 (21..30): 2 BADs (non-empty) -> write -> force_flush returns False -> NO commit!
    _seed_100_samples(signoz, 30)

    events: list[str] = []
    flush_calls = 0

    class _BufferedAntcollector(InMemoryAntcollectorClient):
        def __init__(self, shared_store):
            super().__init__(shared_store)
            self._pending: list[tuple[str, str, dict, dict, Any, Any]] = []
            self.fail_on_flush_num: int | None = None

        def write_span(
            self,
            table,
            name,
            attributes,
            body,
            *,
            start_time=None,
            end_time=None,
        ):
            if name == "diagnosis_record":
                events.append("write")
                self._pending.append((table, name, attributes, body, start_time, end_time))
            else:
                super().write_span(
                    table, name, attributes, body, start_time=start_time, end_time=end_time
                )

        def force_flush(self, timeout_millis: int = 30_000) -> bool:
            nonlocal flush_calls
            flush_calls += 1
            events.append(f"force_flush:{flush_calls}")
            if self.fail_on_flush_num == flush_calls:
                self._pending.clear()
                return False
            for args in self._pending:
                super().write_span(
                    args[0], args[1], args[2], args[3], start_time=args[4], end_time=args[5]
                )
            self._pending.clear()
            return True

    buffered_ac = _BufferedAntcollector(store)
    buffered_ac.fail_on_flush_num = 2  # Fail flush on batch 3 (2nd non-empty batch)

    original_commit = TaskCheckpointTable.commit_checkpoint

    def spy_commit(self, cp: TaskCheckpoint) -> bool:
        events.append(f"commit:{cp.completed_count}")
        return original_commit(self, cp)

    monkeypatch.setattr(TaskCheckpointTable, "commit_checkpoint", spy_commit)

    eval_counts_1: Counter[str] = Counter()
    _register_deterministic_executor(monkeypatch, name="det_flush_rule", eval_counts=eval_counts_1)
    task, _, _, _ = _create_frozen_rule_task(
        sf, executor_name="det_flush_rule", save_badcase_only=True
    )

    # Intercept mark_failed to simulate worker loss after flush error so we can
    # inspect the exact checkpoint state before terminal cleanup.
    runner1, sess1 = _make_runner(
        sf, signoz, buffered_ac, worker="worker-1/10.0.0.1", batch_size=10
    )
    failed_msgs: list[str] = []
    orig_mark_failed = runner1.tasks.mark_failed

    def intercept_mark_failed(*args, **kwargs):
        failed_msgs.append(kwargs.get("msg_append", ""))
        # Verify checkpoint NEVER advanced to 30 before mark_failed runs!
        with sf() as check_sess:
            cp = TaskCheckpointTable(session=check_sess).get_by_task_uuid(task.uuid)
            assert cp is not None
            assert cp.completed_count == 20
        # Simulate worker loss rather than terminal fail so replacement can resume batch 3!
        return False

    monkeypatch.setattr(runner1.tasks, "mark_failed", intercept_mark_failed)
    try:
        runner1._run_sync(task.uuid)
    finally:
        sess1.close()

    assert len(failed_msgs) == 1
    assert "ExternalUnavailable" in failed_msgs[0]
    # Exact event ordering:
    # Batch 1: 3 writes -> force_flush:1 -> commit:10
    # Batch 2 (0 records): NO force_flush -> commit:20
    # Batch 3: 2 writes -> force_flush:2 (failed!) -> NO commit:30!
    assert events == [
        "write",
        "write",
        "write",
        "force_flush:1",
        "commit:10",
        "commit:20",
        "write",
        "write",
        "force_flush:2",
    ]
    assert orig_mark_failed is not None

    # Rescue & run replacement worker with healthy flush -> re-runs batch 3 with zero lost records!
    with sf() as session:
        RescueLoop(
            task_table=TaskTable(session),
            heartbeat_table=SimpleNamespace(list_alive=lambda _sec: []),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
            max_task_attempts=2,
        )._rescue_running_dead_worker()
        assert TaskTable(session).cas_dispatch(task.uuid, worker="worker-2/10.0.0.2")

    buffered_ac.fail_on_flush_num = None
    eval_counts_2: Counter[str] = Counter()
    _register_deterministic_executor(monkeypatch, name="det_flush_rule", eval_counts=eval_counts_2)
    runner2, sess2 = _make_runner(
        sf, signoz, buffered_ac, worker="worker-2/10.0.0.2", batch_size=10
    )
    try:
        runner2._run_sync(task.uuid)
    finally:
        sess2.close()

    # Samples 1..20 were NOT repeated; batch 3 (samples 21..30) ran and flushed cleanly!
    assert all(eval_counts_2[f"sample-{i:03d}"] == 0 for i in range(1, 21))
    assert all(eval_counts_2[f"sample-{i:03d}"] == 1 for i in range(21, 31))
    assert len(_normalize_records(buffered_ac)) == 5  # 3 from batch 1 + 2 from batch 3
    # Batch 3 flushes before commit:30, then terminal TaskStats flushes once on task completion.
    assert events[-5:] == ["write", "write", "force_flush:3", "commit:30", "force_flush:4"]
    with sf() as session:
        done = TaskTable(session).get_by_uuid(task.uuid)
        assert done is not None and done.status == TaskStatus.SUCCEEDED
        assert TaskCheckpointTable(session=session).get_by_task_uuid(task.uuid) is None


def test_explicit_bounded_quick_run_bypasses_checkpointing(db_sf, monkeypatch):
    """M1: Explicit trace_selection / execution_policy tasks skip checkpointing."""
    sf, _ = db_sf
    store = defaultdict(list)
    signoz = InMemorySignozClient(store)
    ac = InMemoryAntcollectorClient(store)
    selected_ids = [
        "trace-explicit-01",
        "trace-explicit-02",
        "trace-explicit-03",
        "trace-explicit-04",
    ]
    signoz.seed(
        "trace",
        [
            {
                "trace_id": tid,
                "space_id": "space-1",
                "agent_product": "prod-1",
                "username": "u1",
                "name": "Turn",
                "period": f"2026-12-01 10:00:0{idx}",
                "outcome_kind": "bad",
            }
            for idx, tid in enumerate(selected_ids, start=1)
        ],
    )

    eval_counts: Counter[str] = Counter()
    _register_deterministic_executor(monkeypatch, name="det_quick_rule", eval_counts=eval_counts)
    diag = Diagnoser(
        uuid=new_diagnoser_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name="quick-rule",
        description="",
        type=DiagnoserType.BUILTIN,
        mode=DiagnoserMode.RULE,
        spec={
            "executor": "det_quick_rule",
            "category": "outcome",
            "weight": 1,
            "score_role": "quality",
            "metrics": [{"name": "rule_ok"}],
        },
        version="v1",
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    policy = bounded_diagnosis_execution_policy(selected_ids)
    ds = Dataset(
        uuid=new_dataset_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name="ds-quick",
        description="",
        type=DatasetType.SIGNOZ,
        spec={
            "runtime_type": "custom-runtime",
            "scope_type": "personal",
            "space_column": "space_id",
            "space_filter": "space-1",
            "username_column": "username",
            "username": "u1",
            "agent_product_column": "agent_product",
            "agent_product_filter": "prod-1",
            "trace_selection": {"mode": "explicit", "trace_ids": selected_ids},
            "query": {"table": "trace"},
        },
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    job = Job(
        uuid=new_job_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name="job-quick",
        description="",
        trigger_type=JobTriggerType.MANUAL,
        schedule_cron=None,
        status=JobStatus.ENABLED,
        dataset_uuid=ds.uuid,
        diagnoser_uuids=[diag.uuid],
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
        spec={"save_badcase_only": False},
    )
    snapshot = build_execution_snapshot(job, ds, [diag], execution_policy=policy)
    task = Task(
        uuid=new_task_uuid(),
        job_uuid=job.uuid,
        status=TaskStatus.DISPATCHED,
        worker="worker-1/10.0.0.1",
        scheduled_at=datetime(2026, 12, 1, 12, 0, 0),
        started_at=None,
        finished_at=None,
        attempt=0,
        msg="",
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
        execution_snapshot=snapshot,
    )
    with sf() as session:
        DiagnoserTable(session).insert(diag)
        DatasetTable(session).insert(ds)
        JobTable(session).insert(job)
        TaskTable(session).insert(task)

    assert is_deterministic_rule_evaluation([diag], dataset_spec=ds.spec) is False
    assert is_deterministic_rule_evaluation([diag], execution_policy=policy) is False

    commit_calls = []
    monkeypatch.setattr(
        TaskCheckpointTable, "commit_checkpoint", lambda self, cp: commit_calls.append(cp) or True
    )
    runner, sess = _make_runner(sf, signoz, ac, worker="worker-1/10.0.0.1", batch_size=2)
    try:
        runner._run_sync(task.uuid)
    finally:
        sess.close()

    assert commit_calls == []
    assert sum(eval_counts.values()) == 4
    with sf() as session:
        done = TaskTable(session).get_by_uuid(task.uuid)
        assert done is not None and done.status == TaskStatus.SUCCEEDED


def test_trace_deletion_withdraw_deletes_checkpoints_and_revoked_writer_cannot_commit(db_sf):
    """M2: TraceDeletionGate.withdraw deletes checkpoints and revoked writers are rejected."""
    sf, _ = db_sf
    gate = TraceDeletionGate(sf)
    cp_table = TaskCheckpointTable(session_factory=sf)
    source = NativeTraceSource("org", "space-1", "agent-1", "a" * 32, "src-1")

    task, job, _, _ = _create_frozen_rule_task(sf, executor_name="test_fixed")
    with sf() as session:
        assert TaskTable(session).cas_start_running(task.uuid, worker="worker-1/10.0.0.1")

    valid_state = {
        "stats": {"source": {"total": 20, "invalid": 0, "projection_failed": 0}, "diagnosers": {}},
        "owner_stats": {},
        "check_examples": {},
        "observed_window_ids": [],
        "consecutive_failures": {},
    }
    cp = TaskCheckpoint(
        task_uuid=task.uuid,
        worker="worker-1/10.0.0.1",
        attempt=1,
        schema_version=CHECKPOINT_SCHEMA_VERSION,
        input_digest="a" * 64,
        config_digest="b" * 64,
        batch_size=10,
        total_inputs=20,
        completed_count=10,
        saved_records=0,
        state=valid_state,
        expires_at=datetime.now() + timedelta(hours=1),
    )

    # 1. Revoked trace writer cannot commit or invalidate a checkpoint
    with gate.writer("space-1", "agent-1"):
        assert cp_table.commit_checkpoint(cp) is True
        with sf.begin() as session:
            session.execute(
                update(TraceDeletionActivityModel).values(
                    lease_until=datetime.now() - timedelta(days=1)
                )
            )
        assert gate.prepare("del-cmd-1", [source], revoke_stale=True) is True
        with pytest.raises(Conflict, match="source_writer_revoked"):
            cp_table.commit_checkpoint(TaskCheckpoint(**{**cp.__dict__, "completed_count": 20}))
        with pytest.raises(Conflict, match="source_writer_revoked"):
            cp_table.invalidate_if_owned(task.uuid, worker="worker-1/10.0.0.1", attempt=1)

    # 2. TraceDeletionGate.withdraw deletes the Task's checkpoint in the same transaction
    assert cp_table.get_by_task_uuid(task.uuid) is not None
    gate.capture("del-cmd-1", [source], {task.uuid})
    assert gate.withdraw("del-cmd-1", [source]) is True
    assert cp_table.get_by_task_uuid(task.uuid) is None
    with sf() as session:
        retired = TaskTable(session).get_by_uuid(task.uuid)
        assert retired is not None
        assert retired.execution_snapshot.get("source_data_deleted") is True


def test_stale_worker_aborts_immediately_when_loaded_checkpoint_attempt_is_newer(
    db_sf, monkeypatch
):
    """m2: Stale worker seeing existing_checkpoint.attempt >= task.attempt aborts before batch 1."""
    sf, _ = db_sf
    store = defaultdict(list)
    signoz = InMemorySignozClient(store)
    ac = InMemoryAntcollectorClient(store)
    _seed_100_samples(signoz, 20)

    eval_counts: Counter[str] = Counter()
    _register_deterministic_executor(monkeypatch, name="det_stale_startup", eval_counts=eval_counts)
    task, _, _, _ = _create_frozen_rule_task(sf, executor_name="det_stale_startup")

    # Simulate task already advanced to attempt=2 with a committed attempt-2 checkpoint,
    # while a stale worker with attempt=1 enters _run_signoz.
    with sf() as session:
        assert TaskTable(session).cas_start_running(task.uuid, worker="worker-1/10.0.0.1")
        row = session.query(TaskModel).filter(TaskModel.uuid == task.uuid).one()
        row.worker = "worker-2/10.0.0.2"
        row.attempt = 2
        session.commit()

    cp_table = TaskCheckpointTable(session_factory=sf)
    valid_state = {
        "stats": {"source": {"total": 20, "invalid": 0, "projection_failed": 0}, "diagnosers": {}},
        "owner_stats": {},
        "check_examples": {},
        "observed_window_ids": [],
        "consecutive_failures": {},
    }
    newer_cp = TaskCheckpoint(
        task_uuid=task.uuid,
        worker="worker-2/10.0.0.2",
        attempt=2,
        schema_version=CHECKPOINT_SCHEMA_VERSION,
        input_digest="a" * 64,
        config_digest="b" * 64,
        batch_size=10,
        total_inputs=20,
        completed_count=10,
        saved_records=1,
        state=valid_state,
        expires_at=datetime.now() + timedelta(hours=1),
    )
    assert cp_table.commit_checkpoint(newer_cp) is True

    runner_stale, sess_stale = _make_runner(
        sf, signoz, ac, worker="worker-1/10.0.0.1", batch_size=10
    )
    # Simulate stale worker-1 that had already acquired attempt=1 before worker-2 took over
    stale_task_view = Task(**{**task.__dict__, "status": TaskStatus.RUNNING, "attempt": 1})
    monkeypatch.setattr(runner_stale.tasks, "cas_start_running", lambda *_a, **_kw: True)
    monkeypatch.setattr(runner_stale.tasks, "get_by_uuid", lambda _u: stale_task_view)
    try:
        runner_stale._run_sync(task.uuid)
    finally:
        sess_stale.close()

    # Zero samples evaluated, zero records written, attempt-2 checkpoint completely untouched!
    assert sum(eval_counts.values()) == 0
    assert _normalize_records(ac) == []
    stored = cp_table.get_by_task_uuid(task.uuid)
    assert stored is not None
    assert stored.attempt == 2
    assert stored.worker == "worker-2/10.0.0.2"
    assert stored.completed_count == 10
