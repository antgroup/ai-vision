import base64
import hashlib
import json
import struct
import threading
from collections import defaultdict
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock, patch

import requests
from django.core.management import call_command
from django.db import OperationalError, close_old_connections, connection
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from rest_framework.test import APIClient

from apps.core.models import (
    Agent,
    AgentTypeConfig,
    DataSource,
    PlatformConfig,
    Space,
    SpaceOperationLog,
    TelemetryImportJob,
    TelemetryImportStage,
    TelemetryImportTrace,
    TraceDeletionCommand,
)
from apps.core.services.ingest_token import verify_ingest_token
from apps.core.telemetry_import import batching, outbound_guard, worker, writer
from apps.core.telemetry_import.adapters.langfuse_v3 import LangfuseImportAdapter
from apps.core.telemetry_import.contracts import (
    AdapterContext,
    BuiltTrace,
    DiscoveryPage,
    IdCollisionError,
    KnownUsage,
    SourceConnectionError,
    SourceFetchError,
    SourceNamespace,
    UsageCoverage,
    VerificationExpectation,
    VerificationLimitExceededError,
    VerificationResult,
)
from apps.core.telemetry_import.credentials import encrypt_job_credentials
from apps.core.telemetry_import.expectation import (
    build_verification_expectation_from_otlp,
    otlp_bytes_to_trace_detail,
)
from apps.core.telemetry_import.fixtures import (
    PRIMARY_WINDOW_FROM,
    PRIMARY_WINDOW_TO,
    SECONDARY_WINDOW_TO,
    FaultRule,
    LocalLangfuseV3Server,
    ProjectDataset,
    build_expected_manifest,
    build_langfuse_v3_sample_dataset,
)
from apps.core.telemetry_import.id_mapping import TelemetryIdMapper
from apps.core.telemetry_import.preflight import (
    has_overlapping_peer,
    preflight_blockers,
)
from apps.core.telemetry_import.registry import (
    TelemetryImportAdapterRegistry,
    default_registry,
)
from apps.core.telemetry_import.service import check_job, create_job, transition_job
from apps.core.telemetry_import.testing import FixtureTelemetryImportAdapter
from apps.core.telemetry_import.verifier import SignozTelemetryImportVerifier
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)
from apps.core.trace_query.semantics.observations import timestamp_ns
from apps.core.trace_query.types import TraceQueryServiceError
from apps.core.views.langfuse_ingest import normalize_langfuse_otlp_payload
from apps.core.views.telemetry_import import _job_payload

State = TelemetryImportJob.State
Stage = TelemetryImportStage.State
Delivery = TelemetryImportTrace.DeliveryState
NAMESPACE = {
    "source_type": "langfuse",
    "canonical_source_origin": "https://example.test",
    "source_project_id": "project",
    "target_agent_uuid": "agent",
}


def make_mapper(namespace=NAMESPACE):
    return TelemetryIdMapper(SourceNamespace.from_dict(namespace))


def spans(payload):
    return [
        span
        for resource in ExportTraceServiceRequest.FromString(payload).resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]


def response(status=200, *, rejected=0, retry_after=None):
    receipt = ExportTraceServiceResponse()
    receipt.partial_success.rejected_spans = rejected
    return SimpleNamespace(
        status_code=status,
        content=receipt.SerializeToString(),
        headers={} if retry_after is None else {"Retry-After": retry_after},
    )


def verified(space, agent, job_key_id, expectation, **kwargs):
    return VerificationResult(
        Delivery.VERIFIED, expectation.expected_start_ns, expectation.expected_end_ns
    )


def journal_expectation(trace_id, span_id):
    return VerificationExpectation(
        mapped_trace_id=trace_id,
        expected_span_ids=(span_id,),
        span_digests={span_id: "digest"},
        expected_start_ns=1,
        expected_end_ns=2,
        root_span_id=span_id,
        root_selection_reason="root",
        mapped_session_id=None,
        known_usage=KnownUsage(),
        usage_coverage=UsageCoverage(),
        payload_digest="digest",
    ).to_dict()


class MultiSpanAdapter(FixtureTelemetryImportAdapter):
    trace_ids = ("fixture-trace",)

    def __init__(
        self, count=501, span_bytes=0, *, span_spacing_ns=0, span_name="Fixture span"
    ):
        self.count = count
        self.span_bytes = span_bytes
        self.span_spacing_ns = span_spacing_ns
        self.span_name = span_name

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
        trace_id = id_mapper.map_trace_id(source_trace_id)
        if self.count == 0:
            return BuiltTrace(
                source_trace_id=source_trace_id,
                mapped_trace_id=trace_id,
                mapped_session_id=None,
                source_observation_count=0,
                completeness="trace_without_observations",
                resource_spans=(),
                normalized_otlp_bytes=b"",
                expectation=None,
            )
        session_id = id_mapper.map_session_id(" Exact ")
        start_ns = timestamp_ns(stage_window[0].isoformat())
        request = ExportTraceServiceRequest()
        resource = request.resource_spans.add()
        scope = resource.scope_spans.add()
        scope.scope.name = "fixture"
        for index in range(self.count):
            span_start_ns = start_ns + self.span_spacing_ns * index
            span = scope.spans.add(
                name=self.span_name,
                trace_id=bytes.fromhex(trace_id),
                span_id=bytes.fromhex(
                    id_mapper.map_span_id(source_trace_id, str(index))
                ),
                start_time_unix_nano=span_start_ns,
                end_time_unix_nano=span_start_ns + 1_000_000,
            )
            span.attributes.add(key="session.id").value.string_value = session_id
            if self.span_bytes:
                span.attributes.add(key="fixture.io").value.string_value = (
                    "x" * self.span_bytes
                )
        normalized = self.normalize_batch(request.SerializeToString(), agent)
        return BuiltTrace(
            source_trace_id=source_trace_id,
            mapped_trace_id=trace_id,
            mapped_session_id=session_id,
            source_observation_count=self.count,
            completeness="complete",
            resource_spans=(resource,),
            normalized_otlp_bytes=normalized,
            expectation=build_verification_expectation_from_otlp(
                normalized,
                project_id=ctx.project_id,
                max_spans=ctx.max_verification_spans,
                max_bytes=ctx.max_verification_bytes,
            ),
        )


class IdMapperTests(SimpleTestCase):
    def test_length_prefixes_and_namespace_isolation(self):
        def digest(kind, *ids):
            values = (f"aivision-telemetry-import:v1:{kind}", *NAMESPACE.values(), *ids)
            fields = [value.encode() for value in values]
            return hashlib.sha256(
                b"".join(struct.pack(">I", len(field)) + field for field in fields)
            ).hexdigest()

        for _ in range(2):
            mapper = make_mapper(NAMESPACE)
            self.assertEqual(mapper.map_trace_id("追踪"), digest("trace", "追踪")[:32])
            self.assertEqual(
                mapper.map_span_id("追踪", "Span "),
                digest("span", "追踪", "Span ")[:16],
            )
            self.assertEqual(
                mapper.map_session_id(" S "), "imp1-" + digest("session", " S ")
            )
        for field in NAMESPACE:
            other = make_mapper({**NAMESPACE, field: "different"})
            self.assertNotEqual(mapper.map_trace_id("t"), other.map_trace_id("t"))
            self.assertNotEqual(
                mapper.map_span_id("t", "s"), other.map_span_id("t", "s")
            )
            self.assertNotEqual(mapper.map_session_id("s"), other.map_session_id("s"))
        self.assertNotEqual(mapper.map_session_id(" S "), mapper.map_session_id(" s "))
        self.assertNotEqual(mapper.map_session_id(" S "), mapper.map_session_id("S"))
        self.assertIsNone(mapper.map_session_id(""))
        self.assertIsNone(mapper.map_session_id(None))

    def test_nonzero_fallback_is_deterministic_for_trace_and_span(self):
        digest = Mock()
        mapper = TelemetryIdMapper(
            SourceNamespace.from_dict(NAMESPACE), _digest_fn=digest
        )
        for method, args, size in (
            (mapper.map_trace_id, ("t",), 16),
            (mapper.map_span_id, ("t", "s"), 8),
        ):
            digest.reset_mock()
            digest.side_effect = [bytes(32), bytes(32), bytes.fromhex("01" * 32)]
            self.assertEqual(method(*args), "01" * size)
            raw = digest.call_args_list[0].args[0]
            suffix = struct.pack(">I", len(b":nonzero")) + b":nonzero"
            self.assertEqual(digest.call_args_list[1].args[0], raw + suffix)
            self.assertEqual(digest.call_args_list[2].args[0], raw + suffix + suffix)


class BatchingTests(SimpleTestCase):
    def prepare(self, adapter, **ctx_options):
        mapper = make_mapper()
        ctx = AdapterContext(
            source_type="langfuse",
            source_host=NAMESPACE["canonical_source_origin"],
            credentials={},
            source_config={},
            http_client=Mock(),
            project_id=NAMESPACE["source_project_id"],
            **ctx_options,
        )
        start = timezone.now()
        built = adapter.fetch_and_build_trace(
            ctx, "trace", (start, start + timedelta(days=1)), mapper
        )
        return batching.prepare_trace(
            built, adapter, None, ctx, mapper.map_trace_id("trace")
        )

    def test_splits_normalized_payload_at_span_cap_and_is_deterministic(self):
        adapter = MultiSpanAdapter()
        normalize = adapter.normalize_batch

        def add_schema(payload, agent):
            request = ExportTraceServiceRequest.FromString(normalize(payload, agent))
            request.resource_spans[0].schema_url = "fixture-schema"
            return request.SerializeToString()

        with (
            patch.object(
                adapter, "normalize_batch", side_effect=add_schema
            ) as normalizer,
            patch("django.utils.timezone.now", return_value=timezone.now()),
        ):
            prepared = self.prepare(adapter)
            self.assertEqual(prepared, self.prepare(adapter))
        self.assertEqual(normalizer.call_count, 2)
        self.assertEqual(
            [len(spans(part.payload)) for part in prepared.parts], [500, 1]
        )
        for part in prepared.parts:
            resource = ExportTraceServiceRequest.FromString(
                part.payload
            ).resource_spans[0]
            self.assertEqual(resource.schema_url, "fixture-schema")
            self.assertEqual(resource.scope_spans[0].scope.name, "fixture")
            self.assertEqual(
                part.span_ids,
                tuple(sorted(span.span_id.hex() for span in spans(part.payload))),
            )
        self.assertEqual(len(prepared.expectation.span_digests), 501)
        self.assertTrue(prepared.expectation.mapped_session_id.startswith("imp1-"))

    def test_enforces_uncompressed_bytes_and_keeps_full_payload(self):
        prepared = self.prepare(MultiSpanAdapter(count=3, span_bytes=2 * 1024 * 1024))
        self.assertEqual(len(prepared.parts), 3)
        for part in prepared.parts:
            self.assertLessEqual(len(part.payload), batching.MAX_BATCH_BYTES)
            self.assertEqual(
                len(spans(part.payload)[0].attributes[-1].value.string_value),
                2 * 1024 * 1024,
            )

    def test_oversized_span_and_expectation_are_rejected(self):
        with self.assertRaisesMessage(batching.TraceBatchError, "span_too_large"):
            self.prepare(MultiSpanAdapter(count=2, span_bytes=batching.MAX_BATCH_BYTES))
        with self.assertRaises(VerificationLimitExceededError):
            self.prepare(MultiSpanAdapter(count=2), max_verification_bytes=100)


class FakeClock:
    def __init__(self):
        self.time = 0.0

    def now(self):
        return self.time

    def sleep(self, delay):
        self.time += delay


class StoredTraceProvider:
    """Model collector stamping and SigNoz full-detail, windowed reads."""

    def __init__(self, job, clock):
        self.job = job
        self.clock = clock
        self.visible = defaultdict(dict)
        self.visibility_delay = 0
        self.read_fault = None
        self.count_fault = None
        self.detail_reads = []

    def store(self, payload, *, select=lambda rows: rows, stamp_key=True):
        request = ExportTraceServiceRequest.FromString(payload)
        for resource in request.resource_spans:
            identity = {
                "aivision.space.id": str(self.job.space.uuid),
                "aivision.agent.id": str(self.job.target_agent.uuid),
            }
            if stamp_key:
                identity["aivision.ingest.key_id"] = writer.import_job_key_id(self.job)
            for key, value in identity.items():
                resource.resource.attributes.add(key=key).value.string_value = value
            single = ExportTraceServiceRequest(resource_spans=[resource])
            rows = otlp_bytes_to_trace_detail(single.SerializeToString())["spans"]
            for row in select(rows):
                self.visible[row["trace_id"]][row["span_id"]] = (
                    self.clock.now() + self.visibility_delay,
                    row,
                )

    def _rows(self, query):
        start = query.get_param("from") * 1_000_000
        end = query.get_param("to") * 1_000_000
        return [
            deepcopy(row)
            for visible_at, row in self.visible[query.trace_id].values()
            if visible_at <= self.clock.now()
            and start <= row["start_time_unix_nano"] < end
        ]

    def get_trace_detail(self, query):
        self.detail_reads.append((self.clock.now(), query.trace_id))
        if self.read_fault is not None:
            self.read_fault()
        rows = self._rows(query)
        return {
            "traceId": query.trace_id,
            "spans": rows,
            "meta": {
                "complete": True,
                "expectedSpanCount": len(rows),
                "timeBoundary": "fromInclusiveToExclusive",
            },
        }

    def count_trace_spans(self, query):
        if self.count_fault is not None:
            self.count_fault()
        return len(self._rows(query))


job_settings = override_settings(
    AIVISION_TELEMETRY_IMPORT_ENABLED=True,
    AIVISION_TELEMETRY_IMPORT_WORKER_MODE="embedded",
    AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS=1,
    AIVISION_TELEMETRY_IMPORT_MAX_RUNNING=1,
    AIVISION_TELEMETRY_IMPORT_MAX_TRACES=100000,
    AIVISION_TELEMETRY_IMPORT_WRITE_RATE_LIMIT_RPS=2.0,
    AIVISION_OTLP_UPSTREAM_ENDPOINT="http://collector.test:4318",
    AIVISION_INGEST_ORG_ID="fixture-org",
    AIVISION_INGEST_SECRET="test-ingest-secret",
)


class JobFixtures:
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            self.settings(AIVISION_TELEMETRY_IMPORT_WAKE_FILE=str(directory / "wake"))
        )
        self.user = create_local_user("worker-admin")
        self.space = Space.objects.create(name="Team", type=2, creator=self.user)
        create_test_space_member(space=self.space, user=self.user, role=1)
        self.agent_type = AgentTypeConfig.objects.create(
            agent_name="import", agent_product="import"
        )
        self.agent = create_test_agent(
            space=self.space,
            agent_type=self.agent_type,
            agent_product="import",
            name="Target",
        )
        self.target_source = DataSource.objects.create(
            agent_type=self.agent_type,
            datasource_type="traces",
            source_system="signoz",
            enabled=1,
            config={"agent_product_filter": "target-product"},
        )
        self.job = self.create_job()
        self.clock = FakeClock()
        self.writer = writer.CollectorWriter(
            clock=self.clock.now, sleep=self.clock.sleep, jitter=lambda *_: 0.25
        )
        self.forward = self.enterContext(
            patch.object(writer, "forward_otlp_traces", return_value=response())
        )

    def create_job(self, **fields):
        start = timezone.now() - timedelta(days=5)
        return TelemetryImportJob.objects.create(
            **{
                "space": self.space,
                "target_agent": self.agent,
                "creator": self.user,
                "source_type": "langfuse",
                "source_host": NAMESPACE["canonical_source_origin"],
                "source_project_id": NAMESPACE["source_project_id"],
                "credential_source": TelemetryImportJob.CredentialSource.MANUAL,
                "credentials_ciphertext": encrypt_job_credentials(
                    {"secret": "fixture-secret"}
                ),
                "source_namespace": {**NAMESPACE, "target_agent_uuid": self.agent.uuid},
                "window_from": start,
                "window_to": start + timedelta(days=1),
                "rate_limit_rps": 5,
                "state": State.QUEUED,
                **fields,
            }
        )

    def engine(
        self, adapter=None, verify=None, *, check=None, provider=None, **options
    ):
        registry = TelemetryImportAdapterRegistry()
        registry.register(
            adapter if adapter is not None else FixtureTelemetryImportAdapter()
        )
        verifier = (
            worker.PendingVerifier()
            if provider is None
            else SignozTelemetryImportVerifier(provider=provider)
        )
        if verify is not None:
            verifier.verify_trace = verify
        if check is not None:
            verifier.check_already_present = check
        return worker.TelemetryImportWorker(
            registry=registry,
            writer=self.writer,
            verifier=verifier,
            clock=self.clock.now,
            sleeper=self.clock.sleep,
            **options,
        )

    def run_job(self, adapter=None, verify=None, **options):
        self.assertTrue(self.engine(adapter, verify, **options).run_once())
        self.job.refresh_from_db()


