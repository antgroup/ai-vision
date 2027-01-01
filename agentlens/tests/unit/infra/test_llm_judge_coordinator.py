import email.utils
import threading
import time

import pytest

from agentlens.infra.llm_judge import coordinator as coordinator_module
from agentlens.infra.llm_judge.coordinator import (
    JudgeConcurrencyConfig,
    JudgeConnectionCoordinator,
    JudgeQueueRejected,
    build_connection_key,
    parse_retry_after,
)

_NOW_WALL = 1_800_000_000.0


def _fake(config=None, **kwargs):
    now = [100.0]
    coord = JudgeConnectionCoordinator(config, clock=lambda: now[0], **kwargs)
    return coord, now


def rate_limit(lease, retry_after_sec=None):
    lease.report_rate_limit(retry_after_sec)
    lease.release("rate_limited")


def _rejected(coord, key, timeout=0.0):
    with pytest.raises(JudgeQueueRejected) as info:
        coord.acquire(key, timeout=timeout)
    return info.value.reason


def _wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.005)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("3", 3),
        ("0", 0),
        ("0.5", 0.5),
        (" 2 ", 2),
        (email.utils.formatdate(_NOW_WALL + 4, usegmt=True), 4),
        (email.utils.formatdate(_NOW_WALL - 30, usegmt=True), 0),
        ("999999", 60),
        ("9" * 5000, 60),
        (None, None),
        ("", None),
        ("-5", None),
        ("garbage", None),
        ("NaN", None),
        ("inf", None),
        ("1\r\nX: y", None),
    ],
)
def test_parse_retry_after(value, expected):
    assert parse_retry_after(value, now_wall=_NOW_WALL, max_seconds=60) == expected


def test_build_connection_key():
    scoped = build_connection_key("http://judge.test/v1/", " M ", connection_uuid="m-1")
    assert scoped == "conn:m-1|http://judge.test/v1|M"
    assert build_connection_key("http://judge.test/v1", "M", connection_uuid="m-1") == scoped
    assert build_connection_key("http://judge.test/v1", "M", connection_uuid="m-2") != scoped
    assert build_connection_key("http://judge.test/v1/", "M", connection_uuid=" ") == (
        "endpoint:http://judge.test/v1|model:M"
    )
    assert "secret-key" not in build_connection_key(
        "http://judge.test/v1", "M", connection_uuid="m-1"
    )


def test_rate_limited_connection_pauses_only_itself():
    coord, now = _fake()
    rate_limit(coord.acquire("A", timeout=0), 2)

    assert _rejected(coord, "A") == "cooldown_exceeds_wait"
    for _ in range(5):
        coord.acquire("B", timeout=0).release("success")
    assert coord.snapshot("A").phase == "cooldown"

    now[0] += 2
    assert coord.acquire("A", timeout=0).is_probe is True


def test_cooldown_expiry_admits_single_probe():
    coord, now = _fake()
    rate_limit(coord.acquire("A", timeout=0), 1)
    now[0] += 1

    probe = coord.acquire("A", timeout=0)
    assert probe.is_probe is True
    assert coord.snapshot("A").probe_in_flight is True
    assert _rejected(coord, "A") == "wait_timeout"
    probe.release("success")
    assert coord.acquire("A", timeout=0).is_probe is False


def test_ramp_up_sequence():
    coord, now = _fake(JudgeConcurrencyConfig(max_concurrency=4, ramp_up_successes=2))
    leases = [coord.acquire("A", timeout=0) for _ in range(4)]
    assert _rejected(coord, "A") == "wait_timeout"
    rate_limit(leases[0], 1)
    for lease in leases[1:]:
        lease.release("not_dispatched")
    now[0] += 1

    limits = []
    for _ in range(6):
        limit = coord.snapshot("A").limit if coord.snapshot("A").phase != "probing" else 1
        held = [coord.acquire("A", timeout=0) for _ in range(limit)]
        assert _rejected(coord, "A") == "wait_timeout"
        held[0].release("success")
        for lease in held[1:]:
            lease.release("not_dispatched")
        limits.append(coord.snapshot("A").limit)

    assert limits == [1, 2, 2, 3, 3, 4]
    assert coord.snapshot("A").phase == "steady"


