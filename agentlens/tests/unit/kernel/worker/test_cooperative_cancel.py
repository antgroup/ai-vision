"""Cancel a running evaluation through the API while a slow local model is answering.

The Runner, Judge client, task table and task routes are the production ones. The model is a
loopback HTTP server and the 100 traces are synthetic. With AGENTLENS_TEST_DB_CONFIG_FILE the
tests use that database and its row locks; otherwise the lifecycle tests use SQLite.
"""

import json
import os
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentlens.diagnoser.base import Executor
from agentlens.diagnoser.registry import ExecutorRegistry
from agentlens.domain.diagnosis_record import DiagnosisResult, Execution, Metric
from agentlens.domain.enums import TaskStatus, Verdict
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.ob.engine import is_lock_conflict, make_engine, make_session_factory
from agentlens.infra.ob.models import (
    Base,
    DatasetModel,
    DiagnoserModel,
    JobModel,
    ModelConnectionModel,
    TaskModel,
)
from agentlens.infra.ob.tables.dataset_table import DatasetTable
from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.model_connection_table import ModelConnectionTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker.runner import Runner
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.service.task_stats_store import TaskStatsStore
from agentlens.web.deps import get_task_table
from agentlens.web.errors import install_error_handlers
from agentlens.web.routes.task import router

SAMPLES = 100
CHECKS = 2  # Two model checks per sample, so two calls are in flight together.
WORKER = "worker/1"
WAIT = 20


@pytest.fixture
def sessions(request, tmp_path):
    if os.environ.get("AGENTLENS_TEST_DB_CONFIG_FILE"):
        request.getfixturevalue("session")  # Clears the shared tables after the test.
        yield make_session_factory(request.getfixturevalue("engine"))
        return
    engine = make_engine(f"sqlite:///{tmp_path / 'tasks.db'}", connect_args={"timeout": WAIT})

    @sa.event.listens_for(engine, "connect")
    def connect(connection, _):
        connection.create_function("concat", -1, lambda *values: "".join(values))

    metadata = sa.MetaData()
    for table in Base.metadata.sorted_tables:
        copy = table.to_metadata(metadata)
        if "id" in copy.c:
            copy.c.id.type = sa.Integer()
    metadata.create_all(engine)
    factory = make_session_factory(engine)

    @sa.event.listens_for(factory, "do_orm_execute")
    def lock_for_update(state):
        # SQLite ignores FOR UPDATE. Take its write lock where MySQL would take the row lock.
        if state.is_select and state.statement._for_update_arg is not None:
            connection = state.session.connection()
            if not connection.connection.in_transaction:
                connection.exec_driver_sql("BEGIN IMMEDIATE")

    yield factory
    engine.dispose()


class SlowModel:
    """Holds requests from ``hold_from`` on until released, then answers with ``reply``."""

    def __init__(self):
        self.calls = 0
        self.hold_from = None
        self.held = threading.Semaphore(0)
        self.release = threading.Event()
        self.reply = lambda call: (200, {"prompt_tokens": 5, "completion_tokens": 0})
        self._lock = threading.Lock()

    def answer(self):
        with self._lock:
            self.calls += 1
            call = self.calls
        if self.hold_from is not None and call >= self.hold_from:
            self.held.release()
            assert self.release.wait(WAIT)
        status, usage = self.reply(call)
        verdict = '{"metrics":[{"name":"quality","verdict":"good","reason":"synthetic"}]}'
        body = {"choices": [{"message": {"content": verdict}}]}
        return status, body | ({"usage": usage} if usage is not None else {})

    def wait_held(self, count):
        for _ in range(count):
            assert self.held.acquire(timeout=WAIT)


@pytest.fixture
def model():
    slow = SlowModel()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            status, body = slow.answer()
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    slow.endpoint = f"http://127.0.0.1:{server.server_port}/v1"
    yield slow
    slow.release.set()
    server.shutdown()
    server.server_close()


