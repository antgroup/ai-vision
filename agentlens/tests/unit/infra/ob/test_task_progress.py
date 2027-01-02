"""Only the current attempt may replace live progress."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import update

from agentlens.domain.task_progress import AttemptProgress
from agentlens.infra.ob.engine import make_session_factory
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from tests.unit.infra.ob.test_task_table import _make


def _running(table):
    task = _make()
    table.insert(task)
    assert table.cas_dispatch(task.uuid, "worker")
    assert table.cas_start_running(task.uuid, "worker")
    return task.uuid


def _sample(attempt=1, sequence=1):
    return AttemptProgress(
        attempt=attempt,
        sequence=sequence,
        updated_at_ms=1,
        elapsed_ms=9,
        stage="traces",
        stage_ms={"traces": 9},
        samples_done=0,
        samples_total=None,
        checks_done=0,
        checks_skipped=0,
        checks_total=None,
        recent_samples_per_second=0,
        evaluators=[],
        evaluator_work_ms=0,
    )


def test_progress_is_ordered_and_does_not_extend_task_lifetime(session, client):
    table = TaskTable(session)
    uuid = _running(table)
    path = f"/api/v1/task/{uuid}"
    assert client.get(path).json()["progress"] is None
    before = table.get_by_uuid(uuid)
    assert not table.publish_progress(uuid, "foreign", _sample())
    assert not table.publish_progress(uuid, "worker", _sample(attempt=2))
    for i in (1, 2, 10):
        assert table.publish_progress(uuid, "worker", _sample(sequence=i))
    for i in (10, 9, 1):
        assert not table.publish_progress(uuid, "worker", _sample(sequence=i))
    after = table.get_by_uuid(uuid)
    assert (
        after.gmt_modified == before.gmt_modified
        and after.msg == before.msg
        and after.stats is None
    )
    item = client.get(path).json()
    assert item["progress"]["sequence"] == 10 and item["progress"]["age_ms"] > 10000
    assert item["stats"] is None
    listing = client.get("/api/v1/tasks", params={"job_uuid": before.job_uuid})
    assert "progress" not in listing.json()["items"][0]
    assert not table.mark_failed(uuid, "worker", 0)
    assert table.mark_succeeded(uuid, "worker", 1, stats={"source": {"total": 100}})
    assert not table.publish_progress(uuid, "worker", _sample(sequence=11))
    final = client.get(path).json()
    assert final["progress"] is None and final["stats"]["source"]["total"] == 100
    assert table.get_by_uuid(uuid).attempt_progress is None


@pytest.mark.parametrize("defer", [False, True])
def test_previous_worker_with_same_id_cannot_republish(session, defer):
    table = TaskTable(session)
    uuid = _running(table)
    assert table.publish_progress(uuid, "worker", _sample())
    if defer:
        table.defer_running(uuid, "worker", 1)
    else:
        assert table.reset_orphaned_by_worker("worker") == (1, 0)
    assert table.get_by_uuid(uuid).attempt_progress is None
    assert table.cas_dispatch(uuid, "worker")
    assert table.cas_start_running(uuid, "worker")
    assert not table.publish_progress(uuid, "worker", _sample(sequence=100))
    assert table.publish_progress(uuid, "worker", _sample(attempt=2))
    assert table.mark_failed(uuid, "worker", 2)
    assert table.get_by_uuid(uuid).attempt_progress is None


def test_concurrent_publication_and_completion_leave_only_final_stats(session, engine):
    table = TaskTable(session)
    uuid = _running(table)
    sf = make_session_factory(engine)
    start = Barrier(3)

    def publish(i):
        with sf() as db:
            start.wait(timeout=5)
            return TaskTable(db).publish_progress(uuid, "worker", _sample(sequence=i))

    with ThreadPoolExecutor(max_workers=2) as pool:
        both = [pool.submit(publish, i) for i in (1, 2)]
        start.wait(timeout=5)
        assert table.mark_succeeded(uuid, "worker", 1, stats={"source": {"total": 7}})
        for future in both:
            future.result(timeout=5)
    with sf() as check:
        final = TaskTable(check).get_by_uuid(uuid)
        assert final.attempt_progress is None and final.stats["source"]["total"] == 7


@pytest.mark.parametrize(
    "change",
    [
        {"attempt": 2},
        {"version": 9},
        {"stage": "secret"},
        {"payload": "secret"},
        {"samples_done": 1},
        {"checks_done": 1},
        {"sequence": False},
        {"stage_ms": {}},
    ],
)
def test_corrupt_or_unrelated_progress_cannot_break_detail(session, client, change):
    table = TaskTable(session)
    uuid = _running(table)
    session.execute(
        update(TaskModel)
        .where(TaskModel.uuid == uuid)
        .values(attempt_progress={**_sample().model_dump(), **change})
    )
    session.commit()
    result = client.get(f"/api/v1/task/{uuid}")
    assert result.status_code == 200 and result.json()["progress"] is None
    assert "secret" not in result.text
