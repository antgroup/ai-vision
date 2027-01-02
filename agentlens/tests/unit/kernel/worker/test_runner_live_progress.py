"""Integration-style offline tests for live evaluation progress, bottleneck isolation,
attempt fencing, rate-limited persistence, and quality-scoring isolation.
"""

from __future__ import annotations

import time
from collections import defaultdict
from datetime import datetime, timedelta

import pytest
from sqlalchemy import BigInteger, create_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker

from agentlens.diagnoser.base import Executor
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
from agentlens.domain.job import Job
from agentlens.domain.model_connection import ModelConnection
from agentlens.domain.task import Task
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.ob.models import Base, TaskModel
from agentlens.infra.ob.tables.dataset_table import DatasetTable
from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
from agentlens.infra.ob.tables.heartbeat_table import HeartbeatTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.model_connection_table import ModelConnectionTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker.runner import Runner
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.service.diagnosis_stats_service import DiagnosisStatsService
from agentlens.service.execution_snapshot import snapshot_from_tables
from agentlens.service.task_stats_store import TaskStatsStore
from agentlens.utils.uuid_gen import (
    new_dataset_uuid,
    new_diagnoser_uuid,
    new_job_uuid,
    new_task_uuid,
)
from agentlens.web.routes.task import _out


class _ConfigurableRuleExecutor(Executor):
    def __init__(self, spec: dict, *, delay_sec: float = 0.0) -> None:
        super().__init__(spec)
        self._delay_sec = delay_sec

    def evaluate(self, trace) -> DiagnosisResult:
        if self._delay_sec > 0:
            time.sleep(self._delay_sec)
        metric_name = str(self.spec["metrics"][0]["name"])
        return DiagnosisResult(
            metrics=[Metric(name=metric_name, verdict=Verdict.GOOD)],
            execution=Execution.succeeded(),
        )


class _ConfigurableLlmExecutor(Executor):
    def __init__(self, spec: dict, *, delay_sec: float = 0.0) -> None:
        super().__init__(spec)
        self._delay_sec = delay_sec

    def evaluate(self, trace) -> DiagnosisResult:
        if self._delay_sec > 0:
            time.sleep(self._delay_sec)
        metric_name = str(self.spec["metrics"][0]["name"])
        return DiagnosisResult(
            metrics=[Metric(name=metric_name, verdict=Verdict.GOOD)],
            execution=Execution.succeeded(),
        )


@compiles(BigInteger, "sqlite")
def _sqlite_bigint_pk(_type, _compiler, **_kw):
    return "INTEGER"


@pytest.fixture
def sqlite_sf():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield sf
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture
def register_timed_executors(monkeypatch):
    delays_by_metric: dict[str, float] = {}

    def _create(mode: str, name: str, spec: dict):
        metric_name = str((spec.get("metrics") or [{}])[0].get("name", ""))
        delay_sec = delays_by_metric.get(metric_name, 0.0)
        if name == "timed_rule_674":
            return _ConfigurableRuleExecutor(spec, delay_sec=delay_sec)
        if name == "timed_llm_674":
            return _ConfigurableLlmExecutor(spec, delay_sec=delay_sec)
        raise AssertionError(f"unexpected executor {mode}/{name}")

    monkeypatch.setattr(ExecutorRegistry, "create", staticmethod(_create))
    monkeypatch.setattr(
        "agentlens.kernel.worker.runner.resolve_executor_name",
        lambda _type, mode, spec: spec["executor"],
    )
    return delays_by_metric


