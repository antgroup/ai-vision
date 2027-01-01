"""Two local mock upstreams: A is rate limited, B keeps serving (#671 timeline evidence)."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from agentlens.infra.llm_judge import LLMJudge
from agentlens.infra.llm_judge.coordinator import JudgeConcurrencyConfig, JudgeConnectionCoordinator

_BODY = json.dumps(
    {
        "choices": [
            {
                "message": {
                    "content": '{"metrics": [{"name": "quality", "verdict": "good", '
                    '"reason": "ok"}]}'
                }
            }
        ]
    }
).encode()


class _Upstream:
    def __init__(self, name, timeline, lock, *, rate_limited=0, delay=0.0, burst=0):
        self.name = name
        upstream = self
        self.arrivals = 0
        self.in_flight = 0
        # Hold the first burst until it has fully arrived, so it is one deterministic wave.
        barrier = threading.Barrier(burst) if burst else None

        def respond():
            with lock:
                upstream.arrivals += 1
                upstream.in_flight += 1
                arrival = upstream.arrivals
                status = 429 if arrival <= rate_limited else 200
                timeline.append((time.monotonic(), name, "arrival", upstream.in_flight, status))
            try:
                if barrier is not None and arrival <= barrier.parties:
                    barrier.wait(timeout=5)
                if status == 200:
                    time.sleep(delay)
                return httpx.Response(
                    status,
                    headers={"Retry-After": "1"} if status == 429 else {},
                    content=_BODY if status == 200 else b"{}",
                )
            finally:
                with lock:
                    upstream.in_flight -= 1
                    timeline.append((time.monotonic(), name, "done", upstream.in_flight, status))

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                response = respond()
                self.send_response(response.status_code)
                for key, value in response.headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(response.content)

            def log_message(self, *_args):
                pass

        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        except PermissionError:
            print(f"{name}: loopback bind denied, using HTTPX MockTransport")
            self.server = None
            self.url = f"http://{name}.test/v1"
            self.transport = httpx.MockTransport(lambda request: respond())
        else:
            self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
            self.transport = httpx.HTTPTransport()
            threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()


def _wait_for_cooldown(coord, generation):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        snapshot = coord.snapshot("A")
        if snapshot.generation == generation and snapshot.phase == "cooldown":
            return
        time.sleep(0.005)
    raise AssertionError(f"A did not enter cooldown generation {generation}")


@pytest.fixture(scope="module")
def scenario():
    timeline = []
    lock = threading.Lock()
    # The entire opening burst and the first recovery probe get 429.
    a = _Upstream("A", timeline, lock, rate_limited=5, delay=0.01, burst=4)
    b = _Upstream("B", timeline, lock, delay=0.02)
    coord = JudgeConnectionCoordinator(
        JudgeConcurrencyConfig(max_concurrency=4, ramp_up_successes=2, queue_max_wait_sec=5)
    )
    judges = {
        upstream.name: LLMJudge(
            upstream.url,
            "fixture",
            "M",
            max_retries=2,
            backoff_sec=0,
            transport=upstream.transport,
            coordinator=coord,
            connection_key=upstream.name,
        )
        for upstream in (a, b)
    }

    results = []
    windows = []
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(judges["A"].judge, "p") for _ in range(8)]
            for generation in (1, 2):
                _wait_for_cooldown(coord, generation)
                opened = time.monotonic()
                results.extend(judges["B"].judge("p") for _ in range(4))
                windows.append((opened, time.monotonic(), coord.snapshot("A")))
            results.extend(future.result(timeout=5) for future in futures)
    finally:
        for judge in judges.values():
            judge.close()
        a.close()
        b.close()

    return {
        "results": results,
        "timeline": timeline,
        "windows": windows,
        "snapshot": coord.snapshot("A"),
    }


def _render(scenario):
    start = scenario["timeline"][0][0]
    marks = [(opened, "B window opens") for opened, _, _ in scenario["windows"]]
    marks += [
        (closed, f"B window closes, A phase={snap.phase} limit={snap.limit}")
        for _, closed, snap in scenario["windows"]
    ]
    lines = [f"[t=+{at - start:.3f}s] {text}" for at, text in marks]
    lines += [
        f"[t=+{at - start:.3f}s] conn={name} upstream_{kind:<7} status={status} "
        f"upstream_in_flight={in_flight}"
        for at, name, kind, in_flight, status in scenario["timeline"]
    ]
    return "\n".join(sorted(lines, key=lambda line: float(line[4:].split("s]")[0]))) + "\n"


def _arrivals(scenario, name):
    return [entry for entry in scenario["timeline"] if entry[1] == name and entry[2] == "arrival"]


def test_two_mock_timeline_isolates_rate_limited_connection(scenario):
    print(_render(scenario))
    for opened, closed, snapshot in scenario["windows"]:
        assert [e for e in _arrivals(scenario, "A") if opened <= e[0] <= closed] == []
        b_arrivals = [e for e in _arrivals(scenario, "B") if opened <= e[0] <= closed]
        assert [e[4] for e in b_arrivals] == [200] * 4
        assert snapshot.phase == "cooldown"

    assert len(scenario["results"]) == 16
    assert all(result["metrics"][0]["verdict"] == "good" for result in scenario["results"])
    assert (scenario["snapshot"].in_flight, scenario["snapshot"].queued) == (0, 0)


def test_rate_limited_connection_ramps_up_gradually(scenario):
    arrivals = _arrivals(scenario, "A")
    assert [entry[4] for entry in arrivals] == [429] * 5 + [200] * 8
    # Each recovery is a single probe sent no earlier than Retry-After after the last 429.
    for previous, probe in ((arrivals[3], arrivals[4]), (arrivals[4], arrivals[5])):
        assert probe[0] - previous[0] >= 1
        assert probe[3] == 1

    probe_at = arrivals[5][0]
    done = [e[0] for e in scenario["timeline"] if e[1] == "A" and e[2] == "done" and e[4] == 200]
    for at, _name, _kind, in_flight, _status in arrivals[5:]:
        successes = sum(1 for finished in done if probe_at <= finished < at)
        assert in_flight <= min(4, 1 + successes // 2)
    assert scenario["snapshot"].phase == "steady"
    assert scenario["snapshot"].limit == 4
    assert scenario["snapshot"].generation == 2
