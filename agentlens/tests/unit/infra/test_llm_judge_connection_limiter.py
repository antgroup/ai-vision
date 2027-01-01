"""Exercise the real HTTP retry loop using mock connections and durable-hook doubles."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from email.utils import format_datetime

import httpx
import pytest

from agentlens.domain.enums import ModelConnectionTestError
from agentlens.infra.llm_judge import JudgeUnavailable, LLMJudge
from agentlens.infra.llm_judge import connection_limiter as admission
from agentlens.infra.llm_judge.attempts import AttemptAuditError, AttemptRefused
from tests.unit.infra.test_llm_attempt_hooks import Hooks, response


@pytest.fixture
def judge_for():
    judges = []

    def create(handler, limiter, *, endpoint="https://a.test/v1", **kwargs):
        judge = LLMJudge(
            endpoint,
            "dummy",
            "m",
            coordinator=limiter,
            transport=httpx.MockTransport(handler),
            **kwargs,
        )
        judges.append(judge)
        return judge

    yield create
    for judge in judges:
        judge.close()


def waiting(limiter, key):
    with limiter._changed:
        state = limiter._connections.get(key)
        return len(state.waiters) if state is not None else 0


def until_waiting(limiter, key, count=1):
    deadline = time.monotonic() + 2
    while waiting(limiter, key) < count:
        assert time.monotonic() < deadline
        time.sleep(0.001)


def test_two_mock_connections_timeline(judge_for):
    limiter = admission.ConnectionLimiter(max_concurrency=4, max_queue=20, max_wait_seconds=5)
    key_a = admission.connection_key("https://a.test/v1", "m", None)
    events = []
    lock = threading.Lock()
    started = time.monotonic()
    throttled = [threading.Event(), threading.Event()]
    trips = []
    a_calls = 0

    def capture(connection, event, **details):
        with lock:
            events.append(
                {
                    "seconds": time.monotonic() - started,
                    "connection": connection,
                    "event": event,
                    **details,
                }
            )

    class TimelineHooks(Hooks):
        def finish(self, ticket, observation):
            super().finish(ticket, observation)
            if observation.http_status == 429:
                with limiter._changed:
                    state = limiter._connections[key_a]
                    index = len(trips)
                    trips.append(
                        (state.cooldown_until - started - 1, state.cooldown_until - started)
                    )
                capture("A", "429", resume_at=trips[-1][1])
                throttled[index].set()

    def post_a(_):
        nonlocal a_calls
        with lock:
            a_calls += 1
            status = 429 if a_calls <= 2 else 200
        with limiter._changed:
            state = limiter._connections[key_a]
            capture("A", "dispatch", limit=state.limit, in_flight=state.in_flight)
        if status == 429:
            return httpx.Response(429, headers={"Retry-After": "1"})
        time.sleep(0.03)  # Make overlapping probes visible in the timeline.
        return response()

    def post_b(_):
        capture("B", "dispatch")
        return response()

    a = judge_for(post_a, limiter, max_retries=2, backoff_sec=0)
    b = judge_for(post_b, limiter, endpoint="https://b.test/v1")

    def call_a():
        a.judge("fixture", attempts=TimelineHooks())
        capture("A", "complete")

    with ThreadPoolExecutor(max_workers=17) as pool:
        futures = [pool.submit(call_a)]
        assert throttled[0].wait(3)
        futures.extend(pool.submit(call_a) for _ in range(15))
        for signal in throttled:
            assert signal.wait(3)
            for _ in range(3):
                b.judge("fixture")
                capture("B", "complete")
                time.sleep(0.15)
        for future in futures:
            future.result(timeout=6)

    dispatches = [
        event for event in events if event["connection"] == "A" and event["event"] == "dispatch"
    ]
    for first, resume in trips:
        assert not any(first <= event["seconds"] < resume for event in dispatches)
        completions = [
            event
            for event in events
            if first <= event["seconds"] < resume
            and event["connection"] == "B"
            and event["event"] == "complete"
        ]
        assert len(completions) == 3
    assert a_calls == 18
    assert dispatches[0]["limit"] == 4
    assert dispatches[1]["limit"] == dispatches[2]["limit"] == 1
    limits = [event["limit"] for event in dispatches[2:]]
    assert limits == sorted(limits)
    assert set(limits) == {1, 2, 3, 4}
    print(json.dumps([{**event, "seconds": round(event["seconds"], 3)} for event in events]))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, 1),
        ("invalid", 1),
        ("0", 1),
        ("8", 8),
        ("9" * 5000, 60),
        (format_datetime(datetime.fromtimestamp(1030, UTC), usegmt=True), 30),
        (format_datetime(datetime.fromtimestamp(999, UTC), usegmt=True), 1),
        (format_datetime(datetime.fromtimestamp(2000, UTC), usegmt=True), 60),
    ],
)
def test_retry_after_formats_and_bounds(monkeypatch, value, expected):
    monkeypatch.setattr(admission, "time", lambda: 1000)
    assert admission._cooldown_seconds(value) == expected


def test_recovery_ignores_pre_throttle_responses_and_restarts_clean_streak(monkeypatch):
    now = 1000
    monkeypatch.setattr(admission, "monotonic", lambda: now)
    limiter = admission.ConnectionLimiter(max_concurrency=4, max_queue=0)
    key = ("connection", "a")
    with limiter.dispatch(key) as stale, limiter.dispatch(key) as throttled:
        throttled.rate_limited("10")
        stale.clean = True
        with pytest.raises(admission.ConnectionAdmissionError, match="queue full"):
            with limiter.dispatch(key):
                pytest.fail("entered cooldown")
    now += 10
    state = limiter._connections[key]
    assert state.limit == 1 and state.successes == 0

    for clean in (True, True, False, True, True):
        with limiter.dispatch(key) as slot:
            slot.clean = clean
        assert state.limit == 1
    for old_limit in range(1, 4):
        remaining_successes = 3 - state.successes
        for _ in range(remaining_successes):
            with limiter.dispatch(key) as slot:
                assert state.limit == old_limit
                slot.clean = True
        assert state.limit == old_limit + 1
    assert key not in limiter._connections


def test_connection_key_prefers_uuid_and_normalizes_endpoint():
    key = admission.connection_key
    assert key("https://A.test/v1/", "m", "connection") == key("https://b.test", "n", "connection")
    assert key("https://a.test/v1", "m", "a") != key("https://a.test/v1", "m", "b")
    assert key(" https://A.test:443/v1/ ", " m ", None) == key("https://a.test/v1", "m", None)


@pytest.mark.parametrize("cancel", [False, True])
def test_queue_full_and_abandoned_waits_never_claim(judge_for, cancel):
    limiter = admission.ConnectionLimiter(max_concurrency=1, max_queue=1, max_wait_seconds=0.5)
    cancel_event = threading.Event() if cancel else None
    calls = []
    judge = judge_for(
        lambda request: calls.append(request) or response(), limiter, cancel_event=cancel_event
    )
    key = admission.connection_key("https://a.test/v1", "m", None)
    blocked, rejected = Hooks(), Hooks()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with limiter.dispatch(key):
            future = pool.submit(judge.judge, "queued", attempts=blocked)
            until_waiting(limiter, key)
            assert blocked.claims == 0 and not blocked.events
            with pytest.raises(JudgeUnavailable, match="queue full"):
                judge.judge("rejected", attempts=rejected)
            assert rejected.claims == 0 and not rejected.events
            if cancel_event is not None:
                cancel_event.set()
            with pytest.raises(JudgeUnavailable, match="canceled" if cancel else "timed out"):
                future.result(timeout=2)
            assert not waiting(limiter, key)
            assert blocked.claims == 0 and not blocked.events and calls == []
    healthy_hooks = Hooks()
    if cancel_event is not None:
        cancel_event.clear()
    judge.judge("healthy", attempts=healthy_hooks)
    assert len(calls) == healthy_hooks.claims == 1
    assert key not in limiter._connections


@pytest.mark.parametrize(
    "failure", ["timeout", "arbitrary", "finish", "refused", "dispatch", "403"]
)
def test_slot_is_released_after_transport_or_accounting_failure(judge_for, failure):
    limiter = admission.ConnectionLimiter(max_concurrency=1, max_queue=0)
    calls = []
    hooks = Hooks(limit=0 if failure == "refused" else 3, fail_finish=failure == "finish")

    def dispatch(_):
        raise ValueError("audit failed")

    if failure == "dispatch":
        hooks.dispatch = dispatch

    def post(request):
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("private", request=request)
        if failure == "arbitrary":
            raise ValueError("unexpected transport failure")
        return response(status=403 if failure == "403" else 200)

    judge = judge_for(post, limiter, max_retries=2, backoff_sec=0)
    error, requests = {
        "timeout": (JudgeUnavailable, 3),
        "arbitrary": (ValueError, 1),
        "finish": (AttemptAuditError, 1),
        "refused": (AttemptRefused, 0),
        "dispatch": (AttemptAuditError, 0),
        "403": (JudgeUnavailable, 1),
    }[failure]
    with pytest.raises(error):
        judge.judge("fixture", attempts=hooks)
    assert len(calls) == requests
    healthy = judge_for(lambda _: response(), limiter)
    assert healthy.judge("fixture")["metrics"][0]["verdict"] == "good"


def test_slot_is_released_before_retry_backoff(judge_for, monkeypatch):
    limiter = admission.ConnectionLimiter(max_concurrency=1, max_queue=0)
    calls = 0

    def post(_):
        nonlocal calls
        calls += 1
        return response(status=503 if calls == 1 else 200)

    judge = judge_for(post, limiter)
    healthy = judge_for(lambda _: response(), limiter)
    monkeypatch.setattr(time, "sleep", lambda _: healthy.judge("interleaved"))
    assert judge.judge("retry")["metrics"][0]["verdict"] == "good"
    assert calls == 2


@pytest.mark.parametrize("response_limit_bytes", [None, 1024], ids=["unbounded", "bounded"])
@pytest.mark.parametrize("body_times_out", [False, True], ids=["held-body", "read-timeout"])
def test_429_cools_connection_from_headers_before_reading_body(
    judge_for, monkeypatch, response_limit_bytes, body_times_out
):
    now = 1000
    monkeypatch.setattr(admission, "monotonic", lambda: now)
    limiter = admission.ConnectionLimiter(max_concurrency=2, max_queue=0)
    key_a = ("connection", "a")
    body_started = threading.Event()
    release_body = threading.Event()
    body_closed = threading.Event()
    a1_calls, a2_calls, b_calls = [], [], []
    a1_hooks, a2_hooks = Hooks(), Hooks()

    class RateLimitedBody(httpx.SyncByteStream):
        def __iter__(self):
            body_started.set()
            assert release_body.wait(5)
            if body_times_out:
                raise httpx.ReadTimeout("fixture body timed out")
            yield b"{}"

        def close(self):
            body_closed.set()

    def post_a1(request):
        a1_calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "15"}, stream=RateLimitedBody())

    a1 = judge_for(
        post_a1,
        limiter,
        connection_uuid="a",
        response_limit_bytes=response_limit_bytes,
        max_retries=1,
        backoff_sec=0,
    )
    a2 = judge_for(
        lambda request: a2_calls.append(request) or response(), limiter, connection_uuid="a"
    )
    b = judge_for(
        lambda request: b_calls.append(request) or response(), limiter, connection_uuid="b"
    )

    def assert_only_b_can_send():
        with pytest.raises(JudgeUnavailable, match="queue full"):
            a2.judge("same connection", attempts=a2_hooks)
        assert a2_hooks.claims == 0 and a2_calls == []
        assert b.judge("healthy connection")["metrics"][0]["verdict"] == "good"

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(a1.judge, "rate limited", attempts=a1_hooks)
        try:
            assert body_started.wait(2)
            assert_only_b_can_send()
            assert not first.done() and not body_closed.is_set()
            with limiter._changed:
                state = limiter._connections[key_a]
                assert state.in_flight == 1
                assert state.generation == 1 and state.cooldown_until == 1015
            now += 4
        finally:
            release_body.set()
        with pytest.raises(JudgeUnavailable, match="queue full") as error:
            first.result(timeout=2)

    assert body_closed.is_set()
    assert a1_hooks.claims == len(a1_calls) == 1
    assert len(error.value.observations) == 1
    observation = a1_hooks.events[-1]
    if body_times_out:
        assert observation.outcome == observation.failure_kind == "request_error"
        assert observation.http_status is None
        assert observation.error_code == ModelConnectionTestError.TIMEOUT
    else:
        assert observation.outcome == "response" and observation.http_status == 429
    assert state.in_flight == 0
    assert state.generation == 1 and state.cooldown_until == 1015
    assert_only_b_can_send()
    assert len(b_calls) == 2

    now = 1015
    assert a2.judge("recovery probe", attempts=a2_hooks)["metrics"][0]["verdict"] == "good"
    assert a2_hooks.claims == len(a2_calls) == 1


def test_truncated_429_preserves_retry_after_even_when_accounting_fails(judge_for, monkeypatch):
    monkeypatch.setattr(admission, "monotonic", lambda: 1000)
    limiter = admission.ConnectionLimiter(max_concurrency=2, max_queue=0)
    calls = []

    def post(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "17"}, content=b"large error body")

    judge = judge_for(post, limiter, response_limit_bytes=3)
    with pytest.raises(AttemptAuditError, match="observation persistence failed"):
        judge.judge("fixture", attempts=Hooks(fail_finish=True))
    key = admission.connection_key("https://a.test/v1", "m", None)
    assert limiter._connections[key].cooldown_until == 1017
    hooks = Hooks()
    with pytest.raises(JudgeUnavailable, match="queue full"):
        judge.judge("fixture", attempts=hooks)
    assert len(calls) == 1 and hooks.claims == 0
