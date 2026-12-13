from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans

    from apps.core.models import Agent, Space, TelemetryImportJob, TelemetryImportTrace


class SourceConnectionError(Exception):
    """An adapter may return a known error category through the API."""


class SourceHttpClient(Protocol):
    """Read-only transport provided by the outbound guard."""

    def request(self, method: str, url: str, **kwargs: Any) -> Any: ...

    def get(self, url: str, **kwargs: Any) -> Any: ...


class SourceIdMapper(Protocol):
    def trace_id(self, source_trace_id: str) -> str: ...

    def span_id(self, source_trace_id: str, source_observation_id: str) -> str: ...

    def session_id(self, source_session_id: str) -> str: ...


@dataclass(frozen=True)
class SourceProjectInfo:
    id: str
    name: str


@dataclass(frozen=True)
class SourceConnectionInfo:
    canonical_origin: str
    projects: tuple[SourceProjectInfo, ...]
    api_generation: str
    rtt_ms: int
    scores_api_generation: str | None = None


@dataclass(frozen=True)
class WindowEstimate:
    estimated_traces: int
    estimated_raw_bytes: int
    estimated_duration_seconds: int
    media_references_detected: bool = False


@dataclass(frozen=True)
class DiscoveryPage:
    source_trace_ids: tuple[str, ...]
    next_cursor: str | None = None
    skipped_records: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class VerificationExpectation:
    span_digests: Mapping[str, str]
    expected_start_ns: int
    expected_end_ns: int
    root_span_id: str | None = None
    known_usage: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class BuiltTrace:
    resource_spans: tuple[ResourceSpans, ...]
    source_observation_count: int
    source_completeness: str
    expectation: VerificationExpectation | None = None
    anomalies: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class AdapterContext:
    job: TelemetryImportJob
    credentials: Mapping[str, Any] = field(repr=False)
    http_client: SourceHttpClient


LookupImportedTraces = Callable[[Collection[str]], Collection[str]]


class TelemetryImportAdapter(Protocol):
    source_type: str
    allowed_http_methods: frozenset[str]
    supported_api_generations: tuple[str, ...]

    def resolve_credentials(self, space: Space, payload: Mapping[str, Any]) -> dict: ...

    def test_connection(
        self,
        credentials: Mapping[str, Any],
        source_config: Mapping[str, Any],
        http_client: SourceHttpClient,
    ) -> SourceConnectionInfo: ...

    def estimate_window(
        self,
        ctx: AdapterContext,
        from_ts: datetime,
        to_ts: datetime,
    ) -> WindowEstimate: ...

    def discover_stage(
        self,
        ctx: AdapterContext,
        stage_from: datetime,
        stage_to: datetime,
        cursor: str | None,
    ) -> DiscoveryPage: ...

    def fetch_and_build_trace(
        self,
        ctx: AdapterContext,
        source_trace_id: str,
        stage_window: tuple[datetime, datetime],
        id_mapper: SourceIdMapper,
    ) -> BuiltTrace: ...

    def normalize_batch(self, raw_otlp_bytes: bytes, agent: Agent) -> bytes: ...

    def audit_left_behind(
        self,
        ctx: AdapterContext,
        lookup_imported_traces: LookupImportedTraces,
    ) -> dict: ...


@dataclass(frozen=True)
class VerificationResult:
    delivery_state: str
    observed_start_ns: int | None = None
    observed_end_ns: int | None = None
    error_category: str = ""


class TelemetryImportVerifier(Protocol):
    def verify_trace(
        self,
        job: TelemetryImportJob,
        trace: TelemetryImportTrace,
        expectation: VerificationExpectation,
    ) -> VerificationResult: ...
