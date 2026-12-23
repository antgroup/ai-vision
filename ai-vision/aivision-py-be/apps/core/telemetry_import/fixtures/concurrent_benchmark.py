"""Measure historical import alongside live SigNoz traffic on a disposable stack."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from queue import Empty, SimpleQueue
from urllib.parse import quote, quote_plus
from uuid import uuid4

import requests
from mysql import connector
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceResponse,
)

from ..id_mapping import canonicalize_source_origin
from .langfuse_v3_sample import (
    DEFAULT_AGENT_UUID,
    DEFAULT_ORIGIN,
    DEFAULT_PROJECT_ALPHA_ID,
    PRIMARY_WINDOW_FROM,
    PRIMARY_WINDOW_TO,
    build_expected_manifest,
    build_langfuse_v3_sample_dataset,
)
from .langfuse_v3_server import LocalLangfuseV3Server, ProjectDataset
from .live_validation import (
    TERMINAL,
    LiveOtlpProducer,
    ValidationFailure,
    _Api,
    _reconcile,
    _require,
    _utc_now,
)

WINDOW_FROM = datetime(2026, 12, 15, tzinfo=UTC)
MEASURED = ("before", "during", "after")
PROBES = ("session_filter", "trace_detail")
BASELINE_SESSION = "telemetry-import-benchmark-baseline"
BASELINE_TRACE = "a17b0000000000000000000000000313"
BASELINE_SPAN = "a17b000000000313"
SCHEMAS = ("signoz", "aivision", "agentlens")
REDACTED = "[redacted]"
SENSITIVE_KEY = re.compile(
    r"(?:^|[_-])(?:password|passwd|secret(?:[_-]?key)?|credentials?|authorization|"
    r"cookie|(?:api|access|public|private)[_-]?key|token)$",
    re.IGNORECASE,
)
SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(?:[\w-]*(?:password|passwd|secret|credential|token)|authorization|"
    r"(?:set-)?cookie|api[_-]?key)\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s&,;]+)"
)


def zulu(value):
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def timestamp(value):
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    _require(parsed.tzinfo is not None, "Window timestamps must contain a timezone")
    return parsed.astimezone(UTC)


def bounds(window_from, window_to, *, extend_days=0):
    return (
        int(timestamp(window_from).timestamp() * 1000),
        int((timestamp(window_to) + timedelta(days=extend_days)).timestamp() * 1000),
    )


@dataclass
class ConcurrentWorkload:
    dataset: ProjectDataset
    window_from: datetime
    window_to: datetime
    scale: int

    def manifest(self, origin=DEFAULT_ORIGIN, agent_uuid=DEFAULT_AGENT_UUID):
        project = self.dataset
        expected = build_expected_manifest(
            origin=origin,
            project_id=project.project_id,
            agent_uuid=agent_uuid,
            dataset=project,
        )
        traces = expected["traces"]
        by_source = {row["source_trace_id"]: row for row in traces}
        error = by_source["trace-high-turn-1"]
        compare = by_source["trace-high-turn-2"]
        canonical = json.dumps(
            {
                key: getattr(project, key)
                for key in ("traces", "observations", "scores")
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
        return {
            "window_from": zulu(self.window_from),
            "window_to": zulu(self.window_to),
            "scale": self.scale,
            "origin": canonicalize_source_origin(origin),
            "project_id": project.project_id,
            "agent_uuid": agent_uuid,
            "dataset_sha256": hashlib.sha256(canonical).hexdigest(),
            "traces": traces,
            "deliverable_trace_count": sum(t["observation_count"] > 0 for t in traces),
            "zero_observation_traces": [
                t["source_trace_id"] for t in traces if not t["observation_count"]
            ],
            "missing_usage_traces": [
                t["source_trace_id"]
                for t in traces
                if t["source_trace_id"].split("::rep-", 1)[0] == "trace-missing-usage"
            ],
            "expected_span_count": sum(t["observation_count"] for t in traces),
            "known_total_tokens": sum(t["known_total_tokens"] or 0 for t in traces),
            "scores_left_behind": len(project.scores),
            "high_token_error_session": {
                "source_session_id": error["source_session_id"],
                "mapped_session_id": error["mapped_session_id"],
                "expected_known_tokens": error["known_total_tokens"]
                + compare["known_total_tokens"],
                "error_source_trace_id": error["source_trace_id"],
                "error_mapped_trace_id": error["mapped_trace_id"],
                "failing_tool_source_span_id": "obs-high-1-tool",
                "failing_tool_mapped_span_id": error["span_ids"]["obs-high-1-tool"],
                "failing_tool_name": "tool_error",
                "compare_source_trace_id": compare["source_trace_id"],
                "compare_mapped_trace_id": compare["mapped_trace_id"],
            },
        }


def build_concurrent_workload_datasets(
    scale=12, *, window_from=WINDOW_FROM, project_id=DEFAULT_PROJECT_ALPHA_ID
):
    _require(type(scale) is int and scale >= 1, "Scale must be at least 1")
    start = timestamp(window_from)
    shift = start - PRIMARY_WINDOW_FROM
    alpha, _ = build_langfuse_v3_sample_dataset(alpha_project_id=project_id)
    traces = [
        row
        for row in alpha.traces
        if PRIMARY_WINDOW_FROM
        <= timestamp(row["timestamp"])
        < PRIMARY_WINDOW_FROM + timedelta(days=2)
    ]
    trace_ids = {row["id"] for row in traces}
    observations = [row for row in alpha.observations if row["traceId"] in trace_ids]
    # Keep the original fixture's eligible score cohort. The delayed review
    # intentionally exercises the legacy fixture's outside-window case.
    scores = [
        row
        for row in alpha.scores
        if row["traceId"] in trace_ids
        and PRIMARY_WINDOW_FROM <= timestamp(row["timestamp"]) < PRIMARY_WINDOW_TO
    ]

    def scaled(rows):
        result = []
        for index in range(scale):
            for row in rows:
                clone = row.copy()
                for key in ("timestamp", "startTime", "endTime", "completionStartTime"):
                    if clone.get(key):
                        clone[key] = zulu(timestamp(clone[key]) + shift)
                if index:
                    for key in ("id", "traceId", "parentObservationId", "sessionId"):
                        if clone.get(key):
                            clone[key] += f"::rep-{index:03d}"
                result.append(clone)
        return result

    dataset = replace(
        alpha,
        traces=scaled(traces),
        observations=scaled(observations),
        scores=scaled(scores),
    )
    return ConcurrentWorkload(dataset, start, start + timedelta(days=2), scale)


class MeasurementFailure(ValidationFailure):
    """An API failure with a category derived from protocol metadata."""

    def __init__(self, category, message):
        super().__init__(message)
        self.category = category


class BenchmarkApi(_Api):
    """Reuse session authentication, CSRF, refresh and verified pagination."""

    def __init__(self, config, session):
        self.timeout = config.request_timeout_seconds
        super().__init__(config, session)

    def _send(self, path, body, params, ndjson):
        headers = {"Accept": "application/x-ndjson"} if ndjson else {}
        if token := self.session.cookies.get("csrftoken"):
            headers["X-CSRFToken"] = token
        return self.session.request(
            "GET" if body is None else "POST",
            self.root + path,
            json=body,
            params=params,
            headers=headers,
            timeout=self.timeout,
            allow_redirects=False,
        )

    def request(self, path, body=None, *, params=None, ndjson=False, exact_200=False):
        # An instance belongs to one caller, so independent probes cannot
        # queue behind a job check or behind one another.
        response = self._send(path, body, params, ndjson)
        if response.status_code == 401 and self.session.cookies.get("aivision_refresh"):
            refresh = self._send("/auth/refresh", {}, None, False)
            if refresh.status_code != 200:
                raise MeasurementFailure(
                    "session_refresh_failed", "Session refresh failed"
                )
            response = self._send(path, body, params, ndjson)
        statuses = (200,) if exact_200 else (200, 201, 202)
        if response.status_code not in statuses:
            raise MeasurementFailure(
                f"http_{response.status_code}",
                f"Unexpected API HTTP status {response.status_code}",
            )
        if ndjson:
            return [json.loads(line) for line in response.iter_lines() if line]
        envelope = response.json()
        if (
            not isinstance(envelope, dict)
            or type(envelope.get("code")) is not int
            or envelope["code"] != 0
            or "data" not in envelope
        ):
            raise MeasurementFailure("api_error", "API returned an error")
        return envelope["data"]

    def detail(self, trace_id, start_ms, end_ms):
        return self.request(
            f"{self.space}/signoz/trace/{trace_id}/detail",
            params=self.scope(start_ms, end_ms),
            exact_200=True,
        )

    def scope(self, start_ms, end_ms):
        return {
            "agent_uuid": self.config.agent_uuid,
            "agent_product": self.config.agent_product,
            "from": start_ms,
            "to": end_ms,
        }

    def session_row(self, session_id, start_ms, end_ms, **filters):
        data = self.request(
            self.space + "/signoz/sessions/list",
            {
                **self.scope(start_ms, end_ms),
                "session_id": session_id,
                "page": 1,
                "limit": 10,
                "session_semantics": "canonical-trace-v1",
                **filters,
            },
            exact_200=True,
        )
        row = next(
            (row for row in data["data"] if row["session_id"] == session_id), None
        )
        _require(row is not None, "Expected Session filter result is missing")
        return row

    def ready_job(self, workload, origin):
        readiness = self.request(self.jobs + "/readiness")
        history = readiness["history_origin"]
        _require(
            readiness["enabled"] is True
            and readiness["worker_mode_supported"] is True
            and readiness["single_replica_supported"] is True
            and readiness["wake_path_writable"] is True
            and history["valid"] is True
            and timestamp(history["start"]) <= workload.window_from,
            "Import readiness or history origin does not cover the frozen window",
        )
        source = self.source(origin, workload.dataset)
        connection = self.request(self.jobs + "/test-connection", source)
        _require(
            workload.dataset.project_id in {p["id"] for p in connection["projects"]},
            "Source project not found",
        )
        created = self.request(
            self.jobs,
            {
                **source,
                "source_project_id": workload.dataset.project_id,
                "target_agent_uuid": self.config.agent_uuid,
                "window_from": zulu(workload.window_from),
                "window_to": zulu(workload.window_to),
            },
        )
        job = self.jobs + "/" + created["uuid"]
        checked = self.request(job + "/check", {})
        _require(
            checked["state"] == "ready"
            and checked["preflight_result"]["passed"] is True,
            "Import preflight did not reach ready state",
        )
        return job, {
            "history_origin": zulu(timestamp(history["start"])),
            "worker_mode": readiness.get("worker_mode"),
            "backend_replicas": readiness.get("backend_replicas"),
            "job_limits": readiness.get("job_limits"),
            "rate_limit_rps": checked.get("rate_limit_rps"),
        }


@contextmanager
def fixture_source(config, workload):
    with LocalLangfuseV3Server(
        [workload.dataset], host=config.bind_host, port=config.port
    ) as server:
        origin = canonicalize_source_origin(
            f"http://{config.advertise_host or config.bind_host}:{server.port}"
        )
        yield origin


def new_api(stack, config):
    return BenchmarkApi(config, stack.enter_context(requests.Session()))


def assert_single_span(detail, trace_id, span_id, session_id=None):
    _require(
        detail.get("traceId") == trace_id
        and [span["span_id"] for span in detail["spans"]] == [span_id]
        and (session_id is None or detail.get("sessionId") == session_id),
        "Trace detail does not contain the expected trace and span",
    )


class OtlpInput(LiveOtlpProducer):
    def send_request(self, request):
        response = requests.post(
            self.url,
            data=request.SerializeToString(),
            headers=self.headers,
            timeout=self.timeout,
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise MeasurementFailure(
                f"http_{response.status_code}", "OTLP refused the live span"
            )
        _require(
            not ExportTraceServiceResponse.FromString(
                response.content
            ).partial_success.rejected_spans,
            "OTLP refused the live span",
        )

    def seed_baseline(self):
        request = self.build_request()
        span = request.resource_spans[0].scope_spans[0].spans[0]
        span.trace_id = bytes.fromhex(BASELINE_TRACE)
        span.span_id = bytes.fromhex(BASELINE_SPAN)
        for key in ("gen_ai.conversation.id", "session.id"):
            span.attributes.add(key=key).value.string_value = BASELINE_SESSION
        self.send_request(request)
        sent_ms = span.end_time_unix_nano // 1_000_000
        return sent_ms - 60_000, sent_ms + 60_000


def wait_for_baseline(producer, session_api, detail_api, config):
    deadline = time.monotonic() + config.baseline_timeout_seconds
    producer.timeout = min(producer.timeout, config.baseline_timeout_seconds)
    try:
        start_ms, end_ms = producer.seed_baseline()
    finally:
        producer.timeout = config.request_timeout_seconds

    def session_check():
        return session_api.session_row(BASELINE_SESSION, start_ms, end_ms)

    def detail_check():
        assert_single_span(
            detail_api.detail(BASELINE_TRACE, start_ms, end_ms),
            BASELINE_TRACE,
            BASELINE_SPAN,
            BASELINE_SESSION,
        )

    checks = (session_check, detail_check)
    apis = (session_api, detail_api)
    try:
        while time.monotonic() < deadline:
            outcomes = []
            for api, check in zip(apis, checks, strict=True):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                api.timeout = min(config.request_timeout_seconds, remaining)
                outcomes.append(measure(check))
            if outcomes == ["ok", "ok"] and time.monotonic() <= deadline:
                return checks, (start_ms, end_ms)
            time.sleep(
                max(0, min(config.visibility_poll_seconds, deadline - time.monotonic()))
            )
    finally:
        for api in apis:
            api.timeout = config.request_timeout_seconds
    raise ValidationFailure(
        "Baseline Session and Trace detail did not become queryable"
    )


class PhaseClock:
    def __init__(self):
        self.phase = None
        self.phases = {}
        self.lock = threading.Lock()

    def change(self, phase):
        with self.lock:
            mono, wall = time.monotonic(), _utc_now()
            if self.phase:
                self.phases[self.phase].update(ended_mono=mono, ended_at=wall)
            self.phase = phase
            if phase:
                self.phases[phase] = {"started_mono": mono, "started_at": wall}
            return mono

    def sample(self):
        with self.lock:
            return self.phase, time.monotonic(), _utc_now()


def measure(callback, *args):
    try:
        callback(*args)
    except requests.Timeout:
        return "timeout"
    except requests.ConnectionError:
        return "connection_error"
    except (requests.exceptions.JSONDecodeError, json.JSONDecodeError):
        return "invalid_json"
    except MeasurementFailure as exc:
        return exc.category
    except ValidationFailure:
        return "validation_error"
    except Exception:
        # Exceptions and response bodies can contain transport credentials.
        return "unexpected_error"
    return "ok"


def percentiles(samples):
    ordered = sorted(samples)
    return {
        label: ordered[math.ceil(p * len(ordered)) - 1] if ordered else None
        for label, p in (("p50", 0.50), ("p95", 0.95), ("max", 1))
    }


def live_metrics(rows):
    accepted = [row for row in rows if row["send_outcome"] == "ok"]
    visible = [
        row["first_queryable_ms"]
        for row in accepted
        if row["first_queryable_ms"] is not None
    ]
    send_errors = error_categories(row["send_outcome"] for row in rows)
    poll_errors = Counter()
    for row in rows:
        poll_errors.update(row["poll_error_categories"])
    return {
        **percentiles(visible),
        "sample_count": len(visible),
        "accepted": len(accepted),
        "visible": len(visible),
        "missing_live_ids": [
            row["trace_id"] for row in accepted if row["first_queryable_ms"] is None
        ],
        "send_errors": sum(send_errors.values()),
        "send_timeouts": sum(row["send_outcome"] == "timeout" for row in rows),
        "send_error_categories": send_errors,
        "poll_errors": sum(row["poll_errors"] for row in rows),
        "poll_timeouts": sum(row["poll_timeouts"] for row in rows),
        "poll_error_categories": dict(sorted(poll_errors.items())),
    }


def error_categories(outcomes):
    counts = Counter(
        outcome for outcome in outcomes if outcome not in ("ok", "timeout")
    )
    return dict(sorted(counts.items()))


def probe_metrics(samples):
    latencies = [row["latency_ms"] for row in samples if row["outcome"] == "ok"]
    errors = error_categories(row["outcome"] for row in samples)
    return {
        **percentiles(latencies),
        "sample_count": len(latencies),
        "errors": sum(errors.values()),
        "timeouts": sum(row["outcome"] == "timeout" for row in samples),
        "error_categories": errors,
    }


def poll_attempt_metrics():
    return {"errors": 0, "timeouts": 0, "ok": 0, "error_categories": Counter()}


def phase_metrics(phases, rows, probe_samples, poll_counts):
    result = {}
    for phase, times in phases.items():
        live = live_metrics([row for row in rows if row["phase"] == phase])
        attempts = poll_counts.get(phase) or poll_attempt_metrics()
        result[phase] = {
            **times,
            "duration_seconds": round(times["ended_mono"] - times["started_mono"], 3),
            "live_visibility": live,
            "visibility_poll_attempts": {
                **attempts,
                "error_categories": dict(sorted(attempts["error_categories"].items())),
            },
            **{
                name: probe_metrics([row for row in samples if row["phase"] == phase])
                for name, samples in probe_samples.items()
            },
        }
    for phase in ("during", "after"):
        if phase in result:
            for metric in ("live_visibility", *PROBES):
                value, baseline = (
                    result[phase][metric]["p95"],
                    result.get("before", {}).get(metric, {}).get("p95"),
                )
                result[phase][metric]["delta_p95_ms_from_before"] = (
                    round(value - baseline, 3)
                    if value is not None and baseline is not None
                    else None
                )
    return result


class LiveMeasurement:
    def __init__(self, producer, reader, checks, config):
        self.producer = producer
        self.reader = reader
        self.checks = checks
        self.config = config
        self.clock = PhaseClock()
        self.rows = []
        self.samples = {name: [] for name in PROBES}
        self.poll_counts = defaultdict(poll_attempt_metrics)
        self.pending = SimpleQueue()
        self.stop_producer = threading.Event()
        self.stop_probes = threading.Event()
        self.sends_closed = threading.Event()
        self.reader_wake = threading.Event()
        self.state_changed = threading.Lock()
        self.drain_deadline = None
        self.threads = []

    @staticmethod
    def paced(callback, interval, stop):
        next_tick = time.monotonic()
        while not stop.is_set():
            callback()
            next_tick = max(next_tick + interval, time.monotonic())
            stop.wait(max(0, next_tick - time.monotonic()))

    def send(self):
        request = self.producer.build_request()
        span = request.resource_spans[0].scope_spans[0].spans[0]
        phase, sent_mono, sent_at = self.clock.sample()
        if phase not in ("warmup", *MEASURED):
            return
        row = {
            "trace_id": span.trace_id.hex(),
            "phase": phase,
            "sent_at": sent_at,
            "sent_mono": sent_mono,
            "first_queryable_ms": None,
            "observed_mono": None,
            "poll_errors": 0,
            "poll_timeouts": 0,
            "poll_error_categories": Counter(),
        }
        row["send_outcome"] = measure(lambda: self.producer.send_request(request))
        self.rows.append(row)
        if row["send_outcome"] == "ok":
            sent_ms = span.end_time_unix_nano // 1_000_000
            self.pending.put((row, span.span_id.hex(), sent_ms))

    def read_live_span(self, trace_id, span_id, sent_ms):
        assert_single_span(
            self.reader.detail(trace_id, sent_ms - 60_000, sent_ms + 60_000),
            trace_id,
            span_id,
        )

    def poll(self):
        pending = []
        while True:
            try:
                while True:
                    pending.append(self.pending.get_nowait())
            except Empty:
                pass
            with self.state_changed:
                deadline = self.drain_deadline
                if deadline is not None and time.monotonic() >= deadline:
                    return
                if not pending and self.sends_closed.is_set() and self.pending.empty():
                    return
            remaining = []
            for row, span_id, sent_ms in pending:
                phase, started, _ = self.clock.sample()
                with self.state_changed:
                    deadline = self.drain_deadline
                if deadline is not None and started >= deadline:
                    return
                # Only this thread uses the visibility reader's client.
                self.reader.timeout = (
                    min(self.config.request_timeout_seconds, deadline - started)
                    if deadline is not None
                    else self.config.request_timeout_seconds
                )
                outcome = measure(
                    self.read_live_span, row["trace_id"], span_id, sent_ms
                )
                observed = time.monotonic()
                counts = self.poll_counts[phase]
                if outcome == "ok":
                    counts["ok"] += 1
                    with self.state_changed:
                        if (
                            self.drain_deadline is None
                            or observed <= self.drain_deadline
                        ):
                            row["observed_mono"] = observed
                            row["first_queryable_ms"] = round(
                                (observed - row["sent_mono"]) * 1000, 3
                            )
                        else:
                            return
                else:
                    key = "timeouts" if outcome == "timeout" else "errors"
                    counts[key] += 1
                    row[f"poll_{key}"] += 1
                    if outcome != "timeout":
                        counts["error_categories"][outcome] += 1
                        row["poll_error_categories"][outcome] += 1
                    remaining.append((row, span_id, sent_ms))
            pending = remaining
            with self.state_changed:
                if not pending and self.sends_closed.is_set() and self.pending.empty():
                    return
                deadline = self.drain_deadline
            interval = self.config.visibility_poll_seconds
            if deadline is not None:
                interval = min(interval, max(0, deadline - time.monotonic()))
            self.reader_wake.wait(interval)
            self.reader_wake.clear()

    def probe(self, name, check):
        phase, started, _ = self.clock.sample()
        if phase is not None:
            outcome = measure(check)
            self.samples[name].append(
                {
                    "phase": phase,
                    "started_mono": started,
                    "outcome": outcome,
                    "latency_ms": round((time.monotonic() - started) * 1000, 3),
                }
            )

    def start(self):
        self.clock.change("warmup")
        self.sender = threading.Thread(
            target=self.paced,
            args=(self.send, 1 / self.config.live_rps, self.stop_producer),
        )
        self.observer = threading.Thread(target=self.poll)
        self.threads = [
            threading.Thread(
                target=self.paced,
                args=(
                    lambda name=name, check=check: self.probe(name, check),
                    1 / self.config.probe_rps,
                    self.stop_probes,
                ),
            )
            for name, check in zip(PROBES, self.checks, strict=True)
        ]
        for thread in (self.sender, self.observer, *self.threads):
            thread.start()

    def drain(self):
        self.stop_producer.set()
        drain_start = self.clock.change("drain")
        self.sender.join()
        final_send = max(
            (row["sent_mono"] for row in self.rows if row["send_outcome"] == "ok"),
            default=None,
        )
        with self.state_changed:
            self.drain_deadline = (
                final_send if final_send is not None else drain_start
            ) + self.config.drain_seconds
            self.sends_closed.set()
            self.reader_wake.set()
        self.observer.join()
        self.stop_probes.set()
        self.clock.change(None)
        for thread in self.threads:
            thread.join()
        overall = live_metrics(self.rows)
        last_visible = max(
            (
                row["observed_mono"]
                for row in self.rows
                if row["send_outcome"] == "ok" and row["observed_mono"] is not None
            ),
            default=None,
        )
        drain_seconds = (
            self.config.drain_seconds
            if overall["missing_live_ids"]
            else (max(0, last_visible - final_send) if last_visible is not None else 0)
        )
        return {
            "phases": phase_metrics(
                self.clock.phases, self.rows, self.samples, self.poll_counts
            ),
            "live": overall,
            "live_samples": self.rows,
            "probe_samples": self.samples,
            "final_send_mono": final_send,
            "drain_seconds": round(drain_seconds, 3),
        }


def pending_at_snapshot(status, manifest):
    delivery = status["delivery_breakdown"]
    verified = delivery.get("verified", 0)
    return (
        status["state"] == "running"
        and 0 < verified < manifest["deliverable_trace_count"]
    )


def wait_for_job(
    api, job, config, start, record, manifest, *, interrupt=False, hook=None
):
    while time.monotonic() < start + config.timeout_seconds:
        status = api.request(job)
        if hook is not None and status["state"] in {"draft", "ready"}:
            _require(hook.poll() is None, "UI command exited without starting the job")
        observed = time.monotonic()
        elapsed = round(observed - start, 3)
        delivery = status["delivery_breakdown"]
        _require(
            isinstance(delivery, dict)
            and all(type(n) is int and n >= 0 for n in delivery.values()),
            "Invalid job delivery breakdown",
        )
        record.update(
            state=status["state"], delivery_breakdown=delivery, duration_seconds=elapsed
        )
        if (
            delivery.get("verified")
            and record.get("time_to_first_verified_seconds") is None
        ):
            record["time_to_first_verified_seconds"] = elapsed
            record["pending_at_first_verified"] = pending_at_snapshot(status, manifest)
        if status["state"] in TERMINAL:
            _require(
                not interrupt, "Job finished before a mid-delivery restart could occur"
            )
            if status.get("finished_at"):
                record["finished_at"] = zulu(timestamp(status["finished_at"]))
            return status, observed
        if interrupt and status["state"] == "running":
            verified = delivery.get("verified", 0)
            active = delivery.get("accepted_unverified", 0)
            if verified < manifest["deliverable_trace_count"] and (
                verified >= config.interrupt_after_verified or active
            ):
                return status, observed
        time.sleep(
            max(
                0,
                min(
                    config.job_poll_seconds,
                    start + config.timeout_seconds - time.monotonic(),
                ),
            )
        )
    raise ValidationFailure("Import job observation timed out")


def check_fresh_delivery(status, manifest):
    _require(
        status["state"] == "completed_with_errors"
        and {key: value for key, value in status["delivery_breakdown"].items() if value}
        == {
            "verified": manifest["deliverable_trace_count"],
            "trace_without_observations": len(manifest["zero_observation_traces"]),
        },
        "Concurrent import did not deliver the frozen workload as a fresh job",
    )


def load_manifest(path, agent_uuid):
    manifest = json.loads(path.read_text())
    _require(
        manifest["agent_uuid"] == agent_uuid,
        "Manifest Agent does not match the requested Agent",
    )
    return manifest


def finish_ui_hook(hook, config, report, *, post_checks_released):
    try:
        if not post_checks_released and hook.poll() is None:
            hook.terminate()
        try:
            hook.wait(timeout=config.timeout_seconds if post_checks_released else 5)
        except subprocess.TimeoutExpired:
            hook.kill()
            hook.wait()
    finally:
        ui = report["ui"] = {"exit_code": hook.returncode, "result": None}
        if config.ui_result_json.is_file():
            try:
                ui["result"] = read_ui(config.ui_result_json)
            except (OSError, ValueError, ValidationFailure):
                # A stopped hook can leave an incomplete result file.
                pass


def run_concurrent(config, report):
    workload = build_concurrent_workload_datasets(
        config.scale, window_from=config.window_from, project_id=config.project_id
    )
    if config.on_job_ready_cmd:
        _require(
            config.mode == "concurrent" and config.ui_result_json,
            "UI hook requires concurrent mode and --ui-result-json",
        )
        _require(
            not config.ui_result_json.exists(),
            "UI result path already exists; choose a fresh output directory",
        )
    report.update(
        mode=config.mode,
        parameters={
            name: getattr(config, name)
            for name in (
                "space_uuid",
                "agent_uuid",
                "agent_product",
                "agent_product_filter",
                "live_rps",
                "probe_rps",
                "visibility_poll_seconds",
                "job_poll_seconds",
                "request_timeout_seconds",
                "warmup_seconds",
                "before_seconds",
                "after_seconds",
                "baseline_timeout_seconds",
                "drain_seconds",
                "settle_seconds",
                "storage_mode",
                "minor_freeze",
            )
        },
    )
    if config.mode == "live-only-control":
        report["parameters"]["control_during_seconds"] = config.control_during_seconds
    if config.evidence_json:
        report["environment"] = json.loads(config.evidence_json.read_text())
    with ExitStack() as stack:
        storage = report["storage"] = {
            "minor_freeze_requested": config.minor_freeze,
            "minor_freeze_applied": False,
            "minor_freeze_by_snapshot": {"before": False, "after": False},
        }
        before, before_frozen = settled_storage_snapshot(config)
        storage["minor_freeze_by_snapshot"]["before"] = before_frozen
        origin = (
            stack.enter_context(fixture_source(config, workload))
            if config.mode == "concurrent"
            else config.origin
        )
        manifest = workload.manifest(origin, config.agent_uuid)
        report["manifest"] = manifest
        manifest_path = config.out_dir / "manifest.json"
        write_json(manifest_path, manifest, config)
        if config.mode == "concurrent":
            api = new_api(stack, config)
            job, readiness = api.ready_job(workload, origin)
            report["job"] = {
                "job_uuid": job.rsplit("/", 1)[-1],
                "readiness": readiness,
                "time_to_first_verified_seconds": None,
                "pending_at_first_verified": None,
            }
        producer = OtlpInput(
            config.otlp_url,
            config.ingest_token,
            space_uuid=config.space_uuid,
            agent_uuid=config.agent_uuid,
            agent_product_filter=config.agent_product_filter,
            live_rps=config.live_rps,
            timeout=config.request_timeout_seconds,
        )
        session_api = new_api(stack, config)
        detail_api = new_api(stack, config)
        reader = new_api(stack, config)
        checks, baseline_window = wait_for_baseline(
            producer, session_api, detail_api, config
        )
        report["baseline"] = {
            "session_id": BASELINE_SESSION,
            "trace_id": BASELINE_TRACE,
            "span_id": BASELINE_SPAN,
            "from_ms": baseline_window[0],
            "to_ms": baseline_window[1],
        }
        load = LiveMeasurement(producer, reader, checks, config)
        hook = None
        ui_post_checks_ready = None
        measurements_complete = False
        load.start()
        try:
            time.sleep(config.warmup_seconds)
            load.clock.change("before")
            time.sleep(config.before_seconds)
            started = load.clock.change("during")
            if config.mode == "live-only-control":
                time.sleep(config.control_during_seconds)
            else:
                if config.on_job_ready_cmd:
                    sync_dir = stack.enter_context(
                        tempfile.TemporaryDirectory(prefix="telemetry-import-ui-")
                    )
                    ui_post_checks_ready = Path(sync_dir) / "storage-settled"
                    hook = subprocess.Popen(
                        shlex.split(config.on_job_ready_cmd),
                        shell=False,
                        env=os.environ
                        | {
                            "BENCH_JOB_UUID": report["job"]["job_uuid"],
                            "BENCH_POST_CHECKS_READY_PATH": str(ui_post_checks_ready),
                            "BENCH_MANIFEST_PATH": str(manifest_path.resolve()),
                            "BENCH_ORIGIN": manifest["origin"],
                            "BENCH_WINDOW_FROM": manifest["window_from"],
                            "BENCH_WINDOW_TO": manifest["window_to"],
                            "BENCH_UI_RESULT_JSON": str(
                                config.ui_result_json.resolve()
                            ),
                        },
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                else:
                    api.request(job + "/start", {})
                terminal, _ = wait_for_job(
                    api, job, config, started, report["job"], manifest, hook=hook
                )
            load.clock.change("after")
            time.sleep(config.after_seconds)
            measurements_complete = True
        finally:
            post_checks_released = False
            try:
                report.update(load.drain())
                after, after_frozen = settled_storage_snapshot(config, final=True)
                storage["minor_freeze_by_snapshot"]["after"] = after_frozen
                storage["minor_freeze_applied"] = before_frozen and after_frozen
                storage.update(storage_delta(before, after))
                if hook is not None and measurements_complete:
                    ui_post_checks_ready.touch()
                    post_checks_released = True
            finally:
                if hook is not None:
                    finish_ui_hook(
                        hook,
                        config,
                        report,
                        post_checks_released=post_checks_released,
                    )
        if config.mode == "concurrent":
            check_fresh_delivery(terminal, manifest)
            _require(
                report["job"].get("pending_at_first_verified"),
                "The first API-verified Trace was not observed while later deliveries were pending",
            )
        if hook is not None:
            _require(
                hook.returncode == 0
                and report["ui"]["result"]
                and report["ui"]["result"]["passed"] is True
                and report["ui"]["result"]["start_clicked"] is True
                and report["ui"]["result"]["later_batches_pending_at_render"] is True,
                "UI acceptance failed",
            )
        _require(
            not report["live"]["missing_live_ids"],
            "Accepted live Trace IDs are missing after drain",
        )
        _require(
            report["live"]["accepted"]
            and not report["live"]["send_errors"]
            and not report["live"]["send_timeouts"],
            "Live input was empty or encountered send failures",
        )
        _require(
            all(
                report["phases"][phase][metric]["sample_count"]
                for phase in MEASURED
                for metric in ("live_visibility", *PROBES)
            ),
            "At least one measurement phase lacks a successful live sample or read probe",
        )


SCHEMA_SQL = ", ".join(f"'{schema}'" for schema in SCHEMAS)
TABLE_SQL = f"""
    SELECT TABLE_SCHEMA, TABLE_NAME, COALESCE(DATA_LENGTH,0), COALESCE(INDEX_LENGTH,0)
    FROM information_schema.TABLES
    WHERE TABLE_SCHEMA IN ({SCHEMA_SQL}) AND TABLE_TYPE <> 'VIEW'
    ORDER BY TABLE_SCHEMA, TABLE_NAME
