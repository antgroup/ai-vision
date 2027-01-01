"""Admission at the Judge boundary: what waits, what is claimed and what is sent."""

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from threading import Event, Lock
from uuid import uuid4

import httpx
import pytest

from agentlens.diagnoser.executors.llm.base import _build_judge
from agentlens.infra.llm_judge import JudgeUnavailable, LLMJudge, connection_gate
from agentlens.infra.llm_judge.attempts import AttemptAuditError, AttemptRefused
from tests.unit.infra.ob.test_judge_ledger_offline import store
from tests.unit.infra.test_llm_attempt_hooks import Hooks, response


@pytest.fixture
def connection():
    """Gates are process-wide, so every test uses its own connection identity."""
    return str(uuid4())


@pytest.fixture
def pool():
    with ThreadPoolExecutor(8) as executor:
        yield executor


@pytest.fixture
def build():
    judges = []

    def make(handler, connection_uuid, *, retries=0, queue=5.0, **options):
        judge = LLMJudge(
            "https://example.test/v1",
            "dummy",
            "m",
            transport=httpx.MockTransport(handler),
            max_retries=retries,
            backoff_sec=0,
            connection_uuid=connection_uuid,
            **options,
        )
        judge.queue_timeout_sec = queue
        judges.append(judge)
        return judge

    yield make
    for judge in judges:
        judge.close()


def limited(retry_after="1", **options):
    return httpx.Response(429, headers={"Retry-After": retry_after}, **options)


def ok(_request):
    return response()


def wait_for_waiter(connection_uuid, count=1):
    gate = connection_gate.connection_gate(connection_uuid)
    deadline = time.monotonic() + 5
    while len(gate._waiting) < count:
        assert time.monotonic() < deadline, "call never queued"
        time.sleep(0.002)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("7", 7),
        (" 7 ", 7),
        ("1.5", 1.5),
        ("0", 1),
        (None, 1),
        ("", 1),
        ("-30", 1),
        ("nan", 1),
        ("inf", 1),
        ("1e9", 1),
        ("soon", 1),
        ("٣٠", 1),
        ("5, 10", 1),
        ("301", 300),
        ("9" * 5000, 300),
        ("Wed, 21 Oct 2015 07:28:00 GMT", 1),
        ("Fri, 31 Dec 9999 23:59:59 GMT", 300),
        ("Fri, 31 Dec 9999 23:59:59 -2359", 300),
        ("Mon, 99 Foo 2026 99:99:99 GMT", 1),
    ],
)
def test_retry_after_is_clamped_and_malformed_values_use_the_minimum(header, expected):
    assert connection_gate.cooldown_seconds(header) == expected


@pytest.mark.parametrize("naive", [False, True])
def test_retry_after_accepts_an_http_date(naive):
    date = datetime.now(UTC) + timedelta(seconds=40)
    header = format_datetime(date.replace(tzinfo=None)) if naive else format_datetime(date, True)
    assert 37 < connection_gate.cooldown_seconds(header) <= 40


@pytest.mark.parametrize("body", ["stalled", "timeout"])
@pytest.mark.parametrize("response_limit", [None, 256])
def test_cooldown_starts_at_the_headers_and_other_connections_continue(
    connection, build, pool, body, response_limit
):
    reading, release, posts = Event(), Event(), []

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            reading.set()
            if body == "timeout":
                raise httpx.ReadTimeout("body")
            assert release.wait(10)
            yield b"{}"

    first = build(
        lambda _: limited("30", stream=Body()), connection, response_limit_bytes=response_limit
    )
    second = build(lambda r: posts.append(r) or response(), connection, queue=0.2)
    pending = pool.submit(first.judge, "a1")
    assert reading.wait(5)

    hooks = Hooks()
    started = time.monotonic()
    with pytest.raises(JudgeUnavailable, match="rate limited"):
        second.judge("a2", attempts=hooks)
    # The cooldown outlasts the allowance, so the thread is freed without waiting.
    assert time.monotonic() - started < 0.15
    assert posts == [] and hooks.events == []
    assert build(ok, str(uuid4())).judge("b")["metrics"]

    release.set()
    with pytest.raises(JudgeUnavailable):
        pending.result(5)