@job_settings
class WorkerTests(JobFixtures, TestCase):
    def test_optional_verifier_keywords_are_independently_supported(self):
        result = VerificationResult(Delivery.VERIFIED)
        engine = self.engine()
        step = Mock()

        def legacy(*, on_step):
            on_step()
            return result

        def target_only(*, read_target_last):
            self.assertTrue(read_target_last)
            return result

        for verifier in (legacy, target_only):
            self.assertIs(
                engine._call_verifier(
                    self.job, verifier, on_step=step, read_target_last=True
                ),
                result,
            )
        step.assert_called_once()
        flexible = Mock(return_value=result)
        engine._call_verifier(self.job, flexible, on_step=step)
        flexible.assert_called_once_with(on_step=step)
        engine._call_verifier(self.job, flexible, on_step=step, read_target_last=True)
        flexible.assert_called_with(on_step=step, read_target_last=True)

        bounds = (1, 2)
        engine = self.engine()

        def inventory_only(*, inventory_bounds_ns):
            self.assertEqual(inventory_bounds_ns, bounds)
            return result

        with patch.object(worker, "replay_inventory_bounds", return_value=bounds):
            self.assertIs(
                engine._call_verifier(
                    self.job, inventory_only, on_step=step, read_target_last=True
                ),
                result,
            )
            engine._call_verifier(
                self.job, flexible, on_step=step, read_target_last=True
            )
            flexible.assert_called_with(
                on_step=step, read_target_last=True, inventory_bounds_ns=bounds
            )
            unsupported = engine._call_verifier(
                self.job, target_only, on_step=step, read_target_last=True
            )
            self.assertEqual(unsupported.delivery_state, Delivery.DELIVERY_UNCERTAIN)
            self.assertEqual(unsupported.evidence_gap, "full_inventory_unavailable")

    def test_defaults_to_the_production_verifier(self):
        self.assertIsInstance(
            worker.TelemetryImportWorker().verifier, SignozTelemetryImportVerifier
        )

    def test_normalized_span_changes_are_included_in_frozen_expectation(self):
        adapter = MultiSpanAdapter(count=1)
        expected_session = make_mapper(self.job.source_namespace).map_session_id(
            " Exact "
        )

        def normalize(payload, agent):
            return normalize_langfuse_otlp_payload(payload, None, agent=agent)

        with patch.object(adapter, "normalize_batch", side_effect=normalize):
            self.run_job(adapter)
        self.forward.assert_called_once()
        span = spans(self.forward.call_args.args[1])[0]
        attrs = {attr.key: attr.value.string_value for attr in span.attributes}
        self.assertEqual(attrs["gen_ai.conversation.id"], expected_session)
        trace = self.job.traces.get()
        self.assertEqual(trace.mapped_session_id, expected_session)
        self.assertEqual(
            VerificationExpectation.from_dict(trace.verification_expectation),
            build_verification_expectation_from_otlp(
                self.forward.call_args.args[1], project_id=self.job.source_project_id
            ),
        )

    def test_pre_dispatch_expectations_and_shared_ingest_path(self):
        def forward(upstream, payload, token, *, content_type):
            self.assertEqual(upstream, "http://collector.test:4318/v1/traces")
            self.assertEqual(content_type, "application/x-protobuf")
            self.assertEqual(token, "fixture-ingest-token")
            self.assertEqual(len(spans(payload)), 2)
            for trace in self.job.traces.all():
                self.assertEqual(trace.delivery_state, Delivery.PENDING_DISPATCH)
                self.assertEqual(trace.expected_span_count, 1)
                self.assertTrue(trace.payload_digest)
                self.assertTrue(trace.expected_start_ns)
                self.assertGreater(trace.expected_end_ns, trace.expected_start_ns)
                self.assertEqual(
                    trace.part_manifest[0]["span_ids"],
                    list(trace.verification_expectation["span_digests"]),
                )
            return response()

        self.forward.side_effect = forward
        with patch.object(
            writer, "build_ingest_token", return_value=("fixture-ingest-token", 100)
        ) as token:
            self.run_job()
        self.assertEqual(
            token.call_args.kwargs,
            {
                "space_uuid": self.space.uuid,
                "org_id": "fixture-org",
                "subject_id": self.agent.observation_subject_binding.subject_id,
                "key_id": f"langfuse-import:{self.job.uuid}",
                "agent_uuid": self.agent.uuid,
                "agent_product": self.agent.agent_product,
            },
        )
        self.forward.assert_called_once()
        self.assertEqual(
            set(self.job.traces.values_list("delivery_state", flat=True)),
            {Delivery.ACCEPTED_UNVERIFIED},
        )
        self.assertEqual(self.job.state, State.COMPLETED_WITH_ERRORS)

    def test_pacing_and_backoff_on_collector_and_readback_overload(self):
        send_times = []
        replies = iter(
            [response(429, retry_after="2.5"), response(503), response(), response()]
        )

        def forward(*args, **kwargs):
            send_times.append(self.clock.time)
            return next(replies)

        self.forward.side_effect = forward
        verifier = Mock(
            side_effect=[
                TraceQueryServiceError("busy", 3037),
                VerificationResult(Delivery.VERIFIED),
            ]
        )
        self.run_job(MultiSpanAdapter(), verify=verifier)
        self.assertEqual(send_times, [0, 2.5, 4.75, 5.25])
        self.assertEqual(self.clock.time, 5.875)
        self.assertEqual(self.job.counters["write_backoffs"], 2)
        self.assertEqual(self.job.counters["readback_backoffs"], 1)
        self.assertEqual(self.job.state, State.COMPLETED)

    def test_partial_acceptance_and_timeouts_require_reconciliation(self):
        TelemetryImportJob.objects.filter(pk=self.job.pk).update(state=State.PAUSED)
        for result, category in (
            (response(rejected=1), "partial_acceptance"),
            (requests.Timeout(), "write_timeout"),
            (requests.ConnectionError(), "write_timeout"),
            (response(502), "write_timeout"),
            (response(504), "write_timeout"),
        ):
            with self.subTest(category=category, result=result):
                self.job = self.create_job()
                self.forward.reset_mock()
                self.forward.side_effect = [result]
                checked = []

                def verify(
                    space,
                    agent,
                    job_key_id,
                    expectation,
                    *,
                    category=category,
                    checked=checked,
                    check_full_inventory: bool = False,
                    **kwargs,
                ):
                    trace = self.job.traces.get(
                        mapped_trace_id=expectation.mapped_trace_id
                    )
                    self.assertEqual(
                        (trace.delivery_state, trace.error_category),
                        (Delivery.DELIVERY_UNCERTAIN, category),
                    )
                    self.assertTrue(check_full_inventory)
                    checked.append(trace.pk)
                    return verified(space, agent, job_key_id, expectation)

                # Process the exact fixture job without leaving unrelated work queued.
                self.job.refresh_from_db()
                self.run_job(verify=verify)
                self.assertEqual(len(checked), 2)
                self.forward.assert_called_once()
                self.assertEqual(
                    self.job.counters.get("rejected_spans", 0),
                    int(category == "partial_acceptance"),
                )

    def test_bounded_retry_only_sends_parts_selected_by_readback(self):
        sent = []

        def forward(upstream, payload, *args, **kwargs):
            sent.append([span.span_id.hex() for span in spans(payload)])
            return response()

        def verify(
            space,
            agent,
            job_key_id,
            expectation,
            *,
            part_span_ids,
            previous_bounds_ns,
            check_full_inventory: bool = False,
        ):
            self.assertEqual(
                part_span_ids, tuple(tuple(sorted(part)) for part in sent[:2])
            )
            return VerificationResult(
                Delivery.VERIFY_MISMATCH,
                retryable_part_indices=(1,),
                stale_span_ids=(sent[1][0],),
            )

        self.forward.side_effect = forward
        self.run_job(MultiSpanAdapter(), verify=verify)
        self.assertEqual([len(part) for part in sent], [500, 1, 1, 1])
        self.assertEqual(sent[1:], [sent[1]] * 3)
        trace = self.job.traces.get()
        self.assertEqual(trace.attempts, 3)
        self.assertEqual(trace.delivery_state, Delivery.VERIFY_MISMATCH)

    def test_readback_evidence_gap_prevents_a_retry(self):
        readback = Mock(
            return_value=VerificationResult(
                Delivery.ABSENT_AFTER_WRITE,
                retryable_part_indices=(0,),
                evidence_gap="incomplete_readback",
            )
        )
        self.run_job(MultiSpanAdapter(), verify=readback)
        self.assertEqual(self.forward.call_count, 2)
        readback.assert_called_once()
        trace = self.job.traces.get()
        self.assertEqual(trace.delivery_state, Delivery.DELIVERY_UNCERTAIN)
        self.assertEqual(trace.error_category, "incomplete_readback")

    def test_active_cancel_signals_worker_after_commit(self):
        claimed = worker.claim_job()
        with (
            patch("apps.core.telemetry_import.service.touch_wake_file") as wake,
            self.captureOnCommitCallbacks(execute=True),
        ):
            job = transition_job(self.space, self.user, claimed.uuid, "cancel")
            self.assertEqual(job.state, State.CANCELLING)
            wake.assert_not_called()
        wake.assert_called_once_with()

    def test_pre_dispatch_already_present_and_previous_bounds(self):
        adapter = FixtureTelemetryImportAdapter()
        mapper = make_mapper(self.job.source_namespace)
        existing_id = mapper.map_trace_id(adapter.trace_ids[0])
        new_id = mapper.map_trace_id(adapter.trace_ids[1])

        def check(
            space,
            agent,
            expectation,
            *,
            previous_bounds_ns,
            check_full_inventory: bool = False,
        ):
            self.assertEqual(space, self.space)
            self.assertEqual(agent, self.agent)
            self.assertIsNone(previous_bounds_ns)
            self.assertTrue(check_full_inventory)
            if expectation.mapped_trace_id == existing_id:
                return VerificationResult(Delivery.ALREADY_PRESENT, 1, 2)
            return VerificationResult("pending", 3, 4)

        def verify(
            space,
            agent,
            job_key_id,
            expectation,
            *,
            previous_bounds_ns,
            part_span_ids,
            check_full_inventory: bool = False,
        ):
            self.assertEqual(expectation.mapped_trace_id, new_id)
            self.assertEqual(previous_bounds_ns, (3, 4))
            self.assertTrue(check_full_inventory)
            return verified(space, agent, job_key_id, expectation)

        self.assertTrue(self.engine(adapter, verify, check=check).run_once())
        self.job.refresh_from_db()
        self.forward.assert_called_once()
        self.assertEqual(
            {span.trace_id.hex() for span in spans(self.forward.call_args.args[1])},
            {new_id},
        )
        existing = self.job.traces.get(mapped_trace_id=existing_id)
        self.assertEqual(existing.delivery_state, Delivery.ALREADY_PRESENT)
        self.assertEqual(
            (existing.attempts, existing.observed_start_ns, existing.observed_end_ns),
            (0, 1, 2),
        )
        self.assertEqual(self.job.counters["already_present"], 1)
        self.assertEqual(self.job.counters["verified"], 1)
        self.assertEqual(self.job.state, State.COMPLETED)

    def test_adapter_errors_are_journaled_by_contract_code(self):
        adapter = FixtureTelemetryImportAdapter()
        failures = (
            (
                SourceConnectionError("source_unreachable", "fixture-secret"),
                Delivery.SOURCE_FAILED,
            ),
            (SourceFetchError("fixture-secret"), Delivery.SOURCE_FAILED),
            (IdCollisionError("fixture-secret"), Delivery.ID_COLLISION),
            (
                VerificationLimitExceededError("fixture-secret"),
                Delivery.VERIFICATION_LIMIT_EXCEEDED,
            ),
        )
        adapter.trace_ids = tuple(f"trace-{index}" for index in range(len(failures)))
        with patch.object(
            adapter,
            "fetch_and_build_trace",
            side_effect=[error for error, _ in failures],
        ):
            self.run_job(adapter)
        self.forward.assert_not_called()
        self.assertEqual(self.job.counters["failed"], len(failures))
        for source_id, (error, state) in zip(adapter.trace_ids, failures, strict=True):
            trace = self.job.traces.get(source_trace_id=source_id)
            self.assertEqual(
                (trace.delivery_state, trace.error_category), (state, error.code)
            )

    def test_verification_mismatch_circuit_breaker(self):
        adapter = FixtureTelemetryImportAdapter()
        adapter.trace_ids = tuple(f"trace-{index}" for index in range(9))
        sequence = [
            Delivery.VERIFY_MISMATCH,
            Delivery.VERIFIED,
            *([Delivery.VERIFY_MISMATCH] * 5),
        ]
        verify = Mock(side_effect=[VerificationResult(state) for state in sequence])
        self.run_job(adapter, verify=verify, settling_timeout_seconds=0)
        self.assertEqual(self.job.state, State.PAUSED)
        self.assertEqual(self.job.last_error_code, "verify_mismatch_circuit_breaker")
        self.assertEqual(self.job.counters["consecutive_verify_mismatches"], 5)
        self.assertEqual(verify.call_count, 7)
        self.assertFalse(self.job.lease_owner)

    def test_oversized_trace_leaves_other_traces_dispatchable(self):
        adapter = MultiSpanAdapter(count=1)
        adapter.trace_ids = ("normal", "oversized")
        fetch = adapter.fetch_and_build_trace

        def build(ctx, source_id, window, mapper, **kwargs):
            adapter.span_bytes = (
                batching.MAX_BATCH_BYTES if source_id == "oversized" else 0
            )
            return fetch(ctx, source_id, window, mapper, **kwargs)

        with patch.object(adapter, "fetch_and_build_trace", side_effect=build):
            self.run_job(adapter)
        self.forward.assert_called_once()
        self.assertEqual(
            self.job.traces.get(source_trace_id="oversized").delivery_state,
            Delivery.SPAN_TOO_LARGE,
        )

    def test_stage_bisection_stops_current_scan_and_rehomes_rows(self):
        adapter = FixtureTelemetryImportAdapter()
        ids = tuple(f"trace-{index}" for index in range(1001))
        branches = []

        def discover(ctx, start, end, cursor):
            self.assertIsNone(cursor)
            branches.append((start, end))
            if start == self.job.window_from:
                return DiscoveryPage(
                    ids,
                    "should-only-continue-at-minimum"
                    if end - start > worker.MIN_STAGE_SIZE
                    else None,
                )
            return DiscoveryPage((), None)

        with (
            patch.object(adapter, "discover_stage", side_effect=discover),
            patch.object(adapter, "fetch_and_build_trace", side_effect=RuntimeError),
        ):
            self.run_job(adapter)
        minimum = self.job.stages.get(
            stage_from=self.job.window_from,
            stage_to=self.job.window_from + worker.MIN_STAGE_SIZE,
        )
        self.assertEqual(minimum.discovered_count, 1001)
        self.assertEqual(self.job.traces.filter(stage=minimum).count(), 1001)
        self.assertTrue(self.job.stages.filter(state=Stage.SPLIT).exists())
        self.assertGreater(len(branches), 2)
        self.assertFalse(
            self.job.stages.filter(
                stage_to__lt=self.job.window_from + worker.MIN_STAGE_SIZE
            ).exists()
        )
        self.assertEqual(self.job.counters["discovered"], 1001)

    def paginated_split(self, missing):
        self.job.window_to = self.job.window_from + timedelta(minutes=30)
        self.job.save(update_fields=["window_to"])
        ids = [f"trace-{index}" for index in range(1, 1003)]
        adapter = FixtureTelemetryImportAdapter()
        parent_pages = []

        def discover(ctx, start, end, cursor):
            offset = int(cursor or 0)
            if end - start == timedelta(minutes=30):
                parent_pages.append(offset)
                self.assertLess(offset, len(ids))
                return DiscoveryPage(
                    tuple(ids[offset : offset + 100]), str(offset + 100)
                )
            if start != self.job.window_from:
                return DiscoveryPage((), None)
            child_ids = [source_id for source_id in ids if source_id != missing]
            next_cursor = str(offset + 100) if offset + 100 < len(child_ids) else None
            return DiscoveryPage(tuple(child_ids[offset : offset + 100]), next_cursor)

        def mark_already_present(
            job, ctx, adapter, mapper, traces, summaries, *, first_batch_flushed
        ):
            traces.update(delivery_state=Delivery.ALREADY_PRESENT)
            return first_batch_flushed

        engine = self.engine(adapter)
        with (
            patch.object(adapter, "discover_stage", side_effect=discover),
            patch.object(engine, "_write_stage", side_effect=mark_already_present),
        ):
            self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        self.assertEqual(parent_pages, list(range(0, 1001, 100)))

    def test_split_retains_every_id_on_the_last_parent_page(self):
        for missing in ("trace-1002", "trace-1001"):
            with self.subTest(missing=missing):
                if missing == "trace-1001":
                    self.job = self.create_job()
                self.paginated_split(missing)
                self.assertEqual(self.job.state, State.COMPLETED_WITH_ERRORS)
                self.assertEqual(self.job.counters["discovered"], 1002)
                self.assertEqual(self.job.counters["failed"], 1)
                self.assertEqual(
                    self.job.report_summary["delivery_breakdown"],
                    {Delivery.ALREADY_PRESENT: 1001, Delivery.SOURCE_CHANGED: 1},
                )
                row = self.job.traces.get(delivery_state=Delivery.SOURCE_CHANGED)
                self.assertEqual(
                    (row.source_trace_id, row.error_category),
                    (missing, "source_changed"),
                )
                self.assertEqual(row.stage.state, Stage.SPLIT)

    @override_settings(AIVISION_TELEMETRY_IMPORT_MAX_TRACES=1001)
    def test_trace_limit_rejects_the_entire_over_limit_split_page(self):
        self.paginated_split("trace-1002")
        self.assertEqual(self.job.state, State.FAILED)
        self.assertEqual(self.job.last_error_code, "trace_limit_exceeded")
        self.assertEqual(self.job.traces.count(), 1000)
        stage = self.job.stages.get()
        self.assertEqual((stage.state, stage.cursor), (Stage.DISCOVERING, "1000"))

    def test_consecutive_empty_days_merge(self):
        self.job.window_to = self.job.window_from + timedelta(days=3)
        self.job.save(update_fields=["window_to"])
        adapter = FixtureTelemetryImportAdapter()
        with patch.object(
            adapter, "discover_stage", return_value=DiscoveryPage((), None)
        ) as discover:
            self.run_job(adapter)
        self.assertEqual(discover.call_count, 3)
        stage = self.job.stages.get()
        self.assertEqual(
            (stage.state, stage.stage_from, stage.stage_to),
            (Stage.SKIPPED, self.job.window_from, self.job.window_to),
        )
        self.forward.assert_not_called()

    def test_stage_cursor_and_page_commit_resume_together(self):
        adapter = FixtureTelemetryImportAdapter()
        engine = self.engine(adapter)
        original = adapter.discover_stage
        calls = []

        def discover(ctx, start, end, cursor):
            calls.append(cursor)
            if cursor == "next" and not engine.stopped.is_set():
                engine.stopped.set()
            return original(ctx, start, end, cursor)

        with patch.object(adapter, "discover_stage", side_effect=discover):
            engine.run_once()
        self.job.refresh_from_db()
        stage = self.job.stages.get()
        self.assertEqual(
            (self.job.state, stage.cursor, self.job.traces.count()),
            (State.RUNNING, "next", 1),
        )
        with patch.object(adapter, "discover_stage", wraps=original) as discover:
            self.run_job(adapter)
        self.assertEqual(calls, [None, "next"])
        self.assertEqual(discover.call_args.args[-1], "next")
        self.assertEqual(self.job.traces.count(), 2)

    def test_discovery_page_inserts_roll_back_when_cursor_checkpoint_fails(self):
        engine = self.engine()
        claimed = worker.claim_job()
        stage = claimed.stages.create(
            stage_from=claimed.window_from, stage_to=claimed.window_to
        )
        mapper = make_mapper(claimed.source_namespace)
        page = DiscoveryPage(("first",), "next")
        with patch.object(TelemetryImportStage, "save", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                engine._save_discovery_page(claimed, stage, mapper, page)
        stage.refresh_from_db()
        self.assertEqual(stage.cursor, "")
        self.assertEqual(stage.discovered_count, 0)
        self.assertFalse(claimed.traces.exists())
        engine._save_discovery_page(claimed, stage, mapper, page)
        self.assertEqual(claimed.traces.get().source_trace_id, "first")
        stage.refresh_from_db()
        self.assertEqual(stage.cursor, "next")

    def test_collision_preserves_both_source_ids_without_sending(self):
        with patch.object(TelemetryIdMapper, "map_trace_id", return_value="1" * 32):
            self.run_job()
        self.forward.assert_not_called()
        self.assertEqual(
            self.job.traces.filter(delivery_state=Delivery.ID_COLLISION).count(), 2
        )

    @override_settings(AIVISION_TELEMETRY_IMPORT_MAX_TRACES=1)
    def test_trace_limit_preserves_previously_committed_page(self):
        self.run_job()
        self.assertEqual(
            (self.job.state, self.job.last_error_code),
            (State.FAILED, "trace_limit_exceeded"),
        )
        self.assertEqual(self.job.stages.get().cursor, "next")
        self.assertEqual(self.job.traces.count(), 1)
        self.forward.assert_not_called()

    def test_lease_limit_and_expiry_fence_stale_worker(self):
        second = self.create_job()
        old = worker.claim_job()
        self.assertIsNone(worker.claim_job())
        TelemetryImportJob.objects.filter(pk=old.pk).update(
            lease_expires_at=timezone.now() - timedelta(seconds=1)
        )
        new = worker.claim_job()
        self.assertEqual(old.pk, new.pk)
        self.assertNotEqual(old.lease_owner, new.lease_owner)
        with self.assertRaises(worker.LeaseLost):
            self.engine()._send_batch(old, [])
        with self.assertRaises(worker.LeaseLost):
            self.engine()._finish(old, State.FAILED, "stale")
        self.forward.assert_not_called()
        second.refresh_from_db()
        self.assertEqual(second.state, State.QUEUED)

    def test_topology_change_during_source_read_halts_before_checkpoint(self):
        adapter = FixtureTelemetryImportAdapter()
        engine = self.engine(adapter)

        def discover(*args):
            self.enterContext(
                self.settings(AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS=2)
            )
            return DiscoveryPage(("new-trace",), "next")

        with patch.object(adapter, "discover_stage", side_effect=discover):
            self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, State.RUNNING)
        self.assertEqual(self.job.lease_owner, "")
        self.assertEqual(self.job.stages.get().cursor, "")
        self.assertFalse(self.job.traces.exists())
        self.forward.assert_not_called()

    def test_crash_after_send_reconciles_pending_without_redispatch(self):
        class ProcessDied(BaseException):
            pass

        self.forward.side_effect = ProcessDied
        with self.assertRaises(ProcessDied):
            self.engine().run_once()
        self.assertEqual(
            self.job.traces.filter(delivery_state=Delivery.PENDING_DISPATCH).count(), 2
        )
        TelemetryImportJob.objects.filter(pk=self.job.pk).update(
            lease_expires_at=timezone.now() - timedelta(seconds=1)
        )

        def verify(space, agent, job_key_id, expectation, **kwargs):
            trace = self.job.traces.get(mapped_trace_id=expectation.mapped_trace_id)
            self.assertEqual(
                (trace.delivery_state, trace.error_category),
                (Delivery.DELIVERY_UNCERTAIN, "interrupted_dispatch"),
            )
            return verified(space, agent, job_key_id, expectation)

        self.run_job(verify=verify)
        self.forward.assert_called_once()
        self.assertEqual(self.job.state, State.COMPLETED)

    def test_pause_between_parts_then_resume_without_repeating_first_part(self):
        adapter = MultiSpanAdapter()
        provider = StoredTraceProvider(self.job, self.clock)

        def forward(upstream, payload, *args, **kwargs):
            provider.store(payload)
            transition_job(self.space, self.user, self.job.uuid, "pause")
            return response()

        self.forward.side_effect = forward
        self.enterContext(
            self.settings(
                AIVISION_NATIVE_TRACE_HISTORY_START=(
                    self.job.window_from - timedelta(days=1)
                ).isoformat(),
            )
        )
        self.run_job(adapter, provider=provider)
        self.assertEqual(self.job.state, State.PAUSED)
        self.assertTrue(self.job.credentials_ciphertext)
        self.forward.assert_called_once()
        self.assertEqual(len(spans(self.forward.call_args.args[1])), 500)
        self.forward.reset_mock(side_effect=True)
        with (
            patch("apps.core.telemetry_import.service.touch_wake_file"),
            patch(
                "apps.core.telemetry_import.service.get_default_registry",
                return_value=self.engine(adapter).registry,
            ),
        ):
            transition_job(self.space, self.user, self.job.uuid, "resume")
        events = []
        provider.read_fault = lambda: events.append("read")

        def accept(upstream, payload, *args, **kwargs):
            events.append("write")
            provider.store(payload)
            return response()

        self.forward.side_effect = accept
        self.run_job(adapter, provider=provider)
        self.assertEqual(events, ["read", "write", "read"])
        self.forward.assert_called_once()
        self.assertEqual(len(spans(self.forward.call_args.args[1])), 1)
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(self.job.counters.get("trace_retries", 0), 0)

    def test_shutdown_between_parts_releases_running_job_for_immediate_resume(self):
        adapter = MultiSpanAdapter()
        provider = StoredTraceProvider(self.job, self.clock)
        self.enterContext(
            self.settings(
                AIVISION_NATIVE_TRACE_HISTORY_START=(
                    self.job.window_from - timedelta(days=1)
                ).isoformat(),
            )
        )
        engine = self.engine(adapter, provider=provider)
        credentials = self.job.credentials_ciphertext

        def forward(upstream, payload, *args, **kwargs):
            provider.store(payload)
            engine.stopped.set()
            return response()

        self.forward.side_effect = forward
        self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, State.RUNNING)
        self.assertEqual(self.job.lease_owner, "")
        self.assertIsNone(self.job.lease_expires_at)
        self.assertIsNone(self.job.finished_at)
        self.assertEqual(self.job.credentials_ciphertext, credentials)
        self.forward.assert_called_once()
        self.assertEqual(len(spans(self.forward.call_args.args[1])), 500)

        self.forward.reset_mock(side_effect=True)

        def accept(upstream, payload, *args, **kwargs):
            provider.store(payload)
            return response()

        self.forward.side_effect = accept
        self.run_job(adapter, provider=provider)
        self.forward.assert_called_once()
        self.assertEqual(len(spans(self.forward.call_args.args[1])), 1)
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(self.job.traces.get().delivery_state, Delivery.VERIFIED)

    def test_source_change_during_recovery_prevents_retry(self):
        adapter = MultiSpanAdapter(count=1)
        self.forward.side_effect = requests.Timeout
        self.run_job(adapter)
        trace = self.job.traces.get()
        digest = trace.payload_digest
        TelemetryImportJob.objects.filter(pk=self.job.pk).update(state=State.QUEUED)
        adapter.span_bytes = 50
        self.run_job(
            adapter,
            verify=lambda *_, **__: VerificationResult(
                Delivery.VERIFY_MISMATCH, retryable_part_indices=(0,)
            ),
            settling_timeout_seconds=0,
        )
        trace.refresh_from_db()
        self.assertEqual(trace.delivery_state, Delivery.SOURCE_CHANGED)
        self.assertEqual(trace.payload_digest, digest)
        self.forward.assert_called_once()

    def test_resuming_paused_job_preserves_previous_trace_failures(self):
        self.job.state = State.PAUSED
        self.job.last_error_code = "verify_mismatch_circuit_breaker"
        self.job.last_error_message = "Too many consecutive mismatches"
        self.job.counters = {"failed": 2}
        self.job.save(
            update_fields=["state", "counters", "last_error_code", "last_error_message"]
        )
        self.assertIsNone(self.job.finished_at)
        self.assertEqual(self.job.report_summary, {})
        stage = self.job.stages.create(
            stage_from=self.job.window_from,
            stage_to=self.job.window_to,
            failed_count=2,
        )
        mapper = make_mapper(self.job.source_namespace)
        for state, category in (
            (Delivery.SOURCE_FAILED, "source_timeout"),
            (Delivery.VERIFY_MISMATCH, "span_digest_mismatch"),
        ):
            self.job.traces.create(
                stage=stage,
                source_trace_id=state,
                mapped_trace_id=mapper.map_trace_id(state),
                delivery_state=state,
                attempts=3,
                error_category=category,
            )
        before = list(self.job.traces.order_by("pk").values())

        with self.settings(
            AIVISION_NATIVE_TRACE_HISTORY_START=(
                self.job.window_from - timedelta(days=1)
            ).isoformat(),
        ):
            queued = transition_job(self.space, self.user, self.job.uuid, "resume")
        self.assertEqual(queued.state, State.QUEUED)
        self.assertIsNone(queued.finished_at)
        self.assertEqual(queued.report_summary, {})
        self.assertEqual(queued.last_error_code, self.job.last_error_code)
        self.assertEqual(queued.last_error_message, self.job.last_error_message)

        claimed = worker.claim_job()
        claimed.refresh_from_db()
        self.assertEqual(claimed.pk, self.job.pk)
        self.assertEqual(claimed.state, State.RUNNING)
        self.assertEqual(
            (claimed.last_error_code, claimed.last_error_message), ("", "")
        )
        self.assertEqual(claimed.counters["failed"], 2)
        self.assertEqual(claimed.stages.get().failed_count, 2)
        self.assertEqual(list(claimed.traces.order_by("pk").values()), before)

    def test_unclaimed_retry_survives_pause_and_resume_until_claim(self):
        self.job.state = State.COMPLETED_WITH_ERRORS
        self.job.last_error_code = "source_timeout"
        self.job.last_error_message = "Source request timed out"
        self.job.counters = {"failed": 1}
        self.job.report_summary = {"delivery_breakdown": {Delivery.SOURCE_FAILED: 1}}
        self.job.save(
            update_fields=[
                "state",
                "counters",
                "report_summary",
                "last_error_code",
                "last_error_message",
            ]
        )
        stage = self.job.stages.create(
            stage_from=self.job.window_from,
            stage_to=self.job.window_to,
            state=Stage.COMPLETED,
            failed_count=1,
        )
        trace = self.job.traces.create(
            stage=stage,
            source_trace_id="failed-trace",
            mapped_trace_id=make_mapper(self.job.source_namespace).map_trace_id(
                "failed-trace"
            ),
            delivery_state=Delivery.SOURCE_FAILED,
            attempts=3,
            error_category="source_timeout",
        )
        with self.settings(
            AIVISION_NATIVE_TRACE_HISTORY_START=(
                self.job.window_from - timedelta(days=1)
            ).isoformat(),
        ):
            retry = transition_job(self.space, self.user, self.job.uuid, "retry-failed")
            self.assertEqual(retry.state, State.QUEUED)
            self.assertIsNotNone(retry.finished_at)
            paused = transition_job(self.space, self.user, self.job.uuid, "pause")
            self.assertEqual(paused.state, State.PAUSED)
            queued = transition_job(self.space, self.user, self.job.uuid, "resume")
        self.assertEqual(queued.state, State.QUEUED)
        self.assertEqual(paused.finished_at, retry.finished_at)
        self.assertEqual(queued.finished_at, retry.finished_at)
        self.assertEqual(queued.report_summary, self.job.report_summary)
        self.assertEqual(queued.last_error_code, self.job.last_error_code)
        self.assertEqual(queued.last_error_message, self.job.last_error_message)
        self.assertEqual(queued.counters["failed"], 1)
        trace.refresh_from_db()
        self.assertEqual(
            (trace.delivery_state, trace.attempts, trace.error_category),
            (Delivery.SOURCE_FAILED, 3, "source_timeout"),
        )

        claimed = worker.claim_job()
        self.assertEqual(claimed.pk, self.job.pk)
        claimed.refresh_from_db()
        self.assertEqual(claimed.state, State.RUNNING)
        self.assertIsNone(claimed.finished_at)
        self.assertEqual(claimed.report_summary, {})
        self.assertEqual(
            (claimed.last_error_code, claimed.last_error_message), ("", "")
        )
        self.assertEqual(claimed.counters["failed"], 0)
        self.assertEqual(claimed.stages.get().failed_count, 0)
        trace.refresh_from_db()
        self.assertEqual(
            (trace.delivery_state, trace.attempts, trace.error_category),
            (Delivery.DISCOVERED, 0, ""),
        )

    def test_retry_failed_claim_resets_audit_then_reconciles_only_failed_traces(self):
        adapter = FixtureTelemetryImportAdapter()
        good, source_failed, mismatched = adapter.trace_ids = (
            "verified-trace",
            "source-failed-trace",
            "mismatched-trace",
        )
        mapper = make_mapper(self.job.source_namespace)
        mismatch_id = mapper.map_trace_id(mismatched)
        fetch = adapter.fetch_and_build_trace

        def initial_fetch(ctx, source_id, *args, **kwargs):
            if source_id == source_failed:
                raise SourceFetchError("fixture-secret")
            return fetch(ctx, source_id, *args, **kwargs)

        def initial_readback(space, agent, job_key_id, expectation, **kwargs):
            if expectation.mapped_trace_id == mismatch_id:
                return VerificationResult(Delivery.VERIFY_MISMATCH)
            return verified(space, agent, job_key_id, expectation)

        with patch.object(adapter, "fetch_and_build_trace", side_effect=initial_fetch):
            self.run_job(adapter, verify=initial_readback)
        self.assertEqual(self.job.state, State.COMPLETED_WITH_ERRORS)
        self.assertEqual(self.job.counters["failed"], 2)
        old_rows = {row["source_trace_id"]: row for row in self.job.traces.values()}
        audit = self.job.report_summary
        with self.settings(
            AIVISION_NATIVE_TRACE_HISTORY_START=(
                self.job.window_from - timedelta(days=1)
            ).isoformat(),
        ):
            queued = transition_job(
                self.space, self.user, self.job.uuid, "retry-failed"
            )
        self.assertEqual(queued.state, State.QUEUED)
        self.assertIsNotNone(self.job.finished_at)
        self.assertEqual(queued.finished_at, self.job.finished_at)
        self.assertEqual(queued.report_summary, audit)
        self.assertEqual(queued.counters["failed"], 2)
        self.assertEqual(queued.stages.get().failed_count, 2)
        self.assertEqual(
            {row["source_trace_id"]: row for row in queued.traces.values()}, old_rows
        )

        claimed = worker.claim_job()
        self.assertEqual(claimed.pk, queued.pk)
        self.assertEqual(claimed.state, State.RUNNING)
        self.assertIsNone(claimed.finished_at)
        self.assertEqual(claimed.report_summary, {})
        self.assertEqual(claimed.counters["failed"], 0)
        self.assertEqual(claimed.counters["verified"], 1)
        self.assertEqual(claimed.stages.get().failed_count, 0)
        self.assertEqual(
            dict(claimed.traces.values_list("source_trace_id", "delivery_state")),
            {
                good: Delivery.VERIFIED,
                source_failed: Delivery.DISCOVERED,
                mismatched: Delivery.DELIVERY_UNCERTAIN,
            },
        )

        read_ids = []

        def retry_readback(
            space,
            agent,
            job_key_id,
            expectation,
            *,
            check_full_inventory: bool = False,
            **kwargs,
        ):
            self.assertTrue(check_full_inventory)
            read_ids.append(expectation.mapped_trace_id)
            if len(read_ids) == 1:
                return VerificationResult(
                    Delivery.VERIFY_MISMATCH, retryable_part_indices=(0,)
                )
            return verified(space, agent, job_key_id, expectation)

        self.forward.reset_mock()
        self.engine(
            adapter, retry_readback, settling_timeout_seconds=0
        ).run_claimed_job(claimed)
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(self.job.counters["failed"], 0)
        self.assertEqual(self.job.counters["verified"], 3)
        self.assertEqual(
            self.job.report_summary["delivery_breakdown"], {Delivery.VERIFIED: 3}
        )
        self.assertEqual(
            self.job.traces.filter(source_trace_id=good).values().get(), old_rows[good]
        )
        self.assertEqual(
            read_ids, [mismatch_id, mismatch_id, mapper.map_trace_id(source_failed)]
        )
        self.assertCountEqual(
            [
                span.trace_id.hex()
                for call in self.forward.call_args_list
                for span in spans(call.args[1])
            ],
            [mismatch_id, mapper.map_trace_id(source_failed)],
        )

    def test_production_langfuse_adapter_imports_the_sample_through_the_worker(self):
        self.job.delete()
        alpha, beta = build_langfuse_v3_sample_dataset()
        server = self.enterContext(LocalLangfuseV3Server([alpha, beta]))
        self.enterContext(
            self.settings(
                AIVISION_TELEMETRY_IMPORT_ALLOWED_HOSTS=[server.base_url],
                AIVISION_NATIVE_TRACE_HISTORY_START=(
                    PRIMARY_WINDOW_FROM - timedelta(days=1)
                ).isoformat(),
            )
        )

        def queue_job(*, replay=False):
            job = create_job(
                self.space,
                self.user,
                {
                    "source_type": "langfuse",
                    "host": server.base_url,
                    "public_key": alpha.public_key,
                    "secret_key": alpha.secret_key,
                    "source_project_id": alpha.project_id,
                    "target_agent_uuid": self.agent.uuid,
                    "window_from": PRIMARY_WINDOW_FROM,
                    "window_to": SECONDARY_WINDOW_TO,
                    "rate_limit_rps": 1000,
                },
            )
            job = check_job(self.space, self.user, job.uuid)
            self.assertEqual(job.state, State.READY, job.preflight_result)
            self.assertEqual(
                "overlapping_source_window" in job.preflight_result["warnings"], replay
            )
            job = transition_job(self.space, self.user, job.uuid, "start")
            self.assertEqual(job.state, State.QUEUED)
            return job

        job = queue_job()
        job_key_id = writer.import_job_key_id(job)
        credentials = (
            alpha.public_key,
            alpha.secret_key,
            base64.b64encode(
                f"{alpha.public_key}:{alpha.secret_key}".encode()
            ).decode(),
        )
        captured = {}

        def capture(upstream, payload, token, *, content_type):
            claims = verify_ingest_token(token)
            self.assertEqual(claims["kid"], job_key_id)
            self.assertEqual(claims["sp"], str(self.space.uuid))
            self.assertEqual(claims["aid"], str(self.agent.uuid))
            for credential in credentials:
                self.assertNotIn(credential.encode(), payload)
                self.assertNotIn(credential, json.dumps(claims))
            for resource in ExportTraceServiceRequest.FromString(
                payload
            ).resource_spans:
                trace_ids = {
                    span.trace_id.hex()
                    for scope in resource.scope_spans
                    for span in scope.spans
                }
                self.assertEqual(len(trace_ids), 1)
                trace_id = trace_ids.pop()
                # Model the trusted attributes stamped by the collector.
                stamped = {
                    "aivision.space.id": claims["sp"],
                    "aivision.agent.id": claims["aid"],
                    "aivision.ingest.key_id": claims["kid"],
                }
                for key, value in stamped.items():
                    resource.resource.attributes.add(key=key).value.string_value = value
                captured.setdefault(
                    trace_id, ExportTraceServiceRequest()
                ).resource_spans.add().CopyFrom(resource)
            return response()

        def get_trace_detail(query):
            self.assertEqual(query.space, self.space)
            self.assertEqual(query.get_param("agent_uuid"), str(self.agent.uuid))
            if query.trace_id not in captured:
                return {"traceId": query.trace_id, "spans": []}
            payload = captured[query.trace_id].SerializeToString()
            detail = otlp_bytes_to_trace_detail(payload)
            lower_ns = query.get_param("from") * 1_000_000
            upper_ns = query.get_param("to") * 1_000_000
            detail["spans"] = [
                span
                for span in detail["spans"]
                if lower_ns <= span["start_time_unix_nano"] < upper_ns
            ]
            detail["meta"] = {
                "complete": True,
                "expectedSpanCount": len(detail["spans"]),
                "timeBoundary": "fromInclusiveToExclusive",
            }
            return detail

        self.forward.side_effect = capture
        in_memory_provider = SimpleNamespace(
            get_trace_detail=get_trace_detail,
            count_trace_spans=lambda query: len(get_trace_detail(query)["spans"]),
        )
        verifier = SignozTelemetryImportVerifier(provider=in_memory_provider)
        engine = worker.TelemetryImportWorker(
            writer=self.writer,
            verifier=verifier,
            clock=self.clock.now,
            sleeper=self.clock.sleep,
        )
        self.assertIs(engine.registry, default_registry)
        claimed = worker.claim_job()
        self.assertEqual(claimed.pk, job.pk)
        engine.run_claimed_job(claimed)
        job.refresh_from_db()

        self.assertEqual(job.state, State.COMPLETED_WITH_ERRORS, job.report_summary)
        manifest = build_expected_manifest(
            origin=server.base_url,
            project_id=alpha.project_id,
            agent_uuid=str(self.agent.uuid),
            dataset=alpha,
        )
        self.assertEqual(job.source_namespace, manifest["namespace"])
        deliverable = [
            trace for trace in manifest["traces"] if trace["observation_count"]
        ]
        self.assertCountEqual(
            captured, [trace["mapped_trace_id"] for trace in deliverable]
        )
        self.assertEqual(job.counters["verified"], len(deliverable))
        self.assertEqual(job.counters["failed"], 1)
        self.assertEqual(
            job.report_summary["left_behind"],
            {"scores_left_behind": 3, "window_bounded": True},
        )
        self.assertEqual(job.counters["unresolved_media"], 2)
        self.assertEqual(job.counters["end_time_missing"], 1)
        self.assertFalse(
            any(
                entry["path"].startswith("/api/public/traces/")
                for entry in server.request_log
            )
        )
        for expected in deliverable:
            row = job.traces.get(source_trace_id=expected["source_trace_id"])
            expectation = VerificationExpectation.from_dict(
                row.verification_expectation
            )
            self.assertEqual(row.delivery_state, Delivery.VERIFIED)
            self.assertEqual(row.mapped_trace_id, expected["mapped_trace_id"])
            self.assertEqual(row.mapped_session_id, expected["mapped_session_id"] or "")
            self.assertEqual(
                row.source_observation_count, expected["observation_count"]
            )
            self.assertCountEqual(
                expectation.expected_span_ids, expected["span_ids"].values()
            )
            self.assertEqual(
                expectation.mapped_session_id, expected["mapped_session_id"]
            )
            self.assertEqual(
                (row.observed_start_ns, row.observed_end_ns),
                (expectation.expected_start_ns, expectation.expected_end_ns),
            )
        self.assertEqual(
            job.traces.get(source_trace_id="trace-zero-observations").delivery_state,
            Delivery.TRACE_WITHOUT_OBSERVATIONS,
        )

        self.forward.reset_mock()
        replay = queue_job(replay=True)
        claimed = worker.claim_job()
        self.assertEqual(claimed.pk, replay.pk)
        engine.run_claimed_job(claimed)
        replay.refresh_from_db()
        self.assertEqual(
            replay.state, State.COMPLETED_WITH_ERRORS, replay.report_summary
        )
        self.assertEqual(
            dict(replay.traces.values_list("source_trace_id", "delivery_state")),
            {
                **{
                    trace["source_trace_id"]: Delivery.ALREADY_PRESENT
                    for trace in deliverable
                },
                "trace-zero-observations": Delivery.TRACE_WITHOUT_OBSERVATIONS,
            },
        )
        self.assertEqual(
            replay.report_summary["left_behind"], job.report_summary["left_behind"]
        )
        self.forward.assert_not_called()

        persisted_and_public = json.dumps(
            {
                "jobs": list(
                    TelemetryImportJob.objects.filter(
                        pk__in=[job.pk, replay.pk]
                    ).values()
                ),
                "responses": [
                    _job_payload(item, detail=True) for item in (job, replay)
                ],
                "journals": [list(item.traces.values()) for item in (job, replay)],
                "audit": list(
                    SpaceOperationLog.objects.filter(space_id=self.space.pk).values()
                ),
            },
            default=str,
        )
        for credential in credentials:
            self.assertNotIn(credential, persisted_and_public)

    def test_scores_audit_failure_does_not_fail_a_completed_import(self):
        adapter = FixtureTelemetryImportAdapter()
        with (
            patch.object(
                adapter, "audit_left_behind", side_effect=RuntimeError("fixture-secret")
            ),
            self.assertLogs(worker.logger, level="WARNING") as logs,
        ):
            self.run_job(adapter, verify=verified)
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(
            self.job.report_summary["left_behind"],
            {
                "scores_left_behind": None,
                "window_bounded": True,
                "reason": "scores_count_unavailable",
            },
        )
        self.assertNotIn("fixture-secret", "\n".join(logs.output))

    def test_cancel_before_dispatch_and_between_parts(self):
        for between_parts in (False, True):
            with self.subTest(between_parts=between_parts):
                adapter = MultiSpanAdapter()
                build = adapter.fetch_and_build_trace

                def cancel():
                    transition_job(self.space, self.user, self.job.uuid, "cancel")

                def build_trace(*args, build=build, **kwargs):
                    cancel()
                    return build(*args, **kwargs)

                def forward(*args, **kwargs):
                    cancel()
                    return response()

                if between_parts:
                    self.job = self.create_job()
                    self.forward.side_effect = forward
                else:
                    adapter.fetch_and_build_trace = build_trace
                self.run_job(adapter)
                self.assertEqual(self.forward.call_count, int(between_parts))
                self.assertEqual(self.job.state, State.CANCELLED)
                self.assertEqual(self.job.credentials_ciphertext, "")
                self.assertFalse(self.job.lease_owner)
                trace = self.job.traces.get()
                self.assertEqual(
                    trace.delivery_state,
                    Delivery.DELIVERY_UNCERTAIN
                    if between_parts
                    else Delivery.DISCOVERED,
                )

    def test_expired_cancelling_job_reconciles_and_erases_without_retry(self):
        old = worker.claim_job()
        mapper = make_mapper(old.source_namespace)
        trace = old.traces.create(
            source_trace_id="a",
            mapped_trace_id=mapper.map_trace_id("a"),
            delivery_state=Delivery.PENDING_DISPATCH,
            part_manifest=[{"index": 0, "span_ids": ["01"], "state": "sending"}],
            verification_expectation=journal_expectation(
                mapper.map_trace_id("a"), "01"
            ),
        )
        TelemetryImportJob.objects.filter(pk=old.pk).update(
            state=State.CANCELLING,
            lease_expires_at=timezone.now() - timedelta(seconds=1),
        )
        verify = Mock(return_value=VerificationResult(Delivery.ABSENT_AFTER_WRITE))
        self.run_job(verify=verify)
        verify.assert_called_once()
        self.forward.assert_not_called()
        self.assertEqual(self.job.state, State.CANCELLED)
        self.assertEqual(self.job.credentials_ciphertext, "")
        self.assertIsNotNone(self.job.finished_at)
        trace.refresh_from_db()
        self.assertEqual(trace.delivery_state, Delivery.DELIVERY_UNCERTAIN)
        self.assertEqual(trace.error_category, "cancelled_before_settled")

    def test_shutdown_during_cancellation_readback_releases_job_for_immediate_resume(
        self,
    ):
        credentials = self.job.credentials_ciphertext
        TelemetryImportJob.objects.filter(pk=self.job.pk).update(state=State.CANCELLING)
        mapper = make_mapper(self.job.source_namespace)
        for source_id in ("first", "second"):
            span_id = mapper.map_span_id(source_id, "observation")
            self.job.traces.create(
                source_trace_id=source_id,
                mapped_trace_id=mapper.map_trace_id(source_id),
                delivery_state=Delivery.PENDING_DISPATCH,
                part_manifest=[{"index": 0, "span_ids": [span_id], "state": "sending"}],
                verification_expectation=journal_expectation(
                    mapper.map_trace_id(source_id), span_id
                ),
            )

        def interrupt(space, agent, job_key_id, expectation, **kwargs):
            engine.stopped.set()
            return verified(space, agent, job_key_id, expectation)

        readback = Mock(side_effect=interrupt)
        engine = self.engine(verify=readback)
        self.assertTrue(engine.run_once())
        readback.assert_called_once()
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, State.CANCELLING)
        self.assertEqual(self.job.lease_owner, "")
        self.assertIsNone(self.job.lease_expires_at)
        self.assertIsNone(self.job.finished_at)
        self.assertEqual(self.job.credentials_ciphertext, credentials)
        self.assertEqual(
            self.job.traces.filter(
                delivery_state=Delivery.DELIVERY_UNCERTAIN,
                error_category="interrupted_dispatch",
            ).count(),
            2,
        )

        readback = Mock(return_value=VerificationResult(Delivery.ABSENT_AFTER_WRITE))
        self.run_job(verify=readback)
        self.assertEqual(readback.call_count, 2)
        self.forward.assert_not_called()
        self.assertEqual(self.job.state, State.CANCELLED)
        self.assertEqual(self.job.credentials_ciphertext, "")
        self.assertIsNotNone(self.job.finished_at)
        self.assertEqual(
            self.job.traces.filter(delivery_state=Delivery.DELIVERY_UNCERTAIN).count(),
            2,
        )

    def test_disabled_agent_or_datasource_stops_at_next_part(self):
        for field in ("agent", "data_source"):
            with self.subTest(field=field):

                def forward(*args, field=field, **kwargs):
                    if field == "agent":
                        Agent.objects.filter(pk=self.agent.pk).update(status=0)
                    else:
                        DataSource.objects.filter(pk=self.target_source.pk).update(
                            config={}
                        )
                    return response()

                self.forward.side_effect = forward
                self.run_job(MultiSpanAdapter())
                self.forward.assert_called_once()
                self.assertEqual(
                    self.job.last_error_code,
                    f"target_{'agent' if field == 'agent' else 'datasource'}_unavailable",
                )
                self.assertEqual(self.job.state, State.FAILED)
                self.assertFalse(self.job.lease_owner)
                if field == "agent":
                    Agent.objects.filter(pk=self.agent.pk).update(status=1)
                    self.job = self.create_job()
                    self.forward.reset_mock()

    def test_first_verified_trace_activates_pending_agent(self):
        Agent.objects.filter(pk=self.agent.pk).update(status=2)
        self.run_job(verify=verified)
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.status, 1)
        self.assertEqual(
            self.job.traces.filter(delivery_state=Delivery.VERIFIED).count(), 2
        )

    def test_unexpected_job_exception_is_sanitized_and_next_job_runs(self):
        adapter = FixtureTelemetryImportAdapter()
        with patch.object(
            adapter, "discover_stage", side_effect=RuntimeError("fixture-secret")
        ):
            self.run_job(adapter)
        self.assertEqual(self.job.state, State.FAILED)
        self.assertEqual(self.job.last_error_code, "telemetry_import_worker_error")
        self.assertEqual(self.job.last_error_message, "")
        self.assertFalse(self.job.lease_owner)
        self.job = self.create_job()
        self.run_job(verify=verified)
        self.assertEqual(self.job.state, State.COMPLETED)

    def test_collector_auth_failure_is_terminal(self):
        self.forward.return_value = response(403)
        self.run_job()
        self.forward.assert_called_once()
        self.assertEqual(self.job.last_error_code, "collector_auth_failed")
        self.assertEqual(self.job.state, State.FAILED)

    def test_auto_close_and_bounded_prune(self):
        now = timezone.now()
        TelemetryImportJob.objects.filter(pk=self.job.pk).update(
            state=State.FAILED, finished_at=now - timedelta(days=7)
        )
        closed = self.create_job(state=State.CLOSED, closed_at=now - timedelta(days=30))
        young = self.create_job(state=State.CLOSED, closed_at=now - timedelta(days=29))
        TelemetryImportTrace.objects.bulk_create(
            [
                TelemetryImportTrace(
                    job=closed,
                    source_trace_id=str(index),
                    mapped_trace_id=f"{index:032x}",
                )
                for index in range(3)
            ]
        )
        with patch.object(worker, "JOURNAL_CHUNK_SIZE", 2):
            self.assertTrue(worker.sweep_retention(now))
        self.job.refresh_from_db()
        closed.refresh_from_db()
        self.assertEqual(self.job.state, State.CLOSED)
        self.assertEqual(self.job.credentials_ciphertext, "")
        self.assertEqual(self.job.closed_at, now)
        self.assertEqual(closed.traces.count(), 1)
        self.assertIsNone(closed.journal_pruned_at)
        self.assertTrue(worker.sweep_retention(now))
        closed.refresh_from_db()
        young.refresh_from_db()
        self.assertFalse(closed.traces.exists())
        self.assertEqual(closed.journal_pruned_at, now)
        self.assertIsNone(young.journal_pruned_at)