"""
TABLE_SPACE_METHODS = (
    "sql_table_space_occupy_bytes",
    "sql_table_space_required_bytes",
)
TABLE_SPACE_VIEW = "oceanbase.DBA_OB_TABLE_SPACE_USAGE"
TABLE_SPACE_SQL = f"""
    SELECT DATABASE_NAME, TABLE_NAME, COALESCE(SUM(OCCUPY_SIZE), 0),
           COALESCE(SUM(REQUIRED_SIZE), 0)
    FROM {TABLE_SPACE_VIEW}
    WHERE DATABASE_NAME IN ({SCHEMA_SQL})
    GROUP BY DATABASE_NAME, TABLE_NAME
    ORDER BY DATABASE_NAME, TABLE_NAME
"""
# Join physical replicas to named tables, including tablet-backed indexes.
# Each physical replica contributes once per table even if locations repeat it.
TABLET_SQL = (
    (
        "DBA_OB_TABLET_REPLICAS + DBA_OB_TABLE_LOCATIONS",
        f"""
        SELECT x.DATABASE_NAME, x.TABLE_NAME, SUM(r.DATA_SIZE), SUM(r.REQUIRED_SIZE)
        FROM (SELECT DISTINCT DATABASE_NAME, TABLE_NAME, TABLET_ID, LS_ID
              FROM oceanbase.DBA_OB_TABLE_LOCATIONS
              WHERE DATABASE_NAME IN ({SCHEMA_SQL})) x
        JOIN oceanbase.DBA_OB_TABLET_REPLICAS r
          ON x.TABLET_ID=r.TABLET_ID AND x.LS_ID=r.LS_ID
        GROUP BY x.DATABASE_NAME, x.TABLE_NAME
    """,
    ),
    (
        "CDB_OB_TABLET_REPLICAS + CDB_OB_TABLE_LOCATIONS",
        f"""
        SELECT x.DATABASE_NAME, x.TABLE_NAME, SUM(r.DATA_SIZE), SUM(r.REQUIRED_SIZE)
        FROM (SELECT DISTINCT DATABASE_NAME, TABLE_NAME, TABLET_ID, LS_ID, TENANT_ID
              FROM oceanbase.CDB_OB_TABLE_LOCATIONS
              WHERE DATABASE_NAME IN ({SCHEMA_SQL})) x
        JOIN oceanbase.CDB_OB_TABLET_REPLICAS r
          ON x.TABLET_ID=r.TABLET_ID AND x.LS_ID=r.LS_ID AND x.TENANT_ID=r.TENANT_ID
        WHERE x.TENANT_ID = EFFECTIVE_TENANT_ID()
        GROUP BY x.DATABASE_NAME, x.TABLE_NAME
    """,
    ),
    (
        "DBA_OB_TABLE_LOCATIONS + __all_virtual_tablet_meta_table",
        f"""
        SELECT x.DATABASE_NAME, x.TABLE_NAME, SUM(r.data_size), SUM(r.required_size)
        FROM (SELECT DISTINCT DATABASE_NAME, TABLE_NAME, TABLET_ID, LS_ID
              FROM oceanbase.DBA_OB_TABLE_LOCATIONS
              WHERE DATABASE_NAME IN ({SCHEMA_SQL})) x
        JOIN oceanbase.__all_virtual_tablet_meta_table r
          ON x.TABLET_ID=r.tablet_id AND x.LS_ID=r.ls_id
        WHERE r.tenant_id = EFFECTIVE_TENANT_ID()
        GROUP BY x.DATABASE_NAME, x.TABLE_NAME
    """,
    ),
)

TABLE_MGR_SQL = f"""
    SELECT x.DATABASE_NAME, x.TABLE_NAME, SUM(r.size)
    FROM (SELECT DISTINCT DATABASE_NAME, TABLE_NAME, TABLET_ID, LS_ID
          FROM oceanbase.DBA_OB_TABLE_LOCATIONS
          WHERE DATABASE_NAME IN ({SCHEMA_SQL})) x
    JOIN oceanbase.__all_virtual_table_mgr r
      ON x.TABLET_ID=r.tablet_id AND x.LS_ID=r.ls_id
    WHERE r.tenant_id = EFFECTIVE_TENANT_ID()
    GROUP BY x.DATABASE_NAME, x.TABLE_NAME
