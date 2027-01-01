"""Integration tests for per-connection LLM Judge coordination within one Worker.

Covers:
1. Two local mock HTTP servers (A and B) with exact timestamped timeline proving:
   - Repeated HTTP 429 + Retry-After (delta-seconds and HTTP-date) on A pauses new dispatches
     to A during cooldown while B continues completing requests concurrently without blocking.
   - Gradual ramp-up on A after cooldown (probe 1 -> AIMD step-up on consecutive successes,
     avoiding a retry burst / thundering herd).
2. Request budget and accounting invariants with TaskJudgeRequestLedger:
   - Queueing alone consumes ZERO budget; rejected/timed-out/cancelled queued calls consume
     ZERO budget.
   - Accounting failure after a model response returns NEVER triggers a duplicate HTTP call
     and releases capacity cleanly.
3. Multi-Runner Worker isolation:
   - Concurrent Runner tasks waiting on throttled Connection A do NOT starve concurrent Runner
     tasks running against healthy Connection B.
"""

from __future__ import annotations

import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from agentlens.diagnoser.base import ExecutorFailure, execute_with_applicability
from agentlens.domain.enums import DiagnoserMode, DiagnoserType, ModelConnectionStatus
from agentlens.domain.execution_policy import bounded_core_execution_policy
from agentlens.infra.llm_judge import (
    CoordinatorPolicy,
    JudgeConnectionCoordinator,
    JudgeQueueCancelled,
    JudgeUnavailable,
    LLMJudge,
)
from agentlens.infra.llm_judge.attempts import AttemptAuditError
from agentlens.infra.ob.judge_request_ledger import TaskJudgeRequestLedger
from agentlens.infra.ob.models import TaskModel
from agentlens.kernel.worker.runner import Runner, _RunAcc
from agentlens.service.execution_snapshot import (
    build_execution_snapshot,
    restore_execution_snapshot,
)
from tests.unit.diagnoser.test_core_execution_policy import inputs
from tests.unit.diagnoser.test_general_llm_templates import trace as make_trace


@dataclass(frozen=True)
class TimelineEvent:
    t_ms: float
    connection: str
    event: str
    request_seq: int
    status: int | None
    active_on_connection: int
    coordinator_limit: int
    detail: str = ""


class _MockJudgeServer:
    """Real loopback HTTP server implementing /v1/chat/completions with timeline recording."""

    def __init__(
        self,
        name: str,
        *,
        t0: float,
        timeline: list[TimelineEvent],
        timeline_lock: threading.Lock,
        coordinator: JudgeConnectionCoordinator,
        connection_key: str,
        response_delay_sec: float = 0.04,
        throttle_schedule: list[tuple[str, float]] | None = None,
    ) -> None:
        self.name = name
        self._t0 = t0
        self._timeline = timeline
        self._timeline_lock = timeline_lock
        self._coordinator = coordinator
        self._connection_key = connection_key
        self._response_delay_sec = response_delay_sec
        self._throttle_schedule = list(throttle_schedule or [])
        self._state_lock = threading.Lock()
        self.request_count = 0
        self.active = 0
        self.max_active = 0
        self.cooldown_windows: list[tuple[float, float]] = []

        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):  # noqa: A002
                return

            def do_POST(self):  # noqa: N802
                content_len = int(self.headers.get("Content-Length", "0"))
                if content_len > 0:
                    self.rfile.read(content_len)
                server_ref._handle_post(self)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2.0)

    def _record(
        self,
        event: str,
        seq: int,
        status: int | None,
        active: int,
        detail: str = "",
    ) -> float:
        now = time.monotonic()
        t_ms = round((now - self._t0) * 1000.0, 1)
        limit = self._coordinator.snapshot(self._connection_key).limit
        with self._timeline_lock:
            self._timeline.append(
                TimelineEvent(
                    t_ms=t_ms,
                    connection=self.name,
                    event=event,
                    request_seq=seq,
                    status=status,
                    active_on_connection=active,
                    coordinator_limit=limit,
                    detail=detail,
                )
            )
        return t_ms

    def _handle_post(self, handler: BaseHTTPRequestHandler) -> None:
        with self._state_lock:
            self.request_count += 1
            seq = self.request_count
            self.active += 1
            active_now = self.active
            if active_now > self.max_active:
                self.max_active = active_now
            throttle = self._throttle_schedule.pop(0) if self._throttle_schedule else None

        self._record("dispatch_start", seq, None, active_now)
        try:
            if throttle is not None:
                mode, delay_sec = throttle
                if mode == "http-date":
                    now_wall = time.time()
                    target_epoch = float(math.ceil(now_wall + delay_sec))
                    effective_delay_sec = max(0.0, target_epoch - now_wall)
                    header_val = format_datetime(datetime.fromtimestamp(target_epoch, tz=UTC))
                else:
                    effective_delay_sec = delay_sec
                    header_val = f"{delay_sec:.2f}"
                body = json.dumps({"error": {"code": "rate_limit_exceeded"}}).encode("utf-8")
                t_resp = self._record(
                    "response_429",
                    seq,
                    429,
                    active_now,
                    detail=f"Retry-After({mode})={header_val}",
                )
                with self._state_lock:
                    self.cooldown_windows.append((t_resp, t_resp + effective_delay_sec * 1000.0))
                handler.send_response(429)
                handler.send_header("Content-Type", "application/json")
                handler.send_header("Retry-After", header_val)
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                handler.wfile.write(body)
                return

            time.sleep(self._response_delay_sec)
            body = json.dumps(
                {
                    "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    '{"metrics":[{"name":"quality","verdict":"good",'
                                    '"reason":"ok","evidence":{}}]}'
                                )
                            }
                        }
                    ],
                }
            ).encode("utf-8")
            self._record("response_200", seq, 200, active_now)
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
        finally:
            with self._state_lock:
                self.active -= 1


