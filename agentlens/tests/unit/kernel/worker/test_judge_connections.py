"""Two real HTTP listeners, separate Task ledgers and the Worker's shared diagnosis pool."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Lock, Thread
from types import SimpleNamespace

from agentlens.domain.execution_policy import bounded_core_execution_policy
from agentlens.kernel.worker.runner import Runner, _RunAcc
from agentlens.service.execution_snapshot import (
    build_execution_snapshot,
    restore_execution_snapshot,
)
from tests.unit.diagnoser.test_core_execution_policy import inputs
from tests.unit.diagnoser.test_general_llm_templates import trace
from tests.unit.infra.ob.test_judge_ledger_offline import store

_METRIC = {
    "name": "task_completion",
    "verdict": "good",
    "reason": "Answered",
    "evidence": {
        "citations": [
            {"source_id": "request", "quote": "fixture request"},
            {"source_id": "final", "quote": "fixture answer"},
        ]
    },
}
_OK = json.dumps(
    {"choices": [{"message": {"content": json.dumps({"metrics": [_METRIC]})}}]}
).encode()
_RETRY_AFTER = {1: 2, 2: 1}


@contextmanager
def _provider(name, timeline):
    starts = []
    lock = Lock()
    # Hold successive recovery waves until the expected requests actually overlap.
    pair, triple = Barrier(2, timeout=5), Barrier(3, timeout=5)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            self.rfile.read(int(self.headers["Content-Length"]))
            with lock:
                starts.append(time.monotonic())
                number = len(starts)
                timeline.append((starts[-1], f"{name}{number} POST"))
            delay = _RETRY_AFTER.get(number) if name == "A" else None
            if name == "A" and number in (4, 5):
                pair.wait()
            if name == "A" and number in (6, 7, 8):
                triple.wait()
            status = 429 if delay else 200
            timeline.append((time.monotonic(), f"{name}{number} HTTP {status}"))
            self.send_response(status)
            if delay:
                self.send_header("Retry-After", str(delay))
            self.end_headers()
            self.wfile.write(b"{}" if delay else _OK)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            thread.join()


def _task(name, index, endpoint):
    diagnoser, job, dataset, connection = inputs()
    connection.uuid = diagnoser.spec["model_connection_uuid"] = name
    connection.endpoint = endpoint
    snapshot = build_execution_snapshot(
        job,
        dataset,
        [diagnoser],
        model_connections={name: connection},
        execution_policy=bounded_core_execution_policy(["t"]),
    )
    ledger, row, _ = store(snapshot)
    row.uuid = f"task-{name}-{index}"
    runner = Runner(
        task_table=None,
        job_table=None,
        dataset_table=None,
        diagnoser_table=None,
        trace_store=None,
        record_store=None,
        self_uuid="w",
        session_factory=ledger._sf,
        model_connection_table=SimpleNamespace(get_in_space=lambda *_: connection),
    )
    runner._execution_snapshot = snapshot
    restored_job, _, definitions = restore_execution_snapshot(snapshot)
    prepared = runner._prepare_executors(definitions, row)
    # Create clients before timing so TLS configuration is outside the cooldown windows.
    prepared[0]["executor"]._judge_client()

    def evaluate():
        acc = _RunAcc(execution_snapshot=snapshot)
        try:
            target = trace(request="fixture request", final="fixture answer")
            runner._evaluate_all(row, restored_job, definitions, [target], acc, prepared=prepared)
            return acc.stats["diagnosers"][diagnoser.uuid]["task_completion"]["good"]
        finally:
            runner._close_executors()

    return evaluate, row


def _entries(rows):
    return [e for row in rows for e in (row.judge_request_ledger or {}).get("entries", [])]


def test_shared_worker_throttles_one_connection_and_recovers_in_waves():
    timeline = []
    with _provider("A", timeline) as a, _provider("B", timeline) as b:
        tasks = [_task("A", i, a) for i in range(8)]
        healthy = [_task("B", i, b) for i in range(2)]
        rows = [row for _, row in tasks]
        with ThreadPoolExecutor(max_workers=8) as runners:
            futures = [runners.submit(tasks[0][0])]
            for number, (evaluate, row) in enumerate(healthy, start=1):
                deadline = time.monotonic() + 5
                while sum(e.get("http_status") == 429 for e in _entries(rows)) < number:
                    assert time.monotonic() < deadline
                    time.sleep(0.005)
                if number == 1:
                    futures.extend(runners.submit(run) for run, _ in tasks[1:])
                    # Two overload rejections prove the whole A backlog reached the real pool.
                    while sum(f.done() for f in futures) < 2:
                        assert time.monotonic() < deadline
                        time.sleep(0.005)
                assert evaluate() == 1
                timeline.append((time.monotonic(), f"B{number} complete"))
                assert len(_entries([row])) == 1
                assert len(_entries(rows)) == number
            assert sum(f.result(timeout=10) for f in futures) == 6

    events = {event: instant for instant, event in timeline}
    for instant, event in sorted(timeline):
        print(f"{instant - events['A1 POST']:.3f}s {event}")
    for number, delay in _RETRY_AFTER.items():
        limited = events[f"A{number} HTTP 429"]
        assert limited < events[f"B{number} POST"] < events[f"B{number} complete"] < limited + delay
        assert events[f"A{number + 1} POST"] >= limited + delay
    assert events["A4 POST"] >= events["A3 HTTP 200"]
    assert events["A6 POST"] >= min(events["A4 HTTP 200"], events["A5 HTTP 200"])
    assert events["A8 POST"] >= max(events["A4 HTTP 200"], events["A5 HTTP 200"])
    assert (
        sum(key.startswith("A") and key.endswith("POST") for key in events)
        == len(_entries(rows))
        == 8
    )
    assert sum(row.judge_request_ledger is None for row in rows) == 2
    assert all(len(_entries([row])) <= 3 for row in rows)
