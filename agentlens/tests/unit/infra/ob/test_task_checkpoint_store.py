import os
import threading
import time
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agentlens.domain.errors import Conflict
from agentlens.domain.specialist_policy import canonical_digest
from agentlens.domain.task_checkpoint import (
    CheckpointBinding,
    CheckpointSnapshotChanged,
    StaleCheckpointWriter,
    build_checkpoint,
)
from agentlens.infra.ob.models import TaskModel, TraceDeletionActivityModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.ob.task_checkpoint_store import TaskCheckpointStore
from agentlens.infra.ob.trace_write_authority import bind_trace_writer
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.service.diagnoser_retirement import _safe_row, digest
from agentlens.service.trace_deletion import _retire_task

SNAPSHOT = {"executor_revision": "1.4.0", "job": {"uuid": "job"}, "diagnosers": []}
OLD = datetime.now() - timedelta(days=1)


@pytest.fixture
def sf(request):
    if os.environ.get("AGENTLENS_TEST_DB_CONFIG_FILE"):
        engine = request.getfixturevalue("engine")
        factory = sessionmaker(engine)
        with factory() as s:
            s.execute(sa.delete(TaskModel))
            s.execute(sa.delete(TraceDeletionActivityModel))
            s.commit()
        try:
            yield factory
        finally:
            with factory() as s:
                s.execute(sa.delete(TaskModel))
                s.execute(sa.delete(TraceDeletionActivityModel))
                s.commit()
        return
    engine = sa.create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    metadata = sa.MetaData()
    for model in (TaskModel, TraceDeletionActivityModel):
        table = model.__table__.to_metadata(metadata)
        if "id" in table.c:
            table.c.id.type = sa.Integer()
    metadata.create_all(engine)
    yield sessionmaker(engine)
    engine.dispose()


def _insert(sf, uuid="task", *, status="running", worker="worker-1", attempt=1, **fields):
    with sf() as session:
        session.add(
            TaskModel(
                uuid=uuid,
                job_uuid="job",
                status=status,
                worker=worker,
                scheduled_at=OLD,
                started_at=OLD,
                attempt=attempt,
                msg="",
                execution_snapshot=fields.pop("execution_snapshot", deepcopy(SNAPSHOT)),
                gmt_create=OLD,
                gmt_modified=OLD,
                **fields,
            )
        )
        session.commit()


def _checkpoint(sf, uuid="task"):
    with sf() as session:
        return session.scalar(sa.select(TaskModel.task_checkpoint).where(TaskModel.uuid == uuid))


def _payload(*, task="task", worker="worker-1", attempt=1, completed=10):
    return build_checkpoint(
        CheckpointBinding(task, "1.4.0", canonical_digest(SNAPSHOT), "input", 100, 10),
        worker=worker,
        attempt=attempt,
        completed=completed,
        last_target_id="t-private-trace-id",
        saved_records=0,
        acc_state={},
        committed_at=OLD,
    )


def test_load_and_commit_require_the_current_running_attempt(sf):
    _insert(sf)
    store = TaskCheckpointStore(sf)
    snapshot = canonical_digest(SNAPSHOT)
    assert store.load("task", "worker-1", 1, snapshot) is None
    store.commit("task", "worker-1", 1, _payload())
    assert store.load("task", "worker-1", 1, snapshot) == _payload()
    for worker, attempt in (("worker-2", 1), ("worker-1", 2)):
        with pytest.raises(StaleCheckpointWriter):
            store.load("task", worker, attempt, snapshot)
        with pytest.raises(StaleCheckpointWriter):
            store.commit("task", worker, attempt, _payload(completed=20))
    with pytest.raises(StaleCheckpointWriter):
        store.commit("missing", "worker-1", 1, _payload(completed=20))
    assert _checkpoint(sf) == _payload()


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "pending", "worker": None},
        {"execution_snapshot": {**SNAPSHOT, "source_data_deleted": True}},
        {"execution_snapshot": None},
        {"execution_snapshot": {**SNAPSHOT, "executor_revision": "changed"}},
    ],
)
def test_commit_rejects_unowned_or_changed_tasks_without_writing(sf, fields):
    _insert(sf, **fields, task_checkpoint=_payload())
    with pytest.raises(StaleCheckpointWriter if "status" in fields else CheckpointSnapshotChanged):
        TaskCheckpointStore(sf).commit("task", "worker-1", 1, _payload(completed=20))
    assert _checkpoint(sf) == _payload()