def run_two_mock_timeline_scenario() -> dict:
    """Execute the two-mock-connection (A and B) scenario and return structured timeline data."""
    t0 = time.monotonic()
    timeline: list[TimelineEvent] = []
    timeline_lock = threading.Lock()
    coordinator = JudgeConnectionCoordinator(
        CoordinatorPolicy(
            initial_concurrency=3,
            min_concurrency=1,
            max_concurrency=4,
            max_queue_size=32,
            max_queue_wait_sec=5.0,
            ramp_up_successes=2,
            max_cooldown_sec=5.0,
        )
    )
    key_a = "connection:mock-conn-A"
    key_b = "connection:mock-conn-B"

    # Connection A returns HTTP 429 twice (first with delta-seconds, second with HTTP-date),
    # then succeeds cleanly with 55ms latency so concurrent ramp-up is clearly measurable.
    server_a = _MockJudgeServer(
        "A",
        t0=t0,
        timeline=timeline,
        timeline_lock=timeline_lock,
        coordinator=coordinator,
        connection_key=key_a,
        response_delay_sec=0.055,
        throttle_schedule=[("delta-seconds", 0.35), ("http-date", 0.45)],
    )
    server_b = _MockJudgeServer(
        "B",
        t0=t0,
        timeline=timeline,
        timeline_lock=timeline_lock,
        coordinator=coordinator,
        connection_key=key_b,
        response_delay_sec=0.025,
        throttle_schedule=[],
    )
    server_a.start()
    server_b.start()

    try:
        # 1) Trigger initial 429 on A via a single call so cooldown #1 starts cleanly,
        #    then submit a burst of concurrent calls to A (which share one Worker coordinator)
        #    and continuous concurrent calls to B while A is in cooldown.
        a_results: list[dict] = []
        b_results: list[dict] = []
        errors: list[tuple[str, Exception]] = []

        def call_a(idx: int) -> None:
            judge = LLMJudge(
                server_a.base_url,
                "dummy-key-a",
                "model-a",
                max_retries=2,
                backoff_sec=0.05,
                coordinator=coordinator,
                connection_key=key_a,
            )
            try:
                res = judge.judge(f"trace-A-{idx}")
                a_results.append(res)
            except Exception as exc:  # noqa: BLE001
                errors.append((f"A-{idx}", exc))
            finally:
                judge.close()

        def call_b(idx: int) -> None:
            judge = LLMJudge(
                server_b.base_url,
                "dummy-key-b",
                "model-b",
                max_retries=1,
                backoff_sec=0.05,
                coordinator=coordinator,
                connection_key=key_b,
            )
            try:
                res = judge.judge(f"trace-B-{idx}")
                b_results.append(res)
            except Exception as exc:  # noqa: BLE001
                errors.append((f"B-{idx}", exc))
            finally:
                judge.close()

        with ThreadPoolExecutor(max_workers=16) as pool:
            # Start first A caller to trigger 429 #1 (delta-seconds Retry-After=0.35s).
            f_a0 = pool.submit(call_a, 0)
            deadline = time.monotonic() + 2.0
            while not server_a.cooldown_windows and time.monotonic() < deadline:
                time.sleep(0.005)
            assert server_a.cooldown_windows, "expected first 429 cooldown on A"

            # While A is in cooldown, fan out 8 more concurrent callers on A AND 10 callers on B.
            a_futures = [f_a0] + [pool.submit(call_a, i) for i in range(1, 9)]
            b_futures = []
            for i in range(10):
                b_futures.append(pool.submit(call_b, i))
                if i in (2, 5):
                    time.sleep(0.08)

            for f in b_futures:
                f.result(timeout=5.0)
            for f in a_futures:
                f.result(timeout=10.0)

        snap_a = coordinator.snapshot(key_a)
        snap_b = coordinator.snapshot(key_b)
        return {
            "timeline": sorted(timeline, key=lambda e: (e.t_ms, e.connection, e.request_seq)),
            "cooldown_windows_a": list(server_a.cooldown_windows),
            "a_results": a_results,
            "b_results": b_results,
            "errors": errors,
            "snap_a": snap_a,
            "snap_b": snap_b,
            "server_a_requests": server_a.request_count,
            "server_b_requests": server_b.request_count,
        }
    finally:
        server_a.stop()
        server_b.stop()


