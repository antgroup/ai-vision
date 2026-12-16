from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

from .contracts import (
    BuiltTrace,
    DiscoveryPage,
    SourceConnectionError,
    SourceConnectionInfo,
    SourceProjectInfo,
    WindowEstimate,
)
from .credentials import resolve_source_datasource
from .expectation import build_verification_expectation_from_otlp


class FixtureTelemetryImportAdapter:
    """Deterministic Langfuse-shaped inputs without a live source or SDK."""

    source_type = "langfuse"
    allowed_http_methods = frozenset({"GET"})
    supported_api_generations = ("legacy",)
    trace_ids = ("fixture-trace-1", "fixture-trace-2")
    estimate = WindowEstimate(
        estimated_traces=2,
        estimated_raw_bytes=2048,
        estimated_duration_seconds=3,
        sample_slices=1,
        sampled_traces=2,
        media_references_detected=False,
    )

    def resolve_credentials(self, space, payload):
        if payload.get("use_space_datasource"):
            source = resolve_source_datasource(
                space, self.source_type, payload.get("source_datasource_id")
            )
            config = source.config or {}
            credentials = {
                field: config.get(f"langfuse_{field}")
                for field in ("host", "public_key", "secret_key")
            }
        else:
            credentials = {
                field: payload.get(field)
                for field in ("host", "public_key", "secret_key")
            }
        if any(
            not isinstance(value, str) or not value for value in credentials.values()
        ):
            raise SourceConnectionError(
                "source_credentials_invalid", "Missing fixture credentials"
            )
        return credentials

    def test_connection(self, credentials, source_config, http_client):
        return SourceConnectionInfo(
            canonical_origin=credentials["host"],
            projects=(
                SourceProjectInfo(
                    id="fixture-project", name="Fixture Langfuse Project"
                ),
            ),
            api_generation="legacy",
            scores_api_generation="v2",
            capabilities={},
            rtt_ms=7,
        )

    def estimate_window(self, ctx, from_ts, to_ts):
        return self.estimate

    def discover_stage(self, ctx, stage_from, stage_to, cursor=None):
        if cursor is None:
            return DiscoveryPage(self.trace_ids[:1], "next")
        return DiscoveryPage(self.trace_ids[1:], None)

    def fetch_and_build_trace(
        self,
        ctx,
        source_trace_id,
        stage_window,
        id_mapper,
        *,
        agent=None,
        trace_data=None,
    ):
        start_ns = int(stage_window[0].timestamp() * 1_000_000) * 1000
        end_ns = start_ns + 1_000_000
        trace_id = id_mapper.map_trace_id(source_trace_id)
        span_id = id_mapper.map_span_id(source_trace_id, "fixture-span")
        request = ExportTraceServiceRequest()
        resource = request.resource_spans.add()
        resource.scope_spans.add().spans.add(
            name="Fixture span",
            trace_id=bytes.fromhex(trace_id),
            span_id=bytes.fromhex(span_id),
            start_time_unix_nano=start_ns,
            end_time_unix_nano=end_ns,
        )
        normalized = self.normalize_batch(request.SerializeToString(), agent)
        return BuiltTrace(
            source_trace_id=source_trace_id,
            mapped_trace_id=trace_id,
            mapped_session_id=None,
            resource_spans=(resource,),
            source_observation_count=1,
            completeness="complete",
            expectation=build_verification_expectation_from_otlp(
                normalized,
                project_id=ctx.project_id,
                max_spans=ctx.max_verification_spans,
                max_bytes=ctx.max_verification_bytes,
            ),
            normalized_otlp_bytes=normalized,
        )

    def normalize_batch(self, raw_otlp_bytes, agent):
        return raw_otlp_bytes

    def audit_left_behind(self, ctx, lookup_imported_traces):
        return {"scores_left_behind": 0, "window_bounded": True}
