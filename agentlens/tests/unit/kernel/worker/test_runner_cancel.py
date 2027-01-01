"""Offline cooperative-cancellation contract of the Runner.

100 synthetic Traces, one LLM diagnoser and a slow fake model behind
``httpx.MockTransport``. The Runner and FastAPI routes share a SQLite database
through independent sessions. The tests control interleavings, not database locks.
"""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, update
from sqlalchemy.pool import StaticPool

from agentlens.diagnoser.executors.llm.custom.executor import LlmCustomExecutor
from agentlens.diagnoser.registry import ExecutorRegistry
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
from agentlens.domain.errors import Conflict
from agentlens.domain.job import Job
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.llm_judge import LLMJudge
from agentlens.infra.llm_judge.attempts import AttemptCanceled
from agentlens.infra.ob.engine import make_session_factory
from agentlens.infra.ob.models import TaskModel, TraceDeletionActivityModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.ob.trace_write_authority import bind_trace_writer
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker.cancel_signal import CancelSignal
from agentlens.kernel.worker.runner import Runner
from agentlens.service.task_stats_store import TaskStatsStore
from agentlens.web.deps import get_task_table
from agentlens.web.errors import install_error_handlers
from agentlens.web.routes.task import router
from tests.unit.diagnoser.projection_factory import trace_from_dict

WORKER = "worker-1"
SAMPLES = 100


@pytest.fixture
def sessions():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def configure(conn, _record):
        conn.create_function("concat", -1, lambda *args: "".join(map(str, args)))

    TaskModel.__table__.create(engine)
    TraceDeletionActivityModel.__table__.create(engine)
    factory = make_session_factory(engine)
    with factory.begin() as session:
        session.add(
            TaskModel(
                id=1,
                uuid="t-cancel",
                job_uuid="j-cancel",
                status="dispatched",
                worker=WORKER,
                scheduled_at=datetime(2026, 12, 31, 10),
            )
        )
    yield factory
    engine.dispose()


@pytest.fixture
def client(sessions):
    app = FastAPI()
    app.include_router(router)
    install_error_handlers(app)

    def table():
        with sessions() as session:
            yield TaskTable(session)

    app.dependency_overrides[get_task_table] = table
    with TestClient(app) as client:
        yield client


class _Model:
    """Slow fake model; one request may be held until the test releases it."""

    def __init__(self, *, hold_at=None):
        self.hold_at = hold_at
        self.timeout = False
        self.held = threading.Event()
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.prompts = []

    def __call__(self, request):
        request.extensions["trace"](
            "http11.receive_response_headers.started", {"request": SimpleNamespace(method=b"POST")}
        )
        prompt = json.loads(request.content)["messages"][1]["content"]
        with self.lock:
            self.prompts.append(prompt)
            count = len(self.prompts)
        if count == self.hold_at:
            self.held.set()
            assert self.release.wait(5)
            if self.timeout:
                raise httpx.ReadTimeout("slow model")
        content = json.dumps({"metrics": [{"name": "quality", "verdict": "bad", "reason": "r"}]})
        usage = {"prompt_tokens": 10, "completion_tokens": 0, "total_tokens": 10}
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}], "usage": usage}
        )

    def traces_started(self):
        return [p.split("Review ", 1)[1].split("\n", 1)[0] for p in self.prompts]


class _Traces:
    def __init__(self, on_read=None):
        self.on_read = on_read

    def read_trace_targets(self, _spec, _fields, _span_names):
        if self.on_read:
            self.on_read()
        return [f"trace-{i:03d}" for i in range(SAMPLES)], []

    def read_trace_spans_batch_range(self, _spec, ids, _start, _end):
        return [{"trace_id": tid, "start_time_unix_nano": "1"} for tid in ids]


def _definitions():
    now = datetime.now()
    diagnoser = Diagnoser(
        uuid="dg-llm",
        space_uuid="s",
        agent_uuid="A",
        name="slow-llm",
        description="",
        type=DiagnoserType.CUSTOM,
        mode=DiagnoserMode.LLM,
        spec={"prompt": "Review {{trace_id}}", "metrics": [{"name": "quality"}]},
        version="v1",
        gmt_create=now,
        gmt_modified=now,
        creator=None,
        modifier=None,
    )
    dataset = Dataset(
        uuid="ds-1",
        space_uuid="s",
        agent_uuid="A",
        name="ds",
        description="",
        type=DatasetType.SIGNOZ,
        spec={
            "runtime_type": "custom-runtime",
            "query": {"table": "trace", "where": "`agent_uuid` = 'A'", "time_offset": ""},
        },
        gmt_create=now,
        gmt_modified=now,
        creator=None,
        modifier=None,
    )
    job = Job(
        uuid="j-cancel",
        space_uuid="s",
        agent_uuid="A",
        name="job",
        description="",
        trigger_type=JobTriggerType.MANUAL,
        schedule_cron=None,
        status=JobStatus.ENABLED,
        dataset_uuid=dataset.uuid,
        diagnoser_uuids=[diagnoser.uuid],
        gmt_create=now,
        gmt_modified=now,
        creator=None,
        modifier=None,
        spec={"save_badcase_only": False},
    )
    return job, dataset, diagnoser