def test_two_mock_connections_cooldown_isolation_and_gradual_ramp_up():
    report = run_two_mock_timeline_scenario()

    assert report["errors"] == []
    assert len(report["a_results"]) == 9
    assert len(report["b_results"]) == 10
    assert report["server_a_requests"] == 11  # 2 x HTTP 429 + 9 x HTTP 200
    assert report["server_b_requests"] == 10

    timeline: list[TimelineEvent] = report["timeline"]
    cooldown_windows = report["cooldown_windows_a"]
    assert len(cooldown_windows) == 2

    a_dispatches = [e for e in timeline if e.connection == "A" and e.event == "dispatch_start"]
    b_completions = [e for e in timeline if e.connection == "B" and e.event == "response_200"]

    # 1) Repeated 429 + Retry-After pauses new dispatches to A during BOTH cooldown windows.
    #    Use a small 50ms boundary tolerance for HTTP round-trip / thread scheduling jitter.
    for cd_start, cd_end in cooldown_windows:
        strict_start = cd_start + 50.0
        strict_end = cd_end - 80.0
        assert strict_end > strict_start
        violations = [e for e in a_dispatches if strict_start < e.t_ms < strict_end]
        assert violations == [], f"dispatches to A occurred during cooldown: {violations}"

    # Verify cooldown #1 (~350ms) and cooldown #2 (HTTP-date >=450ms) separated A dispatches.
    a_429s = [e for e in timeline if e.connection == "A" and e.event == "response_429"]
    assert len(a_429s) == 2
    assert a_dispatches[1].t_ms - a_429s[0].t_ms >= 250.0  # waited for Retry-After=0.35s
    assert (
        a_dispatches[2].t_ms - a_429s[1].t_ms >= 350.0
    )  # waited for HTTP-date Retry-After >=0.45s

    # 2) While A was paused in cooldown, B kept completing new requests concurrently.
    first_cd_start = cooldown_windows[0][0]
    last_a_recovery_dispatch = a_dispatches[2].t_ms
    b_completed_during_a_pause = [
        e for e in b_completions if first_cd_start <= e.t_ms <= last_a_recovery_dispatch
    ]
    assert len(b_completed_during_a_pause) >= 6

    # 3) Gradual ramp-up on A after cooldown (no thundering herd):
    #    First two post-cooldown dispatches (seq 3 and seq 4) run at probe concurrency == 1.
    post_cooldown_dispatches = [e for e in a_dispatches if e.request_seq >= 3]
    assert post_cooldown_dispatches[0].active_on_connection == 1
    assert post_cooldown_dispatches[0].coordinator_limit == 1
    assert post_cooldown_dispatches[1].active_on_connection == 1
    assert post_cooldown_dispatches[1].coordinator_limit == 1

    #    After consecutive successes, limit ramps gradually: 1 -> 2 -> 3 -> 4 (no jump to 4).
    observed_limits = [e.coordinator_limit for e in post_cooldown_dispatches]
    assert 1 in observed_limits
    assert 2 in observed_limits
    assert max(observed_limits) >= 3
    for prev, curr in zip(observed_limits, observed_limits[1:], strict=False):
        assert curr - prev <= 1, f"concurrency jumped too fast: {observed_limits}"
    #    Actual parallel concurrency on server A increases past 1 only after ramp-up.
    assert max(e.active_on_connection for e in post_cooldown_dispatches[2:]) >= 2

    # 4) Clean release at end of run.
    assert report["snap_a"].in_flight == 0
    assert report["snap_a"].queued == 0
    assert report["snap_b"].in_flight == 0
    assert report["snap_b"].queued == 0


