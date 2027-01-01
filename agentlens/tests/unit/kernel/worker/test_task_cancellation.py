"""Cooperative cancellation for running evaluation tasks (100 samples + slow model)."""

from __future__ import annotations

import threading
from datetime import datetime
from types import SimpleNamespace

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import BigInteger, create_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agentlens.diagnoser.executors.llm.base import LlmMetricExecutor
from agentlens.domain.dataset import TraceQuerySpec
from agentlens.domain.enums import DatasetType, DiagnoserMode, DiagnoserType, TaskStatus
from agentlens.domain.execution_policy import bounded_core_execution_policy
from agentlens.domain.judge_usage import judge_request_summary
from agentlens.domain.task import Task
from agentlens.infra.llm_judge import LLMJudge
from agentlens.infra.ob.judge_request_ledger import TaskJudgeRequestLedger
from agentlens.infra.ob.models import Base
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker.runner import Runner
from agentlens.web.deps import get_task_table
from agentlens.web.errors import install_error_handlers
from agentlens.web.routes.task import router as task_router


@compiles(BigInteger, "sqlite")
def _sqlite_bigint(type_, compiler, **kw):
    return "INTEGER"


def _make_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def _seed(sf, uuid: str, *, status=TaskStatus.RUNNING, worker="w1", attempt=1, snapshot=None):
    now = datetime(2026, 12, 1, 12, 0, 0)
    with sf() as session:
        TaskTable(session).insert(
            Task(
                uuid=uuid,
                job_uuid="job-1",
                status=status,
                worker=worker,
                scheduled_at=now,
                started_at=now if status == TaskStatus.RUNNING else None,
                finished_at=None,
                attempt=attempt,
                msg="",
                gmt_create=now,
                gmt_modified=now,
                creator="u",
                modifier="u",
                execution_snapshot=snapshot,
            )
        )


def _make_api_client(sf) -> TestClient:
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(task_router)

    def _override_table():
        with sf() as session:
            yield TaskTable(session)

    app.dependency_overrides[get_task_table] = _override_table
    return TestClient(app)