def test_probe_rate_limited_returns_to_cooldown():
    coord, now = _fake()
    rate_limit(coord.acquire("A", timeout=0), 1)
    now[0] += 1
    probe = coord.acquire("A", timeout=0)
    rate_limit(probe, 3)

    snapshot = coord.snapshot("A")
    assert snapshot.phase == "cooldown"
    assert snapshot.generation == 2
    assert snapshot.cooldown_remaining_sec == 3


def test_late_429_extends_expired_cooldown_before_probe():
    coord, now = _fake()
    late = coord.acquire("A", timeout=0)
    rate_limit(coord.acquire("A", timeout=0), 1)
    now[0] += 1
    assert _rejected(coord, "A") == "wait_timeout"
    rate_limit(late, 10)

    assert _rejected(coord, "A", timeout=9) == "cooldown_exceeds_wait"
    assert coord.snapshot("A").generation == 1
    now[0] += 10
    assert coord.acquire("A", timeout=0).is_probe


def test_one_success_per_increment_counts_the_successful_probe():
    coord, _ = _fake(JudgeConcurrencyConfig(max_concurrency=2, ramp_up_successes=1))
    rate_limit(coord.acquire("A", timeout=0), 0)
    coord.acquire("A", timeout=0).release("success")
    assert coord.snapshot("A").limit == 2


@pytest.mark.parametrize("outcome", ["transient", "not_dispatched"])
def test_probe_transient_or_not_dispatched_hands_probe_to_next(outcome):
    coord, now = _fake()
    rate_limit(coord.acquire("A", timeout=0), 1)
    now[0] += 1
    coord.acquire("A", timeout=0).release(outcome)

    snapshot = coord.snapshot("A")
    assert snapshot.phase == "probing"
    assert snapshot.probe_in_flight is False
    assert coord.acquire("A", timeout=0).is_probe is True


def test_queue_full_rejects_without_waiting():
    coord = JudgeConnectionCoordinator(JudgeConcurrencyConfig(max_concurrency=1, queue_max_size=1))
    holder = coord.acquire("A", timeout=0)
    waiter_result = []
    waiter = threading.Thread(
        target=lambda: waiter_result.append(coord.acquire("A", timeout=5)), daemon=True
    )
    waiter.start()
    _wait_for(lambda: coord.snapshot("A").queued == 1)

    started = time.monotonic()
    assert _rejected(coord, "A", timeout=5) == "queue_full"
    assert time.monotonic() - started < 0.5

    holder.release("success")
    waiter.join(2)
    waiter_result[0].release("success")
    assert coord.snapshot("A").in_flight == 0


def test_cooldown_beyond_deadline_rejects_immediately():
    coord, _now = _fake()
    rate_limit(coord.acquire("A", timeout=0), 60)

    assert _rejected(coord, "A", timeout=30) == "cooldown_exceeds_wait"
    assert coord.snapshot("A").queued == 0


def test_wait_timeout_removes_waiter_and_wakes_next():
    coord, now = _fake(JudgeConcurrencyConfig(max_concurrency=1))
    holder = coord.acquire("A", timeout=0)
    outcomes = {}

    def wait(name, timeout):
        try:
            outcomes[name] = coord.acquire("A", timeout=timeout)
        except JudgeQueueRejected as exc:
            outcomes[name] = exc.reason

    first = threading.Thread(target=wait, args=("W1", 1.0))
    second = threading.Thread(target=wait, args=("W2", 2.0))
    try:
        first.start()
        _wait_for(lambda: coord.snapshot("A").queued == 1)
        second.start()
        _wait_for(lambda: coord.snapshot("A").queued == 2)

        now[0] += 1
        holder.release("success")
        first.join(2)
        second.join(2)
        assert outcomes["W1"] == "wait_timeout"
        outcomes["W2"].release("success")
    finally:
        coord.close()

    snapshot = coord.snapshot("A")
    assert (snapshot.in_flight, snapshot.queued) == (0, 0)


def test_close_wakes_waiters_and_rejects_new():
    coord = JudgeConnectionCoordinator(JudgeConcurrencyConfig(max_concurrency=1))
    holder = coord.acquire("A", timeout=0)
    reasons = []

    def wait():
        try:
            coord.acquire("A", timeout=5)
        except JudgeQueueRejected as exc:
            reasons.append(exc.reason)

    waiter = threading.Thread(target=wait)
    waiter.start()
    _wait_for(lambda: coord.snapshot("A").queued == 1)
    coord.close()
    waiter.join(2)

    assert reasons == ["closed"]
    assert _rejected(coord, "B") == "closed"
    rate_limit(holder, 5)
    assert coord.snapshot("A").phase == "steady"
    assert coord.snapshot("A").in_flight == 0