@pytest.fixture
def world(monkeypatch, sessions):
    model = _Model()
    executors = []

    def create(_mode, _name, spec):
        judge = LLMJudge("https://model.test/v1", "k", "m", transport=httpx.MockTransport(model))
        executors.append(LlmCustomExecutor(spec, judge=judge))
        return executors[-1]

    monkeypatch.setattr(ExecutorRegistry, "create", staticmethod(create))
    monkeypatch.setattr("agentlens.kernel.worker.runner._cancel_poll_interval", lambda: 0)

    started = []

    def project(trace):
        started.append(trace.trace_id)
        projection = trace_from_dict(
            {
                "trace_id": trace.trace_id,
                "runtime_type": "codex",
                "timestamp": "2026-12-31T10:00:00",
                "user_query": "q",
                "agent_output": "a",
                "outcome": {"total_latency_ms": 0},
            }
        ).projection
        return trace.with_projection(projection)

    monkeypatch.setattr("agentlens.kernel.worker.runner.project_trace", project)
    job, dataset, diagnoser = _definitions()
    records, rows = [], {}
    stats = TaskStatsStore(
        InMemorySignozClient(rows), InMemoryAntcollectorClient(rows), table="agentlens_trace"
    )

    def request_cancel():
        with sessions() as session:
            return TaskTable(session).request_cancel("t-cancel")

    def task():
        with sessions() as session:
            return TaskTable(session).get_by_uuid("t-cancel")

    runner_session = sessions()

    def make_runner(traces=None, *, worker=WORKER, session=runner_session):
        return Runner(
            task_table=TaskTable(session),
            job_table=SimpleNamespace(get_by_uuid=lambda _u: job),
            dataset_table=SimpleNamespace(get_by_uuid=lambda _u: dataset),
            diagnoser_table=SimpleNamespace(get_by_uuid=lambda _u: diagnoser),
            trace_store=traces or _Traces(),
            record_store=SimpleNamespace(write_record=lambda r, **_k: records.append(r)),
            task_stats_store=stats,
            self_uuid=worker,
            session_factory=sessions,
        )

    yield SimpleNamespace(
        task=task,
        request_cancel=request_cancel,
        sessions=sessions,
        model=model,
        started=started,
        executors=executors,
        records=records,
        statuses=lambda: [row["attributes.status"] for row in rows.get("agentlens_trace", [])],
        successful=lambda: stats.query_succeeded(job_uuid="j-cancel", task_uuid="t-cancel"),
        make_runner=make_runner,
    )
    runner_session.close()


def _run_in_thread(runner):
    thread = threading.Thread(target=runner._run_sync, args=("t-cancel",))
    thread.start()
    return thread