def _inmem_ledger(snapshot=None, *, fail_finish: bool = False):
    d, job, dataset, connection = inputs()
    if snapshot is None:
        snapshot = build_execution_snapshot(
            job,
            dataset,
            [d],
            model_connections={"connection": connection},
            execution_policy=bounded_core_execution_policy(["t"]),
        )
    row = TaskModel(
        uuid="task-1",
        job_uuid="job-1",
        status="running",
        worker="w",
        attempt=1,
        scheduled_at=datetime.now(),
        execution_snapshot=snapshot,
    )
    lock = threading.Lock()
    finish_attempts = []

    class Session:
        def __enter__(self):
            lock.acquire()
            self.local = deepcopy(row)
            return self

        def __exit__(self, *args):
            lock.release()

        def scalar(self, statement):
            return self.local

        def commit(self):
            entries = (self.local.judge_request_ledger or {}).get("entries", [])
            if (
                fail_finish
                and entries
                and entries[-1].get("outcome") in {"response", "request_error"}
            ):
                finish_attempts.append(entries[-1]["outcome"])
                raise RuntimeError("simulated DB accounting failure")
            row.judge_request_ledger = deepcopy(self.local.judge_request_ledger)

    return TaskJudgeRequestLedger(Session), row, d, snapshot, finish_attempts


