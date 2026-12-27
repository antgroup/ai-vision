import hashlib
import io
import json
import os
import shlex
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, contextmanager, redirect_stdout
from datetime import datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit

import requests
from mysql import connector
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

from apps.core.telemetry_import.fixtures import concurrent_benchmark as bench
from apps.core.telemetry_import.fixtures.langfuse_v3_sample import (
    DEFAULT_AGENT_UUID,
    build_langfuse_v3_sample_dataset,
)
from apps.core.telemetry_import.fixtures.langfuse_v3_server import (
    FaultRule,
    LocalLangfuseV3Server,
)

AGENT = DEFAULT_AGENT_UUID
SPACE = "benchmark-space"
SPACE_API = f"/api/v1/spaces/{SPACE}"
JOBS = SPACE_API + "/telemetry-imports"
DIAGNOSE = SPACE_API + "/diagnose"
OTLP = "/v1/traces"
API_TOKEN = "unit-api-secret"
INGEST = "unit-ingest-secret"
UI_COMMAND = """
import json
import os
import urllib.request
from pathlib import Path

env = os.environ
assert env["BENCH_ORIGIN"] and env["BENCH_WINDOW_FROM"] and env["BENCH_WINDOW_TO"]
assert Path(env["BENCH_MANIFEST_PATH"]).is_file()
url = env["TEST_JOB_ROOT"] + "/" + env["BENCH_JOB_UUID"] + "/start"
request = urllib.request.Request(url, data=b"{}", headers={"Authorization": "Bearer " + env["BENCH_AUTH_TOKEN"]})
with urllib.request.urlopen(request) as response:
    assert response.status == 200
Path(env["BENCH_UI_RESULT_JSON"]).write_text(json.dumps({
    "passed": True, "start_clicked": True, "later_batches_pending_at_render": True,
    "time_to_first_verified_render_seconds": 0.12, "password": "hook-only-secret"
}))
"""


