"""Tests for read-only model pricing timeline and effective-rule explanation."""
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import resolve, reverse
from rest_framework.test import APIClient

from apps.core.models import ModelPricingRule, Space, SpaceMember, User
from apps.core.permissions import constants as perm_constants
from apps.core.services import model_pricing as pricing
from apps.core.services.model_pricing_explain import explain_model_price
from apps.core.services.tariffs import normalize_tariff
from apps.core.trace_query.semantics.usage import (
    IndexedModelPrices,
    _price_time,
    normalize_usage,
)


def _catalog_fixture():
    return {
        "openai": {
            "id": "openai",
            "models": {
                "gpt-4o": {
                    "id": "gpt-4o",
                    "name": "GPT-4o",
                    "cost": {"input": "2.5", "output": "10", "cache_read": "1.25"},
                },
                "gpt-tiered": {
                    "id": "gpt-tiered",
                    "name": "GPT Tiered",
                    "cost": {"input": "2", "output": "8", "tiers": [{}]},
                },
                "gpt-unsupported-unit": {
                    "id": "gpt-unsupported-unit",
                    "schema": 2,
                    "cost": {
                        "text": {
                            "input": {"price": "2", "unit": "character"},
                            "output": {"price": "8"},
                        }
                    },
                },
            },
        },
        "supplier-a": {
            "id": "supplier-a",
            "models": {
                "mixed-model": {
                    "id": "mixed-model",
                    "cost": {"input": "2.0", "output": "6.0"},
                },
                "unsupported-cat": {
                    "id": "unsupported-cat",
                    "cost": {"input": "1.5", "output": "4.5", "tiers": [{}]},
                },
            },
        },
    }


