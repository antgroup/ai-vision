"""Exercise a running AI Vision stack using a synthetic self-hosted Langfuse source."""

from __future__ import annotations

import argparse
import json
import math
import os
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import Any

import requests
from mysql import connector
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)

from ..contracts import DELIVERY_STATE_VALUES
from ..id_mapping import canonicalize_source_origin
from .langfuse_v3_sample import (
    DEFAULT_AGENT_UUID,
    DEFAULT_ORIGIN,
    PRIMARY_WINDOW_FROM,
    PRIMARY_WINDOW_TO,
    build_expected_manifest,
    build_langfuse_v3_sample_dataset,
)
from .langfuse_v3_server import LocalLangfuseV3Server, ProjectDataset

Json = dict[str, Any]
TERMINAL = {"completed", "completed_with_errors", "failed", "cancelled", "closed"}
ZERO = "trace_without_observations"


def _in_window(row):
    return (
        PRIMARY_WINDOW_FROM
        <= datetime.fromisoformat(row["timestamp"])
        < PRIMARY_WINDOW_TO
    )


@dataclass
class ValidationDatasets:
    alpha: ProjectDataset
    beta: ProjectDataset
    control: ProjectDataset
    delay_seconds: float

    def manifest(self, origin=DEFAULT_ORIGIN, agent_uuid=DEFAULT_AGENT_UUID) -> Json:
        # Bind the namespace only after the server has selected its port.
        primary = replace(
            self.alpha, traces=[t for t in self.alpha.traces if _in_window(t)]
        )
        manifest = build_expected_manifest(
            origin=origin,
            project_id=primary.project_id,
            agent_uuid=agent_uuid,
            dataset=primary,
        )
        traces = manifest["traces"]
        delivered = {t["source_trace_id"] for t in traces if t["observation_count"]}
        manifest["scores_left_behind"] = sum(
            _in_window(s) and s["traceId"] in delivered for s in primary.scores
        )
        manifest["known_total_tokens"] = sum(
            t["known_total_tokens"] or 0 for t in traces
        )
        manifest["zero_observation_traces"] = [
            t["source_trace_id"] for t in traces if not t["observation_count"]
        ]
        manifest["missing_usage_traces"] = [
            o["traceId"]
            for o in primary.observations
            if o["traceId"] in delivered
            and o["type"] in {"GENERATION", "EMBEDDING"}
            and not o.get("usageDetails")
        ]
        return manifest


def build_scaled_validation_datasets(
    scale: int = 1, *, delay_seconds: float = 1.0
) -> ValidationDatasets:
    if scale < 1 or delay_seconds < 0 or not math.isfinite(delay_seconds):
        raise ValueError("Invalid scale or delay")
    alpha, beta = build_langfuse_v3_sample_dataset()
    primary = [row for row in alpha.traces if _in_window(row)]
    ids = {row["id"] for row in primary}
    observations = [row for row in alpha.observations if row["traceId"] in ids]
    scores = [row for row in alpha.scores if _in_window(row)]
    for i in range(1, scale):
        suffix = f"::rep-{i:03d}"
        for rows, target in (
            (primary, alpha.traces),
            (observations, alpha.observations),
            (scores, alpha.scores),
        ):
            for row in rows:
                clone = row.copy()
                for key in ("id", "traceId", "parentObservationId", "sessionId"):
                    if clone.get(key):
                        clone[key] += suffix
                target.append(clone)

    control = ProjectDataset(
        "proj-control-v3", "Control", "pk-lf-control", "sk-lf-control"
    )
    for i in range(3):
        trace_id = f"control-{i}"
        control.traces.append(dict(beta.traces[0], id=trace_id))
        control.observations.append(
            dict(beta.observations[0], traceId=trace_id, id=f"obs-{i}")
        )
    return ValidationDatasets(alpha, beta, control, delay_seconds)