@job_settings
class SubBatchWorkerTests(JobFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            self.settings(
                AIVISION_NATIVE_TRACE_HISTORY_START=(
                    self.job.window_from - timedelta(days=1)
                ).isoformat(),
            )
        )
        self.adapter = MultiSpanAdapter(count=1)
        self.adapter.trace_ids = tuple(f"trace-{i}" for i in range(1, 36))
        self.fetch = self.enterContext(
            patch.object(
                self.adapter,
                "fetch_and_build_trace",
                wraps=self.adapter.fetch_and_build_trace,
            )
        )
        self.provider = StoredTraceProvider(self.job, self.clock)
        self.forward.side_effect = self.store_batch

    def store_batch(self, upstream, payload, *args, **kwargs):
        self.provider.store(payload)
        return response()

    def run_job(self, **options):
        super().run_job(self.adapter, provider=self.provider, **options)

    def assert_writes(self, *batch_sizes):
        batches = [spans(call.args[1]) for call in self.forward.call_args_list]
        self.assertEqual([len(batch) for batch in batches], list(batch_sizes))
        mapper = make_mapper(self.job.source_namespace)
        self.assertEqual(
            [span.trace_id.hex() for batch in batches for span in batch],
            [
                mapper.map_trace_id(id_)
                for id_ in self.adapter.trace_ids[: sum(batch_sizes)]
            ],
        )

    def verified_ids(self):
        return list(
            self.job.traces.filter(delivery_state=Delivery.VERIFIED)
            .order_by("pk")
            .values_list("source_trace_id", flat=True)
        )

    def assert_verified_prefix(self, size):
        self.assertEqual(
            list(
                self.job.traces.order_by("pk").values_list("delivery_state", flat=True)
            ),
            [Delivery.VERIFIED] * size
            + [Delivery.DISCOVERED] * (len(self.adapter.trace_ids) - size),
        )

    def test_sub_batch_defaults(self):
        self.assertEqual(worker.INITIAL_SUB_BATCH_TRACES, 5)
        self.assertEqual(worker.SUB_BATCH_TRACES, 100)
        self.assertEqual(worker.INITIAL_BATCH_WAIT_SECONDS, 5.0)
        self.assertEqual(worker.STEADY_BATCH_WAIT_SECONDS, 30.0)

    def test_single_stage_verifies_first_batch_before_fetching_later_traces(self):
        self.adapter.trace_ids = tuple(f"trace-{i}" for i in range(1, 111))
        verified_before_fetch = {}

        def fetch(ctx, source_id, *args, **kwargs):
            if source_id in ("trace-5", "trace-6", "trace-106"):
                verified_before_fetch[source_id] = self.verified_ids()
            return DEFAULT

        self.fetch.side_effect = fetch
        self.run_job()

        self.assertEqual(self.job.stages.count(), 1)
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assert_writes(5, 100, 5)
        self.assert_verified_prefix(110)
        self.assertEqual(
            verified_before_fetch,
            {
                "trace-5": [],
                "trace-6": list(self.adapter.trace_ids[:5]),
                "trace-106": list(self.adapter.trace_ids[:105]),
            },
        )

    def test_later_stage_uses_steady_state_limit(self):
        self.job.window_to += timedelta(days=1)
        self.job.save(update_fields=["window_to"])
        self.adapter.trace_ids = self.adapter.trace_ids[:8]

        def discover(ctx, stage_from, stage_to, cursor):
            ids = self.adapter.trace_ids
            return DiscoveryPage(
                ids[:2] if stage_from == self.job.window_from else ids[2:], None
            )

        with patch.object(self.adapter, "discover_stage", side_effect=discover):
            self.run_job(initial_sub_batch_traces=3, sub_batch_traces=4)

        self.assertEqual(self.job.stages.count(), 2)
        self.assert_writes(2, 4, 2)
        self.assert_verified_prefix(8)

    def test_batch_timeout_includes_first_trace_fetch(self):
        self.adapter.trace_ids = self.adapter.trace_ids[:3]
        verified_before_second_fetch = []

        def fetch(ctx, source_id, *args, **kwargs):
            if source_id == "trace-1":
                self.clock.sleep(1.5)
            elif source_id == "trace-2":
                verified_before_second_fetch.extend(self.verified_ids())
            return DEFAULT

        self.fetch.side_effect = fetch
        self.run_job(initial_batch_wait_seconds=1.0)

        self.assertEqual(verified_before_second_fetch, ["trace-1"])
        self.assert_writes(1, 2)
        self.assert_verified_prefix(3)

    def test_slow_source_uses_initial_and_steady_wait_limits(self):
        fetch_delays = [2.0, 2.0, 1.0] + [1.0] * 31
        self.adapter.trace_ids = tuple(
            f"trace-{i}" for i in range(1, len(fetch_delays) + 1)
        )
        delays = iter(fetch_delays)
        write_times = []

        def fetch(*args, **kwargs):
            self.clock.sleep(next(delays))
            return DEFAULT

        def forward(*args, **kwargs):
            write_times.append(self.clock.now())
            return self.store_batch(*args, **kwargs)

        self.fetch.side_effect = fetch
        self.forward.side_effect = forward
        self.run_job()

        self.assert_writes(3, 30, 1)
        self.assertEqual(write_times, [5.0, 35.0, 36.0])
        self.assert_verified_prefix(34)

    def test_batch_timeout_flushes_during_skipped_traces(self):
        self.adapter.trace_ids = self.adapter.trace_ids[:5]
        verified_before_fourth_fetch = []

        def fetch(ctx, source_id, *args, **kwargs):
            if source_id in ("trace-2", "trace-3", "trace-4"):
                if source_id == "trace-4":
                    verified_before_fourth_fetch.extend(self.verified_ids())
                self.clock.sleep(3)
                return MultiSpanAdapter(count=0).fetch_and_build_trace(
                    ctx, source_id, *args, **kwargs
                )
            return DEFAULT

        self.fetch.side_effect = fetch
        self.run_job()

        self.assertEqual(verified_before_fourth_fetch, ["trace-1"])
        self.assertEqual(self.verified_ids(), ["trace-1", "trace-5"])
        self.assertEqual(self.forward.call_count, 2)
        self.assertEqual(
            self.job.traces.filter(
                delivery_state=Delivery.TRACE_WITHOUT_OBSERVATIONS
            ).count(),
            3,
        )

    def test_span_limit_flushes_below_trace_limit(self):
        self.adapter.trace_ids = self.adapter.trace_ids[:4]
        self.adapter.count = batching.MAX_BATCH_SPANS // 2
        self.forward.side_effect = None
        super().run_job(self.adapter, verified)

        self.assertEqual(
            [len(spans(call.args[1])) for call in self.forward.call_args_list],
            [batching.MAX_BATCH_SPANS] * 2,
        )
        self.assert_verified_prefix(4)

    def test_byte_limit_flushes_below_trace_limit(self):
        self.adapter.trace_ids = self.adapter.trace_ids[:3]
        self.adapter.span_bytes = batching.MAX_BATCH_BYTES // 2
        self.forward.side_effect = None
        super().run_job(self.adapter, verified)

        self.assert_writes(1, 1, 1)
        for call in self.forward.call_args_list:
            self.assertLessEqual(len(call.args[1]), batching.MAX_BATCH_BYTES)
        self.assert_verified_prefix(3)

    def test_overflow_flush_starts_a_fresh_batch_timer_after_slow_verification(self):
        self.adapter.trace_ids = self.adapter.trace_ids[:4]

        def slow_verify(*args, **kwargs):
            self.clock.sleep(worker.STEADY_BATCH_WAIT_SECONDS)
            return verified(*args, **kwargs)

        with patch.object(worker, "MAX_BATCH_SPANS", 2):
            super().run_job(self.adapter, slow_verify)

        self.assert_writes(2, 2)
        self.assert_verified_prefix(4)

    def test_pause_and_resume_uses_steady_state_without_duplicate_writes(self):
        def fetch(ctx, source_id, *args, **kwargs):
            if source_id == "trace-6":
                transition_job(self.space, self.user, self.job.uuid, "pause")
            return DEFAULT

        self.fetch.side_effect = fetch
        self.run_job()
        self.assertEqual(self.job.state, State.PAUSED)
        self.assert_writes(5)
        self.assert_verified_prefix(5)
        self.assertFalse(
            self.job.traces.filter(
                delivery_state=Delivery.DISCOVERED,
                source_observation_count__isnull=False,
            ).exists()
        )

        self.fetch.side_effect = None
        transition_job(self.space, self.user, self.job.uuid, "resume")
        self.run_job(sub_batch_traces=25)
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assert_writes(5, 25, 5)
        self.assert_verified_prefix(35)

    def test_cancel_discards_buffered_sub_batch_and_preserves_verified_traces(self):
        def fetch(ctx, source_id, *args, **kwargs):
            if source_id == "trace-7":
                transition_job(self.space, self.user, self.job.uuid, "cancel")
            return DEFAULT

        self.fetch.side_effect = fetch
        self.run_job()

        self.assertEqual(self.job.state, State.CANCELLED)
        self.assert_writes(5)
        self.assert_verified_prefix(5)
        self.assertEqual(self.fetch.call_count, 7)
        buffered = self.job.traces.get(source_trace_id="trace-6")
        self.assertEqual(buffered.source_observation_count, 1)
        self.assertEqual(buffered.attempts, 0)

    def test_expired_lease_recovers_mid_stage_and_replay_skips_writes(self):
        class ProcessDied(BaseException):
            pass

        def fetch(ctx, source_id, *args, **kwargs):
            if source_id == "trace-7":
                raise ProcessDied
            return DEFAULT

        self.fetch.side_effect = fetch
        with self.assertRaises(ProcessDied):
            self.run_job()
        self.assert_writes(5)
        self.assert_verified_prefix(5)
        self.assertEqual(self.job.stages.get().state, Stage.FETCHING)
        TelemetryImportJob.objects.filter(pk=self.job.pk).update(
            lease_expires_at=timezone.now() - timedelta(seconds=1)
        )

        self.fetch.side_effect = None
        self.run_job(sub_batch_traces=25)
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assert_writes(5, 25, 5)
        self.assert_verified_prefix(35)

        self.job = self.create_job(
            window_from=self.job.window_from, window_to=self.job.window_to
        )
        self.provider.job = self.job
        self.run_job()
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(
            self.job.traces.filter(delivery_state=Delivery.ALREADY_PRESENT).count(), 35
        )
        self.assert_writes(5, 25, 5)


