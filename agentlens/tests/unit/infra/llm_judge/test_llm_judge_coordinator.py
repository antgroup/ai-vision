"""Per-connection LLM judge coordination, Retry-After isolation, and two-mock timeline."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from agentlens.infra.llm_judge import (
    CoordinatorConfig,
    JudgeAdmissionError,
    JudgeUnavailable,
    LLMJudge,
    LLMJudgeCoordinator,
    connection_key,
    parse_retry_after,
)
from agentlens.infra.llm_judge.attempts import AttemptAuditError, AttemptRefused


class CountingHooks:
    def __init__(self, limit: int = 10, fail_finish: bool = False) -> None:
        self._lock = threading.Lock()
        self.limit = limit
        self.fail_finish = fail_finish
        self.claims = 0
        self.dispatches = 0
        self.finishes = 0
        self.observations = []

    def claim(self) -> str:
        with self._lock:
            if self.claims >= self.limit:
                raise AttemptRefused(self.claims)
            self.claims += 1
            return f"t-{self.claims}"

    def dispatch(self, ticket: str) -> None:
        with self._lock:
            self.dispatches += 1

    def finish(self, ticket: str, observation) -> None:
        with self._lock:
            self.finishes += 1
            self.observations.append(observation)
        if self.fail_finish:
            raise RuntimeError("private accounting failure")


def _ok_body() -> bytes:
    return json.dumps(
        {
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            "choices": [
                {
                    "message": {
                        "content": '{"metrics":[{"name":"q","verdict":"good","reason":"ok"}]}'
                    }
                }
            ],
        }
    ).encode("utf-8")


def _start_mock_server(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/v1"


def test_parse_retry_after_and_secret_free_connection_key():
    assert parse_retry_after("2") == 2.0
    assert parse_retry_after("0.25") == 0.25
    assert parse_retry_after("999", max_sec=10.0) == 10.0
    assert parse_retry_after("-3") == 0.0
    assert parse_retry_after(None, default_sec=0.4) == 0.4
    assert parse_retry_after("not-a-date", default_sec=0.4) == 0.4
    # HTTP-date format
    assert parse_retry_after("Thu, 01 Jan 1970 00:00:10 GMT", now_wall=7.0) == 3.0

    key_a = connection_key("https://api.test/v1/", connection_uuid="conn-a", api_key="sk-secret")
    assert key_a == "conn:conn-a"
    assert "sk-secret" not in key_a
    key_b = connection_key("https://api.test/v1/", api_key="sk-secret-1")
    key_c = connection_key("https://api.test/v1", api_key="sk-secret-2")
    assert key_b != key_c
    assert "sk-secret" not in key_b


def test_two_local_mock_servers_isolate_cooldown_and_ramp_up_gradually():
    """Real loopback HTTP servers: A returns repeated 429s with Retry-After while B finishes."""
    t0 = time.monotonic()
    lock = threading.Lock()
    timeline: list[tuple[float, str, str]] = []
    a_state = {"calls": 0, "cooldowns": []}
    b_state = {"calls": 0}

    def record(conn: str, event: str) -> None:
        with lock:
            timeline.append((round(time.monotonic() - t0, 4), conn, event))

    class HandlerA(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            with lock:
                a_state["calls"] += 1
                idx = a_state["calls"]
            record("A", f"req#{idx}")
            if idx <= 2:
                now = time.monotonic()
                with lock:
                    a_state["cooldowns"].append((now, now + 0.3))
                self.send_response(429)
                self.send_header("Retry-After", "0.3")
                self.send_header("Content-Type", "application/json")
                body = b'{"error":{"code":"rate_limit_exceeded"}}'
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                record("A", f"429#{idx}")
                return
            time.sleep(0.03)
            body = _ok_body()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            record("A", f"200#{idx}")

        def log_message(self, format, *args):
            return

    class HandlerB(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            with lock:
                b_state["calls"] += 1
                idx = b_state["calls"]
            record("B", f"req#{idx}")
            time.sleep(0.02)
            body = _ok_body()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            record("B", f"200#{idx}")

        def log_message(self, format, *args):
            return

    server_a, url_a = _start_mock_server(HandlerA)
    server_b, url_b = _start_mock_server(HandlerB)
    coord = LLMJudgeCoordinator(
        CoordinatorConfig(
            initial_limit=3,
            max_limit=3,
            max_queue=16,
            max_wait_sec=5.0,
            recovery_successes=1,
        )
    )
    judge_a = LLMJudge(
        url_a,
        "key-a",
        "model-a",
        max_retries=2,
        backoff_sec=0,
        coordinator=coord,
        connection_uuid="conn-a",
    )
    judge_b = LLMJudge(
        url_b,
        "key-b",
        "model-b",
        max_retries=0,
        backoff_sec=0,
        coordinator=coord,
        connection_uuid="conn-b",
    )
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            # First call on A triggers 429#1 (0.3s cooldown) then retries -> 429#2 -> 200#3
            fut_a1 = pool.submit(judge_a.judge, "a1")
            time.sleep(0.05)
            # While A is in cooldown #1, B completes multiple new requests immediately
            b_during_1 = [pool.submit(judge_b.judge, f"b1-{i}") for i in range(3)]
            for f in b_during_1:
                assert f.result(timeout=1.0)["metrics"][0]["verdict"] == "good"
            # Wait into A's second cooldown and prove B still completes requests
            time.sleep(0.32)
            b_during_2 = [pool.submit(judge_b.judge, f"b2-{i}") for i in range(2)]
            for f in b_during_2:
                assert f.result(timeout=1.0)["metrics"][0]["verdict"] == "good"
            assert fut_a1.result(timeout=3.0)["metrics"][0]["verdict"] == "good"

            # Verify gradual ramp-up on A: after 1 probe success with recovery_successes=1,
            # limit rises from 1 -> 2 (not straight back to 3), then 2 -> 3 after next success.
            snap_after_probe = coord.snapshot("conn:conn-a")
            assert snap_after_probe["current_limit"] == 2
            assert snap_after_probe["probing_required"] is False
            assert snap_after_probe["in_flight"] == 0

            assert judge_a.judge("a-ramp-2")["metrics"][0]["verdict"] == "good"
            snap_after_ramp = coord.snapshot("conn:conn-a")
            assert snap_after_ramp["current_limit"] == 3
            assert snap_after_ramp["in_flight"] == 0

        # Confirm A respected cooldown intervals (no dispatch sent inside cooldown window).
        a_reqs = [(t, ev) for t, conn, ev in timeline if conn == "A" and ev.startswith("req#")]
        assert len(a_reqs) == 4
        assert a_reqs[1][0] - a_reqs[0][0] >= 0.25
        assert a_reqs[2][0] - a_reqs[1][0] >= 0.25
        # Confirm B completed calls before A even finished its cooldown retries.
        b_done = [t for t, conn, ev in timeline if conn == "B" and ev.startswith("200#")]
        assert len(b_done) == 5
        assert min(b_done) < a_reqs[2][0]
        print("TIMELINE:", timeline)
    finally:
        judge_a.close()
        judge_b.close()
        server_a.shutdown()
        server_b.shutdown()
        server_a.server_close()
        server_b.server_close()


def test_429_headers_pause_connection_even_when_body_blocks():
    """Cooldown triggers immediately on HTTP 429 headers, before reading body."""
    headers_sent = threading.Event()
    release_body = threading.Event()

    class BlockedBody429Stream(httpx.SyncByteStream):
        def __iter__(self):
            headers_sent.set()
            release_body.wait(timeout=2.0)
            yield b'{"error":{"code":"rate_limit_exceeded"}}'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"Retry-After": "1.0", "Content-Type": "application/json"},
            stream=BlockedBody429Stream(),
        )

    coord = LLMJudgeCoordinator(CoordinatorConfig(initial_limit=2, max_limit=2))
    judge = LLMJudge(
        "https://slow-429.test/v1",
        "key",
        "m",
        max_retries=0,
        backoff_sec=0,
        coordinator=coord,
        connection_uuid="conn-slow-429",
        transport=httpx.MockTransport(handler),
    )
    err_box: list[BaseException] = []

    def run_judge():
        try:
            judge.judge("blocked")
        except BaseException as exc:  # noqa: BLE001
            err_box.append(exc)

    t = threading.Thread(target=run_judge)
    t.start()
    try:
        assert headers_sent.wait(timeout=1.0)
        # Body is STILL blocked, yet cooldown must already be active!
        snap = coord.snapshot("conn:conn-slow-429")
        assert snap["cooldown_remaining_sec"] > 0.2
        assert snap["current_limit"] == 1
        assert snap["probing_required"] is True
    finally:
        release_body.set()
        t.join(timeout=2.0)
        judge.close()
    assert len(err_box) == 1 and isinstance(err_box[0], JudgeUnavailable)
    assert coord.snapshot("conn:conn-slow-429")["in_flight"] == 0


def test_queued_timeout_full_and_cancelled_consume_no_budget_and_release_slots():
    entered = threading.Event()
    release = threading.Event()
    posts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        posts += 1
        entered.set()
        release.wait(timeout=2.0)
        return httpx.Response(200, content=_ok_body())

    coord = LLMJudgeCoordinator(
        CoordinatorConfig(initial_limit=1, max_limit=1, max_queue=1, max_wait_sec=0.1)
    )
    holder = LLMJudge(
        "https://q.test/v1",
        "k",
        "m",
        max_retries=0,
        coordinator=coord,
        connection_uuid="conn-q",
        transport=httpx.MockTransport(handler),
    )
    hooks_timeout = CountingHooks()
    hooks_full = CountingHooks()
    hooks_cancel = CountingHooks()
    cancel_ev = threading.Event()
    waiter_timeout = LLMJudge(
        "https://q.test/v1",
        "k",
        "m",
        max_retries=0,
        coordinator=coord,
        connection_uuid="conn-q",
        transport=httpx.MockTransport(handler),
    )
    waiter_cancel = LLMJudge(
        "https://q.test/v1",
        "k",
        "m",
        max_retries=0,
        coordinator=coord,
        connection_uuid="conn-q",
        cancel_event=cancel_ev,
        transport=httpx.MockTransport(handler),
    )
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            f_hold = pool.submit(holder.judge, "hold")
            assert entered.wait(timeout=1.0)
            # Occupy the single queue slot and let it time out.
            f_timeout = pool.submit(waiter_timeout.judge, "q1", attempts=hooks_timeout)
            time.sleep(0.02)
            # Second waiter hits max_queue=1 immediately with zero claim().
            with pytest.raises(JudgeUnavailable, match="queue_full"):
                waiter_timeout.judge("q-full", attempts=hooks_full)
            assert hooks_full.claims == 0
            # Wait for timeout waiter to fail with zero claim().
            with pytest.raises(JudgeUnavailable, match="queue_timeout"):
                f_timeout.result(timeout=1.0)
            assert hooks_timeout.claims == 0
            # Pre-cancelled waiter consumes zero budget.
            cancel_ev.set()
            with pytest.raises(JudgeUnavailable, match="queue_cancelled"):
                waiter_cancel.judge("q-cancel", attempts=hooks_cancel)
            assert hooks_cancel.claims == 0
            release.set()
            assert f_hold.result(timeout=1.0)["metrics"][0]["verdict"] == "good"
        assert posts == 1
        snap = coord.snapshot("conn:conn-q")
        assert snap["in_flight"] == 0 and snap["queued"] == 0
        assert snap["queue_rejected"] == 1
        assert snap["queue_timeouts"] == 1
        assert snap["queue_cancelled"] == 1
    finally:
        release.set()
        holder.close()
        waiter_timeout.close()
        waiter_cancel.close()


def test_exceptions_timeouts_and_accounting_failure_release_capacity_without_duplicate_post():
    coord = LLMJudgeCoordinator(CoordinatorConfig(initial_limit=1, max_limit=1))
    posts = 0

    def fail_timeout(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        posts += 1
        raise httpx.ReadTimeout("secret timeout", request=request)

    j_timeout = LLMJudge(
        "https://err.test/v1",
        "k",
        "m",
        max_retries=0,
        coordinator=coord,
        connection_uuid="conn-err",
        transport=httpx.MockTransport(fail_timeout),
    )
    hooks = CountingHooks(fail_finish=True)

    def ok_handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        posts += 1
        return httpx.Response(200, content=_ok_body())

    j_audit = LLMJudge(
        "https://err.test/v1",
        "k",
        "m",
        max_retries=2,
        backoff_sec=0,
        coordinator=coord,
        connection_uuid="conn-err",
        transport=httpx.MockTransport(ok_handler),
    )
    try:
        with pytest.raises(JudgeUnavailable):
            j_timeout.judge("timeout")
        assert coord.snapshot("conn:conn-err")["in_flight"] == 0

        # Accounting failure on finish() must release slot and never resend POST.
        with pytest.raises(AttemptAuditError):
            j_audit.judge("audit-fail", attempts=hooks)
        assert posts == 2  # 1 timeout + 1 ok (no retry!)
        assert hooks.claims == 1 and hooks.finishes == 1
        assert coord.snapshot("conn:conn-err")["in_flight"] == 0

        # Slot must be usable again immediately.
        assert j_audit.judge("recover")["metrics"][0]["verdict"] == "good"
        assert coord.snapshot("conn:conn-err")["in_flight"] == 0
    finally:
        j_timeout.close()
        j_audit.close()


def test_single_probe_after_cooldown_prevents_retry_burst_and_ignores_stale_clock():
    now = [0.0]

    def clock() -> float:
        return now[0]

    coord = LLMJudgeCoordinator(
        CoordinatorConfig(
            initial_limit=4, max_limit=4, max_queue=8, max_wait_sec=1.0, recovery_successes=2
        ),
        clock=clock,
    )
    lease = coord.acquire("conn:a")
    lease.record_rate_limit(1.0)
    lease.release("rate_limited")

    # Still in cooldown -> queue_timeout with immediate zero wait
    with pytest.raises(JudgeAdmissionError) as exc:
        coord.acquire("conn:a", max_wait_sec=0.0)
    assert exc.value.reason == "queue_timeout"

    # Cooldown expired -> exactly one probe granted; second caller cannot enter simultaneously
    now[0] = 1.1
    probe = coord.acquire("conn:a")
    assert probe.is_probe is True
    with pytest.raises(JudgeAdmissionError) as exc:
        coord.acquire("conn:a", max_wait_sec=0.0)
    assert exc.value.reason == "queue_timeout"

    # Probe succeeds -> probing cleared, still at limit 1 until recovery_successes=2 met
    probe.release("success")
    assert coord.snapshot("conn:a")["current_limit"] == 1
    assert coord.snapshot("conn:a")["probing_required"] is False
    second = coord.acquire("conn:a")
    second.release("success")
    assert coord.snapshot("conn:a")["current_limit"] == 2


def test_runner_lane_isolation_keeps_healthy_connection_and_rules_unblocked():
    from types import SimpleNamespace

    from agentlens.domain.enums import DiagnoserMode
    from agentlens.kernel.worker.runner import Runner

    runner = Runner(
        task_table=None,
        job_table=None,
        dataset_table=None,
        diagnoser_table=None,
        trace_store=None,
        record_store=None,
        self_uuid="w",
    )
    lane_a = runner._lane_key_for(
        SimpleNamespace(mode=DiagnoserMode.LLM),
        {"model_connection_uuid": "conn-a", "model": {"endpoint": "http://a/v1", "api_key": "k"}},
    )
    lane_b = runner._lane_key_for(
        SimpleNamespace(mode=DiagnoserMode.LLM),
        {"model_connection_uuid": "conn-b", "model": {"endpoint": "http://b/v1", "api_key": "k"}},
    )
    lane_rule = runner._lane_key_for(SimpleNamespace(mode=DiagnoserMode.RULE), {})
    assert lane_a != lane_b
    assert lane_rule == "default"

    release_a = threading.Event()
    started_a = threading.Semaphore(0)

    def block_a():
        started_a.release()
        release_a.wait(timeout=3.0)
        return "a-done"

    try:
        # Saturate all 4 workers in connection A's thread pool lane.
        a_futures = [runner._submit_in_lane(lane_a, block_a) for _ in range(4)]
        for _ in range(4):
            assert started_a.acquire(timeout=1.0)
        # Connection B and default rule lane must still complete immediately.
        assert runner._submit_in_lane(lane_b, lambda: "b-ok").result(timeout=0.5) == "b-ok"
        assert runner._submit_in_lane(lane_rule, lambda: "r-ok").result(timeout=0.5) == "r-ok"
        release_a.set()
        assert [f.result(timeout=1.0) for f in a_futures] == ["a-done"] * 4
    finally:
        release_a.set()
        runner._close_executors()
