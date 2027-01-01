"""Two loopback HTTP mocks behind the production Runner path; no real provider is involved."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from uuid import uuid4

import pytest

from agentlens.diagnoser.base import Executor, ExecutorFailure
from agentlens.domain.diagnoser import Diagnoser
from agentlens.domain.enums import DiagnoserMode, DiagnoserType, ModelConnectionStatus
from agentlens.infra.llm_judge.attempts import TrialAttempts
from agentlens.kernel.worker import judge_lanes
from agentlens.kernel.worker.runner import Runner, _RunAcc
from agentlens.service.datasource.trace import Trace
from tests.unit.infra.test_llm_attempt_hooks import response

COMPLETION = response().content


class MockProvider:
    """Loopback HTTP server. ``script(n)`` returns a Retry-After value or None for success."""

    def __init__(self, script=lambda _n: None, *, burst=0, delay=0.05):
        self.uuid = str(uuid4())
        self.requests = []
        self.succeeded = 0
        self._active = 0
        self._lock = threading.Lock()
        self._burst = threading.Barrier(burst) if burst else None
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                with provider._lock:
                    provider._active += 1
                    entry = {
                        "start": time.monotonic(),
                        "active": provider._active,
                        "succeeded_before": provider.succeeded,
                    }
                    provider.requests.append(entry)
                    number = len(provider.requests)
                retry_after = script(number)
                if number <= burst:
                    # All admitted requests are in flight before the first 429 is returned.
                    provider._burst.wait(10)
                else:
                    time.sleep(delay)
                body = b"{}" if retry_after else COMPLETION
                with provider._lock:
                    provider._active -= 1
                    provider.succeeded += not retry_after
                    entry.update(end=time.monotonic(), status=429 if retry_after else 200)
                self.send_response(entry["status"])
                if retry_after:
                    self.send_header("Retry-After", retry_after)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def provider():
    created = []

    def make(*args, **kwargs):
        created.append(MockProvider(*args, **kwargs))
        return created[-1]

    yield make
    for item in created:
        item.close()


@pytest.fixture(autouse=True)
def projected(monkeypatch):
    monkeypatch.setattr("agentlens.kernel.worker.runner.project_trace", lambda trace: trace)


class Task:
    """One Runner with ``size`` LLM diagnosers on the same connection."""

    def __init__(self, provider, size):
        self.records = []
        self.claims = 0
        self._lock = threading.Lock()
        connection = SimpleNamespace(
            uuid=provider.uuid,
            endpoint=provider.url,
            model_name="mock",
            api_key="dummy",
            status=ModelConnectionStatus.AVAILABLE,
        )
        self.runner = Runner(
            task_table=None,
            job_table=None,
            dataset_table=None,
            diagnoser_table=None,
            trace_store=None,
            record_store=SimpleNamespace(write_record=lambda record, **_: self._write(record)),
            model_connection_table=SimpleNamespace(get_in_space=lambda *_: connection),
            self_uuid="worker",
        )
        self.diagnosers = [
            Diagnoser(
                uuid=f"d{n}",
                space_uuid="s",
                agent_uuid="",
                name=f"d{n}",
                description="",
                type=DiagnoserType.CUSTOM,
                mode=DiagnoserMode.LLM,
                spec={
                    "prompt": "fixture",
                    "metrics": [{"name": "q"}],
                    "model_connection_uuid": provider.uuid,
                },
                version="v1",
                gmt_create=None,
                gmt_modified=None,
                creator=None,
                modifier=None,
            )
            for n in range(size)
        ]
        self.prepared = self.runner._prepare_executors(self.diagnosers)
        for item in self.prepared:
            item["executor"].attempt_hooks_for = lambda _trace_id: self._hooks()

    def _write(self, record):
        self.records.append(record)

    def _hooks(self):
        task = self

        class Counted(TrialAttempts):
            def claim(self):
                with task._lock:
                    task.claims += 1
                return super().claim()

        return Counted()

    def run(self, traces=1):
        try:
            self.runner._evaluate_all(
                SimpleNamespace(uuid="task", attempt=1),
                SimpleNamespace(uuid="job", spec={"save_badcase_only": False}),
                self.diagnosers,
                [Trace(f"t{n}", "custom", [{"trace_id": f"t{n}"}]) for n in range(traces)],
                acc=_RunAcc(),
                prepared=self.prepared,
            )
        finally:
            self.runner._close_executors()

    def verdicts(self):
        return [record.metrics[0].verdict.value for record in self.records]


def test_throttled_connection_pauses_while_the_other_completes_new_calls(provider):
    """A sends a full burst, is throttled twice, then recovers; B keeps evaluating throughout."""
    a = provider(lambda n: "1" if n <= 9 else None, burst=8)
    b = provider()
    a_tasks = [Task(a, 8) for _ in range(3)]
    b_task = Task(b, 1)
    with ThreadPoolExecutor(4) as runners:
        started = [runners.submit(task.run) for task in a_tasks]
        while len(a.requests) < 8:
            time.sleep(0.005)
        started.append(runners.submit(b_task.run, 30))
        for future in started:
            future.result(60)

    origin = a.requests[0]["start"]
    rows = sorted(
        (entry["start"], name, entry)
        for name, server in (("A", a), ("B", b))
        for entry in server.requests
    )
    print("\nlocal mocks: request start / response, seconds")
    for start, name, entry in rows:
        print(
            f"{name} {start - origin:6.3f} -> {entry['end'] - origin:6.3f}  "
            f"{entry['status']}  in flight {entry['active']}"
        )

    # Pauses: the first eight 429s, then one probe that is throttled again.
    probe = a.requests[8]
    windows = [
        (max(entry["end"] for entry in a.requests[:8]), probe["start"]),
        (probe["end"], a.requests[9]["start"]),
    ]
    for begin, end in windows:
        assert end - begin >= 0.95
        assert not [e for e in a.requests if begin < e["start"] < end]
        assert [e for e in b.requests if begin < e["start"] and e["end"] < end]

    # Recovery: one more parallel request per successful window, so 1, 2, 3 ... at most.
    for entry in a.requests[8:]:
        allowed, needed = 1, 1
        while entry["succeeded_before"] >= needed:
            allowed += 1
            needed += allowed
        assert entry["active"] <= allowed
    assert max(entry["active"] for entry in a.requests[8:]) >= 4

    # Every POST has exactly one claim, and nobody lost an evaluation.
    assert sum(task.claims for task in a_tasks) == len(a.requests) == 24 + 9
    assert [v for task in a_tasks for v in task.verdicts()] == ["good"] * 24
    assert b_task.claims == len(b.requests) == 30


def test_rules_and_other_connections_finish_while_all_judge_calls_wait(provider):
    a = provider(lambda n: "3" if n <= 8 else None, burst=8)
    tasks = [Task(a, 8) for _ in range(2)]
    mixed = Task(provider(), 1)

    class Rule(Executor):
        def evaluate(self, trace):
            raise ExecutorFailure("fixture", "rule ran")

    rule = replace(mixed.diagnosers[0], uuid="rule", mode=DiagnoserMode.RULE)
    mixed.prepared.append({"diagnoser": rule, "executor": Rule(rule.spec)})
    with ThreadPoolExecutor(3) as runners:
        running = [runners.submit(task.run) for task in tasks]
        while sum("end" in entry for entry in a.requests) < 8:
            time.sleep(0.005)
        runners.submit(mixed.run).result(10)
        # Sixteen A calls are still waiting or queued, more than the shared pool has threads.
        assert len(a.requests) == 8
        for future in running:
            future.result(30)
    assert mixed.verdicts() == ["good", "failed"]
    assert [v for task in tasks for v in task.verdicts()] == ["good"] * 16


def test_healthy_connection_serves_more_calls_than_it_runs_in_parallel(provider):
    server = provider(delay=0.02)
    tasks = [Task(server, 12) for _ in range(5)]
    with ThreadPoolExecutor(5) as runners:
        list(runners.map(lambda task: task.run(), tasks))
    assert [v for task in tasks for v in task.verdicts()] == ["good"] * 60
    assert max(entry["active"] for entry in server.requests) <= 8
    assert len(server.requests) == 60


def test_lane_bounds_and_release(monkeypatch):
    monkeypatch.setattr(judge_lanes, "MAX_OUTSTANDING", 9)
    lanes = judge_lanes.JudgeLanes()
    release = threading.Event()
    held = [lanes.submit("a", release.wait, 5) for _ in range(8)]
    queued = lanes.submit("a", lambda: "ran")
    with pytest.raises(ExecutorFailure) as full:
        lanes.submit("a", lambda: "never").result(1)
    assert full.value.code == "judge_unavailable" and "full" in json.dumps(full.value.evidence)
    assert lanes.submit("b", lambda: "other").result(1) == "other"
    assert queued.cancel()
    replacement = lanes.submit("a", lambda: "ran")
    release.set()
    assert replacement.result(5) == "ran" and all(future.result(5) for future in held)

    monkeypatch.setattr(judge_lanes, "MAX_START_WAIT_SEC", 0)
    with pytest.raises(ExecutorFailure) as late:
        lanes.submit("a", lambda: "never").result(5)
    assert "timed out" in json.dumps(late.value.evidence)
    deadline = time.monotonic() + 5
    while lanes._lanes and time.monotonic() < deadline:
        time.sleep(0.01)
    assert lanes._lanes == {}