@pytest.fixture
def world(sessions, model):
    scope = {"space_uuid": "space", "agent_uuid": "agent"}
    checks = [f"check-{index}" for index in range(CHECKS)]
    with sessions() as db:
        db.add(
            ModelConnectionModel(
                uuid="connection",
                space_uuid="space",
                name="slow",
                endpoint=model.endpoint,
                model_name="slow",
                api_key="synthetic",
                status="available",
            )
        )
        for uuid in checks:
            db.add(
                DiagnoserModel(
                    uuid=uuid,
                    name=uuid,
                    type="custom",
                    mode="llm",
                    version="v1",
                    spec={
                        "prompt": "Judge {{trace_id}}",
                        "metrics": [{"name": "quality"}],
                        "model_connection_uuid": "connection",
                    },
                    **scope,
                )
            )
        db.add(
            DatasetModel(
                uuid="dataset",
                name="synthetic",
                type="signoz",
                spec={
                    "runtime_type": "custom-runtime",
                    "query": {"table": "trace", "time_range": "1h", "time_offset": "1h"},
                },
                **scope,
            )
        )
        db.add(
            JobModel(
                uuid="job",
                name="synthetic",
                trigger_type="manual",
                status="enabled",
                dataset_uuid="dataset",
                diagnoser_uuids=checks,
                spec={"save_badcase_only": False},
                **scope,
            )
        )
        db.add(_task(status="dispatched", worker=WORKER))
        db.commit()

    rows = defaultdict(list)
    signoz = InMemorySignozClient(rows)
    signoz.seed("trace", [{"trace_id": f"trace-{i:03}"} for i in range(SAMPLES)])
    writer = InMemoryAntcollectorClient(rows)
    stats = TaskStatsStore(signoz, writer, table="agentlens_trace")
    runners = []

    def run(worker=WORKER):
        with sessions() as db:
            runner = Runner(
                task_table=TaskTable(db),
                job_table=JobTable(db),
                dataset_table=DatasetTable(db),
                diagnoser_table=DiagnoserTable(db),
                model_connection_table=ModelConnectionTable(db),
                trace_store=TraceStore(signoz),
                record_store=DiagnosisRecordStore(signoz, writer, table="agentlens_trace"),
                task_stats_store=stats,
                self_uuid=worker,
                session_factory=sessions,
            )
            runners.append(runner)
            runner._run_sync("task")

    def saved_records():
        return sum(row.get("name") == "diagnosis_record" for row in rows["agentlens_trace"])

    return SimpleNamespace(
        run=run,
        runners=runners,
        saved_records=saved_records,
        trend=lambda: stats.query_succeeded(job_uuid="job"),
    )


@pytest.fixture
def api(sessions):
    app = FastAPI()
    app.include_router(router)
    install_error_handlers(app)

    def tasks():
        with sessions() as db:
            yield TaskTable(db)

    app.dependency_overrides[get_task_table] = tasks
    with TestClient(app) as client:
        yield client


@pytest.fixture
def worker_thread(model):
    with ThreadPoolExecutor(max_workers=2) as pool:
        yield pool
        # Let the run left behind by a failed test finish quickly.
        model.reply = lambda _: (200, None)
        model.release.set()


def _task(**fields) -> TaskModel:
    values = {"uuid": "task", "job_uuid": "job", "scheduled_at": datetime.now(), "msg": ""}
    return TaskModel(**values | fields)


def _read(sessions):
    with sessions() as db:
        return TaskTable(db).get_by_uuid("task")


def _occupied(sessions, worker=WORKER):
    with sessions() as db:
        return TaskTable(db).count_assigned_by_workers([worker])[worker]


def _start_and_hold(world, model, worker_thread, samples_done=2):
    """Run until every check of the next sample is waiting for the model."""
    model.hold_from = samples_done * CHECKS + 1
    run = worker_thread.submit(world.run)
    model.wait_held(CHECKS)
    return run, (samples_done + 1) * CHECKS


def test_uncanceled_run_evaluates_every_sample_and_enters_the_trend(sessions, world, model):
    world.run()

    task = _read(sessions)
    assert task.status == TaskStatus.SUCCEEDED
    assert model.calls == SAMPLES * CHECKS
    assert [point.task_uuid for point in world.trend()] == ["task"]


@pytest.mark.parametrize("status", [200, 429, 500])
def test_cancel_finishes_calls_in_flight_and_starts_nothing_new(
    sessions, world, model, api, worker_thread, status
):
    def reply(call):
        held = call >= model.hold_from
        return (status, None) if held else (200, {"prompt_tokens": 5, "completion_tokens": 0})

    model.reply = reply
    run, calls = _start_and_hold(world, model, worker_thread)

    accepted = api.post("/api/v1/task/task/cancel")
    repeated = api.post("/api/v1/task/task/cancel")
    history = api.get("/api/v1/tasks", params={"job_uuid": "job", "status": "canceling"}).json()

    assert accepted.status_code == repeated.status_code == 200
    assert repeated.json() == accepted.json()
    assert accepted.json()["status"] == "canceling"
    assert accepted.json()["finished_at"] is None
    assert [item["uuid"] for item in history["items"]] == ["task"]
    usage = accepted.json()["judge_usage"]
    assert (usage["attempts"], usage["finished_attempts"]) == (calls, calls - CHECKS)
    assert _occupied(sessions) == 1

    model.release.set()
    run.result(WAIT)

    stopped = api.get("/api/v1/task/task").json()
    assert stopped["status"] == "canceled"
    assert stopped["finished_at"] is not None
    assert model.calls == calls  # Neither the next sample nor a retry of 429 or 500.
    usage = stopped["judge_usage"]
    assert usage["attempts"] == usage["finished_attempts"] == calls
    # Known zeroes stay zero. The calls in flight reported nothing, so the totals are unknown.
    assert usage["known_token_totals"]["output_tokens"] == 0
    assert usage["known_token_totals"]["input_tokens"] == 5 * (calls - CHECKS)
    assert usage["usage_known_attempts"]["input_tokens"] == calls - CHECKS
    assert usage["input_tokens"] is usage["output_tokens"] is usage["total_tokens"] is None

    assert world.trend() == []
    assert stopped["stats"] is None
    assert world.saved_records() == (calls if status == 200 else calls - CHECKS)
    assert _occupied(sessions) == 0
    assert world.runners[0]._executor_cache == {}
    assert api.post("/api/v1/task/task/cancel").json() == stopped