@job_settings
class RetentionReportTests(JobFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def url(self, job, endpoint):
        return (
            f"/api/v1/spaces/{self.space.uuid}/telemetry-imports/{job.uuid}/{endpoint}"
        )

    def add_unchanged_trace(self, job):
        job.traces.create(
            source_trace_id="unchanged",
            mapped_trace_id="1" * 32,
            delivery_state=Delivery.ALREADY_PRESENT,
            source_observation_count=1,
            expected_span_count=1,
            source_completeness="complete",
        )

    def assert_frozen_report(self, job):
        job.refresh_from_db()
        result = self.client.get(self.url(job, "report"))
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["data"], job.report_summary["compact_report"])
        for endpoint in ("verified-traces", "imported-trace-ids"):
            self.assertEqual(self.client.get(self.url(job, endpoint)).status_code, 410)

    def test_auto_and_manual_close_keep_equivalent_unchanged_reports_after_pruning(
        self,
    ):
        now = timezone.now()
        close_at = now + timedelta(days=7)
        manual = self.create_job(
            state=State.COMPLETED,
            finished_at=now,
            window_from=self.job.window_from,
            window_to=self.job.window_to,
        )
        TelemetryImportJob.objects.filter(pk=self.job.pk).update(
            state=State.COMPLETED, finished_at=now
        )
        for job in (manual, self.job):
            self.add_unchanged_trace(job)
        with (
            patch.object(timezone, "now", return_value=close_at),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertEqual(
                self.client.post(self.url(manual, "close")).status_code, 200
            )
            self.assertTrue(worker.sweep_retention(close_at))

        reports = []
        for job in (manual, self.job):
            job.refresh_from_db()
            self.assertEqual(job.credentials_ciphertext, "")
            self.assertEqual(job.report_summary["execution_outcome"], State.COMPLETED)
            navigation = self.client.get(self.url(job, "verified-traces"))
            self.assertEqual(navigation.status_code, 200)
            self.assertEqual(navigation.json()["data"]["status"], "unchanged_only")
            result = self.client.get(self.url(job, "report"))
            self.assertEqual(result.status_code, 200)
            reports.append(result.json()["data"])
        self.assertEqual(reports[0], {**reports[1], "job_uuid": manual.uuid})

        prune_at = now + timedelta(days=37)
        for _job in (manual, self.job):
            self.assertTrue(worker.sweep_retention(prune_at))
        for job, frozen in zip((manual, self.job), reports, strict=True):
            self.assert_frozen_report(job)
            self.assertEqual(job.journal_pruned_at, prune_at)
            self.assertFalse(job.traces.exists())
            self.assertEqual(job.report_summary["compact_report"], frozen)

    def test_backfill_freezes_the_whole_journal_before_the_first_prune(self):
        now = timezone.now()
        job = self.create_job(state=State.CLOSED, closed_at=now - timedelta(days=31))
        for i in range(3):
            job.traces.create(
                source_trace_id=str(i),
                mapped_trace_id=f"{i + 1:032x}",
                delivery_state=Delivery.DELIVERY_UNCERTAIN,
                attempts=1,
                expected_start_ns=100 + i,
                expected_end_ns=200 + i,
                observed_start_ns=150 if i else None,
                observed_end_ns=300 if i else None,
            )
        worker.persist_closed_report(job.pk)
        job.refresh_from_db()
        snapshot = job.report_summary["compact_report"]
        self.assertNotIn("replay_bounds", snapshot)
        # Simulate a compact report written before replay bounds were introduced.
        job.report_summary.pop("replay_bounds")
        job.save(update_fields=["report_summary"])
        with (
            patch(
                "apps.core.telemetry_import.journal._summarize_bounds",
                side_effect=OperationalError,
            ),
            self.assertLogs(worker.logger, level="WARNING"),
        ):
            self.assertFalse(worker.sweep_retention(now))
        self.assertEqual(job.traces.count(), 3)
        with patch.object(worker, "JOURNAL_CHUNK_SIZE", 2):
            self.assertTrue(worker.sweep_retention(now))
        self.assertEqual(job.traces.count(), 1)
        job.refresh_from_db()
        bounds = {"version": 1, "start_ns": 100, "end_ns": 300}
        self.assertEqual(job.report_summary["replay_bounds"], bounds)
        worker.persist_closed_report(job.pk)
        self.assertTrue(worker.sweep_retention(now))
        self.assert_frozen_report(job)
        self.assertEqual(job.report_summary["replay_bounds"], bounds)
        self.assertEqual(job.report_summary["compact_report"], snapshot)

    def test_expired_missing_snapshot_does_not_block_a_later_prune(self):
        now = timezone.now()
        self.job.state = State.CLOSED
        self.job.finished_at = now - timedelta(days=38)
        self.job.closed_at = now - timedelta(days=31)
        self.job.credentials_ciphertext = ""
        self.job.report_summary = {"execution_outcome": State.COMPLETED}
        self.job.save()
        self.add_unchanged_trace(self.job)
        deferred = self.create_job(
            state=State.CLOSED,
            closed_at=self.job.closed_at,
            finished_at=self.job.finished_at,
            credentials_ciphertext="",
            report_summary=self.job.report_summary,
        )
        self.add_unchanged_trace(deferred)
        later = self.create_job(
            state=State.CLOSED,
            closed_at=now - timedelta(days=29),
            finished_at=self.job.finished_at,
            credentials_ciphertext="",
            report_summary=self.job.report_summary,
        )
        self.add_unchanged_trace(later)
        worker.persist_closed_report(later.pk)
        TelemetryImportJob.objects.filter(pk=later.pk).update(
            closed_at=self.job.closed_at
        )
        with (
            patch.object(worker, "MAX_RETENTION_SNAPSHOT_ATTEMPTS", 1),
            patch.object(
                worker, "persist_closed_report", side_effect=OperationalError
            ) as persist,
            self.assertLogs(worker.logger, level="WARNING"),
        ):
            self.assertTrue(worker.sweep_retention(now))
        persist.assert_called_once_with(self.job.pk)
        self.job.refresh_from_db()
        self.assertIsNone(self.job.journal_pruned_at)
        self.assertEqual(self.job.traces.count(), 1)
        self.assertEqual(self.client.get(self.url(self.job, "report")).status_code, 410)
        self.assert_frozen_report(later)
        self.assertEqual(later.journal_pruned_at, now)
        self.assertFalse(later.traces.exists())

        # Pruning a ready job must not move the cursor past the skipped snapshot.
        self.assertEqual(deferred.traces.count(), 1)
        self.assertTrue(worker.sweep_retention(now))
        self.assert_frozen_report(deferred)
        self.assertEqual(deferred.journal_pruned_at, now)
        with patch.object(
            worker, "persist_closed_report", wraps=worker.persist_closed_report
        ) as persist:
            self.assertTrue(worker.sweep_retention(now))
        persist.assert_called_once_with(self.job.pk)
        self.assert_frozen_report(self.job)
        self.assertEqual(self.job.journal_pruned_at, now)
        self.assertFalse(self.job.traces.exists())
        self.assertEqual(
            self.job.report_summary["compact_report"]["delivery"]["already_present"], 1
        )

    def test_retention_rotates_past_failed_snapshots_and_wraps_after_recovery(self):
        now = timezone.now()
        jobs = [
            self.create_job(
                state=State.CLOSED,
                closed_at=now - timedelta(days=31),
                finished_at=now - timedelta(days=38),
                credentials_ciphertext="",
                report_summary={"execution_outcome": State.COMPLETED},
            )
            for _ in range(9)
        ]
        for job in jobs:
            self.add_unchanged_trace(job)
        failed = [job.pk for job in jobs[:-1]]
        attempts = []
        persist = worker.persist_closed_report

        def fail_first_eight(job_id):
            attempts.append(job_id)
            if job_id in failed:
                raise OperationalError
            return persist(job_id)

        with patch.object(
            worker, "persist_closed_report", side_effect=fail_first_eight
        ):
            with self.assertLogs(worker.logger, level="WARNING"):
                self.assertFalse(worker.sweep_retention(now))
            self.assertEqual(attempts, failed)
            lock = PlatformConfig.objects.get(platform_code=worker.CLAIM_LOCK)
            self.assertEqual(lock.config["retention_prune_after_pk"], failed[-1])
            lock.config["other"] = "preserved"
            lock.save(update_fields=["config"])
            self.assertTrue(worker.sweep_retention(now))
            self.assertEqual(attempts, [job.pk for job in jobs])

        lock.refresh_from_db()
        self.assertEqual(lock.config["other"], "preserved")
        self.assertEqual(lock.config["retention_prune_after_pk"], jobs[-1].pk)
        self.assert_frozen_report(jobs[-1])
        self.assertEqual(jobs[-1].journal_pruned_at, now)
        self.assertFalse(jobs[-1].traces.exists())
        for job in jobs[:-1]:
            job.refresh_from_db()
            self.assertIsNone(job.journal_pruned_at)
            self.assertNotIn("compact_report", job.report_summary)
            self.assertEqual(job.traces.count(), 1)
        for job in jobs[:-1]:
            self.assertTrue(worker.sweep_retention(now))
            self.assert_frozen_report(job)
            self.assertEqual(job.journal_pruned_at, now)
            self.assertFalse(job.traces.exists())
        self.assertFalse(worker.sweep_retention(now))

    def test_auto_close_erases_credentials_even_if_snapshot_persistence_fails(self):
        now = timezone.now()
        finished_at = now - timedelta(days=7)
        TelemetryImportJob.objects.filter(pk=self.job.pk).update(
            state=State.FAILED, finished_at=finished_at
        )
        other = self.create_job(state=State.COMPLETED, finished_at=finished_at)
        persist = worker.persist_closed_report

        def fail_first(job_id):
            if job_id == self.job.pk:
                self.job.refresh_from_db()
                self.assertEqual(self.job.state, State.CLOSED)
                self.assertEqual(self.job.credentials_ciphertext, "")
                self.assertEqual(self.job.gmt_modified, now)
                raise OperationalError
            persist(job_id)

        with (
            patch.object(worker, "persist_closed_report", side_effect=fail_first),
            self.assertLogs(worker.logger, level="WARNING") as logs,
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertTrue(worker.sweep_retention(now))
        self.assertIn("OperationalError", logs.output[0])
        self.assertEqual(self.job.report_summary, {"execution_outcome": State.FAILED})
        other.refresh_from_db()
        self.assertEqual(other.report_summary["compact_report"]["job_uuid"], other.uuid)

    def test_untouched_cancelled_draft_is_pruned_without_snapshot_or_replay_warning(
        self,
    ):
        self.job.state = State.DRAFT
        self.job.save(update_fields=["state"])
        self.assertEqual(
            self.client.post(self.url(self.job, "cancel")).status_code, 200
        )
        self.job.refresh_from_db()
        peer = self.create_job(
            state=State.DRAFT,
            window_from=self.job.window_from,
            window_to=self.job.window_to,
        )
        with (
            patch.object(worker, "persist_closed_report") as persist,
            self.captureOnCommitCallbacks(execute=True),
        ):
            close_at = self.job.finished_at + timedelta(days=7)
            self.assertTrue(worker.sweep_retention(close_at))
            self.assertTrue(worker.sweep_retention(close_at + timedelta(days=30)))
        persist.assert_not_called()
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, State.CLOSED)
        self.assertIsNotNone(self.job.journal_pruned_at)
        self.assertEqual(self.job.report_summary, {})
        self.assertFalse(has_overlapping_peer(peer))

    def test_idle_draft_and_ready_jobs_expire_and_erase_credentials_without_touching_recent_or_active(
        self,
    ):
        now = timezone.now()
        stale_draft = self.create_job(state=State.DRAFT)
        stale_ready = self.create_job(
            state=State.READY,
            preflight_result={"passed": True, "blocking_errors": [], "warnings": []},
        )
        recent_draft = self.create_job(state=State.DRAFT)
        recent_ready = self.create_job(state=State.READY)
        checking_draft = self.create_job(
            state=State.DRAFT,
            source_request_not_before=now + timedelta(seconds=5),
        )
        other_window = {
            "window_from": now - timedelta(days=20),
            "window_to": now - timedelta(days=19),
        }
        old_paused = self.create_job(state=State.PAUSED, **other_window)
        old_queued = self.job
        TelemetryImportJob.objects.filter(pk=old_queued.pk).update(**other_window)

        TelemetryImportJob.objects.filter(pk=stale_draft.pk).update(
            gmt_modified=now - timedelta(days=7)
        )
        TelemetryImportJob.objects.filter(pk=stale_ready.pk).update(
            gmt_modified=now - timedelta(days=8),
            source_request_not_before=now - timedelta(days=8),
        )
        TelemetryImportJob.objects.filter(pk=recent_draft.pk).update(
            gmt_modified=now - timedelta(days=7) + timedelta(seconds=1)
        )
        TelemetryImportJob.objects.filter(pk=recent_ready.pk).update(
            gmt_modified=now - timedelta(days=6)
        )
        TelemetryImportJob.objects.filter(pk=checking_draft.pk).update(
            gmt_modified=now - timedelta(days=8)
        )
        TelemetryImportJob.objects.filter(pk__in=(old_paused.pk, old_queued.pk)).update(
            gmt_modified=now - timedelta(days=10)
        )

        # Bounded sweep expires at most JOURNAL_CHUNK_SIZE stale drafts per run.
        with patch.object(worker, "JOURNAL_CHUNK_SIZE", 1):
            self.assertTrue(worker.sweep_retention(now))
        stale_draft.refresh_from_db()
        stale_ready.refresh_from_db()
        self.assertEqual(stale_draft.state, State.CANCELLED)
        self.assertEqual(stale_draft.credentials_ciphertext, "")
        self.assertEqual(stale_draft.finished_at, now)
        self.assertIsNone(stale_draft.closed_at)
        self.assertEqual(stale_draft.report_summary, {})
        self.assertEqual(stale_ready.state, State.READY)
        self.assertNotEqual(stale_ready.credentials_ciphertext, "")

        with patch.object(worker, "JOURNAL_CHUNK_SIZE", 1):
            self.assertTrue(worker.sweep_retention(now))
            self.assertFalse(worker.sweep_retention(now))

        stale_ready.refresh_from_db()
        self.assertEqual(stale_ready.state, State.CANCELLED)
        self.assertEqual(stale_ready.credentials_ciphertext, "")
        self.assertEqual(stale_ready.finished_at, now)
        self.assertIsNone(stale_ready.closed_at)
        self.assertEqual(stale_ready.report_summary, {})

        for untouched, expected_state in (
            (recent_draft, State.DRAFT),
            (recent_ready, State.READY),
            (checking_draft, State.DRAFT),
            (old_paused, State.PAUSED),
            (old_queued, State.QUEUED),
        ):
            untouched.refresh_from_db()
            self.assertEqual(untouched.state, expected_state)
            self.assertNotEqual(untouched.credentials_ciphertext, "")
            self.assertIsNone(untouched.finished_at)

        peer = self.create_job(
            state=State.DRAFT,
            window_from=stale_draft.window_from,
            window_to=stale_draft.window_to,
        )
        self.assertFalse(has_overlapping_peer(peer))

        # Seven days after cancellation, expired drafts auto-close without
        # creating a report snapshot or replay evidence.
        close_at = now + timedelta(days=7)
        with (
            patch.object(worker, "persist_closed_report") as persist,
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertTrue(worker.sweep_retention(close_at))
        persist.assert_not_called()
        for expired in (stale_draft, stale_ready):
            expired.refresh_from_db()
            self.assertEqual(expired.state, State.CLOSED)
            self.assertEqual(expired.closed_at, close_at)
            self.assertEqual(expired.credentials_ciphertext, "")
            self.assertEqual(expired.report_summary, {})
        self.assertFalse(has_overlapping_peer(peer))

    def test_retention_sweep_does_not_expire_draft_during_active_check(self):
        alpha, _ = build_langfuse_v3_sample_dataset()
        server = self.enterContext(LocalLangfuseV3Server([alpha]))
        self.enterContext(
            patch(
                "apps.core.telemetry_import.registry.default_registry",
                default_registry,
            )
        )
        base_time = PRIMARY_WINDOW_TO + timedelta(days=2)
        self.enterContext(
            override_settings(
                AIVISION_TELEMETRY_IMPORT_ALLOWED_HOSTS=[server.base_url],
                AIVISION_NATIVE_TRACE_HISTORY_START=(
                    PRIMARY_WINDOW_FROM - timedelta(days=1)
                ).isoformat(),
            )
        )
        TelemetryImportJob.objects.filter(pk=self.job.pk).update(
            state=State.CANCELLED, finished_at=None
        )
        adapter = default_registry.get("langfuse")
        original_request_json = adapter._request_json

        def run_active_check_case(sweep_offset_ms):
            clock = base_time
            draft = TelemetryImportJob.objects.create(
                space=self.space,
                target_agent=self.agent,
                creator=self.user,
                source_type="langfuse",
                credential_source=TelemetryImportJob.CredentialSource.MANUAL,
                source_host=server.base_url,
                source_project_id=alpha.project_id,
                source_project_name=alpha.project_name,
                source_namespace={
                    "source_type": "langfuse",
                    "canonical_source_origin": server.base_url,
                    "source_project_id": alpha.project_id,
                    "target_agent_uuid": str(self.agent.uuid),
                },
                source_config={
                    "api_generation": "legacy",
                    "scores_api_generation": "v2",
                },
                credentials_ciphertext=encrypt_job_credentials(
                    {
                        "host": server.base_url,
                        "public_key": alpha.public_key,
                        "secret_key": alpha.secret_key,
                    }
                ),
                window_from=PRIMARY_WINDOW_FROM,
                window_to=PRIMARY_WINDOW_TO,
                rate_limit_rps=5.0,
                state=State.DRAFT,
            )
            TelemetryImportJob.objects.filter(pk=draft.pk).update(
                gmt_modified=base_time - timedelta(days=7) + timedelta(milliseconds=100)
            )
            swept = False

            def slow_first_sample(*args, **kwargs):
                nonlocal clock, swept
                response = original_request_json(*args, **kwargs)
                if not swept:
                    swept = True
                    draft.refresh_from_db()
                    self.assertEqual(
                        draft.source_request_not_before,
                        base_time + timedelta(milliseconds=200),
                    )
                    clock = base_time + timedelta(milliseconds=sweep_offset_ms)
                    self.assertFalse(worker.sweep_retention(clock))
                    draft.refresh_from_db()
                    self.assertEqual(draft.state, State.DRAFT)
                    self.assertNotEqual(draft.credentials_ciphertext, "")
                    clock = base_time + timedelta(milliseconds=400)
                return response

            def advance_clock(seconds):
                nonlocal clock
                clock += timedelta(seconds=seconds)

            with (
                patch("django.utils.timezone.now", side_effect=lambda: clock),
                patch(
                    "apps.core.telemetry_import.preflight.source_request_now",
                    side_effect=lambda: clock,
                ),
                patch(
                    "apps.core.telemetry_import.preflight.sleep",
                    side_effect=advance_clock,
                ),
                patch.object(adapter, "_request_json", side_effect=slow_first_sample),
            ):
                response = self.client.post(self.url(draft, "check"))

            self.assertTrue(swept)
            self.assertEqual(response.status_code, 200, response.data)
            draft.refresh_from_db()
            self.assertEqual(draft.state, State.READY)
            self.assertTrue(draft.preflight_result["passed"])
            self.assertNotEqual(draft.credentials_ciphertext, "")
            self.assertIsNone(draft.finished_at)

        for sweep_offset_ms in (150, 300):
            with self.subTest(sweep_offset_ms=sweep_offset_ms):
                run_active_check_case(sweep_offset_ms)

        idle_draft = self.create_job(state=State.DRAFT)
        TelemetryImportJob.objects.filter(pk=idle_draft.pk).update(
            gmt_modified=base_time - timedelta(days=7)
        )
        self.assertTrue(worker.sweep_retention(base_time))
        idle_draft.refresh_from_db()
        self.assertEqual(idle_draft.state, State.CANCELLED)
        self.assertEqual(idle_draft.credentials_ciphertext, "")
        self.assertEqual(idle_draft.finished_at, base_time)


@job_settings
class SlowLangfuseWorkerTests(JobFixtures, TestCase):
    def start_source(self, *, observations, scores=0, faults=None):
        timestamp = (self.job.window_from + timedelta(minutes=1)).isoformat()
        dataset = ProjectDataset(
            "slow-project",
            "Slow fixture",
            "pk-slow",
            "sk-slow",
            traces=[{"id": "slow-trace", "timestamp": timestamp, "name": "slow"}],
            observations=[
                {
                    "id": f"obs-{index}",
                    "traceId": "slow-trace",
                    "parentObservationId": "obs-0" if index else None,
                    "type": "SPAN",
                    "name": f"span-{index}",
                    "startTime": timestamp,
                    "endTime": timestamp,
                }
                for index in range(observations)
            ],
            scores=[
                {
                    "id": f"score-{index}",
                    "traceId": "slow-trace",
                    "timestamp": timestamp,
                }
                for index in range(scores)
            ],
        )
        server = self.enterContext(LocalLangfuseV3Server([dataset], faults=faults))
        self.enterContext(
            self.settings(
                AIVISION_TELEMETRY_IMPORT_ALLOWED_HOSTS=[server.base_url],
                AIVISION_NATIVE_TRACE_HISTORY_START=(
                    self.job.window_from - timedelta(days=1)
                ).isoformat(),
            )
        )
        self.job.source_host = server.base_url
        self.job.source_project_id = dataset.project_id
        self.job.source_namespace = {
            **self.job.source_namespace,
            "canonical_source_origin": server.base_url,
            "source_project_id": dataset.project_id,
        }
        credentials = {
            "host": server.base_url,
            "public_key": dataset.public_key,
            "secret_key": dataset.secret_key,
        }
        self.job.credentials_ciphertext = encrypt_job_credentials(credentials)
        self.job.source_config = {"api_generation": "legacy"}
        self.job.window_to = self.job.window_from + worker.MIN_STAGE_SIZE
        self.job.rate_limit_rps = 0.1
        self.job.save()
        start = timezone.now()
        self.wall_clock = lambda: start + timedelta(seconds=self.clock.now())
        return dataset, server, credentials

    def test_replays_include_earlier_child_before_history_origin(self):
        start = self.job.window_from.replace(hour=8, minute=0, second=0, microsecond=0)
        self.job.window_from = start
        dataset, _, _ = self.start_source(observations=2)
        self.enterContext(
            self.settings(AIVISION_NATIVE_TRACE_HISTORY_START=start.isoformat())
        )
        self.job.window_to = start + timedelta(hours=2)
        self.job.save(update_fields=["window_to"])
        root = (start + timedelta(hours=1)).isoformat()
        child = (start - timedelta(hours=1)).isoformat()
        dataset.traces[0]["timestamp"] = root
        dataset.observations[0].update(startTime=root, endTime=root)
        dataset.observations[1].update(startTime=child, endTime=child)
        provider = StoredTraceProvider(self.job, self.clock)
        events = []
        provider.read_fault = lambda: events.append("read")
        provider.count_fault = lambda: events.append("count")

        def forward(upstream, payload, *args, **kwargs):
            events.append("write")
            provider.store(payload)
            return response()

        self.forward.side_effect = forward
        self.run_job(LangfuseImportAdapter(), provider=provider, now=self.wall_clock)
        first = self.job
        trace = first.traces.get()
        self.assertEqual(trace.delivery_state, Delivery.VERIFIED)
        self.assertEqual(trace.expected_span_count, 2)
        bounds = (timestamp_ns(child), timestamp_ns(root))
        self.assertEqual((trace.observed_start_ns, trace.observed_end_ns), bounds)
        dataset.observations.pop()
        for name in ("span-0", "renamed"):
            with self.subTest(name=name):
                events.clear()
                dataset.observations[0]["name"] = name
                self.job = provider.job = self.create_job(
                    source_host=first.source_host,
                    source_project_id=first.source_project_id,
                    source_namespace=first.source_namespace,
                    source_config=first.source_config,
                    credentials_ciphertext=first.credentials_ciphertext,
                    window_from=start,
                    window_to=first.window_to,
                )
                self.run_job(
                    LangfuseImportAdapter(), provider=provider, now=self.wall_clock
                )
                trace = self.job.traces.get()
                self.assertEqual(trace.delivery_state, Delivery.VERIFY_MISMATCH)
                self.assertEqual(trace.error_category, "unexpected_span_ids")
                self.assertIsNone(trace.verified_at)
                self.assertEqual(trace.expected_span_count, 1)
                self.assertEqual(
                    (trace.observed_start_ns, trace.observed_end_ns), bounds
                )
                self.assertEqual(events, ["read", "count", "write", "read", "count"])
                self.assertEqual(self.job.state, State.COMPLETED_WITH_ERRORS)
                self.assertEqual(
                    self.job.report_summary["delivery_breakdown"],
                    {Delivery.VERIFY_MISMATCH: 1},
                )

    def test_pruned_replay_detects_extra_child_when_trace_moves_to_another_stage(self):
        start = self.job.window_from.replace(hour=8, minute=0, second=0, microsecond=0)
        self.job.window_from = start
        dataset, _, _ = self.start_source(observations=2)
        self.enterContext(
            self.settings(AIVISION_NATIVE_TRACE_HISTORY_START=start.isoformat())
        )
        self.job.window_to = start + timedelta(hours=2)
        self.job.save(update_fields=["window_to"])
        root = (start + timedelta(hours=1)).isoformat()
        child = (start - timedelta(hours=1)).isoformat()
        dataset.traces[0]["timestamp"] = root
        dataset.observations[0].update(startTime=root, endTime=root)
        dataset.observations[1].update(startTime=child, endTime=child)
        provider = StoredTraceProvider(self.job, self.clock)

        def forward(upstream, payload, *args, **kwargs):
            provider.store(payload)
            return response()

        self.forward.side_effect = forward
        self.run_job(LangfuseImportAdapter(), provider=provider, now=self.wall_clock)
        first = self.job
        credentials_ciphertext = first.credentials_ciphertext
        trace = first.traces.get()
        self.assertEqual(trace.delivery_state, Delivery.VERIFIED)
        bounds = (timestamp_ns(child), timestamp_ns(root))
        self.assertEqual((trace.observed_start_ns, trace.observed_end_ns), bounds)
        with self.captureOnCommitCallbacks(execute=True):
            closed = transition_job(self.space, self.user, first.uuid, "close")
        self.assertTrue(worker.sweep_retention(closed.closed_at + timedelta(days=31)))
        first.refresh_from_db()
        self.assertFalse(first.traces.exists())
        self.assertIsNotNone(first.journal_pruned_at)

        # Remove only the child and move the Trace timestamp into B's second stage.
        dataset.observations.pop()
        dataset.traces[0]["timestamp"] = (
            start + timedelta(days=1, hours=1)
        ).isoformat()
        initial_visible = deepcopy(provider.visible)
        for window_from, name in (
            (start, "span-0"),
            (start, "renamed"),
            (start + timedelta(days=1), "span-0"),
        ):
            with self.subTest(window_from=window_from, name=name):
                provider.visible = deepcopy(initial_visible)
                dataset.observations[0]["name"] = name
                self.job = provider.job = self.create_job(
                    source_host=first.source_host,
                    source_project_id=first.source_project_id,
                    source_namespace=first.source_namespace,
                    source_config=first.source_config,
                    credentials_ciphertext=credentials_ciphertext,
                    window_from=window_from,
                    window_to=start + timedelta(days=2),
                )
                self.run_job(
                    LangfuseImportAdapter(), provider=provider, now=self.wall_clock
                )
                replayed = self.job.traces.select_related("stage").get()
                self.assertEqual(replayed.stage.stage_from, start + timedelta(days=1))
                self.assertEqual(replayed.delivery_state, Delivery.VERIFY_MISMATCH)
                self.assertEqual(replayed.error_category, "unexpected_span_ids")
                self.assertIsNone(replayed.verified_at)
                self.assertEqual(
                    (replayed.observed_start_ns, replayed.observed_end_ns), bounds
                )
                self.assertEqual(self.job.state, State.COMPLETED_WITH_ERRORS)

    def test_pruned_exact_replay_at_window_cap_skips_write_when_detail_covers_extension(
        self,
    ):
        base_now = timezone.now().replace(microsecond=0)
        origin = base_now - timedelta(days=30, hours=23)
        self.job.window_from = origin
        dataset, _, _ = self.start_source(observations=2)
        self.enterContext(
            self.settings(
                AIVISION_NATIVE_TRACE_HISTORY_START=origin.isoformat(),
                AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS=300,
                AIVISION_NATIVE_TRACE_MAX_WINDOWS=2,
            )
        )
        self.job.window_to = origin + timedelta(hours=2)
        self.job.save(update_fields=["window_to"])
        root = (origin + timedelta(hours=1)).isoformat()
        child = (origin - timedelta(hours=2)).isoformat()
        dataset.traces[0]["timestamp"] = root
        dataset.observations[0].update(startTime=root, endTime=root)
        dataset.observations[1].update(startTime=child, endTime=child)

        current_time = base_now

        def now_fn():
            return current_time + timedelta(seconds=self.clock.now())

        def now_ms_fn():
            return int(now_fn().timestamp() * 1000)

        provider = StoredTraceProvider(self.job, self.clock)
        events = []
        provider.read_fault = lambda: events.append("read")
        provider.count_fault = lambda: events.append("count")

        def forward(upstream, payload, *args, **kwargs):
            events.append("write")
            provider.store(payload)
            return response()

        self.forward.side_effect = forward
        verifier = SignozTelemetryImportVerifier(provider=provider, now_ms_fn=now_ms_fn)
        engine = self.engine(LangfuseImportAdapter(), now=now_fn)
        engine.verifier = verifier
        self.assertTrue(engine.run_once())
        first = self.job
        first.refresh_from_db()
        credentials_ciphertext = first.credentials_ciphertext
        self.assertEqual(first.traces.get().delivery_state, Delivery.VERIFIED)

        with (
            patch("django.utils.timezone.now", side_effect=now_fn),
            self.captureOnCommitCallbacks(execute=True),
        ):
            closed = transition_job(self.space, self.user, first.uuid, "close")
        current_time = (
            closed.closed_at + timedelta(days=31) - timedelta(seconds=self.clock.now())
        )
        self.assertTrue(worker.sweep_retention(now_fn()))
        first.refresh_from_db()
        self.assertFalse(first.traces.exists())
        self.assertIsNotNone(first.journal_pruned_at)

        # Exact replay at cap 2: detail read already covers [S - 2h, S + 1h],
        # so the remaining outside inventory stays within 2 windows.
        events.clear()
        self.forward.reset_mock()
        self.job = provider.job = self.create_job(
            source_host=first.source_host,
            source_project_id=first.source_project_id,
            source_namespace=first.source_namespace,
            source_config=first.source_config,
            credentials_ciphertext=credentials_ciphertext,
            window_from=origin,
            window_to=first.window_to,
        )
        with patch("django.utils.timezone.now", side_effect=now_fn):
            self.assertEqual(preflight_blockers(self.job, self.user), [])
        engine = self.engine(LangfuseImportAdapter(), now=now_fn)
        engine.verifier = SignozTelemetryImportVerifier(
            provider=provider, now_ms_fn=now_ms_fn
        )
        self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(self.job.traces.get().delivery_state, Delivery.ALREADY_PRESENT)
        self.forward.assert_not_called()
        self.assertEqual(events, ["read", "count", "count"])

        # Removing the child leaves [S - 2h, S] uncovered by the detail read
        # when only the pruned job's archived bounds remain, so the genuinely
        # over-budget inventory returns delivery_uncertain without dispatch.
        self.job.delete()
        dataset.observations.pop()
        events.clear()
        self.job = provider.job = self.create_job(
            source_host=first.source_host,
            source_project_id=first.source_project_id,
            source_namespace=first.source_namespace,
            source_config=first.source_config,
            credentials_ciphertext=credentials_ciphertext,
            window_from=origin,
            window_to=first.window_to,
        )
        engine = self.engine(LangfuseImportAdapter(), now=now_fn)
        engine.verifier = SignozTelemetryImportVerifier(
            provider=provider, now_ms_fn=now_ms_fn
        )
        self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        replayed = self.job.traces.get()
        self.assertEqual(replayed.delivery_state, Delivery.DELIVERY_UNCERTAIN)
        self.assertEqual(replayed.error_category, "history_window_limit_exceeded")
        self.assertEqual(self.job.state, State.COMPLETED_WITH_ERRORS)
        self.forward.assert_not_called()
        self.assertEqual(events, ["read"])

    def test_pruned_exact_replay_excludes_covered_middle_detail_between_two_probes(
        self,
    ):
        origin = self.job.window_from.replace(hour=8, minute=0, second=0, microsecond=0)
        self.job.window_from = origin
        dataset, _, _ = self.start_source(observations=2)
        self.enterContext(
            self.settings(
                AIVISION_NATIVE_TRACE_HISTORY_START=origin.isoformat(),
                AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS=300,
                AIVISION_NATIVE_TRACE_MAX_WINDOWS=2,
            )
        )
        root_a = (origin + timedelta(hours=1)).isoformat()
        child_a = (origin - timedelta(hours=2)).isoformat()
        root_b = (origin + timedelta(days=30, hours=21)).isoformat()
        child_b = (origin + timedelta(days=31, hours=1)).isoformat()
        dataset.traces[:] = [
            {"id": "trace-a", "timestamp": root_a, "name": "trace-a"},
            {"id": "trace-b", "timestamp": root_b, "name": "trace-b"},
        ]
        dataset.observations[:] = [
            {
                "id": "obs-a-0",
                "traceId": "trace-a",
                "parentObservationId": None,
                "type": "SPAN",
                "name": "span-a-0",
                "startTime": root_a,
                "endTime": root_a,
            },
            {
                "id": "obs-a-1",
                "traceId": "trace-a",
                "parentObservationId": "obs-a-0",
                "type": "SPAN",
                "name": "span-a-1",
                "startTime": child_a,
                "endTime": child_a,
            },
            {
                "id": "obs-b-0",
                "traceId": "trace-b",
                "parentObservationId": None,
                "type": "SPAN",
                "name": "span-b-0",
                "startTime": root_b,
                "endTime": root_b,
            },
            {
                "id": "obs-b-1",
                "traceId": "trace-b",
                "parentObservationId": "obs-b-0",
                "type": "SPAN",
                "name": "span-b-1",
                "startTime": child_b,
                "endTime": child_b,
            },
        ]
        dataset.scores.clear()

        current_time = origin + timedelta(days=31, hours=5)

        def now_fn():
            return current_time + timedelta(seconds=self.clock.now())

        def now_ms_fn():
            return int(now_fn().timestamp() * 1000)

        provider = StoredTraceProvider(self.job, self.clock)
        events = []
        provider.read_fault = lambda: events.append("read")
        provider.count_fault = lambda: events.append("count")

        def forward(upstream, payload, *args, **kwargs):
            events.append("write")
            provider.store(payload)
            return response()

        self.forward.side_effect = forward

        # Import and close job A over [S, S + 2h).
        self.job.window_from = origin
        self.job.window_to = origin + timedelta(hours=2)
        self.job.save(update_fields=["window_from", "window_to"])
        credentials_ciphertext = self.job.credentials_ciphertext
        engine = self.engine(LangfuseImportAdapter(), now=now_fn)
        engine.verifier = SignozTelemetryImportVerifier(
            provider=provider, now_ms_fn=now_ms_fn
        )
        self.assertTrue(engine.run_once())
        job_a = self.job
        job_a.refresh_from_db()
        self.assertEqual(job_a.traces.get().delivery_state, Delivery.VERIFIED)
        with (
            patch("django.utils.timezone.now", side_effect=now_fn),
            self.captureOnCommitCallbacks(execute=True),
        ):
            transition_job(self.space, self.user, job_a.uuid, "close")

        # Import and close job B over [S + 30d 21h, S + 30d 23h).
        window_b_from = origin + timedelta(days=30, hours=21)
        window_b_to = origin + timedelta(days=30, hours=23)
        job_b = self.job = provider.job = self.create_job(
            source_host=job_a.source_host,
            source_project_id=job_a.source_project_id,
            source_namespace=job_a.source_namespace,
            source_config=job_a.source_config,
            credentials_ciphertext=credentials_ciphertext,
            window_from=window_b_from,
            window_to=window_b_to,
        )
        engine = self.engine(LangfuseImportAdapter(), now=now_fn)
        engine.verifier = SignozTelemetryImportVerifier(
            provider=provider, now_ms_fn=now_ms_fn
        )
        self.assertTrue(engine.run_once())
        job_b.refresh_from_db()
        self.assertEqual(job_b.traces.get().delivery_state, Delivery.VERIFIED)
        with (
            patch("django.utils.timezone.now", side_effect=now_fn),
            self.captureOnCommitCallbacks(execute=True),
        ):
            transition_job(self.space, self.user, job_b.uuid, "close")

        # Advance clocks to S + 61d 23h and prune both closed journals.
        current_time = (
            origin + timedelta(days=61, hours=23) - timedelta(seconds=self.clock.now())
        )
        self.assertTrue(worker.sweep_retention(now_fn()))
        self.assertTrue(worker.sweep_retention(now_fn()))
        for archived in (job_a, job_b):
            archived.refresh_from_db()
            self.assertFalse(archived.traces.exists())
            self.assertIsNotNone(archived.journal_pruned_at)

        # Replay B unchanged at cap 2: covered middle detail [S+30d21h, S+31d1h]
        # leaves two probes (743h and ~742h5m), fitting within 2 windows.
        events.clear()
        self.forward.reset_mock()
        self.job = provider.job = self.create_job(
            source_host=job_a.source_host,
            source_project_id=job_a.source_project_id,
            source_namespace=job_a.source_namespace,
            source_config=job_a.source_config,
            credentials_ciphertext=credentials_ciphertext,
            window_from=window_b_from,
            window_to=window_b_to,
        )
        with patch("django.utils.timezone.now", side_effect=now_fn):
            self.assertEqual(preflight_blockers(self.job, self.user), [])
        engine = self.engine(LangfuseImportAdapter(), now=now_fn)
        engine.verifier = SignozTelemetryImportVerifier(
            provider=provider, now_ms_fn=now_ms_fn
        )
        self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(self.job.traces.get().delivery_state, Delivery.ALREADY_PRESENT)
        self.forward.assert_not_called()
        self.assertEqual(events, ["read", "count", "count"])

        # Removing B's child shrinks the covered middle interval to 1ms so the
        # remaining outside inventory exceeds 62d and still fails closed.
        self.job.delete()
        dataset.observations.pop()
        events.clear()
        self.job = provider.job = self.create_job(
            source_host=job_a.source_host,
            source_project_id=job_a.source_project_id,
            source_namespace=job_a.source_namespace,
            source_config=job_a.source_config,
            credentials_ciphertext=credentials_ciphertext,
            window_from=window_b_from,
            window_to=window_b_to,
        )
        engine = self.engine(LangfuseImportAdapter(), now=now_fn)
        engine.verifier = SignozTelemetryImportVerifier(
            provider=provider, now_ms_fn=now_ms_fn
        )
        self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        replayed = self.job.traces.get()
        self.assertEqual(replayed.delivery_state, Delivery.DELIVERY_UNCERTAIN)
        self.assertEqual(replayed.error_category, "history_window_limit_exceeded")
        self.assertEqual(self.job.state, State.COMPLETED_WITH_ERRORS)
        self.forward.assert_not_called()
        self.assertEqual(events, ["read"])

    def test_langfuse_legacy_pruned_job_with_no_observations_does_not_block_later_import(
        self,
    ):
        day_d = self.job.window_from.replace(hour=8, minute=0, second=0, microsecond=0)
        self.job.window_from = day_d
        dataset, _, _ = self.start_source(observations=1)
        self.job.window_to = day_d + timedelta(minutes=15)
        self.job.save(update_fields=["window_to"])
        ts_a = (day_d + timedelta(minutes=1)).isoformat()
        ts_b = (day_d + timedelta(days=1, minutes=1)).isoformat()
        dataset.traces[:] = [
            {"id": "trace-empty-d", "timestamp": ts_a, "name": "empty-d"},
            {"id": "trace-valid-d1", "timestamp": ts_b, "name": "valid-d1"},
        ]
        dataset.observations[:] = [
            {
                "id": "obs-b-0",
                "traceId": "trace-valid-d1",
                "parentObservationId": None,
                "type": "SPAN",
                "name": "span-b-0",
                "startTime": ts_b,
                "endTime": ts_b,
            }
        ]
        dataset.scores.clear()

        provider = StoredTraceProvider(self.job, self.clock)

        def forward(upstream, payload, *args, **kwargs):
            provider.store(payload)
            return response()

        self.forward.side_effect = forward
        self.run_job(LangfuseImportAdapter(), provider=provider, now=self.wall_clock)
        first = self.job
        credentials_ciphertext = first.credentials_ciphertext
        self.assertEqual(
            first.traces.get().delivery_state, Delivery.TRACE_WITHOUT_OBSERVATIONS
        )
        self.forward.assert_not_called()

        with self.captureOnCommitCallbacks(execute=True):
            closed = transition_job(self.space, self.user, first.uuid, "close")
        self.assertTrue(worker.sweep_retention(closed.closed_at + timedelta(days=31)))
        first.refresh_from_db()
        self.assertFalse(first.traces.exists())
        self.assertIsNotNone(first.journal_pruned_at)

        # Reproduce legacy 72cadb63 compact report shape without replay_bounds.
        first.report_summary.pop("replay_bounds")
        first.save(update_fields=["report_summary"])
        snapshot = first.report_summary["compact_report"]
        self.assertEqual(snapshot["counts"]["discovered_traces"], 1)
        self.assertEqual(snapshot["counts"]["fetched_traces"], 1)
        self.assertEqual(snapshot["delivery"]["trace_without_observations"], 1)
        self.assertEqual(snapshot["batch_audit"]["batches_sent"], 0)
        self.assertEqual(snapshot["counts"]["verified"], 0)
        self.assertEqual(snapshot["counts"]["accepted_unverified"], 0)
        self.assertEqual(snapshot["counts"]["already_present"], 0)

        # Import B over [08:00, 08:15) on D+1 with a different Trace ID and 1 valid Span.
        self.job = provider.job = self.create_job(
            source_host=first.source_host,
            source_project_id=first.source_project_id,
            source_namespace=first.source_namespace,
            source_config=first.source_config,
            credentials_ciphertext=credentials_ciphertext,
            window_from=day_d + timedelta(days=1),
            window_to=day_d + timedelta(days=1, minutes=15),
        )
        self.assertEqual(preflight_blockers(self.job, self.user), [])
        self.assertFalse(has_overlapping_peer(self.job))
        self.run_job(LangfuseImportAdapter(), provider=provider, now=self.wall_clock)
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(self.job.traces.get().delivery_state, Delivery.VERIFIED)
        self.forward.assert_called_once()

    def test_low_rate_observations_and_scores_complete_across_lease_periods(self):
        _, server, _ = self.start_source(observations=1300, scores=1300)
        provider = StoredTraceProvider(self.job, self.clock)
        send_times = []

        def capture(upstream, payload, *args, **kwargs):
            send_times.append(self.clock.now())
            provider.store(payload)
            return response()

        self.forward.side_effect = capture
        self.run_job(LangfuseImportAdapter(), provider=provider, now=self.wall_clock)
        for path in ("/api/public/observations", "/api/public/v2/scores"):
            self.assertEqual(
                [
                    int(req["query"]["page"])
                    for req in server.request_log
                    if req["path"] == path
                ],
                list(range(1, 14)),
            )
        self.assertGreaterEqual(send_times[0], worker.LEASE_DURATION.total_seconds())
        self.assertGreater(
            self.clock.now() - send_times[-1], worker.LEASE_DURATION.total_seconds()
        )
        self.assertEqual(self.job.heartbeat_at, self.wall_clock())
        self.assertEqual(self.job.state, State.COMPLETED, self.job.report_summary)
        trace = self.job.traces.get(delivery_state=Delivery.VERIFIED)
        self.assertEqual(trace.source_observation_count, 1300)
        self.assertEqual(trace.expected_span_count, 1300)
        self.assertEqual(
            self.job.report_summary["left_behind"]["scores_left_behind"], 1300
        )

    def test_slow_discovery_cursor_prefix_restores_and_commits_past_lease(self):
        dataset, server, credentials = self.start_source(observations=1)
        row = dataset.traces[0]
        dataset.traces[0:0] = [{**row, "id": f"trace-{index}"} for index in range(3300)]
        adapter = LangfuseImportAdapter()
        ctx = AdapterContext(
            source_type=adapter.source_type,
            source_host=server.base_url,
            credentials=credentials,
            source_config=self.job.source_config,
            http_client=default_registry.create_http_client(
                adapter.source_type, allowed_hosts=[server.base_url]
            ),
            rate_limit_rps=1000,
        )
        cursor = None
        discovered = []
        for _ in range(33):
            page = adapter.discover_stage(
                ctx, self.job.window_from, self.job.window_to, cursor
            )
            cursor = page.next_cursor
            discovered.extend(page.source_trace_ids)
        self.assertEqual(len(discovered), 3300)
        stage = self.job.stages.create(
            stage_from=self.job.window_from,
            stage_to=self.job.window_to,
            state=Stage.DISCOVERING,
            cursor=cursor,
            discovered_count=len(discovered),
        )
        mapper = make_mapper(self.job.source_namespace)
        TelemetryImportTrace.objects.bulk_create(
            [
                TelemetryImportTrace(
                    job=self.job,
                    stage=stage,
                    source_trace_id=source_id,
                    mapped_trace_id=mapper.map_trace_id(source_id),
                    delivery_state=Delivery.ALREADY_PRESENT,
                )
                for source_id in discovered
            ],
            batch_size=250,
        )
        server.request_log.clear()
        self.run_job(adapter, verify=verified, now=self.wall_clock)
        self.assertEqual(
            [
                int(req["query"]["page"])
                for req in server.request_log
                if req["path"] == "/api/public/traces"
            ],
            [*range(1, 14), 34],
        )
        self.assertGreater(self.clock.now(), worker.LEASE_DURATION.total_seconds())
        self.assertEqual(self.job.state, State.COMPLETED, self.job.report_summary)
        self.assertEqual(self.job.traces.count(), 3301)
        self.assertEqual(
            self.job.traces.get(source_trace_id=row["id"]).delivery_state,
            Delivery.VERIFIED,
        )
        stage.refresh_from_db()
        self.assertEqual((stage.state, stage.cursor), (Stage.COMPLETED, ""))

    def test_request_hook_renews_lease_during_scores_without_rate_limit_waits(self):
        dataset, server, _ = self.start_source(observations=1, scores=300)
        for score in dataset.scores:
            # Without linked traces, the audit never calls its lookup checkpoint.
            score["traceId"] = ""
        self.job.rate_limit_rps = 1000
        self.job.save(update_fields=["rate_limit_rps"])
        engine = self.engine(
            LangfuseImportAdapter(), verify=verified, now=self.wall_clock
        )
        create_http_client = engine.registry.create_http_client

        def delayed_client(*args, **kwargs):
            client = create_http_client(*args, **kwargs)
            request = client.request

            def slow_response(method, url, **kwargs):
                result = request(method, url, **kwargs)
                if url.endswith("/scores"):
                    self.clock.sleep(59)
                return result

            client.request = slow_response
            return client

        with patch.object(
            engine.registry, "create_http_client", side_effect=delayed_client
        ):
            self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        self.assertEqual(
            [
                req["query"]["page"]
                for req in server.request_log
                if req["path"] == "/api/public/v2/scores"
            ],
            ["1", "2", "3"],
        )
        self.assertEqual(self.clock.now(), 177)
        self.assertEqual(self.job.state, State.COMPLETED, self.job.report_summary)
        self.assertEqual(
            self.job.report_summary["left_behind"]["scores_left_behind"], 0
        )

    def test_cancellation_or_lease_loss_interrupts_source_retry_wait(self):
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                if not cancel:
                    self.job = self.create_job()
                    self.clock.time = 0
                _, server, _ = self.start_source(
                    observations=300,
                    faults=[
                        FaultRule(
                            "/api/public/observations",
                            429,
                            headers={"Retry-After": "60"},
                            only_page=2,
                            remaining=1,
                        )
                    ],
                )
                engine = self.engine(
                    LangfuseImportAdapter(), verify=verified, now=self.wall_clock
                )

                def interrupt(delay, *, cancel=cancel):
                    self.assertLessEqual(delay, 1.0)
                    self.clock.sleep(delay)
                    if self.clock.now() >= 25:
                        if cancel:
                            transition_job(
                                self.space, self.user, self.job.uuid, "cancel"
                            )
                        else:
                            TelemetryImportJob.objects.filter(pk=self.job.pk).update(
                                lease_owner="replacement-worker",
                                heartbeat_at=self.wall_clock(),
                                lease_expires_at=self.wall_clock()
                                + worker.LEASE_DURATION,
                            )

                engine.sleeper = interrupt
                self.assertTrue(engine.run_once())
                self.job.refresh_from_db()
                self.assertEqual(self.clock.now(), 25)
                self.assertEqual(
                    [
                        req["query"]["page"]
                        for req in server.request_log
                        if req["path"] == "/api/public/observations"
                    ],
                    ["1", "2"],
                )
                self.forward.assert_not_called()
                trace = self.job.traces.get()
                self.assertEqual(trace.delivery_state, Delivery.DISCOVERED)
                self.assertIsNone(trace.source_observation_count)
                self.assertEqual(trace.part_manifest, [])
                self.assertEqual(self.job.counters.get("write_requests", 0), 0)
                self.assertEqual(self.job.counters.get("fetched", 0), 0)
                if cancel:
                    self.assertEqual(self.job.state, State.CANCELLED)
                    self.assertFalse(self.job.credentials_ciphertext)
                else:
                    self.assertEqual(self.job.state, State.RUNNING)
                    self.assertEqual(self.job.lease_owner, "replacement-worker")
                    self.assertEqual(self.job.report_summary, {})


@job_settings
class ProductionReadbackTests(JobFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            self.settings(
                AIVISION_NATIVE_TRACE_HISTORY_START=(
                    self.job.window_from - timedelta(days=1)
                ).isoformat(),
            )
        )
        self.provider = StoredTraceProvider(self.job, self.clock)

    def run_job(self, adapter=None, **options):
        super().run_job(adapter, provider=self.provider, **options)

    def queue_replay(self, adapter):
        first_job = self.job

        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload)
            return response()

        self.forward.side_effect = forward
        self.run_job(adapter)
        self.assertEqual(first_job.traces.get().delivery_state, Delivery.VERIFIED)
        self.job = self.create_job(
            window_from=first_job.window_from, window_to=first_job.window_to
        )
        self.provider.job = self.job
        self.forward.reset_mock()
        self.provider.detail_reads.clear()

    def assert_trace_report(self, state, category=""):
        trace = self.job.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.error_category), (state, category)
        )
        self.assertEqual(self.job.report_summary["delivery_breakdown"], {state: 1})
        return trace

    def close_and_prune(self, job):
        with self.captureOnCommitCallbacks(execute=True):
            closed = transition_job(self.space, self.user, job.uuid, "close")
        self.assertTrue(worker.sweep_retention(closed.closed_at + timedelta(days=31)))
        job.refresh_from_db()
        self.assertFalse(job.traces.exists())
        self.assertIsNotNone(job.journal_pruned_at)

    def check_pruned_replay(self, *, renamed=False, exact=False):
        first = self.job
        self.enterContext(
            self.settings(
                AIVISION_NATIVE_TRACE_HISTORY_START=first.window_from.isoformat()
            )
        )
        original = MultiSpanAdapter(count=2, span_spacing_ns=-3_600_000_000_000)
        self.queue_replay(original)
        self.close_and_prune(first)
        replay = original if exact else MultiSpanAdapter(count=1)
        if renamed:
            replay.span_name = "Updated span"
        self.run_job(replay)
        if exact:
            self.assert_trace_report(Delivery.ALREADY_PRESENT)
            self.forward.assert_not_called()
        else:
            self.assert_trace_report(Delivery.VERIFY_MISMATCH, "unexpected_span_ids")
            self.assertEqual(self.job.state, State.COMPLETED_WITH_ERRORS)

    def test_pruned_replay_cannot_skip_a_pre_origin_child(self):
        self.check_pruned_replay()

    def test_pruned_replay_cannot_verify_an_update_with_an_extra_child(self):
        self.check_pruned_replay(renamed=True)

    def test_exact_replay_after_pruning_still_skips_the_write(self):
        self.check_pruned_replay(exact=True)

    def test_legacy_pruned_replay_is_inconclusive_even_with_matching_detail(self):
        first = self.job
        adapter = MultiSpanAdapter(count=1)
        self.queue_replay(adapter)
        self.close_and_prune(first)
        first.report_summary.pop("replay_bounds")
        first.save(update_fields=["report_summary"])
        self.run_job(adapter)
        self.assert_trace_report(
            Delivery.DELIVERY_UNCERTAIN, "replay_bounds_unavailable"
        )
        self.assertEqual(self.job.state, State.COMPLETED_WITH_ERRORS)
        self.forward.assert_not_called()

    def test_partial_legacy_journal_cannot_prove_full_coverage(self):
        first = self.job
        adapter = MultiSpanAdapter(count=1)
        self.queue_replay(adapter)
        first.traces.create(
            source_trace_id="other",
            mapped_trace_id="a" * 32,
            expected_start_ns=1,
            expected_end_ns=2,
        )
        with self.captureOnCommitCallbacks(execute=True):
            closed = transition_job(self.space, self.user, first.uuid, "close")
        first.refresh_from_db()
        first.report_summary.pop("replay_bounds")
        first.save(update_fields=["report_summary"])
        first.traces.filter(source_trace_id="other").delete()
        self.assertTrue(worker.sweep_retention(closed.closed_at + timedelta(days=31)))
        self.run_job(adapter)
        self.assert_trace_report(
            Delivery.DELIVERY_UNCERTAIN, "replay_bounds_unavailable"
        )
        self.forward.assert_not_called()

    def test_legacy_gap_blocks_all_stages_in_the_same_namespace(self):
        first = self.job
        adapter = MultiSpanAdapter(count=1)
        self.queue_replay(adapter)
        self.close_and_prune(first)
        first.report_summary.pop("replay_bounds")
        first.save(update_fields=["report_summary"])
        self.job.window_to += timedelta(days=1)
        self.job.save(update_fields=["window_to"])

        def discover(ctx, start, end, cursor):
            source = adapter.trace_ids[0] if start == first.window_from else "new"
            return DiscoveryPage((source,), None)

        with patch.object(adapter, "discover_stage", side_effect=discover):
            self.run_job(adapter)
        self.forward.assert_not_called()
        for source_id in (adapter.trace_ids[0], "new"):
            trace = self.job.traces.get(source_trace_id=source_id)
            self.assertEqual(trace.delivery_state, Delivery.DELIVERY_UNCERTAIN)
            self.assertEqual(trace.error_category, "replay_bounds_unavailable")

    def test_legacy_job_with_no_dispatched_traces_does_not_block_import(self):
        first = self.job
        adapter = MultiSpanAdapter(count=1)
        with patch.object(
            adapter,
            "fetch_and_build_trace",
            side_effect=SourceFetchError("source_timeout"),
        ):
            self.run_job(adapter)
        self.assertEqual(first.traces.get().delivery_state, Delivery.SOURCE_FAILED)
        self.close_and_prune(first)
        first.report_summary.pop("replay_bounds")
        first.save(update_fields=["report_summary"])
        self.job = self.provider.job = self.create_job(
            window_from=first.window_from, window_to=first.window_to
        )

        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload)
            return response()

        self.forward.side_effect = forward
        self.run_job(MultiSpanAdapter(count=1))
        self.assert_trace_report(Delivery.VERIFIED)
        self.forward.assert_called_once()

    def test_legacy_pruned_job_with_no_observations_does_not_block_later_import(self):
        day_d = self.job.window_from.replace(hour=8, minute=0, second=0, microsecond=0)
        self.job.window_from = day_d
        self.job.window_to = day_d + timedelta(minutes=15)
        self.job.save(update_fields=["window_from", "window_to"])
        first = self.job

        empty_trace = MultiSpanAdapter(count=0)
        empty_trace.trace_ids = ("empty-trace-d",)
        self.run_job(empty_trace)
        self.assertEqual(
            first.traces.get().delivery_state, Delivery.TRACE_WITHOUT_OBSERVATIONS
        )
        self.forward.assert_not_called()

        self.close_and_prune(first)
        first.report_summary.pop("replay_bounds")
        first.save(update_fields=["report_summary"])

        snapshot = first.report_summary["compact_report"]
        self.assertEqual(snapshot["counts"]["discovered_traces"], 1)
        self.assertEqual(snapshot["counts"]["fetched_traces"], 1)
        self.assertEqual(snapshot["delivery"]["trace_without_observations"], 1)
        self.assertEqual(snapshot["batch_audit"]["batches_sent"], 0)
        self.assertEqual(snapshot["counts"]["verified"], 0)
        self.assertEqual(snapshot["counts"]["accepted_unverified"], 0)
        self.assertEqual(snapshot["counts"]["already_present"], 0)

        # Disjoint window on D+1 with a different Trace ID in the same Space,
        # Agent and source namespace remains eligible and verifies with 1 write.
        self.job = self.provider.job = self.create_job(
            window_from=day_d + timedelta(days=1),
            window_to=day_d + timedelta(days=1, minutes=15),
        )
        self.assertEqual(preflight_blockers(self.job, self.user), [])
        self.assertFalse(has_overlapping_peer(self.job))

        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload)
            return response()

        self.forward.side_effect = forward
        next_adapter = MultiSpanAdapter(count=1)
        next_adapter.trace_ids = ("valid-trace-d1",)
        self.run_job(next_adapter)
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assert_trace_report(Delivery.VERIFIED)
        self.forward.assert_called_once()

    def test_legacy_pruned_job_with_possible_writes_still_blocks_later_import(self):
        first = self.job
        adapter = MultiSpanAdapter(count=0)
        self.run_job(adapter)
        self.close_and_prune(first)
        base_report = deepcopy(first.report_summary["compact_report"])

        cases = [
            (
                "batches_sent_nonzero",
                {"batch_audit": {**base_report["batch_audit"], "batches_sent": 1}},
            ),
            (
                "fetched_pending_ambiguous",
                {
                    "counts": {**base_report["counts"], "non_success": 0},
                    "delivery": {
                        **base_report["delivery"],
                        "trace_without_observations": 0,
                        "pending": 1,
                    },
                },
            ),
            (
                "delivery_uncertain_present",
                {
                    "delivery": {
                        **base_report["delivery"],
                        "trace_without_observations": 0,
                        "delivery_uncertain": 1,
                    },
                },
            ),
            (
                "already_present_nonzero",
                {
                    "counts": {
                        **base_report["counts"],
                        "already_present": 1,
                        "non_success": 0,
                    },
                    "delivery": {
                        **base_report["delivery"],
                        "trace_without_observations": 0,
                        "already_present": 1,
                    },
                },
            ),
            (
                "incomplete_delivery_breakdown",
                {
                    "delivery": {
                        **base_report["delivery"],
                        "trace_without_observations": 0,
                    },
                },
            ),
        ]
        for label, overrides in cases:
            with self.subTest(label=label):
                first.report_summary = {
                    "compact_report": {**base_report, **overrides},
                }
                first.save(update_fields=["report_summary"])
                self.forward.reset_mock()
                self.job = self.provider.job = self.create_job(
                    window_from=first.window_from + timedelta(days=1),
                    window_to=first.window_to + timedelta(days=1),
                )
                next_adapter = MultiSpanAdapter(count=1)
                next_adapter.trace_ids = (f"trace-{label}",)
                self.run_job(next_adapter)
                self.assertEqual(self.job.state, State.COMPLETED_WITH_ERRORS)
                self.assert_trace_report(
                    Delivery.DELIVERY_UNCERTAIN, "replay_bounds_unavailable"
                )
                self.forward.assert_not_called()

    def test_legacy_gaps_do_not_block_unrelated_imports(self):
        first = self.job
        adapter = MultiSpanAdapter(count=1)
        self.queue_replay(adapter)
        self.close_and_prune(first)
        first.report_summary.pop("replay_bounds")
        # Each legacy job lacks coverage, but none shares this Space, Agent and
        # source namespace.
        for changes in (
            {"source_type": "other-source"},
            {
                "source_namespace": {
                    **first.source_namespace,
                    "source_project_id": "other",
                }
            },
            {"source_host": "https://different.test"},
            {"source_project_id": "another-project"},
            {"space": Space.objects.create(name="Other", type=2, creator=self.user)},
            {
                "target_agent": create_test_agent(
                    space=self.space,
                    agent_type=self.agent_type,
                    agent_product="import",
                    name="Other",
                )
            },
        ):
            self.create_job(
                state=State.CLOSED,
                closed_at=first.closed_at,
                journal_pruned_at=first.journal_pruned_at,
                report_summary=first.report_summary,
                **changes,
            )
        self.run_job(adapter)
        self.assert_trace_report(Delivery.ALREADY_PRESENT)
        self.forward.assert_not_called()

    def assert_narrower_replay_is_mismatched(self, *, update=False):
        first = self.job
        self.queue_replay(MultiSpanAdapter(count=2, span_spacing_ns=3_600_000_000_000))
        # After journal pruning, only the outside-window inventory can find the extra Span.
        first.traces.all().delete()
        events = []
        self.provider.read_fault = lambda: events.append("read")
        forward = self.forward.side_effect
        stored = next(iter(self.provider.visible.values()))
        extra_id = max(
            stored, key=lambda span_id: stored[span_id][1]["start_time_unix_nano"]
        )
        extra = stored[extra_id]
        if update:
            # The later Span becomes visible only after the replay dispatches.
            del stored[extra_id]

        def record_write(*args, **kwargs):
            events.append("write")
            stored[extra_id] = extra
            return forward(*args, **kwargs)

        self.forward.side_effect = record_write
        adapter = MultiSpanAdapter(count=1)
        if update:
            adapter.span_name = "Updated span"
        self.run_job(adapter)
        expected_events = (
            ["read", "write", "read", "read"]
            if update
            else ["read", "read", "write", "read"]
        )
        self.assertEqual(events, expected_events)
        trace = self.assert_trace_report(
            Delivery.VERIFY_MISMATCH, "unexpected_span_ids"
        )
        self.assertIsNone(trace.verified_at)
        self.assertEqual(
            trace.observed_end_ns - trace.observed_start_ns, 3_600_001_000_000
        )
        self.assertEqual(self.job.state, State.COMPLETED_WITH_ERRORS)

    def test_narrower_unchanged_replay_cannot_be_already_present(self):
        self.assert_narrower_replay_is_mismatched()

    def test_narrower_updated_replay_cannot_be_verified(self):
        self.assert_narrower_replay_is_mismatched(update=True)

    def test_cancel_readback_includes_frozen_bounds_after_inconclusive_import(self):
        self.check_cancel_readback(pruned=False)

    def test_cancel_readback_uses_archived_bounds_after_inconclusive_import(self):
        self.check_cancel_readback(pruned=True)

    def check_cancel_readback(self, *, pruned):
        first = self.job
        self.enterContext(
            self.settings(
                AIVISION_NATIVE_TRACE_HISTORY_START=first.window_from.isoformat()
            )
        )
        events = []
        self.provider.read_fault = lambda: events.append("read")

        def forward(upstream, payload, *args, **kwargs):
            events.append("write")
            self.provider.store(payload)
            if self.job == first:
                self.provider.count_trace_spans = None
            else:
                self.clock.sleep(5)
                transition_job(self.space, self.user, self.job.uuid, "cancel")
            return response()

        self.forward.side_effect = forward
        # The old write is invisible until after the replay dispatch. Its only
        # recorded bounds are the frozen expectation from the first job.
        self.provider.visibility_delay = 5
        self.run_job(MultiSpanAdapter(count=2, span_spacing_ns=-3_600_000_000_000))
        prior = self.assert_trace_report(
            Delivery.DELIVERY_UNCERTAIN, "full_inventory_unavailable"
        )
        self.assertIsNone(prior.observed_start_ns)
        if pruned:
            self.close_and_prune(first)
        del self.provider.count_trace_spans
        self.job = self.provider.job = self.create_job(
            window_from=first.window_from, window_to=first.window_to
        )
        self.run_job(MultiSpanAdapter(count=1))
        # After pruning the count probe finds the child's separate detail slice.
        expected = ["read", "write", "read"] * 2
        if pruned:
            expected.append("read")
        self.assertEqual(events, expected)
        trace = self.assert_trace_report(
            Delivery.DELIVERY_UNCERTAIN, "unexpected_span_ids"
        )
        self.assertIsNone(trace.verified_at)
        self.assertEqual(trace.observed_start_ns, prior.expected_start_ns)
        self.assertEqual(self.job.state, State.CANCELLED)
        self.assertEqual(self.job.credentials_ciphertext, "")

    def test_unavailable_inventory_keeps_replay_unverified(self):
        adapter = MultiSpanAdapter(count=1)
        self.queue_replay(adapter)
        with patch.object(self.provider, "count_trace_spans", None):
            self.run_job(adapter)
        self.forward.assert_not_called()
        self.assertEqual(len(self.provider.detail_reads), 1)
        trace = self.assert_trace_report(
            Delivery.DELIVERY_UNCERTAIN, "full_inventory_unavailable"
        )
        self.assertIsNone(trace.verified_at)

    def test_unavailable_inventory_keeps_accepted_write_unverified(self):
        events = []
        self.provider.read_fault = lambda: events.append("read")

        def forward(upstream, payload, *args, **kwargs):
            events.append("write")
            self.provider.store(payload)
            self.provider.count_trace_spans = None
            return response()

        self.forward.side_effect = forward
        self.run_job(MultiSpanAdapter(count=1))
        self.assertEqual(events, ["read", "write", "read"])
        trace = self.assert_trace_report(
            Delivery.DELIVERY_UNCERTAIN, "full_inventory_unavailable"
        )
        self.assertIsNone(trace.verified_at)

    def setup_long_inventory(self):
        start = timezone.now()

        def wall_clock():
            return start + timedelta(seconds=self.clock.now())

        adapter = MultiSpanAdapter(count=1)
        engine = self.engine(adapter, provider=self.provider, now=wall_clock)
        events = []
        self.provider.read_fault = lambda: events.append("read")

        def write_then_stop(upstream, payload, *args, **kwargs):
            events.append("write")
            self.provider.store(payload)
            engine.stopped.set()
            return response()

        self.forward.side_effect = write_then_stop
        self.assertTrue(engine.run_once())
        self.assertEqual(events, ["read", "write"])
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, State.RUNNING)
        self.assertEqual(self.job.lease_owner, "")
        self.assertEqual(
            self.job.traces.get().delivery_state, Delivery.ACCEPTED_UNVERIFIED
        )
        self.enterContext(
            self.settings(AIVISION_NATIVE_TRACE_HISTORY_START="2021-01-01T00:00:00Z")
        )
        return self.engine(adapter, provider=self.provider, now=wall_clock), events

    def slow_inventory(self, events, *, after_count=None):
        def record_read():
            events.append("read")
            self.clock.sleep(2)

        def record_count():
            events.append("count")
            self.clock.sleep(2)
            if after_count is not None:
                after_count()

        self.provider.read_fault = record_read
        self.provider.count_fault = record_count

    @override_settings(AIVISION_NATIVE_TRACE_HISTORY_START="2021-01-01T00:00:00Z")
    def assert_slow_inventory_rechecks_before_retry(
        self, *, fail_refetch, visibility_delay=5
    ):
        # Pin both sides of the target to 70 + 2 outside windows of 31 days.
        start = PRIMARY_WINDOW_FROM + timedelta(days=33)
        self.job.window_from = PRIMARY_WINDOW_FROM + timedelta(days=1)
        self.job.window_to = self.job.window_from + timedelta(days=1)
        self.job.save(update_fields=["window_from", "window_to"])
        self.enterContext(
            patch(
                "apps.core.telemetry_import.verifier.time.time_ns",
                return_value=int(start.timestamp()) * 1_000_000_000,
            )
        )
        events = []
        adapter = MultiSpanAdapter(count=1)
        fetch = adapter.fetch_and_build_trace
        self.provider.visibility_delay = visibility_delay
        self.provider.read_fault = lambda: events.append(("read", self.clock.now()))

        def fetch_trace(*args, **kwargs):
            if fail_refetch and source.call_count > 1:
                raise SourceFetchError("source_timeout")
            events.append(("fetch", self.clock.now()))
            return fetch(*args, **kwargs)

        seen_expiries = set()

        def slow_count():
            events.append(("count", self.clock.now()))
            current_now = start + timedelta(seconds=self.clock.now())
            self.job.refresh_from_db(fields=["lease_expires_at"])
            self.assertGreater(
                self.job.lease_expires_at,
                current_now + worker.LEASE_DURATION - worker.LEASE_RENEWAL_INTERVAL,
            )
            self.assertLessEqual(
                self.job.lease_expires_at,
                current_now + worker.LEASE_DURATION,
            )
            seen_expiries.add(self.job.lease_expires_at)
            self.clock.sleep(2)

        def forward(upstream, payload, *args, **kwargs):
            events.append(("write", self.clock.now()))
            self.provider.store(payload)
            self.provider.count_fault = slow_count
            return response()

        self.forward.side_effect = forward
        with patch.object(
            adapter, "fetch_and_build_trace", side_effect=fetch_trace
        ) as source:
            self.run_job(
                adapter,
                now=lambda: start + timedelta(seconds=self.clock.now()),
                settling_timeout_seconds=90,
            )
        trace = self.assert_trace_report(Delivery.VERIFIED)
        self.assertEqual(trace.attempts, 1)
        self.assertIsNotNone(trace.verified_at)
        source.assert_called_once()
        self.forward.assert_called_once()
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(self.job.counters.get("trace_retries", 0), 0)
        self.assertEqual(
            self.job.heartbeat_at, start + timedelta(seconds=self.clock.now())
        )
        self.assertEqual(self.job.lease_owner, "")
        self.assertEqual(
            events[:4], [("fetch", 0), ("read", 0), ("write", 0), ("read", 0)]
        )
        self.assertEqual(
            events[4:],
            [("count", t) for t in range(0, 288, 2)] + [("read", 288)],
        )
        self.assertGreater(len(seen_expiries), 1)
        self.assertLess(len(seen_expiries), 144)
        self.assertGreater(max(seen_expiries), start + worker.LEASE_DURATION)

    def test_final_inventory_reads_target_after_visibility_at_150_seconds(self):
        self.assert_slow_inventory_rechecks_before_retry(
            fail_refetch=False, visibility_delay=150
        )

    def test_slow_inventory_rechecks_visible_write_before_retry(self):
        self.assert_slow_inventory_rechecks_before_retry(fail_refetch=False)

    def test_slow_inventory_rechecks_visible_write_before_source_failure(self):
        self.assert_slow_inventory_rechecks_before_retry(fail_refetch=True)

    def assert_truncated_sleep_inventory(self, *, visibility_delay, early_wake=0.0):
        self.job.window_from = PRIMARY_WINDOW_FROM
        self.job.window_to = PRIMARY_WINDOW_FROM + timedelta(days=1)
        self.job.save(update_fields=["window_from", "window_to"])
        start = self.job.window_to
        # Seven 31-day windows before the target and one short window after it.
        history_start = PRIMARY_WINDOW_FROM - timedelta(days=7 * 31)
        self.enterContext(
            self.settings(AIVISION_NATIVE_TRACE_HISTORY_START=history_start.isoformat())
        )
        self.enterContext(
            patch(
                "apps.core.telemetry_import.verifier.time.time_ns",
                return_value=int(start.timestamp()) * 1_000_000_000,
            )
        )

        def wall_clock():
            return start + timedelta(seconds=self.clock.now())

        adapter = MultiSpanAdapter(count=1)
        self.writer.jitter = lambda *_: 1.0
        engine = self.engine(
            adapter,
            provider=self.provider,
            now=wall_clock,
            settling_timeout_seconds=90.0,
        )
        events = []
        self.provider.visibility_delay = visibility_delay
        self.provider.read_fault = lambda: events.append(("read", self.clock.now()))

        seen_expiries = set()

        def slow_count():
            events.append(("count", self.clock.now()))
            current_now = wall_clock()
            self.job.refresh_from_db(fields=["lease_owner", "lease_expires_at"])
            self.assertTrue(self.job.lease_owner)
            self.assertGreater(
                self.job.lease_expires_at,
                current_now + worker.LEASE_DURATION - worker.LEASE_RENEWAL_INTERVAL,
            )
            self.assertLessEqual(
                self.job.lease_expires_at,
                current_now + worker.LEASE_DURATION,
            )
            seen_expiries.add(self.job.lease_expires_at)
            self.clock.sleep(2)

        def forward(upstream, payload, *args, **kwargs):
            events.append(("write", self.clock.now()))
            self.provider.store(payload)
            self.provider.count_fault = slow_count
            return response()

        def sleep(delay):
            if self.clock.now() + delay == 90.0:
                delay -= early_wake
            self.clock.sleep(delay)

        engine.sleeper = sleep
        self.forward.side_effect = forward
        with patch.object(
            adapter, "fetch_and_build_trace", wraps=adapter.fetch_and_build_trace
        ) as source:
            self.assertTrue(engine.run_once())
        self.job.refresh_from_db()

        expected = [("read", 0), ("write", 0)]
        for started_at in (0, 16.5, 33.5, 51.5, 71.5):
            expected.append(("read", started_at))
            expected.extend(
                ("count", started_at + offset) for offset in range(0, 16, 2)
            )
        # Pass five ends at 87.5. The 8-second backoff is cut to 2.5 seconds.
        final_started_at = 90.0 - early_wake
        expected.extend(
            ("count", final_started_at + offset) for offset in range(0, 16, 2)
        )
        expected.append(("read", final_started_at + 16))
        self.assertEqual(events, expected)
        source.assert_called_once()
        self.forward.assert_called_once()
        self.assertEqual(self.job.counters.get("trace_retries", 0), 0)
        self.assertEqual(self.job.heartbeat_at, wall_clock())
        self.assertEqual(self.job.lease_owner, "")
        self.assertGreater(len(seen_expiries), 1)
        self.assertLess(len(seen_expiries), sum(k == "count" for k, _ in events))
        self.assertGreater(max(seen_expiries), start + worker.LEASE_DURATION)

    def test_truncated_sleep_reads_target_last_after_visibility_at_95_seconds(self):
        self.assert_truncated_sleep_inventory(visibility_delay=95)
        trace = self.assert_trace_report(Delivery.VERIFIED)
        self.assertEqual(trace.attempts, 1)
        self.assertIsNotNone(trace.verified_at)
        self.assertEqual(self.job.state, State.COMPLETED)

    @patch.object(worker, "MAX_RECEIPT_ATTEMPTS", 1)
    def test_early_wake_after_truncated_sleep_reads_target_last_once(self):
        self.assert_truncated_sleep_inventory(
            visibility_delay=float("inf"), early_wake=0.25
        )
        self.assert_trace_report(Delivery.ABSENT_AFTER_WRITE, "absent_after_write")

    def test_full_inventory_recovery_renews_the_lease_across_windows(self):
        engine, events = self.setup_long_inventory()
        self.slow_inventory(events)
        self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        self.assertGreater(self.clock.now(), worker.LEASE_DURATION.total_seconds())
        self.assertEqual(
            events, ["read", "write", "read"] + ["count"] * events.count("count")
        )
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(self.job.heartbeat_at, engine.now())
        self.assertEqual(self.job.lease_owner, "")
        self.assert_trace_report(Delivery.VERIFIED)
        self.forward.assert_called_once()

    def test_full_inventory_cancellation_renews_lease_and_erases_credentials(self):
        engine, events = self.setup_long_inventory()
        transition_job(self.space, self.user, self.job.uuid, "cancel")
        self.slow_inventory(events)
        self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        self.assertGreater(self.clock.now(), worker.LEASE_DURATION.total_seconds())
        self.assertEqual(
            events, ["read", "write", "read"] + ["count"] * events.count("count")
        )
        self.assertEqual(self.job.state, State.CANCELLED)
        self.assertEqual(self.job.credentials_ciphertext, "")
        self.assertEqual(self.job.heartbeat_at, engine.now())
        self.assertEqual(self.job.lease_owner, "")
        self.assert_trace_report(Delivery.VERIFIED)
        self.forward.assert_called_once()

    def test_stolen_lease_aborts_cancel_readback_before_the_next_window(self):
        engine, events = self.setup_long_inventory()
        transition_job(self.space, self.user, self.job.uuid, "cancel")
        claimed = worker.claim_job(engine.now)
        before = self.job.traces.values().get()

        def steal_lease():
            TelemetryImportJob.objects.filter(pk=claimed.pk).update(
                lease_owner="replacement-worker"
            )

        self.slow_inventory(events, after_count=steal_lease)
        with self.assertRaises(worker.LeaseLost):
            engine._halt(claimed)
        self.assertEqual(events, ["read", "write", "read", "count"])
        self.assertEqual(self.job.traces.values().get(), before)
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, State.CANCELLING)
        self.assertEqual(self.job.lease_owner, "replacement-worker")
        self.assertTrue(self.job.credentials_ciphertext)
        self.assertIsNone(self.job.finished_at)
        self.forward.assert_called_once()

    def test_worker_shutdown_aborts_cancel_readback_before_the_next_window(self):
        engine, events = self.setup_long_inventory()
        transition_job(self.space, self.user, self.job.uuid, "cancel")
        self.slow_inventory(events, after_count=engine.stopped.set)
        self.assertTrue(engine.run_once())
        self.assertEqual(events, ["read", "write", "read", "count"])
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, State.CANCELLING)
        self.assertEqual(self.job.lease_owner, "")
        self.assertTrue(self.job.credentials_ciphertext)
        self.assertIsNone(self.job.finished_at)
        self.assertEqual(
            self.job.traces.get().delivery_state, Delivery.ACCEPTED_UNVERIFIED
        )
        self.forward.assert_called_once()

    def assert_delayed_recovery(self, *, pause):
        events = []
        adapter = MultiSpanAdapter(count=1)
        self.provider.visibility_delay = 100
        self.provider.read_fault = lambda: events.append(("read", self.clock.now()))

        def forward(upstream, payload, *args, **kwargs):
            events.append(("write", self.clock.now()))
            self.provider.store(payload)
            if not pause:
                raise requests.Timeout
            return response()

        self.forward.side_effect = forward
        fetch_trace = adapter.fetch_and_build_trace

        def refetch(*args, **kwargs):
            if fetch.call_count == 2:
                self.assertEqual(self.clock.now(), 90)
                if pause:
                    events.append(("pause", self.clock.now()))
                    transition_job(self.space, self.user, self.job.uuid, "pause")
                else:
                    events.append(("source_failed", self.clock.now()))
                    raise SourceFetchError("source_timeout")
            return fetch_trace(*args, **kwargs)

        with patch.object(
            adapter, "fetch_and_build_trace", side_effect=refetch
        ) as fetch:
            self.run_job(adapter)
            trace = self.job.traces.get()
            self.assertEqual(
                trace.delivery_state,
                Delivery.PENDING_DISPATCH if pause else Delivery.SOURCE_FAILED,
            )
            self.assertEqual(trace.part_manifest[0]["state"], "retry")
            self.assertEqual(trace.attempts, 2)
            self.assertEqual(
                self.job.state, State.PAUSED if pause else State.COMPLETED_WITH_ERRORS
            )
            self.assertEqual(events[:2], [("read", 0), ("write", 0)])
            self.assertEqual(
                events[-2:], [("read", 90), ("pause" if pause else "source_failed", 90)]
            )
            self.assertTrue(all(action == "read" for action, _ in events[2:-1]))
            self.clock.sleep(20)
            action = "resume" if pause else "retry-failed"
            events.append((action, self.clock.now()))
            transition_job(self.space, self.user, self.job.uuid, action)
            claimed = worker.claim_job()
            trace.refresh_from_db()
            self.assertEqual(
                trace.delivery_state,
                Delivery.PENDING_DISPATCH if pause else Delivery.DELIVERY_UNCERTAIN,
            )
            self.engine(adapter, provider=self.provider).run_claimed_job(claimed)
            self.assertEqual(fetch.call_count, 2)

        self.job.refresh_from_db()
        self.assert_trace_report(Delivery.VERIFIED)
        events.append(("verified", self.clock.now()))
        self.assertEqual(events[-3:], [(action, 110), ("read", 110), ("verified", 110)])
        self.forward.assert_called_once()
        self.assertEqual(self.job.counters["verified"], 1)
        self.assertEqual(self.job.counters.get("already_present", 0), 0)

    def test_paused_retry_reconciles_delayed_write_before_source_refetch(self):
        self.assert_delayed_recovery(pause=True)

    def test_retry_failed_reconciles_delayed_write_after_source_failure(self):
        self.assert_delayed_recovery(pause=False)

    def test_pre_send_capacity_backoff_can_prove_already_present(self):
        adapter = MultiSpanAdapter(count=1)
        self.queue_replay(adapter)
        events = []

        def busy_once():
            events.append("busy")
            self.provider.read_fault = lambda: events.append("read")
            raise TraceQueryServiceError("busy", code=3037)

        def backoff(delay):
            events.append("backoff")
            self.clock.sleep(delay)

        self.provider.read_fault = busy_once
        with patch.object(self.writer, "sleep", side_effect=backoff):
            self.run_job(adapter, capacity_backoff_base_seconds=0.5)
        self.assert_trace_report(Delivery.ALREADY_PRESENT)
        events.append("already_present")
        self.assertEqual(events, ["busy", "backoff", "read", "already_present"])
        self.forward.assert_not_called()
        self.assertEqual(self.job.counters["readback_backoffs"], 1)

    def test_persistent_pre_send_capacity_is_retryable_without_a_write(self):
        adapter = MultiSpanAdapter(count=1)
        self.queue_replay(adapter)
        events = []

        def busy():
            events.append("busy")
            raise TraceQueryServiceError("busy", code=3037)

        def backoff(delay):
            events.append("backoff")
            self.clock.sleep(delay)

        self.provider.read_fault = busy
        with patch.object(self.writer, "sleep", side_effect=backoff):
            self.run_job(adapter, capacity_backoff_base_seconds=0.25)
        trace = self.assert_trace_report(
            Delivery.DELIVERY_UNCERTAIN, "query_capacity_busy"
        )
        self.assertEqual(trace.attempts, 0)
        self.assertEqual(
            [part.get("state", "ready") for part in trace.part_manifest], ["ready"]
        )
        self.assertEqual(
            events, ["busy", "backoff"] * writer.MAX_BACKOFF_RETRIES + ["busy"]
        )
        self.assertEqual(
            self.job.counters["readback_backoffs"], writer.MAX_BACKOFF_RETRIES
        )
        self.forward.assert_not_called()
        self.provider.read_fault = lambda: events.append("read")
        transition_job(self.space, self.user, self.job.uuid, "retry-failed")
        claimed = worker.claim_job()
        trace.refresh_from_db()
        self.assertEqual(trace.delivery_state, Delivery.DISCOVERED)
        self.engine(adapter, provider=self.provider).run_claimed_job(claimed)
        self.job.refresh_from_db()
        self.assert_trace_report(Delivery.ALREADY_PRESENT)
        self.assertEqual(events[-2:], ["busy", "read"])
        self.forward.assert_not_called()

    def test_two_traces_settle_through_delayed_visibility_without_resending(self):
        self.provider.visibility_delay = 2
        self.read_mismatches = []

        def check_counter():
            self.job.refresh_from_db()
            self.read_mismatches.append(
                self.job.counters["consecutive_verify_mismatches"]
            )

        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload)
            self.provider.read_fault = check_counter
            return response()

        self.forward.side_effect = forward
        self.run_job()
        self.forward.assert_called_once()
        self.assertEqual(
            self.job.report_summary["delivery_breakdown"], {Delivery.VERIFIED: 2}
        )
        self.assertEqual(set(self.read_mismatches), {0})
        self.assertEqual(self.job.counters.get("trace_retries", 0), 0)
        self.assertGreaterEqual(self.clock.now(), 2)
        self.assertEqual(self.job.state, State.COMPLETED)

    def test_persistent_absence_after_clean_ack(self):
        self.run_job(MultiSpanAdapter(count=1), settling_timeout_seconds=0.5)
        self.assertEqual(self.forward.call_count, 3)
        trace = self.job.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.error_category, trace.attempts),
            (Delivery.ABSENT_AFTER_WRITE, "absent_after_write", 3),
        )
        self.assertEqual(self.job.counters["consecutive_verify_mismatches"], 0)
        self.assertEqual(self.job.counters["trace_retries"], 2)

    def test_persistent_absence_after_partial_ack(self):
        self.forward.return_value = response(rejected=2)
        self.run_job(MultiSpanAdapter(count=2), settling_timeout_seconds=0.5)
        trace = self.job.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.error_category),
            (Delivery.REJECTED, "rejected"),
        )
        self.assertEqual(self.forward.call_count, 3)
        self.assertEqual(self.job.counters["consecutive_verify_mismatches"], 0)

    def test_persistent_partial_presence_after_partial_ack(self):
        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload, select=lambda rows: rows[:1])
            return response(rejected=1)

        self.forward.side_effect = forward
        self.run_job(MultiSpanAdapter(count=2), settling_timeout_seconds=0.5)
        trace = self.job.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.error_category),
            (Delivery.PARTIALLY_REJECTED, "partially_rejected"),
        )
        self.assertEqual(self.forward.call_count, 3)
        self.assertEqual(self.job.counters["consecutive_verify_mismatches"], 0)

    def test_persistent_absence_after_timeouts_is_uncertain(self):
        self.forward.side_effect = requests.Timeout
        self.run_job(MultiSpanAdapter(count=1), settling_timeout_seconds=0.5)
        trace = self.job.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.error_category),
            (Delivery.DELIVERY_UNCERTAIN, "write_timeout"),
        )
        self.assertEqual(self.forward.call_count, 3)
        self.assertEqual(self.job.counters["consecutive_verify_mismatches"], 0)

    def test_legacy_clean_ack_evidence_survives_subsequent_timeouts(self):
        adapter = MultiSpanAdapter(count=1)

        def pause_after_ack(*args, **kwargs):
            transition_job(self.space, self.user, self.job.uuid, "pause")
            return response()

        self.forward.side_effect = pause_after_ack
        self.run_job(adapter)
        self.assertEqual(self.job.state, State.PAUSED)
        trace = self.job.traces.get()
        self.assertEqual(trace.delivery_state, Delivery.ACCEPTED_UNVERIFIED)
        trace.part_manifest[0].pop("batch_reason")
        trace.part_manifest[0].pop("ever_clean_accepted")
        trace.save(update_fields=["part_manifest"])

        transition_job(self.space, self.user, self.job.uuid, "resume")
        self.forward.side_effect = requests.Timeout
        self.run_job(adapter, settling_timeout_seconds=0.5)
        trace = self.job.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.error_category),
            (Delivery.ABSENT_AFTER_WRITE, "absent_after_write"),
        )
        self.assertEqual(self.forward.call_count, 3)
        self.assertEqual(self.job.counters["consecutive_verify_mismatches"], 0)

    def test_committed_native_deletion_prevents_retry_on_absent_trace(self):
        adapter = MultiSpanAdapter(count=1)
        mapped_id = make_mapper(self.job.source_namespace).map_trace_id(
            adapter.trace_ids[0]
        )
        TraceDeletionCommand.objects.create(
            space_id_at_admission=self.space.pk,
            agent_id_at_admission=self.agent.pk,
            actor_key_id=1,
            space_uuid=self.space.uuid,
            agent_uuid=self.agent.uuid,
            org_uuid="fixture-org",
            submitted_count=1,
            phase=TraceDeletionCommand.Phase.COMMITTED,
            sources=[{"trace_id": mapped_id, "source_id": "deleted-source"}],
        )
        self.run_job(adapter)
        self.forward.assert_called_once()
        trace = self.job.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.error_category),
            (Delivery.ABSENT_AFTER_WRITE, "deleted_trace_replay_marker"),
        )
        self.assertEqual(self.job.counters["consecutive_verify_mismatches"], 0)

    def test_production_capacity_result_backs_off_then_verifies(self):
        def busy_once():
            self.provider.read_fault = None
            raise TraceQueryServiceError("busy", code=3037)

        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload)
            self.provider.read_fault = busy_once
            return response()

        self.forward.side_effect = forward
        self.run_job(MultiSpanAdapter(count=1))
        self.forward.assert_called_once()
        self.assertGreaterEqual(self.job.counters["readback_backoffs"], 1)
        self.assertEqual(self.job.traces.get().delivery_state, Delivery.VERIFIED)

    def retry_and_assert_readback_only(self, adapter):
        queued = transition_job(self.space, self.user, self.job.uuid, "retry-failed")
        self.assertEqual(queued.state, State.QUEUED)
        claimed = worker.claim_job()
        trace = claimed.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.attempts), (Delivery.DELIVERY_UNCERTAIN, 0)
        )
        self.engine(adapter, provider=self.provider).run_claimed_job(claimed)
        trace.refresh_from_db()
        self.assertEqual((trace.delivery_state, trace.attempts), (Delivery.VERIFIED, 0))
        self.forward.assert_called_once()

    def test_persistent_capacity_is_retryable_without_a_blind_resend(self):
        adapter = MultiSpanAdapter(count=1)

        def busy():
            raise TraceQueryServiceError("busy", code=3037)

        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload)
            self.provider.read_fault = busy
            return response()

        self.forward.side_effect = forward
        self.run_job(adapter, settling_timeout_seconds=1)
        trace = self.job.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.error_category),
            (Delivery.DELIVERY_UNCERTAIN, "query_capacity_busy"),
        )
        self.assertGreater(self.job.counters["readback_backoffs"], 1)
        self.provider.read_fault = None
        self.retry_and_assert_readback_only(adapter)

    def test_missing_collector_key_is_retryable_without_a_blind_resend(self):
        adapter = MultiSpanAdapter(count=1)

        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload, stamp_key=False)
            return response()

        self.forward.side_effect = forward
        self.run_job(adapter)
        trace = self.job.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.error_category),
            (Delivery.DELIVERY_UNCERTAIN, "missing_collector_key_id"),
        )
        self.assertEqual(self.clock.now(), 0)
        self.provider.store(self.forward.call_args.args[1])
        self.retry_and_assert_readback_only(adapter)

    def test_four_initial_parts_are_sent_without_charging_retries(self):
        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload)
            if self.forward.call_count <= 3:
                raise requests.Timeout
            return response()

        self.forward.side_effect = forward
        self.run_job(MultiSpanAdapter(count=1501))
        parts = [spans(call.args[1]) for call in self.forward.call_args_list]
        self.assertEqual([len(part) for part in parts], [500, 500, 500, 1])
        self.assertEqual(len({span.span_id for part in parts for span in part}), 1501)
        trace = self.job.traces.get()
        self.assertEqual((trace.delivery_state, trace.attempts), (Delivery.VERIFIED, 1))
        self.assertEqual(
            [part["state"] for part in trace.part_manifest],
            ["observed", "observed", "observed", "accepted"],
        )
        self.assertEqual(self.job.counters.get("trace_retries", 0), 0)

    def test_recovery_confirms_dispatched_parts_and_sends_queued_part(self):
        class ProcessDied(BaseException):
            pass

        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload)
            raise ProcessDied

        adapter = MultiSpanAdapter()
        self.forward.side_effect = forward
        with self.assertRaises(ProcessDied):
            self.run_job(adapter)
        TelemetryImportJob.objects.filter(pk=self.job.pk).update(
            lease_expires_at=timezone.now() - timedelta(seconds=1)
        )

        def accept(upstream, payload, *args, **kwargs):
            self.provider.store(payload)
            return response()

        self.forward.side_effect = accept
        self.run_job(adapter)
        self.assertEqual(
            [len(spans(call.args[1])) for call in self.forward.call_args_list], [500, 1]
        )
        self.assertEqual(self.job.traces.get().delivery_state, Delivery.VERIFIED)
        self.assertEqual(self.job.counters.get("trace_retries", 0), 0)

    def test_unexpected_id_replacing_expected_span_is_not_retried(self):
        def replace_span(rows):
            rows[0]["span_id"] = "12" * 8
            return rows

        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload, select=replace_span)
            return response()

        self.forward.side_effect = forward
        self.run_job(MultiSpanAdapter(count=2))
        self.forward.assert_called_once()
        trace = self.job.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.error_category),
            (Delivery.VERIFY_MISMATCH, "span_set_mismatch"),
        )
        self.assertEqual(self.job.counters["consecutive_verify_mismatches"], 1)

    def test_scope_mismatch_with_another_part_missing_is_not_retried(self):
        def wrong_scope(rows):
            rows[0]["resource_attributes"]["aivision.space.id"] = "wrong-space"
            return rows

        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload, select=wrong_scope)
            raise requests.Timeout

        self.forward.side_effect = forward
        self.run_job(MultiSpanAdapter())
        self.forward.assert_called_once()
        trace = self.job.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.error_category),
            (Delivery.VERIFY_MISMATCH, "scope_mismatch"),
        )
        self.assertEqual(trace.part_manifest[1].get("state", "ready"), "ready")
        self.assertEqual(self.job.counters["consecutive_verify_mismatches"], 1)

    def test_value_mismatch_with_job_key_is_not_retried(self):
        def change_value(rows):
            rows[0]["name"] = "Changed in storage"
            return rows

        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload, select=change_value)
            return response()

        self.forward.side_effect = forward
        self.run_job(MultiSpanAdapter(count=1))
        self.forward.assert_called_once()
        trace = self.job.traces.get()
        self.assertEqual(
            (trace.delivery_state, trace.error_category),
            (Delivery.VERIFY_MISMATCH, "value_mismatch_with_job_key"),
        )
        self.assertEqual(self.job.counters["consecutive_verify_mismatches"], 1)
        self.assertEqual(self.clock.now(), 0)

    def test_cancel_after_pause_and_resume_marks_only_dispatched_work_uncertain(self):
        def forward(upstream, payload, *args, **kwargs):
            self.provider.store(payload)
            transition_job(self.space, self.user, self.job.uuid, "pause")
            return response()

        self.forward.side_effect = forward
        self.run_job(MultiSpanAdapter())
        self.assertEqual(self.job.state, State.PAUSED)
        trace = self.job.traces.get()
        self.assertEqual(trace.delivery_state, Delivery.PENDING_DISPATCH)
        self.job.traces.create(
            stage=trace.stage,
            source_trace_id="untouched",
            mapped_trace_id=make_mapper().map_trace_id("untouched"),
            delivery_state=Delivery.PENDING_DISPATCH,
            part_manifest=[{"index": 0, "span_ids": ["01"], "state": "ready"}],
        )
        resumed = transition_job(self.space, self.user, self.job.uuid, "resume")
        self.assertEqual(resumed.state, State.QUEUED)
        transition_job(self.space, self.user, self.job.uuid, "cancel")
        trace.refresh_from_db()
        self.job.refresh_from_db()
        self.assertEqual(trace.delivery_state, Delivery.DELIVERY_UNCERTAIN)
        self.assertEqual(trace.error_category, "cancelled_partial_dispatch")
        self.assertEqual(trace.part_manifest[0]["state"], "accepted")
        self.assertEqual(self.job.state, State.CANCELLED)
        self.assertEqual(self.job.credentials_ciphertext, "")
        self.forward.assert_called_once()
        self.assertEqual(len(spans(self.forward.call_args.args[1])), 500)
        self.assertEqual(len(self.provider.detail_reads), 1)
        self.assertEqual(
            _job_payload(self.job, detail=True)["delivery_breakdown"],
            {Delivery.DELIVERY_UNCERTAIN: 1, Delivery.PENDING_DISPATCH: 1},
        )

    def test_cancel_after_ack_performs_one_immediate_read_without_resending(self):
        detail_reads_at_ack = []

        def forward(*args, **kwargs):
            detail_reads_at_ack.extend(self.provider.detail_reads)
            transition_job(self.space, self.user, self.job.uuid, "cancel")
            return response()

        self.forward.side_effect = forward
        self.run_job(MultiSpanAdapter(count=1))
        self.forward.assert_called_once()
        self.assertEqual(len(self.provider.detail_reads) - len(detail_reads_at_ack), 1)
        self.assertEqual(self.clock.now(), 0)
        trace = self.job.traces.get()
        self.assertEqual(trace.delivery_state, Delivery.DELIVERY_UNCERTAIN)
        self.assertEqual(trace.error_category, "trace_absent")
        self.assertEqual(self.job.state, State.CANCELLED)
        self.assertEqual(self.job.credentials_ciphertext, "")
        self.assertEqual(self.job.counters["consecutive_verify_mismatches"], 0)
        self.assertEqual(self.job.counters["failed"], 0)
        self.assertEqual(
            self.job.report_summary["delivery_breakdown"],
            {Delivery.DELIVERY_UNCERTAIN: 1},
        )