def test_commit_is_monotonic_for_the_same_binding(sf):
    _insert(sf, task_checkpoint=_payload(completed=20))
    store = TaskCheckpointStore(sf)
    for completed in (10, 20):
        assert not store.commit("task", "worker-1", 1, _payload(completed=completed))
        assert _checkpoint(sf)["completed"] == 20
    store.commit("task", "worker-1", 1, _payload(completed=30))
    assert _checkpoint(sf)["completed"] == 30

    _insert(sf, "older", attempt=2, task_checkpoint=_payload(task="older", attempt=2))
    with pytest.raises(StaleCheckpointWriter):
        store.commit("older", "worker-1", 1, _payload(task="older", completed=60))
    assert _checkpoint(sf, "older")["owner"]["attempt"] == 2


@pytest.mark.parametrize("fields", [{"task": "other"}, {"worker": "other"}, {"attempt": 88}])
def test_store_checks_payload_identity_even_for_current_caller(sf, fields):
    _insert(sf, task_checkpoint=_payload(completed=20))
    with pytest.raises(ValueError):
        TaskCheckpointStore(sf).commit("task", "worker-1", 1, _payload(**fields))
    assert _checkpoint(sf) == _payload(completed=20)


def test_rejected_checkpoint_from_another_binding_is_overwritten(sf):
    copied = _payload(task="other", completed=60)
    _insert(sf, task_checkpoint=copied)
    TaskCheckpointStore(sf).commit("task", "worker-1", 1, _payload(completed=10))
    assert _checkpoint(sf) == _payload(completed=10)


def test_commit_locks_task_row_for_update_with_fresh_state():
    statements = []

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def scalar(self, statement):
            statements.append(statement)
            return None

        def rollback(self):
            pass

    with pytest.raises(StaleCheckpointWriter):
        TaskCheckpointStore(Session).commit("task", "worker-1", 1, _payload())
    assert "FOR UPDATE" in str(statements[0].compile(dialect=mysql.dialect()))
    assert statements[0].get_execution_options()["populate_existing"]


def test_revoked_trace_writer_propagates_without_writing(sf):
    _insert(sf)
    with bind_trace_writer("space", "revoked-writer"), pytest.raises(Conflict) as exc:
        TaskCheckpointStore(sf).commit("task", "worker-1", 1, _payload())
    assert str(exc.value) == "source_writer_revoked"
    assert _checkpoint(sf) is None


def test_start_returns_claimed_attempt_even_if_immediately_redispatched(sf):
    _insert(sf, status="dispatched", attempt=0)
    with sf() as session:

        @sa.event.listens_for(session, "after_commit")
        def redispatch(_):
            with sf() as replacement:
                tasks = TaskTable(replacement)
                tasks.defer_running("task", "worker-1", 1)
                assert tasks.cas_dispatch("task", "worker-1")
                assert tasks.cas_start_running("task", "worker-1").attempt == 2

        claimed = TaskTable(session).cas_start_running("task", "worker-1")
        assert claimed.attempt == 1
        with pytest.raises(StaleCheckpointWriter):
            TaskCheckpointStore(sf).commit("task", "worker-1", claimed.attempt, _payload())


def test_rescue_decision_cannot_requeue_newer_attempt_on_same_worker(sf):
    _insert(sf, task_checkpoint=_payload())
    with sf() as session:

        @sa.event.listens_for(session, "do_orm_execute")
        def replace_before_rescue(statement):
            if statement.is_update:
                session.connection().execute(sa.update(TaskModel).values(attempt=2))

        RescueLoop(
            task_table=TaskTable(session),
            heartbeat_table=SimpleNamespace(list_alive=lambda _: []),
            dispatch_timeout_sec=60,
            alive_threshold_sec=60,
            max_task_attempts=2,
        )._rescue_running_dead_worker()
        current = TaskTable(session).get_by_uuid("task")
        assert current.attempt == 2 and current.status.value == "running"


