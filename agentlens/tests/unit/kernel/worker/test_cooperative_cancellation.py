import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Integer, MetaData, create_engine, event

from agentlens.diagnoser.executors.llm.custom.executor import LlmCustomExecutor
from agentlens.domain.dataset import Dataset
from agentlens.domain.enums import DatasetType, DiagnoserMode, DiagnoserType, TaskStatus
from agentlens.domain.task import Task
from agentlens.infra.llm_judge import LLMJudge
from agentlens.infra.ob.engine import make_session_factory
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker import runner as runner_module
from agentlens.kernel.worker.runner import Runner
from agentlens.web.deps import get_task_table
from agentlens.web.errors import install_error_handlers
from agentlens.web.routes.task import router


@pytest.fixture
def sessions(tmp_path, request):
    if os.environ.get("AGENTLENS_TEST_DB_CONFIG_FILE"):
        database = request.getfixturevalue("session")
        yield make_session_factory(database.get_bind())
        return

    engine = create_engine(f"sqlite:///{tmp_path / 'tasks.db'}")

    @event.listens_for(engine, "connect")
    def setup_connection(dbapi_connection, _):
        dbapi_connection.create_function("concat", -1, lambda *parts: "".join(parts))

    metadata = MetaData()
    table = TaskModel.__table__.to_metadata(metadata)
    table.c.id.type = Integer()
    metadata.create_all(engine)
    yield make_session_factory(engine)
    engine.dispose()


@pytest.fixture
def client(sessions):
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(router)

    def table():
        with sessions() as session:
            yield TaskTable(session)

    app.dependency_overrides[get_task_table] = table
    with TestClient(app) as client:
        yield client


def seed(sessions, status=TaskStatus.DISPATCHED):
    now = datetime.now()
    with sessions() as session:
        TaskTable(session).insert(
            Task(
                uuid="task",
                job_uuid="job",
                status=status,
                worker="worker",
                scheduled_at=now,
                started_at=now if status == TaskStatus.RUNNING else None,
                finished_at=None,
                attempt=1 if status == TaskStatus.RUNNING else 0,
                msg="",
                gmt_create=now,
                gmt_modified=now,
                creator=None,
                modifier=None,
            )
        )