def test_a_new_client_observes_the_cooldown_of_a_closed_one(connection, build):
    first = build(lambda _: limited("1"), connection)
    with pytest.raises(JudgeUnavailable):
        first.judge("a1")
    throttled_at = time.monotonic()
    first.close()

    hooks = Hooks()
    assert build(ok, connection).judge("a2", attempts=hooks)["metrics"]
    assert time.monotonic() - throttled_at >= 0.95
    assert hooks.claims == 1


def test_spellings_of_one_saved_connection_share_its_cooldown(connection, build):
    with pytest.raises(JudgeUnavailable):
        build(lambda _: limited("60"), connection).judge("throttled")
    spec = {
        "model_connection_uuid": connection.upper(),
        "model": {"endpoint": "http://127.0.0.1:9/v1", "model_id": "m", "api_key": "dummy"},
    }
    judge = _build_judge(spec)
    try:
        with pytest.raises(JudgeUnavailable, match="after 0 attempts.*rate limited"):
            judge.judge("same connection")
    finally:
        judge.close()


def test_capacity_returns_one_step_per_successful_window(connection, build, pool):
    active, peaks, lock, stale_release = [], [], Lock(), Event()
    stale_started = Event()

    def stale(_request):
        stale_started.set()
        assert stale_release.wait(5)
        return response()

    old = pool.submit(build(stale, connection).judge, "admitted before the throttle")
    assert stale_started.wait(5)
    with pytest.raises(JudgeUnavailable):
        build(lambda _: limited("1"), connection).judge("throttled")
    stale_release.set()
    old.result(5)

    def handler(_request):
        with lock:
            active.append(1)
            peaks.append(len(active))
        time.sleep(0.05)
        with lock:
            active.pop()
        return response()

    judge = build(handler, connection)
    for call in [pool.submit(judge.judge, str(n)) for n in range(7)]:
        call.result(10)
    # The earlier success did not count: 1 request, then 2, then 3 in parallel.
    assert peaks[:3] == [1, 1, 2]
    assert max(peaks) == 3


def fail_claim(hooks):
    hooks.claim = lambda: (_ for _ in ()).throw(RuntimeError("private"))


def fail_dispatch(hooks):
    hooks.dispatch = lambda _ticket: (_ for _ in ()).throw(RuntimeError("private"))


def raising(error):
    def handler(_request):
        raise error

    return handler


@pytest.mark.parametrize(
    ("handler", "prepare", "error"),
    [
        (raising(httpx.ReadTimeout("slow")), None, JudgeUnavailable),
        (raising(httpx.ConnectError("down")), None, JudgeUnavailable),
        (raising(RuntimeError("unexpected")), None, RuntimeError),
        (raising(KeyboardInterrupt()), None, KeyboardInterrupt),
        (lambda _: httpx.Response(500), None, JudgeUnavailable),
        (ok, fail_claim, AttemptAuditError),
        (ok, fail_dispatch, AttemptAuditError),
        (ok, lambda hooks: setattr(hooks, "limit", 0), AttemptRefused),
        (ok, lambda hooks: setattr(hooks, "fail_finish", True), AttemptAuditError),
    ],
)
def test_every_failure_returns_the_only_slot(
    connection, build, monkeypatch, handler, prepare, error
):
    monkeypatch.setattr(connection_gate, "MAX_IN_FLIGHT", 1)
    hooks = Hooks()
    if prepare:
        prepare(hooks)
    with pytest.raises(error):
        build(handler, connection).judge("fails", attempts=hooks)
    assert build(ok, connection, queue=0).judge("next")["metrics"]