"""


def db_options():
    host = os.getenv("DB_HOST", "127.0.0.1")
    return (
        {"unix_socket": host}
        if host.startswith("/")
        else {"host": host, "port": int(os.getenv("DB_PORT", "2881"))}
    ) | {"user": os.getenv("DB_USER", "root"), "password": os.getenv("DB_PASSWORD", "")}


DOCKER_PYMYSQL_QUERY = """
import json
import sys

import pymysql

request = json.load(sys.stdin)
with pymysql.connect(**request["options"], connect_timeout=10) as db:
    with db.cursor() as cursor:
        cursor.execute(request["sql"])
        # SUM of an integer column can return Decimal. Preserve all digits.
        rows = cursor.fetchall() if cursor.description is not None else []
        json.dump(rows, sys.stdout, default=str)
"""


def mysql_option_value(value):
    escaped = str(value).translate(
        str.maketrans({"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"})
    )
    return f'"{escaped}"'


@contextmanager
def sql_query(config, *, autocommit=False):
    options = db_options()
    if config.storage_mode == "sql":
        with (
            connector.connect(
                **options, connection_timeout=10, autocommit=autocommit
            ) as db,
            db.cursor() as cursor,
        ):

            def query(sql):
                cursor.execute(sql)
                return cursor.fetchall() if cursor.with_rows else []

            yield query
        return

    _require(
        config.data_dir_container, "Docker seekdb SQL requires --data-dir-container"
    )
    docker = ["docker", "exec", "-i", config.data_dir_container]
    binary = os.getenv("BENCH_DOCKER_SQL_CLIENT")

    def run_sql(command, input_text):
        result = subprocess.run(
            docker + command,
            input=input_text,
            encoding="utf-8",
            capture_output=True,
            timeout=30,
            shell=False,
        )
        if result.returncode:
            raise ValidationFailure("Container SQL query failed")
        return result.stdout

    if binary:
        # The optional mysql client takes its credentials from a stdin option file.
        client_options = "[client]\n" + "".join(
            f"{('socket' if key == 'unix_socket' else key)}={mysql_option_value(value)}\n"
            for key, value in options.items()
        )

        def mysql_query(sql):
            stdout = run_sql(
                [
                    binary,
                    "--defaults-file=/dev/stdin",
                    "--batch",
                    "--raw",
                    "--skip-column-names",
                    *(
                        ["--init-command=SET SESSION autocommit=1"]
                        if autocommit
                        else []
                    ),
                    "-e",
                    sql,
                ],
                client_options,
            )
            return [line.split("\t") for line in stdout.splitlines()]

        yield mysql_query
        return

    if autocommit:
        options["autocommit"] = True

    def pymysql_query(sql):
        stdout = run_sql(
            ["/usr/local/bin/python3", "-c", DOCKER_PYMYSQL_QUERY],
            json.dumps({"options": options, "sql": sql}),
        )
        try:
            rows = json.loads(stdout)
        except ValueError:
            raise ValidationFailure(
                "Container SQL query returned invalid JSON"
            ) from None
        _require(
            isinstance(rows, list) and all(isinstance(row, list) for row in rows),
            "Container SQL query returned invalid rows",
        )
        return rows

    yield pymysql_query


def settled_storage_snapshot(config, *, final=False):
    freeze = config.minor_freeze and config.storage_mode in ("sql", "docker-seekdb")
    applied = False
    if freeze:
        try:
            with sql_query(config, autocommit=True) as query:
                query("ALTER SYSTEM MINOR FREEZE")
        except (connector.Error, ValidationFailure):
            pass
        else:
            applied = True
    if freeze or final:
        time.sleep(config.settle_seconds)
    return storage_snapshot(config), applied


def table_space_usage(query):
    try:
        rows = query(TABLE_SPACE_SQL)
    except (connector.Error, ValidationFailure):
        return {}
    if not rows:
        return {}
    occupied, required = {}, {}
    for schema, table, occupy_bytes, required_bytes in rows:
        name = f"{schema}.{table}"
        occupied[name] = int(occupy_bytes)
        required[name] = int(required_bytes)
    return {
        method: {
            "bytes": sum(tables.values()),
            "view": TABLE_SPACE_VIEW,
            "tables": tables,
        }
        for method, tables in zip(
            TABLE_SPACE_METHODS, (occupied, required), strict=True
        )
    }


def storage_snapshot(config):
    snapshot = {}
    if config.storage_mode != "none":
        with sql_query(config) as query:
            tables = {
                f"{schema}.{table}": {
                    "data_bytes": int(data),
                    "index_bytes": int(index),
                }
                for schema, table, data, index in query(TABLE_SQL)
            }
            _require(tables, "SQL storage inspection returned no tables")
            snapshot["sql_table_index_derived"] = {
                "bytes": sum(
                    row["data_bytes"] + row["index_bytes"] for row in tables.values()
                ),
                "tables": tables,
                "schemas_observed": sorted({name.split(".", 1)[0] for name in tables}),
            }
            snapshot.update(table_space_usage(query))
            for source, sql in TABLET_SQL:
                try:
                    tablets = {
                        f"{schema}.{table}": {
                            "data_bytes": int(data),
                            "required_bytes": int(required),
                        }
                        for schema, table, data, required in query(sql)
                        if data is not None
                        and required is not None
                        and "NULL" not in (data, required)
                    }
                except (connector.Error, ValidationFailure):
                    continue
                if tablets:
                    snapshot["sql_tablet_replicas"] = {
                        "bytes": sum(row["required_bytes"] for row in tablets.values()),
                        "view": source,
                        "tables": tablets,
                        "tables_without_tablet_rows": sorted(
                            tables.keys() - tablets.keys()
                        ),
                    }
                    break
            if "sql_tablet_replicas" not in snapshot:
                try:
                    objects = {
                        f"{schema}.{table}": int(size)
                        for schema, table, size in query(TABLE_MGR_SQL)
                        if size not in (None, "NULL")
                    }
                except (connector.Error, ValidationFailure):
                    objects = {}
                if objects:
                    snapshot["sql_table_mgr"] = {
                        "bytes": sum(objects.values()),
                        "view": "DBA_OB_TABLE_LOCATIONS + __all_virtual_table_mgr",
                        "tables": objects,
                        "tables_without_tablet_rows": sorted(
                            tables.keys() - objects.keys()
                        ),
                    }
            snapshot["sql_table_index_derived"]["tablet_view_available"] = (
                "sql_tablet_replicas" in snapshot or "sql_table_mgr" in snapshot
            )
    if config.data_dir_paths:
        paths = config.data_dir_paths.split(",")
        _require(
            config.data_dir_container
            and len(set(paths)) == len(paths)
            and all(path.startswith("/") for path in paths)
            and not any(
                p.startswith(q.rstrip("/") + "/")
                for p in paths
                for q in paths
                if p != q
            ),
            "On-disk inspection requires a container and distinct, non-overlapping absolute paths",
        )
        result = subprocess.run(
            ["docker", "exec", config.data_dir_container, "du", "-sb", "--", *paths],
            capture_output=True,
            text=True,
            timeout=60,
            shell=False,
        )
        _require(result.returncode == 0, "Container data-directory inspection failed")
        sizes = {
            path: int(size)
            for size, path in (
                line.split("\t", 1) for line in result.stdout.splitlines()
            )
        }
        _require(
            sizes.keys() == set(paths),
            "Container data-directory inspection returned incomplete results",
        )
        snapshot["on_disk"] = {"bytes": sum(sizes.values()), "paths": sizes}
    return snapshot


def storage_compatible(first, second):
    return (
        all(
            first.get(field) == second.get(field)
            for field in ("view", "schemas_observed")
        )
        and first.get("paths", {}).keys() == second.get("paths", {}).keys()
    )


def storage_delta(before, after):
    result = {}
    for method in sorted(before.keys() | after.keys()):
        first, second = before.get(method), after.get(method)
        result[method] = {
            "before": first,
            "after": second,
            "raw_delta_bytes": second["bytes"] - first["bytes"]
            if first is not None
            and second is not None
            and storage_compatible(first, second)
            else None,
        }
    return result


class FrozenReconciliation:
    """Bind the existing strict reconciliation to the benchmark's read window."""

    def __init__(self, api, manifest):
        self.api = api
        self.read_window = bounds(
            manifest["window_from"], manifest["window_to"], extend_days=1
        )

    def detail(self, trace_id, *_legacy_bounds):
        return self.api.detail(trace_id, *self.read_window)

    def request(self, *args, **kwargs):
        return self.api.request(*args, **kwargs)

    def verified(self, job):
        return self.api.verified(job)