class _ValidationServer(LocalLangfuseV3Server):
    def __init__(self, datasets, **kwargs):
        self.delay = datasets.delay_seconds
        self.control_ids = {t["id"] for t in datasets.control.traces}
        self.fetch_started = threading.Event()
        super().__init__([datasets.alpha, datasets.beta, datasets.control], **kwargs)

    def _match_fault(self, path, query):
        # A 200 FaultRule replaces the response. Delay only actual control fetches,
        # keeping normal authentication, filtering and pagination intact.
        if (
            path == "/api/public/observations"
            and query.get("traceId", [None])[0] in self.control_ids
        ):
            self.fetch_started.set()
            time.sleep(self.delay)
        return super()._match_fault(path, query)


def _utc_now():
    return datetime.now(UTC).isoformat()


class ValidationFailure(Exception):
    """Only locally generated diagnostics may be included in the report."""


def _require(condition, message):
    if not condition:
        raise ValidationFailure(message)


class LiveOtlpProducer:
    """Send independently of readback so slow queries do not throttle writes."""

    def __init__(
        self,
        otlp_url: str,
        ingest_token: str,
        *,
        space_uuid: str,
        agent_uuid: str,
        agent_product_filter: str | None = None,
        live_rps: float = 1.0,
        timeout: float = 10,
    ):
        if not math.isfinite(live_rps) or live_rps <= 0:
            raise ValueError("Invalid live request rate")
        self.agent_product_filter = agent_product_filter
        self.url = otlp_url
        self.headers = {
            "Authorization": f"Bearer {ingest_token}",
            "Content-Type": "application/x-protobuf",
            "X-AIVision-Space-Id": space_uuid,
            "X-AIVision-Agent-Id": agent_uuid,
        }
        self.interval = 1 / live_rps
        self.timeout = timeout
        self.accepted: list[Json] = []
        self.failed = 0
        self._pending = SimpleQueue()
        self._stop = threading.Event()
        self._drain_until = None
        self._wake_reader = threading.Event()

    def build_request(self) -> ExportTraceServiceRequest:
        request = ExportTraceServiceRequest()
        resource = request.resource_spans.add()
        resource.resource.attributes.add(
            key="service.name"
        ).value.string_value = "telemetry-import-validation"
        if self.agent_product_filter:
            resource.resource.attributes.add(
                key="ant.agent.product"
            ).value.string_value = self.agent_product_filter
        scope = resource.scope_spans.add()
        scope.scope.name = "ai-vision.validation"
        now = time.time_ns()
        span = scope.spans.add(
            trace_id=secrets.token_bytes(16),
            span_id=secrets.token_bytes(8),
            name="validation chat",
            start_time_unix_nano=now - 1_000_000,
            end_time_unix_nano=now,
        )
        span.attributes.add(key="gen_ai.operation.name").value.string_value = "chat"
        return request

    def send(self):
        request = self.build_request()
        span = request.resource_spans[0].scope_spans[0].spans[0]
        row = {
            "trace_id": span.trace_id.hex(),
            "sent_at": _utc_now(),
            "latency_ms": None,
        }
        start = time.monotonic()
        try:
            response = requests.post(
                self.url,
                headers=self.headers,
                data=request.SerializeToString(),
                timeout=self.timeout,
                allow_redirects=False,
            )
            if (
                response.status_code != 200
                or ExportTraceServiceResponse.FromString(
                    response.content
                ).partial_success.rejected_spans
            ):
                self.failed += 1
                return
        except Exception:
            # A transport exception can contain the URL and request credentials.
            self.failed += 1
            return
        self.accepted.append(row)
        self._pending.put((row, start))

    def _produce(self):
        while not self._stop.is_set():
            start = time.monotonic()
            self.send()
            self._stop.wait(max(0, self.interval - (time.monotonic() - start)))

    def _observe(self, query, poll_seconds):
        pending = []
        while self._drain_until is None or time.monotonic() < self._drain_until:
            try:
                while True:
                    pending.append(self._pending.get_nowait())
            except Empty:
                pass
            remaining = []
            for row, start in pending:
                if (
                    self._drain_until is not None
                    and time.monotonic() >= self._drain_until
                ):
                    return
                try:
                    visible = query(row["trace_id"])
                except Exception:
                    visible = False
                if visible:
                    row["latency_ms"] = round(1000 * (time.monotonic() - start), 3)
                else:
                    remaining.append((row, start))
            pending = remaining
            if self._drain_until is not None and not pending and self._pending.empty():
                return
            remaining_time = (
                self._drain_until - time.monotonic()
                if self._drain_until is not None
                else poll_seconds
            )
            self._wake_reader.wait(min(poll_seconds, remaining_time))
            self._wake_reader.clear()

    def start(self, query: Callable[[str], bool], *, poll_seconds=0.25):
        self.send()  # Establish baseline traffic before job creation.
        self._reader = threading.Thread(
            target=self._observe, args=(query, poll_seconds)
        )
        self._sender = threading.Thread(target=self._produce)
        self._reader.start()
        self._sender.start()

    def drain(self, timeout_seconds=90) -> Json:
        self._stop.set()
        self._sender.join()
        self.send()  # Include a post-import sample.
        self._drain_until = time.monotonic() + timeout_seconds
        self._wake_reader.set()
        self._reader.join()
        missing = [
            row["trace_id"] for row in self.accepted if row["latency_ms"] is None
        ]
        times = sorted(
            row["latency_ms"] for row in self.accepted if row["latency_ms"] is not None
        )
        return {
            "accepted": len(self.accepted),
            "failed": self.failed,
            "missing_trace_ids": missing,
            "traces": self.accepted,
            "latency_ms": {
                name: times[math.ceil(len(times) * percentile) - 1] if times else None
                for name, percentile in (("p50", 0.5), ("p95", 0.95), ("max", 1))
            },
        }