class DatasetTests(TestCase):
    def test_frozen_last_week_manifest_and_stable_ids(self):
        before = build_langfuse_v3_sample_dataset()
        workload = bench.build_concurrent_workload_datasets(3)
        manifest = workload.manifest()
        self.assertEqual(
            manifest, bench.build_concurrent_workload_datasets(3).manifest()
        )
        self.assertEqual(before, build_langfuse_v3_sample_dataset())
        self.assertEqual(manifest["window_from"], "2026-12-15T00:00:00Z")
        self.assertEqual(manifest["window_to"], "2026-12-17T00:00:00Z")
        self.assertEqual(len(manifest["traces"]), 27)
        self.assertEqual(manifest["deliverable_trace_count"], 24)
        self.assertEqual(manifest["expected_span_count"], 42)
        self.assertEqual(manifest["known_total_tokens"], 50700)
        self.assertEqual(manifest["scores_left_behind"], 6)
        self.assertEqual(len(manifest["zero_observation_traces"]), 3)
        self.assertEqual(
            manifest["missing_usage_traces"],
            [
                "trace-missing-usage",
                "trace-missing-usage::rep-001",
                "trace-missing-usage::rep-002",
            ],
        )
        sample = manifest["high_token_error_session"]
        self.assertEqual(sample["source_session_id"], "sess-high-token-01")
        self.assertEqual(sample["expected_known_tokens"], 11500)
        self.assertEqual(sample["failing_tool_source_span_id"], "obs-high-1-tool")
        self.assertEqual(sample["failing_tool_mapped_span_id"], "dd5916d529a4d84e")
        trace = {row["source_trace_id"]: row for row in manifest["traces"]}
        self.assertIsNone(trace["trace-missing-usage"]["known_total_tokens"])
        self.assertEqual(trace["trace-high-turn-2"]["known_total_tokens"], 5300)
        self.assertEqual(trace["trace-high-turn-1"]["known_total_tokens"], 6200)
        self.assertEqual(
            trace["trace-high-turn-2"]["mapped_session_id"], sample["mapped_session_id"]
        )
        dataset = workload.dataset
        source = {row["id"]: row for row in dataset.traces}
        self.assertGreater(
            source["trace-high-turn-2"]["timestamp"],
            source["trace-high-turn-1"]["timestamp"],
        )
        self.assertEqual(
            next(row for row in dataset.observations if row["id"] == "obs-high-1-tool")[
                "level"
            ],
            "ERROR",
        )
        for row in (*dataset.observations, *dataset.scores):
            self.assertIn(row["traceId"], source)
            if "::rep-" in row["id"]:
                suffix = row["id"][-9:]
                self.assertTrue(row["traceId"].endswith(suffix))
                if row.get("parentObservationId"):
                    self.assertTrue(row["parentObservationId"].endswith(suffix))
        raw = json.dumps(
            {
                "traces": dataset.traces,
                "observations": dataset.observations,
                "scores": dataset.scores,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
        self.assertEqual(manifest["dataset_sha256"], hashlib.sha256(raw).hexdigest())
        shifted = bench.build_concurrent_workload_datasets(
            3, window_from="2026-12-01T03:00:00+03:00"
        )
        self.assertEqual(shifted.manifest()["window_from"], "2026-12-01T00:00:00Z")
        self.assertNotEqual(
            shifted.manifest()["dataset_sha256"], manifest["dataset_sha256"]
        )
        self.assertEqual(shifted.manifest()["traces"], manifest["traces"])
        self.assertEqual(
            workload.manifest(origin="http://localhost")["dataset_sha256"],
            manifest["dataset_sha256"],
        )
        with self.assertRaises(bench.ValidationFailure):
            bench.build_concurrent_workload_datasets(0)

    def test_offline_cli_writes_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "manifest.json"
            with (
                redirect_stdout(io.StringIO()),
                patch.object(bench.requests, "Session") as network,
            ):
                code = bench.main(["manifest", "--scale", "1", "--out", str(output)])
            self.assertEqual(code, 0)
            network.assert_not_called()
            self.assertEqual(json.loads(output.read_text())["scale"], 1)


class PlatformStub(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def reply(self, value, *, status=200, code=0):
        self.send_response(status)
        self.end_headers()
        if not isinstance(value, bytes):
            value = json.dumps(
                {
                    "code": code,
                    "data": value,
                    "message": f"{API_TOKEN} {INGEST} sk-lf-alpha",
                }
            ).encode()
        try:
            self.wfile.write(value)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        server = self.server
        url = urlsplit(self.path)
        path = url.path
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        auth = self.headers.get("Authorization")
        if path == OTLP:
            if not (
                auth == f"Bearer {INGEST}"
                and self.headers.get("X-AIVision-Space-Id") == SPACE
                and self.headers.get("X-AIVision-Agent-Id") == AGENT
            ):
                return self.reply({}, status=403)
            request = ExportTraceServiceRequest.FromString(raw)
            span = request.resource_spans[0].scope_spans[0].spans[0]
            attrs = {item.key: item.value.string_value for item in span.attributes}
            trace_id = span.trace_id.hex()
            session_id = attrs.get("gen_ai.conversation.id")
            if trace_id == bench.BASELINE_TRACE and session_id != attrs.get(
                "session.id"
            ):
                return self.reply({}, status=400)
            server.live[trace_id] = (span.span_id.hex(), session_id, time.monotonic())
            return self.reply(b"")
        if auth != f"Bearer {API_TOKEN}":
            return self.reply({}, status=403)
        body = json.loads(raw)
        if path == SPACE_API + "/signoz/sessions/list":
            if (
                body.get("agent_uuid") != AGENT
                or body.get("session_semantics") != "canonical-trace-v1"
                or type(body.get("from")) is not int
                or type(body.get("to")) is not int
            ):
                return self.reply({}, status=400)
            server.session_queries.append(body)
            if body["session_id"] == bench.BASELINE_SESSION:
                live = server.live.get(bench.BASELINE_TRACE)
                records = (
                    [{"session_id": live[1]}]
                    if live and not server.block_baseline
                    else []
                )
                return self.reply({"data": records})
            return self.reply(
                {
                    "data": [
                        {
                            "session_id": body["session_id"],
                            "total_tokens": 11500,
                            "session_status": "error",
                        }
                    ]
                }
            )
        if path in (JOBS, JOBS + "/test-connection"):
            # Only the fixture started by this benchmark owns the source port.
            port = server.source_port
            origin = f"http://127.0.0.1:{port}"
            if port is None or body.get("host") != origin:
                return self.reply({}, status=400)
            if path.endswith("test-connection"):
                with requests.Session() as session:
                    session.trust_env = False
                    response = session.get(
                        origin + "/api/public/projects",
                        auth=(body["public_key"], body["secret_key"]),
                        allow_redirects=False,
                        timeout=2,
                    )
                if response.status_code != 200:
                    return self.reply({}, status=502)
                return self.reply({"projects": response.json()["data"]})
            server.manifest = bench.build_concurrent_workload_datasets(1).manifest(
                origin
            )
            server.job += 1
            server.queued_at = None
            server.windows.append((body["window_from"], body["window_to"]))
            return self.reply({"uuid": f"job-{server.job}"}, status=201)
        if path.endswith("/check"):
            return self.reply({"state": "ready", "preflight_result": {"passed": True}})
        if path == f"{JOBS}/job-{server.job}/start":
            server.queued_at = time.monotonic()
            return self.reply({"state": "queued"})
        if path == DIAGNOSE + "/runs":
            server.intent = body
            if parse_qs(url.query).get("agent_uuid") != [AGENT]:
                return self.reply({}, status=400)
            return self.reply(
                {
                    "state": "accepted",
                    "task_uuid": "task-one",
                    "job_uuid": "diagnosis-job",
                },
                status=202,
            )
        return self.reply({}, status=404)

    def job_status(self):
        server = self.server
        if server.job_status_steps:
            return server.job_status_steps.pop(0)
        if server.queued_at is None:
            return {"state": "ready", "delivery_breakdown": {}}
        running = (
            server.require_restart and server.job == 1 and not server.restarted
        ) or time.monotonic() - server.queued_at < server.import_duration
        if running and server.job == 1:
            return {
                "state": "running",
                "delivery_breakdown": {"verified": 1, "pending": 7},
            }
        replay = server.job == 2
        return {
            "state": "completed_with_errors",
            "delivery_breakdown": {
                "already_present" if replay else "verified": 8,
                "trace_without_observations": 1,
            },
        }

    def detail(self, path, query):
        server = self.server
        trace_id = path.split("/")[-2]
        if query.get("agent_uuid") != [AGENT] or not {"from", "to"} <= query.keys():
            return self.reply({}, status=400)
        if trace_id in server.live:
            span_id, session_id, created = server.live[trace_id]
            if trace_id != bench.BASELINE_TRACE and (
                server.block_live or time.monotonic() - created < server.visibility_lag
            ):
                return self.reply({}, status=404)
            return self.reply(
                {
                    "traceId": trace_id,
                    "sessionId": session_id,
                    "spans": [{"span_id": span_id}],
                }
            )
        expected = {row["mapped_trace_id"]: row for row in server.manifest["traces"]}
        if trace_id not in expected:
            return self.reply({}, status=404)
        row = expected[trace_id]
        lower, upper = bench.bounds(
            server.manifest["window_from"], server.manifest["window_to"], extend_days=1
        )
        if query["from"] != [str(lower)] or query["to"] != [str(upper)]:
            return self.reply({}, status=400)
        server.details.append((server.job, trace_id))
        root_id = next(iter(row["span_ids"].values()))
        sample = server.manifest["high_token_error_session"]
        spans = [
            {
                "span_id": span_id,
                "name": "tool_error"
                if span_id == sample["failing_tool_mapped_span_id"]
                else "root",
                "status": {
                    "code": "ERROR"
                    if trace_id == sample["error_mapped_trace_id"]
                    else "UNSET"
                },
            }
            for span_id in row["span_ids"].values()
        ]
        tokens = row["known_total_tokens"]
        if server.mutate == "duplicate" and server.job == 1:
            spans.append(spans[0])
        if (
            server.mutate == "invented_zero"
            and row["source_trace_id"] == "trace-missing-usage"
        ):
            tokens = 0
        if server.mutate == "replay_growth" and server.job == 2 and tokens is not None:
            tokens += 1
        return self.reply(
            {
                "traceId": trace_id,
                "sessionId": row["mapped_session_id"],
                "spans": spans,
                "semantics": {"usage": {"total": tokens}, "rootObservationId": root_id},
            }
        )

    def do_GET(self):
        server = self.server
        url = urlsplit(self.path)
        path, query = url.path, parse_qs(url.query)
        if path == "/api/v1/ready":
            server.ready_checks += 1
            return self.reply(
                {}, status=200 if server.restarted and server.ready_checks > 1 else 503
            )
        if self.headers.get("Authorization") != f"Bearer {API_TOKEN}":
            return self.reply({}, status=403)
        if path.startswith("/api/v1/probe-test/"):
            case = path.rsplit("/", 1)[1]
            if case == "invalid-json":
                return self.reply(API_TOKEN.encode())
            if case == "api-error":
                return self.reply({}, code=INGEST)
            if case == "timeout":
                time.sleep(0.15)
            return self.reply({}, status=int(case) if case.isdecimal() else 200)
        if path == JOBS + "/readiness":
            return self.reply(
                {
                    "enabled": True,
                    "worker_mode": "embedded",
                    "worker_mode_supported": True,
                    "single_replica_supported": True,
                    "backend_replicas": 1,
                    "wake_path_writable": True,
                    "history_origin": {"valid": True, "start": "2026-12-01T00:00:00Z"},
                }
            )
        if path.startswith(SPACE_API + "/signoz/trace/"):
            return self.detail(path, query)
        job_path = f"{JOBS}/job-{server.job}"
        if path == job_path:
            return self.reply(self.job_status(), status=server.job_poll_status)
        if path == DIAGNOSE + "/runs/options":
            return self.reply(
                {
                    "diagnosers": [
                        {
                            "uuid": "rule-1",
                            "type": "builtin",
                            "builtin_key": None,
                            "executor": "tool_success",
                            "mode": "rule",
                            "selectable": True,
                        },
                    ]
                }
            )
        if path == DIAGNOSE + "/tasks/task-one":
            server.diagnosis_polls += 1
            return self.reply(
                {"status": "succeeded" if server.diagnosis_polls > 1 else "running"}
            )
        if path == DIAGNOSE + "/records":
            if query.get("task_uuid") != ["task-one"] or query.get("job_uuid") != [
                "diagnosis-job"
            ]:
                return self.reply({}, status=400)
            server.record_polls += 1
            return self.reply(
                {"items": []}
                if server.record_polls == 1
                else {"items": [{"uuid": "record-1"}]}
            )
        if path == DIAGNOSE + "/records/record-1":
            sample = server.manifest["high_token_error_session"]
            span_id = (
                "0000000000000000"
                if server.mutate == "wrong_finding"
                else sample["failing_tool_mapped_span_id"]
            )
            evidence = (
                {"findings": [{"source_span_id": span_id}]}
                if server.mutate == "located_finding"
                else {"bad_spans": [{"span_id": span_id}]}
            )
            return self.reply(
                {
                    "target_id": sample["error_mapped_trace_id"],
                    "metrics": [{"evidence": evidence}],
                }
            )
        rows = [row for row in server.manifest["traces"] if row["observation_count"]]
        replay = server.job == 2
        count = 0 if replay else 8
        if path == job_path + "/report":
            return self.reply(
                {
                    "delivery": self.job_status()["delivery_breakdown"],
                    "counts": {
                        "verified": count,
                        "already_present": 8 if replay else 0,
                    },
                    "verified_totals": {
                        "traces": count,
                        "spans": 0 if replay else 14,
                        "known_usage": {"total": None if replay else 16900},
                    },
                    "non_success_source_trace_ids": {
                        "trace_without_observations": {
                            "count": 1,
                            "truncated": False,
                            "source_trace_ids": ["trace-zero-observations"],
                        }
                    },
                    "left_behind": {"scores_left_behind": 2},
                }
            )
        if path == job_path + "/verified-traces":
            start = int(query.get("cursor", ["0"])[0])
            verified = (
                []
                if replay
                else [
                    {
                        "mapped_trace_id": row["mapped_trace_id"],
                        "mapped_session_id": row["mapped_session_id"],
                        "expected_span_count": row["observation_count"],
                    }
                    for row in rows
                ]
            )
            return self.reply(
                {
                    "items": verified[start : start + 3],
                    "next_cursor": str(start + 3),
                    "has_more": start + 3 < len(verified),
                }
            )
        if (
            path == job_path + "/imported-trace-ids"
            and self.headers.get("Accept") == "application/x-ndjson"
        ):
            return self.reply(
                b"".join(
                    json.dumps(
                        {
                            "source_trace_id": row["source_trace_id"],
                            "mapped_trace_id": row["mapped_trace_id"],
                            "outcome": "already_present" if replay else "verified",
                        }
                    ).encode()
                    + b"\n"
                    for row in rows
                )
            )
        return self.reply({}, status=404)


@contextmanager
def platform(**overrides):
    with ThreadingHTTPServer(("127.0.0.1", 0), PlatformStub) as server:

        @contextmanager
        def registered_source(datasets, **kwargs):
            with (
                LocalLangfuseV3Server(datasets, **kwargs) as source,
                patch.object(server, "source_port", source.port),
            ):
                yield source

        vars(server).update(
            {
                "source_port": None,
                "job": 0,
                "job_status_steps": [],
                "job_poll_status": 200,
                "queued_at": None,
                "live": {},
                "session_queries": [],
                "details": [],
                "windows": [],
                "manifest": bench.build_concurrent_workload_datasets(1).manifest(),
                "ready_checks": 0,
                "diagnosis_polls": 0,
                "record_polls": 0,
                "import_duration": 0.25,
                "visibility_lag": 0.02,
                "restarted": False,
                "require_restart": False,
                "mutate": None,
                "block_baseline": False,
                "block_live": False,
            }
            | overrides
        )
        worker = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}
        )
        worker.start()
        try:
            with patch.object(bench, "LocalLangfuseV3Server", registered_source):
                yield server, f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join()


def cli(command, url, directory, *additional):
    args = [
        command,
        "--base-url",
        url,
        "--space-uuid",
        SPACE,
        "--agent-uuid",
        AGENT,
        "--auth-token",
        API_TOKEN,
        "--out-dir",
        str(directory),
        "--job-poll-seconds",
        "0.02",
        "--timeout-seconds",
        "5",
        "--request-timeout-seconds",
        "0.3",
    ]
    if command in ("run", "restart-replay"):
        args += ["--scale", "1"]
    if command == "run":
        args += [
            "--warmup-seconds",
            "0.10",
            "--before-seconds",
            "0.13",
            "--after-seconds",
            "0.13",
            "--control-during-seconds",
            "0.25",
            "--drain-seconds",
            "0.16",
            "--settle-seconds",
            "0",
            "--live-rps",
            "25",
            "--probe-rps",
            "25",
            "--visibility-poll-seconds",
            "0.012",
            "--otlp-url",
            url + OTLP,
            "--ingest-token",
            INGEST,
        ]
    output = io.StringIO()
    with redirect_stdout(output):
        code = bench.main(args + list(additional))
    return code, json.loads(output.getvalue())


class BenchmarkTests(TestCase):
    def test_platform_only_contacts_its_registered_source(self):
        dataset = bench.build_concurrent_workload_datasets(1).dataset
        with (
            platform() as (server, url),
            LocalLangfuseV3Server([dataset]) as other,
            requests.Session() as client,
        ):
            client.trust_env = False
            client.headers["Authorization"] = f"Bearer {API_TOKEN}"

            def submit(host, path=JOBS + "/test-connection"):
                return client.post(
                    url + path, json=bench.BenchmarkApi.source(host, dataset), timeout=2
                )

            with bench.LocalLangfuseV3Server([dataset]) as active:
                for path in (JOBS, JOBS + "/test-connection"):
                    for host in (other.base_url, active.base_url + "/extra", None):
                        with self.subTest(path=path, host=host):
                            self.assertEqual(submit(host, path).status_code, 400)
                self.assertEqual(server.job, 0)
                self.assertEqual(active.request_log, [])
                self.assertEqual(submit(active.base_url).status_code, 200)
                active.faults.append(
                    FaultRule("/api/public/projects", 302, {"Location": other.base_url})
                )
                self.assertEqual(submit(active.base_url).status_code, 502)
                self.assertEqual(len(active.request_log), 2)
                origin = active.base_url
            self.assertEqual(submit(origin).status_code, 400)
            self.assertEqual(other.request_log, [])

    def test_concurrent_single_clock_and_measured_live_input(self):
        with platform() as (server, url), tempfile.TemporaryDirectory() as directory:
            code, report = cli("run", url, directory)
        self.assertEqual(code, 0, report.get("error"))
        self.assertFalse(report["storage"]["minor_freeze_requested"])
        self.assertFalse(report["storage"]["minor_freeze_applied"])
        self.assertTrue(report["job"]["pending_at_first_verified"])
        self.assertEqual(
            set(report["phases"]), {"warmup", "before", "during", "after", "drain"}
        )
        self.assertEqual(
            len({row["trace_id"] for row in report["live_samples"]}),
            len(report["live_samples"]),
        )
        self.assertGreater(len(server.session_queries), 4)
        self.assertGreater(
            report["phases"]["warmup"]["live_visibility"]["sample_count"], 0
        )
        for phase in ("warmup", *bench.MEASURED, "drain"):
            window = report["phases"][phase]
            self.assertGreaterEqual(window["ended_mono"], window["started_mono"])
            self.assertLessEqual(
                datetime.fromisoformat(window["started_at"]),
                datetime.fromisoformat(window["ended_at"]),
            )
            rows = [row for row in report["live_samples"] if row["phase"] == phase]
            for row in rows:
                self.assertLessEqual(window["started_mono"], row["sent_mono"])
                self.assertLess(row["sent_mono"], window["ended_mono"])
                self.assertEqual(
                    row["first_queryable_ms"],
                    round((row["observed_mono"] - row["sent_mono"]) * 1000, 3),
                )
                self.assertLessEqual(row["sent_mono"], report["final_send_mono"])
            self.assertEqual(window["live_visibility"]["accepted"], len(rows))
        self.assertFalse(report["live"]["missing_live_ids"])
        self.assertGreater(report["live"]["poll_errors"], 0)
        self.assertEqual(report["live"]["poll_timeouts"], 0)
        self.assertEqual(
            report["live"]["poll_error_categories"],
            {"http_404": report["live"]["poll_errors"]},
        )
        self.assertEqual(
            sum(
                phase["visibility_poll_attempts"]["error_categories"].get("http_404", 0)
                for phase in report["phases"].values()
            ),
            report["live"]["poll_errors"],
        )

    def test_live_only_drain_retains_missing_ids_and_checks_baseline(self):
        with (
            platform(block_live=True) as (server, url),
            tempfile.TemporaryDirectory() as directory,
        ):
            code, report = cli("run", url, directory, "--mode", "live-only-control")
            self.assertEqual(server.job, 0)
        self.assertEqual(code, 1)
        self.assertEqual(report["drain_seconds"], 0.16)
        self.assertEqual(
            report["live"]["accepted"], len(report["live"]["missing_live_ids"])
        )
        self.assertTrue(
            report["phases"]["before"]["live_visibility"]["missing_live_ids"]
        )
        with (
            platform(block_baseline=True, import_duration=0) as (_, url),
            tempfile.TemporaryDirectory() as directory,
        ):
            code, report = cli(
                "run",
                url,
                directory,
                "--mode",
                "live-only-control",
                "--baseline-timeout-seconds",
                "0.08",
            )
        self.assertEqual(code, 1)
        self.assertIn("Baseline", report["error"])
        self.assertNotIn("phases", report)

    def test_hook_starts_ready_job_and_captures_allowlisted_result(self):
        with platform() as (server, url), tempfile.TemporaryDirectory() as directory:
            with patch.dict(
                os.environ, {"BENCH_AUTH_TOKEN": API_TOKEN, "TEST_JOB_ROOT": url + JOBS}
            ):
                code, report = cli(
                    "run",
                    url,
                    directory,
                    "--on-job-ready-cmd",
                    shlex.join([sys.executable, "-c", UI_COMMAND]),
                    "--ui-result-json",
                    str(Path(directory) / "ui-acceptance.json"),
                )
            self.assertIsNotNone(server.queued_at)
        self.assertEqual(code, 0, report.get("error"))
        self.assertEqual(report["ui"]["exit_code"], 0)
        self.assertNotIn("hook-only-secret", json.dumps(report))
        self.assertEqual(
            report["ui"]["result"]["time_to_first_verified_render_seconds"], 0.12
        )

    def test_job_poll_failure_terminates_hook_without_releasing_post_checks(self):
        def check_hook(ignores_terminate):
            with (
                platform(job_poll_status=503) as (_, url),
                tempfile.TemporaryDirectory() as directory,
            ):
                result_path = Path(directory) / "ui-acceptance.json"
                hook = Mock(returncode=None)
                hook.poll.return_value = None
                launch = None

                def popen(_argv, *, env, **_kwargs):
                    nonlocal launch
                    launch = Path(env["BENCH_POST_CHECKS_READY_PATH"])
                    result_path.write_text(
                        json.dumps({"stage": "job_completion", "passed": False})
                    )
                    return hook

                def wait(timeout=None):
                    self.assertFalse(launch.exists())
                    if ignores_terminate and timeout == 5:
                        raise bench.subprocess.TimeoutExpired("ui", timeout)
                    hook.returncode = -9 if ignores_terminate else -15

                hook.wait.side_effect = wait
                with patch.object(bench.subprocess, "Popen", side_effect=popen):
                    code, report = cli(
                        "run",
                        url,
                        directory,
                        "--timeout-seconds",
                        "1800",
                        "--on-job-ready-cmd",
                        "ui-hook",
                        "--ui-result-json",
                        str(result_path),
                    )
                self.assertEqual(code, 1)
                self.assertEqual(report["error"], "Unexpected API HTTP status 503")
                self.assertEqual(report["ui"]["result"]["stage"], "job_completion")
                self.assertEqual(report["ui"]["exit_code"], hook.returncode)
                expected = [call.poll(), call.terminate(), call.wait(timeout=5)]
                if ignores_terminate:
                    expected += [call.kill(), call.wait()]
                self.assertEqual(hook.mock_calls, expected)

        for ignores_terminate in (False, True):
            with self.subTest(ignores_terminate=ignores_terminate):
                check_hook(ignores_terminate)

    def test_read_ui_preserves_only_string_stages(self):
        path = Mock(spec=Path)
        for stage in ("first_verified_render", None, {"password": API_TOKEN}, 123):
            with self.subTest(stage=stage):
                path.read_text.return_value = json.dumps(
                    {"stage": stage, "password": API_TOKEN}
                )
                result = bench.read_ui(path)
                self.assertEqual(
                    result["stage"], stage if isinstance(stage, str) else None
                )
                self.assertNotIn("password", result)
                self.assertNotIn(API_TOKEN, json.dumps(result))

    def test_probe_categories_from_loopback_and_local_failures(self):
        with platform() as (_, url), ExitStack() as stack:
            config = SimpleNamespace(
                base_url=url,
                space_uuid=SPACE,
                auth_token=API_TOKEN,
                request_timeout_seconds=0.3,
            )
            api = bench.new_api(stack, config)
            load = bench.LiveMeasurement(None, None, (), config)
            load.clock.change("during")
            for case, expected in (
                ("ok", "ok"),
                ("401", "http_401"),
                ("403", "http_403"),
                ("429", "http_429"),
                ("500", "http_500"),
                ("invalid-json", "invalid_json"),
                ("api-error", "api_error"),
            ):
                with self.subTest(case=case):
                    load.probe(
                        "session_filter",
                        lambda case=case: api.request(f"/probe-test/{case}"),
                    )
                    self.assertEqual(
                        load.samples["session_filter"][-1]["outcome"], expected
                    )
            with patch.object(api, "timeout", 0.03):
                load.probe("session_filter", lambda: api.request("/probe-test/timeout"))
            api.session.cookies.set("aivision_refresh", API_TOKEN)
            load.probe("session_filter", lambda: api.request("/probe-test/401"))
            for error_type in (
                requests.ConnectionError,
                bench.ValidationFailure,
                RuntimeError,
            ):
                load.probe(
                    "session_filter",
                    lambda error_type=error_type: self.raise_transport(error_type),
                )

        metrics = bench.probe_metrics(load.samples["session_filter"])
        expected_categories = dict.fromkeys(
            (
                "api_error",
                "connection_error",
                "http_401",
                "http_403",
                "http_429",
                "http_500",
                "invalid_json",
                "session_refresh_failed",
                "unexpected_error",
                "validation_error",
            ),
            1,
        )
        self.assertEqual(metrics["sample_count"], 1)
        self.assertEqual(metrics["timeouts"], 1)
        self.assertEqual(metrics["errors"], len(expected_categories))
        self.assertEqual(metrics["error_categories"], expected_categories)
        self.assertEqual(list(metrics["error_categories"]), list(expected_categories))
        self.assertNotIn(API_TOKEN, json.dumps(load.samples))
        self.assertNotIn(INGEST, json.dumps(load.samples))

    def test_drain_joins_in_flight_final_send_and_times_only_accepted_input(self):
        def check_drain(error, category):
            with (
                platform(visibility_lag=0) as (_, url),
                ExitStack() as stack,
            ):
                config = SimpleNamespace(
                    base_url=url,
                    space_uuid=SPACE,
                    auth_token=API_TOKEN,
                    agent_uuid=AGENT,
                    agent_product=None,
                    request_timeout_seconds=0.3,
                    drain_seconds=2,
                    visibility_poll_seconds=0.01,
                )
                producer = bench.OtlpInput(
                    url + OTLP, INGEST, space_uuid=SPACE, agent_uuid=AGENT, timeout=0.3
                )
                load = bench.LiveMeasurement(
                    producer, bench.new_api(stack, config), (), config
                )
                load.clock.change("before")
                load.send()
                load.clock.change("after")
                in_flight, release = threading.Event(), threading.Event()
                send = producer.send_request

                def delayed_send(request):
                    in_flight.set()
                    if not release.wait(2):
                        raise RuntimeError("test did not release the in-flight send")
                    if error:
                        self.raise_transport(error)
                    send(request)

                def observe():
                    if load.sends_closed.wait(2):
                        load.poll()

                with patch.object(producer, "send_request", side_effect=delayed_send):
                    load.sender = threading.Thread(target=load.send)
                    load.observer = threading.Thread(target=observe)
                    load.sender.start()
                    load.observer.start()
                    join_sender = load.sender.join

                    def join():
                        self.assertIsNone(load.drain_deadline)
                        self.assertFalse(load.sends_closed.is_set())
                        release.set()
                        join_sender(2)
                        self.assertFalse(load.sender.is_alive())

                    try:
                        self.assertTrue(in_flight.wait(2))
                        with patch.object(load.sender, "join", side_effect=join):
                            report = load.drain()
                    finally:
                        release.set()
                        load.sends_closed.set()
                        join_sender(2)
                        load.observer.join(2)

                first, final = report["live_samples"]
                self.assertEqual(final["send_outcome"], category)
                self.assertLess(
                    final["sent_mono"], report["phases"]["drain"]["started_mono"]
                )
                last = final if error is None else first
                self.assertEqual(report["final_send_mono"], last["sent_mono"])
                self.assertEqual(
                    load.drain_deadline, last["sent_mono"] + config.drain_seconds
                )
                observed = max(
                    row["observed_mono"]
                    for row in (first, final)
                    if row["observed_mono"] is not None
                )
                self.assertGreater(observed, final["sent_mono"])
                self.assertEqual(
                    report["drain_seconds"], round(observed - last["sent_mono"], 3)
                )
                self.assertEqual(report["live"]["missing_live_ids"], [])
                self.assertEqual(
                    report["live"]["send_error_categories"],
                    {"connection_error": 1}
                    if error is requests.ConnectionError
                    else {},
                )
                self.assertEqual(
                    report["live"]["send_timeouts"], int(error is requests.Timeout)
                )

        for error, category in (
            (None, "ok"),
            (requests.ConnectionError, "connection_error"),
            (requests.Timeout, "timeout"),
        ):
            with self.subTest(category=category):
                check_drain(error, category)

    def test_nearest_rank_deltas_and_error_timeout_counters(self):
        timing = {
            name: {
                "started_at": "s",
                "ended_at": "e",
                "started_mono": i,
                "ended_mono": i + 1,
            }
            for i, name in enumerate(("warmup", *bench.MEASURED, "drain"))
        }
        names_and_values = {
            "warmup": [999],
            "before": list(range(1, 21)),
            "during": [22],
            "after": [10],
        }
        rows = [
            {
                "phase": phase,
                "trace_id": f"{phase}-{value}",
                "send_outcome": "ok",
                "first_queryable_ms": value,
                "poll_errors": 0,
                "poll_timeouts": 0,
                "poll_error_categories": {},
            }
            for phase, values in names_and_values.items()
            for value in values
        ]
        for outcome in ("timeout", "connection_error", "ok"):
            rows.append(
                {
                    "phase": "during",
                    "trace_id": outcome,
                    "send_outcome": outcome,
                    "first_queryable_ms": None,
                    "poll_errors": 2,
                    "poll_timeouts": 1,
                    "poll_error_categories": {"http_404": 2},
                }
            )
        probes = [
            {"phase": "before", "outcome": "ok", "latency_ms": 1},
            {"phase": "during", "outcome": "timeout", "latency_ms": 50},
            {"phase": "during", "outcome": "http_403", "latency_ms": 35},
            {"phase": "during", "outcome": "ok", "latency_ms": 7},
        ]
        report = bench.phase_metrics(
            timing, rows, {"session_filter": probes, "trace_detail": []}, {}
        )
        before = report["before"]["live_visibility"]
        self.assertEqual((before["p50"], before["p95"], before["max"]), (10, 19, 20))
        self.assertEqual(report["warmup"]["live_visibility"]["p95"], 999)
        self.assertEqual(
            report["after"]["live_visibility"]["delta_p95_ms_from_before"], -9
        )
        during = report["during"]["live_visibility"]
        self.assertEqual(during["delta_p95_ms_from_before"], 3)
        self.assertEqual((during["send_errors"], during["send_timeouts"]), (1, 1))
        self.assertEqual(during["send_error_categories"], {"connection_error": 1})
        self.assertEqual((during["poll_errors"], during["poll_timeouts"]), (6, 3))
        self.assertEqual(during["poll_error_categories"], {"http_404": 6})
        self.assertEqual(during["missing_live_ids"], ["ok"])
        probe = report["during"]["session_filter"]
        self.assertEqual(
            (probe["errors"], probe["timeouts"], probe["delta_p95_ms_from_before"]),
            (1, 1, 6),
        )
        self.assertEqual(probe["error_categories"], {"http_403": 1})
        for phase in ("during", "after"):
            no_baseline = bench.phase_metrics(
                {phase: timing[phase]},
                rows,
                {"session_filter": probes, "trace_detail": []},
                {},
            )
            for metric in ("live_visibility", *bench.PROBES):
                self.assertIsNone(
                    no_baseline[phase][metric]["delta_p95_ms_from_before"]
                )

    @staticmethod
    def raise_transport(error_type):
        raise error_type(INGEST)

    def test_restart_and_replay_reconcile_every_native_trace(self):
        with (
            platform(require_restart=True) as (server, url),
            tempfile.TemporaryDirectory() as directory,
        ):

            def restart(command, **kwargs):
                self.assertEqual(command, ["docker", "restart", "unit worker"])
                self.assertIs(kwargs["shell"], False)
                self.assertEqual(server.job, 1)
                server.restarted = True
                return SimpleNamespace(returncode=0)

            with patch.object(bench.subprocess, "run", side_effect=restart) as command:
                code, report = cli(
                    "restart-replay",
                    url,
                    directory,
                    "--restart-cmd",
                    'docker restart "unit worker"',
                )
            command.assert_called_once()
            self.assertGreater(server.ready_checks, 1)
            self.assertEqual(server.windows[0], server.windows[1])
            self.assertEqual(sum(job == 1 for job, _ in server.details), 8)
            self.assertEqual(sum(job == 2 for job, _ in server.details), 8)
        self.assertEqual(code, 0, report.get("error"))
        self.assertEqual(
            report["interrupted_import"]["interrupted_at"]["state"], "running"
        )
        self.assertEqual(report["replay"]["delivery_breakdown"]["already_present"], 8)
        self.assertEqual(report["replay"]["verified_spans"], 0)

    def test_job_poll_uses_active_delivery_and_job_finish_timestamp(self):
        finished_at = "2026-12-23T00:00:00Z"
        steps = [
            {"state": "running", "delivery_breakdown": {"dispatching": 1}},
            {"state": "running", "delivery_breakdown": {"accepted_unverified": 1}},
            {
                "state": "completed_with_errors",
                "delivery_breakdown": {"verified": 8},
                "finished_at": finished_at,
                "stages": [{"started_at": "unused"}],
            },
        ]
        with platform(job_status_steps=steps) as (server, url), ExitStack() as stack:
            config = SimpleNamespace(
                base_url=url,
                space_uuid=SPACE,
                auth_token=API_TOKEN,
                request_timeout_seconds=0.3,
                timeout_seconds=2,
                job_poll_seconds=0.01,
                interrupt_after_verified=1,
            )
            api = bench.new_api(stack, config)
            job = api.jobs + "/job-0"
            record = {}
            status, _ = bench.wait_for_job(
                api,
                job,
                config,
                time.monotonic(),
                record,
                server.manifest,
                interrupt=True,
            )
            self.assertEqual(status["delivery_breakdown"], {"accepted_unverified": 1})
            status, _ = bench.wait_for_job(
                api, job, config, time.monotonic(), record, server.manifest
            )
            self.assertEqual(status["state"], "completed_with_errors")
            self.assertEqual(record["finished_at"], finished_at)
            self.assertNotIn("first_stage_started_at", record)
            self.assertNotIn("worker_duration_seconds", record)

    def test_reconciliation_rejects_duplicates_invented_usage_and_replay_growth(self):
        for mutation, failure, section in (
            ("duplicate", "span IDs", "interrupted_import"),
            ("invented_zero", "token total", "interrupted_import"),
            ("replay_growth", "token total", "replay"),
        ):
            with (
                self.subTest(mutation=mutation),
                platform(mutate=mutation, require_restart=True, restarted=True) as (
                    _,
                    url,
                ),
                tempfile.TemporaryDirectory() as directory,
            ):
                with patch.object(
                    bench.subprocess, "run", return_value=SimpleNamespace(returncode=0)
                ):
                    code, report = cli(
                        "restart-replay", url, directory, "--restart-cmd", "restart"
                    )
                self.assertEqual(code, 1)
                self.assertEqual(report["error"], "Manifest reconciliation failed")
                self.assertTrue(
                    any(
                        failure in item
                        for item in report[section]["reconciliation_diffs"]
                    )
                )

    def test_native_session_diagnosis_finding_and_compare(self):
        for mutation, expected in (
            (None, 0),
            ("located_finding", 0),
            ("wrong_finding", 1),
        ):
            with (
                self.subTest(mutation=mutation),
                platform(mutate=mutation) as (server, url),
                tempfile.TemporaryDirectory() as directory,
            ):
                manifest = Path(directory) / "manifest.json"
                manifest.write_text(json.dumps(server.manifest))
                code, report = cli(
                    "verify-diagnosis", url, directory, "--manifest-json", str(manifest)
                )
                session = server.session_queries[0]
                self.assertEqual(
                    (session["min_total_tokens"], session["session_status"]),
                    (10000, "error"),
                )
                self.assertEqual(
                    server.intent["trace_ids"],
                    [
                        server.manifest["high_token_error_session"][
                            "error_mapped_trace_id"
                        ]
                    ],
                )
                self.assertEqual(server.intent["diagnoser_uuid"], "rule-1")
                self.assertEqual(
                    [
                        (row["status"], row["known_tokens"])
                        for row in report["trace_compare"]
                    ],
                    [("error", 6200), ("ok", 5300)],
                )
                self.assertEqual(code, expected)
                self.assertEqual(server.record_polls, 2)
                if expected == 0:
                    self.assertEqual(
                        report["diagnosis"]["failing_span_id"], "dd5916d529a4d84e"
                    )
                else:
                    self.assertIn("expected failing Span ID", report["error"])


class ReportTests(TestCase):
    def test_run_minor_freeze_settles_both_snapshots_and_tolerates_rejection(self):
        settle_seconds = 0.04321
        real_sleep = time.sleep

        def check_freeze(mode, error):
            with platform() as (_, url), tempfile.TemporaryDirectory() as directory:
                events = []

                @contextmanager
                def connection(config, *, autocommit):
                    self.assertIs(autocommit, True)
                    self.assertEqual(config.storage_mode, mode)

                    def execute(sql):
                        events.append(sql)
                        if error and events.count(sql) == 2:
                            raise error

                    yield execute

                def sleep(seconds):
                    if seconds == settle_seconds:
                        events.append("settle")
                    real_sleep(seconds)

                def snapshot(_config):
                    events.append("snapshot")
                    return {"on_disk": {"bytes": 10 * events.count("snapshot")}}

                with (
                    patch.object(bench, "sql_query", connection),
                    patch.object(bench, "storage_snapshot", snapshot),
                    patch.object(bench.time, "sleep", sleep),
                ):
                    code, report = cli(
                        "run",
                        url,
                        directory,
                        "--mode",
                        "live-only-control",
                        "--storage-mode",
                        mode,
                        "--minor-freeze",
                        "--settle-seconds",
                        str(settle_seconds),
                    )

                self.assertEqual(code, 0, report.get("error"))
                self.assertEqual(
                    events, ["ALTER SYSTEM MINOR FREEZE", "settle", "snapshot"] * 2
                )
                storage = json.loads((Path(directory) / "control.json").read_text())[
                    "storage"
                ]
                self.assertTrue(storage["minor_freeze_requested"])
                self.assertIs(storage["minor_freeze_applied"], error is None)
                self.assertEqual(
                    storage["minor_freeze_by_snapshot"],
                    {"before": True, "after": error is None},
                )
                self.assertEqual(storage["on_disk"]["raw_delta_bytes"], 10)
                self.assertEqual(
                    set(bench.compare_storage(report, report)), {"on_disk"}
                )

        with self.subTest(mode="sql"):
            check_freeze("sql", None)
        with self.subTest(mode="docker-seekdb"):
            check_freeze(
                "docker-seekdb",
                bench.ValidationFailure("database rejected the statement"),
            )

    def test_docker_seekdb_uses_pymysql_and_passes_options_and_sql_on_stdin(self):
        password = 'test-password"\nwith spaces'
        sql = "SELECT example"
        freeze = "ALTER SYSTEM MINOR FREEZE"
        queries = []
        connections = []
        rows = (
            (
                "signoz",
                "table\twith\nwhitespace",
                Decimal("12345678901234567890"),
                None,
            ),
        )

        @contextmanager
        def cursor():
            cursor = SimpleNamespace(fetchall=lambda: rows, description=None)

            def execute(statement):
                queries.append(statement)
                if statement == sql:
                    cursor.description = ("result",)

            cursor.execute = execute
            yield cursor

        @contextmanager
        def connect(**options):
            connections.append(options)
            yield SimpleNamespace(cursor=cursor)

        def docker_exec(argv, *, input, encoding, capture_output, timeout, shell):
            self.assertEqual(
                argv[:6],
                ["docker", "exec", "-i", "seekdb", "/usr/local/bin/python3", "-c"],
            )
            self.assertNotIn(password, " ".join(argv))
            request = json.loads(input)
            self.assertNotIn(request["sql"], " ".join(argv))
            self.assertEqual(encoding, "utf-8")
            self.assertTrue(capture_output)
            self.assertEqual(timeout, 30)
            self.assertIs(shell, False)
            self.assertEqual(
                request["options"],
                {
                    "unix_socket": "/run/aivision/seekdb.sock",
                    "user": "storage-reader",
                    "password": password,
                }
                | ({"autocommit": True} if request["sql"] == freeze else {}),
            )
            stdout = io.StringIO()
            with (
                patch.dict(sys.modules, {"pymysql": SimpleNamespace(connect=connect)}),
                patch.object(sys, "stdin", io.StringIO(input)),
                redirect_stdout(stdout),
            ):
                exec(argv[6], {})
            return SimpleNamespace(returncode=0, stdout=stdout.getvalue())

        config = SimpleNamespace(
            storage_mode="docker-seekdb", data_dir_container="seekdb"
        )
        with (
            patch.dict(
                os.environ,
                {
                    "DB_HOST": "/run/aivision/seekdb.sock",
                    "DB_USER": "storage-reader",
                    "DB_PASSWORD": password,
                },
                clear=True,
            ),
            patch.object(bench.subprocess, "run", side_effect=docker_exec),
            bench.sql_query(config) as query,
        ):
            result = query(sql)
            with bench.sql_query(config, autocommit=True) as query:
                self.assertEqual(query(freeze), [])

        self.assertEqual(queries, [sql, freeze])
        self.assertEqual(
            connections,
            [
                {
                    "unix_socket": "/run/aivision/seekdb.sock",
                    "user": "storage-reader",
                    "password": password,
                    "connect_timeout": 10,
                },
                {
                    "unix_socket": "/run/aivision/seekdb.sock",
                    "user": "storage-reader",
                    "password": password,
                    "connect_timeout": 10,
                    "autocommit": True,
                },
            ],
        )
        self.assertEqual(
            result,
            [["signoz", "table\twith\nwhitespace", "12345678901234567890", None]],
        )

    def test_docker_seekdb_allows_explicit_mysql_client(self):
        password = '密碼\\"\n\r\t'
        config = SimpleNamespace(
            storage_mode="docker-seekdb", data_dir_container="seekdb"
        )
        with (
            patch.dict(
                os.environ,
                {"BENCH_DOCKER_SQL_CLIENT": "mysql", "DB_PASSWORD": password},
                clear=True,
            ),
            patch.object(
                bench.subprocess,
                "run",
                return_value=SimpleNamespace(
                    returncode=0, stdout="signoz\ttraces\t10\t2\n"
                ),
            ) as run,
            bench.sql_query(config) as query,
        ):
            self.assertEqual(query("SELECT tables"), [["signoz", "traces", "10", "2"]])
        argv = run.call_args.args[0]
        self.assertEqual(
            argv[:6],
            ["docker", "exec", "-i", "seekdb", "mysql", "--defaults-file=/dev/stdin"],
        )
        self.assertNotIn("密碼", " ".join(argv))
        self.assertEqual(run.call_args.kwargs["encoding"], "utf-8")
        self.assertIn(
            r'password="密碼\\\"\n\r\t"' + "\n", run.call_args.kwargs["input"]
        )

    def test_docker_seekdb_errors_omit_container_output(self):
        config = SimpleNamespace(
            storage_mode="docker-seekdb", data_dir_container="seekdb"
        )
        for code, stdout, error in (
            (1, "password=container-secret", "^Container SQL query failed$"),
            (
                0,
                "password=container-secret",
                "^Container SQL query returned invalid JSON$",
            ),
            (
                0,
                '{"password":"container-secret"}',
                "^Container SQL query returned invalid rows$",
            ),
        ):
            with (
                self.subTest(code=code, error=error),
                patch.dict(os.environ, {}, clear=True),
                patch.object(
                    bench.subprocess,
                    "run",
                    return_value=SimpleNamespace(
                        returncode=code,
                        stdout=stdout,
                        stderr="password=container-secret",
                    ),
                ),
                bench.sql_query(config) as query,
                self.assertRaisesRegex(bench.ValidationFailure, error),
            ):
                query("SELECT tables")

    def test_storage_uses_information_schema_and_falls_back_to_available_view(self):
        @contextmanager
        def query(_config):
            def sql(statement):
                if statement == bench.TABLE_SQL:
                    return [
                        ("signoz", "traces", 100, 30),
                        ("signoz", "derived", 30, 5),
                        ("aivision", "jobs", 10, 5),
                        ("agentlens", "reports", 5, 1),
                    ]
                if statement in (bench.TABLE_SPACE_SQL, bench.TABLET_SQL[0][1]):
                    raise connector.Error("password=database-secret")
                return [("signoz", "traces", 105, 150)]

            yield sql

        config = SimpleNamespace(storage_mode="sql", data_dir_paths=None)
        with patch.object(bench, "sql_query", query):
            snapshot = bench.storage_snapshot(config)
        self.assertEqual(snapshot["sql_table_index_derived"]["bytes"], 186)
        self.assertEqual(
            snapshot["sql_table_index_derived"]["tables"]["signoz.derived"][
                "index_bytes"
            ],
            5,
        )
        self.assertEqual(snapshot["sql_tablet_replicas"]["bytes"], 150)
        self.assertIn(
            "agentlens.reports",
            snapshot["sql_tablet_replicas"]["tables_without_tablet_rows"],
        )
        self.assertTrue(set(bench.TABLE_SPACE_METHODS).isdisjoint(snapshot))

    def test_seekdb_table_space_usage_breakdown_and_matched_subtraction(self):
        before = [
            ("aivision", "aivision_api_key", 10, 100),
            ("aivision", "aivision_auth_refresh_token", 20, 200),
            ("signoz", "derived_sessions", 50, 500),
            ("agentlens", "diagnosis_record", 5, 50),
        ]
        concurrent_after = [
            ("aivision", "aivision_api_key", 12, 100),
            ("aivision", "aivision_auth_refresh_token", 22, 300),
            ("signoz", "derived_sessions", 80, 800),
            ("agentlens", "diagnosis_record", 5, 50),
            ("signoz", "__idx_trace", 7, 70),
        ]
        control_after = [
            ("aivision", "aivision_api_key", 11, 100),
            ("aivision", "aivision_auth_refresh_token", 21, 250),
            ("signoz", "derived_sessions", 55, 550),
            ("agentlens", "diagnosis_record", 5, 50),
        ]
        samples = iter((before, concurrent_after, control_after))

        @contextmanager
        def query(_config):
            storage_rows = next(samples)

            def sql(statement):
                if statement == bench.TABLE_SQL:
                    return [
                        (schema, table, 0, 0) for schema, table, _, _ in storage_rows
                    ]
                if statement == bench.TABLE_SPACE_SQL:
                    return [
                        (schema, table, str(occupied), str(required))
                        for schema, table, occupied, required in storage_rows
                    ]
                raise bench.ValidationFailure("Optional view is unavailable")

            yield sql

        config = SimpleNamespace(
            storage_mode="docker-seekdb",
            data_dir_paths=None,
            password="test-storage-secret",
        )
        with patch.object(bench, "sql_query", query):
            baseline, imported, live_only = (
                bench.storage_snapshot(config) for _ in range(3)
            )

        occupy, required = bench.TABLE_SPACE_METHODS
        api_key_table = "aivision.aivision_api_key"
        refresh_token_table = "aivision.aivision_auth_refresh_token"
        self.assertEqual(baseline["sql_table_index_derived"]["bytes"], 0)
        self.assertEqual(imported[occupy]["bytes"], 126)
        self.assertEqual(imported[required]["bytes"], 1320)
        self.assertEqual(
            imported[required]["view"], "oceanbase.DBA_OB_TABLE_SPACE_USAGE"
        )

        shared = {
            "passed": True,
            "phases": {"during": {"duration_seconds": 1}},
            "live": {"missing_live_ids": []},
        }
        concurrent = {
            **shared,
            "mode": "concurrent",
            "storage": bench.storage_delta(baseline, imported),
            "environment": {"auth_token": "unknown-token", "note": config.password},
        }
        control = {
            **shared,
            "mode": "live-only-control",
            "storage": bench.storage_delta(baseline, live_only),
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            concurrent_json = path / "concurrent.json"
            control_json = path / "control.json"
            bench.write_json(concurrent_json, concurrent, config)
            bench.write_json(control_json, control, config)
            serialized = json.loads(concurrent_json.read_text())
            self.assertEqual(
                serialized["environment"],
                {"auth_token": bench.REDACTED, "note": bench.REDACTED},
            )
            self.assertEqual(
                serialized["storage"][occupy]["after"]["tables"],
                {
                    api_key_table: 12,
                    refresh_token_table: 22,
                    "signoz.derived_sessions": 80,
                    "agentlens.diagnosis_record": 5,
                    "signoz.__idx_trace": 7,
                },
            )
            self.assertEqual(
                serialized["storage"][required]["after"]["tables"][refresh_token_table],
                300,
            )
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    bench.main(
                        [
                            "summarize",
                            "--out-dir",
                            directory,
                            "--concurrent-json",
                            str(concurrent_json),
                            "--control-json",
                            str(control_json),
                        ]
                    ),
                    0,
                )
            summary = json.loads((path / "summary.json").read_text())

        def comparison(concurrent, control, incremental):
            return {
                "concurrent_raw_delta_bytes": concurrent,
                "control_raw_delta_bytes": control,
                "incremental_historical_bytes": incremental,
            }

        expected = {occupy: comparison(41, 7, 34), required: comparison(470, 100, 370)}
        for method, totals in expected.items():
            with self.subTest(method=method):
                measurement = summary["storage"][method]
                self.assertEqual({key: measurement[key] for key in totals}, totals)
        self.assertEqual(
            summary["storage"][occupy]["tables"][api_key_table], comparison(2, 1, 1)
        )
        self.assertEqual(
            summary["storage"][occupy]["tables"]["signoz.__idx_trace"],
            comparison(7, 0, 7),
        )
        self.assertEqual(
            summary["storage"][required]["tables"][refresh_token_table],
            comparison(100, 50, 50),
        )
        self.assertEqual(
            summary["storage"][required]["tables"]["signoz.derived_sessions"],
            comparison(300, 50, 250),
        )
        self.assertEqual(
            bench.redact({"environment": {"tables": {api_key_table: 123456}}}),
            {"environment": {"tables": {api_key_table: bench.REDACTED}}},
        )

    def test_matched_storage_and_budget_pass_unmet_and_secret_redaction(self):
        def snapshot(sql, disk):
            return {
                "sql_table_index_derived": {"bytes": sql},
                "on_disk": {"bytes": disk, "paths": {"/data": disk}},
            }

        phase = {
            "duration_seconds": 1,
            **{
                name: {
                    "p95": 14,
                    "delta_p95_ms_from_before": 4,
                    "errors": 0,
                    "timeouts": 0,
                }
                for name in ("live_visibility", *bench.PROBES)
            },
        }
        concurrent = {
            "mode": "concurrent",
            "passed": True,
            "storage": bench.storage_delta(snapshot(100, 10), snapshot(190, 100)),
            "phases": {"during": phase},
            "drain_seconds": 0.2,
            "live": {"missing_live_ids": []},
            "environment": {
                "password": "arbitrary-value",
                "revision": "Bearer abc.def.ghi",
                "note": "url?token=other-value",
                "database": "mysql://root:dsn-only-secret@127.0.0.1",
                "refreshToken": "camel-case-secret",
            },
        }
        control = {
            **concurrent,
            "mode": "live-only-control",
            "storage": bench.storage_delta(snapshot(100, 10), snapshot(130, 55)),
        }
        budgets = dict.fromkeys(bench.BUDGET_KEYS, 15)
        budgets["missing_live_ids"] = 0
        ui = {"passed": True, "time_to_first_verified_render_seconds": 0.75}
        summary = bench.summarize(concurrent, control, ui=ui, budgets=budgets)
        self.assertTrue(summary["control_match"]["matched"])
        self.assertTrue(summary["passed"])
        sql, disk = (
            summary["storage"][key] for key in ("sql_table_index_derived", "on_disk")
        )
        self.assertEqual(list(sql.values()), [90, 30, 60])
        self.assertEqual(list(disk.values()), [90, 45, 45])
        budgets["trace_detail_during_p95_ms"] = 13
        budgets["first_open_ui_seconds"] = 0.5
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            args = ["summarize", "--out-dir", directory]
            for label, value in (
                ("concurrent", concurrent),
                ("control", control),
                ("ui", ui),
                ("budgets", budgets),
            ):
                file = path / f"{label}.json"
                file.write_text(json.dumps(value))
                args += [f"--{label}-json", str(file)]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(bench.main(args), 1)
            summary_json = (path / "summary.json").read_text()
            summary_md = (path / "summary.md").read_text()
        failure = json.loads(summary_json)
        self.assertEqual(failure["budgets"]["first_open_ui_seconds"]["status"], "unmet")
        self.assertIn("| trace_detail_during_p95_ms | 14 | 13 | unmet |", summary_md)
        for secret in (
            "arbitrary-value",
            "abc.def.ghi",
            "other-value",
            "dsn-only-secret",
            "camel-case-secret",
        ):
            self.assertNotIn(secret, summary_json + summary_md)
        self.assertEqual(
            bench.redact(
                {"untrusted": f"example {INGEST}", "known_total_tokens": 100}, [INGEST]
            ),
            {"untrusted": "example [redacted]", "known_total_tokens": 100},
        )

    def test_during_probe_count_budgets_require_present_counts_within_ceiling(self):
        limits = {
            "session_filter_during_errors": 0,
            "session_filter_during_timeouts": 0,
            "trace_detail_during_errors": 0,
            "trace_detail_during_timeouts": 0,
        }
        during = {name: {"errors": 0, "timeouts": 0} for name in bench.PROBES}
        concurrent = {
            "passed": True,
            "phases": {"during": during},
            "live": {"missing_live_ids": []},
        }
        passed = bench.summarize(concurrent, budgets=limits)
        self.assertTrue(passed["passed"])
        for probe, metrics in during.items():
            for kind in list(metrics):
                key = f"{probe}_during_{kind}"
                self.assertEqual(
                    passed["budgets"][key], {"actual": 0, "limit": 0, "status": "pass"}
                )
                for actual in (1, None):
                    with self.subTest(key=key, actual=actual):
                        if actual is None:
                            del metrics[kind]
                        else:
                            metrics[kind] = actual
                        result = bench.summarize(concurrent, budgets=limits)
                        self.assertFalse(result["passed"])
                        self.assertEqual(
                            result["budgets"][key],
                            {"actual": actual, "limit": 0, "status": "unmet"},
                        )
                metrics[kind] = 0

        for invalid in (-1, 0.5, 0.0):
            with (
                self.subTest(invalid=invalid),
                self.assertRaisesRegex(bench.ValidationFailure, "nonnegative integers"),
            ):
                bench.evaluate_budgets(
                    concurrent, None, {"trace_detail_during_errors": invalid}
                )

    def test_known_secrets_skip_short_environment_values_keep_explicit_credentials(
        self,
    ):
        with patch.dict(
            os.environ,
            {
                "GENERIC_TOKEN": "1",
                "GENERIC_PASSWORD": "root",
                "GENERIC_API_KEY": INGEST,
            },
            clear=True,
        ):
            secrets = bench.known_secrets(SimpleNamespace(password="pwd"))
        self.assertEqual(
            bench.redact("root revision 313", secrets), "root revision 313"
        )
        self.assertNotIn("1", secrets)
        self.assertNotIn("root", secrets)
        for secret in (INGEST, "pwd", "pk-lf-alpha", "sk-lf-alpha"):
            self.assertEqual(bench.redact(secret, secrets), bench.REDACTED)