def wait_for_ready(config):
    deadline = time.monotonic() + config.restart_ready_timeout_seconds
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            response = requests.get(
                config.base_url.rstrip("/") + "/api/v1/ready",
                timeout=min(remaining, config.request_timeout_seconds),
                allow_redirects=False,
            )
            if response.status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(max(0, min(config.job_poll_seconds, deadline - time.monotonic())))
    raise ValidationFailure("Backend did not become ready after restart")


def restart_replay(config, report):
    workload = build_concurrent_workload_datasets(
        config.scale, window_from=config.window_from, project_id=config.project_id
    )
    with ExitStack() as stack:
        origin = stack.enter_context(fixture_source(config, workload))
        manifest = workload.manifest(origin, config.agent_uuid)
        report["manifest"] = manifest
        write_json(config.out_dir / "manifest.json", manifest, config)
        api = new_api(stack, config)
        job, readiness = api.ready_job(workload, origin)
        first = report["interrupted_import"] = {
            "job_uuid": job.rsplit("/", 1)[-1],
            "readiness": readiness,
        }
        started = time.monotonic()
        api.request(job + "/start", {})
        interrupt, _ = wait_for_job(
            api, job, config, started, first, manifest, interrupt=True
        )
        first["interrupted_at"] = {
            "state": interrupt["state"],
            "delivery_breakdown": interrupt["delivery_breakdown"],
        }
        result = subprocess.run(
            shlex.split(config.restart_cmd),
            shell=False,
            timeout=config.restart_ready_timeout_seconds,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        first["restart_exit_code"] = result.returncode
        _require(result.returncode == 0, "Restart command failed")
        wait_for_ready(config)
        api = new_api(stack, config)
        wait_for_job(api, job, config, started, first, manifest)
        _reconcile(
            FrozenReconciliation(api, manifest), job, first, manifest, replay=False
        )
        first["passed"] = True

        job, _ = api.ready_job(workload, origin)
        replay = report["replay"] = {"job_uuid": job.rsplit("/", 1)[-1]}
        _require(
            replay["job_uuid"] != first["job_uuid"], "Replay did not create a new job"
        )
        started = time.monotonic()
        api.request(job + "/start", {})
        wait_for_job(api, job, config, started, replay, manifest)
        _reconcile(
            FrozenReconciliation(api, manifest), job, replay, manifest, replay=True
        )
        replay["passed"] = True


def read_root_status(detail):
    root_id = detail["semantics"]["rootObservationId"]
    root = next((span for span in detail["spans"] if span["span_id"] == root_id), None)
    _require(root is not None, "Trace detail omitted the root span")
    return str((root.get("status") or {}).get("code", 0)).upper()


def check_compare(api, manifest):
    sample = manifest["high_token_error_session"]
    history = bounds(manifest["window_from"], manifest["window_to"], extend_days=1)
    traces = []
    for side, tokens in (("error", 6200), ("compare", 5300)):
        trace_id = sample[f"{side}_mapped_trace_id"]
        detail = api.detail(trace_id, *history)
        _require(
            detail.get("traceId") == trace_id
            and detail.get("sessionId") == sample["mapped_session_id"]
            and detail["semantics"]["usage"]["total"] == tokens,
            "Trace Compare side does not match expected ID, Session and usage",
        )
        raw_status = read_root_status(detail)
        expected = (
            {"2", "ERROR", "STATUS_CODE_ERROR"}
            if side == "error"
            else {
                "0",
                "UNSET",
                "STATUS_CODE_UNSET",
                "1",
                "OK",
                "STATUS_CODE_OK",
            }
        )
        # Langfuse DEFAULT is emitted as OTLP UNSET. Require the canonical
        # successful case without treating the raw field as an explicit OTLP OK.
        _require(
            raw_status in expected, "Trace Compare side has unexpected root status"
        )
        if side == "error":
            _require(
                any(
                    span["span_id"] == sample["failing_tool_mapped_span_id"]
                    and span["name"] == sample["failing_tool_name"]
                    for span in detail["spans"]
                ),
                "Expected failing tool span is missing from the error Trace",
            )
        traces.append(
            {
                "trace_id": trace_id,
                "known_tokens": tokens,
                "root_otlp_status": raw_status,
                "status": "error" if side == "error" else "ok",
            }
        )
    return traces


def tool_diagnoser(api, config):
    prefix = api.space + "/diagnose"
    params = {"agent_uuid": config.agent_uuid}

    def find():
        options = api.request(prefix + "/runs/options", params=params)
        return next(
            (
                item
                for item in options["diagnosers"]
                if (
                    item.get("executor") == "tool_success"
                    or item.get("builtin_key") == "tool_success"
                )
                and item.get("mode") == "rule"
                and item.get("selectable") is True
            ),
            None,
        )

    diagnoser = find()
    if not diagnoser and config.agentlens_url:
        _require(
            config.agentlens_token, "Direct AgentLens synchronization requires a token"
        )
        # Tool Execution Results is a common Rule. The similarly named
        # sync-core-builtins route installs LLM presets instead.
        result = requests.post(
            config.agentlens_url.rstrip("/")
            + "/api/v1/diagnosers/sync-common-builtins",
            json={"space_uuid": config.space_uuid, "agent_uuid": config.agent_uuid},
            headers={"x-antmonitor-token": config.agentlens_token},
            timeout=config.request_timeout_seconds,
            allow_redirects=False,
        )
        _require(
            result.status_code == 200, "AgentLens common Rule synchronization failed"
        )
        diagnoser = find()
    _require(
        diagnoser is not None,
        "Tool Execution Results Rule is unavailable; provision it or supply AgentLens synchronization credentials",
    )
    return diagnoser["uuid"]


def verify_diagnosis(config, report):
    manifest = load_manifest(config.manifest_json, config.agent_uuid)
    sample = manifest["high_token_error_session"]
    with ExitStack() as stack:
        api = new_api(stack, config)
        row = api.session_row(
            sample["mapped_session_id"],
            *bounds(manifest["window_from"], manifest["window_to"]),
            min_total_tokens=10000,
            session_status="error",
        )
        _require(
            row["total_tokens"] == sample["expected_known_tokens"] == 11500
            and row["session_status"] == "error",
            "High-token error Session has unexpected token total or status",
        )
        report["high_token_session"] = {
            key: row[key] for key in ("session_id", "total_tokens", "session_status")
        }
        report["trace_compare"] = check_compare(api, manifest)
        diagnoser = tool_diagnoser(api, config)
        scope = {"agent_uuid": config.agent_uuid}
        prefix = api.space + "/diagnose"
        trace_id = sample["error_mapped_trace_id"]
        intent = {
            "request_id": str(uuid4()),
            "trace_ids": [trace_id],
            "diagnoser_uuid": diagnoser,
        }
        deadline = time.monotonic() + config.timeout_seconds
        task_uuid = None
        while time.monotonic() < deadline:
            submitted = api.request(prefix + "/runs", intent, params=scope)
            if submitted["state"] == "accepted":
                task_uuid = submitted["task_uuid"]
                break
            _require(
                submitted["state"] == "provisioning", "Diagnosis Run was not accepted"
            )
            time.sleep(
                min(
                    submitted["retry_after_seconds"],
                    max(0, deadline - time.monotonic()),
                )
            )
        _require(task_uuid, "Diagnosis Run provisioning timed out")
        task_path = prefix + "/tasks/" + task_uuid
        while time.monotonic() < deadline:
            task = api.request(task_path, params=scope)
            if task["status"] == "succeeded":
                break
            _require(
                task["status"] not in {"failed", "canceled"},
                "Diagnosis task did not succeed",
            )
            time.sleep(
                min(config.job_poll_seconds, max(0, deadline - time.monotonic()))
            )
        else:
            raise ValidationFailure("Diagnosis task timed out")
        record_query = {
            **scope,
            "task_uuid": task_uuid,
            "job_uuid": submitted["job_uuid"],
        }
        # AgentLens publishes diagnosis records asynchronously after task success.
        while time.monotonic() < deadline:
            page = api.request(prefix + "/records", params=record_query)
            if page["items"]:
                break
            time.sleep(
                min(config.job_poll_seconds, max(0, deadline - time.monotonic()))
            )
        else:
            raise ValidationFailure(
                "Diagnosis record did not become available before the deadline"
            )

        expected_span = sample["failing_tool_mapped_span_id"]
        for item in page["items"]:
            record = api.request(prefix + "/records/" + item["uuid"], params=scope)
            if record["target_id"] != trace_id:
                continue
            for metric in record["metrics"]:
                evidence = metric.get("evidence") or {}
                if any(
                    finding.get(id_key) == expected_span
                    for collection, id_key in (
                        ("bad_spans", "span_id"),
                        ("findings", "source_span_id"),
                    )
                    for finding in evidence.get(collection, [])
                ):
                    report["diagnosis"] = {
                        "task_uuid": task_uuid,
                        "trace_id": trace_id,
                        "failing_span_id": expected_span,
                        "failing_tool_name": sample["failing_tool_name"],
                    }
                    return
        raise ValidationFailure(
            "Tool Execution Results did not identify the expected failing Span ID"
        )


UI_FIELDS = (
    "passed",
    "stage",
    "time_to_first_verified_render_seconds",
    "first_open_link_target",
    "job_state_at_render",
    "delivery_breakdown_at_render",
    "later_batches_pending_at_render",
    "reopen_from_results_passed",
    "reopen_link_target",
    "high_token_session_found",
    "diagnosis_identified_failing_span",
    "trace_compare_rendered",
    "start_clicked",
)


def read_ui(path):
    data = json.loads(path.read_text())
    _require(isinstance(data, dict), "Invalid UI result")
    if not isinstance(data.get("stage"), str):
        data["stage"] = None
    return {key: data.get(key) for key in UI_FIELDS}


def sensitive_key(key):
    normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
    return SENSITIVE_KEY.search(normalized)


def redact(value, secrets=(), *, in_storage=False, table_names=False):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            schema, _, table = key.partition(".")
            # Qualified names are SQL identifiers in storage breakdowns.
            table_measurement = (
                table_names
                and schema in SCHEMAS
                and bool(table)
                and isinstance(item, (int, dict))
            )
            output_key = key if table_measurement else redact(key, secrets)
            result[output_key] = (
                REDACTED
                if sensitive_key(key) and not table_measurement
                else redact(
                    item,
                    secrets,
                    in_storage=in_storage or key == "storage",
                    table_names=in_storage and key == "tables",
                )
            )
        return result
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, REDACTED)
        value = re.sub(r"(?i)\b(?:bearer|basic)\s+[a-z0-9._~+/-]+=*", REDACTED, value)
        value = re.sub(r"(?i)([a-z][a-z0-9+.-]*://)[^/\s@]+@", r"\1[redacted]@", value)
        return SECRET_ASSIGNMENT.sub(REDACTED, value)
    return value