@job_settings
class ManagementCommandTests(JobFixtures, TransactionTestCase):
    def test_unsupported_topology_leaves_queued_jobs_untouched(self):
        engine = self.engine(verify=verified)
        for topology in (
            {"AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS": 2},
            {"AIVISION_TELEMETRY_IMPORT_WORKER_MODE": "external"},
            {"AIVISION_TELEMETRY_IMPORT_ENABLED": False},
        ):
            with (
                self.subTest(**topology),
                self.settings(**topology),
                patch.object(worker, "sweep_retention") as sweep,
            ):
                self.assertIsNone(call_command("run_telemetry_imports", "--once"))
                self.assertFalse(engine.run_once())
                self.assertIsNone(worker.claim_job())
                sweep.assert_not_called()
                self.job.refresh_from_db()
                self.assertEqual(self.job.state, State.QUEUED)
                self.assertIsNone(self.job.heartbeat_at)
                self.forward.assert_not_called()

        self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertGreater(self.forward.call_count, 0)

    def test_management_command_exits_cleanly_when_idle(self):
        TelemetryImportJob.objects.filter(pk=self.job.pk).update(state=State.PAUSED)
        self.assertIsNone(
            call_command(
                "run_telemetry_imports",
                "--idle-exit",
                "0.01",
                "--poll-interval",
                "0.001",
            )
        )
        self.forward.assert_not_called()


