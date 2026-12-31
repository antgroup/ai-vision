"""真实 Runner 和 Task 表，使用本地 SQLite、固定输入及内存遥测。"""

import json
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from agentlens.domain.enums import TaskStatus
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.worker import runner
from agentlens.service.diagnosis_record_store import (
    DiagnosisRecordStore,
    _dedup_latest,
    _dict_from_record,
    _record_from_row,
)
from agentlens.service.execution_snapshot import build_execution_snapshot
from tests.unit.diagnoser.projection_factory import projection_from_dict
from tests.unit.diagnoser.test_rule_identity_v3 import existing, task_inputs


class WorkerLost(BaseException):
    """模拟进程丢失，绕过正常异常处理和终态写入。"""


@pytest.fixture
def world(monkeypatch):
    engine = sa.create_engine("sqlite://")
    with engine.connect() as connection:
        connection.connection.driver_connection.create_function("concat", -1, lambda *v: "".join(v))
    metadata = sa.MetaData()
    table = TaskModel.__table__.to_metadata(metadata)
    table.c.id.type = sa.Integer()
    metadata.create_all(engine)
    session = sessionmaker(engine, expire_on_commit=False)
    data = SimpleNamespace(
        session=session,
        ids=[f"trace-{i:03}" for i in range(1, 101)],
        calls=[],
        commits=[],
        terminal=[],
        interrupt=None,
        changed=None,
        sink=InMemoryAntcollectorClient(),
    )

    def project(trace):
        n = int(trace.trace_id.split("-")[1])
        if data.interrupt == n:
            raise WorkerLost()
        data.calls.append(n)
        return replace(
            trace,
            projection=projection_from_dict(
                {
                    "runtime_type": "custom-runtime",
                    "timestamp": "2026-12-01T12:00:00",
                    "outcome": {"total_latency_ms": n % 5},
                }
            ),
        )

    monkeypatch.setattr(runner, "project_trace", project)

    class Samples:
        def read_trace_targets(self, *args):
            return list(data.ids), [{"trace_id": k} for k in data.ids]

        def read_trace_spans_batch_range(self, spec, keys, start, end):
            return [
                {"trace_id": k, "span_id": k, "value": "sensitive" if k != data.changed else "new"}
                for k in keys
            ]

    def start(*, sparse=True, budget=3):
        rule = existing("total_latency", version="3.0.0")
        rule.spec["latency_budget_ms"] = budget
        job, dataset = task_inputs(rule)
        dataset.spec["query"] = {"table": "traces", "group_batch_size": 3}
        job.spec["save_badcase_only"] = sparse
        snapshot = build_execution_snapshot(job, dataset, [rule])
        with session.begin() as db:
            db.execute(sa.delete(TaskModel))
            db.add(
                TaskModel(
                    uuid="task",
                    job_uuid="job",
                    worker="one",
                    status="dispatched",
                    scheduled_at=datetime(2026, 12, 1, 12),
                    execution_snapshot=snapshot,
                )
            )
        data.sink = InMemoryAntcollectorClient()
        data.calls.clear()
        data.commits.clear()
        data.terminal.clear()

    def run(worker="one", task_uuid="task"):
        with session() as db:
            tasks = TaskTable(db)
            commit = tasks.save_evaluation_checkpoint

            def log_commit(task, worker, checkpoint):
                commit(task, worker, checkpoint)
                data.commits.append(checkpoint["completed"])

            tasks.save_evaluation_checkpoint = log_commit
            runner.Runner(
                task_table=tasks,
                job_table=None,
                dataset_table=None,
                diagnoser_table=None,
                trace_store=Samples(),
                record_store=DiagnosisRecordStore(None, data.sink, table="records"),
                task_stats_store=SimpleNamespace(
                    is_native_window_table=lambda _: False,
                    write_terminal_snapshots=lambda **kw: data.terminal.append(kw),
                ),
                self_uuid=worker,
                session_factory=session,
            )._run_sync(task_uuid)

    def task(task_uuid="task"):
        with session() as db:
            return TaskTable(db).get_by_uuid(task_uuid)

    def rescue():
        with session() as db:
            tasks = TaskTable(db)
            assert tasks.reset_orphaned_by_worker("one") == (1, 0)
            assert tasks.cas_dispatch("task", "two")
        data.interrupt = None

    data.start, data.run, data.task, data.rescue = start, run, task, rescue
    yield data
    engine.dispose()