def test_queued_and_abandoned_calls_consume_zero_request_budget():
    ledger, _row, _d, _snapshot, _ = _inmem_ledger()
    coord = JudgeConnectionCoordinator(
        CoordinatorPolicy(
            initial_concurrency=1,
            max_concurrency=1,
            max_queue_size=2,
            max_queue_wait_sec=0.12,
        )
    )
    holder_entered = threading.Event()
    release_holder = threading.Event()
    http_calls = []

    def transport(request):
        http_calls.append(request)
        holder_entered.set()
        release_holder.wait(timeout=2.0)
        return httpx.Response(
            200,
            json={
                "usage": {"total_tokens": 5},
                "choices": [
                    {
                        "message": {
                            "content": '{"metrics":[{"name":"q","verdict":"good","reason":"ok"}]}'
                        }
                    }
                ],
            },
        )

    def make_judge() -> LLMJudge:
        return LLMJudge(
            "https://example.test/v1",
            "dummy",
            "m",
            max_retries=2,
            backoff_sec=0,
            transport=httpx.MockTransport(transport),
            coordinator=coord,
            connection_key="connection:budget-A",
        )

    # 1) Start one dispatched call that occupies the single connection slot.
    j_holder = make_judge()
    holder_result = []

    def run_holder():
        holder_result.append(j_holder.judge("p0", attempts=ledger.bind("task-1", "w", 1, "case-0")))

    t_holder = threading.Thread(target=run_holder)
    t_holder.start()
    assert holder_entered.wait(timeout=1.0)
    assert ledger.summary("task-1").reserved_slots == 1

    # 2) Queue caller #1 (will be cancelled) and caller #2 (will hit queue wait timeout).
    cancel_ev = threading.Event()
    cancel_errors = []
    timeout_errors = []

    j_cancel = make_judge()
    j_timeout = make_judge()
    j_full = make_judge()

    def run_cancel():
        try:
            j_cancel.judge(
                "p1",
                attempts=ledger.bind("task-1", "w", 1, "case-1"),
                cancel_event=cancel_ev,
            )
        except BaseException as exc:  # noqa: BLE001
            cancel_errors.append(exc)

    def run_timeout():
        try:
            j_timeout.judge("p2", attempts=ledger.bind("task-1", "w", 1, "case-2"))
        except BaseException as exc:  # noqa: BLE001
            timeout_errors.append(exc)

    t_cancel = threading.Thread(target=run_cancel)
    t_cancel.start()
    _wait_for(lambda: coord.snapshot("connection:budget-A").queued == 1)

    t_timeout = threading.Thread(target=run_timeout)
    t_timeout.start()
    _wait_for(lambda: coord.snapshot("connection:budget-A").queued == 2)

    # Queue is full (2/2) AND neither queued caller has claimed budget yet!
    assert ledger.summary("task-1").reserved_slots == 1

    # 3) Caller #3 hits JudgeQueueFull immediately -> raises JudgeUnavailable, ZERO budget used!
    with pytest.raises(JudgeUnavailable, match="connection queue full") as full_exc:
        j_full.judge("p3", attempts=ledger.bind("task-1", "w", 1, "case-3"))
    assert full_exc.value.observations == []
    assert ledger.summary("task-1").reserved_slots == 1

    # 4) Cancel queued caller #1 -> raises JudgeQueueCancelled, ZERO budget used!
    cancel_ev.set()
    t_cancel.join(timeout=1.0)
    assert len(cancel_errors) == 1 and isinstance(cancel_errors[0], JudgeQueueCancelled)
    assert ledger.summary("task-1").reserved_slots == 1

    # 5) Let queued caller #2 hit wait deadline -> raises JudgeUnavailable, ZERO budget used!
    t_timeout.join(timeout=1.0)
    assert len(timeout_errors) == 1 and isinstance(timeout_errors[0], JudgeUnavailable)
    assert timeout_errors[0].observations == []
    assert ledger.summary("task-1").reserved_slots == 1

    # 6) Release holder -> finishes cleanly; total budget reservations == 1, HTTP calls == 1.
    release_holder.set()
    t_holder.join(timeout=1.0)
    for j in (j_holder, j_cancel, j_timeout, j_full):
        j.close()

    assert len(holder_result) == 1
    assert len(http_calls) == 1
    summary = ledger.summary("task-1")
    assert summary.reserved_slots == 1
    assert summary.response_confirmed_attempts == 1
    snap = coord.snapshot("connection:budget-A")
    assert snap.in_flight == 0
    assert snap.queued == 0


def test_accounting_failure_after_response_never_triggers_duplicate_model_call():
    ledger, _row, _d, _snapshot, finish_attempts = _inmem_ledger(fail_finish=True)
    coord = JudgeConnectionCoordinator(
        CoordinatorPolicy(initial_concurrency=2, max_concurrency=2, max_queue_wait_sec=2.0)
    )
    http_calls = []

    def transport(request):
        http_calls.append(request)
        return httpx.Response(
            200,
            json={
                "usage": {"total_tokens": 11},
                "choices": [
                    {
                        "message": {
                            "content": '{"metrics":[{"name":"q","verdict":"good","reason":"ok"}]}'
                        }
                    }
                ],
            },
        )

    judge = LLMJudge(
        "https://example.test/v1",
        "dummy",
        "m",
        max_retries=2,
        backoff_sec=0,
        transport=httpx.MockTransport(transport),
        coordinator=coord,
        connection_key="connection:acct-A",
    )
    try:
        with pytest.raises(AttemptAuditError):
            judge.judge("p", attempts=ledger.bind("task-1", "w", 1, "case-acct"))
    finally:
        judge.close()

    # Model was called ONCE and NEVER retried despite accounting failure; slot released cleanly.
    assert len(http_calls) == 1
    assert len(finish_attempts) == 1
    snap = coord.snapshot("connection:acct-A")
    assert snap.in_flight == 0
    assert snap.queued == 0


