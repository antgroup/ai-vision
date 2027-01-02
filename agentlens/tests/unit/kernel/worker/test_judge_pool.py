import asyncio
from concurrent.futures import Future
from threading import Event
from types import SimpleNamespace

import httpx
import pytest

from agentlens.domain.enums import DiagnoserMode, DiagnoserType
from agentlens.infra.llm_judge import JudgeUnavailable, LLMJudge
from agentlens.infra.llm_judge.admission import current_admission
from agentlens.infra.llm_judge.attempts import TrialAttempts
from agentlens.kernel.worker import runner
from agentlens.kernel.worker.judge_pool import WorkerJudgePool
from tests.unit.diagnoser.projection_factory import trace_from_dict
from tests.unit.kernel.worker.test_runner import _test_record


def _runner():
    return runner.Runner(
        task_table=None,
        job_table=None,
        dataset_table=None,
        diagnoser_table=None,
        trace_store=None,
        record_store=None,
        self_uuid="worker",
    )


@pytest.fixture
def pool(monkeypatch):
    instance = WorkerJudgePool(workers=12, per_connection=8)
    monkeypatch.setattr(runner, "_JUDGE_POOL", instance)
    yield instance
    instance.shutdown()


def test_runner_does_not_starve_rules_or_another_connection(pool):
    # Eight blocked checks would exhaust the old shared pool. Submit all of
    # them before the healthy check and Rule on the same Trace.
    healthy, rule = Event(), Event()
    observed = []

    def check(key):
        def evaluate(trace):
            binding = current_admission.get()
            if key == "slow":
                if not healthy.wait(2) or not rule.wait(2):
                    observed.append("starved")
            else:
                (healthy if key == "fast" else rule).set()
            observed.append((key, binding.gate if binding else None))
            return _test_record(trace.trace_id)

        return SimpleNamespace(applicability_skip=lambda trace: None, evaluate=evaluate)

    prepared = []
    for i, key in enumerate(["slow"] * 8 + ["fast", "rule"]):
        diag = SimpleNamespace(
            uuid=str(i),
            name=key,
            space_uuid="one",
            type=DiagnoserType.BUILTIN,
            mode=DiagnoserMode.RULE if key == "rule" else DiagnoserMode.LLM,
            spec={"model_connection_uuid": key, "metrics": [{"name": "quality"}]},
        )
        prepared.append({"diagnoser": diag, "executor": check(key)})
    trace = trace_from_dict(
        {
            "runtime_type": "codex",
            "trace_id": "t",
            "user_query": "question",
            "agent_output": "answer",
        }
    )
    _runner()._evaluate_all(
        SimpleNamespace(uuid="task"),
        SimpleNamespace(spec={}),
        [],
        [trace],
        runner._RunAcc(),
        prepared=prepared,
    )
    assert len(observed) == 10
    assert ("rule", None) in observed
    gates = dict(observed)
    assert all(gate is gates[key] for key, gate in observed)
    assert gates["slow"] is not None and gates["fast"] is not gates["slow"]
    assert current_admission.get() is None


def test_retains_pause_between_checks_but_never_shares_between_spaces(pool):
    def pause():
        gate = current_admission.get().gate
        gate.throttled("60")
        return gate

    def inspect():
        return current_admission.get().gate

    first = pool.submit(("one", "model"), Event(), pause).result(1)
    assert pool.submit(("one", "model"), Event(), inspect).result(1) is first
    assert pool.submit(("two", "model"), Event(), inspect).result(1) is not first


def test_full_connection_releases_all_slots_on_cancel_before_start(pool, monkeypatch):
    monkeypatch.setattr(pool._pool, "submit", lambda run: Future())
    key = ("space", "A")
    pending = [pool.submit(key, Event(), lambda: None) for _ in range(8)]
    assert pool.submit(key, Event(), lambda: None) is None
    assert all(future.cancel() for future in pending)
    assert pool.submit(key, Event(), lambda: None).cancel()


async def test_abandoning_runner_wait_does_not_spend_budget_or_send_later(pool, monkeypatch):
    worker = _runner()
    started = Event()
    hooks = TrialAttempts()
    calls = []
    judge = LLMJudge(
        "https://example.test",
        "fixture",
        "m",
        transport=httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(500)),
    )

    def check():
        current_admission.get().gate.throttled("60")
        started.set()
        with pytest.raises(JudgeUnavailable):
            judge.judge("x", attempts=hooks)

    def run(task_uuid):
        pool.submit(("one", "model"), worker._abandoned, check).result(2)

    monkeypatch.setattr(worker, "_run_sync", run)
    task = asyncio.create_task(worker.run("task"))
    try:
        assert await asyncio.to_thread(started.wait, 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        assert not calls and hooks.reserved == 0
        assert pool._scheduled == 0
    finally:
        judge.close()