def logical_records(sink):
    rows = {}
    versions = [_record_from_row(row) for row in sink.records.get("records", [])]
    for latest in _dedup_latest(versions):
        item = _dict_from_record(latest)
        item.pop("diagnosed_at")
        rows[item["uuid"]] = item
    return rows


@pytest.mark.parametrize(
    ("sparse", "budget", "count"), [(False, 3, 100), (True, 3, 20), (True, 5, 0)]
)
def test_replacement_resumes_at_61(world, sparse, budget, count):
    world.start(sparse=sparse, budget=budget)
    world.run()
    baseline = world.task()
    assert baseline.status == TaskStatus.SUCCEEDED, baseline.msg
    records = logical_records(world.sink)
    assert len(records) == count

    world.start(sparse=sparse, budget=budget)
    world.interrupt = 68
    with pytest.raises(WorkerLost):
        world.run()
    assert world.calls == list(range(1, 68))
    assert world.commits == [10, 20, 30, 40, 50, 60]
    assert world.terminal == []
    checkpoint = world.task().evaluation_checkpoint
    assert checkpoint["completed"] == 60
    assert "sensitive" not in json.dumps(checkpoint)
    world.rescue()
    assert world.task().evaluation_checkpoint == checkpoint
    world.run("two")
    completed = world.task()
    assert completed.status == TaskStatus.SUCCEEDED, completed.msg
    assert world.calls[67:] == list(range(61, 101))
    assert world.commits == list(range(10, 101, 10))
    assert completed.stats == baseline.stats == world.terminal[0]["stats"]
    assert len(world.terminal) == 1 and completed.attempt == world.terminal[0]["attempt"] == 2
    assert completed.evaluation_checkpoint is None
    assert logical_records(world.sink) == records
    assert f"saved_records={count}" in completed.msg
    print(
        f"interrupted={world.calls[66]} checkpoint={checkpoint['completed']} "
        f"resumed={world.calls[67]} logical_records={len(records)} stats_equal=True"
    )


def interrupt(world, at=68):
    world.start()
    world.interrupt = at
    with pytest.raises(WorkerLost):
        world.run()
    return world.task()


@pytest.mark.parametrize(
    "change", ["prefix", "suffix", "order", "shorter", "snapshot", "other_task", "corrupt"]
)
def test_mismatch_fails_before_resuming(world, change):
    old = interrupt(world)
    world.rescue()
    if change in ("prefix", "suffix"):
        world.changed = "trace-001" if change == "prefix" else "trace-100"
    elif change == "order":
        world.ids.reverse()
    elif change == "shorter":
        world.ids.pop()
    else:
        with world.session.begin() as db:
            row = db.scalar(sa.select(TaskModel))
            if change == "snapshot":
                revised = deepcopy(row.execution_snapshot)
                revised["job"]["spec"]["save_badcase_only"] = False
                row.execution_snapshot = revised
            elif change == "other_task":
                row.uuid = "different-task"
            else:
                row.evaluation_checkpoint = {**old.evaluation_checkpoint, "completed": 70}
    task_uuid = "different-task" if change == "other_task" else "task"
    world.run("two", task_uuid)
    task = world.task(task_uuid)
    assert task.status == TaskStatus.FAILED and task.evaluation_checkpoint is None
    assert "mismatched evaluation checkpoint" in task.msg and "sensitive" not in task.msg
    assert world.calls == list(range(1, 68))