def test_stop_during_slow_judge_response(sessions, client, monkeypatch):
    seed(sessions)
    trace_ids = [f"trace-{index:03}" for index in range(100)]
    rows = [{"trace_id": trace_id} for trace_id in trace_ids]
    dataset = Dataset(
        uuid="dataset",
        space_uuid="space",
        agent_uuid="agent",
        name="Synthetic sample set",
        description="",
        type=DatasetType.SIGNOZ,
        spec={"runtime_type": "fixture", "query": {"table": "traces", "time_range": "1h"}},
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    spec = {"prompt": "Evaluate sample {{trace_id}}", "metrics": [{"name": "quality"}]}
    diagnoser = SimpleNamespace(
        uuid="diagnoser",
        name="Fixture Judge",
        version="v1",
        type=DiagnoserType.CUSTOM,
        mode=DiagnoserMode.LLM,
        spec=spec,
    )
    job = SimpleNamespace(
        uuid="job", space_uuid="space", dataset_uuid="dataset", diagnoser_uuids=["diagnoser"]
    )

    started, posted = [], []
    slow_call_started, release_slow_call = Event(), Event()

    def project(trace):
        started.append(trace.trace_id)
        return trace

    def transport(_request):
        posted.append("post")
        if len(posted) == 1:
            return httpx.Response(
                200,
                json={
                    "usage": {"prompt_tokens": 0, "completion_tokens": 7, "total_tokens": 7},
                    "choices": [
                        {
                            "message": {
                                "content": '{"metrics":[{"name":"quality","verdict":"bad",'
                                '"reason":"Synthetic defect"}]}'
                            }
                        }
                    ],
                },
            )
        slow_call_started.set()
        assert release_slow_call.wait(10)
        # This response normally triggers a retry and provides no usage.
        return httpx.Response(503)

    judge = LLMJudge(
        "https://judge.example.test/v1",
        "fixture-key",
        "slow-model",
        transport=httpx.MockTransport(transport),
        max_retries=2,
        backoff_sec=0,
    )
    executor = LlmCustomExecutor(spec, judge=judge)
    monkeypatch.setattr(runner_module, "project_trace", project)
    monkeypatch.setattr(runner_module.ExecutorRegistry, "create", lambda *_: executor)
    task_stats = Mock()
    records = Mock()
    with sessions() as session, ThreadPoolExecutor(max_workers=1) as pool:
        runner = Runner(
            task_table=TaskTable(session),
            job_table=SimpleNamespace(get_by_uuid=lambda _: job),
            dataset_table=SimpleNamespace(get_by_uuid=lambda _: dataset),
            diagnoser_table=SimpleNamespace(get_by_uuid=lambda _: diagnoser),
            trace_store=SimpleNamespace(
                read_trace_targets=lambda *_: (trace_ids, rows),
                read_trace_spans_batch_range=lambda _, ids, *_args: [
                    row for row in rows if row["trace_id"] in ids
                ],
            ),
            record_store=records,
            task_stats_store=task_stats,
            self_uuid="worker",
            session_factory=sessions,
        )
        monkeypatch.setattr(runner, "_runtime_spec", lambda _: spec)
        worker = pool.submit(runner._run_sync, "task")
        try:
            assert slow_call_started.wait(10)
            response = client.post("/api/v1/task/task/cancel")
            assert response.status_code == 200
            accepted = response.json()
            assert accepted["status"] == "running"
            assert accepted["cancel_requested_at"] is not None
            assert accepted["finished_at"] is None
            assert accepted["judge_usage"]["input_tokens"] == 0
            assert accepted["judge_usage"]["total_tokens"] == 7
            assert client.post("/api/v1/task/task/cancel").json() == accepted
            assert not judge._client.is_closed
        finally:
            release_slow_call.set()
        worker.result(timeout=10)

    completed = client.get("/api/v1/task/task").json()
    assert completed["status"] == "canceled"
    assert completed["finished_at"] is not None
    assert completed["cancel_requested_at"] == accepted["cancel_requested_at"]
    usage = completed["judge_usage"]
    assert usage["attempts"] == 2
    assert usage["input_tokens"] is None and usage["total_tokens"] is None
    assert usage["usage_known_attempts"]["input_tokens"] == 1
    assert usage["known_token_totals"]["input_tokens"] == 0
    assert usage["known_token_totals"]["total_tokens"] == 7
    assert client.post("/api/v1/task/task/cancel").json() == completed
    assert posted == ["post", "post"]
    assert started == trace_ids[:2]
    assert judge._client.is_closed
    assert not runner._executor_cache
    records.write_record.assert_called_once()
    task_stats.write_terminal_snapshots.assert_not_called()


@pytest.mark.parametrize("complete", ["mark_succeeded", "mark_failed"])
def test_concurrent_cancel_and_completion_have_one_terminal_winner(sessions, client, complete):
    seed(sessions, TaskStatus.RUNNING)
    start = Barrier(2)

    def finish():
        with sessions() as session:
            start.wait(timeout=5)
            return getattr(TaskTable(session), complete)("task", worker="worker", attempt=1)

    with ThreadPoolExecutor(max_workers=1) as pool:
        completion = pool.submit(finish)
        start.wait(timeout=5)
        response = client.post("/api/v1/task/task/cancel")
        finished_normally = completion.result(timeout=5)

    with sessions() as session:
        table = TaskTable(session)
        assert not table.finalize_cancellation("worker", uuid="task", attempt=2)
        assert table.finalize_cancellation("worker", uuid="task", attempt=1) != finished_normally
        current = table.get_by_uuid("task")
        normal_status = TaskStatus(complete.removeprefix("mark_"))
        assert current.status == (normal_status if finished_normally else TaskStatus.CANCELED)
        assert current.finished_at is not None
        assert response.status_code == (409 if finished_normally else 200)
        assert not table.mark_succeeded("task", "worker", 1)
        assert not table.mark_failed("task", "worker", 1)


@pytest.mark.parametrize("startup_recovery", [False, True])
@pytest.mark.parametrize("attempt_limit", [1, 2])
def test_recovery_finalizes_accepted_cancel_without_takeover(
    sessions, client, startup_recovery, attempt_limit
):
    seed(sessions, TaskStatus.RUNNING)
    assert client.post("/api/v1/task/task/cancel").status_code == 200
    with sessions() as session:
        tasks = TaskTable(session)
        tasks.defer_running("task", "worker", 1)
        assert tasks.get_by_uuid("task").status == TaskStatus.RUNNING
        if startup_recovery:
            assert tasks.reset_orphaned_by_worker("worker", max_task_attempts=attempt_limit) == (
                0,
                0,
            )
        else:
            RescueLoop(
                task_table=tasks,
                heartbeat_table=SimpleNamespace(list_alive=lambda _: []),
                dispatch_timeout_sec=5,
                alive_threshold_sec=5,
                max_task_attempts=attempt_limit,
            )._rescue_running_dead_worker()
        current = tasks.get_by_uuid("task")
        assert current.status == TaskStatus.CANCELED
        assert current.finished_at is not None
        assert current.attempt == 1
        assert not tasks.cas_dispatch("task", "replacement")
        assert not tasks.cas_start_running("task", "worker")