def known_secrets(config):
    values = {
        value
        for key, value in os.environ.items()
        if sensitive_key(key) and len(value) >= 6
    }
    for key in ("auth_token", "password", "ingest_token", "agentlens_token"):
        if value := getattr(config, key, None):
            values.add(value)
    for key in ("on_job_ready_cmd", "restart_cmd"):
        if not (command := getattr(config, key, None)):
            continue
        try:
            words = shlex.split(command)
        except ValueError:
            continue
        for index, word in enumerate(words):
            option, separator, value = word.partition("=")
            if sensitive_key(option):
                if separator and value:
                    values.add(value)
                elif index + 1 < len(words):
                    values.add(words[index + 1])
    values.update(("pk-lf-alpha", "sk-lf-alpha"))
    values.add(base64.b64encode(b"pk-lf-alpha:sk-lf-alpha").decode())
    escaped = {
        variant
        for value in values
        for variant in (value, quote(value, safe=""), quote_plus(value))
    }
    return sorted(escaped, key=lambda value: (-len(value), value))


def write_json(path, data, config):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(redact(data, known_secrets(config)), indent=2, allow_nan=False)
        + "\n"
    )


PROBE_COUNT_BUDGETS = {
    f"{probe}_during_{kind}": (probe, kind)
    for probe in PROBES
    for kind in ("errors", "timeouts")
}
BUDGET_KEYS = (
    "first_open_ui_seconds",
    "live_visibility_during_p95_ms",
    "live_visibility_delta_p95_ms",
    "session_filter_during_p95_ms",
    "session_filter_delta_p95_ms",
    "trace_detail_during_p95_ms",
    "trace_detail_delta_p95_ms",
    *PROBE_COUNT_BUDGETS,
    "drain_seconds",
    "missing_live_ids",
)


