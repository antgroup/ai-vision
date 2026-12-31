"""Exercise the public Task API and real /internal/execute Worker on an isolated SQL store."""

import asyncio
import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import httpx
import pytest
from sqlalchemy import event

from agentlens.diagnoser.executors.llm import base
from agentlens.domain.errors import Conflict
from agentlens.infra.llm_judge import LLMJudge
from agentlens.infra.ob.tables.heartbeat_table import HeartbeatTable
from agentlens.infra.ob.tables.model_connection_table import ModelConnectionTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.runtime import Runtime
from agentlens.kernel.worker import runner
from agentlens.web import deps
from agentlens.web.routes import internal


def _window_job(client, session):
    scope = {"space_uuid": "s", "agent_uuid": "a"}

    def create(resource, **body):
        response = client.post(f"/api/v1/{resource}", json=body)
        assert response.status_code == 201, response.text
        return response.json()["uuid"]

    model = create(
        "model-connection",
        space_uuid="s",
        name="slow",
        endpoint="https://judge.invalid/v1",
        model_name="fixture",
        api_key="fixture-only",
    )
    ModelConnectionTable(session).update_by_uuid(model, {"status": "available"})
    dataset = create(
        "dataset",
        **scope,
        name="synthetic",
        type="signoz",
        spec={
            "runtime_type": "codex",
            "query": {"table": "sample_trace", "limit": 100, "time_range": "1h"},
        },
    )
    check = create(
        "diagnoser",
        **scope,
        name="review",
        type="custom",
        mode="llm",
        version="v1",
        spec={
            "prompt": "Check {{trace_id}}",
            "metrics": [{"name": "quality"}],
            "model_connection_uuid": model,
            "classification_enabled": True,
            "classification_user_prompt": "Classify {{trace_id}}",
        },
    )
    return create(
        "job",
        **scope,
        name="review",
        trigger_type="manual",
        status="enabled",
        dataset_uuid=dataset,
        diagnoser_uuids=[check],
    )


def _reply(verdict, usage):
    metric = {"name": "quality", "verdict": verdict, "reason": "fixture"}
    message = {"content": json.dumps({"metrics": [metric]})}
    return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage})


def _interrupt_first_finish(monkeypatch, *, lost_ack):
    """Disconnect after the terminal UPDATE, or lose the reply to a successful COMMIT."""
    finish = TaskTable.finish_cancellation
    attempts = []

    def disconnect(connection):
        connection.connection.driver_connection.close()

    def lose_ack(session):
        raise ConnectionResetError("lost COMMIT reply")

    def interrupt(table, uuid, worker, attempt, *, commit=True):
        attempts.append((uuid, worker, attempt))
        if len(attempts) == 1:
            if lost_ack:
                event.listen(table.s, "after_commit", lose_ack, once=True)
            else:
                event.listen(table.s.connection(), "commit", disconnect, once=True)
        return finish(table, uuid, worker, attempt, commit=commit)

    monkeypatch.setattr(TaskTable, "finish_cancellation", interrupt)
    return attempts


