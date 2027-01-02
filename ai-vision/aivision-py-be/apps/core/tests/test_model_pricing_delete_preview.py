"""Tests for pricing rule deletion preview, paired repricing, and stale-token guards."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier, Event
from unittest.mock import Mock, patch

from django.conf import settings
from django.db import connections
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient
from urllib3.exceptions import ProtocolError, ReadTimeoutError

from apps.core.models import (
    AgentTypeConfig,
    DataSource,
    ModelPricingCatalogState,
    ModelPricingRule,
    ObservationEndpointConfig,
    Space,
    SpaceDatasourceBinding,
    SpaceMember,
    SpaceObservationCredential,
    SpaceObservationProject,
    User,
)
from apps.core.services import model_pricing as pricing
from apps.core.services.model_pricing_delete_preview import (
    PRICING_PREVIEW_TOKEN_HEADER,
    compute_pricing_config_version,
)
from apps.core.services.onboarding_demo import DEMO_METADATA_KEY, demo_agent_uuid
from apps.core.tests import test_model_pricing as pricing_tests
from apps.core.tests.helpers import create_test_agent
from apps.core.tests.test_trace_query_memory import response
from apps.core.trace_query.signoz.provider import SignozTraceProvider
from apps.core.trace_query.signoz.read_model import projection_context


def _ms(iso_utc: str) -> int:
    from datetime import datetime

    dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
    return int(dt.timestamp() * 1000)


@override_settings(AIVISION_QUERY_MODE="auto", AIVISION_MODEL_PRICES=[])
class ModelPricingDeletePreviewTests(TestCase):
    def setUp(self):
        self.users = [
            User.objects.create(
                name=name,
                email=f"{name}@example.com",
                normalized_email=f"{name}@example.com",
                status=1,
            )
            for name in ("admin", "developer", "member", "outsider")
        ]
        self.space = Space.objects.create(
            name="Pricing Preview", type=2, creator=self.users[0], status=1
        )
        self.other_space = Space.objects.create(
            name="Other Space", type=2, creator=self.users[3], status=1
        )
        for idx, user in enumerate(self.users[:3]):
            SpaceMember.objects.create(space=self.space, user=user, role=idx + 1)
        SpaceMember.objects.create(space=self.other_space, user=self.users[3], role=1)

        self.client = APIClient()
        self.client.force_authenticate(self.users[0])
        self.base = f"/api/v1/spaces/{self.space.uuid}/model-pricing"

        self.signoz_type = AgentTypeConfig.objects.create(
            agent_name="signoz_langfuse_agent",
            agent_product="langfuse",
            category="CUSTOM",
            setup_mode="LANGFUSE",
            status=1,
        )
        DataSource.objects.create(
            agent_type=self.signoz_type,
            datasource_type="traces",
            source_system="signoz",
            enabled=1,
            is_default=1,
            config={
                "endpoint": "http://signoz.test",
                "api_key": "fixture-key",
                "agent_product_filter": "langfuse",
            },
        )
        self.agent = create_test_agent(
            space=self.space,
            agent_type=self.signoz_type,
            agent_product="langfuse",
            name="Native Langfuse Agent",
            status=1,
        )

        self.win_from = _ms("2026-11-10T00:00:00Z")
        self.win_to = _ms("2026-12-10T00:00:00Z")
        self.legacy = self.enterContext(
            patch.object(
                SignozTraceProvider,
                "collect_traces",
                side_effect=AssertionError("unexpected collect_traces on snapshot-capable storage"),
            )
        )
        self.get = self.enterContext(
            patch("apps.core.trace_query.signoz.provider.requests.get")
        )

    def _create_rule(self, **overrides):
        body = {
            "provider": "private-route",
            "model": "my-model",
            "kind": "manual",
            "effectiveFrom": "2026-11-01T00:00:00Z",
            "rates": {"input": "1", "output": "2"},
        }
        if "tariff" in overrides or overrides.get("kind") in ("subscription", "alias", "reference"):
            body.pop("rates", None)
        body.update(overrides)
        res = self.client.post(self.base + "/rules", body, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        return ModelPricingRule.objects.get(uuid=res.data["data"]["uuid"])

    def _make_span(
        self,
        trace_id: str,
        span_id: str,
        start_ms: int,
        *,
        parent_span_id: str = "",
        obs_type: str = "GENERATION",
        provider: str = "private-route",
        model: str = "my-model",
        input_tokens: int | None = 1000,
        output_tokens: int | None = 1000,
        total_cost: str | None = None,
        agent_uuid: str | None = None,
        space_id: str | None = None,
        extra_attrs: dict | None = None,
    ) -> dict:
        attrs: dict = {"langfuse.observation.type": obs_type}
        if obs_type in {"GENERATION", "EMBEDDING"}:
            attrs["gen_ai.provider.name"] = provider
            attrs["gen_ai.request.model"] = model
            if input_tokens is not None:
                attrs["gen_ai.usage.input_tokens"] = input_tokens
            if output_tokens is not None:
                attrs["gen_ai.usage.output_tokens"] = output_tokens
            if total_cost is not None:
                attrs["gen_ai.usage.total_cost"] = total_cost
        if extra_attrs:
            attrs.update(extra_attrs)
        start_ns = start_ms * 1_000_000
        return {
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": parent_span_id,
            "name": span_id,
            "start_time_unix_nano": str(start_ns),
            "end_time_unix_nano": str(start_ns + 500_000),
            "resource_attributes": {
                "aivision.space.id": str(space_id or self.space.uuid),
                "aivision.agent.id": agent_uuid if agent_uuid is not None else self.agent.uuid,
                "aivision.agent.product": "langfuse",
            },
            "attributes": attrs,
        }

    @staticmethod
    def _context_span(span: dict) -> dict:
        keep_res = {"aivision.space.id", "aivision.agent.id", "aivision.agent.product"}
        keep_attrs = {
            "langfuse.observation.type",
            "gen_ai.span.kind",
            "openinference.span.kind",
            "gen_ai.operation.name",
            "aivision.normalization.sources",
            "agentic.decision.type",
            "agentic.decision.model",
            "gen_ai.request.model",
            "gen_ai.response.model",
            "langfuse.observation.model.name",
            "llm.model_name",
            "gen_ai.usage.input_tokens",
            "gen_ai.usage.output_tokens",
            "gen_ai.usage.total_tokens",
        }
        return {
            "trace_id": span["trace_id"],
            "span_id": span["span_id"],
            "parent_span_id": span.get("parent_span_id", ""),
            "start_time_unix_nano": span["start_time_unix_nano"],
            "end_time_unix_nano": span["end_time_unix_nano"],
            "resource_attributes": {
                k: v for k, v in (span.get("resource_attributes") or {}).items() if k in keep_res
            },
            "attributes": {
                k: v for k, v in (span.get("attributes") or {}).items() if k in keep_attrs
            },
        }

    def _raw_window_payload(
        self,
        all_traces: list[tuple[str, list[dict]]],
        *,
        lower: int | None = None,
        upper: int | None = None,
        agent_uuid: str = "",
        agent_product: str = "",
        include_context: bool = True,
    ) -> dict:
        lower = self.win_from if lower is None else lower
        upper = self.win_to if upper is None else upper
        from_ns, to_ns = lower * 1_000_000, upper * 1_000_000
        raw_list = []
        raw_span_count = 0
        ctx_span_count = 0
        for trace_id, spans in all_traces:
            in_win = [s for s in spans if from_ns <= int(s["start_time_unix_nano"]) < to_ns]
            if not in_win:
                continue
            out_win = [
                self._context_span(s)
                for s in spans
                if not (from_ns <= int(s["start_time_unix_nano"]) < to_ns)
            ]
            entry: dict = {"traceId": trace_id, "spans": in_win}
            if include_context:
                entry["contextSpans"] = out_win
                ctx_span_count += len(out_win)
            raw_list.append(entry)
            raw_span_count += len(in_win)
        meta: dict = {
            "from": lower,
            "to": upper,
            "space_id": str(self.space.uuid),
            "user": "",
            "agent_product": agent_product,
            "agent_uuid": agent_uuid,
            "projection_context": projection_context(pricing.get_space_model_prices(self.space)),
            "raw": True,
            "traceCount": len(raw_list),
            "projectedTraceCount": 0,
            "rawTraceCount": len(raw_list),
            "omittedAgentTraceCount": 0,
            "spanCount": raw_span_count,
            "rawSpanCount": raw_span_count,
        }
        if include_context:
            meta["pricingContext"] = "v1"
            meta["contextSpanCount"] = ctx_span_count
        return {
            "supported": True,
            "complete": True,
            "contract": "native-trace-window-v1",
            "rows": [],
            "raw": raw_list,
            "meta": meta,
        }

    def _preview(self, rule_id: str, params: dict | None = None):
        query = {"from": str(self.win_from), "to": str(self.win_to)}
        if params is not None:
            query = params
        return self.client.get(f"{self.base}/rules/{rule_id}/delete-preview", query)

    def test_nov_dec_paired_comparison_exact_numbers_and_single_snapshot(self):
        nov_rule = self._create_rule(
            effectiveFrom="2026-11-01T00:00:00Z",
            rates={"input": "1", "output": "2"},
        )
        dec_rule = self._create_rule(
            effectiveFrom="2026-12-01T00:00:00Z",
            rates={"input": "2", "output": "4"},
        )
        nov_call_ms = _ms("2026-11-15T12:00:00Z")
        dec_call_ms = _ms("2026-12-05T12:00:00Z")
        traces = [
            ("trace-nov", [self._make_span("trace-nov", "s-nov", nov_call_ms)]),
            ("trace-dec", [self._make_span("trace-dec", "s-dec", dec_call_ms)]),
            (
                "trace-other",
                [
                    self._make_span(
                        "trace-other",
                        "s-other",
                        dec_call_ms + 1000,
                        provider="other-provider",
                        model="other-model",
                        total_cost="0.05",
                    )
                ],
            ),
        ]

        # 1) Removing November rule -> Nov call becomes unpriced (price_not_effective), Dec call stays $0.006 -> paired 1/2, delta "0".
        payload = self._raw_window_payload(traces)
        self.get.side_effect = [response(json.dumps(payload).encode())]
        res_nov = self._preview(nov_rule.uuid)
        self.assertEqual(res_nov.status_code, 200, res_nov.data)
        self.get.assert_called_once()
        req_url = self.get.call_args.args[0]
        self.assertTrue(req_url.endswith("/read-model/window"))
        self.assertEqual(self.get.call_args.kwargs["params"]["raw"], "true")
        self.assertEqual(
            self.get.call_args.kwargs["headers"].get("X-AIVision-Pricing-Context"), "1"
        )
        self.assertNotIn("X-AIVision-Pricing-Inventory", self.get.call_args.kwargs["headers"])

        data_nov = res_nov.data["data"]
        self.assertEqual(data_nov["rule"]["uuid"], nov_rule.uuid)
        self.assertEqual(
            data_nov["window"], {"from": self.win_from, "to": self.win_to, "maxDays": 31}
        )
        self.assertEqual(
            data_nov["scope"],
            {"deletionScope": "space", "agentUuid": None, "agentName": None, "agentProduct": None},
        )
        self.assertEqual(
            data_nov["coverage"],
            {
                "telemetryEvaluated": True,
                "complete": True,
                "provider": "signoz",
                "partialReasons": [],
                "unsupportedSources": [],
            },
        )
        self.assertTrue(data_nov["pricingConfigVersion"].startswith("sha256:"))
        self.assertTrue(data_nov["previewToken"])

        imp_nov = data_nov["impact"]
        self.assertEqual(imp_nov["billableCalls"], 2)
        self.assertEqual(imp_nov["affectedCalls"], 1)
        self.assertEqual(imp_nov["unaffectedCalls"], 1)
        self.assertEqual(imp_nov["fallbackCalls"], 0)
        self.assertEqual(imp_nov["newlyUnpricedCalls"], 1)
        self.assertEqual(imp_nov["newlyPricedCalls"], 0)
        self.assertEqual(imp_nov["otherChangedCalls"], 0)
        self.assertEqual(imp_nov["fallbackTargets"], [])
        self.assertEqual(imp_nov["newlyUnpricedReasons"], {"price_not_effective": 1})
        self.assertEqual(imp_nov["firstAffectedAt"], "2026-11-15T12:00:00.000000000Z")
        self.assertEqual(imp_nov["lastAffectedAt"], "2026-11-15T12:00:00.000000000Z")
        self.assertEqual(imp_nov["before"]["knownSubtotal"], "0.009")
        self.assertEqual(imp_nov["after"]["knownSubtotal"], "0.006")
        self.assertEqual(
            imp_nov["paired"],
            {
                "billableCalls": 2,
                "pairedCalls": 1,
                "unpairedBeforeOnlyCalls": 1,
                "unpairedAfterOnlyCalls": 0,
                "unpairedBothCalls": 0,
                "currency": "USD",
                "additive": True,
                "ownershipReason": None,
                "beforeSubtotal": "0.006",
                "afterSubtotal": "0.006",
                "delta": "0",
            },
        )
        self.assertEqual(data_nov["overall"]["paired"]["billableCalls"], 3)
        self.assertEqual(data_nov["overall"]["paired"]["pairedCalls"], 2)
        self.assertEqual(data_nov["overall"]["paired"]["beforeSubtotal"], "0.056")
        self.assertEqual(data_nov["overall"]["paired"]["afterSubtotal"], "0.056")
        self.assertEqual(data_nov["overall"]["paired"]["delta"], "0")
        self.assertEqual(len(data_nov["agents"]), 1)
        self.assertEqual(data_nov["agents"][0]["agentUuid"], self.agent.uuid)
        self.assertEqual(data_nov["agents"][0]["pairedCalls"], 1)
        self.assertEqual(data_nov["agents"][0]["pairedDelta"], "0")

        # 2) Removing December rule -> Dec call falls back from $0.006 to $0.003 -> paired 2/2, delta "-0.003".
        self.get.reset_mock()
        self.get.side_effect = [response(json.dumps(payload).encode())]
        res_dec = self._preview(dec_rule.uuid)
        self.assertEqual(res_dec.status_code, 200, res_dec.data)
        self.get.assert_called_once()

        imp_dec = res_dec.data["data"]["impact"]
        self.assertEqual(imp_dec["billableCalls"], 2)
        self.assertEqual(imp_dec["affectedCalls"], 1)
        self.assertEqual(imp_dec["unaffectedCalls"], 1)
        self.assertEqual(imp_dec["fallbackCalls"], 1)
        self.assertEqual(imp_dec["newlyUnpricedCalls"], 0)
        self.assertEqual(imp_dec["newlyPricedCalls"], 0)
        self.assertEqual(imp_dec["otherChangedCalls"], 0)
        self.assertEqual(
            imp_dec["fallbackTargets"],
            [
                {
                    "pricingSource": "manual",
                    "version": nov_rule.uuid,
                    "effectiveFrom": nov_rule.effective_from.isoformat(),
                    "calls": 1,
                }
            ],
        )
        self.assertEqual(imp_dec["newlyUnpricedReasons"], {})
        self.assertEqual(imp_dec["firstAffectedAt"], "2026-12-05T12:00:00.000000000Z")
        self.assertEqual(imp_dec["lastAffectedAt"], "2026-12-05T12:00:00.000000000Z")
        self.assertEqual(
            imp_dec["paired"],
            {
                "billableCalls": 2,
                "pairedCalls": 2,
                "unpairedBeforeOnlyCalls": 0,
                "unpairedAfterOnlyCalls": 0,
                "unpairedBothCalls": 0,
                "currency": "USD",
                "additive": True,
                "ownershipReason": None,
                "beforeSubtotal": "0.009",
                "afterSubtotal": "0.006",
                "delta": "-0.003",
            },
        )
        self.assertEqual(res_dec.data["data"]["overall"]["paired"]["delta"], "-0.003")
        self.assertEqual(res_dec.data["data"]["agents"][0]["pairedCalls"], 2)
        self.assertEqual(res_dec.data["data"]["agents"][0]["pairedDelta"], "-0.003")

    def test_conditional_manual_tariff_repricing_paired_delta_and_missing_condition(self):
        older_tariff = {
            "currency": "USD",
            "rates": {"images": {"price": "1", "per": "1"}},
            "overrides": [
                {
                    "when": {"dimensions": {"quality": "hd"}},
                    "rates": {"images": {"price": "3", "per": "1"}},
                }
            ],
        }
        newer_flat_tariff = {
            "currency": "USD",
            "rates": {"images": {"price": "2", "per": "1"}},
        }
        older_rule = self._create_rule(
            provider="img-supplier",
            model="img-v1",
            effectiveFrom="2026-11-01T00:00:00Z",
            tariff=older_tariff,
        )
        del_body = {
            "provider": "img-supplier",
            "model": "img-v1",
            "kind": "manual",
            "effectiveFrom": "2026-12-01T00:00:00Z",
            "tariff": newer_flat_tariff,
        }
        res_create = self.client.post(self.base + "/rules", del_body, format="json")
        self.assertEqual(res_create.status_code, 200, res_create.data)
        flat_rule = ModelPricingRule.objects.get(uuid=res_create.data["data"]["uuid"])

        t0 = _ms("2026-12-05T10:00:00Z")
        base_extra = {
            "gen_ai.operation.name": "image_generation",
            "aivision.billing.mode": "pay_as_you_go",
            "aivision.billing.usage": json.dumps({"images": 1}),
        }
        traces = [
            (
                "trace-img",
                [
                    self._make_span(
                        "trace-img",
                        "img-hd",
                        t0,
                        provider="img-supplier",
                        model="img-v1",
                        input_tokens=None,
                        output_tokens=None,
                        extra_attrs={
                            **base_extra,
                            "aivision.billing.dimensions": json.dumps({"quality": "hd"}),
                        },
                    ),
                    self._make_span(
                        "trace-img",
                        "img-sd",
                        t0 + 1000,
                        provider="img-supplier",
                        model="img-v1",
                        input_tokens=None,
                        output_tokens=None,
                        extra_attrs={
                            **base_extra,
                            "aivision.billing.dimensions": json.dumps({"quality": "sd"}),
                        },
                    ),
                    self._make_span(
                        "trace-img",
                        "img-missing",
                        t0 + 2000,
                        provider="img-supplier",
                        model="img-v1",
                        input_tokens=None,
                        output_tokens=None,
                        extra_attrs=base_extra,
                    ),
                ],
            )
        ]

        payload = self._raw_window_payload(traces)
        self.get.side_effect = [response(json.dumps(payload).encode())]
        res = self._preview(flat_rule.uuid)
        self.assertEqual(res.status_code, 200, res.data)

        imp = res.data["data"]["impact"]
        self.assertEqual(imp["billableCalls"], 3)
        self.assertEqual(imp["affectedCalls"], 3)
        self.assertEqual(imp["unaffectedCalls"], 0)
        self.assertEqual(imp["fallbackCalls"], 2)
        self.assertEqual(imp["newlyUnpricedCalls"], 1)
        self.assertEqual(imp["newlyPricedCalls"], 0)
        self.assertEqual(imp["otherChangedCalls"], 0)
        self.assertEqual(imp["newlyUnpricedReasons"], {"tariff_condition_missing": 1})
        self.assertEqual(
            imp["fallbackTargets"],
            [
                {
                    "pricingSource": "manual",
                    "version": older_rule.uuid,
                    "effectiveFrom": older_rule.effective_from.isoformat(),
                    "calls": 2,
                }
            ],
        )
        self.assertEqual(
            imp["paired"],
            {
                "billableCalls": 3,
                "pairedCalls": 2,
                "unpairedBeforeOnlyCalls": 1,
                "unpairedAfterOnlyCalls": 0,
                "unpairedBothCalls": 0,
                "currency": "USD",
                "additive": True,
                "ownershipReason": None,
                "beforeSubtotal": "4",
                "afterSubtotal": "4",
                "delta": "0",
            },
        )

    def test_reported_charges_including_zero_unaffected_and_subscription_marker_deletion(self):
        pricing.store_catalog(pricing_tests.catalog(rate=1))
        manual_rule = self._create_rule(
            provider="openai",
            model="same",
            effectiveFrom="2026-11-01T00:00:00Z",
            rates={"input": "10", "output": "20"},
        )
        t0 = _ms("2026-11-20T00:00:00Z")
        traces = [
            (
                "trace-rep",
                [
                    self._make_span(
                        "trace-rep",
                        "rep-zero",
                        t0,
                        provider="openai",
                        model="same",
                        total_cost="0",
                    ),
                    self._make_span(
                        "trace-rep",
                        "rep-paid",
                        t0 + 1000,
                        provider="openai",
                        model="same",
                        total_cost="0.05",
                    ),
                    self._make_span(
                        "trace-rep",
                        "rep-settlement",
                        t0 + 2000,
                        provider="openai",
                        model="same",
                        extra_attrs={
                            "aivision.billing.mode": "pay_as_you_go",
                            "aivision.billing.cost": json.dumps(
                                {"currency": "USD", "total": "0.02"}
                            ),
                        },
                    ),
                    self._make_span(
                        "trace-rep",
                        "est-call",
                        t0 + 3000,
                        provider="openai",
                        model="same",
                    ),
                ],
            )
        ]
        self.get.side_effect = [response(json.dumps(self._raw_window_payload(traces)).encode())]
        res = self._preview(manual_rule.uuid)
        self.assertEqual(res.status_code, 200, res.data)
        imp = res.data["data"]["impact"]
        self.assertEqual(imp["billableCalls"], 4)
        self.assertEqual(imp["unaffectedCalls"], 3)
        self.assertEqual(imp["affectedCalls"], 1)
        self.assertEqual(imp["fallbackCalls"], 1)
        # Before: est = 0.03, reported = 0 + 0.05 + 0.02 = 0.07 -> total 0.10.
        # After: est falls back to catalog (input=1, output=0 -> 0.001) -> total 0.071 -> delta -0.029.
        self.assertEqual(imp["paired"]["pairedCalls"], 4)
        self.assertEqual(imp["paired"]["beforeSubtotal"], "0.1")
        self.assertEqual(imp["paired"]["afterSubtotal"], "0.071")
        self.assertEqual(imp["paired"]["delta"], "-0.029")
        self.assertEqual(imp["fallbackTargets"][0]["pricingSource"], "catalog")

        # Now add a subscription marker on ("openai", "same") and preview deleting it.
        sub_res = self.client.post(
            self.base + "/rules",
            {
                "provider": "openai",
                "model": "same",
                "kind": "subscription",
                "effectiveFrom": "2026-11-01T00:00:00Z",
            },
            format="json",
        )
        self.assertEqual(sub_res.status_code, 200, sub_res.data)
        sub_rule = ModelPricingRule.objects.get(uuid=sub_res.data["data"]["uuid"])

        sub_traces = [
            (
                "trace-sub",
                [
                    # No billing mode -> before: subscription_billing (None); after: manual ($0.03) -> newlyPricedCalls
                    self._make_span(
                        "trace-sub", "sub-implicit", t0, provider="openai", model="same"
                    ),
                    # SDK reported 0 masked by subscription -> after: reported "0" -> newlyPricedCalls
                    self._make_span(
                        "trace-sub",
                        "sub-sdk-zero",
                        t0 + 1000,
                        provider="openai",
                        model="same",
                        total_cost="0",
                    ),
                    # Explicit billing.mode=subscription -> remains subscription_billing, pricingVersion changes -> otherChangedCalls
                    self._make_span(
                        "trace-sub",
                        "sub-explicit",
                        t0 + 2000,
                        provider="openai",
                        model="same",
                        extra_attrs={"aivision.billing.mode": "subscription"},
                    ),
                ],
            )
        ]
        self.get.side_effect = [
            response(json.dumps(self._raw_window_payload(sub_traces)).encode())
        ]
        res_sub = self._preview(sub_rule.uuid)
        self.assertEqual(res_sub.status_code, 200, res_sub.data)
        imp_sub = res_sub.data["data"]["impact"]
        self.assertEqual(imp_sub["billableCalls"], 3)
        self.assertEqual(imp_sub["affectedCalls"], 3)
        self.assertEqual(imp_sub["newlyPricedCalls"], 2)
        self.assertEqual(imp_sub["otherChangedCalls"], 1)
        self.assertEqual(imp_sub["fallbackCalls"], 0)
        self.assertEqual(imp_sub["newlyUnpricedCalls"], 0)
        self.assertEqual(imp_sub["paired"]["pairedCalls"], 0)
        self.assertEqual(imp_sub["paired"]["unpairedAfterOnlyCalls"], 2)
        self.assertEqual(imp_sub["paired"]["unpairedBothCalls"], 1)
        self.assertIsNone(imp_sub["paired"]["delta"])

        # Legacy placeholder identity subscription rule matches exact raw (provider, model).
        legacy_sub = ModelPricingRule.objects.create(
            space=self.space,
            creator=self.users[0],
            provider="unknown",
            model="legacy-model",
            kind="subscription",
            effective_from=sub_rule.effective_from,
            rates={},
        )
        legacy_traces = [
            (
                "trace-legacy-sub",
                [
                    self._make_span(
                        "trace-legacy-sub",
                        "s-leg",
                        t0,
                        provider="unknown",
                        model="legacy-model",
                    )
                ],
            )
        ]
        self.get.side_effect = [
            response(json.dumps(self._raw_window_payload(legacy_traces)).encode())
        ]
        res_leg = self._preview(legacy_sub.uuid)
        self.assertEqual(res_leg.status_code, 200, res_leg.data)
        self.assertEqual(res_leg.data["data"]["impact"]["billableCalls"], 1)
        self.assertEqual(res_leg.data["data"]["impact"]["affectedCalls"], 1)
        self.assertEqual(res_leg.data["data"]["impact"]["otherChangedCalls"], 1)

    def test_nested_overlap_cross_window_context_and_older_signoz_unverified_boundary(self):
        rule = self._create_rule(
            effectiveFrom="2026-11-01T00:00:00Z", rates={"input": "2", "output": "4"}
        )
        t0 = _ms("2026-11-20T00:00:00Z")

        # 1) In-window nested overlap -> additive=False, delta=None, non_additive_ownership.
        nested_traces = [
            (
                "trace-nested",
                [
                    self._make_span("trace-nested", "parent", t0),
                    self._make_span("trace-nested", "child", t0 + 1000, parent_span_id="parent"),
                ],
            )
        ]
        self.get.side_effect = [
            response(json.dumps(self._raw_window_payload(nested_traces)).encode())
        ]
        res_nested = self._preview(rule.uuid)
        self.assertEqual(res_nested.status_code, 200, res_nested.data)
        data_nested = res_nested.data["data"]
        self.assertFalse(data_nested["coverage"]["complete"])
        self.assertEqual(data_nested["coverage"]["partialReasons"], ["non_additive_ownership"])
        self.assertFalse(data_nested["impact"]["paired"]["additive"])
        self.assertIsNone(data_nested["impact"]["paired"]["ownershipReason"])
        self.assertIsNone(data_nested["impact"]["paired"]["delta"])
        self.assertIsNone(data_nested["impact"]["paired"]["beforeSubtotal"])
        self.assertIsNone(data_nested["impact"]["paired"]["afterSubtotal"])
        self.assertFalse(data_nested["agents"][0]["additive"])
        self.assertIsNone(data_nested["agents"][0]["pairedDelta"])

        # 2) Cross-window parent in contextSpans overlapping in-window child -> additive=False, delta=None.
        cross_traces = [
            (
                "trace-cross",
                [
                    self._make_span(
                        "trace-cross",
                        "out-parent",
                        self.win_from - 5000,
                        provider="other-provider",
                        model="parent-model",
                    ),
                    self._make_span(
                        "trace-cross",
                        "in-child",
                        self.win_from + 1000,
                        parent_span_id="out-parent",
                    ),
                ],
            )
        ]
        self.get.side_effect = [
            response(json.dumps(self._raw_window_payload(cross_traces, include_context=True)).encode())
        ]
        res_cross = self._preview(rule.uuid)
        self.assertEqual(res_cross.status_code, 200, res_cross.data)
        data_cross = res_cross.data["data"]
        self.assertEqual(data_cross["impact"]["billableCalls"], 1)
        self.assertFalse(data_cross["impact"]["paired"]["additive"])
        self.assertIsNone(data_cross["impact"]["paired"]["ownershipReason"])
        self.assertIsNone(data_cross["impact"]["paired"]["delta"])
        self.assertFalse(data_cross["coverage"]["complete"])
        self.assertEqual(data_cross["coverage"]["partialReasons"], ["non_additive_ownership"])

        # 3) Older SigNoz omitting pricingContext on /window -> window_boundary_ownership_unverified.
        clean_traces = [("trace-clean", [self._make_span("trace-clean", "s1", t0)])]
        self.get.side_effect = [
            response(
                json.dumps(self._raw_window_payload(clean_traces, include_context=False)).encode()
            )
        ]
        res_old_win = self._preview(rule.uuid)
        self.assertEqual(res_old_win.status_code, 200, res_old_win.data)
        data_old_win = res_old_win.data["data"]
        self.assertFalse(data_old_win["coverage"]["complete"])
        self.assertEqual(
            data_old_win["coverage"]["partialReasons"], ["window_boundary_ownership_unverified"]
        )
        self.assertFalse(data_old_win["impact"]["paired"]["additive"])
        self.assertEqual(
            data_old_win["impact"]["paired"]["ownershipReason"],
            "window_boundary_ownership_unverified",
        )
        self.assertIsNone(data_old_win["impact"]["paired"]["delta"])
        self.assertEqual(
            data_old_win["agents"][0]["ownershipReason"],
            "window_boundary_ownership_unverified",
        )
        self.assertIsNone(data_old_win["agents"][0]["pairedDelta"])

        # 4) Older SigNoz declining /window (supported: false) -> single collect_traces fallback + unverified boundary.
        self.get.side_effect = [
            response(json.dumps({"supported": False, "reason": "window unavailable"}).encode())
        ]
        self.legacy.reset_mock()
        self.legacy.side_effect = None
        self.legacy.return_value = {
            "data": [{"traceId": "trace-clean", "spans": clean_traces[0][1]}],
            "meta": {"complete": True, "totalItems": 1, "from": self.win_from, "to": self.win_to},
        }
        res_fallback = self._preview(rule.uuid)
        self.assertEqual(res_fallback.status_code, 200, res_fallback.data)
        self.legacy.assert_called_once()
        data_fb = res_fallback.data["data"]
        self.assertFalse(data_fb["coverage"]["complete"])
        self.assertEqual(
            data_fb["coverage"]["partialReasons"], ["window_boundary_ownership_unverified"]
        )
        self.assertEqual(
            data_fb["impact"]["paired"]["ownershipReason"],
            "window_boundary_ownership_unverified",
        )
        self.assertIsNone(data_fb["impact"]["paired"]["delta"])

        # 5) Confirmed in-window overlap on collect_traces is NOT relabeled as window_boundary_ownership_unverified.
        self.get.side_effect = [response(b"not found", status=404)]
        self.legacy.reset_mock()
        self.legacy.return_value = {
            "data": [{"traceId": "trace-nested", "spans": nested_traces[0][1]}],
            "meta": {"complete": True, "totalItems": 1, "from": self.win_from, "to": self.win_to},
        }
        res_fb_nested = self._preview(rule.uuid)
        self.assertEqual(res_fb_nested.status_code, 200, res_fb_nested.data)
        self.assertFalse(res_fb_nested.data["data"]["impact"]["paired"]["additive"])
        self.assertIsNone(res_fb_nested.data["data"]["impact"]["paired"]["ownershipReason"])
        self.assertEqual(
            res_fb_nested.data["data"]["coverage"]["partialReasons"], ["non_additive_ownership"]
        )

    def test_signoz_langfuse_agent_mixed_space_external_sources_and_no_signoz_space(self):
        rule = self._create_rule(
            effectiveFrom="2026-11-01T00:00:00Z", rates={"input": "2", "output": "4"}
        )

        # Add an external Langfuse Agent + SpaceDatasourceBinding to make a mixed Space.
        ext_type = AgentTypeConfig.objects.create(
            agent_name="external_langfuse_agent",
            agent_product="langfuse_ext",
            category="CUSTOM",
            setup_mode="LANGFUSE",
            status=1,
        )
        DataSource.objects.create(
            agent_type=ext_type,
            datasource_type="traces",
            source_system="langfuse",
            enabled=1,
            is_default=1,
            config={"endpoint": "http://langfuse.test"},
        )
        ext_agent = create_test_agent(
            space=self.space,
            agent_type=ext_type,
            agent_product="langfuse_ext",
            name="External Langfuse",
            status=1,
        )
        endpoint_cfg = ObservationEndpointConfig.objects.create(
            name="Ext LF",
            base_url="http://langfuse.test",
            tenant_name="tenant",
            backend_type="langfuse",
            status=1,
        )
        obs_project = SpaceObservationProject.objects.create(
            space=self.space,
            endpoint_config=endpoint_cfg,
            tenant_name="tenant",
            status=1,
            provision_status=1,
        )
        SpaceDatasourceBinding.objects.create(
            space_observation_project=obs_project,
            datasource_type="traces",
            source_system="langfuse",
            enabled=1,
            is_default=1,
        )

        t0 = _ms("2026-11-20T00:00:00Z")
        traces = [("trace-1", [self._make_span("trace-1", "s1", t0)])]

        # 1) Space-wide preview in mixed Space: SigNoz evaluated, complete=False, lists unsupportedSources.
        self.get.side_effect = [response(json.dumps(self._raw_window_payload(traces)).encode())]
        res_mixed = self._preview(rule.uuid)
        self.assertEqual(res_mixed.status_code, 200, res_mixed.data)
        data_mixed = res_mixed.data["data"]
        self.assertTrue(data_mixed["coverage"]["telemetryEvaluated"])
        self.assertFalse(data_mixed["coverage"]["complete"])
        self.assertEqual(data_mixed["coverage"]["provider"], "signoz")
        self.assertEqual(data_mixed["coverage"]["partialReasons"], ["unsupported_external_sources"])
        self.assertEqual(
            data_mixed["coverage"]["unsupportedSources"],
            [
                {
                    "sourceSystem": "langfuse",
                    "agentCount": 1,
                    "agents": [
                        {
                            "uuid": ext_agent.uuid,
                            "name": "External Langfuse",
                            "agentProduct": "langfuse_ext",
                        }
                    ],
                    "spaceBinding": True,
                }
            ],
        )
        available = {a["uuid"]: a for a in data_mixed["availableAgents"]}
        self.assertEqual(
            available[self.agent.uuid],
            {
                "uuid": self.agent.uuid,
                "name": "Native Langfuse Agent",
                "agentProduct": "langfuse",
                "sourceSystem": "signoz",
                "supported": True,
            },
        )
        self.assertEqual(
            available[ext_agent.uuid],
            {
                "uuid": ext_agent.uuid,
                "name": "External Langfuse",
                "agentProduct": "langfuse_ext",
                "sourceSystem": "langfuse",
                "supported": False,
            },
        )

        # 2) Inspecting SigNoz-backed langfuse Agent via agent_uuid succeeds!
        self.get.reset_mock()
        self.get.side_effect = [
            response(
                json.dumps(
                    self._raw_window_payload(
                        traces, agent_uuid=self.agent.uuid, agent_product="langfuse"
                    )
                ).encode()
            )
        ]
        res_agent = self._preview(
            rule.uuid,
            {"from": str(self.win_from), "to": str(self.win_to), "agent_uuid": self.agent.uuid},
        )
        self.assertEqual(res_agent.status_code, 200, res_agent.data)
        self.assertEqual(
            res_agent.data["data"]["scope"],
            {
                "deletionScope": "space",
                "agentUuid": self.agent.uuid,
                "agentName": "Native Langfuse Agent",
                "agentProduct": "langfuse",
            },
        )
        self.assertTrue(res_agent.data["data"]["coverage"]["telemetryEvaluated"])
        self.assertEqual(res_agent.data["data"]["impact"]["billableCalls"], 1)

        # 3) Selecting the external Langfuse Agent -> 200, telemetryEvaluated=False, impact=None, valid token, zero SigNoz calls.
        self.get.reset_mock()
        res_ext = self._preview(
            rule.uuid,
            {"from": str(self.win_from), "to": str(self.win_to), "agent_uuid": ext_agent.uuid},
        )
        self.assertEqual(res_ext.status_code, 200, res_ext.data)
        self.get.assert_not_called()
        data_ext = res_ext.data["data"]
        self.assertFalse(data_ext["coverage"]["telemetryEvaluated"])
        self.assertFalse(data_ext["coverage"]["complete"])
        self.assertIsNone(data_ext["coverage"]["provider"])
        self.assertEqual(
            data_ext["coverage"]["partialReasons"], ["unsupported_external_source_selected"]
        )
        self.assertIsNone(data_ext["impact"])
        self.assertIsNone(data_ext["overall"])
        self.assertEqual(data_ext["agents"], [])
        self.assertTrue(data_ext["previewToken"])
        self.assertTrue(data_ext["pricingConfigVersion"].startswith("sha256:"))

        # 4) Space with NO SigNoz configured -> 200, telemetryEvaluated=False, impact=None (never 0), valid token works on DELETE.
        no_signoz_space = Space.objects.create(
            name="No SigNoz", type=2, creator=self.users[0], status=1
        )
        SpaceMember.objects.create(space=no_signoz_space, user=self.users[0], role=1)
        ns_base = f"/api/v1/spaces/{no_signoz_space.uuid}/model-pricing"
        ns_rule_res = self.client.post(
            ns_base + "/rules",
            {
                "provider": "private-route",
                "model": "my-model",
                "kind": "manual",
                "effectiveFrom": "2026-11-01T00:00:00Z",
                "rates": {"input": "1", "output": "2"},
            },
            format="json",
        )
        self.assertEqual(ns_rule_res.status_code, 200, ns_rule_res.data)
        ns_rule_id = ns_rule_res.data["data"]["uuid"]

        self.get.reset_mock()
        res_ns = self.client.get(
            f"{ns_base}/rules/{ns_rule_id}/delete-preview",
            {"from": str(self.win_from), "to": str(self.win_to)},
        )
        self.assertEqual(res_ns.status_code, 200, res_ns.data)
        self.get.assert_not_called()
        data_ns = res_ns.data["data"]
        self.assertFalse(data_ns["coverage"]["telemetryEvaluated"])
        self.assertFalse(data_ns["coverage"]["complete"])
        self.assertIsNone(data_ns["coverage"]["provider"])
        self.assertEqual(data_ns["coverage"]["partialReasons"], ["signoz_not_configured"])
        self.assertIsNone(data_ns["impact"])
        self.assertIsNone(data_ns["overall"])
        self.assertEqual(data_ns["agents"], [])
        token_ns = data_ns["previewToken"]
        self.assertTrue(token_ns)

        # Token from non-evaluated preview can still authorize DELETE cleanly.
        del_ns = self.client.delete(
            f"{ns_base}/rules/{ns_rule_id}",
            headers={PRICING_PREVIEW_TOKEN_HEADER: token_ns},
        )
        self.assertEqual(del_ns.status_code, 200, del_ns.data)
        self.assertFalse(
            ModelPricingRule.objects.filter(uuid=ns_rule_id, gmt_deleted__isnull=True).exists()
        )

    def test_demo_agent_excluded_at_space_scope_and_included_when_selected_and_agent_sorting(self):
        rule = self._create_rule(
            effectiveFrom="2026-11-01T00:00:00Z", rates={"input": "2", "output": "4"}
        )
        second_agent = create_test_agent(
            space=self.space,
            agent_type=self.signoz_type,
            agent_product="langfuse",
            name="Busier Agent",
            status=1,
        )
        demo = create_test_agent(
            uuid=demo_agent_uuid(self.space.uuid),
            space=self.space,
            agent_type=self.signoz_type,
            agent_product="langfuse",
            name="Example Agent",
            metadata={DEMO_METADATA_KEY: {"sample_digest": "fixture"}},
            status=1,
        )
        t0 = _ms("2026-11-20T00:00:00Z")
        traces = [
            ("t-demo", [self._make_span("t-demo", "sd", t0, agent_uuid=demo.uuid)]),
            ("t-a1", [self._make_span("t-a1", "s1", t0 + 1000, agent_uuid=self.agent.uuid)]),
            (
                "t-a2",
                [
                    self._make_span("t-a2", "s2a", t0 + 2000, agent_uuid=second_agent.uuid),
                    self._make_span("t-a2", "s2b", t0 + 3000, agent_uuid=second_agent.uuid),
                ],
            ),
        ]
        self.get.side_effect = [response(json.dumps(self._raw_window_payload(traces)).encode())]
        res = self._preview(rule.uuid)
        self.assertEqual(res.status_code, 200, res.data)
        data = res.data["data"]
        self.assertEqual(data["impact"]["billableCalls"], 3)
        self.assertEqual([a["agentUuid"] for a in data["agents"]], [second_agent.uuid, self.agent.uuid])
        self.assertNotIn(demo.uuid, [a["uuid"] for a in data["availableAgents"]])

        # Explicit agent_uuid=demo.uuid inspects demo spans and includes demo in availableAgents.
        self.get.side_effect = [
            response(
                json.dumps(
                    self._raw_window_payload(
                        [traces[0]], agent_uuid=demo.uuid, agent_product="langfuse"
                    )
                ).encode()
            )
        ]
        res_demo = self._preview(
            rule.uuid,
            {"from": str(self.win_from), "to": str(self.win_to), "agent_uuid": demo.uuid},
        )
        self.assertEqual(res_demo.status_code, 200, res_demo.data)
        self.assertEqual(res_demo.data["data"]["impact"]["billableCalls"], 1)
        self.assertIn(demo.uuid, [a["uuid"] for a in res_demo.data["data"]["availableAgents"]])

    def test_validation_permissions_not_found_readonly_and_cors(self):
        rule = self._create_rule()
        self.assertIn("x-pricing-preview-token", settings.CORS_ALLOW_HEADERS)

        # Window & param validation -> 400
        too_wide_to = self.win_from + 31 * 86400000 + 1
        invalid_cases = [
            {},
            {"from": str(self.win_from)},
            {"to": str(self.win_to)},
            {"from": "2026-11-10T00:00:00", "to": "2026-11-11T00:00:00Z"},  # naive from
            {"from": "2026-11-10T00:00:00Z", "to": "2026-11-11T00:00:00"},  # naive to
            {"from": str(self.win_from), "to": str(self.win_from)},  # from == to
            {"from": str(self.win_to), "to": str(self.win_from)},  # from > to
            {"from": str(self.win_from), "to": str(too_wide_to)},  # > 31 days
            {"from": str(self.win_from), "to": str(self.win_to), "unknown_param": "1"},
            {"from": str(self.win_from), "to": str(self.win_to), "agent_product": "langfuse"},
        ]
        for params in invalid_cases:
            with self.subTest(params=params):
                res = self._preview(rule.uuid, params)
                self.assertEqual(res.status_code, 400, (params, res.data))

        # Permissions: developer & member (MODEL_PRICING_READ only) -> 403, outsider -> 404, anon -> 401
        for user in (self.users[1], self.users[2]):
            self.client.force_authenticate(user)
            self.assertEqual(self._preview(rule.uuid).status_code, 403)
        self.client.force_authenticate(self.users[3])
        self.assertEqual(self._preview(rule.uuid).status_code, 404)
        self.client.force_authenticate(None)
        self.assertEqual(self._preview(rule.uuid).status_code, 401)
        self.client.force_authenticate(self.users[0])

        # Missing rule / rule in another Space / foreign Agent -> disambiguated 404 error_keys.
        res_missing_rule = self._preview("nonexistent-rule-uuid")
        self.assertEqual(res_missing_rule.status_code, 404, res_missing_rule.data)
        self.assertEqual(res_missing_rule.data["data"]["error_key"], "PRICING_RULE_NOT_FOUND")
        other_agent = create_test_agent(
            space=self.other_space, agent_product="langfuse", name="Foreign"
        )
        res_foreign_agent = self._preview(
            rule.uuid,
            {"from": str(self.win_from), "to": str(self.win_to), "agent_uuid": other_agent.uuid},
        )
        self.assertEqual(res_foreign_agent.status_code, 404, res_foreign_agent.data)
        self.assertEqual(res_foreign_agent.data["data"]["error_key"], "AGENT_NOT_FOUND")
        res_missing_agent = self._preview(
            rule.uuid,
            {"from": str(self.win_from), "to": str(self.win_to), "agent_uuid": "missing-agent"},
        )
        self.assertEqual(res_missing_agent.status_code, 404, res_missing_agent.data)
        self.assertEqual(res_missing_agent.data["data"]["error_key"], "AGENT_NOT_FOUND")

        # Read-only guarantee: POST/DELETE rejected (405), GET preview does not alter DB.
        self.assertEqual(
            self.client.post(f"{self.base}/rules/{rule.uuid}/delete-preview", {}, format="json").status_code,
            405,
        )
        self.get.side_effect = [response(json.dumps(self._raw_window_payload([])).encode())]
        ok = self._preview(rule.uuid)
        self.assertEqual(ok.status_code, 200, ok.data)
        rule.refresh_from_db()
        self.assertIsNone(rule.gmt_deleted)
        self.assertEqual(ModelPricingRule.objects.filter(space=self.space, gmt_deleted__isnull=True).count(), 1)

    def test_upstream_capacity_busy_timeout_transport_and_malformed_fail_closed(self):
        rule = self._create_rule()

        # 1) 413 (3036 capacity overflow) -> fail closed, no preview data, no token, no fallback.
        self.get.side_effect = [
            response(
                json.dumps(
                    {
                        "error": {
                            "reason": "window_source_limit",
                            "message": "window exceeds 128 MiB source budget",
                            "limit_bytes": 134217728,
                        }
                    }
                ).encode(),
                status=413,
            )
        ]
        res_413 = self._preview(rule.uuid)
        self.assertEqual(res_413.status_code, 413, res_413.data)
        self.assertEqual(res_413.data["code"], 3036)
        self.assertNotIn("previewToken", res_413.data.get("data") or {})
        self.assertNotIn("impact", res_413.data.get("data") or {})
        self.legacy.assert_not_called()

        # 2) 429 (3037 busy + Retry-After) -> fail closed, Retry-After preserved, no token.
        self.get.side_effect = [
            response(
                json.dumps({"error": {"reason": "query_capacity_busy", "message": "busy"}}).encode(),
                status=429,
                headers={"Retry-After": "7"},
            )
        ]
        res_429 = self._preview(rule.uuid)
        self.assertEqual(res_429.status_code, 429, res_429.data)
        self.assertEqual(res_429.data["code"], 3037)
        self.assertEqual(res_429.headers.get("Retry-After"), "7")
        self.assertNotIn("previewToken", res_429.data.get("data") or {})

        # 3) 504 timeout (direct Timeout + streamed ReadTimeoutError) & 502 upstream (direct ConnectionError + streamed ProtocolError).
        import requests as http_requests

        for direct_err, expected_status in (
            (http_requests.Timeout("connect timed out"), 504),
            (http_requests.ConnectionError("upstream refused"), 502),
        ):
            with self.subTest(direct_err=type(direct_err).__name__):
                self.get.side_effect = direct_err
                res_err = self._preview(rule.uuid)
                self.assertEqual(res_err.status_code, expected_status, res_err.data)
                self.assertEqual(res_err.data["code"], 3035)
                self.assertIsNone(res_err.data.get("data"))

        for err, expected_status in (
            (ReadTimeoutError(None, "/private-endpoint", "timed out"), 504),
            (ProtocolError("upstream reset"), 502),
        ):
            with self.subTest(err=type(err).__name__):
                def _stream(*_args, _err=err, **_kwargs):
                    yield b'{"raw":'
                    raise _err

                wire = response(b"")
                wire.raw = Mock(stream=_stream)
                self.get.side_effect = [wire]
                res_err = self._preview(rule.uuid)
                self.assertEqual(res_err.status_code, expected_status, res_err.data)
                self.assertEqual(res_err.data["code"], 3035)
                self.assertIsNone(res_err.data.get("data"))

        # 4) 422 (3035 malformed snapshot contract) -> fail closed, no token.
        bad_payload = self._raw_window_payload(
            [("trace-1", [self._make_span("trace-1", "s1", _ms("2026-11-20T00:00:00Z"))])]
        )
        bad_payload = deepcopy(bad_payload)
        bad_payload["raw"][0]["spans"][0].pop("attributes")
        self.get.side_effect = [response(json.dumps(bad_payload).encode())]
        res_422 = self._preview(rule.uuid)
        self.assertEqual(res_422.status_code, 422, res_422.data)
        self.assertEqual(res_422.data["code"], 3035)
        self.assertIsNone(res_422.data.get("data"))

        # 5) 422 (3035) when project_observation raises ValueError/TypeError.
        valid_payload = self._raw_window_payload(
            [("trace-1", [self._make_span("trace-1", "s1", _ms("2026-11-20T00:00:00Z"))])]
        )
        self.get.side_effect = [response(json.dumps(valid_payload).encode())]
        with patch(
            "apps.core.services.model_pricing_delete_preview.project_observation",
            side_effect=ValueError("corrupt span timestamp"),
        ):
            res_proj = self._preview(rule.uuid)
        self.assertEqual(res_proj.status_code, 422, res_proj.data)
        self.assertEqual(res_proj.data["code"], 3035)
        self.assertIsNone(res_proj.data.get("data"))

    def test_preview_token_binding_stale_rejection_and_backward_compatibility(self):
        pricing.store_catalog(pricing_tests.catalog(rate=1))
        rule1 = self._create_rule(effectiveFrom="2026-11-01T00:00:00Z")
        rule2 = self._create_rule(effectiveFrom="2026-12-01T00:00:00Z")

        self.get.side_effect = [response(json.dumps(self._raw_window_payload([])).encode())]
        preview1 = self._preview(rule1.uuid)
        self.assertEqual(preview1.status_code, 200, preview1.data)
        token1 = preview1.data["data"]["previewToken"]

        # 1) Wrong rule in same Space -> 409 PRICING_PREVIEW_STALE, rule2 intact.
        res_wrong_rule = self.client.delete(
            f"{self.base}/rules/{rule2.uuid}",
            headers={PRICING_PREVIEW_TOKEN_HEADER: token1},
        )
        self.assertEqual(res_wrong_rule.status_code, 409, res_wrong_rule.data)
        self.assertEqual(res_wrong_rule.data["data"]["error_key"], "PRICING_PREVIEW_STALE")
        self.assertTrue(ModelPricingRule.objects.filter(uuid=rule2.uuid, gmt_deleted__isnull=True).exists())

        # 2) Wrong Space -> 409 PRICING_PREVIEW_STALE, other Space rule intact.
        other_rule = ModelPricingRule.objects.create(
            space=self.other_space,
            creator=self.users[3],
            provider="private-route",
            model="my-model",
            kind="manual",
            effective_from=rule1.effective_from,
            rates={"input": "1", "output": "2"},
        )
        self.client.force_authenticate(self.users[3])
        res_wrong_space = self.client.delete(
            f"/api/v1/spaces/{self.other_space.uuid}/model-pricing/rules/{other_rule.uuid}",
            headers={PRICING_PREVIEW_TOKEN_HEADER: token1},
        )
        self.assertEqual(res_wrong_space.status_code, 409, res_wrong_space.data)
        self.assertEqual(res_wrong_space.data["data"]["error_key"], "PRICING_PREVIEW_STALE")
        self.assertTrue(ModelPricingRule.objects.filter(uuid=other_rule.uuid, gmt_deleted__isnull=True).exists())
        self.client.force_authenticate(self.users[0])

        # 3) Tampered, malformed, empty, or blank header -> 409 PRICING_PREVIEW_STALE, rule1 intact.
        for bad_token in ("", "   ", "not-a-valid-token", token1[:-1] + ("A" if token1[-1] != "A" else "B")):
            with self.subTest(bad_token=bad_token):
                res_bad = self.client.delete(
                    f"{self.base}/rules/{rule1.uuid}",
                    headers={PRICING_PREVIEW_TOKEN_HEADER: bad_token},
                )
                self.assertEqual(res_bad.status_code, 409, res_bad.data)
                self.assertEqual(res_bad.data["data"]["error_key"], "PRICING_PREVIEW_STALE")
                self.assertTrue(ModelPricingRule.objects.filter(uuid=rule1.uuid, gmt_deleted__isnull=True).exists())

        # 4) Rule created after preview -> token1 stale (409).
        rule3 = self._create_rule(effectiveFrom="2026-12-15T00:00:00Z")
        res_after_create = self.client.delete(
            f"{self.base}/rules/{rule1.uuid}",
            headers={PRICING_PREVIEW_TOKEN_HEADER: token1},
        )
        self.assertEqual(res_after_create.status_code, 409, res_after_create.data)
        self.assertEqual(res_after_create.data["data"]["error_key"], "PRICING_PREVIEW_STALE")

        # 5) Refresh preview -> then delete another rule (rule3) without header (backward compatible!) -> token stale (409).
        self.get.side_effect = [response(json.dumps(self._raw_window_payload([])).encode())]
        token1_v2 = self._preview(rule1.uuid).data["data"]["previewToken"]
        del_compat = self.client.delete(f"{self.base}/rules/{rule3.uuid}")
        self.assertEqual(del_compat.status_code, 200, del_compat.data)
        res_after_other_del = self.client.delete(
            f"{self.base}/rules/{rule1.uuid}",
            headers={PRICING_PREVIEW_TOKEN_HEADER: token1_v2},
        )
        self.assertEqual(res_after_other_del.status_code, 409, res_after_other_del.data)
        self.assertEqual(res_after_other_del.data["data"]["error_key"], "PRICING_PREVIEW_STALE")

        # 6) Catalog refresh between preview and delete -> 409 PRICING_PREVIEW_STALE.
        self.get.side_effect = [response(json.dumps(self._raw_window_payload([])).encode())]
        token1_v3 = self._preview(rule1.uuid).data["data"]["previewToken"]
        pricing.store_catalog(pricing_tests.catalog(rate=9))
        res_after_catalog = self.client.delete(
            f"{self.base}/rules/{rule1.uuid}",
            headers={PRICING_PREVIEW_TOKEN_HEADER: token1_v3},
        )
        self.assertEqual(res_after_catalog.status_code, 409, res_after_catalog.data)
        self.assertEqual(res_after_catalog.data["data"]["error_key"], "PRICING_PREVIEW_STALE")

        # 7) Revoked permission after preview -> 403 (NOT 409) and rule intact.
        self.get.side_effect = [response(json.dumps(self._raw_window_payload([])).encode())]
        token1_v4 = self._preview(rule1.uuid).data["data"]["previewToken"]
        SpaceMember.objects.filter(space=self.space, user=self.users[0]).update(role=2)
        res_revoked = self.client.delete(
            f"{self.base}/rules/{rule1.uuid}",
            headers={PRICING_PREVIEW_TOKEN_HEADER: token1_v4},
        )
        self.assertEqual(res_revoked.status_code, 403, res_revoked.data)
        self.assertTrue(ModelPricingRule.objects.filter(uuid=rule1.uuid, gmt_deleted__isnull=True).exists())
        SpaceMember.objects.filter(space=self.space, user=self.users[0]).update(role=1)

        # 8) Valid fresh token succeeds (200) and soft-deletes rule1; repeating DELETE returns 404.
        res_ok = self.client.delete(
            f"{self.base}/rules/{rule1.uuid}",
            headers={PRICING_PREVIEW_TOKEN_HEADER: token1_v4},
        )
        self.assertEqual(res_ok.status_code, 200, res_ok.data)
        self.assertFalse(ModelPricingRule.objects.filter(uuid=rule1.uuid, gmt_deleted__isnull=True).exists())

        res_again = self.client.delete(
            f"{self.base}/rules/{rule1.uuid}",
            headers={PRICING_PREVIEW_TOKEN_HEADER: token1_v4},
        )
        self.assertEqual(res_again.status_code, 404, res_again.data)
        self.assertEqual(res_again.data["data"]["error_key"], "PRICING_RULE_NOT_FOUND")

        # 9) Legacy AIVISION_MODEL_PRICES change invalidates token.
        self.get.side_effect = [response(json.dumps(self._raw_window_payload([])).encode())]
        token2 = self._preview(rule2.uuid).data["data"]["previewToken"]
        with override_settings(
            AIVISION_MODEL_PRICES=[
                {
                    "provider": "legacy",
                    "model": "m1",
                    "input": "1",
                    "output": "2",
                    "unitTokens": 1000000,
                    "version": "v1",
                    "effectiveFrom": "2026-01-01T00:00:00Z",
                }
            ]
        ):
            res_legacy_chg = self.client.delete(
                f"{self.base}/rules/{rule2.uuid}",
                headers={PRICING_PREVIEW_TOKEN_HEADER: token2},
            )
        self.assertEqual(res_legacy_chg.status_code, 409, res_legacy_chg.data)
        self.assertEqual(res_legacy_chg.data["data"]["error_key"], "PRICING_PREVIEW_STALE")

    def test_legacy_price_fallback_not_excluded_and_malformed_legacy_sentinel_and_partial_subtotal(self):
        # 1) Legacy AIVISION_MODEL_PRICES row is preserved in prices_after even if version collides with rule UUID.
        rule = self._create_rule(
            provider="legacy-prov",
            model="legacy-model",
            effectiveFrom="2026-11-01T00:00:00Z",
            rates={"input": "10", "output": "20"},
        )
        t0 = _ms("2026-11-20T00:00:00Z")
        traces = [
            (
                "t-leg",
                [self._make_span("t-leg", "s1", t0, provider="legacy-prov", model="legacy-model")],
            )
        ]
        legacy_prices = [
            {
                "provider": "legacy-prov",
                "model": "legacy-model",
                "input": "1",
                "output": "2",
                "unitTokens": 1000000,
                "version": rule.uuid,
                "effectiveFrom": "2026-01-01T00:00:00Z",
            }
        ]
        with override_settings(AIVISION_MODEL_PRICES=legacy_prices):
            self.get.side_effect = [response(json.dumps(self._raw_window_payload(traces)).encode())]
            # Also exercise aware ISO timestamp query params with timezone offset.
            res = self._preview(
                rule.uuid,
                {
                    "from": "2026-11-10T08:00:00+08:00",
                    "to": "2026-12-10T00:00:00Z",
                },
            )
        self.assertEqual(res.status_code, 200, res.data)
        imp = res.data["data"]["impact"]
        self.assertEqual(imp["fallbackCalls"], 1)
        # Before: manual (10+20)/1000 = 0.03; After: legacy (1+2)/1000 = 0.003; delta = -0.027
        self.assertEqual(imp["paired"]["beforeSubtotal"], "0.03")
        self.assertEqual(imp["paired"]["afterSubtotal"], "0.003")
        self.assertEqual(imp["paired"]["delta"], "-0.027")

        # 2) Malformed AIVISION_MODEL_PRICES keeps invalid_price_configuration (never falls back to catalog).
        pricing.store_catalog(pricing_tests.catalog(rate=1))
        cat_rule = self._create_rule(
            provider="openai",
            model="same",
            effectiveFrom="2026-11-01T00:00:00Z",
            rates={"input": "5", "output": "5"},
        )
        cat_traces = [
            ("t-bad", [self._make_span("t-bad", "s1", t0, provider="openai", model="same")])
        ]
        with override_settings(AIVISION_MODEL_PRICES="not-a-list"):
            self.get.side_effect = [response(json.dumps(self._raw_window_payload(cat_traces)).encode())]
            res_bad = self._preview(cat_rule.uuid)
        self.assertEqual(res_bad.status_code, 200, res_bad.data)
        self.assertEqual(res_bad.data["data"]["impact"]["before"]["unknownReasons"], {"invalid_price_configuration": 1})
        self.assertEqual(res_bad.data["data"]["impact"]["after"]["unknownReasons"], {"invalid_price_configuration": 1})
        self.assertEqual(res_bad.data["data"]["impact"]["paired"]["pairedCalls"], 0)
        self.assertEqual(res_bad.data["data"]["impact"]["paired"]["unpairedBothCalls"], 1)

        # 3) Partial knownSubtotal only (total=None) does NOT qualify for pairedCalls; change counted in otherChangedCalls.
        partial_old = self._create_rule(
            provider="partial-prov",
            model="partial-model",
            effectiveFrom="2026-11-01T00:00:00Z",
            tariff={
                "currency": "USD",
                "rates": {"images": {"price": "1", "per": "1"}},
            },
        )
        partial_new = self._create_rule(
            provider="partial-prov",
            model="partial-model",
            effectiveFrom="2026-12-01T00:00:00Z",
            tariff={
                "currency": "USD",
                "rates": {"images": {"price": "2", "per": "1"}},
            },
        )
        partial_traces = [
            (
                "t-part",
                [
                    self._make_span(
                        "t-part",
                        "s-part",
                        _ms("2026-12-05T00:00:00Z"),
                        provider="partial-prov",
                        model="partial-model",
                        input_tokens=1000,  # unpriced meter -> partial knownSubtotal only, total=None
                        output_tokens=None,
                        extra_attrs={
                            "gen_ai.operation.name": "image_generation",
                            "aivision.billing.mode": "pay_as_you_go",
                            "aivision.billing.usage": json.dumps({"images": 1}),
                        },
                    )
                ],
            )
        ]
        self.get.side_effect = [
            response(json.dumps(self._raw_window_payload(partial_traces)).encode())
        ]
        res_part = self._preview(partial_new.uuid)
        self.assertEqual(res_part.status_code, 200, res_part.data)
        imp_part = res_part.data["data"]["impact"]
        self.assertEqual(partial_old.provider, "partial-prov")
        self.assertEqual(imp_part["before"]["knownSubtotal"], "2")
        self.assertEqual(imp_part["after"]["knownSubtotal"], "1")
        self.assertEqual(imp_part["affectedCalls"], 1)
        self.assertEqual(imp_part["otherChangedCalls"], 1)
        self.assertEqual(imp_part["fallbackCalls"], 0)
        self.assertEqual(imp_part["paired"]["pairedCalls"], 0)
        self.assertEqual(imp_part["paired"]["unpairedBothCalls"], 1)
        self.assertIsNone(imp_part["paired"]["delta"])

    def test_empty_request_model_falls_back_to_langfuse_observation_model_in_impact_and_agents(self):
        rule = self._create_rule(
            provider="supplier-a",
            model="atlas-v1",
            effectiveFrom="2026-11-01T00:00:00Z",
            rates={"input": "500", "output": "500"},
        )
        t0 = _ms("2026-11-20T00:00:00Z")
        span = self._make_span(
            "trace-empty-req-model",
            "span-fallback-model",
            t0,
            provider="supplier-a",
            model="",
            input_tokens=1000,
            output_tokens=1000,
            extra_attrs={"langfuse.observation.model.name": "atlas-v1"},
        )
        traces = [("trace-empty-req-model", [span])]
        self.get.side_effect = [response(json.dumps(self._raw_window_payload(traces)).encode())]
        res = self._preview(rule.uuid)
        self.assertEqual(res.status_code, 200, res.data)

        data = res.data["data"]
        imp = data["impact"]
        self.assertEqual(imp["billableCalls"], 1)
        self.assertEqual(imp["affectedCalls"], 1)
        self.assertEqual(imp["newlyUnpricedCalls"], 1)
        self.assertEqual(imp["newlyUnpricedReasons"], {"price_not_configured": 1})
        self.assertEqual(imp["before"]["knownSubtotal"], "1")
        self.assertIsNone(imp["after"]["knownSubtotal"])
        self.assertEqual(data["overall"]["before"]["knownSubtotal"], "1")
        self.assertIsNone(data["overall"]["after"]["knownSubtotal"])
        self.assertEqual(len(data["agents"]), 1)
        self.assertEqual(data["agents"][0]["agentUuid"], self.agent.uuid)
        self.assertEqual(data["agents"][0]["billableCalls"], 1)
        self.assertEqual(data["agents"][0]["affectedCalls"], 1)
        self.assertEqual(data["agents"][0]["newlyUnpricedCalls"], 1)

    def test_legacy_space_observation_project_without_binding_flags_external_langfuse(self):
        rule = self._create_rule(
            effectiveFrom="2026-11-01T00:00:00Z", rates={"input": "2", "output": "4"}
        )
        endpoint_cfg = ObservationEndpointConfig.objects.create(
            name="Legacy LF Endpoint",
            base_url="http://legacy-langfuse.test",
            tenant_name="tenant",
            backend_type="langfuse",
            status=1,
        )
        obs_project = SpaceObservationProject.objects.create(
            space=self.space,
            endpoint_config=endpoint_cfg,
            tenant_name="tenant",
            status=1,
            provision_status=1,
        )
        SpaceObservationCredential.objects.create(
            space_observation_project=obs_project,
            scope="READ",
            public_key="pk-lf-legacy-read",
            secret_hash="hash-fixture",
            secret_ciphertext="ciphertext-fixture",
            status=1,
        )
        self.assertFalse(SpaceDatasourceBinding.objects.filter(space_observation_project=obs_project).exists())

        t0 = _ms("2026-11-20T00:00:00Z")
        traces = [("trace-legacy-space", [self._make_span("trace-legacy-space", "s1", t0)])]
        self.get.side_effect = [response(json.dumps(self._raw_window_payload(traces)).encode())]
        res = self._preview(rule.uuid)
        self.assertEqual(res.status_code, 200, res.data)

        cov = res.data["data"]["coverage"]
        self.assertTrue(cov["telemetryEvaluated"])
        self.assertFalse(cov["complete"])
        self.assertEqual(cov["provider"], "signoz")
        self.assertEqual(cov["partialReasons"], ["unsupported_external_sources"])
        self.assertEqual(
            cov["unsupportedSources"],
            [
                {
                    "sourceSystem": "langfuse",
                    "agentCount": 0,
                    "agents": [],
                    "spaceBinding": True,
                }
            ],
        )

    def test_delete_404_and_409_leave_empty_catalog_state_untouched(self):
        ModelPricingCatalogState.objects.all().delete()
        rule = self._create_rule()
        self.assertEqual(ModelPricingCatalogState.objects.count(), 0)

        res_409 = self.client.delete(
            f"{self.base}/rules/{rule.uuid}",
            headers={PRICING_PREVIEW_TOKEN_HEADER: "stale-or-invalid-token"},
        )
        self.assertEqual(res_409.status_code, 409, res_409.data)
        self.assertEqual(res_409.data["data"]["error_key"], "PRICING_PREVIEW_STALE")
        self.assertEqual(ModelPricingCatalogState.objects.count(), 0)

        res_404 = self.client.delete(
            f"{self.base}/rules/nonexistent-rule-uuid",
            headers={PRICING_PREVIEW_TOKEN_HEADER: "stale-or-invalid-token"},
        )
        self.assertEqual(res_404.status_code, 404, res_404.data)
        self.assertEqual(res_404.data["data"]["error_key"], "PRICING_RULE_NOT_FOUND")
        self.assertEqual(ModelPricingCatalogState.objects.count(), 0)


@override_settings(AIVISION_MODEL_PRICES=[])
class ModelPricingDeleteCatalogConcurrencyTests(TransactionTestCase):
    def _setup_space_and_rule(self, catalog_rate=1):
        user = User.objects.create(
            name="race-admin",
            email="race-admin@example.com",
            normalized_email="race-admin@example.com",
            status=1,
        )
        space = Space.objects.create(name="Race Space", type=2, creator=user, status=1)
        SpaceMember.objects.create(space=space, user=user, role=1)
        pricing.store_catalog(pricing_tests.catalog(rate=catalog_rate))
        client = APIClient()
        client.force_authenticate(user)
        base = f"/api/v1/spaces/{space.uuid}/model-pricing"
        rule_res = client.post(
            base + "/rules",
            {
                "provider": "private-route",
                "model": "my-model",
                "kind": "manual",
                "effectiveFrom": "2026-11-01T00:00:00Z",
                "rates": {"input": "1", "output": "2"},
            },
            format="json",
        )
        self.assertEqual(rule_res.status_code, 200, rule_res.data)
        rule_uuid = rule_res.data["data"]["uuid"]
        preview = client.get(
            f"{base}/rules/{rule_uuid}/delete-preview",
            {"from": str(_ms("2026-11-10T00:00:00Z")), "to": str(_ms("2026-12-10T00:00:00Z"))},
        )
        self.assertEqual(preview.status_code, 200, preview.data)
        return user, space, rule_uuid, preview.data["data"]["previewToken"]

    def test_delete_acquires_space_lock_before_catalog_state_and_rule_locks_outside_precheck(self):
        from django.db import connection

        from apps.core.views import model_pricing as pricing_views

        user, space, rule_uuid, token = self._setup_space_and_rule(catalog_rate=1)
        events: list[str] = []
        orig_context = pricing_views._context
        orig_space_sfu = Space.objects.select_for_update
        orig_catalog_sfu = ModelPricingCatalogState.objects.select_for_update
        orig_rule_sfu = ModelPricingRule.objects.select_for_update
        orig_require_perm = pricing_views.require_space_permission

        def track_context(*args, **kwargs):
            self.assertFalse(connection.in_atomic_block)
            events.append("precheck")
            return orig_context(*args, **kwargs)

        def track_space(*args, **kwargs):
            self.assertTrue(connection.in_atomic_block)
            events.append("Space")
            return orig_space_sfu(*args, **kwargs)

        def track_require_perm(*args, **kwargs):
            if kwargs.get("lock"):
                self.assertTrue(connection.in_atomic_block)
                events.append("SpaceMember")
            return orig_require_perm(*args, **kwargs)

        def track_catalog(*args, **kwargs):
            self.assertTrue(connection.in_atomic_block)
            events.append("ModelPricingCatalogState")
            return orig_catalog_sfu(*args, **kwargs)

        def track_rule(*args, **kwargs):
            self.assertTrue(connection.in_atomic_block)
            events.append("ModelPricingRule")
            return orig_rule_sfu(*args, **kwargs)

        client = APIClient()
        client.force_authenticate(user)
        with (
            patch.object(pricing_views, "_context", side_effect=track_context),
            patch.object(Space.objects, "select_for_update", side_effect=track_space),
            patch.object(pricing_views, "require_space_permission", side_effect=track_require_perm),
            patch.object(
                ModelPricingCatalogState.objects, "select_for_update", side_effect=track_catalog
            ),
            patch.object(ModelPricingRule.objects, "select_for_update", side_effect=track_rule),
        ):
            res = client.delete(
                f"/api/v1/spaces/{space.uuid}/model-pricing/rules/{rule_uuid}",
                headers={PRICING_PREVIEW_TOKEN_HEADER: token},
            )
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(
            events,
            ["precheck", "Space", "SpaceMember", "ModelPricingCatalogState", "ModelPricingRule"],
        )

    def test_concurrent_rule_creation_and_delete_serialize_cleanly(self):
        from contextlib import ExitStack
        from threading import Lock, local

        from django.db import connection

        user, space, rule_uuid, token = self._setup_space_and_rule(catalog_rate=1)
        barrier = Barrier(2, timeout=10)
        use_emulated_row_locks = not connection.features.has_select_for_update
        space_row_lock = Lock()
        held = local()

        def acquire_space():
            if not getattr(held, "locked", False):
                space_row_lock.acquire()
                held.locked = True

        def release_space():
            if getattr(held, "locked", False):
                held.locked = False
                space_row_lock.release()

        orig_space_sfu = Space.objects.select_for_update

        def locked_space_sfu(*args, **kwargs):
            acquire_space()
            return orig_space_sfu(*args, **kwargs)

        def run_create():
            try:
                client = APIClient()
                client.force_authenticate(user)
                barrier.wait()
                return client.post(
                    f"/api/v1/spaces/{space.uuid}/model-pricing/rules",
                    {
                        "provider": "private-route",
                        "model": "my-model",
                        "kind": "manual",
                        "effectiveFrom": "2026-12-01T00:00:00Z",
                        "rates": {"input": "3", "output": "6"},
                    },
                    format="json",
                )
            finally:
                release_space()
                connections.close_all()

        def run_delete():
            try:
                client = APIClient()
                client.force_authenticate(user)
                barrier.wait()
                return client.delete(
                    f"/api/v1/spaces/{space.uuid}/model-pricing/rules/{rule_uuid}",
                    headers={PRICING_PREVIEW_TOKEN_HEADER: token},
                )
            finally:
                release_space()
                connections.close_all()

        with ExitStack() as stack:
            if use_emulated_row_locks:
                stack.enter_context(
                    patch.object(Space.objects, "select_for_update", side_effect=locked_space_sfu)
                )
            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_create = pool.submit(run_create)
                fut_delete = pool.submit(run_delete)
                create_res = fut_create.result(timeout=15)
                delete_res = fut_delete.result(timeout=15)

        self.assertEqual(create_res.status_code, 200, create_res.data)
        target_active = ModelPricingRule.objects.filter(
            uuid=rule_uuid, gmt_deleted__isnull=True
        ).exists()
        created_active = ModelPricingRule.objects.filter(
            uuid=create_res.data["data"]["uuid"], gmt_deleted__isnull=True
        ).exists()
        self.assertTrue(created_active)
        if delete_res.status_code == 200:
            self.assertFalse(target_active)
        else:
            self.assertEqual(delete_res.status_code, 409, delete_res.data)
            self.assertEqual(delete_res.data["data"]["error_key"], "PRICING_PREVIEW_STALE")
            self.assertTrue(target_active)

    def test_coordinated_catalog_commit_before_catalog_lock_rejects_stale_delete(self):
        from threading import current_thread

        user, space, rule_uuid, token = self._setup_space_and_rule(catalog_rate=1)
        delete_acquired_space = Event()
        catalog_committed = Event()
        delete_thread_id: list[int] = []
        orig_space_sfu = Space.objects.select_for_update
        orig_catalog_sfu = ModelPricingCatalogState.objects.select_for_update

        def mark_space_locked(*args, **kwargs):
            delete_thread_id.append(current_thread().ident)
            qs = orig_space_sfu(*args, **kwargs)
            delete_acquired_space.set()
            return qs

        def pause_delete_before_catalog_lock(*args, **kwargs):
            if delete_thread_id and current_thread().ident == delete_thread_id[0]:
                self.assertTrue(catalog_committed.wait(timeout=10))
            return orig_catalog_sfu(*args, **kwargs)

        def run_delete():
            try:
                client = APIClient()
                client.force_authenticate(user)
                return client.delete(
                    f"/api/v1/spaces/{space.uuid}/model-pricing/rules/{rule_uuid}",
                    headers={PRICING_PREVIEW_TOKEN_HEADER: token},
                )
            finally:
                connections.close_all()

        def run_catalog_refresh():
            try:
                self.assertTrue(delete_acquired_space.wait(timeout=10))
                pricing.store_catalog(pricing_tests.catalog(rate=9))
                catalog_committed.set()
            finally:
                connections.close_all()

        with (
            patch.object(Space.objects, "select_for_update", side_effect=mark_space_locked),
            patch.object(
                ModelPricingCatalogState.objects,
                "select_for_update",
                side_effect=pause_delete_before_catalog_lock,
            ),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            fut_delete = pool.submit(run_delete)
            fut_catalog = pool.submit(run_catalog_refresh)
            fut_catalog.result(timeout=15)
            res = fut_delete.result(timeout=15)

        self.assertEqual(res.status_code, 409, res.data)
        self.assertEqual(res.data["data"]["error_key"], "PRICING_PREVIEW_STALE")
        self.assertTrue(
            ModelPricingRule.objects.filter(uuid=rule_uuid, gmt_deleted__isnull=True).exists()
        )

    def test_concurrent_catalog_refresh_and_delete_serialize_cleanly_without_deadlock(self):
        from contextlib import ExitStack
        from threading import Lock, local

        from django.db import connection

        user, space, rule_uuid, token = self._setup_space_and_rule(catalog_rate=1)
        old_version = compute_pricing_config_version(space)
        barrier = Barrier(2, timeout=10)

        # On databases without native SELECT ... FOR UPDATE (SQLite tests),
        # emulate per-table row locks in the exact acquisition order issued by
        # select_for_update() so a lock-order inversion would still deadlock
        # while avoiding SQLite shared-cache table-lock OperationalErrors.
        use_emulated_row_locks = not connection.features.has_select_for_update
        space_row_lock = Lock()
        catalog_row_lock = Lock()
        held = local()

        def acquire(lock):
            locks = getattr(held, "locks", None)
            if locks is None:
                locks = []
                held.locks = locks
            if lock not in locks:
                lock.acquire()
                locks.append(lock)

        def release_all():
            locks = getattr(held, "locks", None) or []
            while locks:
                locks.pop().release()

        orig_space_sfu = Space.objects.select_for_update
        orig_catalog_sfu = ModelPricingCatalogState.objects.select_for_update

        def locked_space_sfu(*args, **kwargs):
            acquire(space_row_lock)
            return orig_space_sfu(*args, **kwargs)

        def locked_catalog_sfu(*args, **kwargs):
            acquire(catalog_row_lock)
            return orig_catalog_sfu(*args, **kwargs)

        def run_catalog_refresh():
            try:
                barrier.wait()
                return pricing.store_catalog(pricing_tests.catalog(rate=7))
            finally:
                release_all()
                connections.close_all()

        def run_delete():
            try:
                client = APIClient()
                client.force_authenticate(user)
                barrier.wait()
                return client.delete(
                    f"/api/v1/spaces/{space.uuid}/model-pricing/rules/{rule_uuid}",
                    headers={PRICING_PREVIEW_TOKEN_HEADER: token},
                )
            finally:
                release_all()
                connections.close_all()

        with ExitStack() as stack:
            if use_emulated_row_locks:
                stack.enter_context(
                    patch.object(Space.objects, "select_for_update", side_effect=locked_space_sfu)
                )
                stack.enter_context(
                    patch.object(
                        ModelPricingCatalogState.objects,
                        "select_for_update",
                        side_effect=locked_catalog_sfu,
                    )
                )
            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_catalog = pool.submit(run_catalog_refresh)
                fut_delete = pool.submit(run_delete)
                snapshot = fut_catalog.result(timeout=15)
                res = fut_delete.result(timeout=15)

        self.assertIsNotNone(snapshot)
        self.assertNotEqual(compute_pricing_config_version(space), old_version)
        rule_active = ModelPricingRule.objects.filter(
            uuid=rule_uuid, gmt_deleted__isnull=True
        ).exists()
        if res.status_code == 200:
            self.assertFalse(rule_active)
        else:
            self.assertEqual(res.status_code, 409, res.data)
            self.assertEqual(res.data["data"]["error_key"], "PRICING_PREVIEW_STALE")
            self.assertTrue(rule_active)
