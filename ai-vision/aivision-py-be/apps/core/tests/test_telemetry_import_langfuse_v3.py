"""End-to-end tests for RFC 0005 / #309 self-hosted Langfuse v3 extraction & OTLP mapping."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from django.test import SimpleTestCase, TestCase, override_settings
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

from apps.core.models import (
    Agent,
    AgentTypeConfig,
    DataSource,
    ObservationSubjectBinding,
    Space,
    User,
)
from apps.core.telemetry_import.adapters.langfuse_v3 import (
    IMPORT_SCOPE_NAME,
    LangfuseImportAdapter,
)
from apps.core.telemetry_import.contracts import (
    SOURCE_API_GENERATION_UNSUPPORTED,
    SOURCE_CREDENTIALS_INVALID,
    SOURCE_INVALID_CREDENTIALS,
    SOURCE_UNREACHABLE,
    AdapterContext,
    KnownUsage,
    SourceConnectionError,
    SourceFetchError,
    SourceNamespace,
    UnsupportedSourceTypeError,
    VerificationExpectation,
    VerificationLimitExceededError,
)
from apps.core.telemetry_import.expectation import (
    build_verification_expectation_from_detail,
    build_verification_expectation_from_otlp,
    otlp_bytes_to_trace_detail,
)
from apps.core.telemetry_import.fixtures.langfuse_v3_sample import (
    DEFAULT_AGENT_UUID,
    LONG_METADATA_TEXT,
    LONG_TRACE_METADATA_TEXT,
    MEDIA_TOKEN_SAMPLE,
    PRIMARY_WINDOW_FROM,
    PRIMARY_WINDOW_TO,
    SECONDARY_WINDOW_FROM,
    SECONDARY_WINDOW_TO,
    build_expected_manifest,
    build_langfuse_v3_sample_dataset,
)
from apps.core.telemetry_import.fixtures.langfuse_v3_server import (
    FaultRule,
    LocalLangfuseV3Server,
    ProjectDataset,
)
from apps.core.telemetry_import.id_mapping import (
    TelemetryIdMapper,
    canonicalize_source_origin,
)
from apps.core.telemetry_import.registry import (
    create_source_http_client,
    default_registry,
    get_adapter,
)
from apps.core.trace_query.canonical_sessions import CanonicalSessionWindow
from apps.core.trace_query.semantics.observations import (
    project_native_trace,
    timestamp_ns,
)
from apps.core.trace_query.semantics.sdk_metadata import (
    OTLP_SCOPE_NAME,
    langfuse_metadata_is_json,
)


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(0.0, seconds)


def _make_context(
    server: LocalLangfuseV3Server,
    *,
    public_key: str,
    secret_key: str,
    source_config: dict[str, Any] | None = None,
    window_from: datetime | None = PRIMARY_WINDOW_FROM,
    window_to: datetime | None = PRIMARY_WINDOW_TO,
    build_version: str = "0.8.0-test",
    clock: _FakeClock | None = None,
    rate_limit_rps: float = 100.0,
) -> AdapterContext:
    fake_clock = clock or _FakeClock()
    http_client = create_source_http_client(
        "langfuse",
        allowed_hosts=["http://127.0.0.1"],
    )
    return AdapterContext(
        source_type="langfuse",
        source_host=server.base_url,
        credentials={
            "host": server.base_url,
            "public_key": public_key,
            "secret_key": secret_key,
        },
        source_config=dict(source_config or {}),
        http_client=http_client,
        rate_limit_rps=rate_limit_rps,
        window_from=window_from,
        window_to=window_to,
        build_version=build_version,
        project_id="space-test-uuid",
        clock=fake_clock.clock,
        sleeper=fake_clock.sleep,
        rng=lambda: 0.5,
    )


def _detail_with_collector_stamps(
    normalized_otlp_bytes: bytes,
    *,
    space_uuid: str = "space-test-uuid",
    agent_uuid: str = DEFAULT_AGENT_UUID,
    agent_product: str = "langfuse-agent",
    job_key_id: str = "langfuse-import:job-001",
    stringify_provenance: bool = False,
) -> dict[str, Any]:
    detail = otlp_bytes_to_trace_detail(normalized_otlp_bytes)
    for idx, span in enumerate(detail["spans"]):
        res = span["resource_attributes"]
        res["aivision.space.id"] = space_uuid
        res["aivision.agent.id"] = agent_uuid
        res["ant.agent.product"] = agent_product
        res["aivision.ingest.key_id"] = job_key_id
        span["source_row_revision"] = f"rev-{idx}"
        if stringify_provenance:
            if "aivision.import.mapping_version" in res:
                res["aivision.import.mapping_version"] = str(
                    res["aivision.import.mapping_version"]
                )
            for key in ("aivision.import.end_time_missing", "aivision.import.end_time_clamped"):
                if key in span["attributes"]:
                    span["attributes"][key] = (
                        "true" if span["attributes"][key] else "false"
                    )
    return detail


class LangfuseV3ExtractionAndMappingTests(SimpleTestCase):
    def setUp(self) -> None:
        self.alpha, self.beta = build_langfuse_v3_sample_dataset()
        self.server = LocalLangfuseV3Server([self.alpha, self.beta]).start()
        self.addCleanup(self.server.stop)
        self.adapter = LangfuseImportAdapter()

    def _mapper(
        self,
        *,
        project_id: str | None = None,
        agent_uuid: str = DEFAULT_AGENT_UUID,
    ) -> TelemetryIdMapper:
        return TelemetryIdMapper(
            SourceNamespace(
                source_type="langfuse",
                canonical_source_origin=canonicalize_source_origin(self.server.base_url),
                source_project_id=project_id or self.alpha.project_id,
                target_agent_uuid=agent_uuid,
            )
        )

    def test_registry_and_sdk_metadata_registration(self) -> None:
        self.assertTrue(default_registry.has("langfuse"))
        self.assertIsInstance(get_adapter("langfuse"), LangfuseImportAdapter)
        self.assertEqual(get_adapter("langfuse").allowed_http_methods, frozenset({"GET"}))
        with self.assertRaises(UnsupportedSourceTypeError) as ctx:
            get_adapter("langsmith")
        self.assertEqual(ctx.exception.code, "unsupported_source_type")

        self.assertIs(
            langfuse_metadata_is_json({OTLP_SCOPE_NAME: IMPORT_SCOPE_NAME}), True
        )
        self.assertIsNone(langfuse_metadata_is_json({OTLP_SCOPE_NAME: "unknown-scope"}))

    def test_connection_probe_success_auth_failure_v4_unsupported_and_scores_versions(
        self,
    ) -> None:
        client = create_source_http_client("langfuse", allowed_hosts=["http://127.0.0.1"])
        creds = {
            "host": self.server.base_url,
            "public_key": self.alpha.public_key,
            "secret_key": self.alpha.secret_key,
        }
        info = self.adapter.test_connection(creds, {}, client)
        self.assertEqual(info.api_generation, "legacy")
        self.assertEqual(info.scores_api_generation, "v2")
        self.assertEqual(len(info.projects), 1)
        self.assertEqual(info.projects[0].id, self.alpha.project_id)
        self.assertGreaterEqual(info.rtt_ms, 0.0)

        # Bad credentials -> source_invalid_credentials (never misclassified!)
        with self.assertRaises(SourceConnectionError) as bad_auth:
            self.adapter.test_connection(
                {**creds, "secret_key": "wrong-secret"}, {}, client
            )
        self.assertEqual(bad_auth.exception.code, SOURCE_INVALID_CREDENTIALS)

        # v4-only server (legacy observations disabled) -> source_api_generation_unsupported
        v4_server = LocalLangfuseV3Server(
            [self.alpha], legacy_observations_enabled=False
        ).start()
        self.addCleanup(v4_server.stop)
        with self.assertRaises(SourceConnectionError) as v4_err:
            self.adapter.test_connection(
                {**creds, "host": v4_server.base_url}, {}, client
            )
        self.assertEqual(v4_err.exception.code, SOURCE_API_GENERATION_UNSUPPORTED)

        # 500 on probe -> source_unreachable (NOT misclassified as unsupported!)
        err_server = LocalLangfuseV3Server(
            [self.alpha],
            faults=[FaultRule(path_prefix="/api/public/observations", status_code=500)],
        ).start()
        self.addCleanup(err_server.stop)
        with self.assertRaises(SourceConnectionError) as unreach:
            self.adapter.test_connection(
                {**creds, "host": err_server.base_url}, {}, client
            )
        self.assertEqual(unreach.exception.code, SOURCE_UNREACHABLE)

        # Scores v1 fallback when v2 scores endpoint returns 404
        v1_scores_srv = LocalLangfuseV3Server(
            [self.alpha], scores_v2_enabled=False, scores_v1_enabled=True
        ).start()
        self.addCleanup(v1_scores_srv.stop)
        v1_info = self.adapter.test_connection(
            {**creds, "host": v1_scores_srv.base_url}, {}, client
        )
        self.assertEqual(v1_info.scores_api_generation, "v1")

        # Scores unavailable -> "none"
        no_scores_srv = LocalLangfuseV3Server(
            [self.alpha], scores_v2_enabled=False, scores_v1_enabled=False
        ).start()
        self.addCleanup(no_scores_srv.stop)
        none_info = self.adapter.test_connection(
            {**creds, "host": no_scores_srv.base_url}, {}, client
        )
        self.assertEqual(none_info.scores_api_generation, "none")

    def test_estimate_window_stratified_slices_and_media_detection(self) -> None:
        ctx = _make_context(
            self.server,
            public_key=self.alpha.public_key,
            secret_key=self.alpha.secret_key,
            rate_limit_rps=5.0,
        )
        estimate = self.adapter.estimate_window(
            ctx, PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO
        )
        self.assertEqual(estimate.sample_slices, 5)
        self.assertGreaterEqual(estimate.estimated_traces, 8)
        self.assertTrue(estimate.media_references_detected)
        self.assertGreater(estimate.estimated_raw_bytes, 0)
        self.assertGreater(estimate.estimated_duration_seconds, 0.0)
        self.assertTrue(estimate.notices)

    def test_paginated_discovery_half_open_boundary_and_dedup(self) -> None:
        # Add a trace at the exact exclusive upper bound PRIMARY_WINDOW_TO: must be excluded!
        boundary_trace = {
            "id": "trace-at-exact-upper-bound",
            "timestamp": PRIMARY_WINDOW_TO.isoformat().replace("+00:00", "Z"),
            "name": "exact-to-bound",
        }
        ds = ProjectDataset(
            project_id=self.alpha.project_id,
            project_name=self.alpha.project_name,
            public_key=self.alpha.public_key,
            secret_key=self.alpha.secret_key,
            traces=[*self.alpha.traces, boundary_trace],
            observations=list(self.alpha.observations),
            scores=list(self.alpha.scores),
        )
        srv = LocalLangfuseV3Server([ds]).start()
        self.addCleanup(srv.stop)

        ctx = _make_context(
            srv,
            public_key=ds.public_key,
            secret_key=ds.secret_key,
            source_config={"initial_page_limit": 2},
        )
        discovered: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            page = self.adapter.discover_stage(
                ctx, PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO, cursor=cursor
            )
            discovered.extend(page.source_trace_ids)
            pages += 1
            cursor = page.next_cursor
            if cursor is None:
                break

        self.assertGreaterEqual(pages, 4)
        self.assertEqual(len(discovered), len(set(discovered)))
        self.assertNotIn("trace-at-exact-upper-bound", discovered)
        self.assertNotIn("trace-high-turn-2", discovered)
        self.assertEqual(
            set(discovered),
            {
                "trace-high-turn-1",
                "trace-missing-usage",
                "trace-boundary-crossing",
                "trace-missing-parent",
                "trace-zero-observations",
                "trace-degraded-timing",
                "trace-billing-and-media",
                "trace-iso-alpha",
            },
        )

    def test_end_to_end_extraction_mapping_fidelity_and_byte_identical_replay(
        self,
    ) -> None:
        ctx = _make_context(
            self.server,
            public_key=self.alpha.public_key,
            secret_key=self.alpha.secret_key,
            build_version="0.8.0-frozen",
        )
        mapper = self._mapper()
        window = (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO)

        # 1. Multi-turn high-token turn 1: children-first order, root error + failing tool, NO invented error.type
        turn1 = self.adapter.fetch_and_build_trace(
            ctx, "trace-high-turn-1", window, mapper
        )
        self.assertEqual(turn1.completeness, "complete")
        self.assertEqual(turn1.source_observation_count, 3)
        assert turn1.expectation is not None
        assert turn1.normalized_otlp_bytes is not None
        self.assertEqual(turn1.expectation.known_usage.total, 6200)
        self.assertEqual(turn1.expectation.known_usage.input, 5000)
        self.assertEqual(turn1.expectation.known_usage.output, 1200)
        self.assertEqual(turn1.expectation.usage_coverage.billable_calls, 1)
        self.assertEqual(turn1.expectation.usage_coverage.known_calls, 1)

        # Byte-identical replay with frozen build version
        turn1_replay = self.adapter.fetch_and_build_trace(
            ctx, "trace-high-turn-1", window, mapper
        )
        self.assertEqual(
            turn1.to_export_request_bytes(), turn1_replay.to_export_request_bytes()
        )
        self.assertEqual(turn1.normalized_otlp_bytes, turn1_replay.normalized_otlp_bytes)
        self.assertEqual(turn1.expectation.to_dict(), turn1_replay.expectation.to_dict())

        # Verify parent links survived children-first ordering & error.type NOT invented
        turn1_detail = _detail_with_collector_stamps(turn1.normalized_otlp_bytes)
        projected_t1 = project_native_trace(turn1_detail, project_id="space-test-uuid", prices=[])
        obs_by_src = {
            obs["attributes"]["langfuse.observation.id"]: obs
            for obs in projected_t1["observations"]
        }
        root_id = obs_by_src["obs-high-1-root"]["id"]
        self.assertEqual(obs_by_src["obs-high-1-tool"]["parentObservationId"], root_id)
        self.assertEqual(obs_by_src["obs-high-1-gen"]["parentObservationId"], root_id)
        self.assertEqual(obs_by_src["obs-high-1-root"]["otelStatus"]["code"], 2)
        self.assertEqual(obs_by_src["obs-high-1-tool"]["otelStatus"]["code"], 2)
        for obs in projected_t1["observations"]:
            self.assertNotIn("error.type", obs["attributes"])
            self.assertNotIn("langfuse.internal.as_root", obs["attributes"])
            self.assertNotIn("service.name", obs["resourceAttributes"])

        # 2. Missing-usage trace: usageDetails absent -> stays None
        missing_usage = self.adapter.fetch_and_build_trace(
            ctx, "trace-missing-usage", window, mapper
        )
        assert missing_usage.expectation is not None
        self.assertIsNone(missing_usage.expectation.known_usage.input)
        self.assertIsNone(missing_usage.expectation.known_usage.output)
        self.assertIsNone(missing_usage.expectation.known_usage.total)
        self.assertEqual(missing_usage.expectation.usage_coverage.billable_calls, 1)
        self.assertEqual(missing_usage.expectation.usage_coverage.known_calls, 0)
        self.assertEqual(
            missing_usage.expectation.usage_coverage.unknown_reason, "usage_missing"
        )

        # 3. Boundary-crossing trace: child observation AFTER PRIMARY_WINDOW_TO fetched intact
        boundary = self.adapter.fetch_and_build_trace(
            ctx, "trace-boundary-crossing", window, mapper
        )
        self.assertEqual(boundary.completeness, "complete")
        self.assertEqual(boundary.source_observation_count, 2)
        assert boundary.expectation is not None
        self.assertGreater(
            boundary.expectation.expected_end_ns,
            timestamp_ns(PRIMARY_WINDOW_TO.isoformat()),
        )
        self.assertEqual(boundary.expectation.known_usage.total, 400)

        # 4. Missing-parent trace: dangling parentObservationId mapped deterministically
        orphan = self.adapter.fetch_and_build_trace(
            ctx, "trace-missing-parent", window, mapper
        )
        self.assertEqual(orphan.completeness, "missing_parent")
        assert orphan.normalized_otlp_bytes is not None
        orphan_detail = _detail_with_collector_stamps(orphan.normalized_otlp_bytes)
        expected_missing_parent = mapper.map_span_id(
            "trace-missing-parent", "obs-nonexistent-parent-999"
        )
        self.assertEqual(
            orphan_detail["spans"][0]["parent_span_id"], expected_missing_parent
        )

        # 5. Zero-observation trace: no synthetic root span!
        empty = self.adapter.fetch_and_build_trace(
            ctx, "trace-zero-observations", window, mapper
        )
        self.assertEqual(empty.completeness, "trace_without_observations")
        self.assertEqual(empty.source_observation_count, 0)
        self.assertEqual(empty.resource_spans, ())
        self.assertIsNone(empty.expectation)
        self.assertIsNone(empty.normalized_otlp_bytes)

        # 6. Degraded timing: missing endTime + endTime < startTime clamped
        degraded = self.adapter.fetch_and_build_trace(
            ctx, "trace-degraded-timing", window, mapper
        )
        self.assertEqual(degraded.completeness, "complete")
        self.assertEqual(degraded.anomalies.get("end_time_missing"), 1)
        self.assertEqual(degraded.anomalies.get("end_time_before_start"), 1)
        assert degraded.normalized_otlp_bytes is not None
        deg_detail = _detail_with_collector_stamps(degraded.normalized_otlp_bytes)
        spans_by_src = {
            s["attributes"]["langfuse.observation.id"]: s for s in deg_detail["spans"]
        }
        s_missing = spans_by_src["obs-missing-end"]
        self.assertEqual(s_missing["end_time_unix_nano"], s_missing["start_time_unix_nano"])
        self.assertIs(s_missing["attributes"]["aivision.import.end_time_missing"], True)

        s_inv = spans_by_src["obs-inverted-end"]
        self.assertEqual(s_inv["end_time_unix_nano"], s_inv["start_time_unix_nano"])
        self.assertIs(s_inv["attributes"]["aivision.import.end_time_clamped"], True)

        # 7. Billing metadata promotion + read-side JSON decoding + >200 char + media token + trace I/O placement
        billing = self.adapter.fetch_and_build_trace(
            ctx, "trace-billing-and-media", window, mapper
        )
        self.assertEqual(billing.completeness, "complete")
        self.assertEqual(billing.anomalies.get("trace_io_placement:single_parentless"), 1)
        self.assertEqual(billing.anomalies.get("unresolved_media"), 2)
        assert billing.normalized_otlp_bytes is not None

        billing_detail = _detail_with_collector_stamps(billing.normalized_otlp_bytes)
        billing_proj = project_native_trace(
            billing_detail, project_id="space-test-uuid", prices=[]
        )
        billing_obs = {
            obs["attributes"]["langfuse.observation.id"]: obs
            for obs in billing_proj["observations"]
        }
        gen = billing_obs["obs-billing-gen"]
        # Write-side _normalize_billing_metadata promoted both attributes!
        self.assertEqual(gen["attributes"].get("aivision.billing.mode"), "subscription")
        self.assertEqual(gen["attributes"].get("gen_ai.provider.name"), "anthropic")
        # Read-side JSON metadata decoding recovered exact Python types & >200-char value!
        self.assertEqual(gen["metadata"]["aivisionBillingMode"], "subscription")
        self.assertEqual(gen["metadata"]["longNotes"], LONG_METADATA_TEXT)
        self.assertEqual(gen["metadata"]["nested"], {"flags": [True, False, 42], "ratio": 0.75})
        # Media reference kept intact
        self.assertIn(MEDIA_TOKEN_SAMPLE, json.dumps(gen["input"]))
        self.assertIn(MEDIA_TOKEN_SAMPLE, str(billing_proj["input"]))
        # Trace-level metadata decoded on root
        self.assertEqual(billing_proj["metadata"]["traceNote"], "legacy-v3-trace-meta")
        self.assertEqual(billing_proj["metadata"]["longTraceField"], LONG_TRACE_METADATA_TEXT)

    def test_trace_io_placement_rules_earliest_parentless_and_earliest_observation(
        self,
    ) -> None:
        multi_root_ds = ProjectDataset(
            project_id="proj-roots",
            project_name="Roots",
            public_key="pk-r",
            secret_key="sk-r",
            traces=[
                {
                    "id": "trace-two-roots",
                    "timestamp": "2026-11-10T01:00:00Z",
                    "input": "trace-level-two-roots",
                },
                {
                    "id": "trace-all-parented",
                    "timestamp": "2026-11-10T02:00:00Z",
                    "input": "trace-level-cycle",
                },
            ],
            observations=[
                {
                    "id": "r-late",
                    "traceId": "trace-two-roots",
                    "parentObservationId": None,
                    "type": "SPAN",
                    "name": "late",
                    "startTime": "2026-11-10T01:00:05Z",
                    "endTime": "2026-11-10T01:00:06Z",
                },
                {
                    "id": "r-early",
                    "traceId": "trace-two-roots",
                    "parentObservationId": None,
                    "type": "SPAN",
                    "name": "early",
                    "startTime": "2026-11-10T01:00:01Z",
                    "endTime": "2026-11-10T01:00:02Z",
                },
                {
                    "id": "c-2",
                    "traceId": "trace-all-parented",
                    "parentObservationId": "c-1",
                    "type": "SPAN",
                    "name": "c2",
                    "startTime": "2026-11-10T02:00:05Z",
                    "endTime": "2026-11-10T02:00:06Z",
                },
                {
                    "id": "c-1",
                    "traceId": "trace-all-parented",
                    "parentObservationId": "c-2",
                    "type": "SPAN",
                    "name": "c1",
                    "startTime": "2026-11-10T02:00:01Z",
                    "endTime": "2026-11-10T02:00:02Z",
                },
            ],
        )
        srv = LocalLangfuseV3Server([multi_root_ds]).start()
        self.addCleanup(srv.stop)
        ctx = _make_context(srv, public_key="pk-r", secret_key="sk-r")
        mapper = TelemetryIdMapper(
            SourceNamespace(
                source_type="langfuse",
                canonical_source_origin=canonicalize_source_origin(srv.base_url),
                source_project_id="proj-roots",
                target_agent_uuid=DEFAULT_AGENT_UUID,
            )
        )

        two_roots = self.adapter.fetch_and_build_trace(
            ctx, "trace-two-roots", (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO), mapper
        )
        self.assertEqual(two_roots.anomalies.get("trace_io_placement:earliest_parentless"), 1)
        assert two_roots.normalized_otlp_bytes is not None
        detail_two = otlp_bytes_to_trace_detail(two_roots.normalized_otlp_bytes)
        by_src = {s["attributes"]["langfuse.observation.id"]: s for s in detail_two["spans"]}
        self.assertEqual(by_src["r-early"]["attributes"]["langfuse.trace.input"], "trace-level-two-roots")
        self.assertNotIn("langfuse.trace.input", by_src["r-late"]["attributes"])

        cycle = self.adapter.fetch_and_build_trace(
            ctx, "trace-all-parented", (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO), mapper
        )
        self.assertEqual(cycle.anomalies.get("trace_io_placement:earliest_observation"), 1)
        assert cycle.normalized_otlp_bytes is not None
        detail_cycle = otlp_bytes_to_trace_detail(cycle.normalized_otlp_bytes)
        by_src_c = {s["attributes"]["langfuse.observation.id"]: s for s in detail_cycle["spans"]}
        self.assertEqual(by_src_c["c-1"]["attributes"]["langfuse.trace.input"], "trace-level-cycle")
        self.assertNotIn("langfuse.trace.input", by_src_c["c-2"]["attributes"])

    def test_two_project_session_isolation_live_separation_and_multi_window_continuity(
        self,
    ) -> None:
        ctx_alpha = _make_context(
            self.server,
            public_key=self.alpha.public_key,
            secret_key=self.alpha.secret_key,
        )
        ctx_beta = _make_context(
            self.server,
            public_key=self.beta.public_key,
            secret_key=self.beta.secret_key,
        )
        mapper_alpha = self._mapper(project_id=self.alpha.project_id)
        mapper_beta = self._mapper(project_id=self.beta.project_id)

        built_alpha_iso = self.adapter.fetch_and_build_trace(
            ctx_alpha, "trace-iso-alpha", (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO), mapper_alpha
        )
        built_beta_iso = self.adapter.fetch_and_build_trace(
            ctx_beta, "trace-iso-beta", (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO), mapper_beta
        )
        assert built_alpha_iso.normalized_otlp_bytes and built_beta_iso.normalized_otlp_bytes

        # Live SDK trace with raw `session-1` stays separate from both imported projects
        live_detail = {
            "traceId": "aa" * 16,
            "spans": [
                {
                    "trace_id": "aa" * 16,
                    "span_id": "bb" * 8,
                    "parent_span_id": None,
                    "name": "live-llm",
                    "status_code": 1,
                    "status": {"code": 1, "message": ""},
                    "start_time_unix_nano": timestamp_ns("2026-11-10T15:00:00Z"),
                    "end_time_unix_nano": timestamp_ns("2026-11-10T15:00:02Z"),
                    "attributes": {
                        "langfuse.observation.type": "generation",
                        "gen_ai.conversation.id": "session-1",
                        "gen_ai.request.model": "gpt-4o",
                        "gen_ai.usage.input_tokens": 5000,
                        "gen_ai.usage.output_tokens": 2000,
                        "gen_ai.usage.total_tokens": 7000,
                    },
                    "resource_attributes": {
                        "aivision.space.id": "space-test-uuid",
                        "aivision.agent.id": DEFAULT_AGENT_UUID,
                        "ant.agent.product": "langfuse-agent",
                    },
                }
            ],
        }

        details = [
            _detail_with_collector_stamps(built_alpha_iso.normalized_otlp_bytes),
            _detail_with_collector_stamps(built_beta_iso.normalized_otlp_bytes),
            live_detail,
        ]
        window = CanonicalSessionWindow.from_details(
            details, project_id="space-test-uuid", prices=[]
        )
        all_sessions = window.list({"session_semantics": "canonical-trace-v1"})
        # Three distinct Sessions: Project A imported, Project B imported, and Live raw `session-1`
        self.assertEqual(len(all_sessions["data"]), 3)
        session_ids = {row["session_id"] for row in all_sessions["data"]}
        self.assertIn("session-1", session_ids)
        self.assertIn(built_alpha_iso.mapped_session_id, session_ids)
        self.assertIn(built_beta_iso.mapped_session_id, session_ids)

        # Critical RFC check: Project A (error, 4k) + Project B (ok, 7k) must NOT merge into 11k error session!
        filtered = window.list(
            {
                "session_semantics": "canonical-trace-v1",
                "session_status": "error",
                "min_total_tokens": 10000,
            }
        )
        self.assertEqual(filtered["data"], [])

        # Multi-window high-token session (`sess-high-token-01`: 6,200 + 5,300 = 11,500 tokens, root error)
        turn1 = self.adapter.fetch_and_build_trace(
            ctx_alpha, "trace-high-turn-1", (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO), mapper_alpha
        )
        turn2 = self.adapter.fetch_and_build_trace(
            ctx_alpha, "trace-high-turn-2", (SECONDARY_WINDOW_FROM, SECONDARY_WINDOW_TO), mapper_alpha
        )
        assert turn1.normalized_otlp_bytes and turn2.normalized_otlp_bytes
        self.assertEqual(turn1.mapped_session_id, turn2.mapped_session_id)

        high_window = CanonicalSessionWindow.from_details(
            [
                _detail_with_collector_stamps(turn1.normalized_otlp_bytes),
                _detail_with_collector_stamps(turn2.normalized_otlp_bytes),
            ],
            project_id="space-test-uuid",
            prices=[],
        )
        high_match = high_window.list(
            {
                "session_semantics": "canonical-trace-v1",
                "session_status": "error",
                "min_total_tokens": 10000,
            }
        )
        self.assertEqual(len(high_match["data"]), 1)
        self.assertEqual(high_match["data"][0]["total_tokens"], 11500)
        self.assertEqual(high_match["data"][0]["trace_count"], 2)

    def test_backoff_on_429_503_adaptive_413_halving_and_failed_page_never_complete(
        self,
    ) -> None:
        # 1. 429 with Retry-After + 503 without Retry-After + 413 when limit >= 3
        many_obs = [
            {
                "id": f"obs-paged-{i}",
                "traceId": "trace-paged",
                "parentObservationId": None if i == 0 else "obs-paged-0",
                "type": "SPAN",
                "name": f"step-{i}",
                "startTime": f"2026-11-10T05:00:0{i}.000Z",
                "endTime": f"2026-11-10T05:00:0{i}.500Z",
            }
            for i in range(6)
        ]
        ds = ProjectDataset(
            project_id="proj-faults",
            project_name="Faults",
            public_key="pk-f",
            secret_key="sk-f",
            traces=[{"id": "trace-paged", "timestamp": "2026-11-10T05:00:00Z", "name": "paged"}],
            observations=many_obs,
        )
        faults = [
            FaultRule(
                path_prefix="/api/public/observations",
                status_code=429,
                headers={"Retry-After": "2"},
                remaining=1,
            ),
            FaultRule(
                path_prefix="/api/public/observations",
                status_code=503,
                remaining=1,
            ),
            FaultRule(
                path_prefix="/api/public/observations",
                status_code=413,
                min_limit=3,
            ),
        ]
        srv = LocalLangfuseV3Server([ds], faults=faults).start()
        self.addCleanup(srv.stop)

        fake_clock = _FakeClock()
        ctx = _make_context(
            srv,
            public_key="pk-f",
            secret_key="sk-f",
            source_config={"initial_page_limit": 8},
            clock=fake_clock,
        )
        mapper = TelemetryIdMapper(
            SourceNamespace(
                source_type="langfuse",
                canonical_source_origin=canonicalize_source_origin(srv.base_url),
                source_project_id="proj-faults",
                target_agent_uuid=DEFAULT_AGENT_UUID,
            )
        )
        built = self.adapter.fetch_and_build_trace(
            ctx, "trace-paged", (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO), mapper
        )
        self.assertEqual(built.completeness, "complete")
        self.assertEqual(built.source_observation_count, 6)
        # Retry-After=2 honored, plus exponential backoff for 503
        self.assertIn(2.0, fake_clock.sleeps)
        self.assertGreaterEqual(len(fake_clock.sleeps), 2)

        # 2. Persistent 500 on page 2 of observations MUST raise SourceFetchError, NEVER return complete!
        fail_p2_srv = LocalLangfuseV3Server(
            [ds],
            faults=[
                FaultRule(
                    path_prefix="/api/public/observations",
                    status_code=500,
                    only_page=2,
                )
            ],
        ).start()
        self.addCleanup(fail_p2_srv.stop)
        ctx_fail = _make_context(
            fail_p2_srv,
            public_key="pk-f",
            secret_key="sk-f",
            source_config={"initial_page_limit": 2, "max_retries": 1},
        )
        with self.assertRaises(SourceFetchError) as err:
            self.adapter.fetch_and_build_trace(
                ctx_fail, "trace-paged", (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO), mapper
            )
        self.assertEqual(err.exception.code, "source_failed")

    def test_scores_audit_left_behind_v2_v1_fallback_and_unavailable(self) -> None:
        imported_traces = {"trace-high-turn-1", "trace-billing-and-media"}
        lookup_batches: list[list[str]] = []

        def lookup(trace_ids):
            batch = list(trace_ids)
            lookup_batches.append(batch)
            return {tid for tid in batch if tid in imported_traces}

        # 1. Scores v2
        ctx_v2 = _make_context(
            self.server,
            public_key=self.alpha.public_key,
            secret_key=self.alpha.secret_key,
            source_config={"scores_api_generation": "v2"},
        )
        audit_v2 = self.adapter.audit_left_behind(ctx_v2, lookup)
        self.assertEqual(audit_v2, {"scores_left_behind": 2, "window_bounded": True})
        self.assertEqual(len(lookup_batches), 1)

        # 2. Scores v1 fallback when v2 endpoint returns 404
        v1_srv = LocalLangfuseV3Server(
            [self.alpha], scores_v2_enabled=False, scores_v1_enabled=True
        ).start()
        self.addCleanup(v1_srv.stop)
        ctx_v1 = _make_context(
            v1_srv,
            public_key=self.alpha.public_key,
            secret_key=self.alpha.secret_key,
            source_config={"scores_api_generation": "v2"},
        )
        audit_v1 = self.adapter.audit_left_behind(ctx_v1, lookup)
        self.assertEqual(audit_v1, {"scores_left_behind": 2, "window_bounded": True})

        # 3. Scores unavailable -> None (never fabricate 0!)
        err_srv = LocalLangfuseV3Server(
            [self.alpha],
            faults=[FaultRule(path_prefix="/api/public/v2/scores", status_code=500)],
        ).start()
        self.addCleanup(err_srv.stop)
        ctx_err = _make_context(
            err_srv,
            public_key=self.alpha.public_key,
            secret_key=self.alpha.secret_key,
            source_config={"scores_api_generation": "v2", "max_retries": 0},
        )
        audit_err = self.adapter.audit_left_behind(ctx_err, lookup)
        self.assertEqual(
            audit_err,
            {
                "scores_left_behind": None,
                "window_bounded": True,
                "reason": "scores_count_unavailable",
            },
        )

    def test_verification_expectation_roundtrip_parity_and_budget_limits(self) -> None:
        ctx = _make_context(
            self.server,
            public_key=self.alpha.public_key,
            secret_key=self.alpha.secret_key,
        )
        mapper = self._mapper()
        built = self.adapter.fetch_and_build_trace(
            ctx, "trace-degraded-timing", (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO), mapper
        )
        assert built.expectation is not None and built.normalized_otlp_bytes is not None

        # Write-side expectation matches readback-side expectation even with collector
        # resource stamps, source_row_revision, and stringified provenance attributes!
        readback_detail = _detail_with_collector_stamps(
            built.normalized_otlp_bytes,
            stringify_provenance=True,
        )
        readback_exp = build_verification_expectation_from_detail(
            readback_detail, project_id="space-test-uuid"
        )
        self.assertEqual(built.expectation.to_dict(), readback_exp.to_dict())
        self.assertEqual(built.expectation.payload_digest, readback_exp.payload_digest)

        # Serialization round-trip preserves None vs 0 and NEVER stores raw prompts/outputs
        billing = self.adapter.fetch_and_build_trace(
            ctx, "trace-billing-and-media", (PRIMARY_WINDOW_FROM, PRIMARY_WINDOW_TO), mapper
        )
        assert billing.expectation is not None
        serialized = json.dumps(billing.expectation.to_dict())
        self.assertNotIn("Inspect screenshot", serialized)
        self.assertNotIn(MEDIA_TOKEN_SAMPLE, serialized)
        self.assertNotIn(LONG_METADATA_TEXT, serialized)
        restored = VerificationExpectation.from_dict(json.loads(serialized))
        self.assertEqual(restored.to_dict(), billing.expectation.to_dict())

        # Explicit zero vs None preservation
        zero_usage = KnownUsage(input=0, output=0, total=0, cacheReadInput=None)
        restored_usage = KnownUsage.from_dict(zero_usage.to_dict())
        self.assertEqual(restored_usage.input, 0)
        self.assertIsNone(restored_usage.cacheReadInput)

        # Budget enforcement: max_spans and max_bytes raise verification_limit_exceeded
        with self.assertRaises(VerificationLimitExceededError) as span_lim:
            build_verification_expectation_from_otlp(
                built.normalized_otlp_bytes, project_id="space-test-uuid", max_spans=1
            )
        self.assertEqual(span_lim.exception.code, "verification_limit_exceeded")

        with self.assertRaises(VerificationLimitExceededError) as byte_lim:
            build_verification_expectation_from_otlp(
                built.normalized_otlp_bytes, project_id="space-test-uuid", max_bytes=64
            )
        self.assertEqual(byte_lim.exception.code, "verification_limit_exceeded")

        # Corrupted expectation with missing span digest rejected by from_dict
        corrupted = built.expectation.to_dict()
        corrupted["span_digests"] = {}
        with self.assertRaises(ValueError):
            VerificationExpectation.from_dict(corrupted)

        # Mutating billingMode on readback changes the span digest (proving coverage)
        assert billing.normalized_otlp_bytes is not None
        tampered_billing = _detail_with_collector_stamps(billing.normalized_otlp_bytes)
        for sp in tampered_billing["spans"]:
            if sp["attributes"].get("aivision.billing.mode") == "subscription":
                sp["attributes"]["aivision.billing.mode"] = "pay_as_you_go"
        tampered_exp = build_verification_expectation_from_detail(
            tampered_billing, project_id="space-test-uuid"
        )
        self.assertNotEqual(
            tampered_exp.payload_digest, billing.expectation.payload_digest
        )

    def test_sample_manifest_is_deterministic_and_complete(self) -> None:
        manifest_a = build_expected_manifest()
        manifest_b = build_expected_manifest()
        self.assertEqual(manifest_a, manifest_b)
        self.assertEqual(manifest_a["id_scheme"], 1)
        by_trace = {row["source_trace_id"]: row for row in manifest_a["traces"]}
        self.assertIsNone(by_trace["trace-missing-usage"]["known_total_tokens"])
        self.assertEqual(by_trace["trace-high-turn-1"]["known_total_tokens"], 6200)
        self.assertEqual(by_trace["trace-zero-observations"]["observation_count"], 0)
        by_session = {row["source_session_id"]: row for row in manifest_a["sessions"]}
        self.assertEqual(by_session["sess-high-token-01"]["known_total_tokens"], 11500)


class LangfuseCredentialResolutionDbTests(TestCase):
    def setUp(self) -> None:
        self.adapter = LangfuseImportAdapter()
        self.user = User.objects.create(
            email="import-admin@example.com",
            normalized_email="import-admin@example.com",
            name="Import Admin",
            status=1,
        )
        self.space = Space.objects.create(
            name="Import Space",
            type=2,
            scope=1,
            creator=self.user,
            status=1,
        )
        self.binding = ObservationSubjectBinding.objects.create(
            space=self.space,
            user=self.user,
            subject_id="subj-import-1",
            status=1,
        )
        self.agent_type = AgentTypeConfig.objects.create(
            agent_name="external-langfuse-agent",
            agent_product="external-langfuse-agent",
            setup_mode="LANGFUSE",
            category="CUSTOM",
            status=1,
        )
        self.agent = Agent.objects.create(
            space=self.space,
            agent_type=self.agent_type,
            agent_product="external-langfuse-agent",
            observation_subject_binding=self.binding,
            name="External Langfuse Agent",
            status=1,
        )
        self.datasource = DataSource.objects.create(
            agent_type=self.agent_type,
            datasource_type="traces",
            source_system="langfuse",
            enabled=1,
            is_default=1,
            config={
                "langfuse_host": "https://langfuse.corp.internal/",
                "langfuse_public_key": "pk-lf-ds-123",
                "langfuse_secret_key": "sk-lf-ds-secret",
            },
        )

    def test_resolve_credentials_manual_and_space_datasource(self) -> None:
        manual = self.adapter.resolve_credentials(
            self.space,
            {
                "host": "https://manual.langfuse.test/",
                "public_key": "pk-manual",
                "secret_key": "sk-manual",
            },
        )
        self.assertEqual(
            manual,
            {
                "host": "https://manual.langfuse.test",
                "public_key": "pk-manual",
                "secret_key": "sk-manual",
            },
        )

        # Reuse Space DataSource without mutating it
        reused = self.adapter.resolve_credentials(
            self.space, {"use_space_datasource": True}
        )
        self.assertEqual(
            reused,
            {
                "host": "https://langfuse.corp.internal",
                "public_key": "pk-lf-ds-123",
                "secret_key": "sk-lf-ds-secret",
            },
        )
        self.datasource.refresh_from_db()
        self.assertEqual(
            self.datasource.config["langfuse_secret_key"], "sk-lf-ds-secret"
        )

        # Disabled datasource fails cleanly without leaking secrets
        self.datasource.enabled = 0
        self.datasource.save(update_fields=["enabled"])
        with self.assertRaises(SourceConnectionError) as ctx:
            self.adapter.resolve_credentials(self.space, {"use_space_datasource": True})
        self.assertEqual(ctx.exception.code, SOURCE_CREDENTIALS_INVALID)
        self.assertNotIn("sk-lf-ds-secret", ctx.exception.message)