@dataclass(frozen=True)
class ValidationConfig:
    base_url: str
    space_uuid: str
    agent_uuid: str
    agent_product: str | None = None
    agent_product_filter: str | None = None
    auth_token: str | None = field(default=None, repr=False)
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    bind_host: str = "127.0.0.1"
    advertise_host: str | None = None
    port: int = 0
    scale: int = 1
    delay_seconds: float = 1
    skip_control_checks: bool = False
    otlp_url: str | None = None
    ingest_token: str | None = field(default=None, repr=False)
    live_rps: float = 1
    poll_seconds: float = 0.5
    timeout_seconds: float = 1800
    drain_seconds: float = 90
    out: Path | None = None


def _cancelled_credentials_erased(space_uuid: str, job_uuid: str) -> bool:
    """Check the persisted flag without selecting the encrypted credential."""
    host = os.getenv("DB_HOST", "127.0.0.1")
    address = (
        {"unix_socket": host}
        if host.startswith("/")
        else {"host": host, "port": int(os.getenv("DB_PORT", "2881"))}
    )
    with (
        connector.connect(
            **address,
            database=os.getenv("DB_NAME", "aivision"),
            user=os.getenv("DB_USER", "root"),
            password=os.getenv("DB_PASSWORD", ""),
            connection_timeout=10,
        ) as db,
        db.cursor() as cursor,
    ):
        cursor.execute(
            """
            SELECT CHAR_LENGTH(job.credentials_ciphertext) = 0
            FROM aivision_telemetry_import_job AS job
            JOIN aivision_space AS space ON space.id = job.space_id
            WHERE space.uuid = %s AND job.uuid = %s AND job.state = 'cancelled'
            """,
            (space_uuid, job_uuid),
        )
        return cursor.fetchone() == (1,)


