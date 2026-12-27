"""Paced, synchronous delivery through the shared OTLP collector ingress."""

import math
import random
import time
from dataclasses import dataclass

import requests
from django.conf import settings
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceResponse,
)

from apps.core.models import TelemetryImportTrace
from apps.core.services.ingest_token import IngestTokenError, build_ingest_token
from apps.core.services.observation_subject_service import (
    ObservationSubjectError,
    require_agent_subject,
)
from apps.core.services.signoz_integration import current_ingest_org_id
from apps.core.views.langfuse_ingest import _upstream_endpoint, forward_otlp_traces

Delivery = TelemetryImportTrace.DeliveryState
MAX_BACKOFF_RETRIES = 2


class CollectorConfigurationError(Exception):
    pass


@dataclass(frozen=True)
class WriteResult:
    state: str
    error_category: str = ""
    rejected_spans: int = 0


def import_job_key_id(job):
    return f"{job.source_type}-import:{job.uuid}"


def backoff_seconds(attempt, retry_after=None, *, jitter=random.uniform):
    try:
        delay = float(retry_after)
    except (TypeError, ValueError):
        delay = -1
    if math.isfinite(delay) and delay >= 0:
        return delay
    return 2**attempt + jitter(0, 1)


class CollectorWriter:
    def __init__(
        self, *, clock=time.monotonic, sleep=time.sleep, jitter=random.uniform
    ):
        self.clock = clock
        self.sleep = sleep
        self.jitter = jitter
        self.next_write = 0.0

    def write(self, job, agent, payload, *, before_send, wait_for_retry, wait=None):
        upstream = _upstream_endpoint()
        if not upstream:
            raise CollectorConfigurationError("collector_endpoint_missing")
        rate = settings.AIVISION_TELEMETRY_IMPORT_WRITE_RATE_LIMIT_RPS
        if not math.isfinite(rate) or rate <= 0:
            raise CollectorConfigurationError("collector_write_rate_invalid")
        pace_wait = self.sleep if wait is None else wait
        for attempt in range(MAX_BACKOFF_RETRIES + 1):
            delay = self.next_write - self.clock()
            if delay > 0:
                pace_wait(delay)
            try:
                token, _ = build_ingest_token(
                    space_uuid=job.space.uuid,
                    org_id=current_ingest_org_id(),
                    subject_id=require_agent_subject(agent),
                    key_id=import_job_key_id(job),
                    agent_uuid=agent.uuid,
                    agent_product=agent.agent_product,
                )
            except (IngestTokenError, ObservationSubjectError):
                raise CollectorConfigurationError(
                    "collector_ingest_token_failed"
                ) from None

            before_send()
            self.next_write = self.clock() + 1 / rate
            try:
                response = forward_otlp_traces(
                    upstream, payload, token, content_type="application/x-protobuf"
                )
            except requests.RequestException:
                return WriteResult(Delivery.DELIVERY_UNCERTAIN, "write_timeout")
            status = response.status_code
            if status in (429, 503):
                if attempt == MAX_BACKOFF_RETRIES:
                    return WriteResult(Delivery.REJECTED, "collector_overloaded")
                wait_for_retry(
                    backoff_seconds(
                        attempt, response.headers.get("Retry-After"), jitter=self.jitter
                    )
                )
                continue
            if status in (401, 403):
                raise CollectorConfigurationError("collector_auth_failed")
            if status in (502, 504):
                return WriteResult(Delivery.DELIVERY_UNCERTAIN, "write_timeout")
            if status != 200:
                return WriteResult(Delivery.REJECTED, "collector_rejected")
            try:
                rejected = ExportTraceServiceResponse.FromString(
                    response.content
                ).partial_success.rejected_spans
            except DecodeError:
                return WriteResult(
                    Delivery.DELIVERY_UNCERTAIN, "invalid_collector_response"
                )
            if rejected > 0:
                return WriteResult(
                    Delivery.DELIVERY_UNCERTAIN, "partial_acceptance", rejected
                )
            return WriteResult(Delivery.ACCEPTED_UNVERIFIED)