@job_settings
class InFlightCancellationTests(JobFixtures, TransactionTestCase):
    def test_cancel_during_in_flight_request_preserves_last_write_and_stops(self):
        for status in (200, 503):
            with self.subTest(status=status):
                if status == 503:
                    self.job = self.create_job()
                self.forward.reset_mock()
                entered = threading.Event()
                release = threading.Event()
                errors = []
                committed = []

                def send(
                    upstream,
                    payload,
                    *_args,
                    entered=entered,
                    release=release,
                    status=status,
                    committed=committed,
                    **_kwargs,
                ):
                    entered.set()
                    if not release.wait(5):
                        raise AssertionError("test did not release the collector")
                    if status == 200:
                        committed.extend(span.span_id.hex() for span in spans(payload))
                    return response(status)

                def run(errors=errors):
                    try:
                        self.engine(MultiSpanAdapter()).run_once()
                    except BaseException as exc:
                        errors.append(exc)
                    finally:
                        close_old_connections()

                self.forward.side_effect = send
                thread = threading.Thread(target=run)
                thread.start()
                try:
                    self.assertTrue(entered.wait(5))
                    transition_job(self.space, self.user, self.job.uuid, "cancel")
                    self.job.refresh_from_db()
                    self.assertEqual(self.job.state, State.CANCELLING)
                    self.assertTrue(self.job.credentials_ciphertext)
                finally:
                    release.set()
                    thread.join(5)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])
                self.forward.assert_called_once()
                self.job.refresh_from_db()
                self.assertEqual(self.job.state, State.CANCELLED)
                self.assertEqual(self.job.credentials_ciphertext, "")
                self.assertFalse(self.job.lease_owner)
                self.assertEqual(len(committed), 500 if status == 200 else 0)
                trace = self.job.traces.get()
                self.assertEqual(trace.delivery_state, Delivery.DELIVERY_UNCERTAIN)
                if committed:
                    self.assertEqual(
                        set(committed), set(trace.part_manifest[0]["span_ids"])
                    )


