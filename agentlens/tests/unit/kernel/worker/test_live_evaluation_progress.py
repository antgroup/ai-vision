import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
from threading import Barrier
from time import sleep
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from agentlens.diagnoser.base import Executor
from agentlens.domain.dataset import Dataset
from agentlens.domain.diagnoser import Diagnoser
from agentlens.domain.diagnosis_record import DiagnosisResult, Execution, Metric
from agentlens.domain.enums import DatasetType, DiagnoserMode, DiagnoserType, TaskStatus, Verdict
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.worker import live_progress
from agentlens.kernel.worker import runner as worker
from agentlens.kernel.worker.live_progress import LiveProgress
from agentlens.web.routes.task import _out

_TRACE_IDS = [f"trace-{index}" for index in range(10)]


@pytest.fixture
def tasks(request):
    engine = None
    if os.environ.get("AGENTLENS_TEST_DB_CONFIG_FILE"):
        sessions = nullcontext(request.getfixturevalue("session"))
    else:
        engine = create_engine("sqlite://")
        TaskModel.__table__.create(engine)
        sessions = Session(engine)
    with sessions as session:
        now = datetime.now()
        session.add(
            TaskModel(
                id=1,
                uuid="task",
                job_uuid="job",
                status=TaskStatus.DISPATCHED.value,
                worker="worker",
                scheduled_at=now,
                gmt_create=now,
                gmt_modified=now,
            )
        )
        session.commit()
        yield TaskTable(session)
    if engine is not None:
        engine.dispose()


def _diagnosers():
    now = datetime.now()
    return [
        Diagnoser(
            uuid=f"judge-{index}",
            space_uuid="space",
            agent_uuid="agent",
            name=f"Judge {index}",
            description="",
            type=DiagnoserType.CUSTOM,
            mode=DiagnoserMode.LLM,
            spec={"metrics": [{"name": "quality"}]},
            version="test",
            gmt_create=now,
            gmt_modified=now,
            creator=None,
            modifier=None,
        )
        for index in range(3)
    ]


@pytest.mark.parametrize(
    ("slow_call", "expected"),
    [
        ("retrieval", {"kind": "trace_retrieval"}),
        (
            "judge",
            {"kind": "evaluator", "diagnoser_uuid": "judge-1", "name": "Judge 1", "mode": "llm"},
        ),
    ],
)
def test_same_traces_and_judges_isolate_slow_stage(tasks, monkeypatch, slow_call, expected):
    diagnosers = _diagnosers()
    started_at = datetime.now()
    dataset = Dataset(
        uuid="dataset",
        space_uuid="space",
        agent_uuid="agent",
        name="Ten traces",
        description="",
        type=DatasetType.SIGNOZ,
        spec={
            "runtime_type": "test",
            "query": {"table": "test_traces", "time_range": "1h", "time_offset": ""},
        },
        gmt_create=started_at,
        gmt_modified=started_at,
        creator=None,
        modifier=None,
    )
    job = SimpleNamespace(
        uuid="job",
        dataset_uuid=dataset.uuid,
        diagnoser_uuids=[d.uuid for d in diagnosers],
        space_uuid="space",
    )
    barrier = Barrier(len(diagnosers), timeout=3)

    class Judge(Executor):
        def __init__(self, diagnoser):
            super().__init__(diagnoser.spec)
            self.uuid = diagnoser.uuid

        def evaluate(self, trace):
            barrier.wait()
            if slow_call == "judge" and self.uuid == "judge-1" and trace.trace_id == "trace-0":
                sleep(1.15)
            return DiagnosisResult(
                metrics=[Metric(name="quality", verdict=Verdict.GOOD)],
                execution=Execution.succeeded(),
            )

    def hydrate(_spec, batch, *_window):
        if slow_call == "retrieval":
            sleep(0.32)
        return [{"trace_id": key, "name": "synthetic span"} for key in batch]

    snapshots = []
    terminal_stats = []
    write = tasks.update_progress

    def capture(uuid, worker_uuid, attempt, progress):
        written = write(uuid, worker_uuid, attempt, progress)
        output = _out(tasks.get_by_uuid(uuid)).model_dump(mode="json")
        assert datetime.fromisoformat(output["progress"]["updated_at"]).utcoffset() is not None
        assert output["stats"] is None
        snapshots.append(output["progress"])
        return written

    monkeypatch.setattr(tasks, "update_progress", capture)
    monkeypatch.setattr(worker, "project_trace", lambda trace: trace)
    runner = worker.Runner(
        task_table=tasks,
        job_table=SimpleNamespace(get_by_uuid=lambda _: job),
        dataset_table=SimpleNamespace(get_by_uuid=lambda _: dataset),
        diagnoser_table=SimpleNamespace(
            get_by_uuid=lambda uuid: next(d for d in diagnosers if d.uuid == uuid)
        ),
        trace_store=SimpleNamespace(
            read_trace_targets=lambda *_args: (_TRACE_IDS, []),
            read_trace_spans_batch_range=hydrate,
        ),
        record_store=SimpleNamespace(write_record=lambda *_args, **_kwargs: None),
        task_stats_store=SimpleNamespace(
            write_terminal_snapshots=lambda **kwargs: terminal_stats.append(kwargs["stats"])
        ),
        self_uuid="worker",
    )
    monkeypatch.setattr(
        runner,
        "_prepare_executors",
        lambda values, **_kwargs: [
            {"diagnoser": d, "executor": Judge(d), "pre_evaluate_span_fields": ()} for d in values
        ],
    )
    runner._run_sync("task")

    final = tasks.get_by_uuid("task")
    assert final.status == TaskStatus.SUCCEEDED
    assert _out(final).progress is None
    assert final.stats == terminal_stats[0]
    assert final.stats["source"]["total"] == 10
    assert len(final.stats["diagnosers"]) == 3
    for metrics in final.stats["diagnosers"].values():
        assert metrics["quality"] == {
            "total": 10,
            "good": 10,
            "bad": 0,
            "failed": 0,
            "evaluate": 10,
        }
    progress = snapshots[-1]
    assert progress["current_stage"] == "finalizing"
    assert progress["samples"] == {"completed": 10, "total": 10}
    assert progress["checks"] == {"completed": 30, "total": 30}
    assert progress["bottleneck"] == expected
    assert all(item["completed_checks"] == 10 for item in progress["stages"]["evaluators"])
    if slow_call == "retrieval":
        assert progress["stages"]["trace_retrieval"]["hydrate_ms"] >= 300
        assert progress["stages"]["trace_retrieval"]["batch_count"] == 1
    else:
        assert any(
            snapshot["current_stage"] == "evaluation"
            and snapshot["bottleneck"] == expected
            and snapshot["samples"]["completed"] == 0
            and snapshot["checks"]["completed"] == 2
            for snapshot in snapshots
        )


