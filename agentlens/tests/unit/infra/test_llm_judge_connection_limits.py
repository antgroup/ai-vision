import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from agentlens.domain.enums import ModelConnectionTestError
from agentlens.infra.llm_judge import JudgeUnavailable, LLMJudge
from agentlens.infra.llm_judge.attempts import AttemptAuditError, AttemptRefused
from agentlens.infra.llm_judge.coordinator import JudgeConcurrencyConfig, JudgeConnectionCoordinator
from agentlens.kernel.worker.runner import Runner, _RunAcc
from tests.unit.diagnoser.test_general_llm_templates import trace
from tests.unit.infra.ob.test_judge_ledger_offline import store
from tests.unit.infra.test_llm_judge_coordinator import rate_limit

_OK = '{"metrics": [{"name": "quality", "verdict": "good", "reason": "ok"}]}'


def _ok():
    return httpx.Response(200, json={"choices": [{"message": {"content": _OK}}]})


class _Hooks:
    def __init__(self, fail=None, on_finish=None):
        self.events = []
        self.fail = fail
        self.on_finish = on_finish

    def claim(self):
        self.events.append("claim")
        if isinstance(self.fail, BaseException):
            raise self.fail
        if self.fail == "claim":
            raise RuntimeError("db down")
        return str(self.events.count("claim"))

    def dispatch(self, ticket):
        self.events.append("dispatch")
        if self.fail == "dispatch":
            raise RuntimeError("db down")

    def finish(self, ticket, observation):
        self.events.append("finish")
        if self.on_finish is not None:
            self.on_finish()


@pytest.fixture
def sleeps(monkeypatch):
    calls = []
    monkeypatch.setattr("agentlens.infra.llm_judge.client.time.sleep", calls.append)
    return calls


def _judge(responses, *, coordinator=None, max_retries=2, backoff_sec=5.0, **kwargs):
    requests = []

    def handler(request):
        requests.append(request)
        response = responses[min(len(requests), len(responses)) - 1]
        return response(request) if callable(response) else response

    judge = LLMJudge(
        "http://judge.test/v1",
        "secret",
        "M",
        max_retries=max_retries,
        backoff_sec=backoff_sec,
        transport=httpx.MockTransport(handler),
        coordinator=coordinator,
        **kwargs,
    )
    return judge, requests


def test_429_retry_waits_shared_cooldown_without_backoff_sleep(sleeps):
    coord = JudgeConnectionCoordinator()
    judge, requests = _judge(
        [httpx.Response(429, headers={"Retry-After": "0"}), _ok()], coordinator=coord
    )
    hooks = _Hooks()

    result = judge.judge("p", attempts=hooks)

    assert result["metrics"][0]["verdict"] == "good"
    assert sleeps == []
    assert len(requests) == 2
    assert hooks.events.count("claim") == 2
    assert coord.snapshot(judge._connection_key).phase == "ramping"


def test_non_429_retry_keeps_backoff_sleep(sleeps):
    judge, requests = _judge([httpx.Response(500), _ok()], coordinator=JudgeConnectionCoordinator())

    judge.judge("p")

    assert sleeps == [5.0]
    assert len(requests) == 2


def test_queue_rejection_consumes_no_budget(sleeps):
    coord = JudgeConnectionCoordinator(JudgeConcurrencyConfig(queue_max_wait_sec=1))
    judge, requests = _judge([_ok()], coordinator=coord)
    rate_limit(coord.acquire(judge._connection_key, timeout=0), 60)
    hooks = _Hooks()

    with pytest.raises(JudgeUnavailable) as info:
        judge.judge("p", attempts=hooks)

    assert info.value.code == ModelConnectionTestError.RATE_LIMITED
    assert "queue cooldown_exceeds_wait" in str(info.value)
    assert info.value.observations == []
    assert hooks.events == []
    assert requests == []


