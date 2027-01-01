"""Live evaluation progress, slow-retrieval vs slow-judge attribution, and fencing."""

from __future__ import annotations

import threading
import time
from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import BigInteger, create_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agentlens.diagnoser.base import Executor
from agentlens.diagnoser.registry import ExecutorRegistry
from agentlens.domain.dataset import TraceQuerySpec
from agentlens.domain.diagnosis_record import DiagnosisResult, Execution, Metric
from agentlens.domain.enums import DatasetType, DiagnoserMode, DiagnoserType, TaskStatus, Verdict
from agentlens.domain.task import Task
from agentlens.domain.task_progress import TaskProgressTracker
from agentlens.infra.ob.models import Base
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.worker.runner import Runner


@compiles(BigInteger, "sqlite")
def _sqlite_bigint(type_, compiler, **kw):
    return "INTEGER"


def _make_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def _seed(sf, uuid: str, *, worker="w1", attempt=1):
    now = datetime(2026, 12, 1, 12, 0, 0)
    with sf() as session:
        TaskTable(session).insert(
            Task(
                uuid=uuid,
                job_uuid="job-1",
                status=TaskStatus.RUNNING,
                worker=worker,
                scheduled_at=now,
                started_at=now,
                finished_at=None,
                attempt=attempt,
                msg="",
                gmt_create=now,
                gmt_modified=now,
                creator="u",
                modifier="u",
            )
        )


def _make_diagnosers():
    return [
        SimpleNamespace(
            uuid=f"d-{idx}",
            name=name,
            version=1,
            type=DiagnoserType.CUSTOM,
            mode=DiagnoserMode.RULE,
            spec={"executor": "prog_test", "metrics": [{"name": "ok"}]},
        )
        for idx, name in enumerate(("FastRule", "FormatCheck", "SlowJudge"), 1)
    ]