@pytest.mark.parametrize("timeout", [False, True])
def test_100_samples_cancel_after_ack_starts_no_new_samples_or_attempts(world, client, timeout):
    world.model.timeout = timeout
    world.model.hold_at = 5
    runner = world.make_runner()
    thread = _run_in_thread(runner)
    assert world.model.held.wait(5)

    path = "/api/v1/task/t-cancel"
    history = "/api/v1/tasks?job_uuid=j-cancel"
    try:
        accepted = client.post(f"{path}/cancel")
        assert accepted.status_code == 202
        assert accepted.json()["status"] == "canceling"
        assert accepted.json()["cancel_acknowledged_at"] is None
        assert client.post(f"{path}/cancel").json() == accepted.json()
        assert client.delete(path).status_code == 409
        assert client.get(history).json()["items"] == [accepted.json()]
        assert runner._cancel.is_set()
        acknowledged = client.get(path).json()
        assert acknowledged["cancel_acknowledged_at"] is not None
        usage = acknowledged["usage_summary"]
        assert usage["final"] is False
        assert usage["attempted_requests"] == 5
        assert usage["total_tokens"] is None
        assert usage["known_token_totals"]["total_tokens"] == 40
        with world.sessions() as session:
            assert TaskTable(session).count_assigned_by_workers([WORKER]) == {WORKER: 1}
    finally:
        world.model.release.set()
    thread.join(10)
    assert not thread.is_alive()

    task = world.task()
    started = world.model.traces_started()
    assert len(started) == 5
    assert started == [f"trace-{i:03d}" for i in range(5)]
    assert world.started == started
    # The sample in flight at acknowledgment is discarded: no record for trace-004.
    assert sorted(r.target_id for r in world.records) == started[:4]
    assert task.status == TaskStatus.CANCELED
    assert task.cancel_acknowledged_at is not None
    assert task.cancel_acknowledged_at >= task.cancel_requested_at
    assert task.usage_summary["final"] is True
    assert task.usage_summary["attempted_requests"] == 5
    assert task.usage_summary["request_error_attempts"] == int(timeout)
    assert task.usage_summary["total_tokens"] == (None if timeout else 50)
    assert task.usage_summary["output_tokens"] == (None if timeout else 0)
    assert task.usage_summary["known_token_totals"]["total_tokens"] == (40 if timeout else 50)
    stopped = client.post(f"{path}/cancel")
    assert stopped.status_code == 200
    assert stopped.json()["status"] == "canceled"
    assert client.get(history).json()["items"] == [stopped.json()]
    assert runner.tasks.count_assigned_by_workers([WORKER]) == {WORKER: 0}
    assert world.statuses() == ["canceled"]
    assert world.successful() == []


def test_cancel_after_last_sample_before_mark_succeeded_ends_canceled_and_writes_no_succeeded_stats(
    world, monkeypatch
):
    runner = world.make_runner()
    complete = runner.tasks.mark_succeeded

    def cancel_then_complete(*args, **kwargs):
        world.request_cancel()
        return complete(*args, **kwargs)

    monkeypatch.setattr(runner.tasks, "mark_succeeded", cancel_then_complete)
    runner._run_sync("t-cancel")

    assert len(world.model.prompts) == SAMPLES
    assert world.task().status == TaskStatus.CANCELED
    assert world.statuses() == ["canceled"]
    assert world.successful() == []
    assert world.task().usage_summary["attempted_requests"] == SAMPLES


def test_mark_failed_path_while_canceling_ends_canceled(world):
    def cancel_then_fail():
        world.request_cancel()
        raise RuntimeError("source read failed")

    world.make_runner(_Traces(on_read=cancel_then_fail))._run_sync("t-cancel")

    assert world.task().status == TaskStatus.CANCELED
    assert world.model.prompts == []
    assert world.task().usage_summary["attempted_requests"] == 0
    assert world.task().usage_summary["total_tokens"] is None


def test_cancel_before_any_executor_finalizes_zero_usage(world, monkeypatch):
    runner = world.make_runner()
    start = runner.tasks.cas_start_running

    def start_then_cancel(*args, **kwargs):
        started = start(*args, **kwargs)
        world.request_cancel()
        return started

    monkeypatch.setattr(runner.tasks, "cas_start_running", start_then_cancel)
    runner._run_sync("t-cancel")

    task = world.task()
    assert task.status == TaskStatus.CANCELED
    assert world.executors == []
    assert task.usage_summary["final"] is True
    assert task.usage_summary["attempted_requests"] == 0


def test_source_busy_while_canceling_ends_canceled(world):
    def cancel_then_busy():
        world.request_cancel()
        raise Conflict("source_busy")

    world.make_runner(_Traces(on_read=cancel_then_busy))._run_sync("t-cancel")

    assert world.task().status == TaskStatus.CANCELED
    assert world.task().worker == WORKER


@pytest.mark.parametrize("cancel_first", [False, True])
def test_revoked_writer_releases_slot_even_when_cancel_arrives_after_exit(
    world, client, cancel_first
):
    def revoke():
        if cancel_first:
            assert client.post("/api/v1/task/t-cancel/cancel").status_code == 202
        raise Conflict("source_writer_revoked")

    runner = world.make_runner(_Traces(on_read=revoke))
    runner._run_sync("t-cancel")

    response = client.post("/api/v1/task/t-cancel/cancel")
    assert response.status_code == (200 if cancel_first else 409)
    assert world.task().status == (TaskStatus.CANCELED if cancel_first else TaskStatus.FAILED)
    assert runner.tasks.count_assigned_by_workers([WORKER]) == {WORKER: 0}
    assert world.task().stats is None
    assert world.statuses() == []