def test_old_worker_and_old_prefix_cannot_overwrite_progress(world):
    old = interrupt(world, at=38)
    world.rescue()
    world.interrupt = 58
    with pytest.raises(WorkerLost):
        world.run("two")
    current = world.task()
    assert current.attempt == 2 and current.evaluation_checkpoint["completed"] == 50
    with world.session() as db:
        for task, worker in (
            (old, "one"),
            (current, "two"),
            (replace(current, attempt=1), "two"),
            (replace(current, evaluation_checkpoint=old.evaluation_checkpoint), "two"),
        ):
            with pytest.raises(RuntimeError, match="commit rejected"):
                TaskTable(db).save_evaluation_checkpoint(task, worker, old.evaluation_checkpoint)
    assert world.task().evaluation_checkpoint == current.evaluation_checkpoint
    with world.session() as db:
        assert TaskTable(db).reset_orphaned_by_worker("two", max_task_attempts=2) == (0, 1)
    assert world.task().status == TaskStatus.FAILED
    assert world.task().evaluation_checkpoint is None


def test_cancel_discards_progress(world):
    interrupt(world, at=11)
    world.rescue()
    with world.session() as db:
        assert TaskTable(db).cas_cancel("task")
    assert world.task().evaluation_checkpoint is None


def test_record_flush_failure_cannot_advance_progress(world, monkeypatch):
    world.start(sparse=False)
    outcomes = iter([True, False])
    monkeypatch.setattr(world.sink, "force_flush", lambda: next(outcomes))
    world.run()
    assert world.task().status == TaskStatus.FAILED
    assert "flush failed" in world.task().msg
    assert world.commits == [10]
    assert not world.task().stats["source_complete"]
    assert world.task().evaluation_checkpoint is None


def test_failed_checkpoint_rolls_back_before_terminal_write(world):
    world.start()

    def fail_checkpoint(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE agentlens_task SET evaluation_checkpoint="):
            raise RuntimeError("private SQL payload")

    with world.session() as db:
        event_target = db.get_bind()
    sa.event.listen(event_target, "before_cursor_execute", fail_checkpoint)
    try:
        world.run()
    finally:
        sa.event.remove(event_target, "before_cursor_execute", fail_checkpoint)
    task = world.task()
    assert task.status == TaskStatus.FAILED
    assert "commit rejected" in task.msg and "private" not in task.msg
    assert world.commits == [] and task.evaluation_checkpoint is None


def test_skipped_and_partial_final_batch(world, monkeypatch):
    from agentlens.diagnoser.base import PreEvaluateDecision
    from agentlens.diagnoser.executors.rule.builtin.common.total_latency import TotalLatencyExecutor

    monkeypatch.setattr(
        TotalLatencyExecutor,
        "pre_evaluate",
        lambda self, value: PreEvaluateDecision.skip("not_applicable"),
    )
    world.start()
    world.ids = world.ids[:23]
    world.run()
    assert world.task().status == TaskStatus.SUCCEEDED
    assert world.commits == [10, 20] and world.calls == []
    assert world.task().stats["skip_reasons"]["managed"] == {"not_applicable": 23}
    assert not logical_records(world.sink)


def test_loss_after_last_checkpoint_only_finalizes_once(world, monkeypatch):
    world.start()
    finalize = TaskTable.mark_succeeded

    def lose_worker(*args, **kwargs):
        raise WorkerLost()

    monkeypatch.setattr(TaskTable, "mark_succeeded", lose_worker)
    with pytest.raises(WorkerLost):
        world.run()
    assert world.task().evaluation_checkpoint["completed"] == 100
    monkeypatch.setattr(TaskTable, "mark_succeeded", finalize)
    world.rescue()
    world.run("two")
    assert world.calls == list(range(1, 101))
    assert len(world.terminal) == 1
    assert world.task().status == TaskStatus.SUCCEEDED


def test_source_change_during_run_aborts_before_next_batch(world, monkeypatch):
    world.start()
    commit = TaskTable.save_evaluation_checkpoint

    def change_after_commit(*args, **kwargs):
        commit(*args, **kwargs)
        world.changed = "trace-017"

    monkeypatch.setattr(TaskTable, "save_evaluation_checkpoint", change_after_commit)
    world.run()
    assert world.task().status == TaskStatus.FAILED
    assert world.calls == list(range(1, 11)) and world.commits == [10]
    assert "evaluation inputs changed" in world.task().msg
