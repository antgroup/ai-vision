import json
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.trace.v1.trace_pb2 import Status
from rest_framework.test import APIClient

from apps.core.models import Agent, AgentTypeConfig, DataSource, Space, SpaceKey
from apps.core.services.ingest_token import verify_ingest_token
from apps.core.services.onboarding_demo import (
    OnboardingDemoError,
    demo_readback_window,
    load_demo_sample,
    rebase_demo_sample,
)
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)
from apps.core.trace_query.native_query import NativeTraceWindow
from apps.core.trace_query.semantics.skill_recognition import project_preview_skill
from apps.core.trace_query.types import TraceQueryServiceError
from apps.core.views.langfuse_ingest import normalize_langfuse_otlp_payload

_HOUR_NS = 60 * 60 * 1_000_000_000
_ANCHOR = {"anchor_ns": "1800000000000000000"}


def readback_targets(receipt):
    """Every trace the server confirms in storage before reusing a batch."""
    targets = {
        receipt["trace_id"]: receipt["span_count"],
        receipt["comparison_trace_id"]: receipt["comparison_span_count"],
        receipt["cost_comparison"]["previous_trace_id"]: receipt["cost_comparison"][
            "previous_span_count"
        ],
    }
    for scenario in receipt["scenarios"].values():
        targets[scenario["trace_id"]] = scenario["span_count"]
    for turn in receipt["scenarios"]["session"]["turns"]:
        targets[turn["trace_id"]] = turn["span_count"]
    return targets


def sample_spans(request):
    return [
        span
        for resource in request.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]


def values(span):
    result = {}
    for item in span.attributes:
        kind = item.value.WhichOneof("value")
        result[item.key] = getattr(item.value, kind) if kind else None
    return result


def rebased_sample(anchor=_ANCHOR, agent="sample-agent"):
    sample, digest = load_demo_sample()
    receipt, readback = rebase_demo_sample(
        sample, agent, {"sample_digest": digest, **anchor}
    )
    return sample, receipt, readback


def _decode(value):
    kind = value.WhichOneof("value")
    if kind == "array_value":
        return [_decode(item) for item in value.array_value.values]
    if kind == "kvlist_value":
        return {item.key: _decode(item.value) for item in value.kvlist_value.values}
    return getattr(value, kind) if kind else None


def native_details(request, agent_uuid):
    """Complete Trace details, as stored after the collector accepts a batch."""
    normalized = ExportTraceServiceRequest.FromString(
        normalize_langfuse_otlp_payload(
            request.SerializeToString(), None, agent_product="langfuse"
        )
    )
    traces = defaultdict(list)
    for resource in normalized.resource_spans:
        resource_attributes = {
            item.key: _decode(item.value) for item in resource.resource.attributes
        }
        resource_attributes.update(
            {"aivision.space.id": "space", "aivision.agent.id": agent_uuid}
        )
        for scope in resource.scope_spans:
            for span in scope.spans:
                trace_id = span.trace_id.hex()
                traces[trace_id].append(
                    {
                        "trace_id": trace_id,
                        "span_id": span.span_id.hex(),
                        "parent_span_id": span.parent_span_id.hex(),
                        "name": span.name,
                        "start_time_unix_nano": span.start_time_unix_nano,
                        "end_time_unix_nano": span.end_time_unix_nano,
                        "status": {"code": span.status.code, "message": span.status.message},
                        "attributes": {
                            item.key: _decode(item.value) for item in span.attributes
                        },
                        "resource_attributes": dict(resource_attributes),
                    }
                )
    return [
        {
            "traceId": trace_id,
            "spans": spans,
            "meta": {"complete": True, "expectedSpanCount": len(spans)},
        }
        for trace_id, spans in traces.items()
    ]


class DemoConsentTests(SimpleTestCase):
    def test_missing_consent_never_reaches_provisioning(self):
        client = APIClient()
        client.force_authenticate(user=Mock(is_authenticated=True))
        for body in (
            {},
            {"consent": False},
            {"consent": 1},
            {"consent": True, "trace": "external"},
        ):
            with self.subTest(body=body):
                response = client.post(
                    "/api/v1/spaces/test-space/onboarding/demo", body, format="json"
                )
                self.assertEqual(response.status_code, 400)

    def test_invalid_language_never_reaches_provisioning(self):
        client = APIClient()
        client.force_authenticate(user=Mock(is_authenticated=True))
        for language in ("fr-FR", "", None, [], {}):
            with self.subTest(language=language):
                response = client.post(
                    "/api/v1/spaces/test-space/onboarding/demo",
                    {"consent": True, "language": language},
                    format="json",
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data["message"], "DEMO_LANGUAGE_UNSUPPORTED")