class _Api:
    def __init__(self, config: ValidationConfig, session: requests.Session):
        self.config = config
        self.session = session
        self.lock = threading.Lock()
        self.root = config.base_url.rstrip("/") + "/api/v1"
        self.space = f"/spaces/{config.space_uuid}"
        self.jobs = self.space + "/telemetry-imports"
        if config.auth_token:
            session.headers["Authorization"] = f"Bearer {config.auth_token}"
        else:
            _require(config.username and config.password, "Missing login credentials")
            session.headers["Referer"] = self.root + "/"
            self.request("/auth/csrf")
            self.request(
                "/auth/login", {"email": config.username, "password": config.password}
            )

    def _send(self, path, body, params, ndjson):
        headers = {}
        if ndjson:
            headers["Accept"] = "application/x-ndjson"
        if token := self.session.cookies.get("csrftoken"):
            headers["X-CSRFToken"] = token
        return self.session.request(
            "GET" if body is None else "POST",
            self.root + path,
            json=body,
            params=params,
            headers=headers,
            timeout=30,
            allow_redirects=False,
        )

    def request(self, path, body=None, *, params=None, ndjson=False, conflict=False):
        # The live observer and job poller share a rotating local session.
        with self.lock:
            response = self._send(path, body, params, ndjson)
            if response.status_code == 401 and self.session.cookies.get(
                "aivision_refresh"
            ):
                refresh = self._send("/auth/refresh", {}, None, False)
                _require(refresh.status_code == 200, "Session refresh failed")
                response = self._send(path, body, params, ndjson)
        if conflict:
            _require(
                response.status_code == 409
                and response.json()["data"]["error_key"]
                in ("invalid_job_state", "source_credentials_erased"),
                "Cancelled job action was not rejected as expected",
            )
            return
        _require(
            response.status_code in (200, 201),
            f"Unexpected API status {response.status_code}",
        )
        if ndjson:
            return [json.loads(line) for line in response.iter_lines() if line]
        envelope = response.json()
        _require(envelope["code"] == 0, "API returned an error")
        return envelope["data"]

    def detail(self, trace_id, start_ms, end_ms):
        return self.request(
            f"{self.space}/signoz/trace/{trace_id}/detail",
            params={
                "agent_uuid": self.config.agent_uuid,
                "agent_product": self.config.agent_product,
                "from": start_ms,
                "to": end_ms,
            },
        )

    def visible(self, trace_id):
        now = time.time_ns() // 1_000_000
        detail = self.detail(trace_id, now - 86_400_000, now + 60_000)
        return detail.get("traceId") == trace_id and len(detail["spans"]) == 1

    def verified(self, job):
        cursor = None
        while True:
            page = self.request(job + "/verified-traces", params={"cursor": cursor})
            yield from page["items"]
            if not page["has_more"]:
                return
            next_cursor = page["next_cursor"]
            _require(
                int(next_cursor) > int(cursor or 0), "Invalid verified trace cursor"
            )
            cursor = next_cursor

    @staticmethod
    def source(origin, dataset):
        return {
            "source_type": "langfuse",
            "host": origin,
            "public_key": dataset.public_key,
            "secret_key": dataset.secret_key,
        }

    def check_ready(self, origin, dataset):
        readiness = self.request(self.jobs + "/readiness")
        _require(
            readiness["enabled"] is True
            and readiness["worker_mode"] == "embedded"
            and readiness["backend_replicas"] == 1
            and readiness["wake_path_writable"] is True,
            "Embedded worker is not ready",
        )
        history = readiness["history_origin"]
        _require(
            history["valid"]
            and datetime.fromisoformat(history["start"]) <= PRIMARY_WINDOW_FROM,
            "History origin does not cover the import window",
        )
        connection = self.request(
            self.jobs + "/test-connection", self.source(origin, dataset)
        )
        _require(
            dataset.project_id in {p["id"] for p in connection["projects"]},
            "Source project not found",
        )

    def start(self, origin, dataset, record):
        created = self.request(
            self.jobs,
            {
                **self.source(origin, dataset),
                "source_project_id": dataset.project_id,
                "target_agent_uuid": self.config.agent_uuid,
                "window_from": PRIMARY_WINDOW_FROM.isoformat(),
                "window_to": PRIMARY_WINDOW_TO.isoformat(),
            },
        )
        job = self.jobs + "/" + created["uuid"]
        record["job_uuid"] = created["uuid"]
        checked = self.request(job + "/check", {})
        _require(
            checked["state"] == "ready" and checked["preflight_result"]["passed"],
            "Preflight failed",
        )
        record["started_at"] = _utc_now()
        record["time_to_first_verified_seconds"] = None
        start = time.monotonic()
        self.request(job + "/start", {})
        return job, start

    def wait(self, job, start, record, *, until=TERMINAL):
        while True:
            status = self.request(job)
            elapsed = round(time.monotonic() - start, 3)
            breakdown = status["delivery_breakdown"]
            _require(
                breakdown.keys()
                <= DELIVERY_STATE_VALUES | {"discovered", "pending_dispatch"}
                and all(type(n) is int and n >= 0 for n in breakdown.values()),
                "Invalid delivery breakdown",
            )
            record.update(
                state=status["state"],
                delivery_breakdown=breakdown,
                duration_seconds=elapsed,
            )
            if (
                breakdown.get("verified")
                and record["time_to_first_verified_seconds"] is None
            ):
                record["time_to_first_verified_seconds"] = elapsed
            if status["state"] in until:
                return status
            _require(status["state"] not in TERMINAL, "Unexpected terminal state")
            _require(elapsed < self.config.timeout_seconds, "Job timed out")
            time.sleep(self.config.poll_seconds)


