"""Exercise dispatch, abandonment and accounting at the synchronous Judge boundary."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from email.utils import formatdate
from threading import Event

import httpx
import pytest

from agentlens.infra.llm_judge import JudgeUnavailable, LLMJudge, admission
from agentlens.infra.llm_judge.attempts import AttemptAuditError, AttemptRefused, TrialAttempts
from tests.unit.infra.ob.test_judge_ledger_offline import store
from tests.unit.infra.test_llm_attempt_hooks import response


@pytest.fixture(autouse=True)
def isolated_worker(monkeypatch):
    monkeypatch.setattr(admission, "_connections", {})
    monkeypatch.setattr(admission, "_next_cleanup", 0)


def _judge(handler, *, key="shared", retries=0, **kwargs):
    return LLMJudge(
        "https://example.test/v1",
        "dummy",
        "fixture",
        connection_uuid=key,
        transport=httpx.MockTransport(handler),
        max_retries=retries,
        backoff_sec=0,
        **kwargs,
    )


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("7", 7),
        ("0.25", 0.25),
        (formatdate(1030, usegmt=True), 30),
        (None, 1),
        ("invalid", 1),
        ("-8", 1),
        ("inf", 1),
        ("nan", 1),
        ("9999999", 86400),
    ],
)
def test_retry_after_uses_relative_delay_or_http_date(monkeypatch, header, expected):
    monkeypatch.setattr(admission, "time", lambda: 1000)
    assert admission._retry_delay(header) == expected


def test_queue_deadline_preserves_only_prior_attempts_across_clients(monkeypatch):
    monkeypatch.setattr(admission, "_WAIT_SECONDS", 0.03)
    attempts = TrialAttempts()
    posts = []

    def throttled(request):
        posts.append(request)
        return httpx.Response(
            429, headers={"Retry-After": "60"}, json={"usage": {"total_tokens": 3}}
        )

    with closing(_judge(throttled, retries=2)) as client:
        with pytest.raises(JudgeUnavailable, match="timed out") as exc:
            client.judge("fixture", attempts=attempts)
        assert exc.value.observations == [attempts.observations[0].to_dict()]
        assert attempts.observations[0].usage.total_tokens == 3
        assert attempts.reserved == len(posts) == 1

    # A new executor for the same UUID sees the last throttle after the original closes.
    fresh = TrialAttempts()
    with closing(_judge(throttled)) as client:
        with pytest.raises(JudgeUnavailable, match="timed out"):
            client.judge("fixture", attempts=fresh)
        assert fresh.reserved == 0 and len(posts) == 1
    # Distinct connections to the same endpoint and model have independent admission.
    with closing(_judge(lambda _: response(), key="other")) as client:
        assert client.judge("fixture")["metrics"]


@pytest.mark.parametrize("response_limit", [None, 1, 1024])
def test_throttle_survives_failed_finish_and_never_replays_post(monkeypatch, response_limit):
    ledger, row, events = store()
    posts = []
    monkeypatch.setattr(admission, "_WAIT_SECONDS", 0.02)

    def throttled(request):
        posts.append(request)
        events.append("fail_commit")
        return httpx.Response(429, headers={"Retry-After": "60"}, content=b"{}")

    hooks = ledger.bind("task", "w", 1, "case")
    with closing(_judge(throttled, retries=2, response_limit_bytes=response_limit)) as client:
        with pytest.raises(AttemptAuditError):
            client.judge("fixture", attempts=hooks)
        assert len(posts) == 1
        assert row.judge_request_ledger["entries"][0]["outcome"] == "dispatch_unknown"
        assert ledger.summary("task").unknown_attempts == 1
        with pytest.raises(JudgeUnavailable, match="timed out"):
            client.judge("new evaluation", attempts=hooks)
        assert len(posts) == ledger.summary("task").reserved_slots == 1


@pytest.mark.parametrize("response_limit", [None, 256])
@pytest.mark.parametrize("body_timeout", [False, True], ids=["held-body", "read-timeout"])
def test_429_headers_pause_peers_before_the_body_is_available(
    monkeypatch, response_limit, body_timeout
):
    monkeypatch.setattr(admission, "_WAIT_SECONDS", 0.05)
    reading, release = Event(), Event()
    first, second = TrialAttempts(), TrialAttempts()
    posts = []

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            reading.set()
            if body_timeout:
                raise httpx.ReadTimeout("body timed out")
            assert release.wait(5)
            yield b"{}"

    def provider(request):
        posts.append(request)
        return httpx.Response(429, headers={"Retry-After": "15"}, stream=Body())

    with (
        closing(_judge(provider, response_limit_bytes=response_limit)) as original,
        closing(_judge(lambda req: posts.append(req) or response())) as peer,
        closing(_judge(lambda _: response(), key="healthy")) as other,
        ThreadPoolExecutor(1) as pool,
    ):
        future = pool.submit(original.judge, "first", attempts=first)
        try:
            assert reading.wait(2)
            if body_timeout:
                with pytest.raises(JudgeUnavailable, match="ReadTimeout"):
                    future.result(timeout=2)
            assert other.judge("healthy")["metrics"]
            with pytest.raises(JudgeUnavailable, match="timed out"):
                peer.judge("second", attempts=second)
            assert second.reserved == 0
            assert len(posts) == 1
        finally:
            release.set()
        with pytest.raises(JudgeUnavailable):
            future.result(timeout=2)
        assert first.reserved == len(first.observations) == 1
        assert first.observations[0].outcome == ("request_error" if body_timeout else "response")
        assert admission._connections["shared"].generation == 1


def test_close_interrupts_retry_backoff_without_a_second_claim(monkeypatch):
    attempts = TrialAttempts()
    waiting = Event()
    posts = []

    def overloaded(request):
        posts.append(request)
        return httpx.Response(503)

    with closing(_judge(overloaded, retries=2)) as client, ThreadPoolExecutor(1) as pool:
        client.backoff_sec = 5
        wait = client._closed.wait

        def on_backoff(delay):
            waiting.set()
            return wait(delay)

        monkeypatch.setattr(client._closed, "wait", on_backoff)
        future = pool.submit(client.judge, "fixture", attempts=attempts)
        assert waiting.wait(2)
        client.close()
        with pytest.raises(JudgeUnavailable, match="closed") as exc:
            future.result(timeout=2)
        assert len(posts) == attempts.reserved == len(exc.value.observations) == 1


def test_abandoning_the_head_releases_queue_space_before_the_active_post_finishes(monkeypatch):
    monkeypatch.setattr(admission, "_MAX_IN_FLIGHT", 1)
    monkeypatch.setattr(admission, "_MAX_CALLERS", 2)
    entered, release, waiting = Event(), Event(), Event()
    unused = TrialAttempts()

    def slow(request):
        entered.set()
        assert release.wait(5)
        return response()

    with (
        closing(_judge(slow)) as active,
        closing(_judge(lambda _: pytest.fail("abandoned POST"))) as abandoned,
        closing(_judge(lambda _: response())) as next_client,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        first = pool.submit(active.judge, "first")
        try:
            assert entered.wait(2)
            # Synchronize on the actual blocking wait, without a timing guess.
            condition = admission._connections["shared"].changed
            wait = condition.wait

            def on_wait(timeout):
                waiting.set()
                return wait(timeout)

            monkeypatch.setattr(condition, "wait", on_wait)
            queued = pool.submit(abandoned.judge, "second", attempts=unused)
            assert waiting.wait(2)
            with pytest.raises(JudgeUnavailable, match="queue full"):
                next_client.judge("overflow", attempts=unused)
            abandoned.close()
            with pytest.raises(JudgeUnavailable, match="closed"):
                queued.result(timeout=2)
            assert unused.reserved == 0
            waiting.clear()
            successor = pool.submit(next_client.judge, "third", attempts=unused)
            assert waiting.wait(2)
            assert unused.reserved == 0
        finally:
            release.set()
        assert first.result(timeout=2)["metrics"]
        assert successor.result(timeout=2)["metrics"]
        assert unused.reserved == 1


@pytest.mark.parametrize(
    ("failure", "error", "posts_expected"),
    [
        ("claim", AttemptAuditError, 0),
        ("dispatch", AttemptAuditError, 0),
        ("finish", AttemptAuditError, 1),
        ("refused", AttemptRefused, 0),
        ("timeout", JudgeUnavailable, 3),
        ("unexpected", ValueError, 1),
    ],
)
def test_failures_release_capacity_and_never_retry_for_accounting(
    monkeypatch, failure, error, posts_expected
):
    monkeypatch.setattr(admission, "_MAX_IN_FLIGHT", 1)
    monkeypatch.setattr(admission, "_MAX_CALLERS", 2)
    monkeypatch.setattr(admission, "_WAIT_SECONDS", 0.1)
    attempts = TrialAttempts()
    posts = []

    def fail(*args):
        raise RuntimeError("private ledger error")

    if failure in {"claim", "dispatch", "finish"}:
        monkeypatch.setattr(attempts, failure, fail)
    if failure == "refused":
        attempts.reserved = 3

    def transport(request):
        posts.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("private upstream error", request=request)
        if failure == "unexpected":
            raise ValueError("synthetic transport exception")
        return httpx.Response(503)

    # Keep the same one-slot gate alive so recreation cannot hide a leaked permit.
    with admission.connection_call("shared"), closing(_judge(transport, retries=6)) as client:
        with pytest.raises(error) as exc:
            client.judge("fixture", attempts=attempts)
        assert "private" not in str(exc.value)
        assert len(posts) == posts_expected
        if failure == "timeout":
            assert len(attempts.observations) == attempts.reserved == 3
        with closing(_judge(lambda _: response())) as successor:
            assert successor.judge("fixture")["metrics"]


def test_throttle_during_dispatch_commit_prevents_a_late_post():
    attempts = TrialAttempts()

    def dispatch(ticket):
        with closing(_judge(lambda _: httpx.Response(429))) as other:
            with pytest.raises(JudgeUnavailable, match="http 429"):
                other.judge("concurrent")

    attempts.dispatch = dispatch
    with closing(_judge(lambda _: pytest.fail("late POST"), retries=2)) as client:
        with pytest.raises(JudgeUnavailable, match="throttled"):
            client.judge("fixture", attempts=attempts)
        assert attempts.reserved == 1 and not attempts.observations


def test_overlapping_responses_cannot_shorten_cooldown_or_prematurely_reopen(monkeypatch):
    now = 1000.0
    monkeypatch.setattr(admission, "monotonic", lambda: now)
    with admission.connection_call("shared") as connection:
        with connection.attempt(Event()) as older:
            connection.throttle("20")
            now += 1
            connection.throttle("2")
            connection.succeeded(older)
        assert connection.resume_at == 1020
        assert connection.limit == 1
    now = 1020
    with admission.connection_call("shared") as recovering:
        assert recovering is connection
        with recovering.attempt(Event()) as fresh:
            recovering.succeeded(fresh)
        assert recovering.limit == 2
    now += admission._IDLE_SECONDS + 1
    with admission.connection_call("shared") as idle:
        assert idle is not connection


def test_only_successful_evaluations_grow_capacity_by_one_window_at_a_time():
    with admission.connection_call("shared") as connection:
        connection.throttle("0")
        with closing(_judge(lambda _: response(valid=False))) as malformed:
            with pytest.raises(JudgeUnavailable):
                malformed.judge("invalid")
            assert connection.limit == 1
        with closing(_judge(lambda _: response())) as healthy:
            for expected_limit in (2, 2, 3, 3, 3, 4, 4):
                healthy.judge("fixture")
                assert connection.limit == expected_limit