def test_queue_rejection_after_first_attempt_keeps_observations(sleeps):
    coord = JudgeConnectionCoordinator()
    judge, requests = _judge(
        [httpx.Response(429, headers={"Retry-After": "120"})], coordinator=coord
    )
    hooks = _Hooks()

    with pytest.raises(JudgeUnavailable) as info:
        judge.judge("p", attempts=hooks)

    assert len(requests) == 1
    assert hooks.events == ["claim", "dispatch", "finish"]
    assert len(info.value.observations) == 1
    assert info.value.observations[0]["http_status"] == 429
    assert info.value.code == ModelConnectionTestError.RATE_LIMITED
    assert coord.snapshot(judge._connection_key).cooldown_remaining_sec == pytest.approx(60, abs=1)
    assert sleeps == []


def test_expired_waiter_cannot_claim_even_if_capacity_frees_on_wakeup(monkeypatch):
    now = [0.0]
    coord = JudgeConnectionCoordinator(
        JudgeConcurrencyConfig(max_concurrency=1), clock=lambda: now[0]
    )
    judge, requests = _judge([_ok()], coordinator=coord, timeout=2)
    key = judge._connection_key
    holder = coord.acquire(key, timeout=0)

    def wake_late(timeout):
        now[0] += timeout + 1
        holder.release("success")

    monkeypatch.setattr(coord._buckets[key].cond, "wait", wake_late)
    hooks = _Hooks()
    with pytest.raises(JudgeUnavailable, match="wait_timeout"):
        judge.judge("p", attempts=hooks)
    assert not hooks.events and not requests
    assert coord.snapshot(key).queued == 0


def test_only_time_in_queue_counts_toward_shared_wait_budget(monkeypatch):
    now = [0.0]

    def clock():
        return now[0]

    monkeypatch.setattr(
        "agentlens.infra.llm_judge.client.time", SimpleNamespace(monotonic=clock, time=clock)
    )
    coord = JudgeConnectionCoordinator(clock=clock)

    def slow_response(request):
        now[0] += 31
        return httpx.Response(429, headers={"Retry-After": "1"})

    def advance(timeout):
        now[0] += timeout

    judge, requests = _judge(
        [slow_response, httpx.Response(429, headers={"Retry-After": "30"}), _ok()],
        coordinator=coord,
    )
    key = judge._connection_key
    coord.acquire(key, timeout=0).release()
    monkeypatch.setattr(coord._buckets[key].cond, "wait", advance)
    with pytest.raises(JudgeUnavailable, match="cooldown_exceeds_wait"):
        judge.judge("p")
    assert len(requests) == 2
    assert now[0] == 32


def test_closing_queued_client_frees_wait_without_reserving_ticket(monkeypatch):
    coord = JudgeConnectionCoordinator(JudgeConcurrencyConfig(max_concurrency=1, queue_max_size=1))
    judge, requests = _judge([_ok()], coordinator=coord)
    key = judge._connection_key
    ledger, row, events = store()
    waiting = threading.Event()
    holder = coord.acquire(key, timeout=0)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            cond = coord._buckets[key].cond
            wait = cond.wait

            def signal_wait(timeout):
                waiting.set()
                return wait(timeout)

            monkeypatch.setattr(cond, "wait", signal_wait)
            hooks = ledger.bind("task", "w", 1, "case")
            future = pool.submit(judge.judge, "p", attempts=hooks)
            assert waiting.wait(2)
            assert coord.snapshot(key).queued == 1
            assert row.judge_request_ledger is None and not events
            with pytest.raises(JudgeUnavailable, match="queue_full"):
                judge.judge("p", attempts=hooks)
            judge.close()
            with pytest.raises(JudgeUnavailable, match="closed"):
                future.result(timeout=2)
            assert coord.snapshot(key).queued == 0
    finally:
        holder.release()
    assert row.judge_request_ledger is None and not events and not requests


