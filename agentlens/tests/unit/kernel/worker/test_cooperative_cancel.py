"""真实任务表、Runner 和 Judge 客户端，使用可控的本地慢响应。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from threading import Barrier, Event
from types import SimpleNamespace

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from agentlens.diagnoser.executors.llm import base
from agentlens.domain.enums import DiagnoserMode, DiagnoserType, TaskStatus
from agentlens.domain.execution_policy import bounded_core_execution_policy
from agentlens.domain.execution_revision import EXECUTOR_REVISION
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.llm_judge import LLMJudge
from agentlens.infra.llm_judge.attempts import AttemptAuditError, AttemptObservation, TokenUsage
from agentlens.infra.ob.judge_request_ledger import TaskJudgeRequestLedger
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker import runner
from agentlens.kernel.worker.cancellation import EvaluationStopped, TaskControl
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.web.deps import get_task_table
from agentlens.web.routes.task import router
from tests.unit.diagnoser.projection_factory import projection_from_dict
from tests.unit.diagnoser.test_rule_identity_v3 import existing, task_inputs


@pytest.fixture
def sessions(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'tasks.db'}")

    @sa.event.listens_for(engine, "connect")
    def connect(db, _):
        db.create_function("concat", -1, lambda *values: "".join(values))

    metadata = sa.MetaData()
    table = TaskModel.__table__.to_metadata(metadata)
    table.c.id.type = sa.Integer()
    metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory.begin() as db:
        db.add(
            TaskModel(
                uuid="task",
                job_uuid="job",
                worker="worker",
                status="dispatched",
                scheduled_at=datetime.now(),
            )
        )
    yield factory
    engine.dispose()


@pytest.fixture
def api(sessions):
    app = FastAPI()
    app.include_router(router)

    def tasks():
        with sessions() as db:
            yield TaskTable(db)

    app.dependency_overrides[get_task_table] = tasks
    with TestClient(app) as client:
        yield client


def simulate(sessions, terminal, samples):
    rule = existing(type=DiagnoserType.CUSTOM)
    rule.mode = DiagnoserMode.LLM
    rule.spec = {"prompt": "Review the answer", "metrics": [{"name": "quality"}]}
    job, dataset = task_inputs(rule)
    dataset.spec["runtime_type"] = "langchain"
    dataset.spec["query"] = {"table": "traces"}
    with sessions() as db:
        worker = runner.Runner(
            task_table=TaskTable(db),
            job_table=SimpleNamespace(get_by_uuid=lambda _: job),
            dataset_table=SimpleNamespace(get_by_uuid=lambda _: dataset),
            diagnoser_table=SimpleNamespace(get_by_uuid=lambda _: rule),
            trace_store=samples,
            record_store=DiagnosisRecordStore(None, InMemoryAntcollectorClient(), table="records"),
            task_stats_store=SimpleNamespace(
                is_native_window_table=lambda _: False,
                write_terminal_snapshots=lambda **kw: terminal.append(kw),
            ),
            self_uuid="worker",
            session_factory=sessions,
        )
        worker._run_sync("task")
        assert not worker._executor_cache


class Samples:
    ids = [f"sample-{i}" for i in range(1, 101)]

    def read_trace_targets(self, *args):
        return list(self.ids), [{"trace_id": k} for k in self.ids]

    def read_trace_spans_batch_range(self, spec, keys, start, end):
        return [{"trace_id": k, "span_id": k} for k in keys]


@pytest.mark.parametrize("slow_status", [200, 429])
def test_cancel_during_slow_request(sessions, api, monkeypatch, slow_status):
    sent, release = Event(), Event()
    terminal, projected, calls = [], [], []

    def project(trace):
        projected.append(trace.trace_id)
        return replace(
            trace,
            projection=projection_from_dict(
                {"runtime_type": "langchain", "timestamp": "2026-12-01T12:00:00"}
            ),
        )

    def post(_request):
        calls.append(projected[-1])
        if len(calls) == 3:
            sent.set()
            assert release.wait(10)
        status = slow_status if len(calls) == 3 else 200
        usage = (
            {"prompt_tokens": 0, "completion_tokens": 7}
            if len(calls) != 2
            else {"prompt_tokens": 0}
        )
        return httpx.Response(
            status,
            json={
                "usage": usage,
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"metrics":[{"name":"quality",'
                                '"verdict":"good","reason":"complete"}]}'
                            )
                        }
                    }
                ],
            },
        )

    judge = LLMJudge(
        "https://example.test/v1",
        "dummy",
        "slow",
        backoff_sec=0,
        transport=httpx.MockTransport(post),
    )
    monkeypatch.setattr(base, "_build_judge", lambda _: judge)
    monkeypatch.setattr(runner, "project_trace", project)
    url = "/api/v1/task/task"
    history = "/api/v1/tasks?job_uuid=job"
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(simulate, sessions, terminal, Samples())
        try:
            assert sent.wait(5), api.get(url).json()
            assert api.get(url).json()["status"] == "running"
            accepted = api.post(url + "/cancel").json()
            assert accepted["status"] == "canceling" and accepted["finished_at"] is None
            assert api.post(url + "/cancel").json() == accepted
            assert api.get(history).json()["items"] == [accepted]
            assert accepted["judge_request_summary"]["unknown_attempts"] == 1
            assert not work.done()
            with sessions() as db:
                tasks = TaskTable(db)
                assert tasks.count_assigned_by_workers(["worker"]) == {"worker": 1}
                assert tasks.find_active_by_job("job").status == TaskStatus.CANCELING
        finally:
            release.set()
        work.result(timeout=5)
    stopped = api.get(url).json()
    assert stopped["status"] == "canceled" and stopped["finished_at"]
    assert stopped["stats"] is None and terminal == []
    assert api.post(url + "/cancel").json() == stopped
    assert api.get(history).json()["items"] == [stopped]
    assert api.get(history + "&status=succeeded").json()["total"] == 0
    assert calls == projected == Samples.ids[:3]
    assert judge._client.is_closed
    summary = stopped["judge_request_summary"]
    assert summary["reserved_slots"] == summary["response_confirmed_attempts"] == 3
    assert summary["input_tokens"] == 0 and summary["total_tokens"] is None
    assert summary["output_tokens"] is None and summary["known_token_totals"]["output_tokens"] == 14
    assert summary["usage_known_attempts"]["output_tokens"] == 2
    assert summary["total_cap"] is None and summary["unknown_attempts"] == 0
    with sessions() as db:
        tasks = TaskTable(db)
        assert tasks.count_assigned_by_workers(["worker"]) == {"worker": 0}
        assert tasks.find_active_by_job("job") is None
        assert not tasks.cas_dispatch("task", "new")
    print(
        f"100 samples, response {slow_status}, running -> canceling (1 in flight) -> canceled, "
        f"{len(projected)} samples started, {len(calls)} requests, "
        "known output 14 across 2 responses, no quality snapshots"
    )


@pytest.mark.parametrize("restart", [True, False])
def test_recovery_finishes_cancel_without_restart(sessions, restart):
    with sessions() as db:
        tasks = TaskTable(db)
        assert tasks.cas_start_running("task", "worker")
        assert tasks.cas_cancel("task")
        assert not tasks.finish_cancellation("task", "other", 1)
        assert not tasks.finish_cancellation("task", "worker", 0)
        if restart:
            assert tasks.reset_orphaned_by_worker("worker") == (0, 0)
        else:
            alive = [SimpleNamespace(uuid="worker")]
            rescue = RescueLoop(
                task_table=tasks,
                heartbeat_table=SimpleNamespace(list_alive=lambda _: alive),
                dispatch_timeout_sec=1,
                alive_threshold_sec=1,
            )
            rescue._tick_sync()
            assert tasks.get_by_uuid("task").status == TaskStatus.CANCELING
            alive.clear()
            rescue._tick_sync()
        assert tasks.get_by_uuid("task").status == TaskStatus.CANCELED
        assert not tasks.finish_cancellation("task", "worker", 1)
        assert not tasks.cas_dispatch("task", "new")
        assert not tasks.cas_start_running("task", "worker")
        assert not tasks.mark_failed("task", "worker", 1)
        assert not tasks.mark_succeeded("task", "worker", 1)
        assert tasks.list_pending() == []


@pytest.mark.parametrize("terminal", ["mark_succeeded", "mark_failed"])
def test_completion_races_cancellation(sessions, terminal):
    barrier = Barrier(2)
    with sessions() as db:
        assert TaskTable(db).cas_start_running("task", "worker")

    def race(cancel):
        with sessions() as db:
            tasks = TaskTable(db)
            barrier.wait(timeout=5)
            return (
                tasks.cas_cancel("task")
                if cancel
                else getattr(tasks, terminal)("task", "worker", 1)
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        canceled, completed = pool.map(race, (True, False))
    assert canceled != completed
    with sessions() as db:
        tasks = TaskTable(db)
        assert tasks.finish_cancellation("task", "worker", 1) is canceled
        result = tasks.get_by_uuid("task")
        assert result.finished_at and result.status == ("canceled" if canceled else terminal[5:])
        assert tasks.cas_cancel("task") is canceled
        assert not tasks.mark_failed("task", "worker", 1)
        assert not tasks.mark_succeeded("task", "worker", 1)


@pytest.mark.parametrize("bounded", [False, True])
def test_dispatch_fence_and_late_usage_after_loss(sessions, bounded):
    if bounded:
        with sessions.begin() as db:
            db.execute(
                sa.update(TaskModel).values(
                    execution_snapshot={
                        "executor_revision": EXECUTOR_REVISION,
                        "execution_policy": bounded_core_execution_policy(["trace"]),
                    }
                )
            )
    with sessions() as db:
        assert TaskTable(db).cas_start_running("task", "worker")
    ledger = TaskJudgeRequestLedger(sessions)
    hooks = (
        ledger.bind("task", "worker", 1, "case")
        if bounded
        else ledger.window_hooks("task", "worker", 1)("trace")
    )
    active = hooks.claim()
    hooks.dispatch(active)
    waiting = hooks.claim()
    with sessions() as db:
        tasks = TaskTable(db)
        assert tasks.cas_cancel("task")
        with pytest.raises(AttemptAuditError):
            hooks.dispatch(waiting)
        with pytest.raises(EvaluationStopped):
            TaskControl(sessions, "task", "worker", 1).check()
        tasks.reset_orphaned_by_worker("worker")
    obs = AttemptObservation(
        "response", 200, usage=TokenUsage.from_response({"usage": {"completion_tokens": 7}})
    )
    hooks.finish(active, obs)
    hooks.finish(active, obs)
    summary = ledger.summary("task")
    assert summary.response_confirmed_attempts == 1
    assert summary.known_token_totals["output_tokens"] == 7
    assert summary.total_tokens is None and summary.unknown_attempts == int(bounded)
    with sessions() as db:
        assert TaskTable(db).get_by_uuid("task").status == TaskStatus.CANCELED


def test_simultaneous_cancel_is_idempotent(sessions):
    with sessions() as db:
        assert TaskTable(db).cas_start_running("task", "worker")
    barrier = Barrier(2)

    def cancel(_):
        with sessions() as db:
            barrier.wait(timeout=5)
            return TaskTable(db).cas_cancel("task")

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(cancel, range(2))) == [True, True]
    with sessions() as db:
        t = TaskTable(db).get_by_uuid("task")
        assert t.status == TaskStatus.CANCELING and t.msg.count("cancellation requested") == 1


def test_window_run_keeps_normal_completion_and_has_no_artificial_cap(sessions, api, monkeypatch):
    terminal, calls = [], []

    def post(_request):
        calls.append(1)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"metrics":[{"name":"quality","verdict":"good","reason":"complete"}]}'
                            )
                        }
                    }
                ],
            },
        )

    judge = LLMJudge(
        "https://example.test/v1",
        "dummy",
        "model",
        backoff_sec=0,
        transport=httpx.MockTransport(post),
    )
    monkeypatch.setattr(base, "_build_judge", lambda _: judge)
    monkeypatch.setattr(
        runner,
        "project_trace",
        lambda trace: replace(
            trace,
            projection=projection_from_dict(
                {"runtime_type": "langchain", "timestamp": "2026-12-01T12:00:00"}
            ),
        ),
    )
    simulate(sessions, terminal, Samples())
    result = api.get("/api/v1/task/task").json()
    assert result["status"] == "succeeded", result["msg"]
    assert result["judge_request_summary_state"] == "not_enabled"
    assert result["stats"]["diagnosers"]["managed"]["quality"]["good"] == 100
    assert len(calls) == 100 and len(terminal) == 1 and judge._client.is_closed
    with sessions() as db:
        task = TaskTable(db).get_by_uuid("task")
        assert task.judge_request_ledger["pending"] == []
        assert task.judge_request_ledger["responses"] == 100
        assert not TaskTable(db).cas_cancel("task")