def test_parallel_work_is_sum_of_calls_and_wall_is_union(tasks):
    task = tasks.start_running("task", "worker")
    snapshots = []
    progress = LiveProgress(task, lambda p: snapshots.append(p) or True, 1.0)
    judge = _diagnosers()[0]
    progress.plan(1, [judge, judge])
    progress.stage("evaluation")
    barrier = Barrier(2, timeout=3)

    def check():
        barrier.wait()
        sleep(0.10)

    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(progress.evaluate, judge.uuid, check) for _ in range(2)]
        for call in calls:
            call.result(timeout=3)
    progress.stage("finalizing")
    last = snapshots[-1]
    evaluator = last["stages"]["evaluators"][0]
    assert evaluator["completed_checks"] == evaluator["total_checks"] == 2
    assert 95 <= evaluator["wall_ms"] <= last["elapsed_ms"]
    assert evaluator["cumulative_work_ms"] >= evaluator["wall_ms"] + 90


def test_rate_limit_rolling_throughput_and_storage_failure(tasks, monkeypatch):
    task = tasks.start_running("task", "worker")
    clock = [100.0]
    monkeypatch.setattr(live_progress, "perf_counter", lambda: clock[0])
    writes = []

    def save(snapshot):
        writes.append(snapshot)
        if len(writes) == 1:
            raise OperationalError("UPDATE", {}, RuntimeError("transient"))
        return True

    progress = LiveProgress(task, save, interval=2.0)
    judge = _diagnosers()[0]
    progress.plan(101, [judge])
    progress.stage("evaluation")
    for _ in range(100):
        progress.check_done(judge.uuid)
        progress.sample_done()
    clock[0] += 1.99
    progress.publish()
    assert len(writes) == 1
    clock[0] += 0.02
    progress.check_done(judge.uuid)
    progress.sample_done()
    assert len(writes) == 2
    assert writes[-1]["recent_throughput"]["samples_per_sec"] > 0
    assert writes[-1]["samples"] == {"completed": 101, "total": 101}
    clock[0] += 31
    progress.stage("finalizing")
    assert len(writes) == 3
    assert writes[-1]["recent_throughput"] == {
        "samples_per_sec": 0,
        "checks_per_sec": 0,
        "window_seconds": 30,
    }


def test_attempt_fence_even_when_worker_uuid_is_reused(tasks):
    first = tasks.start_running("task", "worker")
    snapshots = []
    progress = LiveProgress(first, lambda p: snapshots.append(p) or True, 1.0)
    progress.stage("trace_retrieval")
    initial = snapshots[0]
    assert tasks.update_progress(first.uuid, first.worker, first.attempt, initial)
    assert tasks.get_by_uuid(first.uuid).gmt_modified == first.gmt_modified
    assert _out(tasks.get_by_uuid(first.uuid)).progress.attempt == 1
    tasks.defer_running(first.uuid, first.worker, first.attempt)
    assert _out(tasks.get_by_uuid(first.uuid)).progress is None
    assert tasks.cas_dispatch(first.uuid, first.worker)
    second = tasks.start_running(first.uuid, first.worker)
    assert second.attempt == 2 and second.progress is None
    assert not tasks.update_progress(first.uuid, first.worker, first.attempt, initial)
    assert not tasks.update_progress(first.uuid, "other", second.attempt, {**initial, "attempt": 2})
    newest = {**initial, "attempt": 2, "current_stage": "hydration"}
    assert tasks.update_progress(second.uuid, second.worker, second.attempt, newest)
    assert _out(replace(second, progress=initial)).progress is None
    assert not tasks.update_progress(first.uuid, first.worker, first.attempt, initial)
    assert tasks.get_by_uuid(second.uuid).progress == newest
    stats = {"source": {"total": 1}, "diagnosers": {}}
    assert tasks.mark_succeeded(second.uuid, second.worker, second.attempt, stats=stats)
    assert not tasks.update_progress(second.uuid, second.worker, second.attempt, newest)
    final = _out(tasks.get_by_uuid(second.uuid))
    assert final.progress is None and final.stats == stats