class ModelPricingExplainApiTests(TestCase):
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
            name="Pricing Explain", type=2, creator=self.users[0], status=1
        )
        self.other = Space.objects.create(
            name="Other Space", type=2, creator=self.users[3], status=1
        )
        for index, user in enumerate(self.users[:3]):
            SpaceMember.objects.create(space=self.space, user=user, role=index + 1)
        SpaceMember.objects.create(space=self.other, user=self.users[3], role=1)
        self.client = APIClient()
        self.client.force_authenticate(self.users[0])
        self.base = f"/api/v1/spaces/{self.space.uuid}/model-pricing"
        self.explain_url = self.base + "/explain"

    def _create_rule(self, **payload):
        response = self.client.post(self.base + "/rules", payload, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data["data"]

    def _explain(self, **params):
        response = self.client.get(self.explain_url, params)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["code"], 0)
        return response.data["data"]

    def _assert_matches_usage_cost(self, *, provider, model, at, billing_mode=None, explain_data=None):
        prices = pricing.get_space_model_prices(self.space)
        attrs = {"gen_ai.usage.input_tokens": 1000, "gen_ai.usage.output_tokens": 500}
        if billing_mode is not None:
            attrs["aivision.billing.mode"] = billing_mode
        cost = normalize_usage(
            attrs,
            provider=provider,
            model=model,
            prices=prices,
            observed_at=at,
        )["cost"]
        res = explain_data["resolution"]
        self.assertEqual(res["reason"], cost["reason"])
        if res["status"] == "matched":
            self.assertEqual(res["pricingSource"], cost["pricingSource"])
            self.assertEqual(res["valuationBasis"], cost["valuationBasis"])
            self.assertEqual(res["version"], cost["pricingVersion"])
            self.assertEqual(
                _price_time(res["effectiveFrom"]) if res["effectiveFrom"] else None,
                _price_time(cost["pricingEffectiveFrom"]) if cost["pricingEffectiveFrom"] else None,
            )
        elif res["status"] == "subscription":
            self.assertEqual(cost["billingMode"], "subscription")
            self.assertEqual(cost["pricingSource"], "subscription")
            self.assertEqual(cost["valuationBasis"], "subscription")
            self.assertEqual(res["version"], cost["pricingVersion"])
            self.assertEqual(
                _price_time(res["effectiveFrom"]) if res["effectiveFrom"] else None,
                _price_time(cost["pricingEffectiveFrom"]) if cost["pricingEffectiveFrom"] else None,
            )

    def test_route_name_and_read_only_methods(self):
        path = f"/api/v1/spaces/{self.space.uuid}/model-pricing/explain"
        self.assertEqual(resolve(path).url_name, "model_pricing_explain")
        self.assertEqual(
            reverse("model_pricing_explain", kwargs={"space_id": self.space.uuid}),
            path,
        )
        for method in ("post", "put", "patch", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(self.explain_url, {}, format="json")
                self.assertEqual(response.status_code, 405)

    def test_permissions_space_isolation_and_read_only_access(self):
        self._create_rule(
            provider="supplier-a",
            model="atlas-v1",
            kind="manual",
            effectiveFrom="2026-11-01T00:00:00+08:00",
            rates={"input": "1.231", "output": "2.5"},
        )
        params = {"provider": "supplier-a", "model": "atlas-v1", "at": "2026-11-15T00:00:00Z"}

        for index in (0, 1, 2):
            self.client.force_authenticate(self.users[index])
            data = self._explain(**params)
            self.assertEqual(data["resolution"]["status"], "matched")
            self.assertEqual(data["resolution"]["rates"]["input"], "1.231")

        # Member without MODEL_PRICING_READ receives 403.
        self.client.force_authenticate(self.users[2])
        restricted = {
            **perm_constants.ROLE_PERMISSIONS,
            3: perm_constants.ROLE_PERMISSIONS[3] - {perm_constants.MODEL_PRICING_READ},
        }
        with patch.dict(perm_constants.ROLE_PERMISSIONS, restricted, clear=True):
            response = self.client.get(self.explain_url, params)
            self.assertEqual(response.status_code, 403)

        # Outsider receives 404 on this space, and sees no leaked rules on own space.
        self.client.force_authenticate(self.users[3])
        self.assertEqual(self.client.get(self.explain_url, params).status_code, 404)
        other_url = f"/api/v1/spaces/{self.other.uuid}/model-pricing/explain"
        other_resp = self.client.get(other_url, params)
        self.assertEqual(other_resp.status_code, 200)
        self.assertEqual(other_resp.data["data"]["resolution"]["reason"], "price_not_configured")
        self.assertEqual(other_resp.data["data"]["savedVersions"], [])

        # Unauthenticated receives 401.
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.explain_url, params).status_code, 401)

    def test_query_parameter_validation(self):
        invalid_cases = [
            {},
            {"provider": "supplier-a"},
            {"model": "atlas-v1"},
            {"provider": "   ", "model": "atlas-v1"},
            {"provider": "supplier-a", "model": ""},
            {"provider": "supplier-a", "model": "atlas-v1", "at": ""},
            {"provider": "supplier-a", "model": "atlas-v1", "at": "2026-12-01T00:00:00"},
            {"provider": "supplier-a", "model": "atlas-v1", "at": "2026-12-01"},
            {"provider": "supplier-a", "model": "atlas-v1", "at": "not-a-timestamp"},
            {"provider": "supplier-a", "model": "atlas-v1", "at": "\u00b2"},
            {"provider": "supplier-a", "model": "atlas-v1", "at": "\u0660"},
            {"provider": "supplier-a", "model": "atlas-v1", "at": "0001-01-01T00:00:00+08:00"},
            {"provider": "supplier-a", "model": "atlas-v1", "at": "9999-12-31T23:59:59-08:00"},
            {"provider": "supplier-a", "model": "atlas-v1", "at": "253402300800000"},
            {"provider": "supplier-a", "model": "atlas-v1", "at": "99999999999999999999"},
            {"provider": "supplier-a", "model": "atlas-v1", "at": "-1"},
            {"provider": "supplier-a", "model": "atlas-v1", "billingMode": ""},
            {"provider": "supplier-a", "model": "atlas-v1", "billingMode": "invoice"},
            {"provider": "supplier-a", "model": "atlas-v1", "extra": "1"},
            {"provider": "bad\x00name", "model": "atlas-v1"},
        ]
        for params in invalid_cases:
            with self.subTest(params=params):
                response = self.client.get(self.explain_url, params)
                self.assertEqual(response.status_code, 400, response.data)

    def test_nov_dec_utc8_boundaries_and_intervals_and_epoch_ms(self):
        nov_rule = self._create_rule(
            provider="supplier-a",
            model="atlas-v1",
            kind="manual",
            effectiveFrom="2026-11-01T00:00:00+08:00",
            rates={"input": "1.231", "output": "3.4567890123456789"},
        )
        dec_rule = self._create_rule(
            provider="supplier-a",
            model="atlas-v1",
            kind="manual",
            effectiveFrom="2026-12-01T00:00:00+08:00",
            rates={"input": "1.234", "output": "4.5"},
        )

        # 1) 2026-10-31T23:59:00+08:00 -> price_not_effective
        oct_at = "2026-10-31T23:59:00+08:00"
        oct_data = self._explain(provider="supplier-a", model="atlas-v1", at=oct_at)
        self.assertEqual(oct_data["valuationContext"], "current_configuration")
        self.assertEqual(oct_data["at"], "2026-10-31T15:59:00+00:00")
        self.assertEqual(oct_data["requestedAt"], oct_at)
        self.assertEqual(oct_data["resolution"]["status"], "unknown")
        self.assertEqual(oct_data["resolution"]["reason"], "price_not_effective")
        self.assertEqual(oct_data["resolution"]["explanationCode"], "no_rule_effective_yet")
        self.assertIsNone(oct_data["resolution"]["matchedRule"])
        self.assertEqual(
            {v["uuid"]: v["status"] for v in oct_data["savedVersions"]},
            {nov_rule["uuid"]: "scheduled", dec_rule["uuid"]: "scheduled"},
        )
        self.assertEqual(len(oct_data["intervals"]), 3)
        self.assertEqual(
            [(iv["start"], iv["end"], iv["status"], iv["containsSelectedAt"]) for iv in oct_data["intervals"]],
            [
                (None, "2026-10-31T16:00:00+00:00", "unknown", True),
                ("2026-10-31T16:00:00+00:00", "2026-11-30T16:00:00+00:00", "matched", False),
                ("2026-11-30T16:00:00+00:00", None, "matched", False),
            ],
        )
        self._assert_matches_usage_cost(
            provider="supplier-a", model="atlas-v1", at=oct_at, explain_data=oct_data
        )

        # 2) 2026-11-30T23:59:00+08:00 -> Nov rule (1.231, exact decimal output preserved)
        nov_at = "2026-11-30T23:59:00+08:00"
        nov_data = self._explain(provider="supplier-a", model="atlas-v1", at=nov_at)
        self.assertEqual(nov_data["resolution"]["status"], "matched")
        self.assertIsNone(nov_data["resolution"]["reason"])
        self.assertEqual(nov_data["resolution"]["explanationCode"], "only_effective_rule")
        self.assertEqual(nov_data["resolution"]["uuid"], nov_rule["uuid"])
        self.assertEqual(nov_data["resolution"]["rates"]["input"], "1.231")
        self.assertEqual(nov_data["resolution"]["rates"]["output"], "3.4567890123456789")
        self.assertEqual(nov_data["resolution"]["valuationBasis"], "effective_price")
        self.assertEqual(
            {v["uuid"]: v["status"] for v in nov_data["savedVersions"]},
            {nov_rule["uuid"]: "current", dec_rule["uuid"]: "scheduled"},
        )
        self.assertEqual([iv["containsSelectedAt"] for iv in nov_data["intervals"]], [False, True, False])
        self._assert_matches_usage_cost(
            provider="supplier-a", model="atlas-v1", at=nov_at, explain_data=nov_data
        )

        # 3) 2026-12-01T00:00:00+08:00 -> Dec rule (1.234), Nov rule is past & overriddenBy Dec rule
        dec_at = "2026-12-01T00:00:00+08:00"
        dec_data = self._explain(provider="supplier-a", model="atlas-v1", at=dec_at)
        self.assertEqual(dec_data["resolution"]["status"], "matched")
        self.assertIsNone(dec_data["resolution"]["reason"])
        self.assertEqual(dec_data["resolution"]["explanationCode"], "latest_effective_from")
        self.assertEqual(dec_data["resolution"]["uuid"], dec_rule["uuid"])
        self.assertEqual(dec_data["resolution"]["rates"]["input"], "1.234")
        self.assertEqual(dec_data["resolution"]["rates"]["output"], "4.5")
        by_uuid = {v["uuid"]: v for v in dec_data["savedVersions"]}
        self.assertEqual(by_uuid[dec_rule["uuid"]]["status"], "current")
        self.assertTrue(by_uuid[dec_rule["uuid"]]["isSelected"])
        self.assertEqual(by_uuid[nov_rule["uuid"]]["status"], "past")
        self.assertEqual(by_uuid[nov_rule["uuid"]]["overrideReason"], "newer_effective_from")
        self.assertEqual(by_uuid[nov_rule["uuid"]]["overriddenBy"]["uuid"], dec_rule["uuid"])
        self.assertEqual(dec_data["intervals"][1]["transitionReason"], "only_effective_rule")
        self.assertEqual(dec_data["intervals"][2]["transitionReason"], "newer_effective_from")
        self.assertEqual([iv["containsSelectedAt"] for iv in dec_data["intervals"]], [False, False, True])
        self._assert_matches_usage_cost(
            provider="supplier-a", model="atlas-v1", at=dec_at, explain_data=dec_data
        )

        # 4) Epoch milliseconds for exact Dec 1 00:00+08:00 instant (2026-11-30T16:00:00Z)
        epoch_ms = str(int(datetime(2026, 11, 30, 16, 0, 0, tzinfo=UTC).timestamp() * 1000))
        epoch_data = self._explain(provider="supplier-a", model="atlas-v1", at=epoch_ms)
        self.assertEqual(epoch_data["at"], "2026-11-30T16:00:00+00:00")
        self.assertEqual(epoch_data["resolution"]["uuid"], dec_rule["uuid"])

        # 5) Omitting `at` defaults to server current UTC
        default_data = self._explain(provider="supplier-a", model="atlas-v1")
        self.assertIsNone(default_data["requestedAt"])
        self.assertIsNotNone(datetime.fromisoformat(default_data["at"]).tzinfo)

    def test_subscription_marker_vs_pay_as_you_go_and_list_price_equivalent(self):
        pricing.store_catalog(_catalog_fixture())
        nov_rule = self._create_rule(
            provider="supplier-a",
            model="atlas-v1",
            kind="manual",
            effectiveFrom="2026-11-01T00:00:00+08:00",
            rates={"input": "1.231", "output": "2"},
        )
        dec_rule = self._create_rule(
            provider="supplier-a",
            model="atlas-v1",
            kind="manual",
            effectiveFrom="2026-12-01T00:00:00+08:00",
            rates={"input": "1.234", "output": "2.5"},
        )
        sub_rule = self._create_rule(
            provider="supplier-a",
            model="atlas-v1",
            kind="subscription",
            effectiveFrom="2026-12-01T00:00:00+08:00",
            estimateListPrice=True,
        )

        dec_at = "2026-12-01T00:00:00+08:00"
        # Default billingMode -> subscription_billing wins over Dec manual rule
        default_dec = self._explain(provider="supplier-a", model="atlas-v1", at=dec_at)
        self.assertEqual(default_dec["resolution"]["status"], "subscription")
        self.assertEqual(default_dec["resolution"]["reason"], "subscription_billing")
        self.assertEqual(default_dec["resolution"]["explanationCode"], "subscription_marker_active")
        self.assertEqual(default_dec["resolution"]["pricingSource"], "subscription")
        self.assertEqual(default_dec["resolution"]["valuationBasis"], "subscription")
        self.assertEqual(default_dec["resolution"]["uuid"], sub_rule["uuid"])
        self.assertEqual(
            default_dec["resolution"]["listPriceEquivalent"]["available"],
            False,
        )
        self.assertEqual(
            default_dec["resolution"]["listPriceEquivalent"]["reason"],
            "official_model_price_unavailable",
        )
        by_uuid = {v["uuid"]: v for v in default_dec["savedVersions"]}
        self.assertEqual(by_uuid[sub_rule["uuid"]]["status"], "current")
        self.assertEqual(by_uuid[dec_rule["uuid"]]["status"], "shadowed")
        self.assertEqual(by_uuid[dec_rule["uuid"]]["overrideReason"], "subscription_marker_active")
        self.assertEqual(by_uuid[dec_rule["uuid"]]["overriddenBy"]["uuid"], sub_rule["uuid"])
        self.assertEqual(by_uuid[nov_rule["uuid"]]["status"], "shadowed")
        self.assertEqual(default_dec["resolution"]["why"]["shadowedCount"], 2)
        self.assertEqual(default_dec["intervals"][2]["status"], "subscription")
        self.assertEqual(default_dec["intervals"][2]["transitionReason"], "subscription_marker_active")
        self._assert_matches_usage_cost(
            provider="supplier-a", model="atlas-v1", at=dec_at, explain_data=default_dec
        )

        # With responseModel resolving to an official catalog model (including base-tariff adjustment)
        with_equiv = self._explain(
            provider="supplier-a",
            model="atlas-v1",
            at=dec_at,
            responseModel="gpt-tiered",
        )
        lpe = with_equiv["resolution"]["listPriceEquivalent"]
        self.assertTrue(lpe["available"])
        self.assertIsNone(lpe["reason"])
        self.assertEqual(lpe["pricingSource"], "official_catalog")
        self.assertEqual(lpe["valuationBasis"], "official_base_catalog")
        self.assertEqual(lpe["catalogProvider"], "openai")
        self.assertEqual(lpe["catalogModel"], "gpt-tiered")
        self.assertEqual(lpe["rates"]["input"], "2")
        self.assertEqual(lpe["rates"]["output"], "8")
        self.assertIn("tiers", lpe["omittedConditions"])

        # With unsupported unit in official catalog -> unavailable base estimate
        unsupported_equiv = self._explain(
            provider="supplier-a",
            model="atlas-v1",
            at=dec_at,
            responseModel="gpt-unsupported-unit",
        )
        self.assertFalse(unsupported_equiv["resolution"]["listPriceEquivalent"]["available"])
        self.assertEqual(
            unsupported_equiv["resolution"]["listPriceEquivalent"]["reason"],
            "unsupported_input_unit",
        )

        # Explicit billingMode=pay_as_you_go -> Dec manual rule (1.234) wins
        paygo_dec = self._explain(
            provider="supplier-a",
            model="atlas-v1",
            at=dec_at,
            billingMode="pay_as_you_go",
        )
        self.assertEqual(paygo_dec["resolution"]["status"], "matched")
        self.assertIsNone(paygo_dec["resolution"]["reason"])
        self.assertEqual(paygo_dec["resolution"]["billingMode"], "pay_as_you_go")
        self.assertEqual(paygo_dec["resolution"]["uuid"], dec_rule["uuid"])
        self.assertEqual(paygo_dec["resolution"]["rates"]["input"], "1.234")
        by_uuid = {v["uuid"]: v for v in paygo_dec["savedVersions"]}
        self.assertEqual(by_uuid[sub_rule["uuid"]]["status"], "shadowed")
        self.assertEqual(by_uuid[sub_rule["uuid"]]["overrideReason"], "bypassed_by_pay_as_you_go_mode")
        self.assertEqual(by_uuid[dec_rule["uuid"]]["status"], "current")
        self.assertEqual(by_uuid[nov_rule["uuid"]]["status"], "past")
        self._assert_matches_usage_cost(
            provider="supplier-a",
            model="atlas-v1",
            at=dec_at,
            billing_mode="pay_as_you_go",
            explain_data=paygo_dec,
        )

        # Explicit billingMode=subscription BEFORE marker starts
        nov_sub = self._explain(
            provider="supplier-a",
            model="atlas-v1",
            at="2026-11-30T23:59:00+08:00",
            billingMode="subscription",
            responseModel="gpt-4o",
        )
        self.assertEqual(nov_sub["resolution"]["status"], "subscription")
        self.assertEqual(nov_sub["resolution"]["explanationCode"], "explicit_subscription_mode")
        self.assertIsNone(nov_sub["resolution"]["matchedRule"])
        self.assertTrue(nov_sub["resolution"]["listPriceEquivalent"]["available"])
        self.assertEqual(nov_sub["resolution"]["listPriceEquivalent"]["rates"]["input"], "2.5")
        self.assertEqual(len(nov_sub["intervals"]), 2)
        self.assertEqual(nov_sub["intervals"][0]["explanationCode"], "explicit_subscription_mode")
        self.assertEqual(nov_sub["intervals"][1]["explanationCode"], "subscription_marker_active")

    def test_conditional_manual_tariff_preserves_base_rates_and_override_conditions(self):
        tariff_payload = {
            "currency": "CNY",
            "usdPerCurrencyUnit": "0.125",
            "discount": "0.8",
            "rates": {
                "input": {"price": "2.125", "per": "1000000"},
                "output": {"price": "8.5", "per": "1000000"},
                "images": {"price": "1.25", "per": "1"},
            },
            "overrides": [
                {
                    "when": {"aboveInputTokens": 128000},
                    "rates": {"input": {"price": "4.25", "per": "1000000"}},
                },
                {
                    "when": {"dimensions": {"quality": "hd"}},
                    "rates": {"images": {"price": "3.5", "per": "1"}},
                },
                {
                    "when": {
                        "window": {
                            "timezone": "Asia/Shanghai",
                            "weekdays": [0, 1, 2, 3, 4],
                            "startMinute": 540,
                            "endMinute": 1080,
                        }
                    },
                    "rates": {"output": {"price": "10", "per": "1000000"}},
                },
            ],
        }
        rule = self._create_rule(
            provider="media-supplier",
            model="vision-pro",
            kind="manual",
            effectiveFrom="2026-11-01T00:00:00Z",
            tariff=tariff_payload,
        )

        data = self._explain(
            provider="media-supplier",
            model="vision-pro",
            at="2026-11-15T10:00:00Z",
        )
        res = data["resolution"]
        self.assertEqual(res["status"], "matched")
        self.assertIsNone(res["reason"])
        self.assertEqual(res["uuid"], rule["uuid"])
        self.assertEqual(res["currency"], "CNY")
        self.assertIsNone(res["unitTokens"])
        self.assertIsNone(res["rates"])
        self.assertEqual(res["tariff"], normalize_tariff(tariff_payload))
        self.assertEqual(len(res["tariff"]["overrides"]), 3)
        self.assertEqual(data["savedVersions"][0]["tariff"], normalize_tariff(tariff_payload))
        self.assertEqual(data["savedVersions"][0]["rates"], {})
        self.assertEqual(data["intervals"][1]["tariff"], normalize_tariff(tariff_payload))

    @override_settings(
        AIVISION_MODEL_PRICES=[
            {
                "provider": "supplier-a",
                "model": "mixed-model",
                "version": "legacy-v1",
                "effectiveFrom": "2026-10-01T00:00:00Z",
                "currency": "USD",
                "unitTokens": 1000000,
                "input": "3.5",
                "output": "7.5",
            }
        ]
    )
    def test_mixed_priority_tiers_and_interval_transitions(self):
        pricing.store_catalog(_catalog_fixture())
        ref_rule = self._create_rule(
            provider="supplier-a",
            model="mixed-model",
            kind="reference",
            effectiveFrom="2026-08-15T00:00:00Z",
            catalogProvider="openai",
            catalogModel="gpt-4o",
        )
        alias_rule = self._create_rule(
            provider="supplier-a",
            model="mixed-model",
            kind="alias",
            effectiveFrom="2026-09-01T00:00:00Z",
            catalogProvider="supplier-a",
            catalogModel="mixed-model",
        )
        manual_rule = self._create_rule(
            provider="supplier-a",
            model="mixed-model",
            kind="manual",
            effectiveFrom="2026-11-01T00:00:00Z",
            rates={"input": "4.0", "output": "8.0"},
        )
        sub_rule = self._create_rule(
            provider="supplier-a",
            model="mixed-model",
            kind="subscription",
            effectiveFrom="2026-12-01T00:00:00Z",
            estimateListPrice=True,
        )

        # At 2026-08-20: supported catalog (200) beats reference (100)
        aug = self._explain(provider="supplier-a", model="mixed-model", at="2026-08-20T00:00:00Z")
        self.assertEqual(aug["resolution"]["status"], "matched")
        self.assertEqual(aug["resolution"]["pricingSource"], "catalog")
        self.assertEqual(aug["resolution"]["valuationBasis"], "current_catalog")
        self.assertEqual(aug["resolution"]["explanationCode"], "highest_priority_tier")
        by_kind = {v["kind"]: v for v in aug["savedVersions"]}
        self.assertEqual(by_kind["catalog"]["status"], "fallback")
        self.assertEqual(by_kind["reference"]["status"], "shadowed")
        self.assertEqual(by_kind["reference"]["overrideReason"], "higher_priority_tier")
        self.assertEqual(by_kind["reference"]["overriddenBy"]["kind"], "catalog")
        self.assertEqual(by_kind["alias"]["status"], "scheduled")
        self.assertEqual(by_kind["legacy"]["status"], "scheduled")
        self.assertEqual(by_kind["manual"]["status"], "scheduled")
        self.assertEqual(by_kind["subscription"]["status"], "scheduled")

        # Verify resolved intervals cover catalog -> alias -> legacy -> manual -> subscription
        # Note reference (Aug 15) never wins over supported catalog so it merges out cleanly.
        self.assertEqual(
            [
                (iv["start"], iv["end"], iv["matchedRule"]["kind"], iv["transitionReason"])
                for iv in aug["intervals"]
            ],
            [
                (None, "2026-09-01T00:00:00+00:00", "catalog", None),
                ("2026-09-01T00:00:00+00:00", "2026-10-01T00:00:00+00:00", "alias", "higher_priority_tier"),
                ("2026-10-01T00:00:00+00:00", "2026-11-01T00:00:00+00:00", "legacy", "higher_priority_tier"),
                ("2026-11-01T00:00:00+00:00", "2026-12-01T00:00:00+00:00", "manual", "higher_priority_tier"),
                ("2026-12-01T00:00:00+00:00", None, "subscription", "subscription_marker_active"),
            ],
        )

        # Spot-check each interval against usage.py
        for probe, expected_kind, expected_uuid in (
            ("2026-08-20T00:00:00Z", "catalog", None),
            ("2026-09-15T00:00:00Z", "alias", alias_rule["uuid"]),
            ("2026-10-15T00:00:00Z", "legacy", None),
            ("2026-11-15T00:00:00Z", "manual", manual_rule["uuid"]),
            ("2026-12-15T00:00:00Z", "subscription", sub_rule["uuid"]),
        ):
            with self.subTest(probe=probe):
                data = self._explain(provider="supplier-a", model="mixed-model", at=probe)
                self.assertEqual(data["resolution"]["matchedRule"]["kind"], expected_kind)
                self.assertEqual(data["resolution"]["uuid"], expected_uuid)
                self._assert_matches_usage_cost(
                    provider="supplier-a", model="mixed-model", at=probe, explain_data=data
                )
        self.assertIsNotNone(ref_rule["uuid"])

    def test_reference_overrides_unsupported_catalog(self):
        pricing.store_catalog(_catalog_fixture())
        ref_rule = self._create_rule(
            provider="supplier-a",
            model="unsupported-cat",
            kind="reference",
            effectiveFrom="2026-11-01T00:00:00Z",
            catalogProvider="openai",
            catalogModel="gpt-4o",
        )

        # Before Nov 1: unsupported catalog is selected -> status unknown with canonical unsupported reason
        before = self._explain(provider="supplier-a", model="unsupported-cat", at="2026-10-15T00:00:00Z")
        self.assertEqual(before["resolution"]["status"], "unknown")
        self.assertEqual(before["resolution"]["reason"], "unsupported_cost_fields: tiers")
        self.assertEqual(before["resolution"]["explanationCode"], "unsupported_rule")
        self.assertEqual(before["resolution"]["matchedRule"]["kind"], "catalog")
        by_kind = {v["kind"]: v for v in before["savedVersions"]}
        self.assertEqual(by_kind["catalog"]["status"], "fallback")
        self.assertEqual(by_kind["reference"]["status"], "scheduled")
        self._assert_matches_usage_cost(
            provider="supplier-a",
            model="unsupported-cat",
            at="2026-10-15T00:00:00Z",
            explain_data=before,
        )

        # On/after Nov 1: confirmed reference replaces unsupported catalog
        after = self._explain(provider="supplier-a", model="unsupported-cat", at="2026-11-01T00:00:00Z")
        self.assertEqual(after["resolution"]["status"], "matched")
        self.assertIsNone(after["resolution"]["reason"])
        self.assertEqual(
            after["resolution"]["explanationCode"],
            "reference_overrides_unsupported_catalog",
        )
        self.assertEqual(after["resolution"]["uuid"], ref_rule["uuid"])
        self.assertEqual(after["resolution"]["rates"]["input"], "2.5")
        self.assertEqual(
            after["resolution"]["why"]["bypassedUnsupportedCatalog"]["kind"],
            "catalog",
        )
        by_kind = {v["kind"]: v for v in after["savedVersions"]}
        self.assertEqual(by_kind["reference"]["status"], "current")
        self.assertEqual(by_kind["catalog"]["status"], "shadowed")
        self.assertEqual(
            by_kind["catalog"]["overrideReason"],
            "reference_overrides_unsupported_catalog",
        )
        self.assertEqual(by_kind["catalog"]["overriddenBy"]["uuid"], ref_rule["uuid"])
        self.assertEqual(
            after["intervals"][1]["transitionReason"],
            "reference_overrides_unsupported_catalog",
        )
        self._assert_matches_usage_cost(
            provider="supplier-a",
            model="unsupported-cat",
            at="2026-11-01T00:00:00Z",
            explain_data=after,
        )

    @override_settings(
        AIVISION_MODEL_PRICES=[
            {
                "provider": "supplier-a",
                "model": "tie-model",
                "version": "legacy-a",
                "effectiveFrom": "2026-11-01T00:00:00Z",
                "currency": "USD",
                "unitTokens": 1000000,
                "input": "1.0",
                "output": "2.0",
            },
            {
                "provider": "supplier-a",
                "model": "tie-model",
                "version": "legacy-b",
                "effectiveFrom": "2026-11-01T00:00:00Z",
                "currency": "USD",
                "unitTokens": 1000000,
                "input": "3.0",
                "output": "4.0",
            },
            {
                "provider": "supplier-a",
                "model": "tie-model",
                "version": "legacy-c",
                "effectiveFrom": "2026-12-01T00:00:00Z",
                "currency": "USD",
                "unitTokens": 1000000,
                "input": "5.0",
                "output": "6.0",
            },
        ]
    )
    def test_tie_ambiguity_and_resolution_by_later_rule(self):
        nov = self._explain(provider="supplier-a", model="tie-model", at="2026-11-15T00:00:00Z")
        self.assertEqual(nov["resolution"]["status"], "ambiguous")
        self.assertEqual(nov["resolution"]["reason"], "ambiguous_price_configuration")
        self.assertEqual(
            nov["resolution"]["explanationCode"],
            "ambiguous_priority_and_effective_time",
        )
        self.assertEqual(nov["resolution"]["why"]["competingCount"], 2)
        self.assertEqual(
            {rule["version"] for rule in nov["resolution"]["competingRules"]},
            {"legacy-a", "legacy-b"},
        )
        by_ver = {v["version"]: v for v in nov["savedVersions"]}
        self.assertTrue(by_ver["legacy-a"]["isCompeting"])
        self.assertTrue(by_ver["legacy-b"]["isCompeting"])
        self.assertEqual(by_ver["legacy-a"]["overrideReason"], "ambiguous_tie")
        self.assertEqual(by_ver["legacy-c"]["status"], "scheduled")
        self.assertEqual(
            [(iv["status"], iv["transitionReason"]) for iv in nov["intervals"]],
            [
                ("unknown", None),
                ("ambiguous", "ambiguous_tie"),
                ("matched", "newer_effective_from"),
            ],
        )
        self._assert_matches_usage_cost(
            provider="supplier-a", model="tie-model", at="2026-11-15T00:00:00Z", explain_data=nov
        )

    @override_settings(AIVISION_MODEL_PRICES="invalid")
    def test_invalid_global_legacy_config_blocked_for_paygo_but_subscription_safeguard_holds(self):
        self._create_rule(
            provider="supplier-a",
            model="sub-model",
            kind="subscription",
            effectiveFrom="2026-12-01T00:00:00Z",
            estimateListPrice=True,
        )

        # Before Dec 1 -> paygo hits invalid_price_configuration
        before = self._explain(provider="supplier-a", model="sub-model", at="2026-11-15T00:00:00Z")
        self.assertTrue(before["hasInvalidPriceConfiguration"])
        self.assertEqual(before["resolution"]["status"], "unknown")
        self.assertEqual(before["resolution"]["reason"], "invalid_price_configuration")
        self._assert_matches_usage_cost(
            provider="supplier-a", model="sub-model", at="2026-11-15T00:00:00Z", explain_data=before
        )

        # From Dec 1 -> subscription safeguard still resolves cleanly
        after = self._explain(provider="supplier-a", model="sub-model", at="2026-12-15T00:00:00Z")
        self.assertTrue(after["hasInvalidPriceConfiguration"])
        self.assertEqual(after["resolution"]["status"], "subscription")
        self.assertEqual(after["resolution"]["reason"], "subscription_billing")
        self._assert_matches_usage_cost(
            provider="supplier-a", model="sub-model", at="2026-12-15T00:00:00Z", explain_data=after
        )

        # Explicit pay_as_you_go at Dec 1 -> invalid_price_configuration
        paygo = self._explain(
            provider="supplier-a",
            model="sub-model",
            at="2026-12-15T00:00:00Z",
            billingMode="pay_as_you_go",
        )
        self.assertEqual(paygo["resolution"]["status"], "unknown")
        self.assertEqual(paygo["resolution"]["reason"], "invalid_price_configuration")
        self._assert_matches_usage_cost(
            provider="supplier-a",
            model="sub-model",
            at="2026-12-15T00:00:00Z",
            billing_mode="pay_as_you_go",
            explain_data=paygo,
        )

    @override_settings(
        AIVISION_MODEL_PRICES=[
            {
                "provider": "supplier-a",
                "model": "broken-legacy",
                "version": "bad-1",
                "currency": "USD",
                "unitTokens": 1000000,
                "input": "1",
                "output": "2",
            }
        ]
    )
    def test_invalid_legacy_entry_missing_effective_from(self):
        data = self._explain(provider="supplier-a", model="broken-legacy", at="2026-12-01T00:00:00Z")
        self.assertTrue(data["hasInvalidPriceConfiguration"])
        self.assertEqual(data["resolution"]["status"], "unknown")
        self.assertEqual(data["resolution"]["reason"], "invalid_price_configuration")
        self.assertEqual(len(data["savedVersions"]), 1)
        self.assertTrue(data["savedVersions"][0]["invalid"])
        self.assertEqual(data["savedVersions"][0]["invalidReason"], "invalid_price_configuration")
        self._assert_matches_usage_cost(
            provider="supplier-a", model="broken-legacy", at="2026-12-01T00:00:00Z", explain_data=data
        )

    def test_unknown_identity_unconfigured_and_deactivated_rules(self):
        rule = self._create_rule(
            provider="supplier-a",
            model="ephemeral",
            kind="manual",
            effectiveFrom="2026-11-01T00:00:00Z",
            rates={"input": "1", "output": "2"},
        )
        self.assertEqual(self.client.delete(self.base + "/rules/" + rule["uuid"]).status_code, 200)

        unconfigured = self._explain(provider="supplier-a", model="ephemeral", at="2026-12-01T00:00:00Z")
        self.assertEqual(unconfigured["resolution"]["status"], "unknown")
        self.assertEqual(unconfigured["resolution"]["reason"], "price_not_configured")
        self.assertEqual(unconfigured["savedVersions"], [])
        self.assertEqual(len(unconfigured["intervals"]), 1)
        self.assertEqual((unconfigured["intervals"][0]["start"], unconfigured["intervals"][0]["end"]), (None, None))

        unknown_provider = self._explain(provider="unknown", model="gpt-4o", at="2026-12-01T00:00:00Z")
        self.assertIsNone(unknown_provider["provider"])
        self.assertEqual(unknown_provider["requestedProvider"], "unknown")
        self.assertEqual(unknown_provider["resolution"]["status"], "unknown")
        self.assertEqual(unknown_provider["resolution"]["reason"], "provider_unknown")
        self.assertEqual(unknown_provider["resolution"]["explanationCode"], "unknown_provider")

        unknown_model = self._explain(provider="openai", model="Unknown", at="2026-12-01T00:00:00Z")
        self.assertIsNone(unknown_model["model"])
        self.assertEqual(unknown_model["resolution"]["status"], "unknown")
        self.assertEqual(unknown_model["resolution"]["reason"], "model_unknown")
        self.assertEqual(unknown_model["resolution"]["explanationCode"], "unknown_model")

        # Confirm explain endpoint is strictly read-only (no new rules written).
        self.assertEqual(ModelPricingRule.objects.filter(space=self.space, gmt_deleted__isnull=True).count(), 0)

    def test_simultaneous_manual_and_reference_keep_highest_priority_tier_on_interval(self):
        pricing.store_catalog(_catalog_fixture())
        manual_rule = self._create_rule(
            provider="supplier-a",
            model="simultaneous-v1",
            kind="manual",
            effectiveFrom="2026-11-01T00:00:00Z",
            rates={"input": "1.231", "output": "2.462"},
        )
        ref_rule = self._create_rule(
            provider="supplier-a",
            model="simultaneous-v1",
            kind="reference",
            effectiveFrom="2026-11-01T00:00:00Z",
            catalogProvider="openai",
            catalogModel="gpt-4o",
        )
        data = self._explain(
            provider="supplier-a",
            model="simultaneous-v1",
            at="2026-11-15T00:00:00Z",
        )
        self.assertEqual(data["resolution"]["status"], "matched")
        self.assertEqual(data["resolution"]["uuid"], manual_rule["uuid"])
        self.assertEqual(data["resolution"]["explanationCode"], "highest_priority_tier")
        self.assertEqual(len(data["intervals"]), 2)
        self.assertEqual(data["intervals"][0]["status"], "unknown")
        self.assertEqual(data["intervals"][0]["reason"], "price_not_effective")
        self.assertEqual(data["intervals"][1]["status"], "matched")
        self.assertEqual(data["intervals"][1]["uuid"], manual_rule["uuid"])
        self.assertEqual(data["intervals"][1]["explanationCode"], "highest_priority_tier")
        self.assertEqual(data["intervals"][1]["transitionReason"], "highest_priority_tier")
        by_uuid = {v["uuid"]: v for v in data["savedVersions"]}
        self.assertEqual(by_uuid[manual_rule["uuid"]]["status"], "current")
        self.assertEqual(by_uuid[ref_rule["uuid"]]["status"], "shadowed")
        self.assertEqual(by_uuid[ref_rule["uuid"]]["overrideReason"], "higher_priority_tier")
        self.assertEqual(by_uuid[ref_rule["uuid"]]["overriddenBy"]["uuid"], manual_rule["uuid"])

    def test_incomplete_legacy_tariff_matches_usage_invalid_price_configuration(self):
        incomplete_tariffs = [
            {
                "currency": "USD",
                "rates": {"input": {"price": "2"}, "output": {"price": "4"}},
            },
            {
                "currency": "USD",
                "usdPerCurrencyUnit": "1",
                "discount": "1",
                "rates": {
                    "input": {"price": "2", "per": "1000000"},
                    "output": {"price": "4", "per": "1000000"},
                },
            },
            {
                "currency": "USD",
                "usdPerCurrencyUnit": "1",
                "discount": "1",
                "rates": {
                    "input": {"price": "2"},
                    "output": {"price": "4", "per": "1000000"},
                },
                "overrides": [],
            },
            {
                "currency": "USD",
                "usdPerCurrencyUnit": "1",
                "discount": "1",
                "rates": {
                    "input": {"price": "2", "per": "1000000"},
                    "output": {"price": "4", "per": "1000000"},
                },
                "overrides": [
                    {
                        "when": {"aboveInputTokens": 500},
                        "rates": {"input": {"price": "3"}},
                    }
                ],
            },
        ]
        for index, tariff in enumerate(incomplete_tariffs):
            legacy = [
                {
                    "provider": "supplier-a",
                    "model": "bad-tariff-model",
                    "version": f"legacy-tariff-{index}",
                    "effectiveFrom": "2026-11-01T00:00:00Z",
                    "currency": "USD",
                    "tariff": tariff,
                }
            ]
            with self.subTest(index=index), override_settings(AIVISION_MODEL_PRICES=legacy):
                data = self._explain(
                    provider="supplier-a",
                    model="bad-tariff-model",
                    at="2026-11-15T00:00:00Z",
                )
                self.assertTrue(data["hasInvalidPriceConfiguration"])
                self.assertEqual(data["resolution"]["status"], "unknown")
                self.assertEqual(data["resolution"]["reason"], "invalid_price_configuration")
                self.assertEqual(data["resolution"]["explanationCode"], "invalid_price_configuration")
                self.assertIsNone(data["resolution"]["tariff"])
                self.assertEqual(len(data["savedVersions"]), 1)
                self.assertTrue(data["savedVersions"][0]["invalid"])
                self.assertEqual(
                    data["savedVersions"][0]["invalidReason"], "invalid_price_configuration"
                )
                self.assertIsNone(data["savedVersions"][0]["tariff"])
                self._assert_matches_usage_cost(
                    provider="supplier-a",
                    model="bad-tariff-model",
                    at="2026-11-15T00:00:00Z",
                    explain_data=data,
                )

    @override_settings(
        AIVISION_MODEL_PRICES=[
            {
                "provider": "supplier-a",
                "model": "legacy-vs-alias",
                "version": "legacy-1k",
                "effectiveFrom": "2026-10-01T00:00:00Z",
                "currency": "USD",
                "unitTokens": 1000,
                "input": "1.231",
                "output": "2.462",
            }
        ]
    )
    def test_batch_space_rule_history_single_pass_across_tiers_and_validation(self):
        # Empty rules returns empty ruleHistory without loading price book
        with patch.object(
            pricing, "get_space_model_prices", wraps=pricing.get_space_model_prices
        ) as load_prices:
            empty_resp = self.client.get(self.base)
            self.assertEqual(empty_resp.status_code, 200, empty_resp.data)
            self.assertEqual(empty_resp.data["data"]["ruleHistory"], [])
            self.assertIsNotNone(empty_resp.data["data"]["historyAt"])
            self.assertEqual(load_prices.call_count, 0)

        # Invalid or out-of-range `at` on base endpoint returns 400
        for bad_at in ("\u00b2", "0001-01-01T00:00:00+08:00", "9999-12-31T23:59:59-08:00", "253402300800000"):
            with self.subTest(bad_at=bad_at):
                resp = self.client.get(self.base, {"at": bad_at})
                self.assertEqual(resp.status_code, 400, resp.data)

        pricing.store_catalog(_catalog_fixture())
        # (a) Supported catalog (2.0) outranks saved reference (2.5)
        ref_supported = self._create_rule(
            provider="supplier-a",
            model="mixed-model",
            kind="reference",
            effectiveFrom="2026-11-01T00:00:00Z",
            catalogProvider="openai",
            catalogModel="gpt-4o",
        )
        # (b) Unsupported catalog falls back to saved reference (2.5)
        ref_unsupported = self._create_rule(
            provider="supplier-a",
            model="unsupported-cat",
            kind="reference",
            effectiveFrom="2026-11-01T00:00:00Z",
            catalogProvider="openai",
            catalogModel="gpt-4o",
        )
        # (c) Legacy price (unitTokens=1000, 1.231) outranks saved alias
        alias_rule = self._create_rule(
            provider="supplier-a",
            model="legacy-vs-alias",
            kind="alias",
            effectiveFrom="2026-11-01T00:00:00Z",
            catalogProvider="supplier-a",
            catalogModel="mixed-model",
        )

        with patch.object(
            pricing, "get_space_model_prices", wraps=pricing.get_space_model_prices
        ) as load_prices:
            response = self.client.get(self.base, {"at": "2026-11-15T00:00:00Z"})
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(load_prices.call_count, 1)

        payload = response.data["data"]
        self.assertEqual(payload["historyAt"], "2026-11-15T00:00:00+00:00")
        by_group = {
            (entry["requestedProvider"], entry["requestedModel"]): entry
            for entry in payload["ruleHistory"]
        }
        self.assertEqual(
            set(by_group),
            {
                ("supplier-a", "mixed-model"),
                ("supplier-a", "unsupported-cat"),
                ("supplier-a", "legacy-vs-alias"),
            },
        )

        # (a) Supported catalog beats reference
        cat_group = by_group["supplier-a", "mixed-model"]
        self.assertEqual(cat_group["resolution"]["status"], "matched")
        self.assertEqual(cat_group["resolution"]["matchedRule"]["kind"], "catalog")
        self.assertEqual(cat_group["resolution"]["rates"]["input"], "2.0")
        self.assertEqual(cat_group["resolution"]["unitTokens"], 1000000)
        cat_versions = {v["kind"]: v for v in cat_group["savedVersions"]}
        self.assertEqual(cat_versions["catalog"]["status"], "fallback")
        self.assertEqual(cat_versions["reference"]["uuid"], ref_supported["uuid"])
        self.assertEqual(cat_versions["reference"]["status"], "shadowed")
        self.assertEqual(cat_versions["reference"]["overrideReason"], "higher_priority_tier")
        self.assertEqual(cat_versions["reference"]["overriddenBy"]["kind"], "catalog")
        self.assertEqual(len(cat_group["intervals"]), 1)
        self.assertEqual(cat_group["intervals"][0]["matchedRule"]["kind"], "catalog")

        # (b) Unsupported catalog falls back to saved reference
        unsup_group = by_group["supplier-a", "unsupported-cat"]
        self.assertEqual(unsup_group["resolution"]["status"], "matched")
        self.assertEqual(unsup_group["resolution"]["uuid"], ref_unsupported["uuid"])
        self.assertEqual(
            unsup_group["resolution"]["explanationCode"],
            "reference_overrides_unsupported_catalog",
        )
        unsup_versions = {v["kind"]: v for v in unsup_group["savedVersions"]}
        self.assertEqual(unsup_versions["reference"]["status"], "current")
        self.assertEqual(unsup_versions["catalog"]["status"], "shadowed")
        self.assertEqual(
            unsup_versions["catalog"]["overrideReason"],
            "reference_overrides_unsupported_catalog",
        )
        self.assertEqual(len(unsup_group["intervals"]), 2)
        self.assertEqual(
            unsup_group["intervals"][1]["transitionReason"],
            "reference_overrides_unsupported_catalog",
        )

        # (c) Legacy price (unitTokens=1000) outranks saved alias
        legacy_group = by_group["supplier-a", "legacy-vs-alias"]
        self.assertEqual(legacy_group["resolution"]["status"], "matched")
        self.assertEqual(legacy_group["resolution"]["matchedRule"]["kind"], "legacy")
        self.assertEqual(legacy_group["resolution"]["rates"]["input"], "1.231")
        self.assertEqual(legacy_group["resolution"]["unitTokens"], 1000)
        legacy_versions = {v["kind"]: v for v in legacy_group["savedVersions"]}
        self.assertEqual(legacy_versions["legacy"]["status"], "current")
        self.assertEqual(legacy_versions["legacy"]["unitTokens"], 1000)
        self.assertEqual(legacy_versions["alias"]["uuid"], alias_rule["uuid"])
        self.assertEqual(legacy_versions["alias"]["status"], "shadowed")
        self.assertEqual(legacy_versions["alias"]["overrideReason"], "higher_priority_tier")
        self.assertEqual(legacy_versions["alias"]["overriddenBy"]["kind"], "legacy")
        self.assertEqual(legacy_group["intervals"][1]["unitTokens"], 1000)
        self.assertEqual(legacy_group["intervals"][1]["matchedRule"]["kind"], "legacy")


