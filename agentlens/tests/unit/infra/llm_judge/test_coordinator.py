"""Unit tests for per-connection LLM Judge concurrency, queueing, and cooldown coordinator."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from agentlens.domain.enums import ModelConnectionTestError
from agentlens.infra.llm_judge import (
    CoordinatorPolicy,
    JudgeConnectionCoordinator,
    JudgeQueueCancelled,
    JudgeQueueFull,
    JudgeQueueTimeout,
    JudgeUnavailable,
    LLMJudge,
    connection_key_for,
    parse_retry_after,
)
from agentlens.infra.llm_judge.coordinator import safe_connection_label


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self._now = start
        self._lock = threading.Lock()

    def now(self) -> float:
        with self._lock:
            return self._now

    def advance(self, seconds: float) -> float:
        with self._lock:
            self._now += seconds
            return self._now


def test_parse_retry_after_supports_delta_seconds_http_date_and_clamping():
    now_wall = 1_700_000_000.0
    assert parse_retry_after("0", now_wall=now_wall, max_delay_sec=10.0) == 0.0
    assert parse_retry_after("2", now_wall=now_wall, max_delay_sec=10.0) == 2.0
    assert parse_retry_after(" 0.35 ", now_wall=now_wall, max_delay_sec=10.0) == pytest.approx(0.35)
    assert parse_retry_after("999", now_wall=now_wall, max_delay_sec=10.0) == 10.0

    future = format_datetime(datetime.fromtimestamp(now_wall, tz=UTC) + timedelta(seconds=4))
    far_future = format_datetime(datetime.fromtimestamp(now_wall, tz=UTC) + timedelta(seconds=120))
    past = format_datetime(datetime.fromtimestamp(now_wall, tz=UTC) - timedelta(seconds=5))
    assert parse_retry_after(future, now_wall=now_wall, max_delay_sec=10.0) == pytest.approx(
        4.0, abs=0.01
    )
    assert parse_retry_after(far_future, now_wall=now_wall, max_delay_sec=10.0) == 10.0
    assert parse_retry_after(past, now_wall=now_wall, max_delay_sec=10.0) == 0.0

    for bad in (None, "", "   ", "-1", "-0.5", "nan", "inf", "not-a-date"):
        assert parse_retry_after(bad, now_wall=now_wall, max_delay_sec=10.0) is None


def test_connection_key_and_safe_label_never_include_credentials_or_queries():
    assert (
        connection_key_for("https://api.example.test/v1/", "m1", connection_uuid="mc-123")
        == "connection:mc-123"
    )
    assert connection_key_for("HTTPS://API.Example.TEST/v1/", "m1") == (
        "endpoint:https://api.example.test/v1|model:m1"
    )
    sanitized_key = connection_key_for(
        "HTTPS://user:secret@API.Example.TEST:8443/v1/?token=xyz#frag", "m1"
    )
    assert sanitized_key == "endpoint:https://api.example.test:8443/v1|model:m1"
    assert "user" not in sanitized_key
    assert "secret" not in sanitized_key
    assert "token" not in sanitized_key
    assert "frag" not in sanitized_key

    ipv6_key = connection_key_for("HTTP://user:pw@[2001:DB8::1]:8080/v1/?k=1#f", "m1")
    assert ipv6_key == "endpoint:http://[2001:db8::1]:8080/v1|model:m1"
    assert safe_connection_label(ipv6_key) == "endpoint:http://[2001:db8::1]:8080|model:m1"

    assert connection_key_for("not-a-url/", "m1") == "endpoint:not-a-url|model:m1"
    assert safe_connection_label("connection:mc-123") == "connection:mc-123"
    label = safe_connection_label(
        "endpoint:https://user:secret@api.example.test:8443/private/path?token=xyz|model:m1"
    )
    assert label == "endpoint:https://api.example.test:8443|model:m1"
    assert "secret" not in label
    assert "token" not in label
    assert "/private" not in label


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_concurrency": 0},
        {"min_concurrency": 3, "max_concurrency": 2},
        {"initial_concurrency": 5, "max_concurrency": 4},
        {"max_queue_size": -1},
        {"max_queue_wait_sec": 0},
        {"max_queue_wait_sec": float("nan")},
        {"ramp_up_successes": 0},
        {"min_cooldown_sec": -0.1},
        {"min_cooldown_sec": 5.0, "max_cooldown_sec": 1.0},
    ],
)
def test_coordinator_policy_rejects_invalid_bounds(kwargs):
    with pytest.raises(ValueError):
        CoordinatorPolicy(**kwargs)


def test_per_connection_isolation_cooldown_on_a_does_not_block_b():
    clock = _FakeClock()
    coord = JudgeConnectionCoordinator(
        CoordinatorPolicy(
            initial_concurrency=3,
            max_concurrency=4,
            max_queue_size=8,
            max_queue_wait_sec=5.0,
            max_cooldown_sec=30.0,
        ),
        clock=clock.now,
    )

    with coord.acquire("connection:A") as lease_a:
        applied = lease_a.record_rate_limit(retry_after_sec=10.0)
        assert applied == 10.0

    snap_a = coord.snapshot("connection:A")
    assert snap_a.limit == 1
    assert snap_a.in_flight == 0
    assert snap_a.cooldown_remaining_sec == pytest.approx(10.0)

    # Connection B acquires its full initial_concurrency concurrently with zero wait.
    leases_b = [coord.acquire("connection:B") for _ in range(3)]
    snap_b = coord.snapshot("connection:B")
    assert snap_b.in_flight == 3
    assert snap_b.limit == 3
    assert snap_b.cooldown_remaining_sec == 0.0
    for lease in leases_b:
        lease.record_success()
    assert coord.snapshot("connection:B").in_flight == 0


def test_gradual_ramp_up_and_stale_epoch_protection():
    clock = _FakeClock()
    coord = JudgeConnectionCoordinator(
        CoordinatorPolicy(
            initial_concurrency=4,
            min_concurrency=1,
            max_concurrency=4,
            max_queue_size=16,
            max_queue_wait_sec=5.0,
            ramp_up_successes=2,
            max_cooldown_sec=30.0,
        ),
        clock=clock.now,
    )

    # Two concurrent in-flight leases at epoch 0.
    lease1 = coord.acquire("connection:A")
    lease2 = coord.acquire("connection:A")
    assert lease1.epoch == lease2.epoch == 0

    # Lease 1 receives 429: drops limit to probe=1 and sets cooldown.
    lease1.record_rate_limit(retry_after_sec=2.0)
    assert coord.snapshot("connection:A").limit == 1
    assert coord.snapshot("connection:A").in_flight == 1

    # Lease 2 (from stale epoch 0) succeeds: must release slot WITHOUT advancing ramp-up.
    lease2.record_success()
    snap = coord.snapshot("connection:A")
    assert snap.in_flight == 0
    assert snap.limit == 1
    assert snap.consecutive_successes == 0

    # Advance past cooldown: probe 1 succeeds -> limit still 1 (needs 2 consecutive successes).
    clock.advance(2.01)
    with coord.acquire("connection:A") as probe1:
        probe1.record_success()
    assert coord.snapshot("connection:A").limit == 1
    assert coord.snapshot("connection:A").consecutive_successes == 1

    # Second consecutive success -> AIMD steps up 1 -> 2.
    with coord.acquire("connection:A") as probe2:
        probe2.record_success()
    assert coord.snapshot("connection:A").limit == 2
    assert coord.snapshot("connection:A").consecutive_successes == 0

    # Two more successes -> AIMD steps up 2 -> 3.
    for _ in range(2):
        with coord.acquire("connection:A") as lease:
            lease.record_success()
    assert coord.snapshot("connection:A").limit == 3

    # Transient non-429 failure (5xx/timeout) halves limit (3 -> 1) without cooldown.
    with coord.acquire("connection:A") as lease:
        lease.record_failure(transient=True)
    snap = coord.snapshot("connection:A")
    assert snap.limit == 1
    assert snap.cooldown_remaining_sec == 0.0
    assert snap.in_flight == 0


def test_bounded_queue_size_enforces_fifo_and_fails_fast_when_full():
    coord = JudgeConnectionCoordinator(
        CoordinatorPolicy(
            initial_concurrency=1,
            max_concurrency=1,
            max_queue_size=2,
            max_queue_wait_sec=2.0,
        )
    )

    holder = coord.acquire("connection:A")
    order: list[int] = []
    errors: list[Exception] = []

    # Start 2 queued waiters in deterministic order.
    t1 = threading.Thread(target=lambda: _run_ordered(coord, "connection:A", 1, order, errors))
    t1.start()
    _wait_until(lambda: coord.snapshot("connection:A").queued == 1)

    t2 = threading.Thread(target=lambda: _run_ordered(coord, "connection:A", 2, order, errors))
    t2.start()
    _wait_until(lambda: coord.snapshot("connection:A").queued == 2)

    # 3rd waiter must fail fast with JudgeQueueFull without blocking.
    t0 = time.monotonic()
    with pytest.raises(JudgeQueueFull) as exc:
        coord.acquire("connection:A")
    assert time.monotonic() - t0 < 0.2
    assert exc.value.queue_size == 2
    assert exc.value.max_queue_size == 2
    assert coord.snapshot("connection:A").total_rejected_full == 1

    # Releasing holder lets queued callers proceed in strict FIFO order.
    holder.record_success()
    t1.join(timeout=2.0)
    t2.join(timeout=2.0)
    assert errors == []
    assert order == [1, 2]
    snap = coord.snapshot("connection:A")
    assert snap.in_flight == 0
    assert snap.queued == 0


def test_queue_wait_timeout_and_cooldown_exceeding_wait_budget_fail_fast():
    coord = JudgeConnectionCoordinator(
        CoordinatorPolicy(
            initial_concurrency=1,
            max_concurrency=1,
            max_queue_size=4,
            max_queue_wait_sec=0.06,
            max_cooldown_sec=10.0,
        )
    )

    # 1. Queue wait timeout while slot is held.
    holder = coord.acquire("connection:A")
    try:
        with pytest.raises(JudgeQueueTimeout):
            coord.acquire("connection:A")
        snap = coord.snapshot("connection:A")
        assert snap.queued == 0
        assert snap.in_flight == 1
        assert snap.total_rejected_timeout == 1
    finally:
        holder.record_rate_limit(retry_after_sec=5.0)

    # 2. Cooldown (5s) exceeds wait budget (0.06s): fails fast immediately without waiting 0.06s.
    t0 = time.monotonic()
    with pytest.raises(JudgeQueueTimeout) as exc:
        coord.acquire("connection:A")
    assert time.monotonic() - t0 < 0.04
    assert exc.value.cooldown_remaining_sec > 4.0
    snap = coord.snapshot("connection:A")
    assert snap.in_flight == 0
    assert snap.queued == 0


def test_cancellation_while_queued_wakes_next_waiter_and_leaks_zero_slots():
    coord = JudgeConnectionCoordinator(
        CoordinatorPolicy(
            initial_concurrency=1,
            max_concurrency=1,
            max_queue_size=4,
            max_queue_wait_sec=2.0,
        )
    )

    holder = coord.acquire("connection:A")
    cancel_first = threading.Event()
    first_exc: list[BaseException] = []
    second_done = threading.Event()

    def first_waiter() -> None:
        try:
            with coord.acquire("connection:A", cancel_event=cancel_first):
                pass
        except BaseException as exc:  # noqa: BLE001
            first_exc.append(exc)

    def second_waiter() -> None:
        with coord.acquire("connection:A") as lease:
            lease.record_success()
            second_done.set()

    t1 = threading.Thread(target=first_waiter)
    t1.start()
    _wait_until(lambda: coord.snapshot("connection:A").queued == 1)

    t2 = threading.Thread(target=second_waiter)
    t2.start()
    _wait_until(lambda: coord.snapshot("connection:A").queued == 2)

    # Cancel head waiter while holder still occupies slot.
    cancel_first.set()
    t1.join(timeout=1.0)
    assert len(first_exc) == 1
    assert isinstance(first_exc[0], JudgeQueueCancelled)
    assert coord.snapshot("connection:A").queued == 1
    assert coord.snapshot("connection:A").total_cancelled == 1

    # Release holder: second waiter (now head) acquires cleanly and finishes.
    holder.record_success()
    assert second_done.wait(timeout=1.0)
    t2.join(timeout=1.0)
    snap = coord.snapshot("connection:A")
    assert snap.in_flight == 0
    assert snap.queued == 0


def test_capacity_always_released_on_timeout_exception_and_unexpected_error():
    coord = JudgeConnectionCoordinator(
        CoordinatorPolicy(
            initial_concurrency=2,
            max_concurrency=2,
            max_queue_size=4,
            max_queue_wait_sec=1.0,
        )
    )

    # 1. httpx.ReadTimeout inside LLMJudge
    def timeout_transport(request):
        raise httpx.ReadTimeout("timed out", request=request)

    j_timeout = LLMJudge(
        "http://mock-a.test/v1",
        "k",
        "m",
        max_retries=0,
        backoff_sec=0,
        transport=httpx.MockTransport(timeout_transport),
        coordinator=coord,
        connection_key="connection:A",
    )
    try:
        with pytest.raises(JudgeUnavailable) as exc:
            j_timeout.judge("p")
        assert exc.value.code == ModelConnectionTestError.TIMEOUT
    finally:
        j_timeout.close()

    # 2. Unexpected non-httpx exception inside transport
    def boom_transport(request):
        raise RuntimeError("unexpected transport crash")

    j_boom = LLMJudge(
        "http://mock-a.test/v1",
        "k",
        "m",
        max_retries=0,
        backoff_sec=0,
        transport=httpx.MockTransport(boom_transport),
        coordinator=coord,
        connection_key="connection:A",
    )
    try:
        with pytest.raises(RuntimeError, match="unexpected transport crash"):
            j_boom.judge("p")
    finally:
        j_boom.close()

    # 3. BaseException inside direct lease context manager
    class _SimulatedCancel(BaseException):
        pass

    with pytest.raises(_SimulatedCancel):
        with coord.acquire("connection:A"):
            raise _SimulatedCancel()

    # Zero leaked slots; subsequent healthy call succeeds immediately.
    snap = coord.snapshot("connection:A")
    assert snap.in_flight == 0
    assert snap.queued == 0

    j_ok = LLMJudge(
        "http://mock-a.test/v1",
        "k",
        "m",
        max_retries=0,
        backoff_sec=0,
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    '{"metrics":[{"name":"q","verdict":"good","reason":"ok"}]}'
                                )
                            }
                        }
                    ]
                },
            )
        ),
        coordinator=coord,
        connection_key="connection:A",
    )
    try:
        out = j_ok.judge("p")
        assert out["metrics"][0]["verdict"] == "good"
    finally:
        j_ok.close()
    assert coord.snapshot("connection:A").in_flight == 0


def test_in_queue_cooldown_fail_fast_logs_cooldown_exceeds_wait_budget(monkeypatch):
    from agentlens.infra.llm_judge import coordinator as coord_mod

    events: list[tuple[str, dict]] = []

    class _Logger:
        def warning(self, event, **fields):
            events.append((event, fields))

        def info(self, event, **fields):
            events.append((event, fields))

    monkeypatch.setattr(coord_mod, "_log", _Logger())
    coord = JudgeConnectionCoordinator(
        CoordinatorPolicy(
            initial_concurrency=1,
            max_concurrency=1,
            max_queue_size=4,
            max_queue_wait_sec=0.5,
            max_cooldown_sec=10.0,
        )
    )
    holder = coord.acquire("connection:A")
    waiter_exc: list[BaseException] = []

    def waiter() -> None:
        try:
            coord.acquire("connection:A")
        except BaseException as exc:  # noqa: BLE001
            waiter_exc.append(exc)

    t = threading.Thread(target=waiter)
    t.start()
    _wait_until(lambda: coord.snapshot("connection:A").queued == 1)

    # Holder hits 429 with 5s cooldown (> waiter's 0.5s deadline) while waiter is queued.
    holder.record_rate_limit(retry_after_sec=5.0)
    t.join(timeout=1.0)
    assert len(waiter_exc) == 1 and isinstance(waiter_exc[0], JudgeQueueTimeout)
    rejected = [
        fields for event, fields in events if event == "llm_judge.connection_queue_rejected"
    ]
    assert len(rejected) == 1
    assert rejected[0]["reason"] == "cooldown_exceeds_wait_budget"


def test_retry_clears_stale_status_upstream_error_and_error_code():
    # 1) 429 with upstream metadata -> queue_timeout must clear status & metadata.
    coord = JudgeConnectionCoordinator(
        CoordinatorPolicy(
            initial_concurrency=1,
            max_concurrency=1,
            max_queue_size=4,
            max_queue_wait_sec=0.05,
            max_cooldown_sec=10.0,
        )
    )
    events: list[tuple[str, dict]] = []

    class _Logger:
        def warning(self, event, **fields):
            events.append((event, fields))

    def handler_429(req):
        return httpx.Response(
            429,
            headers={"Retry-After": "5"},
            json={"error": {"type": "rate_limit_error", "code": "rate_limit_exceeded"}},
        )

    j1 = LLMJudge(
        "http://mock-stale.test/v1",
        "k",
        "m",
        max_retries=1,
        backoff_sec=0,
        transport=httpx.MockTransport(handler_429),
        coordinator=coord,
        connection_key="connection:stale-1",
    )
    j1._log = _Logger()
    try:
        with pytest.raises(JudgeUnavailable) as exc:
            j1.judge("p")
        assert exc.value.code == ModelConnectionTestError.RATE_LIMITED
    finally:
        j1.close()

    assert len(events) == 1
    fields = events[0][1]
    assert fields["failure_kind"] == "queue_timeout"
    assert "status_code" not in fields
    assert "upstream_error_type" not in fields
    assert "upstream_error_code" not in fields

    # 2) 429 -> 200 unparseable response must reset final_error_code to UNAVAILABLE.
    responses = iter(
        [
            httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}}),
            httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]}),
        ]
    )
    j2 = LLMJudge(
        "http://mock-stale.test/v1",
        "k",
        "m",
        max_retries=1,
        backoff_sec=0,
        transport=httpx.MockTransport(lambda req: next(responses)),
    )
    try:
        with pytest.raises(JudgeUnavailable) as exc2:
            j2.judge("p")
        assert exc2.value.code == ModelConnectionTestError.UNAVAILABLE
    finally:
        j2.close()


def _run_ordered(
    coord: JudgeConnectionCoordinator,
    key: str,
    idx: int,
    order: list[int],
    errors: list[Exception],
) -> None:
    try:
        with coord.acquire(key) as lease:
            order.append(idx)
            lease.record_success()
    except Exception as exc:  # noqa: BLE001
        errors.append(exc)


def _wait_until(predicate, timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("condition not met before timeout")
        time.sleep(0.005)