def _seed_identical_workload(
    sf,
    *,
    suffix: str = "run",
    trace_count: int = 4,
    rule_delay_sec: float = 0.002,
    fast_llm_delay_sec: float = 0.005,
    slow_llm_delay_sec: float = 0.005,
):
    store = defaultdict(list)
    signoz = InMemorySignozClient(store)
    antcollector = InMemoryAntcollectorClient(store)
    now = datetime(2026, 9, 1, 12, 0, 0)

    with sf() as session:
        mc_fast = ModelConnection(
            uuid=f"mc-fast-{suffix}",
            space_uuid="space-1",
            name=f"fast-conn-{suffix}",
            endpoint="https://judge.invalid/v1",
            model_name="fast-judge-v1",
            api_key="secret-should-never-leak",
            status=ModelConnectionStatus.AVAILABLE,
            gmt_create=now,
            gmt_modified=now,
            creator=None,
            modifier=None,
        )
        mc_slow = ModelConnection(
            uuid=f"mc-slow-{suffix}",
            space_uuid="space-1",
            name=f"slow-conn-{suffix}",
            endpoint="https://judge.invalid/v1",
            model_name="deep-reasoner-70b",
            api_key="secret-should-never-leak",
            status=ModelConnectionStatus.AVAILABLE,
            gmt_create=now,
            gmt_modified=now,
            creator=None,
            modifier=None,
        )
        connections = ModelConnectionTable(session)
        connections.insert(mc_fast)
        connections.insert(mc_slow)

        d_rule = Diagnoser(
            uuid=new_diagnoser_uuid(),
            space_uuid="space-1",
            agent_uuid="agent-1",
            name=f"Fast Rule Check ({suffix})",
            description="",
            type=DiagnoserType.CUSTOM,
            mode=DiagnoserMode.RULE,
            spec={
                "executor": "timed_rule_674",
                "delay_sec": rule_delay_sec,
                "category": "process",
                "weight": 1,
                "metrics": [{"name": "rule_ok", "desc": "Rule OK"}],
            },
            version="v1",
            gmt_create=now,
            gmt_modified=now,
            creator=None,
            modifier=None,
        )
        d_llm_fast = Diagnoser(
            uuid=new_diagnoser_uuid(),
            space_uuid="space-1",
            agent_uuid="agent-1",
            name=f"Fast LLM Judge ({suffix})",
            description="",
            type=DiagnoserType.CUSTOM,
            mode=DiagnoserMode.LLM,
            spec={
                "executor": "timed_llm_674",
                "delay_sec": fast_llm_delay_sec,
                "category": "outcome",
                "weight": 1,
                "model_connection_uuid": mc_fast.uuid,
                "metrics": [{"name": "fast_quality", "desc": "Fast quality"}],
            },
            version="v1",
            gmt_create=now,
            gmt_modified=now,
            creator=None,
            modifier=None,
        )
        d_llm_slow = Diagnoser(
            uuid=new_diagnoser_uuid(),
            space_uuid="space-1",
            agent_uuid="agent-1",
            name="Deep Reasoning Judge",
            description="",
            type=DiagnoserType.CUSTOM,
            mode=DiagnoserMode.LLM,
            spec={
                "executor": "timed_llm_674",
                "delay_sec": slow_llm_delay_sec,
                "category": "outcome",
                "weight": 2,
                "model_connection_uuid": mc_slow.uuid,
                "metrics": [{"name": "deep_quality", "desc": "Deep quality"}],
            },
            version="v1",
            gmt_create=now,
            gmt_modified=now,
            creator=None,
            modifier=None,
        )
        if suffix != "b":
            d_llm_slow.name = f"Deep Reasoning Judge ({suffix})"
        for d in (d_rule, d_llm_fast, d_llm_slow):
            DiagnoserTable(session).insert(d)

        ds = Dataset(
            uuid=new_dataset_uuid(),
            space_uuid="space-1",
            agent_uuid="agent-1",
            name=f"identical-dataset-{suffix}",
            description="",
            type=DatasetType.SIGNOZ,
            spec={
                "runtime_type": "custom-runtime",
                "query": {
                    "table": "trace",
                    "where": "`agent_uuid` = 'agent-1'",
                    "group_batch_size": 2,
                },
            },
            gmt_create=now,
            gmt_modified=now,
            creator=None,
            modifier=None,
        )
        DatasetTable(session).insert(ds)

        job = Job(
            uuid=new_job_uuid(),
            space_uuid="space-1",
            agent_uuid="agent-1",
            name=f"identical-eval-job-{suffix}",
            description="",
            trigger_type=JobTriggerType.MANUAL,
            schedule_cron=None,
            status=JobStatus.ENABLED,
            dataset_uuid=ds.uuid,
            diagnoser_uuids=[d_rule.uuid, d_llm_fast.uuid, d_llm_slow.uuid],
            spec={"save_badcase_only": False},
            gmt_create=now,
            gmt_modified=now,
            creator=None,
            modifier=None,
        )
        JobTable(session).insert(job)

        signoz.seed(
            "trace",
            [
                {
                    "trace_id": f"trace-{idx:03d}",
                    "agent_uuid": "agent-1",
                    "steps": ["plan", "answer"],
                }
                for idx in range(trace_count)
            ],
        )

        snapshot = snapshot_from_tables(
            job,
            DatasetTable(session),
            DiagnoserTable(session),
            connections,
        )
        task = Task(
            uuid=new_task_uuid(),
            job_uuid=job.uuid,
            status=TaskStatus.DISPATCHED,
            worker="worker-a/10.0.0.1",
            scheduled_at=now,
            started_at=None,
            finished_at=None,
            attempt=0,
            msg="",
            execution_snapshot=snapshot,
            gmt_create=now,
            gmt_modified=now,
            creator=None,
            modifier=None,
        )
        TaskTable(session).insert(task)

    return {
        "store": store,
        "signoz": signoz,
        "antcollector": antcollector,
        "task": task,
        "job": job,
        "diagnosers": {
            "rule": d_rule,
            "fast_llm": d_llm_fast,
            "slow_llm": d_llm_slow,
        },
    }