def evaluate_budgets(concurrent, ui, budgets):
    _require(set(budgets) <= set(BUDGET_KEYS), "Budget file contains an unknown metric")
    _require(
        budgets.get("missing_live_ids", 0) == 0, "Missing live IDs budget must be zero"
    )
    limits = budgets | {"missing_live_ids": 0}
    values = {
        "first_open_ui_seconds": (ui or {}).get(
            "time_to_first_verified_render_seconds"
        ),
        "drain_seconds": concurrent.get("drain_seconds"),
        "missing_live_ids": (
            len(concurrent["live"]["missing_live_ids"])
            if "live" in concurrent
            else None
        ),
    }
    during = concurrent.get("phases", {}).get("during", {})
    for name in ("live_visibility", *PROBES):
        values[f"{name}_during_p95_ms"] = during.get(name, {}).get("p95")
        values[f"{name}_delta_p95_ms"] = during.get(name, {}).get(
            "delta_p95_ms_from_before"
        )
    for key, (probe, kind) in PROBE_COUNT_BUDGETS.items():
        values[key] = during.get(probe, {}).get(kind)
    results = {}
    for key in BUDGET_KEYS:
        limit, actual = limits.get(key), values[key]
        if key in limits:
            _require(
                type(limit) in (int, float) and math.isfinite(limit),
                "Budget limits must be finite numbers",
            )
            if key in PROBE_COUNT_BUDGETS:
                _require(
                    type(limit) is int and limit >= 0,
                    "Probe error and timeout limits must be nonnegative integers",
                )
        passed = (
            type(actual) in (int, float) and math.isfinite(actual) and actual <= limit
            if limit is not None
            else None
        )
        results[key] = {
            "actual": actual,
            "limit": limit,
            "status": "not_configured"
            if limit is None
            else ("pass" if passed else "unmet"),
        }
    return results