def test_cancel_without_model_checks_starts_no_new_sample(
    sessions, world, api, worker_thread, monkeypatch
):
    held, release, evaluated = threading.Event(), threading.Event(), []

    class SlowRule(Executor):
        def evaluate(self, trace):
            evaluated.append(trace.trace_id)
            if len(evaluated) == 3:
                held.set()
                assert release.wait(WAIT)
            return DiagnosisResult(
                metrics=[Metric(name="quality", verdict=Verdict.GOOD)],
                execution=Execution.succeeded(),
            )

    monkeypatch.setitem(ExecutorRegistry._registry, ("rule", "slow_rule"), SlowRule)
    with sessions() as db:
        spec = {"executor": "slow_rule", "metrics": [{"name": "quality"}]}
        db.execute(sa.update(DiagnoserModel).values(type="builtin", mode="rule", spec=spec))
        db.execute(sa.update(JobModel).values(diagnoser_uuids=["check-0"]))
        db.commit()
    run = worker_thread.submit(world.run)
    assert held.wait(WAIT)
    api.post("/api/v1/task/task/cancel")
    release.set()
    run.result(WAIT)

    stopped = api.get("/api/v1/task/task").json()
    assert (stopped["status"], stopped["judge_usage"]) == ("canceled", None)
    assert len(evaluated) == world.saved_records() == 3


def test_complete_usage_is_reported_as_a_total(sessions, world, model, api, worker_thread):
    run, calls = _start_and_hold(world, model, worker_thread, samples_done=0)
    api.post("/api/v1/task/task/cancel")
    model.release.set()
    run.result(WAIT)

    usage = api.get("/api/v1/task/task").json()["judge_usage"]
    assert usage["input_tokens"] == 5 * calls
    assert usage["output_tokens"] == 0
    assert usage["total_tokens"] is None  # Never reported, and not derived.


def test_stop_waits_for_every_call_of_the_sample(sessions, world, model, api, worker_thread):
    release_second = threading.Event()

    def reply(call):
        if call == CHECKS:
            assert release_second.wait(WAIT)
        return 429, None

    model.reply = reply
    run, calls = _start_and_hold(world, model, worker_thread, samples_done=0)
    api.post("/api/v1/task/task/cancel")
    model.release.set()

    with pytest.raises(TimeoutError):
        run.result(2)
    assert _read(sessions).status == TaskStatus.CANCELING
    release_second.set()
    run.result(WAIT)
    assert _read(sessions).status == TaskStatus.CANCELED
    assert model.calls == calls


def _rescue(sessions, alive=()):
    with sessions() as db:
        heartbeats = SimpleNamespace(
            list_alive=lambda _: [SimpleNamespace(uuid=uuid) for uuid in alive]
        )
        RescueLoop(
            task_table=TaskTable(db),
            heartbeat_table=heartbeats,
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
        )._rescue_running_dead_worker()


def _restart(sessions):
    with sessions() as db:
        assert TaskTable(db).reset_orphaned_by_worker(WORKER) == (0, 0)


@pytest.mark.parametrize("recover", [_rescue, _restart])
def test_recovery_after_worker_loss_never_restarts_a_canceled_task(
    sessions, world, model, api, worker_thread, recover
):
    run, calls = _start_and_hold(world, model, worker_thread)
    api.post("/api/v1/task/task/cancel")
    _rescue(sessions, alive=[WORKER])
    assert _read(sessions).status == TaskStatus.CANCELING

    recover(sessions)

    canceled = _read(sessions)
    assert canceled.status == TaskStatus.CANCELED
    assert canceled.attempt == 1  # One attempt was left.
    with sessions() as db:
        assert TaskTable(db).list_pending() == []
        assert not TaskTable(db).cas_dispatch("task", "worker/2")

    # The lost Worker was only unreachable. It cannot change the outcome or start more calls,
    # and the usage of the calls it had in flight is still added.
    model.release.set()
    run.result(WAIT)
    late = _read(sessions)
    assert (late.status, late.finished_at) == (TaskStatus.CANCELED, canceled.finished_at)
    assert model.calls == calls
    assert canceled.judge_usage["finished_attempts"] == calls - CHECKS
    assert late.judge_usage["finished_attempts"] == calls