def _make_slow_trace_store(signoz: InMemorySignozClient, hydrate_delay_sec: float) -> TraceStore:
    store = TraceStore(signoz)
    original_hydrate = store.read_trace_spans_batch_range

    def delayed_hydrate(*args, **kwargs):
        if hydrate_delay_sec > 0:
            time.sleep(hydrate_delay_sec)
        return original_hydrate(*args, **kwargs)

    store.read_trace_spans_batch_range = delayed_hydrate  # type: ignore[method-assign]
    return store


def test_identical_inputs_pinpoint_slow_trace_retrieval_vs_slow_llm_judge(
    sqlite_sf,
    register_timed_executors,
):
    # Scenario A: identical 4 traces x 3 evaluators, slow Trace retrieval (2 x 60ms = 120ms),
    # fast evaluators (~2ms each).
    register_timed_executors.clear()
    register_timed_executors.update(
        {"rule_ok": 0.002, "fast_quality": 0.002, "deep_quality": 0.002}
    )
    env_a = _seed_identical_workload(
        sqlite_sf,
        suffix="a",
        trace_count=4,
    )
    with sqlite_sf() as session:
        runner_a = Runner(
            task_table=TaskTable(session),
            job_table=JobTable(session),
            dataset_table=DatasetTable(session),
            diagnoser_table=DiagnoserTable(session),
            trace_store=_make_slow_trace_store(env_a["signoz"], hydrate_delay_sec=0.06),
            record_store=DiagnosisRecordStore(
                env_a["signoz"], env_a["antcollector"], table="agentlens_trace"
            ),
            task_stats_store=TaskStatsStore(
                env_a["signoz"], env_a["antcollector"], table="agentlens_trace"
            ),
            self_uuid="worker-a/10.0.0.1",
            session_factory=sqlite_sf,
            progress_update_interval_sec=0.01,
        )
        runner_a._run_sync(env_a["task"].uuid)

    with sqlite_sf() as session:
        task_a = TaskTable(session).get_by_uuid(env_a["task"].uuid)
    assert task_a is not None
    assert task_a.status == TaskStatus.SUCCEEDED
    out_a = _out(task_a)
    assert out_a.progress is not None
    assert out_a.progress.samples.total == 4
    assert out_a.progress.samples.completed == 4
    assert out_a.progress.checks.total == 12
    assert out_a.progress.checks.completed == 12
    assert out_a.progress.bottleneck is not None
    assert out_a.progress.bottleneck.kind == "stage"
    assert out_a.progress.bottleneck.stage == "trace_retrieval"
    stages_a = {s.stage: s for s in out_a.progress.stages}
    assert stages_a["trace_retrieval"].wall_ms > stages_a["evaluator_execution"].wall_ms
    assert stages_a["trace_retrieval"].share_pct > 50.0
    assert "secret-should-never-leak" not in out_a.model_dump_json()

    # Scenario B: exact same 4 traces x 3 evaluators, fast Trace retrieval,
    # ONE slow LLM judge (50ms per trace = ~200ms) while rule + fast LLM stay ~2ms.
    register_timed_executors.clear()
    register_timed_executors.update({"rule_ok": 0.002, "fast_quality": 0.002, "deep_quality": 0.05})
    env_b = _seed_identical_workload(
        sqlite_sf,
        suffix="b",
        trace_count=4,
    )
    with sqlite_sf() as session:
        runner_b = Runner(
            task_table=TaskTable(session),
            job_table=JobTable(session),
            dataset_table=DatasetTable(session),
            diagnoser_table=DiagnoserTable(session),
            trace_store=_make_slow_trace_store(env_b["signoz"], hydrate_delay_sec=0.0),
            record_store=DiagnosisRecordStore(
                env_b["signoz"], env_b["antcollector"], table="agentlens_trace"
            ),
            task_stats_store=TaskStatsStore(
                env_b["signoz"], env_b["antcollector"], table="agentlens_trace"
            ),
            self_uuid="worker-a/10.0.0.1",
            session_factory=sqlite_sf,
            progress_update_interval_sec=0.01,
        )
        runner_b._run_sync(env_b["task"].uuid)

    with sqlite_sf() as session:
        task_b = TaskTable(session).get_by_uuid(env_b["task"].uuid)
    assert task_b is not None
    assert task_b.status == TaskStatus.SUCCEEDED
    out_b = _out(task_b)
    assert out_b.progress is not None
    assert out_b.progress.samples.completed == 4
    assert out_b.progress.checks.completed == 12
    assert out_b.progress.bottleneck is not None
    assert out_b.progress.bottleneck.kind == "evaluator"
    assert out_b.progress.bottleneck.stage == "evaluator_execution"
    assert out_b.progress.bottleneck.diagnoser_uuid == env_b["diagnosers"]["slow_llm"].uuid
    assert out_b.progress.bottleneck.label == "Deep Reasoning Judge"
    assert out_b.progress.bottleneck.mode == "llm"
    assert out_b.progress.bottleneck.model_name == "deep-reasoner-70b"

    evals_b = {e.diagnoser_uuid: e for e in out_b.progress.evaluators}
    slow_eval = evals_b[env_b["diagnosers"]["slow_llm"].uuid]
    fast_eval = evals_b[env_b["diagnosers"]["fast_llm"].uuid]
    rule_eval = evals_b[env_b["diagnosers"]["rule"].uuid]
    assert slow_eval.cumulative_ms > fast_eval.cumulative_ms * 3
    assert slow_eval.cumulative_ms > rule_eval.cumulative_ms * 3
    assert slow_eval.share_pct > 60.0
    assert "secret-should-never-leak" not in out_b.model_dump_json()


