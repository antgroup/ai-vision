"""Pack normalized OTLP while freezing the evidence needed for readback."""

import hashlib
from dataclasses import dataclass

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans

from apps.core.models import TelemetryImportTrace

from .contracts import VerificationExpectation
from .expectation import build_verification_expectation_from_otlp

MAX_BATCH_BYTES = 4 * 1024 * 1024
MAX_BATCH_SPANS = 500

Delivery = TelemetryImportTrace.DeliveryState


class TraceBatchError(Exception):
    pass


@dataclass(frozen=True)
class TracePart:
    payload: bytes
    span_ids: tuple[str, ...]


@dataclass(frozen=True)
class PreparedTrace:
    parts: tuple[TracePart, ...]
    expectation: VerificationExpectation
    payload_digest: str

    def manifest(self) -> list[dict]:
        return [
            {"index": index, "span_ids": list(part.span_ids)}
            for index, part in enumerate(self.parts)
        ]


def _make_part(request, span_ids):
    return TracePart(
        request.SerializeToString(deterministic=True), tuple(sorted(span_ids))
    )


def _split(request):
    """Preserve resource and scope envelopes on every part that needs them."""
    part = ExportTraceServiceRequest()
    ids = []
    for resource in request.resource_spans:
        resource_header = ResourceSpans(
            resource=resource.resource, schema_url=resource.schema_url
        )
        if not resource.HasField("resource"):
            resource_header.ClearField("resource")
        target_resource = None
        for scope in resource.scope_spans:
            scope_header = ScopeSpans(scope=scope.scope, schema_url=scope.schema_url)
            if not scope.HasField("scope"):
                scope_header.ClearField("scope")
            target_scope = None
            for span in scope.spans:
                while True:
                    new_resource = target_resource is None
                    if new_resource:
                        target_resource = part.resource_spans.add()
                        target_resource.CopyFrom(resource_header)
                    new_scope = target_scope is None
                    if new_scope:
                        target_scope = target_resource.scope_spans.add()
                        target_scope.CopyFrom(scope_header)
                    target_scope.spans.add().CopyFrom(span)
                    if (
                        len(ids) < MAX_BATCH_SPANS
                        and part.ByteSize() <= MAX_BATCH_BYTES
                    ):
                        ids.append(span.span_id.hex())
                        break
                    if not ids:
                        raise TraceBatchError(Delivery.SPAN_TOO_LARGE)
                    del target_scope.spans[-1]
                    if new_resource:
                        del part.resource_spans[-1]
                    elif new_scope:
                        del target_resource.scope_spans[-1]
                    yield _make_part(part, ids)
                    part = ExportTraceServiceRequest()
                    ids = []
                    target_resource = target_scope = None
    if ids:
        yield _make_part(part, ids)


def prepare_trace(built, adapter, agent, ctx, mapped_trace_id) -> PreparedTrace:
    if built.mapped_trace_id != mapped_trace_id:
        raise TraceBatchError(Delivery.SOURCE_FAILED)
    if built.completeness == "trace_without_observations":
        raise TraceBatchError(Delivery.TRACE_WITHOUT_OBSERVATIONS)
    payload = built.normalized_otlp_bytes
    if payload is None:
        payload = adapter.normalize_batch(built.to_export_request_bytes(), agent)
    normalized = ExportTraceServiceRequest.FromString(payload)
    spans = [
        span
        for resource in normalized.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]
    if not spans:
        raise TraceBatchError(Delivery.TRACE_WITHOUT_OBSERVATIONS)
    ids = {span.span_id.hex() for span in spans}
    if len(ids) != len(spans):
        raise TraceBatchError(Delivery.ID_COLLISION)
    if any(
        span.trace_id.hex() != mapped_trace_id
        or len(span.span_id) != 8
        or not any(span.span_id)
        for span in spans
    ):
        raise TraceBatchError(Delivery.SOURCE_FAILED)

    parts = (
        (_make_part(normalized, ids),)
        if normalized.ByteSize() <= MAX_BATCH_BYTES and len(spans) <= MAX_BATCH_SPANS
        else tuple(_split(normalized))
    )
    expectation = built.expectation
    if expectation is None:
        expectation = build_verification_expectation_from_otlp(
            payload,
            project_id=str(agent.space.uuid) if agent is not None else ctx.project_id,
            max_spans=ctx.max_verification_spans,
            max_bytes=ctx.max_verification_bytes,
        )
    if (
        expectation.mapped_trace_id != mapped_trace_id
        or expectation.mapped_session_id != built.mapped_session_id
        or set(expectation.expected_span_ids) != ids
    ):
        raise TraceBatchError(Delivery.SOURCE_FAILED)

    return PreparedTrace(
        parts,
        expectation,
        hashlib.sha256(normalized.SerializeToString(deterministic=True)).hexdigest(),
    )