@pytest.mark.asyncio
async def test_cancelled_runner_drains_queued_diagnosis_without_claiming(monkeypatch):
    coord = JudgeConnectionCoordinator(JudgeConcurrencyConfig(max_concurrency=1))
    judge, requests = _judge([_ok()], coordinator=coord, connection_key="A")
    ledger, row, events = store()
    row.execution_snapshot["dataset"]["spec"]["query"]["table"] = "trace"
    tasks = Mock()
    tasks.get_by_uuid.return_value = row
    runner = Runner(
        task_table=tasks,
        job_table=None,
        dataset_table=None,
        diagnoser_table=None,
        trace_store=None,
        record_store=None,
        self_uuid="w",
        session_factory=ledger._sf,
    )
    monkeypatch.setattr("agentlens.kernel.worker.runner.project_trace", lambda value: value)

    def evaluate(task, job, dataset, diagnosers, spec, runtime_type):
        prepared = runner._prepare_executors(diagnosers, task)
        prepared[0]["executor"]._judge = judge
        runner._evaluate_all(task, job, diagnosers, [trace()], _RunAcc(), prepared=prepared)

    runner._run_signoz = evaluate
    holder = coord.acquire("A", timeout=0)
    try:
        running = asyncio.create_task(runner.run(row.uuid))
        async with asyncio.timeout(5):
            while not coord.snapshot("A").queued:
                assert not running.done()
                await asyncio.sleep(0.005)
        running.cancel()
        done, _ = await asyncio.wait({running}, timeout=5)
        assert running in done and running.cancelled()
        assert coord.snapshot("A").queued == 0
        tasks.mark_failed.assert_called_once()
        assert judge._closed.is_set()
    finally:
        holder.release()
    assert row.judge_request_ledger is None and not events and not requests


@pytest.mark.parametrize("stage", ["claim", "dispatch"])
def test_cooldown_during_accounting_stops_the_reserved_attempt(stage, monkeypatch):
    coord = JudgeConnectionCoordinator()
    judge, requests = _judge([_ok()], coordinator=coord)
    key = judge._connection_key
    other = coord.acquire(key, timeout=0)
    ledger, _, _ = store()
    hooks = ledger.bind("task", "w", 1, "case")
    persist = getattr(hooks, stage)

    def throttle(*args):
        result = persist(*args)
        rate_limit(other, 10)
        return result

    monkeypatch.setattr(hooks, stage, throttle)
    with pytest.raises(JudgeUnavailable, match="cooldown_started") as info:
        judge.judge("p", attempts=hooks)
    assert info.value.code == ModelConnectionTestError.RATE_LIMITED
    assert not requests and coord.snapshot(key).in_flight == 0
    summary = ledger.summary("task")
    assert summary.reserved_slots == summary.request_error_attempts == 1
    assert summary.response_confirmed_attempts == 0


def test_transport_timeout_and_unexpected_exception_release_lease(sleeps):
    coord = JudgeConnectionCoordinator()

    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    judge, _requests = _judge([timeout], coordinator=coord, max_retries=0)
    with pytest.raises(JudgeUnavailable):
        judge.judge("p")
    assert coord.snapshot(judge._connection_key).in_flight == 0

    def broken(request):
        raise RuntimeError("unexpected")

    judge, _requests = _judge([broken], coordinator=coord, max_retries=0)
    with pytest.raises(RuntimeError, match="unexpected"):
        judge.judge("p")
    assert coord.snapshot(judge._connection_key).in_flight == 0


def test_attempt_refused_releases_not_dispatched(sleeps):
    coord = JudgeConnectionCoordinator()
    judge, requests = _judge([_ok()], coordinator=coord)
    key = judge._connection_key
    rate_limit(coord.acquire(key, timeout=0), 0)

    with pytest.raises(AttemptRefused):
        judge.judge("p", attempts=_Hooks(fail=AttemptRefused(0)))

    snapshot = coord.snapshot(key)
    assert snapshot.probe_in_flight is False
    assert snapshot.phase == "probing"
    assert requests == []


@pytest.mark.parametrize("stage", ["claim", "dispatch"])
def test_claim_or_dispatch_persistence_failure_sends_no_http_and_releases(sleeps, stage):
    coord = JudgeConnectionCoordinator()
    judge, requests = _judge([_ok()], coordinator=coord)

    with pytest.raises(AttemptAuditError):
        judge.judge("p", attempts=_Hooks(fail=stage))

    assert requests == []
    assert coord.snapshot(judge._connection_key).in_flight == 0