def test_rate_limited_persistence_and_scoring_isolation(
    sqlite_sf,
    register_timed_executors,
):
    env = _seed_identical_workload(
        sqlite_sf,
        trace_count=12,
        rule_delay_sec=0.0,
        fast_llm_delay_sec=0.0,
        slow_llm_delay_sec=0.0,
    )
    observed_running_writes: list[dict] = []
    observed_stats_during_run: list[dict | None] = []
    terminal_stats_calls: list[dict] = []

    stats_store = TaskStatsStore(env["signoz"], env["antcollector"], table="agentlens_trace")
    original_write_terminal = stats_store.write_terminal_snapshots

    def spy_write_terminal(**kwargs):
        terminal_stats_calls.append(kwargs)
        return original_write_terminal(**kwargs)

    stats_store.write_terminal_snapshots = spy_write_terminal  # type: ignore[method-assign]

    original_update_progress = TaskTable.update_progress

    def spy_update_progress(self, uuid, worker, attempt, progress):
        # Capture DB stats BEFORE and DURING running progress writes to prove scoring isolation.
        current = self.get_by_uuid(uuid)
        assert current is not None
        assert current.status == TaskStatus.RUNNING
        observed_stats_during_run.append(current.stats)
        observed_running_writes.append(progress)
        # No terminal TaskStats snapshot may have been written while RUNNING.
        assert terminal_stats_calls == []
        return original_update_progress(self, uuid, worker, attempt, progress)

    TaskTable.update_progress = spy_update_progress  # type: ignore[method-assign]
    try:
        with sqlite_sf() as session:
            runner = Runner(
                task_table=TaskTable(session),
                job_table=JobTable(session),
                dataset_table=DatasetTable(session),
                diagnoser_table=DiagnoserTable(session),
                trace_store=TraceStore(env["signoz"]),
                record_store=DiagnosisRecordStore(
                    env["signoz"], env["antcollector"], table="agentlens_trace"
                ),
                task_stats_store=stats_store,
                self_uuid="worker-a/10.0.0.1",
                session_factory=sqlite_sf,
                # Large interval bounds intermediate writes despite 12 samples x 3 = 36 checks!
                progress_update_interval_sec=30.0,
            )
            runner._run_sync(env["task"].uuid)
    finally:
        TaskTable.update_progress = original_update_progress  # type: ignore[method-assign]

    # 36 checks completed rapidly, yet DB received at most 2 forced running writes
    # (initial start + phase 1 total discovery), never 36 writes.
    assert 1 <= len(observed_running_writes) <= 2
    assert all(stats is None for stats in observed_stats_during_run)
    assert len(terminal_stats_calls) == 1

    # Quality scoring uses ONLY the single final terminal TaskStats snapshot.
    with sqlite_sf() as session:
        service = DiagnosisStatsService(
            DiagnoserTable(session),
            stats_store,
        )
        result = service.list_stats(job=env["job"], task_uuid=env["task"].uuid)
    assert len(result["tasks"]) == 1
    assert result["tasks"][0]["target_count"] == 12
    assert result["tasks"][0]["global"]["score"] is None
    with sqlite_sf() as session:
        finished_task = TaskTable(session).get_by_uuid(env["task"].uuid)
    assert finished_task is not None
    assert finished_task.stats is not None
    assert "progress" not in finished_task.stats
    assert finished_task.stats["source"]["total"] == 12
    assert finished_task.progress is not None
    assert finished_task.progress["samples"]["completed"] == 12
    assert finished_task.progress["checks"]["completed"] == 36