def table_storage_deltas(row):
    if row.get("raw_delta_bytes") is None:
        return {}
    before, after = row["before"]["tables"], row["after"]["tables"]
    return {
        table: after.get(table, 0) - before.get(table, 0)
        for table in before.keys() | after.keys()
    }


def compare_storage(concurrent, control, *, matched=True):
    first = concurrent.get("storage", {})
    second = (control or {}).get("storage", {})
    result = {}
    metadata = {
        "minor_freeze_requested",
        "minor_freeze_applied",
        "minor_freeze_by_snapshot",
    }
    for method in sorted((first.keys() | second.keys()) - metadata):
        first_row = first.get(method, {})
        second_row = second.get(method, {})
        main = first_row.get("raw_delta_bytes")
        baseline = second_row.get("raw_delta_bytes")
        paired = (
            matched
            and main is not None
            and baseline is not None
            and storage_compatible(first_row["before"], second_row["before"])
        )
        result[method] = {
            "concurrent_raw_delta_bytes": main,
            "control_raw_delta_bytes": baseline,
            "incremental_historical_bytes": main - baseline if paired else None,
        }
        if method in TABLE_SPACE_METHODS:
            main_tables = table_storage_deltas(first_row)
            baseline_tables = table_storage_deltas(second_row)
            result[method]["tables"] = {
                table: {
                    "concurrent_raw_delta_bytes": main_tables.get(table, 0)
                    if main is not None
                    else None,
                    "control_raw_delta_bytes": baseline_tables.get(table, 0)
                    if baseline is not None
                    else None,
                    "incremental_historical_bytes": main_tables.get(table, 0)
                    - baseline_tables.get(table, 0)
                    if paired
                    else None,
                }
                for table in sorted(main_tables.keys() | baseline_tables.keys())
            }
    return result


def compare_control(concurrent, control):
    if control is None:
        return None
    keys = (
        "space_uuid",
        "agent_uuid",
        "agent_product",
        "agent_product_filter",
        "live_rps",
        "probe_rps",
        "visibility_poll_seconds",
        "warmup_seconds",
        "request_timeout_seconds",
        "before_seconds",
        "after_seconds",
        "drain_seconds",
        "settle_seconds",
    )
    primary_params = concurrent.get("parameters", {})
    control_params = control.get("parameters", {})
    mismatches = [
        key for key in keys if primary_params.get(key) != control_params.get(key)
    ]
    if primary_params.get("minor_freeze", False) != control_params.get(
        "minor_freeze", False
    ):
        mismatches.append("minor_freeze")
    primary_during = (
        concurrent.get("phases", {}).get("during", {}).get("duration_seconds")
    )
    control_during = control.get("phases", {}).get("during", {}).get("duration_seconds")
    if (
        primary_during is None
        or control_during is None
        or abs(primary_during - control_during) > 0.1
    ):
        mismatches.append("during_duration_seconds")
    if concurrent.get("manifest", {}).get("dataset_sha256") != control.get(
        "manifest", {}
    ).get("dataset_sha256"):
        mismatches.append("dataset_sha256")
    if control.get("mode") != "live-only-control":
        mismatches.append("control_mode")
    return {"matched": not mismatches, "mismatches": mismatches}


def summarize(
    concurrent, control=None, restart=None, diagnosis=None, ui=None, budgets=None
):
    if ui is None:
        ui = (concurrent.get("ui") or {}).get("result")
    budgets = evaluate_budgets(concurrent, ui, budgets or {})
    match = compare_control(concurrent, control)
    storage = compare_storage(
        concurrent, control, matched=bool(match and match["matched"])
    )
    return {
        "passed": concurrent.get("passed") is True
        and all(
            report.get("passed") is True
            for report in (control, restart, diagnosis, ui)
            if report is not None
        )
        and all(row["status"] != "unmet" for row in budgets.values())
        and (match is None or match["matched"]),
        "manifest": concurrent.get("manifest"),
        "environment": concurrent.get("environment"),
        "parameters": concurrent.get("parameters"),
        "job": concurrent.get("job"),
        "phases": concurrent.get("phases", {}),
        "control_phases": (control or {}).get("phases", {}),
        "live": concurrent.get("live"),
        "drain_seconds": concurrent.get("drain_seconds"),
        "control_match": match,
        "storage": storage,
        "ui": ui,
        "restart_replay": restart,
        "diagnosis": diagnosis,
        "budgets": budgets,
    }


