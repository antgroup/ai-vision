"""独立执行器共用连接，HTTP 与请求账本均为本地替身。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Barrier, Event
from time import monotonic

import httpx
import pytest

from agentlens.diagnoser.executors.llm import base
from agentlens.infra.llm_judge import JudgeUnavailable, LLMJudge, admission
from agentlens.infra.llm_judge.attempts import AttemptAuditError, AttemptRefused, TrialAttempts


@pytest.fixture(autouse=True)
def isolate_connections(monkeypatch):
    monkeypatch.setattr(admission, "_gates", {})


@pytest.fixture
def make_judge():
    with ExitStack() as stack:

        def create(key, handler, *, retries=0, **kwargs):
            judge = LLMJudge(
                "https://mock.test",
                "test",
                "m",
                connection_uuid=key,
                max_retries=retries,
                backoff_sec=0,
                transport=httpx.MockTransport(handler),
                **kwargs,
            )
            stack.callback(judge.close)
            return judge

        yield create


def ok():
    content = '{"metrics":[{"name":"quality","verdict":"good","reason":"ok"}]}'
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def test_two_connections_timeline(monkeypatch):
    timeline = []

    def limited(request):
        status = 429 if sum(key == "A" for key, *_ in timeline) < 2 else 200
        timeline.append(("A", status, monotonic()))
        if status == 429:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return ok()

    def healthy(request):
        timeline.append(("B", 200, monotonic()))
        return ok()

    # 两个连接使用相同的端点和模型。每个执行器创建自己的 Judge。
    transports = iter([limited, limited, healthy])

    def factory(*args, **kwargs):
        transport = httpx.MockTransport(next(transports))
        return LLMJudge(*args, **kwargs, transport=transport, max_retries=0)

    monkeypatch.setattr(base, "LLMJudge", factory)
    with ExitStack() as stack, ThreadPoolExecutor(max_workers=8) as pool:

        def client(key):
            judge = base._build_judge(
                {
                    "model_connection_uuid": key,
                    "model": {"endpoint": "https://mock.test", "api_key": "test", "model_id": "m"},
                }
            )
            stack.callback(judge.close)
            return judge

        first, second, other = client("A"), client("A"), client("B")
        with pytest.raises(JudgeUnavailable):
            first.judge("fixture")
        for index, judge in enumerate([second, first]):
            attempts = TrialAttempts()
            pending = pool.submit(judge.judge, "fixture", attempts=attempts)
            assert pool.submit(other.judge, "fixture").result(timeout=1)["metrics"]
            assert attempts.reserved == 0
            if index == 0:
                with pytest.raises(JudgeUnavailable):
                    pending.result(timeout=3)
            else:
                assert pending.result(timeout=3)["metrics"]
            assert attempts.reserved == 1

    assert [(key, status) for key, status, _ in timeline] == [
        ("A", 429),
        ("B", 200),
        ("A", 429),
        ("B", 200),
        ("A", 200),
    ]
    for key, status, when in timeline:
        print(f"{when - timeline[0][2]:.3f}s {key} HTTP {status}")
    for i in [0, 2]:
        assert timeline[i + 2][2] - timeline[i][2] >= 1


def test_full_queue_leaves_workers_for_other_connections_and_close_unblocks_next(
    make_judge, monkeypatch
):
    entered = Barrier(5, timeout=5)
    release = Event()

    def limited(request):
        entered.wait()
        assert release.wait(5)
        return ok()

    active = make_judge("A", limited)
    first = make_judge("A", lambda _: pytest.fail("closed waiter posted"))
    following = make_judge("A", lambda _: ok())
    healthy = make_judge("B", lambda _: ok())
    abandoned, queued, overflow = TrialAttempts(), TrialAttempts(), TrialAttempts()
    with ThreadPoolExecutor(max_workers=8) as pool:
        running = [pool.submit(active.judge, "fixture") for _ in range(4)]
        try:
            entered.wait()
            gate = admission._gates["A"]
            waiting = Event()
            wait = gate.changed.wait

            def signal_wait(timeout):
                waiting.set()
                return wait(timeout)

            monkeypatch.setattr(gate.changed, "wait", signal_wait)
            head = pool.submit(first.judge, "fixture", attempts=abandoned)
            assert waiting.wait(2)
            waiting.clear()
            tail = pool.submit(following.judge, "fixture", attempts=queued)
            assert waiting.wait(2)
            excess = pool.submit(following.judge, "fixture", attempts=overflow)
            with pytest.raises(JudgeUnavailable, match="queue full"):
                excess.result(timeout=2)
            assert pool.submit(healthy.judge, "fixture").result(timeout=2)["metrics"]
            first.close()
            with pytest.raises(JudgeUnavailable, match="closed"):
                head.result(timeout=2)
            assert abandoned.reserved == queued.reserved == overflow.reserved == 0
        finally:
            release.set()
        assert tail.result(timeout=2)["metrics"] and queued.reserved == 1
        assert all(f.result(timeout=2)["metrics"] for f in running)
    assert not admission._gates


def test_recovery_needs_successful_windows_and_ignores_stale_responses(monkeypatch):
    now = 100
    monkeypatch.setattr(admission, "monotonic", lambda: now)
    gate = admission.ConnectionGate()
    opened = Event()
    with gate.slot(opened) as stale, gate.slot(opened) as other:
        gate.observe(other, 429, "10")
        gate.observe(stale, 429, "2")
        assert gate.cooldown == 110
    now = 110
    gate.observe(stale, 200, None)
    assert gate.limit == 1
    for expected in [2, 2, 3, 3, 3, 4, 4]:
        with gate.slot(opened) as epoch:
            gate.observe(epoch, 200, None)
        assert gate.limit == expected


@pytest.mark.parametrize("limit", [None, 1, 100])
def test_retry_wait_timeout_keeps_first_observation_and_claims_no_second_ticket(
    make_judge, monkeypatch, limit
):
    monkeypatch.setattr(admission, "_MAX_WAIT", 0.05)
    attempts = TrialAttempts()

    def throttle(request):
        assert attempts.reserved == 1
        return httpx.Response(429, headers={"Retry-After": "17"}, content=b"{}")

    client = make_judge("A", throttle, retries=2, response_limit_bytes=limit)
    start = monotonic()
    with pytest.raises(JudgeUnavailable, match="timed out") as error:
        client.judge("fixture", attempts=attempts)
    gate = admission._gates["A"]
    assert gate.cooldown >= start + 17
    assert not gate.waiters and gate.calls == gate.active == 0
    assert attempts.reserved == 1
    assert error.value.observations == [attempts.observations[0].to_dict()]


@pytest.mark.parametrize(
    ("failure", "error", "posts"),
    [
        ("claim", AttemptAuditError, 0),
        ("refusal", AttemptRefused, 0),
        ("dispatch", AttemptAuditError, 0),
        ("finish", AttemptAuditError, 1),
        ("transport", RuntimeError, 1),
        ("timeout", JudgeUnavailable, 3),
    ],
)
def test_failure_releases_capacity_without_replaying_accounting(make_judge, failure, error, posts):
    class Hooks(TrialAttempts):
        def claim(self):
            if failure == "claim":
                raise RuntimeError("private")
            if failure == "refusal":
                raise AttemptRefused(3)
            return super().claim()

        def dispatch(self, ticket):
            if failure == "dispatch":
                raise RuntimeError("private")

        def finish(self, ticket, observation):
            if failure == "finish":
                raise RuntimeError("private")
            super().finish(ticket, observation)

    calls = []

    def post(request):
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("private")
        if failure == "transport":
            raise RuntimeError("broken transport")
        return ok()

    judge = make_judge("A", post, retries=8)
    hooks = Hooks()
    with pytest.raises(error) as caught:
        judge.judge("fixture", attempts=hooks)
    assert "private" not in str(caught.value)
    assert len(calls) == posts
    assert "A" not in admission._gates
    assert make_judge("A", lambda _: ok()).judge("fixture")["metrics"]


def test_http_date_and_invalid_retry_after(monkeypatch):
    monkeypatch.setattr(admission, "time", lambda: 100)
    assert admission._retry_after("Thu, 01 Jan 1970 00:03:00 GMT") == 80
    for value in (None, "", "-1", "invalid", "0", "9" * 5000):
        assert admission._retry_after(value) == 1


@pytest.mark.parametrize("limit", [None, 256])
@pytest.mark.parametrize("timeout", [False, True])
def test_429_at_headers_while_reading_body(make_judge, limit, timeout):
    reading, release, posted = Event(), Event(), Event()
    started = []

    class SlowBody(httpx.SyncByteStream):
        def __iter__(self):
            started.append(monotonic())
            reading.set()
            if timeout:
                raise httpx.ReadTimeout("mock body timeout")
            assert release.wait(4)
            yield b"{}"

    def limited(_):
        return httpx.Response(429, headers={"Retry-After": "1"}, stream=SlowBody())

    def next_request(_):
        posted.set()
        return ok()

    first = make_judge("A", limited, response_limit_bytes=limit)
    second = make_judge("A", next_request, response_limit_bytes=limit)
    other = make_judge("B", lambda _: ok(), response_limit_bytes=limit)
    attempts = TrialAttempts()
    with ThreadPoolExecutor(max_workers=3) as pool:
        blocked = pool.submit(first.judge, "fixture")
        try:
            assert reading.wait(2)
            if timeout:
                with pytest.raises(JudgeUnavailable):
                    blocked.result(timeout=1)
            waiting = pool.submit(second.judge, "fixture", attempts=attempts)
            assert pool.submit(other.judge, "fixture").result(timeout=1)["metrics"]
            assert not posted.wait(0.1)
            assert attempts.reserved == 0
        finally:
            release.set()
        with pytest.raises(JudgeUnavailable):
            blocked.result(timeout=2)
        assert waiting.result(timeout=3)["metrics"]
        assert attempts.reserved == 1
        assert monotonic() - started[0] >= 0.98
        assert admission._gates["A"].generation == 1