def test_runner_tasks_waiting_on_throttled_connection_a_do_not_starve_connection_b():
    """Nine concurrent Runners on throttled Connection A must not block healthy Connection B."""
    coord = JudgeConnectionCoordinator(
        CoordinatorPolicy(
            initial_concurrency=2,
            max_concurrency=4,
            max_queue_size=32,
            max_queue_wait_sec=3.0,
            ramp_up_successes=2,
            max_cooldown_sec=3.0,
        )
    )
    t0 = time.monotonic()
    timeline: list[TimelineEvent] = []
    timeline_lock = threading.Lock()
    server_a = _MockJudgeServer(
        "A",
        t0=t0,
        timeline=timeline,
        timeline_lock=timeline_lock,
        coordinator=coord,
        connection_key="connection:conn-A",
        response_delay_sec=0.02,
        throttle_schedule=[("delta-seconds", 0.45)],
    )
    server_b = _MockJudgeServer(
        "B",
        t0=t0,
        timeline=timeline,
        timeline_lock=timeline_lock,
        coordinator=coord,
        connection_key="connection:conn-B",
        response_delay_sec=0.01,
        throttle_schedule=[],
    )
    server_a.start()
    server_b.start()

    try:
        conn_a = SimpleNamespace(
            uuid="conn-A",
            space_uuid="s",
            endpoint=server_a.base_url,
            model_name="m-a",
            api_key="key-a",
            status=ModelConnectionStatus.AVAILABLE,
        )
        conn_b = SimpleNamespace(
            uuid="conn-B",
            space_uuid="s",
            endpoint=server_b.base_url,
            model_name="m-b",
            api_key="key-b",
            status=ModelConnectionStatus.AVAILABLE,
        )
        conns = {"conn-A": conn_a, "conn-B": conn_b}
        mc_table = SimpleNamespace(get_in_space=lambda uuid, _space: conns.get(uuid))

        def make_diagnoser(conn_uuid: str, name: str):
            return SimpleNamespace(
                uuid=f"dg-{name}",
                space_uuid="s",
                agent_uuid="a",
                name=name,
                type=DiagnoserType.CUSTOM,
                mode=DiagnoserMode.LLM,
                version="1.0.0",
                spec={
                    "model_connection_uuid": conn_uuid,
                    "prompt": "Evaluate: {{user_query}}",
                    "metrics": [{"name": "quality", "desc": "q"}],
                    "temperature": 0,
                    "enable_thinking": False,
                },
            )

        def run_one_task(conn_uuid: str, idx: int) -> tuple[str, float, int]:
            written = []
            record_store = SimpleNamespace(write_record=lambda rec, attempt=0: written.append(rec))
            runner = Runner(
                task_table=None,
                job_table=None,
                dataset_table=None,
                diagnoser_table=None,
                trace_store=None,
                record_store=record_store,
                model_connection_table=mc_table,
                self_uuid="worker-1",
                judge_coordinator=coord,
            )
            diag = make_diagnoser(conn_uuid, f"{conn_uuid}-{idx}")
            task = SimpleNamespace(
                uuid=f"task-{conn_uuid}-{idx}", attempt=1, execution_snapshot=None
            )
            job = SimpleNamespace(
                uuid=f"job-{conn_uuid}-{idx}",
                space_uuid="s",
                spec={"save_badcase_only": False},
            )
            acc = _RunAcc(business_time=datetime.now())
            try:
                saved = runner._evaluate_all(
                    task,
                    job,
                    [diag],
                    [make_trace(request=f"req-{idx}", final=f"ans-{idx}")],
                    acc=acc,
                )
            finally:
                runner._close_executors()
            good_count = acc.stats["diagnosers"][diag.uuid]["quality"]["good"]
            elapsed = time.monotonic() - t0
            return conn_uuid, elapsed, saved, good_count

        # Launch 9 concurrent tasks on A (more than old global 8-thread _DIAGNOSIS_POOL!),
        # wait until A enters cooldown, then launch 3 concurrent tasks on B.
        with ThreadPoolExecutor(max_workers=14) as pool:
            a_futs = [pool.submit(run_one_task, "conn-A", i) for i in range(9)]
            _wait_for(lambda: len(server_a.cooldown_windows) >= 1, timeout=2.0)
            b_started = time.monotonic()
            b_futs = [pool.submit(run_one_task, "conn-B", i) for i in range(3)]

            b_done = [f.result(timeout=2.0) for f in b_futs]
            b_wall = time.monotonic() - b_started
            a_done = [f.result(timeout=5.0) for f in a_futs]

        # All 3 Connection-B tasks finished quickly while Connection A was still in cooldown!
        assert b_wall < 0.35, f"Connection B was delayed by Connection A cooldown: {b_wall:.3f}s"
        assert all(saved == 1 and good == 1 for _, _, saved, good in b_done)
        assert all(saved == 1 and good == 1 for _, _, saved, good in a_done)
        assert coord.snapshot("connection:conn-A").in_flight == 0
        assert coord.snapshot("connection:conn-B").in_flight == 0
    finally:
        server_a.stop()
        server_b.stop()