def markdown_summary(summary):
    def value(item):
        return "—" if item is None else str(item)

    def p95_rows(phases):
        return "; ".join(
            f"{name} "
            + "/".join(
                value(phases.get(phase, {}).get(name, {}).get("p95"))
                for phase in MEASURED
            )
            + " ms (during/after Δ "
            + "/".join(
                value(
                    phases.get(phase, {}).get(name, {}).get("delta_p95_ms_from_before")
                )
                for phase in ("during", "after")
            )
            + " ms)"
            for name in ("live_visibility", *PROBES)
        )

    live = summary["live"] or {}
    failures = "; ".join(
        f"{phase} "
        + ", ".join(
            f"{name}={metrics.get(name, {}).get('errors', 0)} errors/{metrics.get(name, {}).get('timeouts', 0)} timeouts"
            for name in PROBES
        )
        for phase, metrics in summary["phases"].items()
        if phase in MEASURED
    )
    storage = (
        "<br>".join(
            f"{method} {value(row['concurrent_raw_delta_bytes'])} / {value(row['control_raw_delta_bytes'])} / {value(row['incremental_historical_bytes'])} bytes"
            for method, row in summary["storage"].items()
        )
        or "—"
    )
    control = summary["control_match"]
    drain = summary["drain_seconds"]
    missing = live.get("missing_live_ids")
    ui = summary["ui"] or {}
    lines = [
        "# RFC 0005 concurrent workload",
        "",
        f"Overall: **{'pass' if summary['passed'] else 'unmet'}**",
        "",
        "| Measurement | Evidence |",
        "|---|---|",
        f"| Live visibility and reads | Before/during/after p95: {p95_rows(summary['phases'])}. {failures}. "
        f"Live send errors/timeouts {value(live.get('send_errors'))}/{value(live.get('send_timeouts'))}; "
        f"visibility poll errors/timeouts {value(live.get('poll_errors'))}/{value(live.get('poll_timeouts'))}. |",
        f"| Drain | {value(drain)} s; {value(len(missing) if missing is not None else None)} missing live IDs. |",
        f"| Storage | Concurrent raw Δ / control raw Δ / incremental historical bytes<br>{storage} |",
        f"| First historical Trace open | {value(ui.get('time_to_first_verified_render_seconds'))} s; "
        f"later batches pending {value(ui.get('later_batches_pending_at_render'))}; "
        f"reopened from Results {value(ui.get('reopen_from_results_passed'))}. |",
    ]
    for key, label in (
        ("restart_replay", "Restart and replay"),
        ("diagnosis", "Diagnosis and Compare"),
    ):
        if summary[key] is not None:
            lines.append(
                f"| {label} | {'pass' if summary[key].get('passed') is True else 'unmet'} |"
            )
    if control:
        lines.extend(
            [
                "",
                "Control p95 (before/during/after): "
                + p95_rows(summary["control_phases"]),
                "Control settings: "
                + (
                    "matched"
                    if control["matched"]
                    else ", ".join(control["mismatches"])
                ),
            ]
        )
    lines.extend(
        [
            "",
            "## Numeric budgets",
            "",
            "| Metric | Observed | Maximum | Result |",
            "|---|---:|---:|---|",
            *(
                f"| {key} | {value(row['actual'])} | {value(row['limit'])} | {row['status']} |"
                for key, row in summary["budgets"].items()
            ),
        ]
    )
    return "\n".join(lines) + "\n"


def positive(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("expected a finite positive number")
    return number


def nonnegative(value):
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("expected a finite nonnegative number")
    return number


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("expected an integer of at least 1")
    return number


class BenchmarkArgumentParser(argparse.ArgumentParser):
    def error(self, _message):
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid benchmark arguments. See --help.\n")


def parser_for_benchmark():
    parser = BenchmarkArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    manifest = commands.add_parser("manifest", help="Build the frozen manifest offline")
    run = commands.add_parser(
        "run", help="Measure live traffic during an import or matched idle control"
    )
    restart = commands.add_parser(
        "restart-replay", help="Interrupt, resume and reconcile a new replay"
    )
    diagnosis = commands.add_parser(
        "verify-diagnosis",
        help="Verify high-token Session, diagnosis and Compare inputs",
    )
    summary = commands.add_parser(
        "summarize", help="Compare settled storage and evaluate numeric budgets"
    )
    for command in (run, restart, diagnosis):
        command.add_argument("--base-url", required=True)
        command.add_argument("--space-uuid", required=True)
        command.add_argument("--agent-uuid", required=True)
        command.add_argument("--agent-product")
        auth = command.add_mutually_exclusive_group()
        auth.add_argument("--auth-token")
        auth.add_argument("--username", "--email", dest="username")
        command.add_argument("--password")
        command.add_argument("--request-timeout-seconds", type=positive, default=10)
        command.add_argument("--timeout-seconds", type=positive, default=1800)
        command.add_argument("--job-poll-seconds", type=positive, default=0.5)
        command.add_argument("--out-dir", type=Path, required=True)
    for command in (manifest, run, restart):
        command.add_argument("--window-from", default=zulu(WINDOW_FROM))
        command.add_argument("--scale", type=positive_int, default=12)
        command.add_argument("--project-id", default=DEFAULT_PROJECT_ALPHA_ID)
    for command in (run, restart):
        command.add_argument("--bind-host", default="127.0.0.1")
        command.add_argument("--advertise-host")
        command.add_argument("--port", type=int, default=0)
    manifest.add_argument("--agent-uuid", default=DEFAULT_AGENT_UUID)
    manifest.add_argument("--origin", default=DEFAULT_ORIGIN)
    manifest.add_argument("--out", type=Path)
    run.add_argument(
        "--origin",
        default=DEFAULT_ORIGIN,
        help="Manifest namespace for a live-only control",
    )
    run.add_argument(
        "--mode", choices=("concurrent", "live-only-control"), default="concurrent"
    )
    run.add_argument("--otlp-url", required=True, help="Full OTLP/HTTP traces URL")
    run.add_argument("--ingest-token")
    run.add_argument("--agent-product-filter")
    for name, default in (
        ("warmup-seconds", 10),
        ("before-seconds", 30),
        ("control-during-seconds", 30),
        ("after-seconds", 30),
        ("live-rps", 1.0),
        ("probe-rps", 1.0),
        ("visibility-poll-seconds", 0.25),
        ("baseline-timeout-seconds", 60),
        ("drain-seconds", 120),
        ("settle-seconds", 10),
    ):
        run.add_argument(
            "--" + name,
            type=nonnegative
            if name in {"warmup-seconds", "settle-seconds"}
            else positive,
            default=default,
        )
    run.add_argument("--on-job-ready-cmd")
    run.add_argument("--ui-result-json", type=Path)
    run.add_argument(
        "--storage-mode", choices=("none", "sql", "docker-seekdb"), default="none"
    )
    run.add_argument(
        "--minor-freeze",
        action="store_true",
        help="Request a minor freeze and settle before each SQL storage snapshot",
    )
    run.add_argument("--data-dir-container")
    run.add_argument("--data-dir-paths")
    run.add_argument(
        "--evidence-json",
        type=Path,
        help="Deployment versions, resource limits, and configured pace or batch size",
    )
    restart.add_argument("--restart-cmd", required=True)
    restart.add_argument("--interrupt-after-verified", type=positive_int, default=1)
    restart.add_argument("--restart-ready-timeout-seconds", type=positive, default=180)
    diagnosis.add_argument("--manifest-json", type=Path, required=True)
    diagnosis.add_argument("--agentlens-url")
    diagnosis.add_argument("--agentlens-token")
    for label in (
        "concurrent",
        "control",
        "restart-replay",
        "diagnosis",
        "ui",
        "budgets",
    ):
        summary.add_argument(
            "--" + label + "-json", type=Path, required=label == "concurrent"
        )
    summary.add_argument("--out-dir", type=Path, required=True)
    return parser


def safe_error(exc):
    return str(exc) if isinstance(exc, ValidationFailure) else type(exc).__name__


def run_cli(config):
    handlers = {
        "run": run_concurrent,
        "restart-replay": restart_replay,
        "verify-diagnosis": verify_diagnosis,
    }
    if config.command == "manifest":
        workload = build_concurrent_workload_datasets(
            config.scale, window_from=config.window_from, project_id=config.project_id
        )
        result = workload.manifest(config.origin, config.agent_uuid)
        if config.out:
            write_json(config.out, result, config)
        return result, 0
    if config.command == "summarize":

        def read(path):
            return json.loads(path.read_text()) if path else None

        result = summarize(
            read(config.concurrent_json),
            read(config.control_json),
            read(config.restart_replay_json),
            read(config.diagnosis_json),
            read_ui(config.ui_json) if config.ui_json else None,
            read(config.budgets_json),
        )
        write_json(config.out_dir / "summary.json", result, config)
        clean = redact(result, known_secrets(config))
        (config.out_dir / "summary.md").write_text(
            redact(markdown_summary(clean), known_secrets(config))
        )
        return result, 0 if result["passed"] else 1

    config.auth_token = config.auth_token or (
        None if config.username else os.getenv("BENCH_AUTH_TOKEN")
    )
    config.username = config.username or os.getenv("BENCH_EMAIL")
    config.password = config.password or os.getenv("BENCH_PASSWORD")
    report = {"command": config.command, "started_at": _utc_now(), "passed": False}
    try:
        if config.command == "run":
            config.ingest_token = config.ingest_token or os.getenv("BENCH_INGEST_TOKEN")
            _require(config.ingest_token, "Live ingress requires an ingest token")
        elif config.command == "verify-diagnosis":
            config.agentlens_token = config.agentlens_token or os.getenv(
                "BENCH_AGENTLENS_TOKEN"
            )
        handlers[config.command](config, report)
        report["passed"] = True
    except Exception as exc:
        report["error"] = safe_error(exc)
    report["ended_at"] = _utc_now()
    filename = (
        ("concurrent" if config.mode == "concurrent" else "control")
        if config.command == "run"
        else ("diagnosis" if config.command == "verify-diagnosis" else config.command)
    )
    write_json(config.out_dir / (filename + ".json"), report, config)
    return report, 0 if report["passed"] else 1


def main(argv=None):
    # argparse includes offending input in some default errors.
    parser = parser_for_benchmark()
    config = parser.parse_args(argv)
    try:
        result, status = run_cli(config)
    except Exception as exc:
        result, status = {"passed": False, "error": safe_error(exc)}, 1
    print(json.dumps(redact(result, known_secrets(config)), indent=2, allow_nan=False))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