def test_100_samples_slow_model_cancels_after_inflight(monkeypatch):
    sf = _make_db()
    trace_ids = [f"t-{i:03d}" for i in range(1, 101)]
    _seed(sf, "task-100", status=TaskStatus.RUNNING, worker="w1", attempt=1, snapshot=None)
    client = _make_api_client(sf)

    third_started = threading.Event()
    release_third = threading.Event()
    dispatched: list[int] = []
    ok_content = '{"metrics":[{"name":"q","verdict":"good","reason":"ok"}]}'

    def handler(request: httpx.Request) -> httpx.Response:
        idx = len(dispatched) + 1
        dispatched.append(idx)
        if idx in (1, 2):
            return httpx.Response(200, json={"choices": [{"message": {"content": ok_content}}]})
        third_started.set()
        release_third.wait(timeout=3.0)
        # Retryable 429 on in-flight call #3; no retry #4 or samples 4..100 may start after ack.
        return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})

    judge = LLMJudge(
        "https://slow.test/v1",
        "k",
        "m",
        max_retries=2,
        backoff_sec=0.01,
        transport=httpx.MockTransport(handler),
    )

    class _FakeTraces:
        def read_trace_targets(self, spec, fields, span_names):
            return list(trace_ids), [
                {
                    "trace_id": tid,
                    "span_id": f"s-{tid}",
                    "name": "root",
                    "start_time_unix_nano": "2026-12-01T00:00:00.000Z",
                }
                for tid in trace_ids
            ]

        def read_trace_spans_batch_range(self, spec, ids, start, end):
            return [
                {
                    "trace_id": tid,
                    "span_id": f"s-{tid}",
                    "name": "root",
                    "start_time_unix_nano": "2026-12-01T00:00:00.000Z",
                    "end_time_unix_nano": "2026-12-01T00:00:00.100Z",
                    "status_code": "OK",
                }
                for tid in ids
            ]

    class _FakeRecords:
        def __init__(self):
            self.rows = []

        def write_record(self, record, *, attempt=0):
            self.rows.append(record)
            return record.uuid

    executor = LlmMetricExecutor(
        {
            "prompt": "evaluate",
            "metrics": [{"name": "q"}],
            "model": {"endpoint": "https://slow.test/v1", "api_key": "k", "model_id": "m"},
        },
        judge=judge,
    )
    executor._projection_for_evaluation = lambda tr: None
    diagnoser = SimpleNamespace(
        uuid="d-llm",
        name="slow_judge",
        version=1,
        type=DiagnoserType.CUSTOM,
        mode=DiagnoserMode.LLM,
        spec={"executor": "general_llm", "metrics": [{"name": "q"}]},
    )
    job = SimpleNamespace(uuid="job-1", space_uuid="space-1", spec={})
    dataset = SimpleNamespace(
        uuid="ds-1",
        type=DatasetType.SIGNOZ,
        spec={"table": "traces", "time_range": "1h", "limit": 200},
        query_spec=lambda: {"group_batch_size": 10, "time_offset": "0m"},
    )
    spec = TraceQuerySpec(
        table="traces",
        where="1=1",
        time_range="1h",
        start_time="2026-12-01 11:00:00",
        end_time="2026-12-01 12:00:00",
        limit=200,
    )
    records = _FakeRecords()
    terminal_stats_calls = []
    worker_err = []

    monkeypatch.setattr("agentlens.kernel.worker.runner.project_trace", lambda tr: tr)
    monkeypatch.setattr(
        "agentlens.diagnoser.executors.llm.base.prepare_llm_input",
        lambda trace, sp, defs, extra_inputs=None: SimpleNamespace(
            rendered_prompt="p",
            image_urls=[],
            system_prompt=None,
            logprobs=None,
            execution_evidence={},
        ),
    )

    def run_worker():
        try:
            with sf() as session:
                tt = TaskTable(session)
                t = tt.get_by_uuid("task-100")
                runner = Runner(
                    task_table=tt,
                    job_table=None,
                    dataset_table=None,
                    diagnoser_table=None,
                    trace_store=_FakeTraces(),
                    record_store=records,
                    self_uuid="w1",
                    session_factory=sf,
                )
                runner._executor_cache["d-llm"] = executor
                runner._write_terminal_stats = lambda **kw: terminal_stats_calls.append(kw)
                monkeypatch.setattr(
                    "agentlens.kernel.worker.runner.resolve_executor_name",
                    lambda *a, **kw: "general_llm",
                )
                runner._run_signoz(t, job, dataset, [diagnoser], spec, "generic")
        except BaseException as exc:  # noqa: BLE001
            worker_err.append(exc)

    thread = threading.Thread(target=run_worker)
    thread.start()
    try:
        assert third_started.wait(timeout=3.0)
        # First cancel request returns 202 (accepted, NOT yet stopped)
        resp1 = client.post("/api/v1/task/task-100/cancel")
        assert resp1.status_code == 202
        body1 = resp1.json()
        assert body1["status"] == "running"
        assert body1["cancel_requested"] is True
        assert body1["cancel_requested_at"] is not None

        # Repeat cancel while running is idempotent and preserves cancel_requested_at
        resp2 = client.post("/api/v1/task/task-100/cancel")
        assert resp2.status_code == 202
        assert resp2.json()["cancel_requested_at"] == body1["cancel_requested_at"]

        executor.cancel_event.set()
        release_third.set()
        thread.join(timeout=3.0)
    finally:
        release_third.set()
        judge.close()

    assert worker_err == []
    assert dispatched == [1, 2, 3]
    assert executor.cancel_event is None
    assert terminal_stats_calls == []  # Excluded from successful quality trend stats

    with sf() as session:
        final = TaskTable(session).get_by_uuid("task-100")
        assert final.status == TaskStatus.CANCELED
        assert final.finished_at is not None
        assert final.stats is None

    # Repeat cancel after stop converges idempotently to 200 canceled
    resp3 = client.post("/api/v1/task/task-100/cancel")
    assert resp3.status_code == 200
    assert resp3.json()["status"] == "canceled"