def test_runner_wires_connection_key_and_preserves_bounded_executor_path():
    ledger, row, _d, snapshot, _ = _inmem_ledger()
    _, _, restored = restore_execution_snapshot(snapshot)
    d = restored[0]
    coord = JudgeConnectionCoordinator(CoordinatorPolicy(initial_concurrency=2, max_concurrency=2))
    runner = Runner(
        task_table=None,
        job_table=None,
        dataset_table=None,
        diagnoser_table=None,
        trace_store=None,
        record_store=None,
        self_uuid="w",
        session_factory=ledger._sf,
        judge_coordinator=coord,
    )
    runner._execution_snapshot = snapshot
    try:
        executor = runner._prepare_executors([d], row)[0]["executor"]
        assert executor._coordinator is coord
        assert executor._connection_key == "connection:connection"
        # When queue is full (max_queue_size=0) and slot is held, bounded executor fails cleanly
        # with zero budget reservations!
        tight_coord = JudgeConnectionCoordinator(
            CoordinatorPolicy(
                initial_concurrency=1,
                max_concurrency=1,
                max_queue_size=0,
                max_queue_wait_sec=0.5,
            )
        )
        executor.configure_coordinator(tight_coord, "connection:connection")
        executor._judge = LLMJudge(
            "https://example.test/v1",
            "dummy",
            "m",
            transport=httpx.MockTransport(lambda req: pytest.fail("HTTP must not be called")),
            coordinator=tight_coord,
            connection_key="connection:connection",
        )
        with tight_coord.acquire("connection:connection"):
            with pytest.raises(ExecutorFailure) as exc:
                execute_with_applicability(
                    executor,
                    make_trace(request="fixture request", final="fixture answer"),
                )
        assert exc.value.code == "judge_unavailable"
        assert exc.value.evidence["judge_requests"] == []
        assert ledger.summary("task-1").reserved_slots == 0
    finally:
        runner._close_executors()


def test_runner_close_executors_shuts_down_eval_pool_before_closing_executors():
    order: list[str] = []
    started = threading.Event()
    release_worker = threading.Event()

    class _Executor:
        def close(self) -> None:
            order.append("executor_close")

    runner = Runner(
        task_table=None,
        job_table=None,
        dataset_table=None,
        diagnoser_table=None,
        trace_store=None,
        record_store=None,
        self_uuid="w",
    )
    runner._executor_cache["dg-1"] = _Executor()
    runner._eval_pool = ThreadPoolExecutor(max_workers=1)

    def in_flight_task() -> None:
        started.set()
        release_worker.wait(timeout=2.0)
        order.append("pool_task_done")

    runner._eval_pool.submit(in_flight_task)
    assert started.wait(timeout=1.0)

    closer = threading.Thread(target=runner._close_executors)
    closer.start()
    time.sleep(0.03)
    # Executor must NOT be closed while the eval pool task is still running.
    assert order == []
    release_worker.set()
    closer.join(timeout=2.0)

    assert order == ["pool_task_done", "executor_close"]
    assert runner._eval_pool is None
    assert runner._executor_cache == {}


