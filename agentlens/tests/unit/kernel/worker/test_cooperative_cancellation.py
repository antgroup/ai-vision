"""Cooperative stop at task, per-sample and per-request boundaries."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import update

from agentlens.domain.enums import DiagnoserMode, DiagnoserType, TaskStatus
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.llm_judge import LLMJudge
from agentlens.infra.llm_judge.attempts import AttemptObservation, AttemptStopped, TokenUsage
from agentlens.infra.ob.engine import make_session_factory
from agentlens.infra.ob.judge_request_ledger import TaskJudgeRequestLedger
from agentlens.infra.ob.models import DiagnoserModel
from agentlens.infra.ob.tables.dataset_table import DatasetTable
from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
from agentlens.infra.ob.tables.heartbeat_table import HeartbeatTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker.runner import Runner
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.web.routes.task import _out
from tests.unit.kernel.worker.test_runner import _seed_world


def _seed_window(session, signoz):
    task = _seed_world(session, signoz)
    session.execute(
        update(DiagnoserModel).values(
            type=DiagnoserType.CUSTOM.value,
            mode=DiagnoserMode.LLM.value,
            spec={"prompt": "Check {{trace_id}}", "metrics": [{"name": "quality"}]},
        )
    )
    session.commit()
    signoz._tables["trace"] = [{"agent_uuid": "A", "trace_id": f"t-{i:03d}"} for i in range(1, 101)]
    return task


def _run(sf, task, signoz, stats):
    with sf() as session:
        runner = Runner(
            task_table=TaskTable(session),
            job_table=JobTable(session),
            dataset_table=DatasetTable(session),
            diagnoser_table=DiagnoserTable(session),
            trace_store=TraceStore(signoz),
            record_store=DiagnosisRecordStore(
                signoz, InMemoryAntcollectorClient(signoz._tables), table="records"
            ),
            task_stats_store=stats,
            self_uuid=task.worker,
            session_factory=sf,
        )
        runner._run_sync(task.uuid)
        assert not runner._executor_cache


def _reply(usage=None):
    data = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {"metrics": [{"name": "quality", "verdict": "good", "reason": "ok"}]}
                    )
                }
            }
        ]
    }
    if usage is not None:
        data["usage"] = usage
    return data


@pytest.mark.parametrize("status", [200, 429, 503])
def test_100_samples_cancel_while_response_is_pending(
    engine, session, signoz_inmem, monkeypatch, status
):
    task = _seed_window(session, signoz_inmem)
    sf = make_session_factory(engine)
    arrived, release = Event(), Event()
    posts = []
    stats = Mock()

    def slow_provider(request):
        prompt = json.loads(request.content)["messages"][-1]["content"]
        posts.append(prompt)
        if len(posts) == 3:
            arrived.set()
            assert release.wait(10)
            return httpx.Response(status, json=_reply({"total_tokens": 0}))
        return httpx.Response(200, json=_reply({"total_tokens": 7} if len(posts) == 1 else None))

    judge = LLMJudge(
        "https://example.test/v1",
        "fixture",
        "slow",
        backoff_sec=0,
        max_retries=3,
        transport=httpx.MockTransport(slow_provider),
    )
    monkeypatch.setattr("agentlens.diagnoser.executors.llm.base._build_judge", lambda _: judge)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_run, sf, task, signoz_inmem, stats)
        try:
            assert arrived.wait(10)
            with sf() as control:
                table = TaskTable(control)
                assert table.cas_cancel(task.uuid)
                accepted = table.get_by_uuid(task.uuid)
                assert accepted.status == TaskStatus.RUNNING
                assert accepted.cancel_requested_at and not accepted.finished_at
                assert table.cas_cancel(task.uuid)
                assert table.get_by_uuid(task.uuid).msg == accepted.msg
                assert not future.done()
        finally:
            release.set()
        future.result(15)
    assert judge._client.is_closed
    assert len(posts) == 3
    assert all(f"t-{n:03d}" in body for n, body in enumerate(posts, 1))
    stats.write_terminal_snapshots.assert_not_called()
    with sf() as check:
        table = TaskTable(check)
        result = _out(table.get_by_uuid(task.uuid))
        assert result.status == TaskStatus.CANCELED and result.finished_at
        assert result.attempt == 1 and result.stats is None
        assert not table.cas_dispatch(task.uuid, "new")
        assert table.count_assigned_by_workers([task.worker]).get(task.worker, 0) == 0
        usage = result.judge_request_summary
        assert usage.total_cap is None and usage.reserved_slots == 3
        assert usage.response_confirmed_attempts == 3 and usage.unknown_attempts == 0
        assert usage.total_tokens is None
        assert usage.known_token_totals["total_tokens"] == 7
        assert usage.usage_known_attempts["total_tokens"] == 2


def _started(session, signoz):
    task = _seed_world(session, signoz)
    assert TaskTable(session).cas_start_running(task.uuid, task.worker)
    return task


@pytest.mark.parametrize(
    "action", ["mark_succeeded", "mark_failed", "defer_running", "restart", "rescue", "exhausted"]
)
def test_cancellation_wins_over_completion_and_recovery(session, signoz_inmem, action):
    task = _started(session, signoz_inmem)
    tasks = TaskTable(session)
    assert tasks.cas_cancel(task.uuid)
    if action == "restart":
        assert tasks.reset_orphaned_by_worker(task.worker, max_task_attempts=1) == (0, 0)
    elif action in ("rescue", "exhausted"):
        RescueLoop(
            task_table=tasks,
            heartbeat_table=HeartbeatTable(session),
            dispatch_timeout_sec=60,
            alive_threshold_sec=60,
            max_task_attempts=1 if action == "exhausted" else 2,
        )._rescue_running_dead_worker()
    else:
        assert not getattr(tasks, action)(task.uuid, task.worker, 1)
    result = tasks.get_by_uuid(task.uuid)
    assert result.status == TaskStatus.CANCELED and result.stats is None
    assert result.attempt == 1 and result.finished_at
    assert tasks.cas_cancel(task.uuid)
    assert not tasks.cas_start_running(task.uuid, task.worker)
    assert not tasks.cas_dispatch(task.uuid, "new")


def test_concurrent_cancel_and_finish_have_one_winner(session, engine, signoz_inmem):
    task = _started(session, signoz_inmem)
    sf = make_session_factory(engine)
    barrier = Barrier(5)

    def compete(index):
        with sf() as s:
            tasks = TaskTable(s)
            barrier.wait(timeout=10)
            if not index:
                return tasks.mark_succeeded(task.uuid, task.worker, 1)
            return tasks.cas_cancel(task.uuid)

    with ThreadPoolExecutor(max_workers=5) as pool:
        won, *accepted = pool.map(compete, range(5))
    assert accepted == [not won] * 4
    with sf() as s:
        result = TaskTable(s).get_by_uuid(task.uuid)
    assert result.status == (TaskStatus.SUCCEEDED if won else TaskStatus.CANCELED)
    assert result.finished_at and result.msg.count("canceled") == int(not won)


def test_lost_worker_retains_late_usage_but_cannot_issue_new_requests(
    engine, session, signoz_inmem
):
    task = _started(session, signoz_inmem)
    ledger = TaskJudgeRequestLedger(make_session_factory(engine))
    hooks = ledger.observe_window(task.uuid, task.worker, 1)
    ticket = hooks.claim()
    hooks.dispatch(ticket)
    tasks = TaskTable(session)
    assert tasks.cas_cancel(task.uuid)
    assert tasks.reset_orphaned_by_worker(task.worker) == (0, 0)
    assert ledger.summary(task.uuid).unknown_attempts == 1
    with pytest.raises(AttemptStopped):
        hooks.dispatch(hooks.claim())
    observation = AttemptObservation(
        "response", 200, usage=TokenUsage.from_response({"usage": {"total_tokens": 0}})
    )
    hooks.finish(ticket, observation)
    hooks.finish(ticket, observation)
    usage = ledger.summary(task.uuid)
    assert usage.total_tokens == 0 and usage.reserved_slots == 1
    assert usage.input_tokens is None
    assert tasks.get_by_uuid(task.uuid).status == TaskStatus.CANCELED