def test_bounded_cancel_retains_known_zero_and_distinguishes_unknown_usage():
    sf = _make_db()
    trace_ids = [f"t-{i:03d}" for i in range(1, 6)]
    snapshot = {
        "executor_revision": "1.4.0",
        "execution_policy": bounded_core_execution_policy(trace_ids),
    }
    _seed(sf, "task-bounded", status=TaskStatus.RUNNING, worker="w1", attempt=1, snapshot=snapshot)
    ledger = TaskJudgeRequestLedger(sf)
    cancel_ev = threading.Event()
    dispatched: list[int] = []
    ok_content = '{"metrics":[{"name":"q","verdict":"good","reason":"ok"}]}'

    def handler(request: httpx.Request) -> httpx.Response:
        idx = len(dispatched) + 1
        dispatched.append(idx)
        if idx == 1:
            return httpx.Response(
                200,
                json={
                    "usage": {"prompt_tokens": 0},
                    "choices": [{"message": {"content": ok_content}}],
                },
            )
        if idx == 2:
            return httpx.Response(
                200,
                json={
                    "usage": {"prompt_tokens": 4, "completion_tokens": 5, "total_tokens": 9},
                    "choices": [{"message": {"content": ok_content}}],
                },
            )
        cancel_ev.set()
        return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})

    judge = LLMJudge(
        "https://slow.test/v1",
        "k",
        "m",
        max_retries=2,
        backoff_sec=0.0,
        cancel_event=cancel_ev,
        transport=httpx.MockTransport(handler),
    )
    try:
        for i in range(3):
            try:
                judge.judge(
                    f"sample-{i}",
                    attempts=ledger.bind("task-bounded", "w1", 1, f"case-{i}"),
                )
            except Exception:  # noqa: BLE001
                break
    finally:
        judge.close()

    assert dispatched == [1, 2, 3]
    client = _make_api_client(sf)
    assert client.post("/api/v1/task/task-bounded/cancel").status_code == 202
    with sf() as session:
        assert TaskTable(session).mark_canceled("task-bounded", "w1", 1, "stopped")
        final = TaskTable(session).get_by_uuid("task-bounded")
        summary = judge_request_summary(final.judge_request_ledger)
        assert summary.reserved_slots == 3
        assert summary.response_confirmed_attempts == 3
        assert summary.known_token_totals["input_tokens"] == 4
        assert summary.usage_known_attempts["input_tokens"] == 2
        assert summary.usage_known_attempts["total_tokens"] == 1
        assert summary.total_tokens is None  # Unknown != 0


def test_races_idempotency_and_dead_worker_recovery_never_restart_canceled_task():
    sf = _make_db()
    _seed(sf, "t-pending", status=TaskStatus.PENDING, worker=None, attempt=0)
    _seed(sf, "t-done", status=TaskStatus.SUCCEEDED, worker="w1", attempt=1)
    _seed(sf, "t-dead-cancel", status=TaskStatus.RUNNING, worker="dead-w", attempt=1)
    _seed(sf, "t-restart-cancel", status=TaskStatus.RUNNING, worker="restart-w", attempt=1)
    client = _make_api_client(sf)

    assert client.post("/api/v1/task/t-pending/cancel").status_code == 200
    assert client.get("/api/v1/task/t-pending").json()["status"] == "canceled"

    assert client.post("/api/v1/task/t-done/cancel").status_code == 409
    assert client.get("/api/v1/task/t-done").json()["status"] == "succeeded"

    with sf() as session:
        assert not TaskTable(session).mark_canceled("t-done", "w1", 1, "late")

    assert client.post("/api/v1/task/t-dead-cancel/cancel").status_code == 202
    assert client.post("/api/v1/task/t-restart-cancel/cancel").status_code == 202

    with sf() as session:
        rescued, failed = TaskTable(session).reset_orphaned_by_worker(
            "restart-w", max_task_attempts=2
        )
        assert (rescued, failed) == (0, 0)
        assert TaskTable(session).get_by_uuid("t-restart-cancel").status == TaskStatus.CANCELED

    class _NoHeartbeats:
        def list_alive(self, threshold):
            return []

    with sf() as session:
        RescueLoop(
            task_table=TaskTable(session),
            heartbeat_table=_NoHeartbeats(),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
            max_task_attempts=2,
        )._rescue_running_dead_worker()
        assert TaskTable(session).get_by_uuid("t-dead-cancel").status == TaskStatus.CANCELED