def test_superseded_attempt_stops_when_the_requeued_task_is_canceled(
    sessions, world, model, api, worker_thread
):
    run, calls = _start_and_hold(world, model, worker_thread)
    _rescue(sessions)
    assert _read(sessions).status == TaskStatus.PENDING

    assert api.post("/api/v1/task/task/cancel").json()["status"] == "canceled"
    model.release.set()
    run.result(WAIT)
    assert model.calls == calls
    assert _read(sessions).status == TaskStatus.CANCELED


def test_worker_retries_the_final_write_after_a_database_outage(
    sessions, world, model, api, worker_thread, monkeypatch
):
    failures, pauses = iter([True] * 5), []
    finish_cancel = TaskTable.finish_cancel

    def unavailable(table, *args):
        if next(failures, False):
            raise sa.exc.OperationalError("UPDATE", {}, ConnectionError("database is down"))
        return finish_cancel(table, *args)

    monkeypatch.setattr(TaskTable, "finish_cancel", unavailable)
    monkeypatch.setattr("agentlens.kernel.worker.runner.time.sleep", pauses.append)
    run, calls = _start_and_hold(world, model, worker_thread)
    api.post("/api/v1/task/task/cancel")
    model.release.set()
    run.result(WAIT)
    assert _read(sessions).status == TaskStatus.CANCELED
    assert model.calls == calls
    assert len(pauses) == 5


def test_deleting_a_canceling_task_does_not_resume_it(sessions, world, model, api, worker_thread):
    run, calls = _start_and_hold(world, model, worker_thread)
    api.post("/api/v1/task/task/cancel")
    assert api.delete("/api/v1/task/task").status_code == 204
    model.release.set()
    run.result(WAIT)
    assert model.calls == calls
    assert _read(sessions) is None


def test_attempt_started_by_an_older_worker_is_refused_and_left_running(sessions, world, api):
    with sessions() as db:
        table = TaskTable(db)
        assert table.cas_start_running("task", WORKER)
        # An older Worker took over: it increases the attempt and knows no other column.
        db.execute(sa.update(TaskModel).values(attempt=2))
        db.commit()

        refused = api.post("/api/v1/task/task/cancel")
        assert refused.status_code == 409
        assert "upgrade Workers" in refused.json()["msg"]
        assert _read(sessions).status == TaskStatus.RUNNING
        assert table.mark_succeeded("task", WORKER, 2)
    assert api.post("/api/v1/task/task/cancel").status_code == 409


def test_unknown_task_is_not_found(api):
    assert api.post("/api/v1/task/missing/cancel").status_code == 404


@pytest.mark.parametrize("rival", ["complete", "rescue", "cancel"])
def test_concurrent_transitions_leave_one_outcome(engine, session, rival):
    """Independent connections, real row locks."""
    factory = make_session_factory(engine)
    outcomes = set()
    for index in range(40):
        uuid = f"race-{index}"
        with factory() as db:
            db.add(_task(uuid=uuid, status="dispatched", worker=WORKER))
            db.commit()
            assert TaskTable(db).cas_start_running(uuid, WORKER)
        barrier = threading.Barrier(2)

        def cancel(uuid=uuid, barrier=barrier):
            with factory() as db:
                barrier.wait()
                return TaskTable(db).cas_cancel(uuid)

        def compete(uuid=uuid, barrier=barrier):
            with factory() as db:
                table = TaskTable(db)
                barrier.wait()
                if rival == "complete":
                    try:
                        return table.mark_succeeded(uuid, WORKER, 1)
                    except sa.exc.DBAPIError as exc:
                        assert is_lock_conflict(exc)  # Lost a deadlock to the cancellation.
                        return False
                if rival == "rescue":
                    return table.reset_orphaned_by_worker(WORKER) == (1, 0)
                return table.cas_cancel(uuid)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(cancel), pool.submit(compete)
            canceled, competed = first.result(WAIT), second.result(WAIT)

        with factory() as db:
            table = TaskTable(db)
            table.finish_cancel(uuid, WORKER, 1, "worker stopped")
            task = table.get_by_uuid(uuid)
        outcomes.add(task.status)
        if rival == "complete":
            assert canceled != competed
            assert task.status == (TaskStatus.CANCELED if canceled else TaskStatus.SUCCEEDED)
        elif rival == "rescue":
            # Requeued before or after the request, the Task still ends up canceled.
            assert canceled
            assert task.status == TaskStatus.CANCELED
        else:
            assert canceled != competed
            assert task.msg.count("cancellation requested") == 1
            assert task.status == TaskStatus.CANCELED
    assert outcomes <= {TaskStatus.CANCELED, TaskStatus.SUCCEEDED}