@pytest.mark.parametrize(
    "scenario", ["retry", "timeout", "attribution", "takeover", "disconnect", "lost_ack"]
)
async def test_cancel_during_slow_window_model(
    app, client, session, signoz_inmem, api_token, monkeypatch, scenario
):
    # Each API read and Worker operation needs a fresh transaction while the call is blocked.
    app.dependency_overrides.pop(deps.get_session)
    settings = deps.get_settings()
    monkeypatch.setattr(settings, "worker_execute_concurrency", 1)
    monkeypatch.setattr(internal, "_EXECUTION_SEMAPHORE", None)
    monkeypatch.setattr(internal, "_EXECUTION_LIMIT", None)
    worker = settings.instance_uuid
    tasks = TaskTable(session)
    job = _window_job(client, session)
    samples = [f"sample-{i:03d}" for i in range(100)]
    signoz_inmem.seed(
        "sample_trace",
        [
            {"trace_id": key, "span_id": "turn", "name": "Turn", "kind": "SPAN_KIND_SERVER"}
            for key in samples
        ],
    )
    trigger = f"/api/v1/job/{job}/trigger"
    uid = client.post(trigger).json()["task_uuid"]
    assert tasks.cas_dispatch(uid, worker)
    path = f"/api/v1/task/{uid}"
    heartbeats = HeartbeatTable(session)
    rescue = RescueLoop(
        task_table=tasks,
        heartbeat_table=heartbeats,
        dispatch_timeout_sec=60,
        alive_threshold_sec=30,
    )
    finishes = None
    if scenario in {"disconnect", "lost_ack"}:
        heartbeats.upsert(settings.hostname, settings.ip)
        finishes = _interrupt_first_finish(monkeypatch, lost_ack=scenario == "lost_ack")
    slow, release = Event(), Event()
    calls, projected, judges = [], [], []
    project = runner.project_trace

    def observe_sample(trace):
        projected.append(trace.trace_id)
        return project(trace)

    def slow_model(request):
        calls.append(request.url.path)
        if len(calls) == 2:
            slow.set()
            assert release.wait(30)
            if scenario == "timeout":
                raise httpx.ReadTimeout("slow model timed out", request=request)
            if scenario == "retry":
                return httpx.Response(503, json={"usage": {"completion_tokens": 0}})
            return _reply("bad", {"completion_tokens": 0})
        return _reply("good", {"prompt_tokens": 7, "completion_tokens": 0})

    def judge(*args, **kwargs):
        instance = LLMJudge(*args, **kwargs, transport=httpx.MockTransport(slow_model))
        judges.append(instance)
        return instance

    monkeypatch.setattr(runner, "project_trace", observe_sample)
    monkeypatch.setattr(base, "LLMJudge", judge)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://worker",
        headers={"x-antmonitor-token": api_token},
    ) as api:

        async def dispatch(task_uuid):
            response = await api.post(
                "/internal/execute", json={"task_uuid": task_uuid, "fenced_token": 1}
            )
            return response.status_code

        assert await dispatch(uid) == 202
        try:
            assert await asyncio.to_thread(slow.wait, 10), client.get(path).text
            assert (await api.get(path)).json()["status"] == "running"
            accepted = await api.post(path + "/cancel")
            assert accepted.status_code == 202
            assert accepted.json()["status"] in {"cancel_requested", "canceling"}
            assert accepted.json()["finished_at"] is None
            async with asyncio.timeout(10):
                while (await api.get(path)).json()["status"] != "canceling":
                    await asyncio.sleep(0.05)
            replay = await api.post(path + "/cancel")
            assert replay.status_code == 202
            draining = replay.json()
            assert draining["status"] == "canceling"
            assert draining["judge_request_summary"]["unknown_attempts"] == 1
            assert tasks.count_assigned_by_workers([worker]) == {worker: 1}
            assert client.post(trigger).json()["task_uuid"] == uid
            assert await dispatch(uid) == 429
            assert not judges[0]._client.is_closed
            assert projected == samples[:2] and len(calls) == 2
            if finishes is not None:
                (execution,) = internal._RUNNING_EXECUTIONS
                await rescue.tick()
                assert not finishes
                assert (await api.get(path)).json()["finished_at"] is None
            if scenario == "takeover":
                await rescue.tick()
                recovered = (await api.get(path)).json()
                assert recovered["status"] == "canceled"
                assert recovered["judge_request_summary"]["unknown_attempts"] == 1
                assert not tasks.cas_dispatch(uid, "other")
        finally:
            release.set()
            await asyncio.wait_for(internal.drain_execute_tasks(), 10)

        assert projected == samples[:2] and len(calls) == 2
        assert judges[0]._client.is_closed
        if finishes is not None:
            # Rescue skips a healthy Worker, so the drained owner must settle its own Task.
            heartbeats.upsert(settings.hostname, settings.ip)
            await rescue.tick()
        # The previous capacity read predates the Worker's terminal commit. End that
        # read transaction before observing released slots under REPEATABLE READ.
        session.rollback()
        final = (await api.get(path)).json()
        assigned = tasks.count_assigned_by_workers([worker])[worker]
        assert (final["status"], assigned) == ("canceled", 0)
        assert final["finished_at"]
        if finishes is not None:
            await execution  # drain_execute_tasks collects exceptions from background tasks.
            assert finishes == [(uid, worker, 1)] * 2
            assert tasks.get_by_uuid(uid).msg.count("] canceled") == 1
        assert final["stats"] is None and final["attempt"] == 1
        assert "judge_request_ledger" not in final
        summary = final["judge_request_summary"]
        assert summary["reserved_slots"] == 2
        if scenario == "timeout":
            assert summary["response_confirmed_attempts"] == 1
            assert summary["unknown_attempts"] == summary["request_error_attempts"] == 1
            assert summary["output_tokens"] is None
            assert summary["usage_known_attempts"]["output_tokens"] == 1
        else:
            assert summary["response_confirmed_attempts"] == 2
            assert summary["output_tokens"] == 0
        assert summary["input_tokens"] is None
        assert summary["total_tokens"] is None
        assert summary["usage_known_attempts"]["input_tokens"] == 1
        assert summary["known_token_totals"]["input_tokens"] == 7
        assert (await api.post(path + "/cancel")).json() == final
        assert await dispatch(uid) == 202
        await internal.drain_execute_tasks()
        assert len(calls) == 2 and (await api.get(path)).json() == final
        assert not any(
            row["name"] == "task_stats"
            for row in signoz_inmem._tables[settings.diagnosis_record_table]
        )
        trend = "/api/v1/diagnosis-stats"
        assert (await api.get(trend, params={"job_uuid": job})).json()["tasks"] == []
        if scenario == "retry":
            # A fresh Task proves the slot is reusable and a complete batch can publish.
            next_uid = client.post(trigger).json()["task_uuid"]
            assert next_uid != uid and tasks.cas_dispatch(next_uid, worker)
            assert await dispatch(next_uid) == 202
            await asyncio.wait_for(internal.drain_execute_tasks(), 60)
            complete = (await api.get(f"/api/v1/task/{next_uid}")).json()
            assert complete["status"] == "succeeded" and projected[2:] == samples
            assert complete["judge_request_summary"]["response_confirmed_attempts"] == 100
            points = (await api.get(trend, params={"job_uuid": job})).json()["tasks"]
            assert [point["task_uuid"] for point in points] == [next_uid]
            assert points[0]["target_count"] == 100 and points[0]["global"]["score"] == 100
            params = {"job_uuid": job, "task_uuid": uid}
            assert (await api.get(trend, params=params)).json()["tasks"] == []