@pytest.mark.parametrize("status", [200, 429])
def test_finish_failure_never_resends(sleeps, status):
    coord = JudgeConnectionCoordinator()
    response = _ok() if status == 200 else httpx.Response(429, headers={"Retry-After": "0"})
    judge, requests = _judge([response], coordinator=coord)
    in_flight_at_finish = []

    def fail_finish():
        in_flight_at_finish.append(coord.snapshot(judge._connection_key).in_flight)
        raise RuntimeError("db down")

    with pytest.raises(AttemptAuditError):
        judge.judge("p", attempts=_Hooks(on_finish=fail_finish))

    assert len(requests) == 1
    assert in_flight_at_finish == [0]


def test_without_coordinator_behaviour_unchanged(sleeps):
    judge, requests = _judge(
        [httpx.Response(429, headers={"Retry-After": "30"})], max_retries=1, backoff_sec=0.01
    )

    with pytest.raises(JudgeUnavailable) as info:
        judge.judge("p")

    assert sleeps == [0.01]
    assert len(requests) == 2
    assert info.value.code == ModelConnectionTestError.UNAVAILABLE


@pytest.mark.parametrize("status", [302, 403])
def test_non_success_response_breaks_the_recovery_streak(status):
    coord = JudgeConnectionCoordinator()
    judge, _ = _judge(
        [_ok(), httpx.Response(status), _ok(), _ok()], coordinator=coord, max_retries=0
    )
    key = judge._connection_key
    rate_limit(coord.acquire(key, timeout=0), 0)
    judge.judge("probe")
    with pytest.raises(JudgeUnavailable):
        judge.judge("failure")
    judge.judge("first success")
    assert coord.snapshot(key).limit == 1
    judge.judge("second success")
    assert coord.snapshot(key).limit == 2


@pytest.mark.parametrize("limit", [None, 256])
def test_429_starts_cooldown_before_body_timeout(limit, sleeps):
    coord = JudgeConnectionCoordinator(JudgeConcurrencyConfig(queue_max_wait_sec=1))

    class StalledBody(httpx.SyncByteStream):
        def __iter__(self):
            snapshot = coord.snapshot("A")
            assert snapshot.phase == "cooldown" and snapshot.in_flight == 1
            raise httpx.ReadTimeout("body stalled")

    judge, requests = _judge(
        [httpx.Response(429, headers={"Retry-After": "20"}, stream=StalledBody())],
        coordinator=coord,
        connection_key="A",
        response_limit_bytes=limit,
    )
    with pytest.raises(JudgeUnavailable, match="cooldown_exceeds_wait") as info:
        judge.judge("p", attempts=_Hooks())
    assert info.value.observations[0]["http_status"] == 429
    assert len(requests) == 1 and not sleeps
    assert coord.snapshot("A").in_flight == 0


@pytest.mark.parametrize("limit", [4, 64 * 1024])
def test_non_ascii_retry_after_does_not_break_bounded_validation(limit):
    judge, requests = _judge(
        [httpx.Response(429, headers={b"Retry-After": b"\xa0"}, content=b"error")],
        response_limit_bytes=limit,
        max_retries=0,
    )
    with pytest.raises(JudgeUnavailable) as info:
        judge.judge("p", attempts=_Hooks())
    assert info.value.observations[0]["http_status"] == 429
    assert len(requests) == 1


@pytest.mark.parametrize("limit", [4, 64 * 1024])
def test_streaming_response_preserves_only_retry_after(limit):
    judge, _requests = _judge(
        [httpx.Response(429, headers={"Retry-After": "7", "X-Secret": "s"}, content=b"{" * 32)],
        response_limit_bytes=limit,
    )

    response = judge._post("http://judge.test/v1/chat/completions", {}, {})

    assert response.headers["retry-after"] == "7"
    assert set(response.headers) - {"content-length"} == {"retry-after"}
    assert bool(response.extensions.get("response_limit_reached")) is (limit == 4)