def test_attempt_fencing_rejects_stale_progress_writes_and_reads(sqlite_sf):
    now = datetime(2026, 9, 1, 12, 0, 0)
    task_uuid = new_task_uuid()
    with sqlite_sf() as session:
        table = TaskTable(session)
        table.insert(
            Task(
                uuid=task_uuid,
                job_uuid="j-fence",
                status=TaskStatus.PENDING,
                worker=None,
                scheduled_at=now,
                started_at=None,
                finished_at=None,
                attempt=0,
                msg="",
                gmt_create=now,
                gmt_modified=now,
                creator=None,
                modifier=None,
            )
        )
        assert table.cas_dispatch(task_uuid, "worker-1")
        assert table.cas_start_running(task_uuid, "worker-1")
        attempt1_progress = {
            "schema_version": 1,
            "attempt": 1,
            "sequence": 2,
            "phase": "evaluating",
            "started_at": now.isoformat(),
            "updated_at": now.isoformat(),
            "samples": {"total": 10, "completed": 3, "in_progress": 1, "failed": 0},
            "checks": {
                "total": 20,
                "completed": 6,
                "evaluated": 6,
                "skipped": 0,
                "failed": 0,
                "in_progress": 2,
            },
            "timing": {"wall_elapsed_ms": 500, "cumulative_work_ms": 900, "parallelism_ratio": 1.8},
            "throughput": {"window_sec": 30.0, "samples_per_sec": 6.0, "checks_per_sec": 12.0},
            "stages": [],
            "evaluators": [],
            "bottleneck": None,
        }
        assert table.update_progress(task_uuid, "worker-1", 1, attempt1_progress) is True

        # Rescue worker-1 -> resets to PENDING and clears stale progress.
        assert table.reset_orphaned_by_worker("worker-1", max_task_attempts=3) == (1, 0)
        rescued = table.get_by_uuid(task_uuid)
        assert rescued is not None
        assert rescued.status == TaskStatus.PENDING
        assert rescued.progress is None

        # Attempt 2 starts on worker-2.
        assert table.cas_dispatch(task_uuid, "worker-2")
        assert table.cas_start_running(task_uuid, "worker-2")
        attempt2_progress = {**attempt1_progress, "attempt": 2, "sequence": 1}
        assert table.update_progress(task_uuid, "worker-2", 2, attempt2_progress) is True

        # Stale worker-1 from attempt 1 is rejected on progress update AND terminal CAS.
        assert (
            table.update_progress(task_uuid, "worker-1", 1, {**attempt1_progress, "sequence": 99})
            is False
        )
        assert (
            table.mark_succeeded(
                task_uuid,
                "worker-1",
                1,
                stats={"source": {}, "diagnosers": {}},
                progress=attempt1_progress,
            )
            is False
        )
        current = table.get_by_uuid(task_uuid)
        assert current is not None
        assert current.attempt == 2
        assert current.worker == "worker-2"
        assert current.progress["attempt"] == 2
        assert current.progress["sequence"] == 1

        # Even if a legacy/corrupted row has attempt 1 progress on an attempt 2 task,
        # _out() rejects it.
        current.progress = attempt1_progress
        assert _out(current).progress is None

        # Stale timestamp on active attempt 2 sets stale=True in TaskOut.
        stale_ts = (datetime.now() - timedelta(minutes=5)).isoformat()
        current.progress = {**attempt2_progress, "updated_at": stale_ts}
        out_stale = _out(current)
        assert out_stale.progress is not None
        assert out_stale.progress.stale is True


