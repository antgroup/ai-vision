"""Comprehensive tests for cooperative cancellation of running evaluation tasks (#673)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import BigInteger, create_engine, event
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker

from agentlens.diagnoser.executors.llm.base import LlmMetricExecutor
from agentlens.domain.dataset import Dataset
from agentlens.domain.diagnoser import Diagnoser
from agentlens.domain.enums import (
    DatasetType,
    DiagnoserMode,
    DiagnoserType,
    JobStatus,
    JobTriggerType,
    ModelConnectionStatus,
    TaskStatus,
)
from agentlens.domain.errors import Conflict, TaskCancelledError
from agentlens.domain.execution_policy import bounded_diagnosis_execution_policy
from agentlens.domain.execution_revision import EXECUTOR_REVISION
from agentlens.domain.job import Job
from agentlens.domain.model_connection import ModelConnection
from agentlens.domain.task import Task
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.llm_judge import LLMJudge
from agentlens.infra.llm_judge.attempts import AttemptAuditError, AttemptObservation, TokenUsage
from agentlens.infra.ob.judge_request_ledger import TaskJudgeRequestLedger
from agentlens.infra.ob.models import Base
from agentlens.infra.ob.tables.dataset_table import DatasetTable
from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.model_connection_table import ModelConnectionTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.infra.signoz.dialect import FlatColumnDialect
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker import cancellation as cancel_mod
from agentlens.kernel.worker.runner import Runner
from agentlens.main import build_app
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.datasource.trace import Trace
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.service.diagnosis_stats_service import DiagnosisStatsService
from agentlens.service.execution_snapshot import build_execution_snapshot
from agentlens.service.task_stats_store import TaskStatsStore
from agentlens.utils.uuid_gen import (
    new_dataset_uuid,
    new_diagnoser_uuid,
    new_job_uuid,
    new_task_uuid,
)
from agentlens.web import deps


@compiles(BigInteger, "sqlite")
def _compile_bigint_sqlite(_element, _compiler, **_kwargs):
    return "INTEGER"


@pytest.fixture
def sqlite_sf(tmp_path):
    """Temporary SQLite DB with WAL mode supporting concurrent threads and transactions."""
    db_path = tmp_path / "cooperative_cancel.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _configure_sqlite(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA journal_mode=WAL")
        dbapi_connection.execute("PRAGMA busy_timeout=30000")
        dbapi_connection.create_function("concat", -1, lambda *args: "".join(str(a) for a in args))

    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    yield sf
    Base.metadata.drop_all(engine)
    engine.dispose()


def _make_api_client(monkeypatch, sqlite_sf, signoz_inmem, api_token="cancel-test-token"):
    monkeypatch.setenv("AGENTLENS_OB_URL", "sqlite://")
    monkeypatch.setenv("AGENTLENS_TOKEN", api_token)
    monkeypatch.setenv("AGENTLENS_HOSTNAME", "test-host")
    monkeypatch.setenv("AGENTLENS_IP", "127.0.0.1")
    monkeypatch.setenv("SIGNOZ_OB_URL", "mysql+pymysql://in-mem")
    monkeypatch.setenv("SIGNOZ_ORG_ID", "test-org")
    monkeypatch.setenv("SIGNOZ_SPANS_TABLE", "test_trace")
    monkeypatch.setenv("ANTCOLLECTOR_ENDPOINT", "http://mock/v1/traces")
    monkeypatch.setenv("AGENTLENS_DEFAULT_BUILTIN_SCENARIOS", "")
    deps.get_settings.cache_clear()
    deps._engine_factory.cache_clear()
    deps.get_signoz_client.cache_clear()
    deps.get_column_dialect.cache_clear()
    deps.get_trace_store.cache_clear()

    app = build_app()

    def _session_override():
        with sqlite_sf() as session:
            yield session

    antcollector_inmem = InMemoryAntcollectorClient(signoz_inmem._tables)
    app.dependency_overrides[deps.get_session] = _session_override
    app.dependency_overrides[deps.get_signoz_client] = lambda: signoz_inmem
    app.dependency_overrides[deps.get_column_dialect] = FlatColumnDialect
    app.dependency_overrides[deps.get_antcollector_client] = lambda: antcollector_inmem
    app.dependency_overrides[deps.get_trace_store] = lambda: TraceStore(signoz_inmem)
    settings = deps.get_settings()
    app.dependency_overrides[deps.get_record_store] = lambda: DiagnosisRecordStore(
        signoz_inmem,
        antcollector_inmem,
        table=settings.diagnosis_record_table,
    )
    app.dependency_overrides[deps.get_task_stats_store] = lambda: TaskStatsStore(
        signoz_inmem,
        antcollector_inmem,
        table=settings.diagnosis_record_table,
    )
    client = TestClient(app)
    client.headers.update({"x-antmonitor-token": api_token})
    return client, antcollector_inmem


def _seed_llm_job(
    sqlite_sf,
    signoz_inmem: InMemorySignozClient,
    *,
    sample_count: int,
    extra_spec: dict | None = None,
    execution_policy: dict | None = None,
) -> tuple[Job, Dataset, Diagnoser, ModelConnection]:
    now = datetime.now()
    conn = ModelConnection(
        uuid="mc-cancel-test",
        space_uuid="space-1",
        name="mock-judge",
        endpoint="https://mock-judge.test/v1",
        model_name="mock-slow-model",
        api_key="test-key",
        status=ModelConnectionStatus.AVAILABLE,
        gmt_create=now,
        gmt_modified=now,
        creator="u1",
        modifier="u1",
    )
    spec = {
        "prompt": "Evaluate {{spans[0].name}}",
        "category": "outcome",
        "weight": 1,
        "score_role": "quality",
        "model_connection_uuid": conn.uuid,
        "metrics": [{"name": "quality", "desc": "Response quality"}],
        "runtime_type": "raw",
        **(extra_spec or {}),
    }
    diag = Diagnoser(
        uuid=new_diagnoser_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name="custom-llm-eval",
        description="Synthetic LLM judge",
        type=DiagnoserType.CUSTOM,
        mode=DiagnoserMode.LLM,
        spec=spec,
        version="1.0.0",
        gmt_create=now,
        gmt_modified=now,
        creator="u1",
        modifier="u1",
    )
    ds = Dataset(
        uuid=new_dataset_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name="synthetic-100",
        description="",
        type=DatasetType.SIGNOZ,
        spec={
            "runtime_type": "raw",
            "query": {
                "table": "trace",
                "where": "`agent_uuid` = 'agent-1'",
                "time_range": "24h",
                "time_offset": "",
                "limit": max(sample_count, 10),
                "group_batch_size": 10,
            },
        },
        gmt_create=now,
        gmt_modified=now,
        creator="u1",
        modifier="u1",
    )
    job = Job(
        uuid=new_job_uuid(),
        space_uuid="space-1",
        agent_uuid="agent-1",
        name="synthetic-eval-job",
        description="",
        trigger_type=JobTriggerType.MANUAL,
        schedule_cron=None,
        status=JobStatus.ENABLED,
        dataset_uuid=ds.uuid,
        diagnoser_uuids=[diag.uuid],
        gmt_create=now,
        gmt_modified=now,
        creator="u1",
        modifier="u1",
        spec={"save_badcase_only": False},
    )
    with sqlite_sf() as session:
        ModelConnectionTable(session).insert(conn)
        DiagnoserTable(session).insert(diag)
        DatasetTable(session).insert(ds)
        JobTable(session).insert(job)

    base_ts = now - timedelta(minutes=30)
    rows = [
        {
            "trace_id": f"trace-{idx:03d}",
            "span_id": f"span-{idx:03d}",
            "parent_span_id": "",
            "name": f"sample-{idx:03d}",
            "agent_uuid": "agent-1",
            "start_time_unix_nano": int(
                (base_ts + timedelta(seconds=idx)).timestamp() * 1_000_000_000
            ),
            "timestamp": (base_ts + timedelta(seconds=idx)).strftime("%Y-%m-%d %H:%M:%S"),
        }
        for idx in range(sample_count)
    ]
    signoz_inmem.seed("trace", rows)
    return job, ds, diag, conn


def _insert_dispatched_task(
    sqlite_sf,
    job: Job,
    ds: Dataset,
    diag: Diagnoser,
    conn: ModelConnection,
    *,
    worker: str = "worker-1",
    scheduled_at: datetime | None = None,
    execution_policy: dict | None = None,
) -> Task:
    snapshot = build_execution_snapshot(
        job,
        ds,
        [diag],
        model_connections={conn.uuid: conn},
        execution_policy=execution_policy,
    )
    task = Task(
        uuid=new_task_uuid(),
        job_uuid=job.uuid,
        status=TaskStatus.PENDING,
        worker=None,
        scheduled_at=scheduled_at or datetime.now(),
        started_at=None,
        finished_at=None,
        attempt=0,
        msg="",
        gmt_create=None,
        gmt_modified=None,
        creator="u1",
        modifier="u1",
        execution_snapshot=snapshot,
    )
    with sqlite_sf() as session:
        table = TaskTable(session)
        table.insert(task)
        assert table.cas_dispatch(task.uuid, worker) is True
        return table.get_by_uuid(task.uuid)


def _run_worker(sqlite_sf, signoz_inmem, antcollector_inmem, task_uuid: str, worker="worker-1"):
    with sqlite_sf() as session:
        runner = Runner(
            task_table=TaskTable(session),
            job_table=JobTable(session),
            dataset_table=DatasetTable(session),
            diagnoser_table=DiagnoserTable(session),
            model_connection_table=ModelConnectionTable(session),
            trace_store=TraceStore(signoz_inmem),
            record_store=DiagnosisRecordStore(
                signoz_inmem, antcollector_inmem, table="diagnosis_record"
            ),
            task_stats_store=TaskStatsStore(
                signoz_inmem, antcollector_inmem, table="diagnosis_record"
            ),
            self_uuid=worker,
            session_factory=sqlite_sf,
        )
        runner._run_sync(task_uuid)
        return runner


def _good_judge_response(usage: dict | None = None) -> httpx.Response:
    body: dict = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "metrics": [
                                {
                                    "name": "quality",
                                    "verdict": "good",
                                    "reason": "Synthetic sample passed",
                                }
                            ]
                        }
                    )
                }
            }
        ]
    }
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


def test_100_samples_slow_mock_model_cooperative_cancel_stops_immediately(monkeypatch, sqlite_sf):
    """AC1/AC2/AC4: 100 samples + slow model -> canceling -> canceled, 0 post-ack calls."""
    signoz = InMemorySignozClient()
    client, antcollector = _make_api_client(monkeypatch, sqlite_sf, signoz)
    job, ds, diag, conn = _seed_llm_job(sqlite_sf, signoz, sample_count=100)
    task = _insert_dispatched_task(sqlite_sf, job, ds, diag, conn, worker="worker-1")

    call_count = 0
    call_lock = threading.Lock()
    third_inflight = threading.Event()
    release_third = threading.Event()
    created_judges: list[LLMJudge] = []
    closed_judges: list[bool] = []

    def transport(_request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        with call_lock:
            call_count += 1
            current = call_count
        if current == 3:
            third_inflight.set()
            assert release_third.wait(timeout=5.0), "cancel was not issued while call #3 in-flight"
        return _good_judge_response(
            {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        )

    def make_judge(_spec):
        judge = LLMJudge(
            "https://mock-judge.test/v1",
            "test-key",
            "mock-slow-model",
            backoff_sec=0.5,
            max_retries=2,
            transport=httpx.MockTransport(transport),
        )
        orig_close = judge.close

        def tracked_close():
            closed_judges.append(True)
            orig_close()

        judge.close = tracked_close  # type: ignore[method-assign]
        created_judges.append(judge)
        return judge

    errors: list[BaseException] = []

    def worker_target():
        try:
            _run_worker(sqlite_sf, signoz, antcollector, task.uuid, worker="worker-1")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    with patch("agentlens.diagnoser.executors.llm.base._build_judge", side_effect=make_judge):
        thread = threading.Thread(target=worker_target, daemon=True)
        thread.start()
        assert third_inflight.wait(timeout=5.0), "worker did not reach sample #3"

        # Request cancellation while sample #3 is in-flight.
        resp = client.post(f"/api/v1/task/{task.uuid}/cancel")
        assert resp.status_code == 200
        accepted = resp.json()
        assert accepted["status"] == "canceling"
        assert accepted["cancel_requested_at"] is not None
        assert accepted["finished_at"] is None

        # Allow in-flight sample #3 to finish draining.
        release_third.set()
        thread.join(timeout=5.0)
        assert not thread.is_alive(), "worker thread leaked / failed to stop"

    assert errors == []
    # Exactly 3 calls ran (samples #1, #2, and in-flight #3). Samples #4..#100 NEVER started!
    assert call_count == 3
    assert len(created_judges) == 1
    assert closed_judges == [True], "executor/httpx client was not closed on cancellation"
    assert task.uuid not in cancel_mod._ACTIVE_EVENTS

    # Final API state distinguishes accepted (cancel_requested_at) from stopped (finished_at).
    final = client.get(f"/api/v1/task/{task.uuid}").json()
    assert final["status"] == "canceled"
    assert final["cancel_requested_at"] == accepted["cancel_requested_at"]
    assert final["finished_at"] is not None
    assert "saved_records=2" in final["msg"]
    assert final["stats"]["source_complete"] is False

    # Known token/request usage retained; no fictitious caps on unbounded task.
    summary = final["judge_request_summary"]
    assert final["judge_request_summary_state"] == "available"
    assert summary["reserved_slots"] == 3
    assert summary["response_confirmed_attempts"] == 3
    assert summary["unknown_attempts"] == 0
    assert summary["input_tokens"] == 300
    assert summary["output_tokens"] == 60
    assert summary["total_tokens"] == 360
    assert summary["total_cap"] is None
    assert summary["per_case_cap"] is None

    # Canceled run is excluded from successful quality trends.
    with sqlite_sf() as session:
        stats_store = TaskStatsStore(signoz, antcollector, table="diagnosis_record")
        trend = DiagnosisStatsService(DiagnoserTable(session), stats_store).list_stats(
            job=job,
            start_time=(datetime.now() - timedelta(hours=24)).isoformat(),
            end_time=(datetime.now() + timedelta(hours=2)).isoformat(),
        )
    assert trend["tasks"] == []


def test_inflight_retryable_failure_does_not_retry_after_cancel(monkeypatch, sqlite_sf):
    """AC2: If an in-flight call fails with retryable 500 while canceling, zero retries start."""
    signoz = InMemorySignozClient()
    client, antcollector = _make_api_client(monkeypatch, sqlite_sf, signoz)
    job, ds, diag, conn = _seed_llm_job(sqlite_sf, signoz, sample_count=10)
    task = _insert_dispatched_task(sqlite_sf, job, ds, diag, conn)

    attempts = 0
    inflight = threading.Event()
    release = threading.Event()

    def transport(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        inflight.set()
        assert release.wait(timeout=5.0)
        return httpx.Response(500, json={"error": {"type": "server_error"}})

    def make_judge(_spec):
        return LLMJudge(
            "https://mock-judge.test/v1",
            "test-key",
            "mock-slow-model",
            backoff_sec=5.0,
            max_retries=2,
            transport=httpx.MockTransport(transport),
        )

    started_at = time.perf_counter()
    with patch("agentlens.diagnoser.executors.llm.base._build_judge", side_effect=make_judge):
        thread = threading.Thread(
            target=_run_worker, args=(sqlite_sf, signoz, antcollector, task.uuid), daemon=True
        )
        thread.start()
        assert inflight.wait(timeout=5.0)
        assert client.post(f"/api/v1/task/{task.uuid}/cancel").json()["status"] == "canceling"
        release.set()
        thread.join(timeout=5.0)
        assert not thread.is_alive()

    elapsed = time.perf_counter() - started_at
    assert attempts == 1, "zero retry attempts may start after cancellation is acknowledged"
    assert elapsed < 2.0, "worker must not sleep through retry backoff after cancel"
    final = client.get(f"/api/v1/task/{task.uuid}").json()
    assert final["status"] == "canceled"
    assert final["judge_request_summary"]["reserved_slots"] == 1
    assert final["judge_request_summary"]["total_tokens"] is None


def test_cancel_during_retry_backoff_and_before_secondary_attribution(monkeypatch, sqlite_sf):
    """AC2: Cancel during backoff wakes immediately with 0 retries; cancel stops _classify()."""
    # Part 1: Cancel during backoff sleep.
    attempts = 0
    cancelled = threading.Event()

    def retry_transport(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, json={"error": {"type": "server_error"}})

    judge = LLMJudge(
        "https://mock-judge.test/v1",
        "test-key",
        "mock-slow-model",
        backoff_sec=5.0,
        max_retries=2,
        transport=httpx.MockTransport(retry_transport),
    )
    timer = threading.Timer(0.1, cancelled.set)
    timer.start()
    start = time.perf_counter()
    try:
        with pytest.raises(TaskCancelledError):
            judge.judge("test", cancel_check=cancelled.is_set)
    finally:
        timer.cancel()
        judge.close()
    assert attempts == 1
    assert time.perf_counter() - start < 2.0

    # Part 2: Cancel while primary judge call is in-flight stops secondary _classify() LLM call.
    classify_calls = 0
    primary_done_cancel = threading.Event()

    def bad_transport(_request: httpx.Request) -> httpx.Response:
        nonlocal classify_calls
        classify_calls += 1
        primary_done_cancel.set()  # Cancel arrives while primary call finishes.
        return httpx.Response(
            200,
            json={
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "metrics": [
                                        {
                                            "name": "quality",
                                            "verdict": "bad",
                                            "reason": "Problem found",
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ],
            },
        )

    executor = LlmMetricExecutor(
        {
            "prompt": "Check {{spans[0].name}}",
            "metrics": [{"name": "quality", "desc": "Quality"}],
            "classification_enabled": True,
            "classification_system_prompt": "Classify",
            "classification_user_prompt": "Inspect {{spans[0].name}}",
        },
        judge=LLMJudge(
            "https://mock-judge.test/v1",
            "test-key",
            "mock-slow-model",
            backoff_sec=0,
            transport=httpx.MockTransport(bad_transport),
        ),
    )
    executor.cancel_check = primary_done_cancel.is_set
    trace = Trace(trace_id="t-1", runtime_type="raw", spans=[{"name": "s0"}], projection=object())
    try:
        with pytest.raises(TaskCancelledError):
            executor.evaluate(trace)
    finally:
        executor.close()
    assert classify_calls == 1, "secondary attribution call must not start after cancellation"


def test_pending_dispatched_cancel_idempotency_and_auth(monkeypatch, sqlite_sf):
    """AC1/AC3: Auth enforced; pending/dispatched cancel immediately; repeat cancel idempotent."""
    signoz = InMemorySignozClient()
    client, _ = _make_api_client(monkeypatch, sqlite_sf, signoz)
    job, ds, diag, conn = _seed_llm_job(sqlite_sf, signoz, sample_count=2)

    with sqlite_sf() as session:
        table = TaskTable(session)
        pending = Task(
            uuid=new_task_uuid(),
            job_uuid=job.uuid,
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
        table.insert(pending)

        dispatched = Task(
            uuid=new_task_uuid(),
            job_uuid=job.uuid,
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
        table.insert(dispatched)
        assert table.cas_dispatch(dispatched.uuid, "w1") is True

        running = Task(
            uuid=new_task_uuid(),
            job_uuid=job.uuid,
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
        table.insert(running)
        assert table.cas_dispatch(running.uuid, "w1") is True
        assert table.cas_start_running(running.uuid, "w1") is True

        succeeded = Task(
            uuid=new_task_uuid(),
            job_uuid=job.uuid,
            status=TaskStatus.SUCCEEDED,
            worker="w1",
            scheduled_at=datetime.now(),
            started_at=datetime.now(),
            finished_at=datetime.now(),
            attempt=1,
            msg="done",
            gmt_create=None,
            gmt_modified=None,
            creator=None,
            modifier=None,
        )
        table.insert(succeeded)

    # Unauthorized callers rejected cleanly (401 missing token, 403 invalid token).
    unauth = TestClient(client.app)
    assert unauth.post(f"/api/v1/task/{running.uuid}/cancel").status_code == 401
    assert (
        unauth.post(
            f"/api/v1/task/{running.uuid}/cancel",
            headers={"x-antmonitor-token": "wrong-token"},
        ).status_code
        == 403
    )

    # PENDING -> CANCELED immediately and idempotent on repeat.
    r1 = client.post(f"/api/v1/task/{pending.uuid}/cancel")
    assert r1.status_code == 200
    assert r1.json()["status"] == "canceled"
    assert r1.json()["cancel_requested_at"] is not None
    assert r1.json()["finished_at"] is not None
    r1_repeat = client.post(f"/api/v1/task/{pending.uuid}/cancel")
    assert r1_repeat.status_code == 200
    assert r1_repeat.json() == r1.json()

    # DISPATCHED -> CANCELED immediately.
    r2 = client.post(f"/api/v1/task/{dispatched.uuid}/cancel")
    assert r2.status_code == 200
    assert r2.json()["status"] == "canceled"

    # RUNNING -> CANCELING (not finished), repeated call is idempotent.
    r3 = client.post(f"/api/v1/task/{running.uuid}/cancel")
    assert r3.status_code == 200
    assert r3.json()["status"] == "canceling"
    assert r3.json()["cancel_requested_at"] is not None
    assert r3.json()["finished_at"] is None
    r3_repeat = client.post(f"/api/v1/task/{running.uuid}/cancel")
    assert r3_repeat.status_code == 200
    assert r3_repeat.json() == r3.json()

    # SUCCEEDED -> 409 Conflict without corrupting state.
    r4 = client.post(f"/api/v1/task/{succeeded.uuid}/cancel")
    assert r4.status_code == 409
    assert client.get(f"/api/v1/task/{succeeded.uuid}").json()["status"] == "succeeded"


def test_race_normal_completion_vs_cancel_strictly_one_terminal_wins(sqlite_sf):
    """AC3: Concurrent mark_succeeded vs request_cancel yields strictly ONE terminal state."""
    for iteration in range(20):
        task_uuid = new_task_uuid()
        with sqlite_sf() as session:
            table = TaskTable(session)
            table.insert(
                Task(
                    uuid=task_uuid,
                    job_uuid="j-race",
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
            assert table.cas_dispatch(task_uuid, "w-race")
            assert table.cas_start_running(task_uuid, "w-race")

        barrier = threading.Barrier(2)
        outcomes: dict[str, object] = {}

        def finisher(
            b: threading.Barrier = barrier,
            uid: str = task_uuid,
            out: dict[str, object] = outcomes,
        ):
            b.wait()
            with sqlite_sf() as session:
                t = TaskTable(session)
                won_success = t.mark_succeeded(uid, worker="w-race", attempt=1)
                if not won_success and t.is_cancel_requested(uid):
                    t.mark_canceled(uid, worker="w-race", attempt=1)
                out["won_success"] = won_success

        def canceller(
            b: threading.Barrier = barrier,
            uid: str = task_uuid,
            out: dict[str, object] = outcomes,
        ):
            b.wait()
            with sqlite_sf() as session:
                t = TaskTable(session)
                try:
                    res = t.request_cancel(uid)
                    out["cancel_status"] = res.status if res else None
                except Conflict:
                    out["cancel_status"] = "conflict"

        t1 = threading.Thread(target=finisher)
        t2 = threading.Thread(target=canceller)
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        with sqlite_sf() as session:
            final = TaskTable(session).get_by_uuid(task_uuid)
        assert final is not None
        assert final.status in (TaskStatus.SUCCEEDED, TaskStatus.CANCELED), f"iter {iteration}"
        assert final.finished_at is not None
        if outcomes["won_success"]:
            assert final.status == TaskStatus.SUCCEEDED
            assert outcomes["cancel_status"] == "conflict"
        else:
            assert final.status == TaskStatus.CANCELED
            assert outcomes["cancel_status"] in (TaskStatus.CANCELING, TaskStatus.CANCELED)


@pytest.mark.asyncio
async def test_dead_worker_rescue_and_restart_converge_canceling_to_canceled_never_restart(
    sqlite_sf,
):
    """AC3: Worker death or restart while CANCELING transitions to CANCELED and NEVER restarts."""
    preserved_ledger = {
        "schema_version": 2,
        "reserved_slots": 2,
        "response_confirmed_attempts": 2,
        "unknown_attempts": 0,
        "request_error_attempts": 0,
        "usage_known_attempts": {"input_tokens": 2, "output_tokens": 2, "total_tokens": 2},
        "known_token_totals": {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30},
    }
    t_dead_uuid = new_task_uuid()
    t_restart_uuid = new_task_uuid()
    with sqlite_sf() as session:
        table = TaskTable(session)
        for uid, worker in ((t_dead_uuid, "dead-worker/1"), (t_restart_uuid, "restart-worker/2")):
            table.insert(
                Task(
                    uuid=uid,
                    job_uuid="j-rescue",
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
                    judge_request_ledger=preserved_ledger,
                )
            )
            assert table.cas_dispatch(uid, worker)
            assert table.cas_start_running(uid, worker)
            assert table.cas_request_cancel(uid)

        # While CANCELING, worker capacity stays occupied.
        assert table.count_assigned_by_workers(["dead-worker/1", "restart-worker/2"]) == {
            "dead-worker/1": 1,
            "restart-worker/2": 1,
        }

        # Dead worker rescue converges CANCELING -> CANCELED (never PENDING, never FAILED).
        loop = RescueLoop(
            task_table=table,
            heartbeat_table=SimpleNamespace(
                list_alive=lambda _threshold: [SimpleNamespace(uuid="restart-worker/2")]
            ),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
        )
        await loop.tick()
        rescued_dead = table.get_by_uuid(t_dead_uuid)
        assert rescued_dead.status == TaskStatus.CANCELED
        assert rescued_dead.finished_at is not None
        assert rescued_dead.cancel_requested_at is not None
        assert rescued_dead.judge_request_ledger == preserved_ledger
        assert "canceled: worker dead" in rescued_dead.msg

        # Worker restart orphan recovery also converges CANCELING -> CANCELED (never PENDING).
        recovered, failed = table.reset_orphaned_by_worker("restart-worker/2", max_task_attempts=2)
        assert (recovered, failed) == (0, 0)
        rescued_restart = table.get_by_uuid(t_restart_uuid)
        assert rescued_restart.status == TaskStatus.CANCELED
        assert rescued_restart.finished_at is not None
        assert rescued_restart.cancel_requested_at is not None
        assert rescued_restart.judge_request_ledger == preserved_ledger
        assert "canceled: worker restarted" in rescued_restart.msg

        # Neither task is pending and worker capacity is released.
        assert table.list_pending(limit=10) == []
        assert table.count_assigned_by_workers(["dead-worker/1", "restart-worker/2"]) == {
            "dead-worker/1": 0,
            "restart-worker/2": 0,
        }


def test_usage_accounting_distinguishes_none_from_zero_and_excludes_canceled_from_trends(
    monkeypatch, sqlite_sf
):
    """AC4: Explicit 0 != None; bounded cancel keeps ledger; trends exclude canceled runs."""
    signoz = InMemorySignozClient()
    client, antcollector = _make_api_client(monkeypatch, sqlite_sf, signoz)
    job, ds, diag, conn = _seed_llm_job(sqlite_sf, signoz, sample_count=4)

    # Run 1: Normal completed run (SUCCEEDED) -> MUST appear in quality trends.
    t_ok = _insert_dispatched_task(
        sqlite_sf,
        job,
        ds,
        diag,
        conn,
        scheduled_at=datetime.now() - timedelta(minutes=10),
    )

    def ok_judge(_spec):
        return LLMJudge(
            "https://mock-judge.test/v1",
            "test-key",
            "mock-slow-model",
            backoff_sec=0,
            transport=httpx.MockTransport(
                lambda _req: _good_judge_response(
                    {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
                )
            ),
        )

    with patch("agentlens.diagnoser.executors.llm.base._build_judge", side_effect=ok_judge):
        _run_worker(sqlite_sf, signoz, antcollector, t_ok.uuid)

    ok_out = client.get(f"/api/v1/task/{t_ok.uuid}").json()
    assert ok_out["status"] == "succeeded"
    # Explicit 0 tokens reported by provider is 0, NOT None!
    assert ok_out["judge_request_summary"]["input_tokens"] == 0
    assert ok_out["judge_request_summary"]["output_tokens"] == 0
    assert ok_out["judge_request_summary"]["total_tokens"] == 0
    assert ok_out["judge_request_summary"]["usage_known_attempts"] == {
        "input_tokens": 4,
        "output_tokens": 4,
        "total_tokens": 4,
    }

    # Run 2: Canceled mid-run with partial/missing usage -> known totals retained, missing is None!
    t_cancel = _insert_dispatched_task(
        sqlite_sf,
        job,
        ds,
        diag,
        conn,
        scheduled_at=datetime.now() - timedelta(minutes=5),
    )
    calls = 0
    second_inflight = threading.Event()
    release_second = threading.Event()

    def partial_transport(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _good_judge_response({"prompt_tokens": 42, "total_tokens": 50})
        second_inflight.set()
        assert release_second.wait(timeout=5.0)
        # Response 2 has NO usage field at all -> unknown!
        return _good_judge_response(usage=None)

    def partial_judge(_spec):
        return LLMJudge(
            "https://mock-judge.test/v1",
            "test-key",
            "mock-slow-model",
            backoff_sec=0,
            transport=httpx.MockTransport(partial_transport),
        )

    with patch("agentlens.diagnoser.executors.llm.base._build_judge", side_effect=partial_judge):
        worker_thread = threading.Thread(
            target=_run_worker, args=(sqlite_sf, signoz, antcollector, t_cancel.uuid), daemon=True
        )
        worker_thread.start()
        assert second_inflight.wait(timeout=5.0)
        assert client.post(f"/api/v1/task/{t_cancel.uuid}/cancel").json()["status"] == "canceling"
        release_second.set()
        worker_thread.join(timeout=5.0)

    canceled_out = client.get(f"/api/v1/task/{t_cancel.uuid}").json()
    assert canceled_out["status"] == "canceled"
    summary = canceled_out["judge_request_summary"]
    assert summary["reserved_slots"] == 2
    assert summary["response_confirmed_attempts"] == 2
    # Aggregate is None because attempt #2 lacked usage, while known_token_totals preserves 42 & 50!
    assert summary["input_tokens"] is None
    assert summary["output_tokens"] is None
    assert summary["total_tokens"] is None
    assert summary["known_token_totals"] == {
        "input_tokens": 42,
        "output_tokens": 0,
        "total_tokens": 50,
    }
    assert summary["usage_known_attempts"] == {
        "input_tokens": 1,
        "output_tokens": 0,
        "total_tokens": 1,
    }

    # Quality trend ONLY includes t_ok (SUCCEEDED), strictly excluding t_cancel (CANCELED)!
    with sqlite_sf() as session:
        stats_store = TaskStatsStore(signoz, antcollector, table="diagnosis_record")
        trend = DiagnosisStatsService(DiagnoserTable(session), stats_store).list_stats(
            job=job,
            start_time=(datetime.now() - timedelta(hours=24)).isoformat(),
            end_time=(datetime.now() + timedelta(hours=2)).isoformat(),
        )
    assert [point["task_uuid"] for point in trend["tasks"]] == [t_ok.uuid]

    # Bounded schema_version=1 ledger blocks new claims once CANCELING while finishing in-flight.
    policy = bounded_diagnosis_execution_policy(["trace-000", "trace-001"])
    t_bounded = Task(
        uuid=new_task_uuid(),
        job_uuid=job.uuid,
        status=TaskStatus.PENDING,
        worker=None,
        scheduled_at=datetime.now(),
        started_at=None,
        finished_at=None,
        attempt=0,
        msg="",
        gmt_create=None,
        gmt_modified=None,
        creator="u1",
        modifier="u1",
        execution_snapshot={
            "executor_revision": EXECUTOR_REVISION,
            "execution_policy": policy,
        },
    )
    with sqlite_sf() as session:
        table = TaskTable(session)
        table.insert(t_bounded)
        assert table.cas_dispatch(t_bounded.uuid, "worker-1")
        assert table.cas_start_running(t_bounded.uuid, "worker-1")
    ledger = TaskJudgeRequestLedger(sqlite_sf)
    ticket = ledger.reserve(t_bounded.uuid, "worker-1", 1, "case-0")
    ledger.dispatch(t_bounded.uuid, ticket)
    assert client.post(f"/api/v1/task/{t_bounded.uuid}/cancel").json()["status"] == "canceling"

    with pytest.raises(AttemptAuditError):
        ledger.reserve(t_bounded.uuid, "worker-1", 1, "case-1")
    # In-flight ticket can still record real provider usage (explicit 0 input, unknown output).
    ledger.finish(
        t_bounded.uuid,
        ticket,
        AttemptObservation(
            "response", 200, usage=TokenUsage(input_tokens=0, known_fields=("input_tokens",))
        ),
    )
    bounded_summary = ledger.summary(t_bounded.uuid)
    assert bounded_summary.reserved_slots == 1
    assert bounded_summary.input_tokens == 0
    assert bounded_summary.output_tokens is None
    assert bounded_summary.total_cap == 30


@pytest.mark.asyncio
async def test_internal_execute_semaphore_released_after_canceled_run(monkeypatch):
    """AC4: Execution concurrency semaphore is always released after cooperative cancellation."""
    from agentlens.web.routes import internal

    monkeypatch.setattr(internal, "_EXECUTION_SEMAPHORE", asyncio.Semaphore(1))
    monkeypatch.setattr(internal, "_EXECUTION_LIMIT", 1)
    monkeypatch.setattr(
        internal,
        "get_settings",
        lambda: type("S", (), {"worker_execute_concurrency": 1})(),
    )
    monkeypatch.setattr(internal, "get_runtime", lambda: None)

    started = asyncio.Event()
    finish = asyncio.Event()

    async def fake_run_task(*_args):
        started.set()
        await finish.wait()

    monkeypatch.setattr(internal, "_run_task", fake_run_task)
    res = await internal.execute(
        internal.ExecutePayload(task_uuid="t-sem-1", fenced_token=1),
        signoz=None,
        antcollector=None,
        dialect=None,
    )
    assert res == {"status": "ack", "task_uuid": "t-sem-1"}
    await started.wait()
    assert internal._EXECUTION_SEMAPHORE.locked()
    finish.set()
    await internal.drain_execute_tasks()
    assert not internal._EXECUTION_SEMAPHORE.locked()


def test_cancellation_monitor_throttles_backoff_db_polls_and_wakes_immediately_on_local_cancel():
    """Backoff sleep caps DB polling to <=3 polls/1.0s and wakes in <50ms on local cancel."""
    # (a) 1.0s retry backoff fires <= 3 DB polls (not a 20+ QPS polling storm).
    poll_calls = 0

    def counting_poll() -> bool:
        nonlocal poll_calls
        poll_calls += 1
        return False

    attempts = 0

    def flaky_once(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, json={"error": {"type": "server_error"}})
        return _good_judge_response(
            {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        )

    monitor = cancel_mod.TaskCancellationMonitor(
        "t-throttle-1",
        poll_remote=counting_poll,
        poll_interval_sec=0.5,
    )
    judge = LLMJudge(
        "https://mock-judge.test/v1",
        "test-key",
        "mock-slow-model",
        backoff_sec=1.0,
        max_retries=1,
        transport=httpx.MockTransport(flaky_once),
    )
    try:
        with monitor:
            result = judge.judge(
                "test",
                cancel_check=monitor.is_cancelled,
                cancel_sleep=monitor.sleep,
            )
    finally:
        judge.close()

    assert attempts == 2
    assert result["metrics"][0]["verdict"] == "good"
    assert poll_calls <= 3, f"expected <=3 DB polls over 1.0s backoff, got {poll_calls}"

    # (b) signal_local_cancel() wakes an in-progress backoff sleep in <50ms.
    wake_attempts = 0

    def always_503(_request: httpx.Request) -> httpx.Response:
        nonlocal wake_attempts
        wake_attempts += 1
        return httpx.Response(503, json={"error": {"type": "server_error"}})

    wake_monitor = cancel_mod.TaskCancellationMonitor(
        "t-fast-wake-1",
        poll_remote=lambda: False,
        poll_interval_sec=5.0,
    )
    wake_judge = LLMJudge(
        "https://mock-judge.test/v1",
        "test-key",
        "mock-slow-model",
        backoff_sec=10.0,
        max_retries=1,
        transport=httpx.MockTransport(always_503),
    )
    signaled_at: list[float] = []

    def fire_cancel():
        signaled_at.append(time.perf_counter())
        cancel_mod.signal_local_cancel("t-fast-wake-1")

    timer = threading.Timer(0.05, fire_cancel)
    timer.start()
    try:
        with wake_monitor:
            with pytest.raises(TaskCancelledError):
                wake_judge.judge(
                    "test",
                    cancel_check=wake_monitor.is_cancelled,
                    cancel_sleep=wake_monitor.sleep,
                )
        woke_at = time.perf_counter()
    finally:
        timer.cancel()
        wake_judge.close()

    assert wake_attempts == 1
    assert signaled_at, "cancel timer did not fire"
    wake_latency = woke_at - signaled_at[0]
    assert wake_latency < 0.05, (
        f"expected <50ms local cancel wakeup, got {wake_latency * 1000:.1f}ms"
    )


def test_finalize_canceled_handles_source_writer_revoked_without_crashing(sqlite_sf):
    """Runner._finalize_canceled must not crash if source writer is revoked during stats write."""
    signoz = InMemorySignozClient()
    antcollector = InMemoryAntcollectorClient(signoz._tables)
    job, ds, diag, conn = _seed_llm_job(sqlite_sf, signoz, sample_count=2)
    task = _insert_dispatched_task(sqlite_sf, job, ds, diag, conn, worker="worker-1")

    revocation_checked = []

    def revoke_writer() -> None:
        revocation_checked.append(True)
        raise Conflict("source_writer_revoked")

    with sqlite_sf() as session:
        table = TaskTable(session)
        assert table.cas_start_running(task.uuid, "worker-1") is True
        canceling_task = table.request_cancel(task.uuid)
        assert canceling_task is not None
        assert canceling_task.status == TaskStatus.CANCELING

        runner = Runner(
            task_table=table,
            job_table=JobTable(session),
            dataset_table=DatasetTable(session),
            diagnoser_table=DiagnoserTable(session),
            model_connection_table=ModelConnectionTable(session),
            trace_store=TraceStore(signoz),
            record_store=DiagnosisRecordStore(signoz, antcollector, table="diagnosis_record"),
            task_stats_store=TaskStatsStore(signoz, antcollector, table="diagnosis_record"),
            self_uuid="worker-1",
            session_factory=sqlite_sf,
            trace_deletion=SimpleNamespace(gate=SimpleNamespace(check_publication=revoke_writer)),
        )
        from agentlens.kernel.worker.runner import _RunAcc

        acc = _RunAcc(
            business_time=datetime.now(),
            execution_snapshot=canceling_task.execution_snapshot,
        )
        acc.saved_records = 1
        assert runner._finalize_canceled(canceling_task, job.space_uuid, acc) is True
        assert revocation_checked == [True]
        final = table.get_by_uuid(task.uuid)
        assert final is not None
        assert final.status == TaskStatus.CANCELED
        assert "saved_records=1" in final.msg
