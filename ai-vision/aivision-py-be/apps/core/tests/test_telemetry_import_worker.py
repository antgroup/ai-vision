import base64
import hashlib
import json
import struct
import threading
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from django.core.management import call_command
from django.db import close_old_connections
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)

from apps.core.models import (
    Agent,
    AgentTypeConfig,
    DataSource,
    Space,
    SpaceOperationLog,
    TelemetryImportJob,
    TelemetryImportStage,
    TelemetryImportTrace,
)
from apps.core.services.ingest_token import verify_ingest_token
from apps.core.telemetry_import import batching, worker, writer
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
    SECONDARY_WINDOW_TO,
    LocalLangfuseV3Server,
    build_expected_manifest,
    build_langfuse_v3_sample_dataset,
)
from apps.core.telemetry_import.id_mapping import TelemetryIdMapper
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

    def __init__(self, count=501, span_bytes=0):
        self.count = count
        self.span_bytes = span_bytes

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
        session_id = id_mapper.map_session_id(" Exact ")
        start_ns = timestamp_ns(stage_window[0].isoformat())
        request = ExportTraceServiceRequest()
        resource = request.resource_spans.add()
        scope = resource.scope_spans.add()
        scope.scope.name = "fixture"
        for index in range(self.count):
            span = scope.spans.add(
                name="Fixture span",
                trace_id=bytes.fromhex(trace_id),
                span_id=bytes.fromhex(
                    id_mapper.map_span_id(source_trace_id, str(index))
                ),
                start_time_unix_nano=start_ns,
                end_time_unix_nano=start_ns + 1_000_000,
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


job_settings = override_settings(
    AIVISION_TELEMETRY_IMPORT_ENABLED=True,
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

    def engine(self, adapter=None, verify=None, *, check=None):
        registry = TelemetryImportAdapterRegistry()
        registry.register(
            adapter if adapter is not None else FixtureTelemetryImportAdapter()
        )
        verifier = worker.PendingVerifier()
        if verify is not None:
            verifier.verify_trace = verify
        if check is not None:
            verifier.check_already_present = check
        return worker.TelemetryImportWorker(
            registry=registry, writer=self.writer, verifier=verifier
        )

    def run_job(self, adapter=None, verify=None):
        self.assertTrue(self.engine(adapter, verify).run_once())
        self.job.refresh_from_db()


@job_settings
class WorkerTests(JobFixtures, TestCase):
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
        self.assertEqual(self.clock.time, 6.5)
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
            if len(sent) == 2:
                return VerificationResult(
                    Delivery.VERIFY_MISMATCH, stale_span_ids=(sent[1][0],)
                )
            return VerificationResult(
                Delivery.VERIFY_MISMATCH,
                retryable_part_indices=(1,),
                missing_span_ids=(sent[0][0],),
            )

        self.forward.side_effect = forward
        self.run_job(MultiSpanAdapter(), verify=verify)
        self.assertEqual([len(part) for part in sent], [500, 1, 1, 1])
        self.assertEqual(sent[1:], [sent[1]] * 3)
        trace = self.job.traces.get()
        self.assertEqual(trace.attempts, 3)
        self.assertEqual(trace.delivery_state, Delivery.VERIFY_MISMATCH)

    def test_absent_after_write_without_retryable_evidence_is_terminal(self):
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
        self.assertEqual(
            self.job.traces.get().delivery_state, Delivery.ABSENT_AFTER_WRITE
        )
        self.assertEqual(self.job.counters["failed"], 1)

    def test_cancel_marks_only_paused_partial_dispatch_uncertain(self):
        adapter = MultiSpanAdapter()

        def forward(*args, **kwargs):
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                transition_job(self.space, self.user, self.job.uuid, "pause")
            self.assertEqual(callbacks, [])
            return response()

        self.forward.side_effect = forward
        self.run_job(adapter)
        self.assertEqual(self.job.state, State.PAUSED)
        trace = self.job.traces.get()
        self.assertEqual(trace.delivery_state, Delivery.PENDING_DISPATCH)
        transition_job(self.space, self.user, self.job.uuid, "cancel")
        trace.refresh_from_db()
        self.assertEqual(trace.delivery_state, Delivery.DELIVERY_UNCERTAIN)
        self.assertEqual(trace.error_category, "cancelled_partial_dispatch")
        self.assertEqual(trace.part_manifest[0]["state"], "accepted")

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
            self.assertFalse(check_full_inventory)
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
            self.assertFalse(check_full_inventory)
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
            Delivery.ABSENT_AFTER_WRITE,
            *([Delivery.VERIFY_MISMATCH] * 5),
        ]
        verify = Mock(side_effect=[VerificationResult(state) for state in sequence])
        self.run_job(adapter, verify=verify)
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

        def forward(*args, **kwargs):
            transition_job(self.space, self.user, self.job.uuid, "pause")
            return response()

        self.forward.side_effect = forward
        self.run_job(adapter)
        self.assertEqual(self.job.state, State.PAUSED)
        self.assertTrue(self.job.credentials_ciphertext)
        self.forward.assert_called_once()
        self.assertEqual(len(spans(self.forward.call_args.args[1])), 500)
        self.forward.reset_mock(side_effect=True)
        with (
            self.settings(
                AIVISION_NATIVE_TRACE_HISTORY_START=(
                    self.job.window_from - timedelta(days=1)
                ).isoformat(),
            ),
            patch("apps.core.telemetry_import.service.touch_wake_file"),
            patch(
                "apps.core.telemetry_import.service.get_default_registry",
                return_value=self.engine(adapter).registry,
            ),
        ):
            transition_job(self.space, self.user, self.job.uuid, "resume")
        self.run_job(adapter, verify=verified)
        self.forward.assert_called_once()
        self.assertEqual(len(spans(self.forward.call_args.args[1])), 1)
        self.assertEqual(self.job.state, State.COMPLETED)

    def test_shutdown_between_parts_releases_running_job_for_immediate_resume(self):
        adapter = MultiSpanAdapter()
        engine = self.engine(adapter, verify=verified)
        credentials = self.job.credentials_ciphertext

        def forward(*args, **kwargs):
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
        self.run_job(adapter, verify=verified)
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
                Delivery.ABSENT_AFTER_WRITE, retryable_part_indices=(0,)
            ),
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
            self.assertEqual(check_full_inventory, not read_ids)
            read_ids.append(expectation.mapped_trace_id)
            if len(read_ids) == 1:
                return VerificationResult(
                    Delivery.ABSENT_AFTER_WRITE, retryable_part_indices=(0,)
                )
            return verified(space, agent, job_key_id, expectation)

        self.forward.reset_mock()
        self.engine(adapter, retry_readback).run_claimed_job(claimed)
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
        in_memory_provider = SimpleNamespace(get_trace_detail=get_trace_detail)
        verifier = SignozTelemetryImportVerifier(provider=in_memory_provider)
        engine = worker.TelemetryImportWorker(writer=self.writer, verifier=verifier)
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
        self.assertEqual(trace.delivery_state, Delivery.ABSENT_AFTER_WRITE)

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
            self.job.traces.filter(delivery_state=Delivery.ABSENT_AFTER_WRITE).count(),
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
class ManagementCommandTests(JobFixtures, TransactionTestCase):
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