def test_defer_running_and_dispatch_timeout_rescue_clear_stale_progress(sqlite_sf):
    now = datetime.now()
    stale_progress = {
        "schema_version": 1,
        "attempt": 1,
        "sequence": 4,
        "phase": "evaluating",
        "started_at": now.astimezone().isoformat(),
        "updated_at": now.astimezone().isoformat(),
        "samples": {"total": 10, "completed": 2, "in_progress": 1, "failed": 0},
        "checks": {
            "total": 10,
            "completed": 2,
            "evaluated": 2,
            "skipped": 0,
            "failed": 0,
            "in_progress": 1,
        },
        "timing": {"wall_elapsed_ms": 200, "cumulative_work_ms": 200, "parallelism_ratio": 1.0},
        "throughput": {"window_sec": 30.0, "samples_per_sec": 10.0, "checks_per_sec": 10.0},
        "stages": [],
        "evaluators": [],
        "bottleneck": None,
    }
    task_defer = new_task_uuid()
    task_rescue = new_task_uuid()

    with sqlite_sf() as session:
        table = TaskTable(session)
        for uuid in (task_defer, task_rescue):
            table.insert(
                Task(
                    uuid=uuid,
                    job_uuid="j-defer",
                    status=TaskStatus.PENDING,
                    worker=None,
                    scheduled_at=now,
                    started_at=None,
                    finished_at=None,
                    attempt=0,
                    msg="",
                    gmt_create=now,
                    gmt_modified=now,
                    creator=None,
                    modifier=None,
                )
            )
        # 1) defer_running must clear progress when returning RUNNING -> PENDING.
        assert table.cas_dispatch(task_defer, "worker-1")
        assert table.cas_start_running(task_defer, "worker-1")
        assert table.update_progress(task_defer, "worker-1", 1, stale_progress) is True
        table.defer_running(task_defer, "worker-1", 1)
        deferred = table.get_by_uuid(task_defer)
        assert deferred is not None
        assert deferred.status == TaskStatus.PENDING
        assert deferred.progress is None
        assert _out(deferred).progress is None

        # 2) _rescue_dispatched_timeout must clear stale progress on timed-out DISPATCHED tasks.
        assert table.cas_dispatch(task_rescue, "worker-2")
        row = session.query(TaskModel).filter(TaskModel.uuid == task_rescue).one()
        row.progress = stale_progress
        row.gmt_modified = now - timedelta(seconds=600)
        session.commit()

        rescue = RescueLoop(
            task_table=table,
            heartbeat_table=HeartbeatTable(session),
            dispatch_timeout_sec=60,
            alive_threshold_sec=120,
            max_task_attempts=2,
        )
        rescue._rescue_dispatched_timeout()
        session.expire_all()
        rescued = table.get_by_uuid(task_rescue)
        assert rescued is not None
        assert rescued.status == TaskStatus.PENDING
        assert rescued.progress is None
        assert _out(rescued).progress is None


def test_hydrating_traces_snapshot_marks_trace_retrieval_active(
    sqlite_sf,
    register_timed_executors,
):
    env = _seed_identical_workload(sqlite_sf, suffix="hyd", trace_count=4)
    hydrating_snapshots: list[dict] = []
    original_update_progress = TaskTable.update_progress

    def spy_update_progress(self, uuid, worker, attempt, progress):
        if progress.get("phase") == "hydrating_traces":
            hydrating_snapshots.append(progress)
        return original_update_progress(self, uuid, worker, attempt, progress)

    TaskTable.update_progress = spy_update_progress  # type: ignore[method-assign]
    try:
        with sqlite_sf() as session:
            runner = Runner(
                task_table=TaskTable(session),
                job_table=JobTable(session),
                dataset_table=DatasetTable(session),
                diagnoser_table=DiagnoserTable(session),
                trace_store=_make_slow_trace_store(env["signoz"], hydrate_delay_sec=0.02),
                record_store=DiagnosisRecordStore(
                    env["signoz"], env["antcollector"], table="agentlens_trace"
                ),
                task_stats_store=TaskStatsStore(
                    env["signoz"], env["antcollector"], table="agentlens_trace"
                ),
                self_uuid="worker-a/10.0.0.1",
                session_factory=sqlite_sf,
                progress_update_interval_sec=0.001,
            )
            runner._run_sync(env["task"].uuid)
    finally:
        TaskTable.update_progress = original_update_progress  # type: ignore[method-assign]

    assert hydrating_snapshots
    first_hyd = hydrating_snapshots[0]
    stages = {s["stage"]: s for s in first_hyd["stages"]}
    assert stages["trace_retrieval"]["active"] is True