@pytest.mark.parametrize("abandon", ["timeout", "close"])
def test_abandoned_wait_claims_nothing_and_does_not_block_the_next(
    connection, build, pool, monkeypatch, abandon
):
    monkeypatch.setattr(connection_gate, "MAX_IN_FLIGHT", 1)
    started, release, posts = Event(), Event(), []

    def hold(_request):
        started.set()
        assert release.wait(5)
        return response()

    holder = pool.submit(build(hold, connection).judge, "holder")
    assert started.wait(5)
    hooks = Hooks()
    leaving = build(
        lambda r: posts.append(r) or response(),
        connection,
        queue=0.1 if abandon == "timeout" else 5,
        retries=2,
    )
    abandoned = pool.submit(leaving.judge, "abandoned", attempts=hooks)
    wait_for_waiter(connection)
    successor = pool.submit(build(ok, connection).judge, "successor")
    wait_for_waiter(connection, 2 if abandon == "close" else 1)
    if abandon == "close":
        leaving.close()
    with pytest.raises(JudgeUnavailable, match="after 0 attempts") as raised:
        abandoned.result(2)
    assert raised.value.observations == []
    assert hooks.events == [] and posts == []
    release.set()
    assert holder.result(5) and successor.result(5)


def test_full_queue_refuses_without_a_claim(connection, build, pool, monkeypatch):
    monkeypatch.setattr(connection_gate, "MAX_IN_FLIGHT", 1)
    monkeypatch.setattr(connection_gate, "MAX_WAITING", 1)
    started, release = Event(), Event()

    def hold(_request):
        started.set()
        assert release.wait(5)
        return response()

    judge = build(hold, connection)
    holder = pool.submit(judge.judge, "holder")
    assert started.wait(5)
    queued = pool.submit(judge.judge, "queued")
    wait_for_waiter(connection)
    hooks = Hooks()
    with pytest.raises(JudgeUnavailable, match="queue is full"):
        judge.judge("overflow", attempts=hooks)
    assert hooks.events == []
    release.set()
    assert holder.result(5) and queued.result(5)


def test_throttle_during_a_slow_claim_delays_the_post_and_keeps_one_ticket(connection, build, pool):
    claiming, stored, posted = Event(), Event(), []
    hooks = Hooks()
    record = hooks.dispatch

    def slow_dispatch(ticket):
        claiming.set()
        assert stored.wait(5)
        record(ticket)

    hooks.dispatch = slow_dispatch
    judge = build(lambda _: posted.append(time.monotonic()) or response(), connection)
    call = pool.submit(judge.judge, "claimed", attempts=hooks)
    assert claiming.wait(5)
    with pytest.raises(JudgeUnavailable):
        build(lambda _: limited("1"), connection).judge("throttled")
    throttled_at = time.monotonic()
    stored.set()
    assert call.result(5)["metrics"]
    assert posted[0] - throttled_at >= 0.95
    assert len(posted) == hooks.claims == 1


def test_accounting_failure_never_repeats_a_post_even_after_429(connection, build):
    posts = []
    judge = build(lambda r: posts.append(r) or limited("1"), connection, retries=2)
    hooks = Hooks(fail_finish=True)
    with pytest.raises(AttemptAuditError):
        judge.judge("fixture", attempts=hooks)
    assert len(posts) == hooks.claims == 1


def test_refused_call_leaves_the_task_ledger_untouched(connection, build):
    ledger, row, events = store()
    with pytest.raises(JudgeUnavailable):
        build(lambda _: limited("60"), connection).judge("throttled")
    with pytest.raises(JudgeUnavailable):
        build(ok, connection).judge("queued", attempts=ledger.bind("task", "w", 1, "case"))
    assert events == [] and row.judge_request_ledger is None


def test_retry_that_cannot_be_admitted_keeps_the_sent_attempt_as_evidence(connection, build):
    posts = []
    judge = build(lambda r: posts.append(r) or limited("60"), connection, retries=2)
    hooks = Hooks()
    with pytest.raises(JudgeUnavailable, match=r"after 1 attempt: http 429; .*rate limited") as e:
        judge.judge("fixture", attempts=hooks)
    assert len(posts) == hooks.claims == len(e.value.observations) == 1
    assert e.value.observations[0]["http_status"] == 429


def test_retry_policy_and_budget_are_unchanged_after_a_cooldown(connection, build):
    posts = []
    judge = build(lambda r: posts.append(r) or limited("1"), connection, retries=5)
    hooks = Hooks(limit=10)
    with pytest.raises(JudgeUnavailable, match="after 3 attempts"):
        judge.judge("fixture", attempts=hooks)
    assert len(posts) == hooks.claims == 3