@job_settings
class LeaseRenewalThrottlingTests(JobFixtures, TestCase):
    @staticmethod
    def _lease_update_queries(queries):
        table = TelemetryImportJob._meta.db_table.upper()
        matched = []
        for entry in queries:
            upper_sql = entry["sql"].lstrip().upper()
            if (
                upper_sql.startswith("UPDATE ")
                and table in upper_sql
                and "LEASE_EXPIRES_AT" in upper_sql.split("WHERE", 1)[0]
            ):
                matched.append(entry["sql"])
        return matched

    def test_checkpoints_throttle_lease_renewals_within_interval(self):
        class TenTraceAdapter(MultiSpanAdapter):
            trace_ids = tuple(f"trace-{index}" for index in range(10))

        start = timezone.now()

        def wall_clock():
            return start + timedelta(seconds=self.clock.now())

        adapter = TenTraceAdapter(count=1)
        fetch = adapter.fetch_and_build_trace

        def paced_fetch(*args, **kwargs):
            self.clock.sleep(1)
            return fetch(*args, **kwargs)

        with (
            patch.object(adapter, "fetch_and_build_trace", side_effect=paced_fetch),
            CaptureQueriesContext(connection) as queries,
        ):
            self.run_job(adapter, verify=verified, now=wall_clock)

        lease_updates = self._lease_update_queries(queries)
        # Only initial claim and final release write lease_expires_at during a 10 s run.
        self.assertEqual(len(lease_updates), 2, lease_updates)
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(
            self.job.traces.filter(delivery_state=Delivery.VERIFIED).count(), 10
        )
        self.assertIsNone(self.job.lease_expires_at)
        self.assertEqual(self.job.heartbeat_at, wall_clock())

    def test_checkpoints_renew_at_interval_when_ttl_shortened_and_under_short_lease(
        self,
    ):
        start = timezone.now()

        def wall_clock():
            return start + timedelta(seconds=self.clock.now())

        engine = self.engine(verify=verified, now=wall_clock)
        claimed = worker.claim_job(wall_clock)
        self.assertIsNotNone(claimed)

        observed_expiries = []
        with CaptureQueriesContext(connection) as queries:
            for elapsed in range(0, 66, 5):
                self.clock.time = elapsed
                with engine._checkpoint(claimed) as current:
                    observed_expiries.append(current.lease_expires_at)

        # Renewals fire only at t=20, 40, 60 across 14 checkpoints.
        self.assertEqual(len(self._lease_update_queries(queries)), 3)
        self.assertEqual(
            sorted(set(observed_expiries)),
            [
                start + timedelta(seconds=offset) + worker.LEASE_DURATION
                for offset in (0, 20, 40, 60)
            ],
        )

        # Externally shortened TTL triggers renewal even inside the renewal interval.
        self.clock.time = 62
        TelemetryImportJob.objects.filter(pk=claimed.pk).update(
            lease_expires_at=wall_clock() + timedelta(seconds=10)
        )
        with CaptureQueriesContext(connection) as shortened_queries:
            with engine._checkpoint(claimed) as current:
                self.assertEqual(
                    current.lease_expires_at, wall_clock() + worker.LEASE_DURATION
                )
                self.assertEqual(current.heartbeat_at, wall_clock())
        self.assertEqual(len(self._lease_update_queries(shortened_queries)), 1)

        # Short LEASE_DURATION clamps renewal interval to LEASE_DURATION / 2.
        with patch.object(worker, "LEASE_DURATION", timedelta(seconds=10)):
            TelemetryImportJob.objects.filter(pk=claimed.pk).update(
                heartbeat_at=wall_clock(),
                lease_expires_at=wall_clock() + timedelta(seconds=10),
            )
            self.clock.time = 66
            with CaptureQueriesContext(connection) as short_skip:
                with engine._checkpoint(claimed):
                    pass
            self.assertEqual(len(self._lease_update_queries(short_skip)), 0)

            self.clock.time = 67
            with CaptureQueriesContext(connection) as short_renew:
                with engine._checkpoint(claimed) as current:
                    self.assertEqual(
                        current.lease_expires_at, wall_clock() + timedelta(seconds=10)
                    )
            self.assertEqual(len(self._lease_update_queries(short_renew)), 1)

    def test_throttled_checkpoint_detects_lease_loss_and_pause_immediately(self):
        start = timezone.now()

        def wall_clock():
            return start + timedelta(seconds=self.clock.now())

        engine = self.engine(verify=verified, now=wall_clock)

        # Stolen lease inside renewal interval raises LeaseLost immediately.
        claimed = worker.claim_job(wall_clock)
        self.clock.time = 1
        TelemetryImportJob.objects.filter(pk=claimed.pk).update(
            lease_owner="other-worker"
        )
        with self.assertRaises(worker.LeaseLost):
            with engine._checkpoint(claimed):
                pass

        # Guarded renewal raises LeaseLost if ownership changed before the UPDATE.
        stale = TelemetryImportJob(
            pk=claimed.pk,
            lease_owner=claimed.lease_owner,
            lease_expires_at=wall_clock() + worker.LEASE_DURATION,
            heartbeat_at=start,
        )
        self.clock.time = 25
        with self.assertRaises(worker.LeaseLost):
            worker.TelemetryImportWorker._renew_lease_if_due(stale, wall_clock())
        self.job.refresh_from_db()
        self.assertEqual(self.job.lease_owner, "other-worker")
        self.assertNotEqual(self.job.heartbeat_at, wall_clock())

        # Expired lease inside renewal interval raises LeaseLost immediately.
        TelemetryImportJob.objects.filter(pk=claimed.pk).update(
            state=State.PAUSED, lease_owner="", lease_expires_at=None
        )
        self.job = self.create_job()
        self.clock.time = 0
        claimed = worker.claim_job(wall_clock)
        self.assertIsNotNone(claimed)
        self.clock.time = 1
        TelemetryImportJob.objects.filter(pk=claimed.pk).update(
            lease_expires_at=wall_clock() - timedelta(seconds=1)
        )
        with self.assertRaises(worker.LeaseLost):
            with engine._checkpoint(claimed):
                pass

        # Concurrent PAUSING transition halts immediately and releases cleanly in 1 write.
        TelemetryImportJob.objects.filter(pk=claimed.pk).update(
            state=State.PAUSED, lease_owner="", lease_expires_at=None
        )
        self.job = self.create_job()
        self.clock.time = 0
        claimed = worker.claim_job(wall_clock)
        self.assertIsNotNone(claimed)
        self.clock.time = 5
        transition_job(self.space, self.user, self.job.uuid, "pause")
        with self.assertRaises(worker.JobHalted):
            engine._boundary(claimed)
        with CaptureQueriesContext(connection) as halt_queries:
            engine._halt(claimed)
        self.assertEqual(len(self._lease_update_queries(halt_queries)), 1)
        self.job.refresh_from_db()
        self.assertEqual(self.job.state, State.PAUSED)
        self.assertEqual(self.job.lease_owner, "")
        self.assertIsNone(self.job.lease_expires_at)
        self.assertEqual(self.job.heartbeat_at, wall_clock())

    def test_job_table_omits_redundant_standalone_lease_expires_at_index(self):
        field = TelemetryImportJob._meta.get_field("lease_expires_at")
        self.assertFalse(field.db_index)
        composite = [
            idx
            for idx in TelemetryImportJob._meta.indexes
            if idx.name == "idx_ti_job_state_lease"
        ]
        self.assertEqual(len(composite), 1)
        self.assertEqual(list(composite[0].fields), ["state", "lease_expires_at"])

        with connection.cursor() as cursor:
            constraints = connection.introspection.get_constraints(
                cursor, TelemetryImportJob._meta.db_table
            )
        standalone_lease_indexes = [
            name
            for name, info in constraints.items()
            if info.get("index") and info.get("columns") == ["lease_expires_at"]
        ]
        self.assertEqual(standalone_lease_indexes, [])
        self.assertIn("idx_ti_job_state_lease", constraints)
        self.assertEqual(
            constraints["idx_ti_job_state_lease"]["columns"],
            ["state", "lease_expires_at"],
        )

    def _reset_single_job(self):
        TelemetryImportJob.objects.all().delete()
        self.job = self.create_job()
        self.clock = FakeClock()
        self.writer = writer.CollectorWriter(
            clock=self.clock.now, sleep=self.clock.sleep, jitter=lambda *_: 0.25
        )
        self.forward.reset_mock()

    def _run_slow_scores_fixture(self, *, page_chunk_delays, on_page2_chunk=None):
        self._reset_single_job()
        dataset, server, _ = SlowLangfuseWorkerTests.start_source(
            self, observations=1, scores=300
        )
        for score in dataset.scores:
            score["traceId"] = ""
        for score in dataset.scores[100:200]:
            score["comment"] = "x" * 2850
        self.job.rate_limit_rps = 5
        self.job.save(update_fields=["rate_limit_rps"])
        engine = self.engine(
            LangfuseImportAdapter(), verify=verified, now=self.wall_clock
        )
        read_body = outbound_guard._read_bounded_body
        pages = []
        page2_chunks = 0

        def timed_body(response, **kwargs):
            nonlocal page2_chunks
            last = server.request_log[-1]
            if not last["path"].endswith("/scores"):
                return read_body(response, **kwargs)
            page = int(last["query"]["page"])
            raw_read = response.read
            delays = []

            def delayed_read(*args, **kw):
                nonlocal page2_chunks
                chunk = raw_read(*args, **kw)
                if chunk:
                    delay = page_chunk_delays[page]
                    self.clock.sleep(delay)
                    delays.append(delay)
                    if page == 2:
                        page2_chunks += 1
                        if on_page2_chunk is not None:
                            on_page2_chunk(page2_chunks)
                return chunk

            with patch.object(response, "read", side_effect=delayed_read):
                body = read_body(response, **kwargs)
            pages.append((page, len(body), delays))
            return body

        with patch.object(outbound_guard, "_read_bounded_body", side_effect=timed_body):
            self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        return pages, page2_chunks

    def test_slow_scores_response_renews_lease_and_completes_in_one_pass(self):
        pages, page2_chunks = self._run_slow_scores_fixture(
            page_chunk_delays={1: 15, 2: 22, 3: 1}
        )
        self.assertGreaterEqual(page2_chunks, 5)
        self.assertEqual([page for page, _, _ in pages], [1, 2, 3])
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(self.forward.call_count, 1)
        self.assertEqual(
            self.job.report_summary["left_behind"]["scores_left_behind"], 0
        )

    def test_slow_scores_response_stops_on_ownership_loss_expiry_or_pause(self):
        # Ownership change mid-body stops immediately without reviving lease or finishing.
        def steal_on_chunk_2(chunk_index):
            if chunk_index == 2:
                TelemetryImportJob.objects.filter(pk=self.job.pk).update(
                    lease_owner="other-worker",
                    lease_expires_at=self.wall_clock() + worker.LEASE_DURATION,
                )

        pages, page2_chunks = self._run_slow_scores_fixture(
            page_chunk_delays={1: 15, 2: 22, 3: 1},
            on_page2_chunk=steal_on_chunk_2,
        )
        self.assertEqual(page2_chunks, 2)
        self.assertEqual([page for page, _, _ in pages], [1])
        self.assertEqual(self.job.state, State.RUNNING)
        self.assertEqual(self.job.lease_owner, "other-worker")
        self.assertEqual(self.job.report_summary, {})

        # Lease expiry mid-body stops without reviving lease.
        pages, page2_chunks = self._run_slow_scores_fixture(
            page_chunk_delays={1: 15, 2: 110, 3: 1}
        )
        self.assertEqual(page2_chunks, 1)
        self.assertEqual([page for page, _, _ in pages], [1])
        self.assertEqual(self.job.state, State.RUNNING)
        self.assertLessEqual(self.job.lease_expires_at, self.wall_clock())
        self.assertEqual(self.job.report_summary, {})

        # Pause mid-body stops immediately and releases cleanly to PAUSED.
        def pause_on_chunk_2(chunk_index):
            if chunk_index == 2:
                transition_job(self.space, self.user, self.job.uuid, "pause")

        pages, page2_chunks = self._run_slow_scores_fixture(
            page_chunk_delays={1: 15, 2: 22, 3: 1},
            on_page2_chunk=pause_on_chunk_2,
        )
        self.assertEqual(page2_chunks, 2)
        self.assertEqual([page for page, _, _ in pages], [1])
        self.assertEqual(self.job.state, State.PAUSED)
        self.assertEqual(self.job.lease_owner, "")
        self.assertIsNone(self.job.lease_expires_at)

    def _run_paced_collector_case(self, *, rate, reject, span_count=None):
        self._reset_single_job()
        adapter = MultiSpanAdapter(
            count=span_count if span_count is not None else (1 if reject else 501)
        )
        fetch = adapter.fetch_and_build_trace

        def slow_fetch(*args, **kwargs):
            self.clock.sleep(15)
            return fetch(*args, **kwargs)

        adapter.fetch_and_build_trace = slow_fetch
        start = timezone.now()

        def wall_clock():
            return start + timedelta(seconds=self.clock.now())

        provider = StoredTraceProvider(self.job, self.clock)
        sent = []

        def forward(upstream, payload, *args, **kwargs):
            sent.append(round(self.clock.now(), 3))
            if reject:
                return response(429, retry_after=1)
            provider.store(payload)
            return response()

        self.forward.side_effect = forward
        engine = self.engine(adapter, now=wall_clock, provider=provider)
        with self.settings(
            AIVISION_TELEMETRY_IMPORT_WRITE_RATE_LIMIT_RPS=rate,
            AIVISION_NATIVE_TRACE_HISTORY_START=(
                self.job.window_from - timedelta(days=1)
            ).isoformat(),
        ):
            self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        return sent, self.job.traces.get()

    def test_collector_pacing_preserves_lease_for_multipart_and_retries(self):
        sent, trace = self._run_paced_collector_case(rate=0.009, reject=False)
        self.assertEqual(sent, [15.0, 126.111])
        self.assertEqual(self.job.state, State.COMPLETED)
        self.assertEqual(trace.delivery_state, Delivery.VERIFIED)

        for rate, expected_sent in (
            (0.009, [15.0, 126.111, 237.222]),
            (2.0, [15.0, 16.0, 17.0]),
        ):
            with self.subTest(rate=rate):
                sent, trace = self._run_paced_collector_case(rate=rate, reject=True)
                self.assertEqual(sent, expected_sent)
                self.assertEqual(self.job.state, State.COMPLETED_WITH_ERRORS)
                self.assertEqual(trace.delivery_state, Delivery.REJECTED)
                self.assertEqual(self.job.counters.get("write_backoffs"), 2)

    def _assert_pacing_wait_aborts(self, *, reject, interrupt, interrupt_at):
        self._reset_single_job()
        triggered = False
        start = timezone.now()

        def wall_clock():
            return start + timedelta(seconds=self.clock.now())

        def interrupt_sleep(delay):
            nonlocal triggered
            self.clock.sleep(delay)
            if not triggered and self.clock.now() >= interrupt_at:
                triggered = True
                if interrupt == "pause":
                    transition_job(self.space, self.user, self.job.uuid, "pause")
                elif interrupt == "cancel":
                    transition_job(self.space, self.user, self.job.uuid, "cancel")
                else:
                    TelemetryImportJob.objects.filter(pk=self.job.pk).update(
                        lease_owner="other-worker",
                        lease_expires_at=wall_clock() + worker.LEASE_DURATION,
                    )

        self.writer = writer.CollectorWriter(
            clock=self.clock.now,
            sleep=interrupt_sleep,
            jitter=lambda *_: 0.25,
        )
        adapter = MultiSpanAdapter(count=1 if reject else 501)
        fetch = adapter.fetch_and_build_trace

        def slow_fetch(*args, **kwargs):
            self.clock.sleep(15)
            return fetch(*args, **kwargs)

        adapter.fetch_and_build_trace = slow_fetch
        provider = StoredTraceProvider(self.job, self.clock)
        sent = []

        def forward(upstream, payload, *args, **kwargs):
            sent.append(round(self.clock.now(), 3))
            if reject:
                return response(429, retry_after=1)
            provider.store(payload)
            return response()

        self.forward.side_effect = forward
        engine = self.engine(adapter, now=wall_clock, provider=provider)
        with self.settings(
            AIVISION_TELEMETRY_IMPORT_WRITE_RATE_LIMIT_RPS=0.009,
            AIVISION_NATIVE_TRACE_HISTORY_START=(
                self.job.window_from - timedelta(days=1)
            ).isoformat(),
        ):
            self.assertTrue(engine.run_once())
        self.job.refresh_from_db()
        self.assertTrue(triggered)
        self.assertEqual(sent, [15.0])
        if interrupt == "pause":
            self.assertEqual(self.job.state, State.PAUSED)
            self.assertEqual(self.job.lease_owner, "")
        elif interrupt == "cancel":
            self.assertEqual(self.job.state, State.CANCELLED)
            self.assertEqual(self.job.lease_owner, "")
        else:
            self.assertEqual(self.job.state, State.RUNNING)
            self.assertEqual(self.job.lease_owner, "other-worker")

    def test_collector_pacing_wait_aborts_on_pause_cancel_and_lease_loss(self):
        for reject in (False, True):
            for interrupt in ("pause", "cancel", "steal"):
                for interrupt_at in (50.0, 126.1):
                    with self.subTest(
                        reject=reject,
                        interrupt=interrupt,
                        interrupt_at=interrupt_at,
                    ):
                        self._assert_pacing_wait_aborts(
                            reject=reject,
                            interrupt=interrupt,
                            interrupt_at=interrupt_at,
                        )