@pytest.mark.parametrize(
    "cancel,disconnect",
    [(False, False), (True, False), (True, True)],
    ids=["no-duplicate", "no-early-finish", "stale-finish-retry"],
)
async def test_rescued_runner_cannot_adopt_a_new_attempt_on_the_same_worker(
    app, client, session, signoz_inmem, monkeypatch, cancel, disconnect
):
    app.dependency_overrides.pop(deps.get_session)
    worker = deps.get_settings().instance_uuid
    tasks = TaskTable(session)
    job = _window_job(client, session)
    signoz_inmem.seed("sample_trace", [{"trace_id": "one", "span_id": "turn", "name": "Turn"}])
    uid = client.post(f"/api/v1/job/{job}/trigger").json()["task_uuid"]
    path = f"/api/v1/task/{uid}"
    assert tasks.cas_dispatch(uid, worker)

    started, resume, in_flight, reply = (Event() for _ in range(4))
    posts = []
    start = TaskTable.claim_running

    def pause_first_start(table, uuid, worker):
        claim = start(table, uuid, worker)
        if claim == 1:
            started.set()
            assert resume.wait(20)
        return claim

    def model(request):
        posts.append(request.url.path)
        if len(posts) == 1:
            in_flight.set()
            assert reply.wait(20)
        return _reply("good", {"total_tokens": 7})

    monkeypatch.setattr(TaskTable, "claim_running", pause_first_start)
    monkeypatch.setattr(
        base, "LLMJudge", lambda *a, **kw: LLMJudge(*a, **kw, transport=httpx.MockTransport(model))
    )
    # Run two production Workers with separate sessions and the same instance ID.
    collector = app.dependency_overrides[deps.get_antcollector_client]()
    dialect = app.dependency_overrides[deps.get_column_dialect]()

    def execute():
        return asyncio.create_task(internal._run_task(uid, signoz_inmem, collector, dialect))

    old = execute()
    workers = [old]
    try:
        assert await asyncio.to_thread(started.wait, 8)
        assert client.get(path).json()["attempt"] == 1
        await RescueLoop(
            task_table=tasks,
            heartbeat_table=HeartbeatTable(session),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
        ).tick()
        assert tasks.cas_dispatch(uid, worker)
        workers.append(execute())
        assert await asyncio.to_thread(in_flight.wait, 8)
        current = client.get(path).json()
        assert current["worker"] == worker and current["attempt"] == 2
        if cancel:
            assert client.post(path + "/cancel").status_code == 202
            async with asyncio.timeout(5):
                while client.get(path).json()["status"] != "canceling":
                    await asyncio.sleep(0.05)
        if disconnect:
            finishes = _interrupt_first_finish(monkeypatch, lost_ack=False)
        resume.set()
        await asyncio.wait_for(old, 8)
        if disconnect:
            assert finishes == [(uid, worker, 1)] * 2
        during = client.get(path).json()
        assert len(posts) == 1
        assert during["status"] == ("canceling" if cancel else "running")
        assert during["finished_at"] is None
        assert during["judge_request_summary"]["unknown_attempts"] == 1
    finally:
        resume.set()
        reply.set()
        await asyncio.wait_for(asyncio.gather(*workers), 10)

    final = client.get(path).json()
    assert final["attempt"] == 2 and final["finished_at"]
    assert final["status"] == ("canceled" if cancel else "succeeded")
    assert len(posts) == final["judge_request_summary"]["reserved_slots"] == 1
    assert final["judge_request_summary"]["total_tokens"] == 7


