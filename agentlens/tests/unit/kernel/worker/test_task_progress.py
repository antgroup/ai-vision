"""Attempt fencing, concurrent timings and an offline Runner → Task API exercise."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event

from agentlens.diagnoser.executors.llm import base
from agentlens.domain.enums import DiagnoserType, ModelConnectionStatus
from agentlens.domain.errors import Conflict
from agentlens.infra.llm_judge import LLMJudge
from agentlens.infra.ob.engine import make_engine, make_session_factory
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker import progress
from agentlens.kernel.worker.progress import AttemptProgress
from agentlens.kernel.worker.runner import Runner
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnosis_stats_service import DiagnosisStatsService
from agentlens.service.execution_snapshot import build_execution_snapshot
from agentlens.web.deps import get_session
from agentlens.web.routes.task import router
from tests.unit.diagnoser.test_core_execution_policy import inputs
from tests.unit.service.test_task_stats_store import _store


def test_recent_rates_expire_and_parallel_work_includes_in_flight_checks(monkeypatch):
    now = 0
    monkeypatch.setattr(progress, "monotonic", lambda: now)
    observer = AttemptProgress()
    observer.stage("trace_query")
    now = 2
    initial = observer.snapshot(1)
    assert initial.total_samples is initial.total_checks is None
    assert initial.stage_ms["trace_query"] == 2000
    definition, *_ = inputs()
    observer.selected(100, [replace(definition, uuid=str(i)) for i in range(3)])
    observer.stage("evaluation")
    observer.advance(samples=10, checks=30)
    with observer.evaluating("0"), observer.evaluating("1"), observer.evaluating("2"):
        now = 5
        live = observer.snapshot(1)
        assert (live.total_samples, live.total_checks) == (100, 300)
        assert (live.samples_per_second, live.checks_per_second) == (2, 6)
        assert (live.elapsed_ms, live.cumulative_work_ms) == (5000, 9000)
        assert all(e.active_ms == 3000 for e in live.evaluators)
    now = 36
    idle = observer.snapshot(1)
    assert (idle.completed_samples, idle.completed_checks) == (10, 33)
    assert idle.samples_per_second == idle.checks_per_second == 0
    assert idle.recent_window_ms == 30_000
    assert all(e.active_ms is None for e in idle.evaluators)


@pytest.fixture
def task_sessions(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'progress.sqlite'}")

    @event.listens_for(engine, "connect")
    def concat(connection, _):
        connection.create_function("concat", -1, lambda *values: "".join(values))

    TaskModel.__table__.create(engine)
    sessions = make_session_factory(engine)
    with sessions.begin() as session:
        session.add(
            TaskModel(
                id=1,
                uuid="t",
                job_uuid="job",
                status="dispatched",
                worker="w",
                scheduled_at=datetime.now(),
            )
        )
    yield sessions
    engine.dispose()


@pytest.fixture
def task_api(task_sessions):
    app = FastAPI()
    app.include_router(router)

    def session():
        with task_sessions() as current:
            yield current

    app.dependency_overrides[get_session] = session
    with TestClient(app) as client:
        yield client


def test_progress_cas_survives_rescue_and_never_reorders_or_overwrites_final_stats(
    task_sessions, task_api
):
    def detail():
        response = task_api.get("/api/v1/task/t")
        assert response.status_code == 200
        return response.json()

    observer = AttemptProgress()
    first = observer.snapshot(1)
    second = observer.snapshot(1)
    with task_sessions() as session:
        tasks = TaskTable(session)
        assert not tasks.write_progress("t", "w", first)
        assert tasks.cas_start_running("t", "w")
        modified = detail()["gmt_modified"]
        assert not tasks.write_progress("t", "other", first)
        assert tasks.write_progress("t", "w", second)
        assert not tasks.write_progress("t", "w", first)
        assert not tasks.write_progress("t", "w", second)
        current = detail()
        assert current["progress"] == second.model_dump(mode="json")
        assert current["stats"] is None and current["gmt_modified"] == modified
        rows = task_api.get("/api/v1/tasks", params={"job_uuid": "job"}).json()["items"]
        assert rows[0]["progress"] == current["progress"]
        assert tasks.reset_orphaned_by_worker("w") == (1, 0)
        assert detail()["progress"] is None
        assert tasks.cas_dispatch("t", "w")
        assert tasks.cas_start_running("t", "w")
        assert not tasks.write_progress("t", "w", observer.snapshot(1))
        assert tasks.write_progress("t", "w", AttemptProgress().snapshot(2))
        assert detail()["progress"]["attempt"] == 2
        stats = {"source": {"total": 3}, "diagnosers": {}}
        assert tasks.mark_failed("t", "w", 2, stats=stats)
        assert not tasks.write_progress("t", "w", observer.snapshot(2))
        assert detail()["progress"] is None and detail()["stats"] == stats


def test_task_api_hides_malformed_foreign_and_retired_progress(task_sessions, task_api):
    observer = AttemptProgress()
    snapshot = observer.snapshot(1).model_dump(mode="json")
    for payload, deleted in [
        (None, False),
        ({"unexpected": "private"}, False),
        ({**snapshot, "attempt": 2}, False),
        (snapshot, True),
    ]:
        with task_sessions.begin() as session:
            task = session.get(TaskModel, 1)
            task.attempt = 1
            task.status = "running"
            task.progress = payload
            task.execution_snapshot = {"source_data_deleted": True} if deleted else None
        response = task_api.get("/api/v1/task/t")
        assert response.status_code == 200
        assert response.json()["progress"] is None
        assert "private" not in response.text
    with task_sessions() as session:
        assert not TaskTable(session).write_progress("t", "w", observer.snapshot(1))


def test_claim_rolls_back_on_read_error_and_refreshes_cached_rows(task_sessions, monkeypatch):
    with task_sessions() as session:
        table = TaskTable(session)
        assert table.claim_running("t", "wrong-worker") is None
        assert table.cas_start_running("t", "wrong-worker") is False

        def unavailable(*args):
            raise RuntimeError("read failed")

        with monkeypatch.context() as patch:
            patch.setattr(session, "scalars", unavailable)
            with pytest.raises(RuntimeError, match="read failed"):
                table.claim_running("t", "w")
        cached = session.get(TaskModel, 1)
        assert cached.status == "dispatched" and cached.attempt == 0
        session.commit()
        with task_sessions.begin() as other:
            other.get(TaskModel, 1).execution_snapshot = {"schema_version": 1}
        claimed = table.claim_running("t", "w")
        assert claimed.attempt == 1 and claimed.execution_snapshot == {"schema_version": 1}
        assert table.claim_running("t", "w") is None


def test_late_rescue_decision_keeps_same_worker_new_attempt(task_sessions, task_api, monkeypatch):
    with task_sessions() as session, task_sessions() as rescuer:
        tasks = TaskTable(session)
        assert tasks.cas_start_running("t", "w")
        rescue = RescueLoop(
            task_table=TaskTable(rescuer),
            heartbeat_table=SimpleNamespace(list_alive=lambda _: []),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
        )
        execute = rescuer.execute

        def race(statement, *args, **kwargs):
            if statement.is_update:
                assert tasks.reset_orphaned_by_worker("w") == (1, 0)
                assert tasks.cas_dispatch("t", "w")
                assert tasks.claim_running("t", "w").attempt == 2
                assert tasks.write_progress("t", "w", AttemptProgress().snapshot(2))
            return execute(statement, *args, **kwargs)

        monkeypatch.setattr(rescuer, "execute", race)
        rescue._rescue_running_dead_worker()
        current = task_api.get("/api/v1/task/t").json()
        assert current["status"] == "running"
        assert current["attempt"] == current["progress"]["attempt"] == 2


@pytest.mark.parametrize("outcome", ["success", "failure", "defer", "source_deleted"])
def test_rescue_after_start_commit_cannot_lend_the_new_attempt_to_the_old_runner(
    monkeypatch, task_sessions, task_api, outcome
):
    _, job, dataset, _ = inputs()
    job.diagnoser_uuids = []
    dataset.spec["query"]["table"] = "signoz_traces"
    owner = AttemptProgress()
    owner.stage("hydration")
    current = owner.snapshot(2)
    attempted = Event()
    writes = []
    original_write = TaskTable.write_progress

    def observe(table, uuid, worker, observation):
        # A failed first tick lets the old observer send a higher sequence than the new one.
        if observation.sequence == 1:
            raise RuntimeError("delayed first publication")
        accepted = original_write(table, uuid, worker, observation)
        writes.append((observation.attempt, accepted))
        attempted.set()
        return accepted

    def read(*args):
        assert attempted.wait(5)
        if outcome == "failure":
            raise RuntimeError("late read failed")
        if outcome == "defer":
            raise Conflict("source_busy")
        return [], []

    def deleted(*args):
        raise Conflict("source_data_deleted")

    with task_sessions() as old, task_sessions() as new:
        tasks = TaskTable(new)
        commit = old.commit

        def rescue_after_commit():
            # Pause the first Runner exactly as its start transaction returns.
            commit()
            monkeypatch.setattr(old, "commit", commit)
            assert tasks.reset_orphaned_by_worker("w") == (1, 0)
            assert tasks.cas_dispatch("t", "w")
            assert tasks.cas_start_running("t", "w") is True
            assert tasks.write_progress("t", "w", current)
            monkeypatch.setattr(TaskTable, "write_progress", observe)

        monkeypatch.setattr(old, "commit", rescue_after_commit)
        monkeypatch.setattr(progress, "PUBLISH_INTERVAL_SECONDS", 0.02)
        runner = Runner(
            task_table=TaskTable(old),
            job_table=SimpleNamespace(get_by_uuid=lambda _: job),
            dataset_table=SimpleNamespace(get_by_uuid=lambda _: dataset),
            diagnoser_table=None,
            trace_store=SimpleNamespace(read_trace_targets=read),
            record_store=None,
            self_uuid="w",
            session_factory=task_sessions,
            trace_deletion=(
                SimpleNamespace(writers=deleted) if outcome == "source_deleted" else None
            ),
        )
        runner._run_sync("t")
        during = task_api.get("/api/v1/task/t").json()
        if outcome == "source_deleted":
            assert not writes
        else:
            assert writes == [(1, False)]
        assert (during["status"], during["attempt"]) == ("running", 2)
        assert during["progress"] == current.model_dump(mode="json")
        assert during["finished_at"] is None and during["stats"] is None
        final = {"source": {"total": 100}, "diagnosers": {}}
        assert tasks.mark_succeeded("t", "w", 2, stats=final)
        assert not tasks.mark_failed("t", "w", 1)
        assert task_api.get("/api/v1/task/t").json()["stats"] == final


def test_same_traces_slow_retrieval_and_slow_judge_have_identical_results(
    monkeypatch, task_sessions, task_api
):
    template, job, dataset, connection = inputs()
    dataset.spec = {"runtime_type": "langfuse-sdk", "query": {"table": "signoz_traces"}}
    connection.status = ModelConnectionStatus.AVAILABLE
    judges = [
        replace(
            template,
            uuid=name,
            name=name,
            type=DiagnoserType.CUSTOM,
            spec={
                "model_connection_uuid": connection.uuid,
                "prompt": name + " {{trace_id}}",
                "metrics": [{"name": "quality"}],
            },
        )
        for name in ("Accuracy", "Clarity", "Relevance")
    ]
    job.diagnoser_uuids = [d.uuid for d in judges]
    snapshot = build_execution_snapshot(
        job, dataset, judges, model_connections={connection.uuid: connection}
    )
    rows = [
        {
            "trace_id": trace_id,
            "span_id": "root",
            "parent_span_id": "",
            "name": "AGENT",
            "attributes.gen_ai.span.kind": "AGENT",
            "attributes.aivision.request.input": "Synthetic question",
            "attributes.aivision.request.output": "Synthetic answer",
            "start_time_unix_nano": 100,
            "end_time_unix_nano": 300,
            "status_code": 1,
        }
        for trace_id in ("trace-a", "trace-b")
    ]

    monkeypatch.setattr(progress, "PUBLISH_INTERVAL_SECONDS", 0.05)
    writes = []
    original_write = TaskTable.write_progress

    def run(slow_stage):
        store, tables = _store()
        tables["signoz_traces"] = rows
        traces = TraceStore(store.reader)
        release = Event()
        observed = Event()
        calls = []

        def write(table, uuid, worker, observation):
            writes.append(time.monotonic())
            if len(writes) == 1:
                raise RuntimeError("simulated update outage")
            accepted = original_write(table, uuid, worker, observation)
            if (
                accepted
                and observation.stage == slow_stage
                and observation.completed_checks == (5 if slow_stage == "evaluation" else 0)
            ):
                observed.set()
            return accepted

        monkeypatch.setattr(TaskTable, "write_progress", write)

        def respond(request):
            prompt = json.loads(request.content)["messages"][-1]["content"]
            calls.append(prompt)
            if slow_stage == "evaluation" and "Accuracy" in prompt and "trace-b" in prompt:
                assert release.wait(5)
            result = {"metrics": [{"name": "quality", "verdict": "good", "reason": "OK"}]}
            return httpx.Response(
                200, json={"choices": [{"message": {"content": json.dumps(result)}}]}
            )

        monkeypatch.setattr(
            base,
            "LLMJudge",
            lambda *a, **kw: LLMJudge(*a, **kw, transport=httpx.MockTransport(respond)),
        )
        hydrate = traces.read_trace_spans_batch_range

        def read(*args):
            if slow_stage == "hydration":
                assert release.wait(5)
            return hydrate(*args)

        monkeypatch.setattr(traces, "read_trace_spans_batch_range", read)
        with task_sessions.begin() as session:
            task = session.get(TaskModel, 1)
            task.status = "dispatched"
            task.attempt = 0
            task.finished_at = None
            task.execution_snapshot = snapshot

        with task_sessions() as session, ThreadPoolExecutor(max_workers=1) as pool:
            runner = Runner(
                task_table=TaskTable(session),
                job_table=None,
                dataset_table=None,
                diagnoser_table=None,
                trace_store=traces,
                record_store=None,
                model_connection_table=SimpleNamespace(get_in_space=lambda *_: connection),
                task_stats_store=store,
                self_uuid="w",
                session_factory=task_sessions if slow_stage else None,
            )
            future = pool.submit(runner._run_sync, "t")
            try:
                if slow_stage:
                    assert observed.wait(4)
                    task = task_api.get("/api/v1/task/t").json()
                    live = task["progress"]
                    assert live["stage"] == slow_stage and live["stage_ms"][slow_stage] > 0
                    assert task["stats"] is None
                    assert "trace-a" not in json.dumps(live)
                    assert (live["total_samples"], live["total_checks"]) == (2, 6)
                    if slow_stage == "evaluation":
                        assert (live["completed_samples"], live["completed_checks"]) == (1, 5)
                        active = [e for e in live["evaluators"] if e["active_ms"] is not None]
                        assert [e["diagnoser_uuid"] for e in active] == ["Accuracy"]
                    else:
                        assert live["completed_checks"] == live["cumulative_work_ms"] == 0
                    assert not DiagnosisStatsService(None, store).list_stats(job=job)["tasks"]
            finally:
                release.set()
                future.result(timeout=5)
        finished = task_api.get("/api/v1/task/t").json()
        assert finished["status"] == "succeeded" and finished["progress"] is None
        assert len(calls) == 6
        point = DiagnosisStatsService(None, store).list_stats(job=job, task_uuid="t")["tasks"][0]
        assert point["global"]["score"] == 100
        return sorted(calls), finished["stats"]

    baseline = run(None)
    assert not writes
    assert run("hydration") == run("evaluation") == baseline
    assert all(b - a >= 0.045 for a, b in zip(writes, writes[1:], strict=False))
