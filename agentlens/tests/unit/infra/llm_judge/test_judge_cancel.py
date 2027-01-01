"""Cooperative cancellation never sends, claims or retries after acknowledgment."""

from contextlib import nullcontext
from threading import Lock

import httpcore
import httpx
import pytest

from agentlens.infra.llm_judge import JudgeUnavailable, LLMJudge
from agentlens.infra.llm_judge.attempts import AttemptCanceled


class Gate:
    dispatch = nullcontext

    def __init__(self, *, set_=False):
        self.set_ = set_
        self.waits = []

    def is_set(self):
        return self.set_

    def wait(self, seconds):
        self.waits.append(seconds)
        return self.set_


def _ok(usage=None):
    content = '{"metrics":[{"name":"q","verdict":"good","reason":"ok"}]}'
    body = {"choices": [{"message": {"content": content}}]}
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


def _judge(handler, **kwargs):
    return LLMJudge(
        "https://example.test/v1", "dummy", "m", transport=httpx.MockTransport(handler), **kwargs
    )


def test_cancel_before_first_attempt_sends_no_http():
    requests = []
    judge = _judge(lambda request: requests.append(request) or _ok())
    with pytest.raises(AttemptCanceled):
        judge.judge("prompt", cancel=Gate(set_=True))
    assert requests == []


def test_proxy_connect_holds_dispatch_lock_until_model_post_is_sent(monkeypatch):
    lock = Lock()
    gate = Gate()
    gate.dispatch = lambda: lock
    locked_at_read = []

    class ProxyStream(httpcore.MockStream):
        def write(self, buffer, timeout=None):
            assert lock.locked()

        def read(self, max_bytes, timeout=None):
            locked_at_read.append(lock.locked())
            return super().read(max_bytes, timeout)

    body = _ok().content
    stream = ProxyStream(
        [
            b"HTTP/1.1 200 Connection Established\r\n\r\n",
            b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body,
        ]
    )
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", lambda *args, **kwargs: stream)
    transport = httpx.HTTPTransport(proxy="http://proxy.test")
    judge = LLMJudge("https://example.test/v1", "dummy", "m", transport=transport)
    assert judge.judge("prompt", cancel=gate)["metrics"]
    assert locked_at_read == [True, False]


def test_cancel_during_backoff_stops_retry(monkeypatch):
    requests = []
    gate = Gate()

    def handler(request):
        requests.append(request)
        return httpx.Response(500, json={})

    def wait(seconds):
        gate.waits.append(seconds)
        gate.set_ = True
        return True

    gate.wait = wait
    monkeypatch.setattr(
        "agentlens.infra.llm_judge.client.time.sleep",
        lambda _s: pytest.fail("backoff must wait on the cancel gate"),
    )
    judge = _judge(handler, max_retries=2, backoff_sec=5)
    with pytest.raises(AttemptCanceled):
        judge.judge("prompt", cancel=gate)
    assert len(requests) == 1
    assert gate.waits == [5]


def test_in_flight_response_is_observed_then_no_retry():
    gate = Gate()
    observed = []

    def handler(request):
        # Cancellation is acknowledged while this request is already in flight.
        gate.set_ = True
        return httpx.Response(503, json={"usage": {"prompt_tokens": 9, "completion_tokens": 0}})

    judge = _judge(handler, max_retries=2, backoff_sec=0)
    with pytest.raises(AttemptCanceled):
        judge.judge("prompt", cancel=gate, observer=observed.append)
    assert len(observed) == 1
    assert observed[0].http_status == 503
    assert observed[0].usage.input_tokens == 9
    assert observed[0].usage.output_tokens == 0
    assert observed[0].usage.known_fields == ("input_tokens", "output_tokens")


def test_observer_called_without_attempt_hooks_and_retry_count_unchanged():
    requests = []
    observed = []

    def handler(request):
        requests.append(request)
        return httpx.Response(500, json={})

    judge = _judge(handler, max_retries=3, backoff_sec=0)
    with pytest.raises(JudgeUnavailable):
        judge.judge("prompt", cancel=Gate(), observer=observed.append)
    assert len(requests) == 4
    assert len(observed) == 4

    output = _judge(lambda _r: _ok({"total_tokens": 0})).judge("prompt", observer=observed.append)
    assert "judge_requests" not in output
    assert observed[-1].usage.total_tokens == 0


def test_observer_failure_never_repeats_http():
    requests = []

    def observer(_observation):
        raise RuntimeError("accounting down")

    judge = _judge(lambda request: requests.append(request) or _ok())
    assert judge.judge("prompt", observer=observer)["metrics"]
    assert len(requests) == 1


def test_cancel_check_precedes_claim_so_budget_not_consumed():
    class Hooks:
        claims = 0

        def claim(self):
            self.claims += 1
            return "1"

        def dispatch(self, ticket):
            pytest.fail("no dispatch after cancellation")

        def finish(self, ticket, observation):
            pytest.fail("no finish after cancellation")

    hooks = Hooks()
    judge = _judge(lambda _request: pytest.fail("no HTTP after cancellation"))
    with pytest.raises(AttemptCanceled):
        judge.judge("prompt", attempts=hooks, cancel=Gate(set_=True))
    assert hooks.claims == 0