async def test_shutdown_hands_a_drained_cancellation_to_startup_recovery(
    app, client, session, signoz_inmem, monkeypatch
):
    settings = deps.get_settings()
    runtime = Runtime(settings, session_factory=deps._engine_factory())
    monkeypatch.setattr(internal, "get_runtime", lambda: runtime)
    deletion = Mock()
    deletion.writers.side_effect = Conflict("source_data_deleted")
    monkeypatch.setattr(internal, "get_native_trace_deletion", lambda: deletion)
    job = _window_job(client, session)
    uid = client.post(f"/api/v1/job/{job}/trigger").json()["task_uuid"]
    tasks = TaskTable(session)
    worker = settings.instance_uuid
    assert tasks.cas_dispatch(uid, worker)

    # Cancellation wins before the source-deleted failure can commit.
    fail = TaskTable.mark_failed

    def cancel_first(table, uuid, **kwargs):
        assert table.cas_cancel(uuid)
        return fail(table, uuid, **kwargs)

    retried, restored = Event(), Event()
    writes = []
    finish = TaskTable.finish_cancellation

    def unavailable(table, uuid, worker, attempt):
        writes.append((uuid, worker, attempt))
        if len(writes) > 1:
            retried.set()
        if not restored.is_set():
            raise ConnectionResetError("database unavailable")
        return finish(table, uuid, worker, attempt)

    monkeypatch.setattr(TaskTable, "mark_failed", cancel_first)
    monkeypatch.setattr(TaskTable, "finish_cancellation", unavailable)
    collector = app.dependency_overrides[deps.get_antcollector_client]()
    dialect = app.dependency_overrides[deps.get_column_dialect]()
    execution = asyncio.create_task(internal._run_task(uid, signoz_inmem, collector, dialect))
    try:
        assert await asyncio.to_thread(retried.wait, 5)
        assert not execution.done()
        await runtime.stop()
        await asyncio.wait_for(asyncio.shield(execution), 3)
    finally:
        restored.set()
        await asyncio.wait_for(execution, 10)

    assert set(writes) == {(uid, worker, 1)}
    session.rollback()
    assert tasks.get_by_uuid(uid).status.value == "cancel_requested"
    assert tasks.count_assigned_by_workers([worker]) == {worker: 1}
    tasks.reset_orphaned_by_worker(worker)
    assert tasks.get_by_uuid(uid).status.value == "canceled"
    assert tasks.count_assigned_by_workers([worker]) == {worker: 0}


@pytest.mark.parametrize("failure", ["superseded", "read_error", "source_busy", "source_deleted"])
def test_startup_exit_paths_only_target_the_claimed_attempt(failure, monkeypatch):
    tasks = Mock()
    tasks.claim_running.return_value = 1
    tasks.mark_failed.return_value = False
    deletion = None
    if failure == "source_deleted":
        tasks.get_by_uuid.side_effect = [
            SimpleNamespace(execution_snapshot={"job": {"space_uuid": "space"}}),
            SimpleNamespace(attempt=2),
        ]
        deletion = Mock()
        deletion.writers.side_effect = Conflict("source_data_deleted")
    elif failure == "read_error":
        tasks.get_by_uuid.side_effect = ValueError("private database detail")
    elif failure == "source_busy":
        tasks.get_by_uuid.side_effect = Conflict("source_busy")
    else:
        tasks.get_by_uuid.return_value = SimpleNamespace(uuid="task", attempt=2)

    stats = Mock()
    finish = Mock()
    monkeypatch.setattr(TaskTable, "finish_cancellation", finish)
    runner.Runner(
        task_table=tasks,
        job_table=None,
        dataset_table=None,
        diagnoser_table=None,
        trace_store=None,
        record_store=None,
        task_stats_store=stats,
        self_uuid="worker",
        session_factory=MagicMock(),
        trace_deletion=deletion,
    )._run_sync("task")

    if failure in {"source_deleted", "read_error"}:
        assert tasks.mark_failed.call_args.kwargs["attempt"] == 1
        assert "private" not in tasks.mark_failed.call_args.kwargs["msg_append"]
    else:
        tasks.mark_failed.assert_not_called()
    if failure == "source_busy":
        tasks.defer_running.assert_called_once_with("task", "worker", 1)
    finish.assert_called_once_with("task", "worker", 1)
    stats.write_terminal_snapshots.assert_not_called()
