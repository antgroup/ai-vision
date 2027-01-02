from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from email.utils import formatdate
from threading import Event
from types import SimpleNamespace

import httpx
import pytest

from agentlens.infra.llm_judge import JudgeUnavailable, LLMJudge, admission
from agentlens.infra.llm_judge.admission import (
    AdmissionUnavailable,
    ConnectionGate,
    JudgeAdmission,
    judge_scope,
    retry_delay,
)
from agentlens.infra.llm_judge.attempts import AttemptAuditError, TrialAttempts
from tests.unit.infra.test_llm_attempt_hooks import response


def test_http_date_and_overlapping_cooldowns(monkeypatch):
    now = 1_800_000_000
    clock = SimpleNamespace(time=lambda: now, monotonic=lambda: now)
    monkeypatch.setattr(admission, "time", clock)
    gate = ConnectionGate()
    assert retry_delay(formatdate(now + 5, usegmt=True)) == 5
    assert retry_delay(formatdate(now - 5, usegmt=True)) == 0
    assert retry_delay(" 12 ") == 12
    assert retry_delay("bad") == retry_delay(None) == 1
    gate.throttled("6")
    now += 2
    gate.throttled("3")
    assert gate._resume_at == now + 4
    gate.throttled(formatdate(now + 8, usegmt=True))
    assert gate._resume_at == now + 8
    assert not gate.can_forget()


def test_recovery_requires_fresh_successes_and_never_exceeds_the_window():
    gate = ConnectionGate(wait_seconds=0.02)
    stop = Event()
    with gate.attempt(stop) as old:
        gate.throttled("0")
        old.success = True
    for expected in [1, 2, 3, 4]:
        with ExitStack() as stack:
            for _ in range(expected):
                stack.enter_context(gate.attempt(stop)).success = True
            with pytest.raises(AdmissionUnavailable):
                stack.enter_context(gate.attempt(stop))
    assert gate.recovered()


def test_pause_at_headers_before_body_and_no_reservation_on_expiry():
    reading, release = Event(), Event()
    gate = ConnectionGate(wait_seconds=0.04)
    waiting = TrialAttempts()
    sent = []

    class SlowBody(httpx.SyncByteStream):
        def __iter__(self):
            reading.set()
            assert release.wait(3)
            yield b"{}"

    def transport(request):
        sent.append(request)
        return httpx.Response(429, headers={"Retry-After": "30"}, stream=SlowBody())

    judge = LLMJudge(
        "https://example.test",
        "fixture",
        "m",
        max_retries=0,
        transport=httpx.MockTransport(transport),
    )

    def blocked():
        with judge_scope(JudgeAdmission(gate, Event())), pytest.raises(JudgeUnavailable):
            judge.judge("x")

    try:
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(blocked)
            try:
                assert reading.wait(2)
                with judge_scope(JudgeAdmission(gate, Event())), pytest.raises(JudgeUnavailable):
                    judge.judge("x", attempts=waiting)
                assert waiting.reserved == 0 and len(sent) == 1
            finally:
                release.set()
            first.result(2)
    finally:
        judge.close()


@pytest.mark.parametrize("failure", ["claim", "dispatch", "finish", "timeout", "unexpected"])
def test_exception_releases_slot_without_extra_post(failure):
    sent = []

    class Hooks(TrialAttempts):
        def claim(self):
            if failure == "claim":
                raise RuntimeError
            return super().claim()

        def dispatch(self, ticket):
            if failure == "dispatch":
                raise RuntimeError

        def finish(self, ticket, observation):
            super().finish(ticket, observation)
            if failure == "finish":
                raise RuntimeError

    def transport(request):
        sent.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("fixture")
        if failure == "unexpected":
            raise ValueError("fixture")
        return response()

    gate = ConnectionGate(capacity=1, wait_seconds=0.02)
    judge = LLMJudge(
        "https://example.test",
        "fixture",
        "m",
        max_retries=0 if failure == "timeout" else 2,
        transport=httpx.MockTransport(transport),
    )
    hooks = Hooks()
    try:
        expected = {"timeout": JudgeUnavailable, "unexpected": ValueError}.get(
            failure, AttemptAuditError
        )
        with judge_scope(JudgeAdmission(gate, Event())), pytest.raises(expected):
            judge.judge("x", attempts=hooks)
        assert len(sent) == (0 if failure in ("claim", "dispatch") else 1)
        if failure == "timeout":
            assert hooks.observations[0].outcome == "request_error"
        with gate.attempt(Event()):
            pass
    finally:
        judge.close()


def test_throttle_during_commit_never_sends_or_reclaims():
    gate = ConnectionGate()
    posts = []

    class Hooks(TrialAttempts):
        def dispatch(self, ticket):
            gate.throttled("20")

    hooks = Hooks()
    judge = LLMJudge(
        "https://example.test",
        "fixture",
        "m",
        transport=httpx.MockTransport(lambda request: posts.append(request) or response()),
    )
    try:
        with judge_scope(JudgeAdmission(gate, Event())), pytest.raises(JudgeUnavailable):
            judge.judge("x", attempts=hooks)
        assert hooks.reserved == 1 and hooks.observations == [] and not posts
    finally:
        judge.close()
