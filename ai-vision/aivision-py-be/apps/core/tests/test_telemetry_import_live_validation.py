"""Harness tests with a local HTTP stand-in for the platform and Collector."""

import io
import json
import threading
from contextlib import contextmanager, redirect_stdout
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)

from apps.core.telemetry_import.fixtures.langfuse_v3_sample import (
    DEFAULT_AGENT_UUID,
    PRIMARY_WINDOW_FROM,
    PRIMARY_WINDOW_TO,
    build_expected_manifest,
    build_langfuse_v3_sample_dataset,
)
from apps.core.telemetry_import.fixtures.live_validation import (
    LiveOtlpProducer,
    ValidationConfig,
    _ValidationServer,
    build_scaled_validation_datasets,
    main,
    run_live_validation,
)

SPACE = "space-1"
BASE = f"/api/v1/spaces/{SPACE}"
JOBS = BASE + "/telemetry-imports"
TOKEN = "private-api-token"
PASSWORD = "private-password"
INGEST = "private-ingest-token"


class DatasetTests(TestCase):
    def test_canonical_projects_and_primary_window(self):
        data = build_scaled_validation_datasets()
        self.assertEqual((data.alpha, data.beta), build_langfuse_v3_sample_dataset())
        self.assertEqual(data.control.project_id, "proj-control-v3")
        manifest = data.manifest()
        self.assertEqual(len(manifest["traces"]), 8)
        self.assertEqual(
            manifest["zero_observation_traces"], ["trace-zero-observations"]
        )
        self.assertEqual(manifest["missing_usage_traces"], ["trace-missing-usage"])
        self.assertEqual(manifest["known_total_tokens"], 11600)
        self.assertEqual(manifest["scores_left_behind"], 2)
        self.assertEqual(sum(t["observation_count"] for t in manifest["traces"]), 12)

    def test_scale_three_preserves_references_and_boundaries(self):
        data = build_scaled_validation_datasets(3)
        manifest = data.manifest()
        self.assertEqual(manifest, build_scaled_validation_datasets(3).manifest())
        for rows in (data.alpha.traces, data.alpha.observations, data.alpha.scores):
            self.assertEqual(len({r["id"] for r in rows}), len(rows))
        traces = manifest["traces"]
        self.assertEqual(len({t["mapped_trace_id"] for t in traces}), 24)
        self.assertEqual(
            len({sid for t in traces for sid in t["span_ids"].values()}), 36
        )
        self.assertEqual(len(manifest["zero_observation_traces"]), 3)
        self.assertEqual(len(manifest["missing_usage_traces"]), 3)
        self.assertEqual(manifest["known_total_tokens"], 34800)
        self.assertEqual(manifest["scores_left_behind"], 6)
        for row in data.alpha.observations:
            if row["parentObservationId"] and "::rep-" in row["id"]:
                self.assertTrue(row["parentObservationId"].endswith(row["id"][-9:]))
        with self.assertRaises(ValueError):
            build_scaled_validation_datasets(0)


def fetch_source(port, resource, auth, params=None):
    # The advertised origin is part of the import identity. Connect only to
    # the loopback listener owned by this test, including for async reads.
    with requests.Session() as session:
        session.trust_env = False
        return session.get(
            f"http://127.0.0.1:{port}/api/public/{resource}",
            params=params,
            auth=auth,
            allow_redirects=False,
            timeout=2,
        )