def _reconcile(api, job, record, manifest, *, replay):
    outcome = "already_present" if replay else "verified"
    expected = {
        t["mapped_trace_id"]: t for t in manifest["traces"] if t["observation_count"]
    }
    zero = manifest["zero_observation_traces"]
    breakdown = {outcome: len(expected)}
    if zero:
        breakdown[ZERO] = len(zero)
    verified_count = 0 if replay else len(expected)
    report = api.request(job + "/report")
    verified = list(api.verified(job))
    audit = api.request(job + "/imported-trace-ids", ndjson=True)
    totals = report["verified_totals"]
    record.update(
        scores_left_behind=report["left_behind"]["scores_left_behind"],
        known_total_tokens=totals["known_usage"]["total"],
        verified_spans=totals["spans"],
        reconciliation_diffs=[],
    )
    diffs = record["reconciliation_diffs"]

    def compare(label, actual, wanted):
        if actual != wanted:
            diffs.append(label)

    compare(
        "terminal state",
        record["state"],
        "completed_with_errors" if zero else "completed",
    )
    compare("delivery breakdown", record["delivery_breakdown"], breakdown)
    compare(
        "report delivery", {k: v for k, v in report["delivery"].items() if v}, breakdown
    )
    compare("verified", report["counts"]["verified"], verified_count)
    compare(
        "already_present",
        report["counts"]["already_present"],
        len(expected) if replay else 0,
    )
    compare(
        "scores_left_behind",
        record["scores_left_behind"],
        manifest["scores_left_behind"],
    )
    compare("verified traces", totals["traces"], verified_count)
    compare(
        "verified spans",
        totals["spans"],
        0 if replay else sum(t["observation_count"] for t in expected.values()),
    )
    compare(
        "known tokens",
        record["known_total_tokens"],
        None if replay else manifest["known_total_tokens"],
    )
    if zero:
        errors = report["non_success_source_trace_ids"][ZERO]
        compare("zero observations", errors["count"], len(zero))
        if not errors["truncated"]:
            compare(
                "zero observation IDs", sorted(errors["source_trace_ids"]), sorted(zero)
            )
    compare(
        "imported IDs and outcomes",
        sorted(
            (row["mapped_trace_id"], row["source_trace_id"], row["outcome"])
            for row in audit
        ),
        sorted((tid, t["source_trace_id"], outcome) for tid, t in expected.items()),
    )
    compare(
        "verified IDs, session IDs and span counts",
        sorted(
            (
                row["mapped_trace_id"],
                row["mapped_session_id"],
                row["expected_span_count"],
            )
            for row in verified
        ),
        []
        if replay
        else sorted(
            (tid, t["mapped_session_id"], t["observation_count"])
            for tid, t in expected.items()
        ),
    )

    # Include out-of-window children on both passes, even though replay has no
    # verified-traces navigation rows. Compare lists so duplicates cannot vanish.
    start_ms = int(PRIMARY_WINDOW_FROM.timestamp() * 1000)
    end_ms = int(PRIMARY_WINDOW_TO.timestamp() * 1000) + 86_400_000
    for tid, trace in expected.items():
        detail = api.detail(tid, start_ms, end_ms)
        compare(f"{tid} trace ID", detail.get("traceId"), tid)
        compare(
            f"{tid} span IDs",
            sorted(s["span_id"] for s in detail["spans"]),
            sorted(trace["span_ids"].values()),
        )
        if detail["spans"]:
            compare(
                f"{tid} session ID", detail.get("sessionId"), trace["mapped_session_id"]
            )
            compare(
                f"{tid} token total",
                detail["semantics"]["usage"]["total"],
                trace["known_total_tokens"],
            )
    _require(not diffs, "Manifest reconciliation failed")


