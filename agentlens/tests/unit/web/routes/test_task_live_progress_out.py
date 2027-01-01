import copy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from agentlens.domain.enums import TaskStatus
from agentlens.kernel.worker.progress import TaskProgressTracker
from agentlens.web.routes.task import _out

UPDATED_AT = datetime(2026, 12, 31, 10, 0, 0)


def _payload(attempt=1, **overrides):
    tracker = TaskProgressTracker(
        store=None,
        task_uuid="t",
        worker="w",
        attempt=attempt,
        clock=lambda: 0.0,
        wall_clock=lambda: UPDATED_AT,
        start_thread=False,
    )
    tracker.set_evaluators(
        [
            SimpleNamespace(uuid=f"dg-{index}", name=f"Judge {index}", mode="llm")
            for index in range(2)
        ]
    )
    tracker.set_samples(scanned=100, total=100)
    payload = tracker._snapshot(0.0, is_final=False)
    payload.update(overrides)
    return payload


def _task(status=TaskStatus.RUNNING, attempt=1, live_progress=None, **fields):
    return SimpleNamespace(
        uuid="t",
        job_uuid="j",
        status=status,
        worker="w",
        scheduled_at=UPDATED_AT,
        started_at=UPDATED_AT,
        finished_at=None,
        attempt=attempt,
        msg="",
        stats=None,
        execution_snapshot=None,
        gmt_create=UPDATED_AT,
        gmt_modified=UPDATED_AT,
        live_progress=live_progress,
        **fields,
    )


def _detail(task, now=UPDATED_AT + timedelta(seconds=2)):
    return _out(task, include_live_progress=True, now=now)


@pytest.mark.parametrize(
    ("status", "exposed"),
    [
        (TaskStatus.RUNNING, True),
        (TaskStatus.SUCCEEDED, True),
        (TaskStatus.FAILED, True),
        (TaskStatus.PENDING, False),
        (TaskStatus.DISPATCHED, False),
        (TaskStatus.CANCELED, False),
    ],
)
def test_live_progress_visibility_by_status(status, exposed):
    out = _detail(_task(status, live_progress=_payload()))
    assert (out.live_progress is not None) is exposed
    assert out.live_progress_state == ("available" if exposed else "not_enabled")
    assert out.server_time is not None


def test_live_progress_hidden_for_other_attempt_and_list_path():
    stale_attempt = _detail(_task(attempt=2, live_progress=_payload(attempt=1)))
    assert stale_attempt.live_progress is None
    assert stale_attempt.live_progress_state == "not_enabled"

    listed = _out(_task(live_progress=_payload()))
    assert listed.live_progress is None
    assert listed.live_progress_state == "not_enabled"
    assert listed.server_time is None


def test_retired_task_hides_cached_progress():
    task = _task(live_progress=_payload())
    task.execution_snapshot = {"source_data_deleted": True}
    out = _detail(task)
    assert out.source_data_deleted
    assert out.live_progress is None
    assert out.live_progress_state == "not_enabled"


def _oversized():
    payload = _payload()
    payload["evaluators"] = [
        {**payload["evaluators"][0], "name": "x" * 128, "diagnoser_uuid": f"dg-{index}"}
        for index in range(64)
    ]
    payload["evaluators"][0]["mode"] = "m" * 30_000
    return payload


def _with_forbidden_key():
    payload = _payload()
    payload["checks"]["good"] = 3
    return payload


@pytest.mark.parametrize(
    "raw",
    [
        {"schema_version": 1},
        _payload(schema_version=2),
        _payload(active_stage="unknown"),
        _payload(seq=-1),
        _payload(score=0.9),
        _payload(updated_at="2026-12-31T10:00:00+08:00"),
        _payload(updated_at="20261231T100000"),
        _payload(started_at="20261231T100000"),
        _with_forbidden_key(),
        _oversized(),
    ],
)
def test_invalid_live_progress_is_unavailable(raw):
    out = _detail(_task(live_progress=raw))
    assert out.live_progress is None
    assert out.live_progress_state == "unavailable"


def test_task_without_live_progress_is_not_enabled():
    out = _detail(_task())
    assert out.live_progress is None
    assert out.live_progress_state == "not_enabled"


def test_staleness_uses_server_clock_and_running_status_only():
    now = UPDATED_AT + timedelta(seconds=20)
    running = _detail(_task(live_progress=_payload()), now=now).live_progress
    assert running.stale_after_ms == 15000
    assert running.age_ms == 20000
    assert running.is_stale is True

    final = _payload(is_final=True)
    succeeded = _detail(_task(TaskStatus.SUCCEEDED, live_progress=final), now=now).live_progress
    assert succeeded.age_ms == 20000
    assert succeeded.is_stale is False

    future = _detail(_task(live_progress=_payload()), now=UPDATED_AT - timedelta(seconds=5))
    assert future.live_progress.age_ms == 0
    assert future.live_progress.is_stale is False


def test_server_time_and_progress_timestamps_carry_offset():
    body = _detail(_task(live_progress=_payload())).model_dump(mode="json")
    for value in (
        body["server_time"],
        body["live_progress"]["updated_at"],
        body["live_progress"]["started_at"],
    ):
        assert datetime.fromisoformat(value).utcoffset() is not None
    assert "good" not in body["live_progress"]["checks"]
    assert body["live_progress"]["checks"]["planned"] == 200


def test_payload_fixture_is_not_mutated_by_exposure():
    raw = _payload()
    before = copy.deepcopy(raw)
    _detail(_task(live_progress=raw))
    assert raw == before