def test_revoked_writer_closes_canceling_without_publishing_stats(world):
    with world.sessions.begin() as session:
        session.add(
            TraceDeletionActivityModel(
                space_uuid="s",
                uuid="expired",
                agent_uuid="A",
                phase="writer",
                lease_until=datetime(2000, 1, 1),
            )
        )
    runner = world.make_runner(_Traces(on_read=world.request_cancel))
    with bind_trace_writer("s", "expired"):
        runner._run_sync("t-cancel")

    assert world.task().status == TaskStatus.CANCELED
    assert world.task().stats is None
    assert world.statuses() == []
    assert runner.tasks.count_assigned_by_workers([WORKER]) == {WORKER: 0}


def test_executors_closed_after_cancel(world):
    world.model.hold_at = 2
    runner = world.make_runner()
    thread = _run_in_thread(runner)
    assert world.model.held.wait(5)
    world.request_cancel()
    world.model.release.set()
    thread.join(10)

    assert world.task().status == TaskStatus.CANCELED
    assert world.executors and all(e._judge is None for e in world.executors)
    assert runner._executor_cache == {}
    assert runner._cancel is None


def test_uncanceled_run_succeeds_with_final_usage(world, client):
    world.make_runner()._run_sync("t-cancel")

    task = world.task()
    assert task.status == TaskStatus.SUCCEEDED
    assert task.cancel_acknowledged_at is None
    assert len(world.records) == SAMPLES
    assert task.usage_summary["final"] is True
    assert task.usage_summary["attempted_requests"] == SAMPLES
    assert world.statuses() == ["succeeded"]
    assert len(world.successful()) == 1
    assert client.post("/api/v1/task/t-cancel/cancel").status_code == 409
    assert world.task().status == TaskStatus.SUCCEEDED


def test_cancel_signal_uses_fresh_session_and_sees_committed_canceling(world):
    opened = []

    def sessions():
        session = world.sessions()
        session.close = Mock(wraps=session.close)
        opened.append(session)
        return session

    with world.sessions() as session:
        assert TaskTable(session).cas_start_running("t-cancel", WORKER)
    signal = CancelSignal(sessions, "t-cancel", WORKER, 1, 60)
    assert not signal.is_set()
    assert not signal.is_set()
    assert len(opened) == 1
    world.request_cancel()
    signal._interval = 0
    assert signal.is_set()
    assert world.task().cancel_acknowledged_at is not None
    assert len(opened) == 3
    assert all(s.close.call_count == 1 for s in opened)
    assert signal.wait(30)


def test_stale_worker_stops_without_acknowledging_a_new_attempt(world):
    with world.sessions() as session:
        assert TaskTable(session).cas_start_running("t-cancel", WORKER)
    world.request_cancel()
    stale = CancelSignal(world.sessions, "t-cancel", WORKER, 0, 0)
    assert stale.is_set()
    assert world.task().cancel_acknowledged_at is None


def test_dispatch_checks_ownership_between_polls(world):
    with world.sessions() as session:
        assert TaskTable(session).cas_start_running("t-cancel", WORKER)
    signal = CancelSignal(world.sessions, "t-cancel", WORKER, 1, 60)
    assert not signal.is_set()
    world.request_cancel()
    with pytest.raises(AttemptCanceled), signal.dispatch():
        pytest.fail("a throttled poll must not allow dispatch after cancellation")
    assert world.task().cancel_acknowledged_at is not None
    assert world.task().usage_summary["attempted_requests"] == 0