def test_release_is_idempotent():
    coord, _now = _fake(JudgeConcurrencyConfig(max_concurrency=1))
    lease = coord.acquire("A", timeout=0)
    lease.release("success")
    lease.release("success")
    assert coord.snapshot("A").in_flight == 0
    coord.acquire("A", timeout=0).release("success")


def test_base_exception_while_waiting_frees_queue_position(monkeypatch):
    coord = JudgeConnectionCoordinator(JudgeConcurrencyConfig(max_concurrency=1))
    holder = coord.acquire("A", timeout=0)
    bucket = coord._buckets["A"]
    original_wait = bucket.cond.wait

    def interrupted(timeout=None):
        monkeypatch.setattr(bucket.cond, "wait", original_wait)
        raise KeyboardInterrupt

    monkeypatch.setattr(bucket.cond, "wait", interrupted)
    with pytest.raises(KeyboardInterrupt):
        coord.acquire("A", timeout=1)
    assert coord.snapshot("A").queued == 0

    granted = []
    waiter = threading.Thread(target=lambda: granted.append(coord.acquire("A", timeout=2)))
    waiter.start()
    _wait_for(lambda: coord.snapshot("A").queued == 1)
    holder.release("success")
    waiter.join(2)
    granted[0].release("success")
    assert coord.snapshot("A").in_flight == 0


def test_stale_generation_responses_do_not_ramp_or_restart_cooldown():
    coord, _now = _fake()
    leases = [coord.acquire("A", timeout=0) for _ in range(4)]

    rate_limit(leases[0], 1)
    assert coord.snapshot("A").generation == 1

    leases[1].release("success")
    snapshot = coord.snapshot("A")
    assert snapshot.phase == "cooldown"
    assert coord._buckets["A"].success_streak == 0

    rate_limit(leases[2], 5)
    snapshot = coord.snapshot("A")
    assert snapshot.generation == 1
    assert snapshot.cooldown_remaining_sec == 5
    leases[3].release("not_dispatched")
    assert coord.snapshot("A").in_flight == 0


def test_missing_retry_after_uses_exponential_default():
    coord, now = _fake()
    cooldowns = []
    for _ in range(3):
        rate_limit(coord.acquire("A", timeout=0))
        cooldowns.append(coord.snapshot("A").cooldown_remaining_sec)
        now[0] += cooldowns[-1]
    assert cooldowns == [1, 2, 4]

    coord.acquire("A", timeout=0).release("success")
    rate_limit(coord.acquire("A", timeout=0))
    assert coord.snapshot("A").cooldown_remaining_sec == 1


def test_one_burst_advances_headerless_backoff_only_once():
    coord, now = _fake()
    burst = [coord.acquire("A", timeout=0) for _ in range(8)]
    for lease in burst:
        rate_limit(lease)
    assert coord.snapshot("A").cooldown_remaining_sec == 1
    now[0] += 1
    rate_limit(coord.acquire("A", timeout=0))
    assert coord.snapshot("A").cooldown_remaining_sec == 2


def test_eviction_preserves_active_and_recovering_connections(monkeypatch):
    monkeypatch.setattr(coordinator_module, "_MAX_BUCKETS", 3)
    coord, now = _fake(JudgeConcurrencyConfig(max_concurrency=2))
    held = coord.acquire("held", timeout=0)
    rate_limit(coord.acquire("cooling", timeout=0), 10)
    coord.acquire("idle", timeout=0).release("success")
    coord.acquire("new", timeout=0).release("success")

    assert set(coord._buckets) == {"held", "cooling", "new"}
    now[0] += 10
    coord.acquire("another", timeout=0).release("success")
    probe = coord.acquire("cooling", timeout=0)
    assert probe.is_probe
    assert _rejected(coord, "cooling") == "wait_timeout"
    probe.release("success")

    coord.acquire("next", timeout=0).release("success")
    assert coord.snapshot("cooling").limit == 1
    coord.acquire("cooling", timeout=0).release("success")
    coord.acquire("last", timeout=0).release("success")
    assert set(coord._buckets) == {"held", "next", "last"}
    held.release("success")
