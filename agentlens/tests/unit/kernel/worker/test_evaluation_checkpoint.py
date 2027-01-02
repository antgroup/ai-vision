"""Kill and replace a Worker using real Task transactions and a retained span store."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest
from sqlalchemy import update

from agentlens.diagnoser.base import PreEvaluateDecision
from agentlens.diagnoser.registry import ExecutorRegistry
from agentlens.domain.enums import TaskStatus, Verdict
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.dataset_table import DatasetTable
from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
from agentlens.infra.ob.tables.heartbeat_table import HeartbeatTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.model_connection_table import ModelConnectionTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker.checkpoint import fingerprint
from agentlens.kernel.worker.runner import Runner, _RunAcc
from agentlens.service import diagnosis_record_store
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.service.execution_snapshot import snapshot_from_tables
from agentlens.utils.uuid_gen import new_task_uuid
from tests.unit.kernel.worker.test_runner import _seed_world, _test_record


class WorkerLost(BaseException):
    """Bypass the ordinary exception handler, as when a worker exits."""


def _world(session, signoz, *, sparse=False, samples=100):
    task = _seed_world(session, signoz)
    job = JobTable(session).get_by_uuid(task.job_uuid)
    job.spec["save_badcase_only"] = sparse
    snapshot = snapshot_from_tables(
        job, DatasetTable(session), DiagnoserTable(session), ModelConnectionTable(session)
    )
    session.execute(
        update(TaskModel).where(TaskModel.uuid == task.uuid).values(execution_snapshot=snapshot)
    )
    session.commit()
    signoz._tables["trace"] = [
        {"trace_id": f"trace-{i:03d}", "agent_uuid": "A", "body": f"private-body-{i}"}
        for i in range(1, samples + 1)
    ]
    return TaskTable(session).get_by_uuid(task.uuid)


def _runner(session, signoz, worker):
    return Runner(
        task_table=TaskTable(session),
        job_table=JobTable(session),
        dataset_table=DatasetTable(session),
        diagnoser_table=DiagnoserTable(session),
        trace_store=TraceStore(signoz),
        record_store=DiagnosisRecordStore(
            signoz, InMemoryAntcollectorClient(signoz._tables), table="records"
        ),
        self_uuid=worker,
    )


def _crash_after(monkeypatch, count):
    original = _RunAcc.record
    completed = []

    def record(acc, *args, **kwargs):
        original(acc, *args, **kwargs)
        completed.append(kwargs["trace_id"])
        if len(completed) == count:
            raise WorkerLost

    monkeypatch.setattr(_RunAcc, "record", record)
    return completed


def _rescue(session, *, attempts=2):
    RescueLoop(
        task_table=TaskTable(session),
        heartbeat_table=HeartbeatTable(session),
        dispatch_timeout_sec=60,
        alive_threshold_sec=60,
        max_task_attempts=attempts,
    )._rescue_running_dead_worker()


@pytest.mark.parametrize(("sparse", "every"), [(False, 7), (True, 7), (True, None)])
def test_replacement_starts_at_sample_61(session, signoz_inmem, monkeypatch, sparse, every):
    task = _world(session, signoz_inmem, sparse=sparse)
    tasks = TaskTable(session)
    ids = [r["trace_id"] for r in signoz_inmem._tables["trace"]]
    executed = []
    checkpoints = []
    original = TaskTable.commit_checkpoint

    def commit(table, target, **kwargs):
        success = original(table, target, **kwargs)
        if success:
            checkpoints.append(len(kwargs["checkpoint"]["data"]["batches"]))
        return success

    def evaluate(self, trace):
        executed.append(trace.trace_id)
        bad = every and int(trace.trace_id[-3:]) % every == 0
        return _test_record(trace.trace_id, Verdict.BAD if bad else Verdict.GOOD)

    monkeypatch.setattr(ExecutorRegistry._registry[("rule", "test_fixed")], "evaluate", evaluate)
    monkeypatch.setattr(TaskTable, "commit_checkpoint", commit)
    old = _runner(session, signoz_inmem, task.worker)
    with monkeypatch.context() as stop:
        _crash_after(stop, 67)
        with pytest.raises(WorkerLost):
            old._run_sync(task.uuid)
    assert executed == ids[:67]
    assert checkpoints == [1, 2, 3, 4, 5, 6]
    point = tasks.evaluation_checkpoint(task.uuid)
    assert "private-body" not in json.dumps(point)
    assert tasks.get_by_uuid(task.uuid).stats is None
    stale = tasks.get_by_uuid(task.uuid)
    _rescue(session)
    assert tasks.cas_dispatch(task.uuid, "new")
    executed.clear()
    new = _runner(session, signoz_inmem, "new")
    reads = []
    read = new.records.checkpoint_records

    def observe(**kwargs):
        if kwargs["attempt"] == 1:
            reads.append(len(kwargs["record_ids"]))
        return read(**kwargs)

    monkeypatch.setattr(new.records, "checkpoint_records", observe)
    new._run_sync(task.uuid)
    result = tasks.get_by_uuid(task.uuid)
    assert result.status == TaskStatus.SUCCEEDED, result.msg
    assert result.attempt == 2
    assert reads == ([60] if every else [])
    assert executed == ids[60:]
    assert checkpoints == list(range(1, 11))
    assert tasks.evaluation_checkpoint(task.uuid) is None
    assert not tasks.commit_checkpoint(stale, worker=task.worker, previous=None, checkpoint=point)
    assert tasks.evaluation_checkpoint(task.uuid) is None

    control = replace(task, uuid=new_task_uuid())
    tasks.insert(control)
    executed.clear()
    baseline = _runner(session, signoz_inmem, task.worker)
    baseline._run_sync(control.uuid)
    assert executed == ids
    assert tasks.get_by_uuid(control.uuid).stats == result.stats

    def logical_records(uuid):
        records = new.records.query_records(task.job_uuid, task_uuid=uuid)
        return {r.target_id: (r.metrics, r.execution, r.trace_snapshot) for r in records}

    actual = logical_records(task.uuid)
    assert actual == logical_records(control.uuid)
    assert len(actual) == (100 if not sparse else 100 // every if every else 0)
    assert f"saved_records={len(actual)}" in result.msg


@pytest.mark.parametrize(
    "change", ["task", "config", "order", "prefix", "suffix", "truncated", "expired", "corrupt"]
)
def test_incompatible_recovery_point_is_rejected(session, signoz_inmem, monkeypatch, change):
    task = _world(session, signoz_inmem, samples=21)
    tasks = TaskTable(session)
    with monkeypatch.context() as stop:
        _crash_after(stop, 12)
        with pytest.raises(WorkerLost):
            _runner(session, signoz_inmem, task.worker)._run_sync(task.uuid)
    point = tasks.evaluation_checkpoint(task.uuid)
    _rescue(session)
    rows = signoz_inmem._tables["trace"]
    if change == "task":
        task = replace(
            task, uuid=new_task_uuid(), status=TaskStatus.PENDING, worker=None, attempt=1
        )
        tasks.insert(task)
        session.execute(
            update(TaskModel).where(TaskModel.uuid == task.uuid).values(evaluation_checkpoint=point)
        )
    if change == "config":
        task.execution_snapshot["job"]["spec"]["save_badcase_only"] = True
        session.execute(update(TaskModel).values(execution_snapshot=task.execution_snapshot))
    if change == "order":
        rows[1]["trace_id"] = "replacement"
    if change == "truncated":
        del rows[8:]
    if change in ("prefix", "suffix"):
        rows[0 if change == "prefix" else -1]["body"] = "mutated"
    if change == "expired":
        signoz_inmem._tables["records"].pop(0)
    if change == "corrupt":
        point["data"]["progress"]["counters"]["source"]["total"] = 999
        session.execute(update(TaskModel).values(evaluation_checkpoint=point))
    session.commit()
    assert tasks.cas_dispatch(task.uuid, "new")
    observed = _crash_after(monkeypatch, 1)
    _runner(session, signoz_inmem, "new")._run_sync(task.uuid)
    result = tasks.get_by_uuid(task.uuid)
    assert result.status == TaskStatus.FAILED, result.msg
    assert "checkpoint" in result.msg
    assert not observed
    assert tasks.evaluation_checkpoint(task.uuid) is None


def _interrupt(session, signoz, task, monkeypatch, count):
    with monkeypatch.context() as stop:
        executed = _crash_after(stop, count)
        with pytest.raises(WorkerLost):
            _runner(session, signoz, task.worker)._run_sync(task.uuid)
    return executed


@pytest.mark.parametrize("expired", [False, True])
def test_verified_windows_do_not_cross_attempts_or_hide_missing_rows(
    session, signoz_inmem, monkeypatch, expired
):
    task = _world(session, signoz_inmem, samples=137)
    tasks = TaskTable(session)
    _interrupt(session, signoz_inmem, task, monkeypatch, 112)
    _rescue(session, attempts=3)
    assert tasks.cas_dispatch(task.uuid, "second")
    _interrupt(session, signoz_inmem, tasks.get_by_uuid(task.uuid), monkeypatch, 21)
    _rescue(session, attempts=3)
    assert tasks.cas_dispatch(task.uuid, "third")
    if expired:
        # Attempt 1 also wrote sample 111, but its uncommitted tail cannot
        # substitute for the missing row from the producer of batch 12.
        rows = signoz_inmem._tables["records"]
        versions = [row for row in rows if row["attributes.target_id"] == "trace-111"]
        assert [row["attributes.attempt"] for row in versions] == [1, 2]
        rows.remove(versions[1])
    runner = _runner(session, signoz_inmem, "third")
    reads = []
    read = runner.records.checkpoint_records

    def observe(**kwargs):
        reads.append((kwargs["attempt"], len(kwargs["record_ids"])))
        return read(**kwargs)

    monkeypatch.setattr(runner.records, "checkpoint_records", observe)
    executed = _crash_after(monkeypatch, 8)
    runner._run_sync(task.uuid)
    assert reads == [(1, 100), (1, 10), (2, 20)]
    result = tasks.get_by_uuid(task.uuid)
    if expired:
        assert result.status == TaskStatus.FAILED and not executed
        assert "no longer available" in result.msg
    else:
        assert result.status == TaskStatus.SUCCEEDED
        assert executed == [f"trace-{i:03d}" for i in range(131, 138)]


@pytest.mark.parametrize("owner", ["w/1.1.1.1", "replacement"])
def test_ownership_and_monotonic_progress(session, signoz_inmem, monkeypatch, owner):
    task = _world(session, signoz_inmem, samples=31)
    tasks = TaskTable(session)
    _interrupt(session, signoz_inmem, task, monkeypatch, 11)
    stale = tasks.get_by_uuid(task.uuid)
    point = tasks.evaluation_checkpoint(task.uuid)
    old_write = deepcopy(point)
    old_write["data"]["batches"].append(point["data"]["batches"][0])
    old_write["digest"] = fingerprint(old_write["data"])

    assert not tasks.commit_checkpoint(stale, worker=task.worker, previous=point, checkpoint=point)
    assert not tasks.commit_checkpoint(stale, worker="other", previous=point, checkpoint=old_write)
    _rescue(session, attempts=3)
    assert not tasks.commit_checkpoint(
        stale, worker=task.worker, previous=point, checkpoint=old_write
    )
    assert tasks.cas_dispatch(task.uuid, owner)
    task = tasks.get_by_uuid(task.uuid)
    capture = TaskTable.commit_checkpoint

    def race(table, current, **kwargs):
        assert current.attempt == 2 and kwargs["previous"] == point
        # The old attempt cannot win even before the new owner advances.
        assert not capture(tasks, stale, worker=stale.worker, previous=point, checkpoint=old_write)
        assert capture(table, current, **kwargs)
        assert not capture(table, current, **kwargs)  # delayed replay
        return True

    with monkeypatch.context() as run:
        run.setattr(TaskTable, "commit_checkpoint", race)
        executed = _interrupt(session, signoz_inmem, task, run, 16)
    assert executed == [f"trace-{i:03d}" for i in range(11, 27)]
    assert [b["attempt"] for b in tasks.evaluation_checkpoint(task.uuid)["data"]["batches"]] == [
        1,
        2,
    ]
    assert not tasks.commit_checkpoint(
        stale, worker=stale.worker, previous=point, checkpoint=old_write
    )
    _rescue(session, attempts=3)
    assert tasks.cas_dispatch(task.uuid, owner)
    last = _crash_after(monkeypatch, 12)
    _runner(session, signoz_inmem, owner)._run_sync(task.uuid)
    assert last == [f"trace-{i:03d}" for i in range(21, 32)]
    result = tasks.get_by_uuid(task.uuid)
    assert result.status == TaskStatus.SUCCEEDED and result.attempt == 3
    assert "saved_records=31" in result.msg


@pytest.mark.parametrize("action", ["cancel", "master", "restart"])
def test_terminal_paths_expire_checkpoint(session, signoz_inmem, monkeypatch, action):
    task = _world(session, signoz_inmem, samples=12)
    tasks = TaskTable(session)
    _interrupt(session, signoz_inmem, task, monkeypatch, 11)
    assert tasks.evaluation_checkpoint(task.uuid) is not None
    if action == "cancel":
        _rescue(session)
        assert tasks.cas_cancel(task.uuid)
    elif action == "master":
        _rescue(session, attempts=1)
    else:
        assert tasks.reset_orphaned_by_worker(task.worker, max_task_attempts=1) == (0, 1)
    assert tasks.evaluation_checkpoint(task.uuid) is None
    assert not tasks.cas_dispatch(task.uuid, "replacement")
    result = tasks.get_by_uuid(task.uuid)
    assert result.status == (TaskStatus.CANCELED if action == "cancel" else TaskStatus.FAILED)
    assert result.attempt == 1


def test_crash_after_last_commit_only_retries_publication(session, signoz_inmem, monkeypatch):
    task = _world(session, signoz_inmem, samples=10)
    tasks = TaskTable(session)

    def stop(*args, **kwargs):
        raise WorkerLost

    with monkeypatch.context() as patch:
        patch.setattr(TaskTable, "mark_succeeded", stop)
        with pytest.raises(WorkerLost):
            _runner(session, signoz_inmem, task.worker)._run_sync(task.uuid)
    _rescue(session)
    assert tasks.cas_dispatch(task.uuid, "next")
    executed = _crash_after(monkeypatch, 1)
    _runner(session, signoz_inmem, "next")._run_sync(task.uuid)
    assert not executed
    result = tasks.get_by_uuid(task.uuid)
    assert result.status == TaskStatus.SUCCEEDED
    assert "saved_records=10" in result.msg


@pytest.mark.parametrize("failure", ["flush", "missing"])
def test_unconfirmed_records_cannot_advance(session, signoz_inmem, monkeypatch, failure):
    task = _world(session, signoz_inmem, samples=12)
    runner = _runner(session, signoz_inmem, task.worker)
    monkeypatch.setattr(
        TaskTable, "commit_checkpoint", lambda *a, **kw: pytest.fail("unsafe commit")
    )
    if failure == "flush":
        monkeypatch.setattr(runner.records.writer, "force_flush", lambda **kw: False)
    else:
        monkeypatch.setattr(diagnosis_record_store, "_RECORD_VISIBILITY_TIMEOUT_SECONDS", 0)
        monkeypatch.setattr(runner.records, "checkpoint_records", lambda **kw: set())
    runner._run_sync(task.uuid)
    assert TaskTable(session).get_by_uuid(task.uuid).status == TaskStatus.FAILED


@pytest.mark.parametrize("path", ["legacy", "small", "custom_pre_evaluate"])
def test_ineligible_tasks_keep_existing_path(session, signoz_inmem, monkeypatch, path):
    task = _world(session, signoz_inmem, samples=9 if path == "small" else 12)
    if path == "legacy":
        session.execute(update(TaskModel).values(execution_snapshot=None))
        session.commit()
    if path == "custom_pre_evaluate":
        monkeypatch.setattr(
            ExecutorRegistry._registry[("rule", "test_fixed")],
            "pre_evaluate",
            lambda *a: PreEvaluateDecision.continue_evaluation(),
        )
    monkeypatch.setattr(
        TaskTable, "commit_checkpoint", lambda *a, **kw: pytest.fail("unexpected commit")
    )
    _runner(session, signoz_inmem, task.worker)._run_sync(task.uuid)
    result = TaskTable(session).get_by_uuid(task.uuid)
    assert result.status == TaskStatus.SUCCEEDED, result.msg


def test_interruption_before_first_commit_starts_at_one(session, signoz_inmem, monkeypatch):
    task = _world(session, signoz_inmem, samples=13)
    tasks = TaskTable(session)
    _interrupt(session, signoz_inmem, task, monkeypatch, 9)
    assert tasks.evaluation_checkpoint(task.uuid) is None
    assert tasks.reset_orphaned_by_worker(task.worker) == (1, 0)
    assert tasks.cas_dispatch(task.uuid, task.worker)
    executed = _crash_after(monkeypatch, 14)
    _runner(session, signoz_inmem, task.worker)._run_sync(task.uuid)
    assert executed == [f"trace-{i:03d}" for i in range(1, 14)]
    assert tasks.get_by_uuid(task.uuid).status == TaskStatus.SUCCEEDED


@pytest.mark.parametrize("mutate", [False, True])
def test_hydration_accepts_reordering_but_rejects_mutation(
    session, signoz_inmem, monkeypatch, mutate
):
    task = _world(session, signoz_inmem, samples=10)
    runner = _runner(session, signoz_inmem, task.worker)
    original = runner.traces.read_trace_spans_batch_range
    reads = []

    def hydrate(*args):
        rows = original(*args)
        if reads:
            rows = list(reversed(rows))
            if mutate:
                rows[0] = {**rows[0], "body": "replacement"}
        reads.append(len(rows))
        return rows

    monkeypatch.setattr(runner.traces, "read_trace_spans_batch_range", hydrate)
    runner._run_sync(task.uuid)
    assert reads == [10, 10]
    result = TaskTable(session).get_by_uuid(task.uuid)
    if mutate:
        assert result.status == TaskStatus.FAILED
        assert "inputs changed" in result.msg
        assert not signoz_inmem._tables.get("records")
    else:
        assert result.status == TaskStatus.SUCCEEDED, result.msg