class DemoSampleTests(SimpleTestCase):
    def test_memory_read_resolves_to_its_own_rebased_trace_and_is_checked(self):
        sample, digest = load_demo_sample()
        scoped_spans = [
            (scope.scope.name, span)
            for resource in sample.resource_spans
            for scope in resource.scope_spans
            for span in scope.spans
        ]

        def attributes(span):
            return {attr.key: attr.value.string_value for attr in span.attributes}

        receipt, readback = rebase_demo_sample(
            sample,
            "sample-agent",
            {"sample_digest": digest, "anchor_ns": "1800000000000000000"},
        )

        memory = receipt["scenarios"]["memory"]
        memory_spans = {
            span.span_id.hex(): (scope_name, span)
            for scope_name, span in scoped_spans
            if span.trace_id.hex() == memory["trace_id"]
        }
        scope_name, read = memory_spans[memory["span_id"]]
        self.assertEqual(scope_name, "powercontext.client")
        self.assertEqual(len(memory_spans), memory["span_count"])
        self.assertEqual(readback[memory["trace_id"]], len(memory_spans))
        self.assertNotEqual(
            receipt["scenarios"]["session"]["trace_id"], memory["trace_id"]
        )
        read_attrs = attributes(read)
        self.assertEqual(read_attrs["aivision.demo.scenario"], "memory")
        self.assertEqual(read_attrs["powercontext.operation.name"], "prepare_context")
        self.assertEqual(read_attrs["powercontext.operation.outcome"], "success")
        self.assertEqual(read.status.code, Status.STATUS_CODE_OK)
        self.assertNotEqual(
            receipt["scenarios"]["session"]["session_id"], read_attrs["session.id"]
        )
        memory_key = read_attrs["aivision.demo.memory.key"]
        self.assertTrue(memory_key)
        writes = [
            span
            for scope_name, span in scoped_spans
            if scope_name == "powercontext.client"
            and (attrs := attributes(span)).get("aivision.demo.memory.key") == memory_key
            and attrs.get("powercontext.operation.name") == "capture_content_source"
        ]
        self.assertEqual(len(writes), 1)
        write = writes[0]
        write_attrs = attributes(write)
        self.assertEqual(write.status.code, Status.STATUS_CODE_OK)
        self.assertEqual(write_attrs["powercontext.operation.outcome"], "success")
        self.assertTrue(write_attrs["session.id"])
        self.assertNotEqual(write_attrs["session.id"], read_attrs["session.id"])
        self.assertLess(write.end_time_unix_nano, read.start_time_unix_nano)

    def test_sample_without_a_healthy_comparison_trace_is_rejected(self):
        sample, digest = load_demo_sample()
        for resource in sample.resource_spans:
            for scope in resource.scope_spans:
                for span in scope.spans:
                    span.status.code = 2

        with self.assertRaises(OnboardingDemoError):
            rebase_demo_sample(
                sample,
                "sample-agent",
                {"sample_digest": digest, "anchor_ns": "1800000000000000000"},
            )

    def test_sample_without_previous_period_data_is_rejected(self):
        sample, digest = load_demo_sample()
        newest = max(span.end_time_unix_nano for span in sample_spans(sample))
        removed = 0
        for index in reversed(range(len(sample.resource_spans))):
            ends = [
                span.end_time_unix_nano
                for scope in sample.resource_spans[index].scope_spans
                for span in scope.spans
            ]
            if 24 * _HOUR_NS <= newest - max(ends) < 48 * _HOUR_NS:
                del sample.resource_spans[index]
                removed += 1
        self.assertGreater(removed, 0)

        with self.assertRaises(OnboardingDemoError):
            rebase_demo_sample(sample, "sample-agent", {"sample_digest": digest, **_ANCHOR})

    def test_priced_periods_rank_models_differently_until_renewal(self):
        sample, receipt, readback = rebased_sample()
        anchor = int(_ANCHOR["anchor_ns"])
        spans = sample_spans(sample)
        ends = {}
        for span in spans:
            trace_id = span.trace_id.hex()
            ends[trace_id] = max(ends.get(trace_id, 0), span.end_time_unix_nano)
        ages = {trace_id: anchor - end for trace_id, end in ends.items()}
        unknown = receipt["scenarios"]["unknown_usage"]["trace_id"]
        current = {trace_id for trace_id, age in ages.items() if age < 24 * _HOUR_NS}
        previous = {
            trace_id
            for trace_id, age in ages.items()
            if 24 * _HOUR_NS <= age < 48 * _HOUR_NS
        }
        self.assertEqual(set(ages) - current - previous, {unknown})
        comparison = receipt["cost_comparison"]
        self.assertIn(comparison["previous_trace_id"], previous)
        self.assertEqual(readback[comparison["previous_trace_id"]], comparison["previous_span_count"])
        # The anchor renews after 16 hours. Until then neither cohort leaves its
        # period, and the unreported call never enters the priced comparison.
        drift = 16 * _HOUR_NS
        self.assertLess(max(ages[trace_id] for trace_id in current) + drift, 24 * _HOUR_NS)
        self.assertGreaterEqual(min(ages[trace_id] for trace_id in previous), 24 * _HOUR_NS)
        self.assertLess(max(ages[trace_id] for trace_id in previous) + drift, 48 * _HOUR_NS)
        self.assertGreaterEqual(ages[unknown], 48 * _HOUR_NS)
        self.assertLess(ages[unknown] + drift, 72 * _HOUR_NS)

        spend = {"current": defaultdict(Decimal), "previous": defaultdict(Decimal)}
        for span in spans:
            attrs = values(span)
            if attrs.get("langfuse.observation.type") not in {"generation", "embedding"}:
                continue
            trace_id = span.trace_id.hex()
            if trace_id == unknown:
                self.assertIs(attrs["aivision.demo.usage_reported"], False)
                self.assertNotIn("langfuse.observation.usage_details", attrs)
                self.assertNotIn("langfuse.observation.cost_details", attrs)
                continue
            self.assertIs(attrs["aivision.demo.simulated_cost"], True)
            period = "current" if trace_id in current else "previous"
            cost = json.loads(attrs["langfuse.observation.cost_details"])["total"]
            spend[period][attrs["gen_ai.request.model"]] += Decimal(str(cost))
        models = {"gpt-4o-mini", "gpt-4.1-mini", "gpt-4.1", "text-embedding-3-small"}
        self.assertEqual(set(spend["current"]) | set(spend["previous"]), models)
        self.assertTrue(all(spend["previous"][model] for model in models))
        delta = {model: spend["current"][model] - spend["previous"][model] for model in models}
        growth = {model: delta[model] / spend["previous"][model] for model in models}
        self.assertEqual(spend["current"]["gpt-4.1"], 0)
        # Keep the current 24-hour total below the prior period so the
        # falling-total spend walkthrough stays reproducible after regeneration.
        self.assertLess(
            sum(spend["current"].values()),
            sum(spend["previous"].values()),
        )
        self.assertEqual(max(models, key=lambda model: spend["current"][model]), "gpt-4o-mini")
        self.assertEqual(max(models, key=delta.__getitem__), "gpt-4o-mini")
        self.assertEqual(min(models, key=delta.__getitem__), "gpt-4.1")
        self.assertEqual(max(models, key=lambda model: abs(delta[model])), "gpt-4.1")
        self.assertEqual(max(models, key=growth.__getitem__), "gpt-4.1-mini")

    def test_release_review_shows_subagent_mcp_skill_approval_and_documents(self):
        sample, receipt, readback = rebased_sample()
        scene = receipt["scenarios"]["subagent"]
        all_spans = sample_spans(sample)
        spans = [span for span in all_spans if span.trace_id.hex() == scene["trace_id"]]
        self.assertEqual(len(spans), scene["span_count"])
        self.assertEqual(readback[scene["trace_id"]], scene["span_count"])
        by_name = {span.name: span for span in spans}
        root = next(span for span in spans if not span.parent_span_id)
        # Without root IO, Trace previews come from the single primary agent.
        self.assertFalse(
            {
                "langfuse.observation.input",
                "langfuse.observation.output",
                "gen_ai.input.messages",
                "gen_ai.output.messages",
            }
            & set(values(root))
        )
        reviewer = by_name["Release reviewer"]
        delegation = by_name["policy-verifier"]
        child = by_name["invoke_agent policy-verifier"]
        self.assertEqual(reviewer.parent_span_id, root.span_id)
        self.assertEqual(delegation.parent_span_id, reviewer.span_id)
        self.assertEqual(child.parent_span_id, delegation.span_id)
        self.assertEqual(delegation.span_id.hex(), scene["span_id"])
        delegated, invoked = values(delegation), values(child)
        self.assertEqual(delegated["agentic.tool.type"], "subagent")
        self.assertEqual(delegation.status.code, Status.STATUS_CODE_OK)
        self.assertEqual(invoked["gen_ai.operation.name"], "invoke_agent")
        self.assertEqual(invoked["agentic.subagent.id"], delegated["agentic.subagent.id"])
        primary = [
            span
            for span in spans
            if values(span).get("langfuse.observation.type") == "agent"
            and not any(key.startswith("agentic.subagent.") for key in values(span))
        ]
        self.assertEqual(primary, [reviewer])

        read = by_name["read_file"]
        self.assertEqual(read.parent_span_id, child.span_id)
        self.assertEqual(
            project_preview_skill({"attributes": values(read), "status": {"code": "OK"}}),
            {"name": "capacity-checklist", "derived": True, "native": False, "usage": "counted"},
        )
        approval, reserve = by_name["Approve the quota reservation"], by_name["reserve_quota"]
        approved, reserved = values(approval), values(reserve)
        self.assertEqual(approved["agentic.decision.type"], "tool_approval")
        self.assertEqual(approved["agentic.decision.choice"], "allow")
        # Use an action value the localized decision views understand.
        self.assertEqual(approved["agentic.decision.action"], "auto_approved")
        self.assertEqual(approved["gen_ai.tool.call.id"], reserved["gen_ai.tool.call.id"])
        self.assertLessEqual(approval.end_time_unix_nano, reserve.start_time_unix_nano)
        self.assertEqual(reserved["agentic.tool.name"], "capacity_registry.reserve_quota")
        self.assertEqual(reserve.status.code, Status.STATUS_CODE_OK)
        self.assertEqual(
            {
                values(span)["agentic.tool.name"]
                for span in all_spans
                if values(span).get("agentic.tool.type") == "mcp"
            },
            {"storage_policy.retrieve_policy", "capacity_registry.reserve_quota"},
        )
        self.assertEqual(
            {
                values(span)["agentic.decision.type"]
                for span in all_spans
                if "agentic.decision.type" in values(span)
            },
            {"model_routing", "tool_approval"},
        )
        report = json.loads(
            values(by_name["Draft the release readiness report"])["langfuse.observation.output"]
        )[0]["content"]
        self.assertIn("# Orion release readiness", report)
        self.assertIn("10 GiB/day × 30 days = 300 GiB", report)
        self.assertIn("policy-verifier", report)
        self.assertIn("verified retention requirement", report)
        page = json.loads(values(by_name["publish_status_page"])["gen_ai.tool.call.arguments"])["html"]
        self.assertTrue(page.startswith("<!doctype html>"))
        self.assertIn("Required vs. reserved capacity", page)
        self.assertIn("Verification → Approval → Reservation", page)
        self.assertNotIn("<script", page.lower())
        self.assertNotIn("javascript:", page.lower())
        self.assertNotIn("http", page.lower())

    def test_each_anchored_batch_has_an_isolated_comparison_scene(self):
        sample, digest = load_demo_sample()
        batches = []
        for state in (
            {"sample_digest": digest, **_ANCHOR},
            {"sample_digest": digest, "anchor_ns": str(int(_ANCHOR["anchor_ns"]) + 17 * _HOUR_NS)},
            {"sample_digest": f"{digest}-next", **_ANCHOR},
        ):
            request = ExportTraceServiceRequest()
            request.CopyFrom(sample)
            receipt, _ = rebase_demo_sample(request, "sample-agent", state)
            priced = receipt["cost_comparison"]["scene"]
            unknown = receipt["scenarios"]["unknown_usage"]["trace_id"]
            self.assertRegex(priced, r"^demo-[0-9a-f]{12}$")
            for resource in request.resource_spans:
                scenes = [
                    item.value.string_value
                    for item in resource.resource.attributes
                    if item.key == "ant.agent.scene"
                ]
                trace_ids = {
                    span.trace_id.hex() for scope in resource.scope_spans for span in scope.spans
                }
                expected = priced.replace("demo-", "demo-unknown-", 1) if unknown in trace_ids else priced
                self.assertEqual(scenes, [expected])
            batches.append(priced)
        self.assertEqual(len(set(batches)), 3)

    def test_active_scene_isolates_overlapping_batches_in_window_metrics(self):
        sample, digest = load_demo_sample()

        def batch(state, *, legacy=False):
            request = ExportTraceServiceRequest()
            request.CopyFrom(sample)
            receipt, _ = rebase_demo_sample(request, "demo-agent", state)
            if legacy:
                # Batches imported before this change carry no scene.
                for resource in request.resource_spans:
                    attributes = resource.resource.attributes
                    for index in reversed(range(len(attributes))):
                        if attributes[index].key == "ant.agent.scene":
                            del attributes[index]
            return native_details(request, "demo-agent"), receipt

        anchor = int(_ANCHOR["anchor_ns"]) + 5 * 60 * 1_000_000_000
        old, _ = batch({"sample_digest": digest, **_ANCHOR}, legacy=True)
        new, receipt = batch({"sample_digest": f"{digest}-next", "anchor_ns": str(anchor)})
        scope = [
            {
                "field": "resource.attributes.ant.agent.scene",
                "op": "=",
                "value": receipt["cost_comparison"]["scene"],
            }
        ]
        end_ms = anchor // 1_000_000 + 1
        for older, newer in ((24, 0), (48, 24)):
            low, high = end_ms - older * 3_600_000, end_ms - newer * 3_600_000
            params = {"groupBy": "model", "from": low, "to": high}

            def in_period(details, low=low, high=high):
                return [
                    detail
                    for detail in details
                    if low * 1_000_000
                    <= min(span["start_time_unix_nano"] for span in detail["spans"])
                    < high * 1_000_000
                ]

            combined = NativeTraceWindow(in_period(old + new), project_id="space", prices=[])
            alone = NativeTraceWindow(in_period(new), project_id="space", prices=[])
            isolated = combined.metrics({**params, "filters": scope})
            expected = alone.metrics(params)
            with self.subTest(period=(older, newer)):
                self.assertGreater(combined.metrics(params)["traceCount"], expected["traceCount"])
                self.assertEqual(isolated["traceCount"], expected["traceCount"])
                self.assertEqual(isolated["usage"]["cost"], expected["usage"]["cost"])
                self.assertIsNotNone(isolated["usage"]["cost"]["total"])
                self.assertEqual(
                    isolated["coverage"]["knownUsageCalls"],
                    isolated["coverage"]["billableCalls"],
                )

    def test_readback_window_covers_the_rebased_sample(self):
        sample, _, _ = rebased_sample()
        spans = sample_spans(sample)
        window = demo_readback_window(sample)
        self.assertEqual(window["to"], int(_ANCHOR["anchor_ns"]) // 1_000_000 + 1)
        self.assertLessEqual(window["from"], min(span.start_time_unix_nano for span in spans) // 1_000_000)
        self.assertLessEqual(window["from"], window["to"] - 54 * 3_600_000)


@override_settings(
    AIVISION_INGEST_SECRET="sample-test-ingest-secret",
    AIVISION_OTLP_UPSTREAM_ENDPOINT="http://collector.test",
)
class OnboardingDemoTests(TestCase):
    def setUp(self):
        self.user = create_local_user("demo-owner")
        self.space = Space.objects.create(name="Demo test", type=1, creator=self.user)
        create_test_space_member(space=self.space, user=self.user, role=1)
        self.agent_type = AgentTypeConfig.objects.create(
            agent_name="langfuse",
            agent_product="langfuse",
            runtime_type="langfuse-sdk",
            setup_mode="LANGFUSE",
            category="CUSTOM",
        )
        DataSource.objects.create(
            agent_type=self.agent_type,
            datasource_type="traces",
            source_system="signoz",
            enabled=1,
            is_default=1,
            config={"agent_product_filter": "langfuse"},
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.url = f"/api/v1/spaces/{self.space.uuid}/onboarding/demo"

    def _confirm(self, language=None):
        body = {"consent": True}
        if language is not None:
            body["language"] = language
        return self.client.post(self.url, body, format="json")

    def _builtin_response(self, method, path, *, json):
        self.assertEqual((method, path), ("POST", "diagnosers/sync-common-builtins"))
        self.assertEqual(json["space_uuid"], self.space.uuid)
        return {
            "diagnosers": [
                {
                    **json,
                    "uuid": "demo-tool-success",
                    "type": "builtin",
                    "mode": "rule",
                    "spec": {"executor": "tool_success"},
                }
            ]
        }

    def test_viewer_cannot_provision_demo(self):
        viewer = create_local_user("demo-viewer")
        create_test_space_member(space=self.space, user=viewer, role=3)
        self.client.force_authenticate(user=viewer)

        response = self._confirm()

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Agent.objects.filter(space=self.space).exists())

    @patch("apps.core.views.langfuse_ingest.requests.post")
    @patch("apps.core.views.onboarding_demo.remote")
    def test_new_agent_name_uses_requested_language(self, remote, send):
        remote.side_effect = self._builtin_response
        send.return_value = Mock(status_code=200, content=b"")
        for language, expected_name in (
            (None, "Example Agent"),
            ("en-US", "Example Agent"),
            ("zh-CN", "示例 Agent"),
            ("ja-JP", "サンプル Agent"),
        ):
            with self.subTest(language=language):
                self.space = Space.objects.create(
                    name="Localized demo", type=1, creator=self.user
                )
                create_test_space_member(space=self.space, user=self.user, role=1)
                self.url = f"/api/v1/spaces/{self.space.uuid}/onboarding/demo"
                response = self._confirm(language)

                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(
                    Agent.objects.get(space=self.space).name, expected_name
                )

    @patch("apps.core.views.langfuse_ingest.requests.post")
    @patch("apps.core.views.onboarding_demo.remote")
    def test_replay_preserves_existing_and_user_renamed_agent_names(self, remote, send):
        remote.side_effect = self._builtin_response
        send.return_value = Mock(status_code=200, content=b"")
        response = self._confirm("zh-CN")
        self.assertEqual(response.status_code, 200, response.data)
        receipt = response.data["data"]
        demo = Agent.objects.get(space=self.space)

        self.assertEqual(self._confirm("ja-JP").data["data"], receipt)
        demo.refresh_from_db()
        self.assertEqual(demo.name, "示例 Agent")

        demo.name = "My renamed Agent"
        demo.save(update_fields=["name"])
        self.assertEqual(self._confirm("en-US").data["data"], receipt)
        demo.refresh_from_db()
        self.assertEqual(demo.name, "My renamed Agent")

        later = timezone.now() + timedelta(days=7)
        with patch("django.utils.timezone.now", return_value=later):
            refreshed = self._confirm("ja-JP")
        self.assertEqual(refreshed.status_code, 200, refreshed.data)
        demo.refresh_from_db()
        self.assertEqual(demo.name, "My renamed Agent")
        self.assertEqual(Agent.objects.filter(space=self.space).count(), 1)

    @patch("apps.core.views.langfuse_ingest.requests.post")
    @patch("apps.core.views.onboarding_demo.remote")
    def test_failed_ingest_retries_same_batch_and_completed_demo_reuses_agent(
        self, remote, send
    ):
        business_agent = create_test_agent(
            space=self.space,
            agent_type=self.agent_type,
            agent_product="langfuse",
            name="My Agent",
        )
        remote.side_effect = self._builtin_response
        send.side_effect = [
            Mock(status_code=503),
            Mock(
                status_code=200,
                content=ExportTraceServiceResponse(
                    partial_success={"rejected_spans": 1}
                ).SerializeToString(),
            ),
            Mock(
                status_code=200,
                content=ExportTraceServiceResponse().SerializeToString(),
            ),
        ]

        self.assertEqual(self._confirm().status_code, 503)
        demo = Agent.objects.exclude(pk=business_agent.pk).get(space=self.space)
        self.assertEqual(demo.status, 2)
        self.assertEqual(self._confirm().status_code, 503)

        response = self._confirm()
        self.assertEqual(response.status_code, 200, response.data)
        receipt = response.data["data"]
        self.assertEqual(receipt["agent_uuid"], demo.uuid)
        self.assertEqual(receipt["agent_product"], "langfuse")
        self.assertEqual(receipt["diagnoser_uuid"], "demo-tool-success")
        self.assertEqual(self._confirm().data["data"], receipt)
        self.assertEqual(send.call_count, 3)
        self.assertEqual(Agent.objects.filter(space=self.space).count(), 2)
        self.assertFalse(SpaceKey.objects.exists())
        demo.refresh_from_db()
        self.assertEqual(demo.status, 1)

        first, partial, retry = (call.kwargs for call in send.call_args_list)
        self.assertEqual(first["data"], partial["data"])
        self.assertEqual(partial["data"], retry["data"])
        self.assertEqual(send.call_args.args, ("http://collector.test/v1/traces",))
        claims = verify_ingest_token(retry["headers"]["Authorization"])
        self.assertEqual(claims["aid"], demo.uuid)
        self.assertEqual(claims["sp"], self.space.uuid)
        self.assertEqual(claims["u"], demo.observation_subject_binding.subject_id)
        request = ExportTraceServiceRequest.FromString(retry["data"])
        spans = [
            span
            for resource in request.resource_spans
            for scope in resource.scope_spans
            for span in scope.spans
        ]
        selected = [
            span for span in spans if span.trace_id.hex() == receipt["trace_id"]
        ]
        self.assertEqual(len(selected), receipt["span_count"])
        roots = [span for span in spans if not span.parent_span_id]
        self.assertGreaterEqual(len(roots), 12)
        self.assertEqual(len({span.trace_id for span in roots}), len(roots))
        hour_ns = 60 * 60 * 1_000_000_000
        self.assertGreaterEqual(
            len({span.start_time_unix_nano // hour_ns for span in roots}), 6
        )
        normalized_models = set()
        unreported = []
        for span in spans:
            attrs = {item.key: item.value for item in span.attributes}
            kind_attr = attrs.get("langfuse.observation.type")
            kind = kind_attr.string_value if kind_attr is not None else ""
            if kind not in {"generation", "embedding"}:
                continue
            normalized_models.add(attrs["gen_ai.request.model"].string_value)
            scenario = attrs.get("aivision.demo.scenario")
            if scenario is not None and scenario.string_value == "unknown_usage":
                # Missing usage is never normalized into zero tokens or cost.
                unreported.append(span)
                self.assertFalse(
                    any(key.startswith("gen_ai.usage.") for key in attrs), attrs.keys()
                )
                self.assertNotIn("langfuse.observation.cost_details", attrs)
                continue
            input_tokens = attrs["gen_ai.usage.input_tokens"].int_value
            output_tokens = attrs["gen_ai.usage.output_tokens"].int_value
            self.assertGreater(input_tokens, 0)
            self.assertEqual(
                attrs["gen_ai.usage.total_tokens"].int_value,
                input_tokens + output_tokens,
            )
            if kind == "embedding":
                self.assertEqual(output_tokens, 0)
        self.assertEqual(len(unreported), 1)
        self.assertEqual(
            normalized_models,
            {"gpt-4o-mini", "gpt-4.1-mini", "gpt-4.1", "text-embedding-3-small"},
        )
        scenarios = receipt["scenarios"]
        self.assertEqual(
            set(scenarios),
            {
                "session",
                "mcp",
                "skill",
                "decision",
                "memory",
                "subagent",
                "unknown_usage",
            },
        )
        by_id = {(span.trace_id.hex(), span.span_id.hex()): span for span in spans}
        for scenario in ("mcp", "skill", "decision", "memory", "subagent", "unknown_usage"):
            target = scenarios[scenario]
            span = by_id[(target["trace_id"], target["span_id"])]
            attrs = {item.key: item.value for item in span.attributes}
            self.assertEqual(attrs["aivision.demo.scenario"].string_value, scenario)
        self.assertEqual(scenarios["mcp"]["trace_id"], receipt["trace_id"])
        session = scenarios["session"]
        turn_ids = {turn["trace_id"] for turn in session["turns"]}
        self.assertGreaterEqual(len(turn_ids), 3)
        self.assertEqual(
            {
                root.trace_id.hex()
                for root in roots
                if any(
                    attr.key == "gen_ai.conversation.id"
                    and attr.value.string_value == session["session_id"]
                    for attr in root.attributes
                )
            },
            turn_ids,
        )
        self.assertTrue(any(span.status.code == 2 for span in selected))
        self.assertIn("comparison_trace_id", receipt)
        comparison = [
            span
            for span in spans
            if span.trace_id.hex() == receipt["comparison_trace_id"]
        ]
        self.assertNotEqual(receipt["trace_id"], receipt["comparison_trace_id"])
        self.assertGreater(len(comparison), 0)
        self.assertEqual(len(comparison), receipt["comparison_span_count"])
        self.assertTrue(all(span.status.code != 2 for span in comparison))
        retry_root = next(span for span in selected if not span.parent_span_id)
        healthy_root = next(span for span in comparison if not span.parent_span_id)
        self.assertGreater(
            retry_root.end_time_unix_nano - retry_root.start_time_unix_nano,
            healthy_root.end_time_unix_nano - healthy_root.start_time_unix_nano,
        )

    def _payload_scenes(self, call):
        request = ExportTraceServiceRequest.FromString(call.kwargs["data"])
        scenes = {}
        for resource in request.resource_spans:
            scene = next(
                item.value.string_value
                for item in resource.resource.attributes
                if item.key == "ant.agent.scene"
            )
            for scope in resource.scope_spans:
                for span in scope.spans:
                    scenes[span.trace_id.hex()] = scene
        return scenes

    @patch("apps.core.views.langfuse_ingest.requests.post")
    @patch("apps.core.views.onboarding_demo.remote")
    def test_fresh_import_scopes_the_priced_comparison_to_its_batch(self, remote, send):
        business = create_test_agent(
            space=self.space,
            agent_type=self.agent_type,
            agent_product="langfuse",
            name="My Agent",
        )
        before = Agent.objects.values().get(pk=business.pk)
        remote.side_effect = self._builtin_response
        send.return_value = Mock(status_code=200, content=b"")

        receipt = self._confirm().data["data"]

        self.assertEqual(send.call_count, 1)
        claims = verify_ingest_token(send.call_args.kwargs["headers"]["Authorization"])
        self.assertEqual(claims["aid"], receipt["agent_uuid"])
        scenes = self._payload_scenes(send.call_args)
        scene = receipt["cost_comparison"]["scene"]
        unknown = receipt["scenarios"]["unknown_usage"]["trace_id"]
        self.assertEqual(scenes.pop(unknown), scene.replace("demo-", "demo-unknown-", 1))
        self.assertEqual(set(scenes.values()), {scene})
        self.assertIn(receipt["cost_comparison"]["previous_trace_id"], scenes)
        self.assertEqual(Agent.objects.values().get(pk=business.pk), before)
        self.assertEqual(Agent.objects.filter(space=self.space).count(), 2)

    @patch("apps.core.views.langfuse_ingest.requests.post")
    @patch("apps.core.views.onboarding_demo.remote")
    def test_new_sample_version_adds_an_isolated_batch_to_the_same_agent(
        self, remote, send
    ):
        business = create_test_agent(
            space=self.space,
            agent_type=self.agent_type,
            agent_product="langfuse",
            name="My Agent",
        )
        before = Agent.objects.values().get(pk=business.pk)
        remote.side_effect = self._builtin_response
        send.return_value = Mock(status_code=200, content=b"")
        first = self._confirm("zh-CN").data["data"]
        demo = Agent.objects.get(uuid=first["agent_uuid"])
        demo.name = "My renamed demo"
        demo.save(update_fields=["name"])

        # An upgraded bundle within the same 24 hours overlaps the earlier batch.
        _, digest = load_demo_sample()
        upgraded = f"{digest}-next"
        later = timezone.now() + timedelta(minutes=5)
        with patch(
            "apps.core.views.onboarding_demo.load_demo_sample",
            side_effect=lambda: (load_demo_sample()[0], upgraded),
        ), patch("django.utils.timezone.now", return_value=later):
            second = self._confirm("en-US").data["data"]
            self.assertEqual(self._confirm().data["data"], second)

        self.assertEqual(send.call_count, 2)
        self.assertEqual(second["agent_uuid"], first["agent_uuid"])
        self.assertEqual(second["diagnoser_uuid"], first["diagnoser_uuid"])
        self.assertNotEqual(
            second["cost_comparison"]["scene"], first["cost_comparison"]["scene"]
        )
        self.assertFalse(set(readback_targets(first)) & set(readback_targets(second)))
        self.assertNotEqual(
            first["scenarios"]["session"]["session_id"],
            second["scenarios"]["session"]["session_id"],
        )
        old_scenes = self._payload_scenes(send.call_args_list[0])
        new_scenes = self._payload_scenes(send.call_args_list[1])
        self.assertFalse(set(old_scenes) & set(new_scenes))
        self.assertFalse(set(old_scenes.values()) & set(new_scenes.values()))
        self.assertIn(second["cost_comparison"]["scene"], new_scenes.values())
        demo.refresh_from_db()
        self.assertEqual(demo.name, "My renamed demo")
        self.assertEqual(demo.metadata["onboarding_demo"]["sample_digest"], upgraded)
        self.assertEqual(Agent.objects.values().get(pk=business.pk), before)
        self.assertEqual(Agent.objects.filter(space=self.space).count(), 2)

    @patch("apps.core.views.langfuse_ingest.requests.post")
    @patch("apps.core.views.onboarding_demo.remote")
    def test_old_sample_refreshes_without_creating_a_second_agent(self, remote, send):
        remote.side_effect = self._builtin_response
        send.return_value = Mock(status_code=200, content=b"")
        first = self._confirm().data["data"]

        later = timezone.now() + timedelta(hours=16, minutes=1)
        with patch("django.utils.timezone.now", return_value=later):
            refreshed = self._confirm().data["data"]
            self.assertEqual(self._confirm().data["data"], refreshed)

        self.assertEqual(send.call_count, 2)
        self.assertEqual(first["agent_uuid"], refreshed["agent_uuid"])
        self.assertEqual(first["diagnoser_uuid"], refreshed["diagnoser_uuid"])
        self.assertNotEqual(first["trace_id"], refreshed["trace_id"])
        # Renewal keeps the old batch but gives the new one its own scene.
        self.assertNotEqual(
            first["cost_comparison"]["scene"], refreshed["cost_comparison"]["scene"]
        )
        self.assertFalse(set(readback_targets(first)) & set(readback_targets(refreshed)))
        self.assertIn("comparison_trace_id", first)
        self.assertNotEqual(
            first["comparison_trace_id"], refreshed["comparison_trace_id"]
        )
        self.assertNotEqual(
            first["scenarios"]["session"]["session_id"],
            refreshed["scenarios"]["session"]["session_id"],
        )
        self.assertEqual(Agent.objects.filter(space=self.space).count(), 1)

    @patch("apps.core.views.onboarding_demo.get_default_trace_query_service")
    @patch("apps.core.views.langfuse_ingest.requests.post")
    @patch("apps.core.views.onboarding_demo.remote")
    def test_accepted_batch_is_replayed_if_storage_remains_empty(
        self, remote, send, query
    ):
        remote.side_effect = self._builtin_response
        send.return_value = Mock(status_code=200, content=b"")
        receipt = self._confirm().data["data"]
        read = query.return_value.get_trace_detail
        read.return_value = {"spans": []}

        now = timezone.now()
        with patch(
            "django.utils.timezone.now", return_value=now + timedelta(minutes=1)
        ):
            self.assertEqual(self._confirm().data["data"], receipt)
        targets = readback_targets(receipt)

        def complete(*, trace_id, **kwargs):
            return {"meta": {"complete": True, "expectedSpanCount": targets[trace_id]}}

        read.side_effect = complete
        with patch(
            "django.utils.timezone.now", return_value=now + timedelta(minutes=2)
        ):
            self.assertEqual(self._confirm().data["data"], receipt)

        self.assertEqual(read.call_count, 1 + len(targets))
        self.assertEqual(
            {call.kwargs["trace_id"] for call in read.call_args_list[1:]}, set(targets)
        )
        # The readback covers the rebased sample, not a fixed 24-hour window.
        request = ExportTraceServiceRequest.FromString(send.call_args.kwargs["data"])
        window = demo_readback_window(request)
        anchor_ms = max(span.end_time_unix_nano for span in sample_spans(request)) // 1_000_000
        for call in read.call_args_list:
            params = call.kwargs["query_params"]
            self.assertEqual((params["from"], params["to"]), (window["from"], window["to"]))
        self.assertEqual(window["to"], anchor_ms + 1)
        self.assertLessEqual(window["from"], anchor_ms - 54 * 3_600_000)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(
            send.call_args_list[0].kwargs["data"], send.call_args.kwargs["data"]
        )

    @patch("apps.core.views.onboarding_demo.get_default_trace_query_service")
    @patch("apps.core.views.langfuse_ingest.requests.post")
    @patch("apps.core.views.onboarding_demo.remote")
    def test_busy_settled_replay_preserves_demo_and_can_retry(
        self, remote, send, query
    ):
        remote.side_effect = self._builtin_response
        send.return_value = Mock(status_code=200, content=b"")
        receipt = self._confirm().data["data"]
        agent = Agent.objects.get(uuid=receipt["agent_uuid"])
        saved_metadata = agent.metadata
        agent.status = 0
        agent.save(update_fields=["status"])
        read = query.return_value.get_trace_detail
        read.side_effect = TraceQueryServiceError(
            "Private upstream capacity detail", 3037
        )
        later = timezone.now() + timedelta(minutes=1)

        with patch("django.utils.timezone.now", return_value=later):
            busy = self._confirm()

        self.assertEqual(busy.status_code, 429)
        self.assertEqual(
            busy.data, {"code": 3037, "message": "DEMO_BUSY", "data": None}
        )
        agent.refresh_from_db()
        self.assertEqual(agent.status, 0)
        self.assertEqual(agent.metadata, saved_metadata)
        self.assertEqual(Agent.objects.filter(space=self.space).count(), 1)
        self.assertEqual(send.call_count, 1)

        targets = readback_targets(receipt)

        def complete(*, trace_id, **kwargs):
            return {"meta": {"complete": True, "expectedSpanCount": targets[trace_id]}}

        read.side_effect = complete
        with patch("django.utils.timezone.now", return_value=later):
            retried = self._confirm()

        self.assertEqual(retried.status_code, 200)
        self.assertEqual(retried.data["data"], receipt)
        agent.refresh_from_db()
        self.assertEqual(agent.status, 1)
        self.assertEqual(agent.metadata, saved_metadata)
        self.assertEqual(send.call_count, 1)

    @patch("apps.core.views.onboarding_demo.get_default_trace_query_service")
    @patch("apps.core.views.langfuse_ingest.requests.post")
    @patch("apps.core.views.onboarding_demo.remote")
    def test_other_settled_trace_errors_remain_unavailable(self, remote, send, query):
        remote.side_effect = self._builtin_response
        send.return_value = Mock(status_code=200, content=b"")
        receipt = self._confirm().data["data"]
        read = query.return_value.get_trace_detail
        later = timezone.now() + timedelta(minutes=1)

        for code in (3019, 3035, 3036):
            with self.subTest(code=code):
                read.side_effect = TraceQueryServiceError(
                    "Private upstream detail", code
                )
                with patch("django.utils.timezone.now", return_value=later):
                    response = self._confirm()

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.data,
                    {"code": 5001, "message": "DEMO_UNAVAILABLE", "data": None},
                )

        self.assertEqual(send.call_count, 1)
        self.assertEqual(Agent.objects.filter(uuid=receipt["agent_uuid"]).count(), 1)

    @patch("apps.core.views.onboarding_demo.get_default_trace_query_service")
    @patch("apps.core.views.langfuse_ingest.requests.post")
    @patch("apps.core.views.onboarding_demo.remote")
    def test_accepted_batch_is_replayed_if_only_comparison_trace_is_missing(
        self, remote, send, query
    ):
        remote.side_effect = self._builtin_response
        send.return_value = Mock(status_code=200, content=b"")
        receipt = self._confirm().data["data"]
        read = query.return_value.get_trace_detail
        read.side_effect = [
            {"meta": {"complete": True, "expectedSpanCount": receipt["span_count"]}},
            {"spans": []},
        ]

        later = timezone.now() + timedelta(minutes=1)
        with patch("django.utils.timezone.now", return_value=later):
            self.assertEqual(self._confirm().data["data"], receipt)

        self.assertEqual(send.call_count, 2)
        self.assertEqual(
            read.call_args.kwargs["trace_id"], receipt["comparison_trace_id"]
        )
        self.assertEqual(
            send.call_args_list[0].kwargs["data"], send.call_args.kwargs["data"]
        )

    @patch("apps.core.views.onboarding_demo.get_default_trace_query_service")
    @patch("apps.core.views.langfuse_ingest.requests.post")
    @patch("apps.core.views.onboarding_demo.remote")
    def test_unreadable_memory_scene_retries_the_same_import(
        self, remote, send, query
    ):
        remote.side_effect = self._builtin_response
        send.return_value = Mock(status_code=200, content=b"")
        receipt = self._confirm().data["data"]
        targets = readback_targets(receipt)
        memory_trace_id = receipt["scenarios"]["memory"]["trace_id"]

        def read(*, trace_id, **kwargs):
            if trace_id == memory_trace_id:
                return {"spans": []}
            return {"meta": {"complete": True, "expectedSpanCount": targets[trace_id]}}

        query_detail = query.return_value.get_trace_detail
        query_detail.side_effect = read
        later = timezone.now() + timedelta(minutes=1)
        with patch("django.utils.timezone.now", return_value=later):
            self.assertEqual(self._confirm().data["data"], receipt)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(query_detail.call_args.kwargs["trace_id"], memory_trace_id)
        self.assertEqual(
            send.call_args_list[0].kwargs["data"], send.call_args.kwargs["data"]
        )