def test_terminal_transitions_clear_and_pending_rescues_keep_checkpoint(sf):
    cases = {
        "succeeded": {},
        "failed": {},
        "canceled": {"status": "pending", "worker": None},
        "restart-failed": {"attempt": 2},
        "restart-pending": {},
        "dead-failed": {"worker": "dead", "attempt": 2},
        "dead-pending": {"worker": "dead"},
        "dispatch-failed": {"status": "dispatched", "worker": "slow", "attempt": 2},
    }
    for uuid, fields in cases.items():
        fields = {"worker": "worker-1", **fields}
        if uuid.startswith("restart"):
            fields["worker"] = "restarted"
        _insert(sf, uuid, **fields, task_checkpoint=_payload())
    with sf() as session:
        tasks = TaskTable(session)
        assert tasks.mark_succeeded("succeeded", "worker-1", 1)
        assert tasks.mark_failed("failed", "worker-1", 1)
        assert tasks.cas_cancel("canceled")
        assert tasks.reset_orphaned_by_worker("restarted", max_task_attempts=2) == (1, 1)
        rescue = RescueLoop(
            task_table=tasks,
            heartbeat_table=SimpleNamespace(list_alive=lambda _: []),
            dispatch_timeout_sec=60,
            alive_threshold_sec=60,
            max_task_attempts=2,
        )
        rescue._rescue_dispatched_timeout()
        rescue._rescue_running_dead_worker()
    kept = {"restart-pending", "dead-pending"}
    with sf() as session:
        rows = {m.uuid: m for m in session.scalars(sa.select(TaskModel))}
        uncleared = sa.select(TaskModel.uuid).where(TaskModel.task_checkpoint.is_not(None))
        assert set(session.scalars(uncleared)) == kept
    for uuid, row in rows.items():
        assert row.status == ("pending" if uuid in kept else uuid.split("-")[-1])
        assert (row.task_checkpoint is not None) is (uuid in kept), uuid


def test_source_busy_deferrals_preserve_checkpoint(sf):
    _insert(sf, task_checkpoint=_payload())
    with sf() as session:
        tasks = TaskTable(session)
        tasks.defer_running("task", "worker-1", 1)
        assert tasks.cas_dispatch("task", "worker-2")
        tasks.defer_dispatched("task", "worker-2")
        assert tasks.cas_dispatch("task", "worker-3")
    assert _checkpoint(sf) == _payload()


def test_for_update_blocks_stale_writer_until_owner_changes(engine, session):
    factory = sessionmaker(engine)
    _insert(factory, task_checkpoint=_payload(completed=10))
    locked = threading.Event()
    errors: list[BaseException] = []
    elapsed: list[float] = []

    def hold_lock_and_replace():
        with factory() as s:
            row = s.scalar(sa.select(TaskModel).where(TaskModel.uuid == "task").with_for_update())
            assert row is not None
            locked.set()
            time.sleep(0.3)
            row.worker = "worker-2"
            row.attempt = 2
            s.commit()

    def stale_commit():
        locked.wait(timeout=5)
        t0 = time.monotonic()
        try:
            TaskCheckpointStore(factory).commit("task", "worker-1", 1, _payload(completed=20))
        except BaseException as exc:
            elapsed.append(time.monotonic() - t0)
            errors.append(exc)

    t1 = threading.Thread(target=hold_lock_and_replace)
    t2 = threading.Thread(target=stale_commit)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert len(errors) == 1 and isinstance(errors[0], StaleCheckpointWriter)
    assert elapsed and elapsed[0] >= 0.2
    assert _checkpoint(factory) == _payload(completed=10)


def test_trace_retirement_and_retirement_image_drop_checkpoint_trace_ids():
    task = TaskModel(
        uuid="task",
        execution_snapshot=deepcopy(SNAPSHOT),
        task_checkpoint=_payload(),
        stats=None,
        msg="",
    )
    _retire_task(task)
    assert task.task_checkpoint is None

    safe = _safe_row("tasks", {"uuid": "task", "task_checkpoint": _payload()})
    assert "task_checkpoint" not in safe
    assert safe["checkpoint_digest"] == digest(_payload())
    assert "t-private-trace-id" not in str(safe)
