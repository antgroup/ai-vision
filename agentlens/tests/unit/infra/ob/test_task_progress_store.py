import time
from datetime import datetime

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from agentlens.domain.enums import TaskStatus
from agentlens.domain.task import Task
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.ob.task_progress import TaskProgressStore
from agentlens.utils.uuid_gen import new_task_uuid

WORKER = "h/i"


def _running(session) -> tuple[TaskTable, str]:
    table = TaskTable(session)
    uuid = new_task_uuid()
    table.insert(
        Task(
            uuid=uuid,
            job_uuid="j-abcdef01",
            status=TaskStatus.PENDING,
            worker=None,
            scheduled_at=datetime.now(),
            started_at=None,
            finished_at=None,
            attempt=0,
            msg="",
            gmt_create=None,
            gmt_modified=None,
            creator=None,
            modifier=None,
        )
    )
    assert table.cas_dispatch(uuid, WORKER)
    assert table.cas_start_running(uuid, WORKER)
    return table, uuid


def _store(session) -> TaskProgressStore:
    return TaskProgressStore(sessionmaker(bind=session.get_bind(), expire_on_commit=False))


def _fresh(session, table, uuid):
    session.rollback()
    return table.get_by_uuid(uuid, include_live_progress=True)


def test_only_task_detail_reads_progress_and_retired_rows_reject_writes():
    engine = create_engine("sqlite://")
    TaskModel.__table__.create(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions.begin() as session:
        session.add(
            TaskModel(
                id=1,
                uuid="task",
                job_uuid="job",
                status="running",
                worker=WORKER,
                attempt=1,
                scheduled_at=datetime.now(),
                live_progress={"seq": 1},
            )
        )
    with sessions() as session:
        table = TaskTable(session)
        row = session.get(TaskModel, 1)
        assert table.list_tasks()[0].live_progress is None
        assert "live_progress" in inspect(row).unloaded
        assert table.get_by_uuid("task", include_live_progress=True).live_progress == {"seq": 1}
        row.execution_snapshot = {"source_data_deleted": True}
        session.commit()
    assert TaskProgressStore(sessions).write("task", WORKER, 1, {"seq": 2}) is False


def test_progress_write_is_fenced_and_keeps_gmt_modified(session):
    table, uuid = _running(session)
    store = _store(session)
    before = _fresh(session, table, uuid).gmt_modified
    time.sleep(1.1)

    assert store.write(uuid, WORKER, 1, {"seq": 1}) is True
    row = _fresh(session, table, uuid)
    assert row.live_progress == {"seq": 1}
    assert row.gmt_modified == before

    assert store.write(uuid, "other-worker", 1, {"seq": 2}) is False
    assert store.write(uuid, WORKER, 0, {"seq": 2}) is False
    assert table.mark_succeeded(uuid, worker=WORKER, attempt=1)
    assert store.write(uuid, WORKER, 1, {"seq": 3}) is False
    assert _fresh(session, table, uuid).live_progress == {"seq": 1}


def test_progress_write_rejected_after_rescue_and_for_old_attempt(session):
    table, uuid = _running(session)
    store = _store(session)
    table.defer_running(uuid, WORKER, 1)
    assert store.write(uuid, WORKER, 1, {"seq": 1}) is False

    assert table.cas_dispatch(uuid, WORKER)
    assert table.cas_start_running(uuid, WORKER)
    assert store.write(uuid, WORKER, 1, {"seq": 9}) is False
    assert store.write(uuid, WORKER, 2, {"seq": 1}) is True


def test_start_clears_progress_and_terminal_fence_persists_snapshot(session):
    table, uuid = _running(session)
    store = _store(session)
    assert store.write(uuid, WORKER, 1, {"seq": 4})
    table.defer_running(uuid, WORKER, 1)
    assert table.cas_dispatch(uuid, WORKER)
    assert table.cas_start_running(uuid, WORKER)
    assert _fresh(session, table, uuid).live_progress is None

    final = {"seq": 2, "is_final": True}
    assert table.mark_failed(uuid, worker=WORKER, attempt=2, live_progress=final)
    row = _fresh(session, table, uuid)
    assert row.status == TaskStatus.FAILED
    assert row.live_progress == final