def test_runner_preserves_single_arg_build_judge_contract_and_applies_coordinator(monkeypatch):
    from unittest.mock import Mock

    coord = JudgeConnectionCoordinator(CoordinatorPolicy(initial_concurrency=2, max_concurrency=2))
    conn = SimpleNamespace(
        uuid="conn-single-arg",
        space_uuid="s",
        endpoint="https://fixture.invalid/v1",
        model_name="fixture-model",
        api_key="fixture-key",
        status=ModelConnectionStatus.AVAILABLE,
    )
    mc_table = SimpleNamespace(
        get_in_space=lambda uuid, _space: conn if uuid == conn.uuid else None
    )
    diag = SimpleNamespace(
        uuid="dg-single-arg",
        space_uuid="s",
        agent_uuid="a",
        name="single-arg-check",
        type=DiagnoserType.CUSTOM,
        mode=DiagnoserMode.LLM,
        version="1.0.0",
        spec={
            "model_connection_uuid": conn.uuid,
            "prompt": "Evaluate: {{user_query}}",
            "metrics": [{"name": "quality", "desc": "q"}],
            "temperature": 0,
            "enable_thinking": False,
        },
    )

    # 1) 1-arg _build_judge monkeypatch returning a Mock (as used by test_check_evidence.py).
    mock_judge = Mock()
    mock_judge.judge.return_value = {
        "metrics": [{"name": "quality", "verdict": "good", "reason": "ok", "evidence": {}}]
    }
    monkeypatch.setattr(
        "agentlens.diagnoser.executors.llm.base._build_judge", lambda spec: mock_judge
    )
    runner_mock = Runner(
        task_table=None,
        job_table=None,
        dataset_table=None,
        diagnoser_table=None,
        trace_store=None,
        record_store=SimpleNamespace(write_record=lambda *a, **kw: None),
        model_connection_table=mc_table,
        self_uuid="w",
        judge_coordinator=coord,
    )
    acc = _RunAcc(business_time=datetime.now())
    try:
        runner_mock._evaluate_all(
            SimpleNamespace(uuid="t-1", attempt=1, execution_snapshot=None),
            SimpleNamespace(uuid="j-1", space_uuid="s", spec={"save_badcase_only": False}),
            [diag],
            [make_trace(request="hello", final="world")],
            acc=acc,
        )
    finally:
        runner_mock._close_executors()
    mock_judge.judge.assert_called_once()
    assert acc.stats["diagnosers"][diag.uuid]["quality"]["good"] == 1

    # 2) 1-arg _build_judge returning a real LLMJudge still receives the Runner's coordinator & key.
    built_judges: list[LLMJudge] = []

    def build_real(spec):
        j = LLMJudge(
            spec["model"]["endpoint"],
            spec["model"]["api_key"],
            spec["model"]["model_id"],
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {
                                    "content": (
                                        '{"metrics":[{"name":"quality","verdict":"good",'
                                        '"reason":"ok","evidence":{}}]}'
                                    )
                                }
                            }
                        ]
                    },
                )
            ),
        )
        built_judges.append(j)
        return j

    monkeypatch.setattr("agentlens.diagnoser.executors.llm.base._build_judge", build_real)
    runner_real = Runner(
        task_table=None,
        job_table=None,
        dataset_table=None,
        diagnoser_table=None,
        trace_store=None,
        record_store=SimpleNamespace(write_record=lambda *a, **kw: None),
        model_connection_table=mc_table,
        self_uuid="w",
        judge_coordinator=coord,
    )
    acc_real = _RunAcc(business_time=datetime.now())
    try:
        runner_real._evaluate_all(
            SimpleNamespace(uuid="t-2", attempt=1, execution_snapshot=None),
            SimpleNamespace(uuid="j-2", space_uuid="s", spec={"save_badcase_only": False}),
            [diag],
            [make_trace(request="hello", final="world")],
            acc=acc_real,
        )
    finally:
        runner_real._close_executors()

    assert len(built_judges) == 1
    assert built_judges[0]._coordinator is coord
    assert built_judges[0].connection_key == f"connection:{conn.uuid}"
    assert coord.snapshot(f"connection:{conn.uuid}").total_succeeded == 1
    assert coord.snapshot(f"connection:{conn.uuid}").in_flight == 0


def _wait_for(predicate, timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("condition not met before timeout")
        time.sleep(0.005)