def test_same_100_inputs_distinguish_slow_retrieval_and_slow_judge(monkeypatch):
    trace_ids = [f"t-{i:03d}" for i in range(1, 101)]
    diagnosers = _make_diagnosers()
    job = SimpleNamespace(uuid="job-1", space_uuid="space-1", spec={})
    dataset = SimpleNamespace(
        uuid="ds-1",
        type=DatasetType.SIGNOZ,
        spec={"table": "traces", "time_range": "1h", "limit": 200},
        query_spec=lambda: {"group_batch_size": 100, "time_offset": "0m"},
    )
    spec = TraceQuerySpec(
        table="traces",
        where="1=1",
        time_range="1h",
        start_time="2026-12-01 11:00:00",
        end_time="2026-12-01 12:00:00",
        limit=200,
    )

    class _Records:
        def write_record(self, record, *, attempt=0):
            return record.uuid

    class _FastExec(Executor):
        def __init__(self, sp, slow_name=None):
            super().__init__(sp)
            self.slow_name = slow_name

        def evaluate(self, trace):
            if self.slow_name == "SlowJudge":
                time.sleep(0.002)
            return DiagnosisResult(
                metrics=[Metric(name="ok", verdict=Verdict.GOOD, reason="ok")],
                execution=Execution.succeeded({}),
            )

    monkeypatch.setattr("agentlens.kernel.worker.runner.project_trace", lambda tr: tr)
    monkeypatch.setattr(
        "agentlens.kernel.worker.runner.resolve_executor_name", lambda *a, **kw: "prog_test"
    )

    # Case A: Slow Trace retrieval (blocks before first sample completes)
    sf_a = _make_db()
    _seed(sf_a, "task-ret", worker="w1", attempt=1)
    retrieval_entered = threading.Event()
    release_retrieval = threading.Event()

    class _SlowTraces:
        def read_trace_targets(self, spec_, fields, span_names):
            retrieval_entered.set()
            release_retrieval.wait(timeout=3.0)
            return list(trace_ids), [
                {
                    "trace_id": tid,
                    "span_id": f"s-{tid}",
                    "name": "root",
                    "start_time_unix_nano": "2026-12-01T00:00:00.000Z",
                }
                for tid in trace_ids
            ]

        def read_trace_spans_batch_range(self, spec_, ids, start, end):
            return [
                {
                    "trace_id": tid,
                    "span_id": f"s-{tid}",
                    "name": "root",
                    "start_time_unix_nano": "2026-12-01T00:00:00.000Z",
                    "end_time_unix_nano": "2026-12-01T00:00:00.100Z",
                    "status_code": "OK",
                }
                for tid in ids
            ]

    monkeypatch.setattr(ExecutorRegistry, "create", staticmethod(lambda m, n, sp: _FastExec(sp)))
    err_a = []

    def run_a():
        try:
            with sf_a() as session:
                tt = TaskTable(session)
                t = tt.get_by_uuid("task-ret")
                Runner(
                    task_table=tt,
                    job_table=None,
                    dataset_table=None,
                    diagnoser_table=None,
                    trace_store=_SlowTraces(),
                    record_store=_Records(),
                    self_uuid="w1",
                )._run_signoz(t, job, dataset, diagnosers, spec, "generic")
        except BaseException as exc:  # noqa: BLE001
            err_a.append(exc)

    th = threading.Thread(target=run_a)
    th.start()
    try:
        assert retrieval_entered.wait(timeout=2.0)
        time.sleep(0.05)
        with sf_a() as session:
            mid = TaskTable(session).get_by_uuid("task-ret").progress
            assert mid is not None
            assert mid["samples"] == {"completed": 0, "total": 0}
            assert mid["checks"] == {"completed": 0, "total": 0}
            assert mid["active_stage"] == "retrieval"
        release_retrieval.set()
        th.join(timeout=5.0)
    finally:
        release_retrieval.set()

    assert err_a == []
    with sf_a() as session:
        ta = TaskTable(session).get_by_uuid("task-ret")
        assert ta.status == TaskStatus.SUCCEEDED
        assert ta.progress["samples"] == {"completed": 100, "total": 100}
        assert ta.progress["checks"] == {"completed": 300, "total": 300}
        assert ta.progress["bottleneck"]["kind"] == "stage"
        assert ta.progress["bottleneck"]["id"] == "retrieval"

    # Case B: Slow Judge on identical 100 traces x 3 diagnosers
    sf_b = _make_db()
    _seed(sf_b, "task-judge", worker="w1", attempt=1)

    class _FastTraces:
        def read_trace_targets(self, spec_, fields, span_names):
            return list(trace_ids), [
                {
                    "trace_id": tid,
                    "span_id": f"s-{tid}",
                    "name": "root",
                    "start_time_unix_nano": "2026-12-01T00:00:00.000Z",
                }
                for tid in trace_ids
            ]

        def read_trace_spans_batch_range(self, spec_, ids, start, end):
            return [
                {
                    "trace_id": tid,
                    "span_id": f"s-{tid}",
                    "name": "root",
                    "start_time_unix_nano": "2026-12-01T00:00:00.000Z",
                    "end_time_unix_nano": "2026-12-01T00:00:00.100Z",
                    "status_code": "OK",
                }
                for tid in ids
            ]

    created_count = {"n": 0}

    def _create_b(m, n, sp):
        created_count["n"] += 1
        return _FastExec(sp, slow_name="SlowJudge" if created_count["n"] == 3 else None)

    monkeypatch.setattr(ExecutorRegistry, "create", staticmethod(_create_b))
    with sf_b() as session:
        tt = TaskTable(session)
        t = tt.get_by_uuid("task-judge")
        Runner(
            task_table=tt,
            job_table=None,
            dataset_table=None,
            diagnoser_table=None,
            trace_store=_FastTraces(),
            record_store=_Records(),
            self_uuid="w1",
        )._run_signoz(t, job, dataset, diagnosers, spec, "generic")
        tb = tt.get_by_uuid("task-judge")

    assert tb.status == TaskStatus.SUCCEEDED
    assert tb.progress["samples"] == {"completed": 100, "total": 100}
    assert tb.progress["checks"] == {"completed": 300, "total": 300}
    assert tb.progress["bottleneck"]["kind"] == "evaluator"
    assert tb.progress["bottleneck"]["label"] == "SlowJudge"
    # Final TaskStats remain identical across both runs (progress never alters scoring).
    assert tb.stats["diagnosers"] == ta.stats["diagnosers"]
    assert tb.stats["source"] == ta.stats["source"]


def test_rate_limit_parallel_vs_wall_time_and_stale_attempt_fencing():
    now = [0.0]
    tracker = TaskProgressTracker(
        task_uuid="t1",
        worker_uuid="w1",
        attempt=2,
        total_samples=10,
        total_checks=20,
        min_interval_sec=2.0,
        clock=lambda: now[0],
    )
    first = tracker.snapshot()
    assert first is not None and first["sequence"] == 1
    # Rate-limited before 2s elapsed
    now[0] = 1.0
    assert tracker.snapshot() is None

    # Simulate two overlapping parallel checks taking 1.5s wall time -> 3.0s cumulative work
    c1 = tracker.begin_check("d1", "JudgeA")
    c2 = tracker.begin_check("d2", "JudgeB")
    now[0] = 2.5
    tracker.end_check("d1", c1)
    tracker.end_check("d2", c2)
    tracker.complete_sample()
    second = tracker.snapshot()
    assert second is not None and second["sequence"] == 2
    assert second["cumulative_work_ms"] > second["wall_elapsed_ms"]

    # Database fencing: stale attempt 1 and duplicate/older sequence are rejected
    sf = _make_db()
    _seed(sf, "t-fence", worker="w2", attempt=2)
    with sf() as session:
        tt = TaskTable(session)
        assert not tt.update_progress("t-fence", "w1", 1, {"sequence": 99, "attempt": 1})
        assert tt.update_progress("t-fence", "w2", 2, {"sequence": 2, "attempt": 2})
        assert not tt.update_progress("t-fence", "w2", 2, {"sequence": 2, "attempt": 2})
        assert not tt.update_progress("t-fence", "w2", 2, {"sequence": 1, "attempt": 2})
        assert tt.get_by_uuid("t-fence").progress == {"sequence": 2, "attempt": 2}