class ModelPricingExplainDirectSemanticsTests(SimpleTestCase):
    def test_duplicate_subscription_markers_and_publisher_supplement(self):
        sub_a = {
            "provider": "deepseek",
            "model": "deepseek-v4-flash-0731",
            "pricingSource": "subscription",
            "pricingPriority": 500,
            "effectiveFrom": "2026-12-01T00:00:00Z",
            "version": "sub-a",
            "estimateListPrice": True,
        }
        sub_b = {**sub_a, "version": "sub-b"}
        supplement = {
            "provider": "deepseek",
            "model": "deepseek-v4-flash-0731",
            "currency": "USD",
            "unitTokens": 1000000,
            "pricingPriority": 200,
            "version": "deepseek/deepseek-v4-flash-0731@2026-11-13",
            "pricingSource": "archived_publisher",
            "input": "0.22",
            "cacheReadInput": "0.007",
            "output": "0.66",
            "publisherTariff": {
                "provider": "deepseek",
                "model": "deepseek-v4-flash-0731",
                "currency": "USD",
                "rates": {"input": "0.22", "cacheReadInput": "0.007", "output": "0.66"},
                "unitTokens": 1000000,
            },
        }
        prices = IndexedModelPrices([sub_a, sub_b, supplement])
        at = datetime(2026, 12, 15, 0, 0, tzinfo=UTC)

        tied = explain_model_price(
            provider="deepseek",
            model="deepseek-v4-flash-0731",
            prices=prices,
            at=at,
        )
        self.assertEqual(tied["resolution"]["status"], "ambiguous")
        self.assertEqual(tied["resolution"]["reason"], "ambiguous_price_configuration")
        self.assertEqual(len(tied["resolution"]["competingRules"]), 2)

        # Explicit subscription billingMode overrides marker tie and resolves publisher supplement,
        # while still marking tied subscription markers as competing / ambiguous_tie.
        sub_old = {**sub_a, "version": "sub-old", "effectiveFrom": "2026-11-01T00:00:00Z"}
        explicit = explain_model_price(
            provider="deepseek",
            model="deepseek-v4-flash-0731",
            prices=IndexedModelPrices([sub_old, sub_a, sub_b, supplement]),
            at=at,
            billing_mode="subscription",
        )
        self.assertEqual(explicit["resolution"]["status"], "subscription")
        self.assertEqual(explicit["resolution"]["explanationCode"], "explicit_subscription_mode")
        self.assertIsNone(explicit["resolution"]["matchedRule"])
        self.assertEqual(explicit["resolution"]["why"]["competingCount"], 2)
        self.assertEqual(
            {rule["version"] for rule in explicit["resolution"]["competingRules"]},
            {"sub-a", "sub-b"},
        )
        by_ver = {v["version"]: v for v in explicit["savedVersions"]}
        for version in ("sub-a", "sub-b"):
            self.assertEqual(by_ver[version]["status"], "current")
            self.assertFalse(by_ver[version]["isSelected"])
            self.assertTrue(by_ver[version]["isCompeting"])
            self.assertIsNone(by_ver[version]["overriddenBy"])
            self.assertEqual(by_ver[version]["overrideReason"], "ambiguous_tie")
        self.assertEqual(by_ver["sub-old"]["status"], "past")
        self.assertEqual(by_ver["sub-old"]["overrideReason"], "newer_effective_from")
        self.assertIn(by_ver["sub-old"]["overriddenBy"]["version"], {"sub-a", "sub-b"})
        self.assertEqual(
            [(iv["status"], iv["explanationCode"], iv["transitionReason"]) for iv in explicit["intervals"]],
            [
                ("subscription", "explicit_subscription_mode", None),
                ("subscription", "subscription_marker_active", "subscription_marker_active"),
                ("subscription", "explicit_subscription_mode", "ambiguous_tie"),
            ],
        )
        lpe = explicit["resolution"]["listPriceEquivalent"]
        self.assertTrue(lpe["available"])
        self.assertEqual(lpe["pricingSource"], "archived_publisher")
        self.assertEqual(lpe["valuationBasis"], "publisher_base_rate")
        self.assertEqual(Decimal(lpe["rates"]["input"]), Decimal("0.22"))
        self.assertEqual(Decimal(lpe["rates"]["cacheReadInput"]), Decimal("0.007"))
        self.assertIsNotNone(lpe["publisherTariff"])

        # Invalid subscription marker + valid earlier marker under explicit billingMode=subscription
        sub_invalid = {**sub_a, "version": "sub-invalid", "effectiveFrom": None}
        explicit_invalid = explain_model_price(
            provider="deepseek",
            model="deepseek-v4-flash-0731",
            prices=IndexedModelPrices([sub_old, sub_invalid]),
            at=at,
            billing_mode="subscription",
        )
        self.assertEqual(explicit_invalid["resolution"]["status"], "subscription")
        self.assertEqual(explicit_invalid["resolution"]["competingRules"], [])
        inv_by_ver = {v["version"]: v for v in explicit_invalid["savedVersions"]}
        self.assertEqual(inv_by_ver["sub-old"]["status"], "shadowed")
        self.assertIsNone(inv_by_ver["sub-old"]["overriddenBy"])
        self.assertEqual(inv_by_ver["sub-old"]["overrideReason"], "bypassed_by_subscription_mode")
        self.assertEqual(inv_by_ver["sub-invalid"]["status"], "shadowed")
        self.assertEqual(inv_by_ver["sub-invalid"]["overrideReason"], "bypassed_by_subscription_mode")

    def test_missing_required_scalar_bucket_and_shadowed_invalid_legacy_unit(self):
        broken_legacy = {
            "provider": "vendor",
            "model": "m",
            "version": "legacy-bad-unit",
            "effectiveFrom": "2026-10-01T00:00:00Z",
            "currency": "EUR",
            "unitTokens": 1000000,
            "pricingPriority": 350,
            "input": "1",
            "output": "2",
        }
        manual = {
            "provider": "vendor",
            "model": "m",
            "version": "manual-good",
            "effectiveFrom": "2026-11-01T00:00:00Z",
            "pricingSource": "manual",
            "pricingPriority": 400,
            "currency": "USD",
            "unitTokens": 1000000,
            "input": "2",
            "output": "4",
        }
        prices = IndexedModelPrices([broken_legacy, manual])
        oct_res = explain_model_price(
            provider="vendor",
            model="m",
            prices=prices,
            at=datetime(2026, 10, 15, tzinfo=UTC),
        )
        self.assertEqual(oct_res["resolution"]["status"], "unknown")
        self.assertEqual(oct_res["resolution"]["reason"], "invalid_price_configuration")
        nov_res = explain_model_price(
            provider="vendor",
            model="m",
            prices=prices,
            at=datetime(2026, 11, 15, tzinfo=UTC),
        )
        self.assertEqual(nov_res["resolution"]["status"], "matched")
        self.assertEqual(nov_res["resolution"]["version"], "manual-good")

        missing_output = {
            **manual,
            "output": None,
        }
        missing = explain_model_price(
            provider="vendor",
            model="m",
            prices=IndexedModelPrices([missing_output]),
            at=datetime(2026, 11, 15, tzinfo=UTC),
        )
        self.assertEqual(missing["resolution"]["status"], "unknown")
        self.assertEqual(missing["resolution"]["reason"], "price_bucket_missing")
        self.assertEqual(missing["resolution"]["explanationCode"], "missing_required_rates")