def _control(api, server, origin, dataset, record, *, cancel, credentials_erased):
    server.fetch_started.clear()
    job, start = api.start(origin, dataset, record)
    while not server.fetch_started.wait(api.config.poll_seconds):
        _require(
            time.monotonic() - start < api.config.timeout_seconds,
            "Control fetch did not start",
        )
        _require(
            api.request(job)["state"] not in TERMINAL,
            "Control job finished before the delayed fetch",
        )
    if not cancel:
        api.request(job + "/pause", {})
        api.wait(job, start, record, until={"paused"})
        api.request(job + "/resume", {})
        api.wait(job, start, record)
        _require(
            record["state"] == "completed"
            and record["delivery_breakdown"] == {"verified": len(dataset.traces)},
            "Resumed import did not complete cleanly",
        )
        return
    api.request(job + "/cancel", {})
    cancelled = api.wait(job, start, record, until={"cancelled"})
    for action in ("resume", "retry-failed"):
        api.request(f"{job}/{action}", {}, conflict=True)
    time.sleep(max(api.config.poll_seconds, api.config.delay_seconds))
    after = api.request(job)
    _require(
        all(
            after[k] == cancelled[k]
            for k in ("state", "delivery_breakdown", "counters", "stages")
        ),
        "Cancelled import advanced",
    )
    record["resume_and_retry_rejected"] = True
    record["credentials_erased"] = (
        credentials_erased(api.config.space_uuid, record["job_uuid"]) is True
    )
    _require(
        record["credentials_erased"],
        "Cancelled credentials still present or job missing",
    )


