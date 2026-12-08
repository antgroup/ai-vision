import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

import agentlens.diagnoser  # noqa: F401 — auto-register executors
from agentlens.domain.errors import Conflict
from agentlens.kernel.master.dispatch_loop import DispatchLoop
from agentlens.web.errors import install_error_handlers


def test_execute_requires_task_uuid(client):
    r = client.post("/internal/execute", json={"fenced_token": 1})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_run_task_closes_its_session(monkeypatch):
    from agentlens.web.routes import internal

    session = MagicMock()
    runner = SimpleNamespace(run=AsyncMock())
    monkeypatch.setattr(internal, "_engine_factory", lambda: lambda: session)
    monkeypatch.setattr(internal, "_make_runner", lambda *_args: runner)

    await internal._run_task("t-1", MagicMock(), MagicMock(), MagicMock())

    runner.run.assert_awaited_once_with("t-1")
    session.close.assert_called_once_with()


def test_execute_accepts_valid_payload(client, session, signoz_inmem):
    from datetime import datetime

    from agentlens.domain.dataset import Dataset
    from agentlens.domain.diagnoser import Diagnoser
    from agentlens.domain.enums import (
        DatasetType,
        DiagnoserMode,
        DiagnoserType,
        JobStatus,
        JobTriggerType,
        TaskStatus,
    )
    from agentlens.domain.job import Job
    from agentlens.domain.task import Task
    from agentlens.infra.ob.tables.dataset_table import DatasetTable
    from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
    from agentlens.infra.ob.tables.job_table import JobTable
    from agentlens.infra.ob.tables.task_table import TaskTable
    from agentlens.utils.uuid_gen import (
        new_dataset_uuid,
        new_diagnoser_uuid,
        new_job_uuid,
        new_task_uuid,
    )

    diag = Diagnoser(
        uuid=new_diagnoser_uuid(),
        space_uuid="s",
        agent_uuid="A",
        name="test-fixed",
        description="",
        type=DiagnoserType.BUILTIN,
        mode=DiagnoserMode.RULE,
        spec={"executor": "test_fixed", "metrics": [{"name": "quality"}]},
        version="v1",
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    DiagnoserTable(session).insert(diag)
    ds = Dataset(
        uuid=new_dataset_uuid(),
        space_uuid="s",
        agent_uuid="A",
        name="ds",
        description="",
        type=DatasetType.SIGNOZ,
        spec={
            "runtime_type": "custom-runtime",
            "query": {"table": "trace", "where": "`agent_uuid` = 'A'"},
        },
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    DatasetTable(session).insert(ds)
    job = Job(
        uuid=new_job_uuid(),
        space_uuid="s",
        agent_uuid="A",
        name="j",
        description="",
        trigger_type=JobTriggerType.MANUAL,
        schedule_cron=None,
        status=JobStatus.ENABLED,
        dataset_uuid=ds.uuid,
        diagnoser_uuids=[diag.uuid],
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    JobTable(session).insert(job)
    task = Task(
        uuid=new_task_uuid(),
        job_uuid=job.uuid,
        status=TaskStatus.DISPATCHED,
        worker="test-host/127.0.0.1",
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
    TaskTable(session).insert(task)

    r = client.post("/internal/execute", json={"task_uuid": task.uuid, "fenced_token": 1})
    assert r.status_code == 202

    time.sleep(0.5)
    f = TaskTable(session).get_by_uuid(task.uuid)
    assert f.status == TaskStatus.SUCCEEDED


def test_notify_returns_200(client):
    r = client.post("/internal/notify", json={"task_uuid": "t-x"})
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_notifications_acknowledge_and_coalesce_during_worker_handoff(monkeypatch):
    from agentlens.web.routes import internal

    handoff_started = asyncio.Event()
    release_handoff = asyncio.Event()
    followup_handoff = asyncio.Event()
    scans = asyncio.Queue()
    event_loop = asyncio.get_running_loop()
    batches = iter([["t-first"], ["t-next"]])

    def scan_pending(_local_slots):
        event_loop.call_soon_threadsafe(scans.put_nowait, None)
        return ["worker"], next(batches, []), {}

    async def push_execute(_worker, task_uuid, _fenced_token):
        if task_uuid == "t-first":
            handoff_started.set()
            await release_handoff.wait()
        else:
            followup_handoff.set()
        return True

    push = AsyncMock(side_effect=push_execute)
    dispatch = DispatchLoop(
        task_table=SimpleNamespace(s=MagicMock(), cas_dispatch=MagicMock(return_value=True)),
        heartbeat_table=None,
        notify=SimpleNamespace(push_execute=push),
        self_uuid="master",
        fenced_token_provider=lambda: 7,
        interval_sec=60,
    )
    monkeypatch.setattr(dispatch, "_scan_pending", scan_pending)
    monkeypatch.setattr(
        internal, "get_runtime", lambda: SimpleNamespace(master=SimpleNamespace(dispatch=dispatch))
    )
    app = FastAPI()
    app.include_router(internal.router)

    runner = asyncio.create_task(dispatch.run())
    try:
        await asyncio.wait_for(handoff_started.wait(), timeout=2)
        assert scans.get_nowait() is None
        task_ids = [f"t-notify-{n}" for n in range(12)]
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            responses = await asyncio.wait_for(
                asyncio.gather(
                    *[
                        client.post("/internal/notify", json={"task_uuid": task_uuid})
                        for task_uuid in task_ids
                    ]
                ),
                timeout=1,
            )
        assert [response.status_code for response in responses] == [200] * len(task_ids)
        assert [response.json() for response in responses] == [
            {"status": "noted", "task_uuid": task_uuid} for task_uuid in task_ids
        ]
        assert scans.empty()

        release_handoff.set()
        await asyncio.wait_for(scans.get(), timeout=2)
        await asyncio.wait_for(followup_handoff.wait(), timeout=2)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(scans.get(), timeout=0.05)
        assert [call.args[1] for call in push.await_args_list] == ["t-first", "t-next"]
    finally:
        release_handoff.set()
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.parametrize(
    ("conflict", "status", "code", "retry_after"),
    [
        ("source_busy", 409, "source_busy", "1"),
        ("trace_not_deletable", 409, "trace_not_deletable", None),
        ("unexpected storage details", 503, "external_unavailable", None),
    ],
)
def test_trace_deletion_returns_only_known_conflict_codes(
    monkeypatch, conflict, status, code, retry_after
):
    from agentlens.web.routes import internal

    app = FastAPI()
    install_error_handlers(app)
    app.include_router(internal.router)
    app.dependency_overrides[internal.get_signoz_client] = lambda: None
    app.dependency_overrides[internal.get_column_dialect] = lambda: None
    monkeypatch.setattr(internal, "get_settings", lambda: SimpleNamespace(signoz_org_id="org"))
    monkeypatch.setattr(
        internal,
        "get_native_trace_deletion",
        lambda: SimpleNamespace(prepare_copies=MagicMock(side_effect=Conflict(conflict))),
    )

    with TestClient(app) as client:
        response = client.post(
            "/internal/trace-deletion/prepare",
            json={
                "org_id": "org",
                "space_id": "space",
                "agent_id": "agent",
                "request_id": "request",
                "sources": [{"trace_id": "a" * 32, "source_id": "incarnation"}],
            },
        )

    assert response.status_code == status
    assert response.json()["code"] == code
    assert response.headers.get("Retry-After") == retry_after
    assert "unexpected storage details" not in response.text


def test_trace_deletion_uses_explicit_receipt_batches_and_reports_task_progress(monkeypatch):
    from agentlens.web.routes import internal

    app = FastAPI()
    install_error_handlers(app)
    app.include_router(internal.router)
    app.dependency_overrides[internal.get_signoz_client] = lambda: None
    app.dependency_overrides[internal.get_column_dialect] = lambda: None
    monkeypatch.setattr(internal, "get_settings", lambda: SimpleNamespace(signoz_org_id="org"))
    deletion = MagicMock()
    deletion.withdraw_copies.side_effect = [False, True]
    monkeypatch.setattr(internal, "get_native_trace_deletion", lambda: deletion)

    scope = {
        "org_id": "org",
        "space_id": "space",
        "agent_id": "agent",
        "request_id": "request",
        "sources": [{"trace_id": "a" * 32, "source_id": "incarnation"}],
    }
    receipt = {
        "receipt_uuid": "1" * 32,
        "dataset_uuid": "2" * 32,
        "job_uuid": "3" * 32,
        "task_uuid": "4" * 32,
        "agent_uuid": "agent",
    }
    path = "/internal/trace-deletion/"
    with TestClient(app) as client:
        for action in ("validate-receipts", "withdraw-receipts"):
            assert client.post(path + action, json=scope).status_code == 422
            response = client.post(path + action, json={**scope, "quick_run_receipts": [receipt]})
            assert response.status_code == 200
            assert response.json() == {"status": "ok"}
        assert (
            client.post(
                path + "withdraw-receipts", json={**scope, "quick_run_receipts": [receipt] * 251}
            ).status_code
            == 422
        )
        assert (
            client.post(path + "withdraw", json={**scope, "quick_run_receipts": []}).status_code
            == 422
        )
        assert client.post(path + "withdraw", json=scope).json() == {"status": "pending"}
        assert client.post(path + "withdraw", json=scope).json() == {"status": "ok"}

    manifest = [internal.NativeTraceSource("org", "space", "agent", "a" * 32, "incarnation")]
    associations = [internal.QuickRunReceiptAssociation(**receipt)]
    deletion.validate_receipts.assert_called_once_with("request", manifest, associations)
    deletion.withdraw_receipts.assert_called_once_with("request", manifest, associations)