def test_parallel_judge_paused_before_post_cannot_send_after_ack(world, monkeypatch):
    with world.sessions() as session:
        assert TaskTable(session).cas_start_running("t-cancel", WORKER)
    signal = CancelSignal(world.sessions, "t-cancel", WORKER, 1, 0)
    ready, resume = threading.Event(), threading.Event()
    judge = LLMJudge("https://model.test/v1", "k", "m", transport=httpx.MockTransport(world.model))
    post = judge._post

    def pause(*args):
        ready.set()
        assert resume.wait(5)
        return post(*args)

    monkeypatch.setattr(judge, "_post", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(judge.judge, "A", cancel=signal, observer=signal.observe)
        try:
            assert ready.wait(5)
            world.request_cancel()
            with pytest.raises(AttemptCanceled):
                judge.judge("B", cancel=signal, observer=signal.observe)
            assert world.task().cancel_acknowledged_at is not None
        finally:
            resume.set()
        with pytest.raises(AttemptCanceled):
            pending.result(timeout=5)
    judge.close()
    assert world.model.prompts == []
    assert world.task().usage_summary["attempted_requests"] == 0


def test_recovery_before_ack_retains_usage_and_resumed_worker_stops(world, monkeypatch):
    monkeypatch.setattr("agentlens.kernel.worker.runner._cancel_poll_interval", lambda: 60)
    world.model.hold_at = 5
    runner = world.make_runner()
    thread = _run_in_thread(runner)
    assert world.model.held.wait(5)
    try:
        world.request_cancel()
        with world.sessions() as session:
            tasks = TaskTable(session)
            RescueLoop(
                task_table=tasks,
                heartbeat_table=SimpleNamespace(list_alive=lambda _: []),
                dispatch_timeout_sec=60,
                alive_threshold_sec=30,
            )._rescue_running_dead_worker()
            assert tasks.list_pending() == []
            assert tasks.count_assigned_by_workers([WORKER]) == {WORKER: 0}
        recovered = world.task()
        assert recovered.status == TaskStatus.CANCELED
        assert recovered.cancel_acknowledged_at is None
        assert recovered.usage_summary["known_token_totals"]["total_tokens"] == 40
        assert recovered.usage_summary["total_tokens"] is None
        assert recovered.usage_summary["attempted_requests"] == 5
    finally:
        world.model.release.set()
    thread.join(10)
    assert not thread.is_alive()
    assert len(world.model.prompts) == 5
    assert len(world.started) == 5
    assert len(world.records) == 4
    assert world.statuses() == []
    task = world.task()
    assert task.status == TaskStatus.CANCELED
    assert task.finished_at == recovered.finished_at
    assert task.usage_summary["total_tokens"] == 50
    assert not task.usage_summary["final"]


def test_cancel_after_takeover_keeps_usage_and_settles_previous_workers_last_call(world, client):
    world.model.hold_at = 5
    thread = _run_in_thread(world.make_runner())
    assert world.model.held.wait(5)
    path = "/api/v1/task/t-cancel"
    try:
        with world.sessions() as session:
            tasks = TaskTable(session)
            RescueLoop(
                task_table=tasks,
                heartbeat_table=SimpleNamespace(list_alive=lambda _: []),
                dispatch_timeout_sec=60,
                alive_threshold_sec=30,
            )._rescue_running_dead_worker()
            assert tasks.cas_dispatch("t-cancel", "worker-2")
            runner = world.make_runner(
                _Traces(on_read=world.request_cancel), worker="worker-2", session=session
            )
            runner._run_sync("t-cancel")
            assert tasks.count_assigned_by_workers([WORKER, "worker-2"]) == {
                WORKER: 0,
                "worker-2": 0,
            }
        stopped = client.get(path).json()
        assert stopped["status"] == "canceled"
        assert stopped["attempt"] == 2
        usage = stopped["usage_summary"]
        assert usage["attempted_requests"] == 5
        assert usage["known_token_totals"]["total_tokens"] == 40
        assert usage["total_tokens"] is None
        assert not usage["final"]
    finally:
        world.model.release.set()
    thread.join(10)
    assert not thread.is_alive()
    settled = client.get(path).json()
    assert settled["status"] == "canceled"
    assert settled["finished_at"] == stopped["finished_at"]
    assert settled["usage_summary"]["attempted_requests"] == len(world.model.prompts) == 5
    assert settled["usage_summary"]["total_tokens"] == 50
    assert world.statuses() == ["canceled"]
    assert world.successful() == []


def test_cancel_while_restoring_unsupported_snapshot(world, monkeypatch):
    from agentlens.kernel.worker import runner as runner_module

    with world.sessions.begin() as session:
        session.execute(update(TaskModel).values(execution_snapshot={"schema_version": 999}))
    runner = world.make_runner()
    restore = runner_module.restore_execution_snapshot

    def cancel_at_restore(snapshot):
        world.request_cancel()
        return restore(snapshot)

    monkeypatch.setattr(runner_module, "restore_execution_snapshot", cancel_at_restore)
    runner._run_sync("t-cancel")
    assert world.task().status == TaskStatus.CANCELED
    assert not world.model.prompts


def test_cancel_during_deleted_source_failure(world, monkeypatch):
    runner = world.make_runner()
    runner.trace_deletion = Mock()
    runner.trace_deletion.writers.side_effect = Conflict("source_data_deleted")
    fail = runner.tasks.mark_failed

    def cancel_then_fail(*args, **kwargs):
        world.request_cancel()
        return fail(*args, **kwargs)

    monkeypatch.setattr(runner.tasks, "mark_failed", cancel_then_fail)
    runner._run_sync("t-cancel")
    assert world.task().status == TaskStatus.CANCELED
    assert not world.model.prompts