def _write_report(directory, report):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    lines = ["# Telemetry import validation", "", report["started_at"], ""]
    for name, check in report["checks"].items():
        lines.append(f"- {name} — {'passed' if check['passed'] else 'failed'}")
        if "duration_seconds" in check:
            lines.append(f"  - Duration in seconds {check['duration_seconds']}")
        if "delivery_breakdown" in check:
            for outcome, count in check["delivery_breakdown"].items():
                lines.append(f"  - {outcome} {count}")
        for mismatch in check.get("reconciliation_diffs", ()):
            lines.append(f"  - Mismatch in {mismatch}")
        if "latency_ms" in check:
            lines.append(f"  - Live latency in milliseconds {check['latency_ms']}")
            lines.append(f"  - Missing traces {len(check['missing_trace_ids'])}")
        if "error" in check:
            lines.append(f"  - {check['error']}")
    (directory / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_live_validation(
    config: ValidationConfig,
    *,
    query_trace: Callable[[str], bool] | None = None,
    credentials_erased: Callable[[str, str], bool] = _cancelled_credentials_erased,
) -> Json:
    """Run against disposable targets. Keep raw responses and credentials out of evidence."""
    checks = {}
    report = {
        "started_at": _utc_now(),
        "checks": checks,
        "parameters": {
            key: getattr(config, key)
            for key in (
                "space_uuid",
                "agent_uuid",
                "agent_product",
                "agent_product_filter",
                "scale",
                "delay_seconds",
                "skip_control_checks",
                "live_rps",
                "poll_seconds",
                "timeout_seconds",
                "drain_seconds",
            )
        },
    }
    report["parameters"]["live_enabled"] = bool(config.otlp_url)
    check = checks["readiness"] = {"passed": False}
    secrets_to_hide = [
        config.auth_token,
        config.password,
        config.ingest_token,
        os.getenv("DB_PASSWORD"),
    ]
    try:
        _require(
            bool(config.otlp_url) == bool(config.ingest_token),
            "Live ingestion requires both URL and token",
        )
        _require(
            all(
                math.isfinite(v) and v > 0
                for v in (
                    config.poll_seconds,
                    config.timeout_seconds,
                    config.drain_seconds,
                    config.live_rps,
                )
            ),
            "Invalid rate or timeout",
        )
        datasets = build_scaled_validation_datasets(
            config.scale, delay_seconds=config.delay_seconds
        )
        secrets_to_hide.extend(
            p.secret_key for p in (datasets.alpha, datasets.beta, datasets.control)
        )
        with (
            _ValidationServer(
                datasets, host=config.bind_host, port=config.port
            ) as server,
            requests.Session() as session,
        ):
            origin = canonicalize_source_origin(
                f"http://{config.advertise_host or config.bind_host}:{server.port}"
            )
            report["parameters"]["source_host"] = origin
            manifest = datasets.manifest(origin, config.agent_uuid)
            api = _Api(config, session)
            api.check_ready(origin, datasets.alpha)
            check["passed"] = True
            producer = None
            if config.otlp_url:
                producer = LiveOtlpProducer(
                    config.otlp_url,
                    config.ingest_token,
                    space_uuid=config.space_uuid,
                    agent_uuid=config.agent_uuid,
                    agent_product_filter=config.agent_product_filter,
                    live_rps=config.live_rps,
                )
                producer.start(
                    query_trace or api.visible, poll_seconds=config.poll_seconds
                )
            try:
                for name in ("first_import", "replay"):
                    check = checks[name] = {"passed": False}
                    job, start = api.start(origin, datasets.alpha, check)
                    api.wait(job, start, check)
                    _reconcile(api, job, check, manifest, replay=name == "replay")
                    check["passed"] = True
            finally:
                if producer:
                    live = checks["live"] = producer.drain(config.drain_seconds)
                    live["passed"] = bool(
                        live["accepted"]
                        and not live["failed"]
                        and not live["missing_trace_ids"]
                    )
            if not config.skip_control_checks:
                for name in ("pause_resume", "cancel"):
                    check = checks[name] = {"passed": False}
                    _control(
                        api,
                        server,
                        origin,
                        datasets.control,
                        check,
                        cancel=name == "cancel",
                        credentials_erased=credentials_erased,
                    )
                    check["passed"] = True
    except Exception as exc:
        check["passed"] = False
        check["error"] = (
            str(exc) if isinstance(exc, ValidationFailure) else type(exc).__name__
        )
    report["finished_at"] = _utc_now()
    report["passed"] = all(c["passed"] for c in checks.values())

    def redact(value):
        if isinstance(value, dict):
            return {k: redact(v) for k, v in value.items()}
        if isinstance(value, list):
            return [redact(v) for v in value]
        if isinstance(value, str):
            for secret in secrets_to_hide:
                if secret:
                    value = value.replace(secret, "[redacted]")
        return value

    report = redact(report)
    if config.out:
        _write_report(config.out, report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("base-url", "space-uuid", "agent-uuid"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--agent-product")
    parser.add_argument(
        "--agent-product-filter", help="SigNoz resource filter for live spans"
    )
    auth = parser.add_mutually_exclusive_group(required=True)
    auth.add_argument("--auth-token")
    auth.add_argument("--username", help="Local account email")
    parser.add_argument("--password")
    parser.add_argument("--bind-host", default="127.0.0.1")
    parser.add_argument("--advertise-host")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--scale", type=int, default=1)
    parser.add_argument("--delay-seconds", type=float, default=1)
    parser.add_argument("--skip-control-checks", action="store_true")
    parser.add_argument("--otlp-url", help="Full Collector OTLP/HTTP traces URL")
    parser.add_argument("--ingest-token")
    parser.add_argument("--live-rps", type=float, default=1)
    parser.add_argument("--poll-seconds", type=float, default=0.5)
    parser.add_argument("--timeout-seconds", type=float, default=1800)
    parser.add_argument("--drain-seconds", type=float, default=90)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    report = run_live_validation(ValidationConfig(**vars(args)))
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