class PlatformStub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, *, status=200, cookie=None):
        self.send_response(status)
        if cookie:
            self.send_header("Set-Cookie", cookie + "; Path=/")
        self.end_headers()
        if isinstance(data, bytes):
            self.wfile.write(data)
        else:
            # Include sensitive text even in successful responses.
            self.wfile.write(
                json.dumps(
                    {
                        "code": 0 if status < 400 else 1001,
                        "message": f"{INGEST} {PASSWORD} {TOKEN} sk-lf-alpha",
                        "data": data,
                    }
                ).encode()
            )

    def authenticated(self):
        return self.headers.get("Authorization") == f"Bearer {TOKEN}" or (
            "session=ok" in self.headers.get("Cookie", "")
            and self.headers.get("X-CSRFToken") == "csrf"
        )

    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path
        server = self.server
        if path == "/api/v1/auth/csrf":
            return self.reply({}, cookie="csrftoken=csrf")
        if not self.authenticated():
            return self.reply({}, status=401)
        if path == JOBS + "/readiness":
            return self.reply(
                {
                    "enabled": True,
                    "worker_mode": "embedded",
                    "backend_replicas": 1,
                    "wake_path_writable": server.ready,
                    "history_origin": {"valid": True, "start": "2026-11-01T00:00:00Z"},
                }
            )
        query = parse_qs(url.query)
        if path.startswith(BASE + "/signoz/trace/"):
            tid = path.split("/")[-2]
            if (
                query.get("agent_uuid") != [DEFAULT_AGENT_UUID]
                or not {"from", "to"} <= query.keys()
            ):
                return self.reply({}, status=400)
            if tid in server.live:
                return self.reply(
                    {"traceId": tid, "spans": [{"span_id": server.live[tid]}]}
                )
            trace = server.expected[tid]
            spans = [{"span_id": sid} for sid in trace["span_ids"].values()]
            total = trace["known_total_tokens"]
            if (
                server.mismatch == "usage"
                and trace["source_trace_id"] == "trace-missing-usage"
            ):
                total = 0
            if server.mismatch == "duplicate" and server.job == 2:
                spans.append(spans[0])
            return self.reply(
                {
                    "traceId": tid,
                    "sessionId": trace["mapped_session_id"],
                    "spans": spans,
                    "semantics": {"usage": {"total": total}},
                }
            )
        if path == server.job_path:
            return self.reply(
                {
                    "state": server.state,
                    "delivery_breakdown": server.breakdown,
                    "counters": {},
                    "stages": [],
                }
            )
        replay = server.job == 2
        if path == server.job_path + "/report":
            return self.reply(
                {
                    "delivery": server.breakdown,
                    "counts": {
                        "verified": 0 if replay else 7,
                        "already_present": 7 if replay else 0,
                    },
                    "verified_totals": {
                        "traces": 0 if replay else 7,
                        "spans": 0 if replay else 12,
                        "known_usage": {"total": None if replay else 11600},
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
        if path == server.job_path + "/verified-traces":
            start = int(query.get("cursor", [0])[0])
            items = (
                []
                if replay
                else [
                    {
                        "mapped_trace_id": tid,
                        "mapped_session_id": t["mapped_session_id"],
                        "expected_span_count": t["observation_count"],
                    }
                    for tid, t in server.expected.items()
                ]
            )
            return self.reply(
                {
                    "items": items[start : start + 3],
                    "next_cursor": str(start + 3),
                    "has_more": start + 3 < len(items),
                }
            )
        if (
            path == server.job_path + "/imported-trace-ids"
            and self.headers.get("Accept") == "application/x-ndjson"
        ):
            return self.reply(
                b"".join(
                    json.dumps(
                        {
                            "source_trace_id": t["source_trace_id"],
                            "mapped_trace_id": tid,
                            "outcome": "already_present" if replay else "verified",
                        }
                    ).encode()
                    + b"\n"
                    for tid, t in server.expected.items()
                )
            )
        self.reply({}, status=404)

    def do_POST(self):
        server = self.server
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/v1/traces":
            if (
                self.headers.get("Authorization") != f"Bearer {INGEST}"
                or self.headers.get("X-AIVision-Space-Id") != SPACE
                or self.headers.get("X-AIVision-Agent-Id") != DEFAULT_AGENT_UUID
            ):
                return self.reply({}, status=401)
            request = ExportTraceServiceRequest.FromString(body)
            (span,) = request.resource_spans[0].scope_spans[0].spans
            server.live[span.trace_id.hex()] = span.span_id.hex()
            response = ExportTraceServiceResponse()
            response.partial_success.rejected_spans = int(server.reject)
            return self.reply(response.SerializeToString())
        data = json.loads(body)
        if self.path == "/api/v1/auth/login":
            if (
                data == {"email": "test@example.com", "password": PASSWORD}
                and self.headers.get("X-CSRFToken") == "csrf"
            ):
                return self.reply({}, cookie="session=ok")
            return self.reply({}, status=403)
        if not self.authenticated():
            return self.reply({}, status=401)
        if self.path in (JOBS, JOBS + "/test-connection"):
            port = server.source_port
            if port is None or data.get("host") not in (
                f"http://127.0.0.1:{port}",
                f"http://localhost:{port}",
            ):
                return self.reply({}, status=400)
            server.auth = (data["public_key"], data["secret_key"])
            projects = fetch_source(port, "projects", server.auth).json()["data"]
            if self.path != JOBS:
                return self.reply({"projects": projects})
            if (
                projects[0]["id"] != data["source_project_id"]
                or data["target_agent_uuid"] != DEFAULT_AGENT_UUID
            ):
                return self.reply({}, status=400)
            server.job += 1
            server.job_path = JOBS + f"/job-{server.job}"
            server.state = "draft"
            server.breakdown = {}
            if server.job == 1:
                params = {
                    "fromTimestamp": data["window_from"],
                    "toTimestamp": data["window_to"],
                }
                traces = fetch_source(port, "traces", server.auth, params).json()["data"]
                alpha, _ = build_langfuse_v3_sample_dataset()
                alpha.traces = traces
                manifest = build_expected_manifest(origin=data["host"], dataset=alpha)
                server.expected = {
                    t["mapped_trace_id"]: t
                    for t in manifest["traces"]
                    if t["observation_count"]
                }
            return self.reply({"uuid": f"job-{server.job}"}, status=201)
        action = self.path.removeprefix(server.job_path + "/")
        server.actions.append(action)
        if action == "check":
            return self.reply({"state": "ready", "preflight_result": {"passed": True}})
        if action == "start":
            if server.job < 3:
                server.state = "completed_with_errors"
                server.breakdown = {
                    "verified" if server.job == 1 else "already_present": 7,
                    "trace_without_observations": 1,
                }
            else:
                server.state = "running"
                thread = threading.Thread(
                    target=fetch_source,
                    args=(server.source_port, "observations", server.auth),
                    kwargs={"params": {"traceId": "control-0"}},
                )
                server.threads.append(thread)
                thread.start()
        elif action == "pause":
            server.state = "paused"
        elif action == "cancel":
            server.state = "cancelled"
        elif server.state == "cancelled":
            return self.reply({"error_key": "invalid_job_state"}, status=409)
        elif action == "resume" and server.state == "paused":
            server.state = "completed"
            server.breakdown = {"verified": 3}
        else:
            return self.reply({}, status=400)
        self.reply({"state": server.state})


class LiveValidationTests(TestCase):
    @contextmanager
    def registered_source(self, datasets, **kwargs):
        with (
            _ValidationServer(datasets, **kwargs) as source,
            patch.object(self.server, "source_port", source.port),
        ):
            yield source

    def setUp(self):
        server = self.server = ThreadingHTTPServer(("127.0.0.1", 0), PlatformStub)
        server.source_port = None
        self.enterContext(
            patch(
                "apps.core.telemetry_import.fixtures.live_validation._ValidationServer",
                self.registered_source,
            )
        )
        server.actions = []
        server.threads = []
        server.ready = True
        server.reject = False
        server.live = {}
        server.job = 0
        server.mismatch = None
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.out = Path(self.enterContext(TemporaryDirectory()))
        base_url = f"http://127.0.0.1:{server.server_port}"
        self.config = ValidationConfig(
            base_url,
            SPACE,
            DEFAULT_AGENT_UUID,
            auth_token=TOKEN,
            poll_seconds=0.01,
            timeout_seconds=2,
            drain_seconds=1,
            delay_seconds=0.05,
            out=self.out,
        )
        self.connect = self.enterContext(
            patch(
                "apps.core.telemetry_import.fixtures.live_validation.connector.connect"
            )
        )
        db = self.connect.return_value.__enter__.return_value
        self.cursor = db.cursor.return_value.__enter__.return_value
        self.cursor.fetchone.return_value = (1,)

    def producer(self):
        return LiveOtlpProducer(
            self.config.base_url + "/v1/traces",
            INGEST,
            space_uuid=SPACE,
            agent_uuid=DEFAULT_AGENT_UUID,
        )

    def test_live_payload_latency_and_missing(self):
        producer = self.producer()
        request = producer.build_request()
        (span,) = request.resource_spans[0].scope_spans[0].spans
        self.assertEqual((len(span.trace_id), len(span.span_id)), (16, 8))
        self.assertGreater(span.end_time_unix_nano, span.start_time_unix_nano)
        self.assertEqual(span.attributes[0].key, "gen_ai.operation.name")
        producer.start(
            lambda tid: tid == next(iter(self.server.live)), poll_seconds=0.005
        )
        result = producer.drain(0.1)
        self.assertGreaterEqual(result["accepted"], 2)
        self.assertEqual(len(self.server.live), result["accepted"])
        self.assertEqual(
            set(result["missing_trace_ids"]), set(list(self.server.live)[1:])
        )
        self.assertGreater(result["latency_ms"]["p50"], 0)
        self.assertEqual(result["latency_ms"]["p95"], result["latency_ms"]["max"])
        self.assertNotIn(INGEST, json.dumps(result))

    def test_partial_rejection_does_not_count_as_accepted(self):
        self.server.reject = True
        producer = self.producer()
        producer.send()
        self.assertEqual(producer.accepted, [])
        self.assertEqual(producer.failed, 1)

    def assert_sanitized(self, text):
        for secret in (
            TOKEN,
            PASSWORD,
            INGEST,
            "sk-lf-alpha",
            "sk-lf-control",
            "secret_key",
            "auth_token",
            "password",
            "ingest_token",
        ):
            self.assertNotIn(secret, text)

    def test_complete_run_with_local_login_and_live_traffic(self):
        report = run_live_validation(
            replace(
                self.config,
                auth_token=None,
                username="test@example.com",
                password=PASSWORD,
                otlp_url=self.config.base_url + "/v1/traces",
                ingest_token=INGEST,
                live_rps=30,
                advertise_host="localhost",
            )
        )
        for thread in self.server.threads:
            thread.join()
        self.assertTrue(report["passed"], report)
        checks = report["checks"]
        self.assertEqual(checks["first_import"]["known_total_tokens"], 11600)
        self.assertIsNotNone(checks["first_import"]["time_to_first_verified_seconds"])
        self.assertEqual(checks["replay"]["delivery_breakdown"]["already_present"], 7)
        self.assertEqual(checks["pause_resume"]["state"], "completed")
        self.assertTrue(checks["cancel"]["resume_and_retry_rejected"])
        self.assertTrue(checks["cancel"]["credentials_erased"])
        self.cursor.execute.assert_called_once()
        query, params = self.cursor.execute.call_args.args
        self.assertIn("CHAR_LENGTH(job.credentials_ciphertext) = 0", query)
        self.assertEqual(params, (SPACE, "job-4"))
        self.assertEqual(
            self.server.actions[-9:],
            [
                "check",
                "start",
                "pause",
                "resume",
                "check",
                "start",
                "cancel",
                "resume",
                "retry-failed",
            ],
        )
        self.assertEqual(checks["live"]["missing_trace_ids"], [])
        self.assertGreaterEqual(checks["live"]["accepted"], 3)
        self.assertEqual(json.loads((self.out / "report.json").read_text()), report)
        for name in ("report.json", "report.md"):
            self.assert_sanitized((self.out / name).read_text())

    def test_retained_credentials_fail_even_after_both_actions_return_409(self):
        self.cursor.fetchone.return_value = (0,)
        report = run_live_validation(self.config)
        self.assertFalse(report["passed"])
        cancelled = report["checks"]["cancel"]
        self.assertTrue(cancelled["resume_and_retry_rejected"])
        self.assertFalse(cancelled["credentials_erased"])
        self.assertFalse(cancelled["passed"])

    def test_detects_missing_usage_coerced_to_zero(self):
        self.server.mismatch = "usage"
        report = run_live_validation(self.config)
        self.assertFalse(report["passed"])
        self.assertIn(
            "token total", report["checks"]["first_import"]["reconciliation_diffs"][0]
        )

    def test_replay_duplicate_fails_cli_without_printing_secrets(self):
        self.server.mismatch = "duplicate"
        with redirect_stdout(io.StringIO()) as output:
            code = main(
                [
                    "--base-url",
                    self.config.base_url,
                    "--space-uuid",
                    SPACE,
                    "--agent-uuid",
                    DEFAULT_AGENT_UUID,
                    "--auth-token",
                    TOKEN,
                    "--out",
                    str(self.out),
                    "--skip-control-checks",
                ]
            )
        self.assertEqual(code, 1)
        self.assert_sanitized(output.getvalue())
        checks = json.loads(output.getvalue())["checks"]
        self.assertTrue(checks["first_import"]["passed"])
        self.assertIn("span IDs", checks["replay"]["reconciliation_diffs"][0])
        self.assert_sanitized((self.out / "report.md").read_text())
        self.connect.assert_not_called()

    def test_invalid_readiness_prevents_job_creation(self):
        self.server.ready = False
        report = run_live_validation(self.config)
        self.assertFalse(report["passed"])
        self.assertEqual(self.server.job, 0)

    def test_platform_rejects_another_local_source_before_contacting_it(self):
        datasets = build_scaled_validation_datasets()
        with (
            self.registered_source(datasets) as active,
            _ValidationServer(datasets) as other,
        ):
            for path in (JOBS + "/test-connection", JOBS):
                with self.subTest(path=path):
                    response = requests.post(
                        self.config.base_url + path,
                        headers={"Authorization": f"Bearer {TOKEN}"},
                        json={
                            "host": other.base_url,
                            "public_key": datasets.alpha.public_key,
                            "secret_key": datasets.alpha.secret_key,
                            "source_project_id": datasets.alpha.project_id,
                            "target_agent_uuid": DEFAULT_AGENT_UUID,
                            "window_from": PRIMARY_WINDOW_FROM.isoformat(),
                            "window_to": PRIMARY_WINDOW_TO.isoformat(),
                        },
                        timeout=2,
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(other.request_log, [])
                    self.assertEqual(active.request_log, [])
        self.assertEqual(self.server.job, 0)

    def test_missing_live_traffic_fails_even_when_imports_pass(self):
        report = run_live_validation(
            replace(
                self.config,
                skip_control_checks=True,
                otlp_url=self.config.base_url + "/v1/traces",
                ingest_token=INGEST,
                drain_seconds=0.05,
            ),
            query_trace=lambda tid: False,
        )
        self.assertFalse(report["passed"])
        self.assertTrue(report["checks"]["replay"]["passed"])
        self.assertTrue(report["checks"]["live"]["missing_trace_ids"])
