"""Multi-provider tariff and reported-cost contract."""
from decimal import Decimal

from django.test import SimpleTestCase

from apps.core.services.tariffs import TariffError, normalize_tariff
from apps.core.trace_query.semantics.observations import project_observation
from apps.core.trace_query.semantics.usage import aggregate_usage, normalize_usage
from apps.core.trace_query.pricing_inventory import project_pricing_groups


def tariff_price(provider, model="model", **tariff):
    return {
        "provider": provider, "model": model, "version": provider,
        "effectiveFrom": "2026-01-01T00:00:00Z", "pricingSource": "manual",
        "pricingPriority": 400, "currency": "USD",
        "tariff": normalize_tariff(tariff),
    }


def cost(prices, provider="supplier-a", when="2026-02-02T02:00:00Z", **attrs):
    return normalize_usage(attrs, model="model", provider=provider, prices=prices,
                           observed_at=when)["cost"]


class MultimodalTariffTests(SimpleTestCase):
    def test_same_model_different_suppliers_and_discount(self):
        a = tariff_price("supplier-a", currency="CNY", usdPerCurrencyUnit="0.125",
                         discount="0.5", rates={"images": {"price": "2"}})
        b = tariff_price("supplier-b", currency="CNY", usdPerCurrencyUnit="0.125",
                         discount="0.8", rates={"images": {"price": "3"}})
        attrs = {"aivision.billing.usage": '{"images": 4}'}
        result = cost([a, b], **attrs)
        self.assertEqual((result["nativeCurrency"], Decimal(result["nativeTotal"]), Decimal(result["total"])),
                         ("CNY", Decimal("4"), Decimal("0.5")))
        self.assertEqual(Decimal(cost([a, b], provider="supplier-b", **attrs)["total"]), Decimal("1.2"))
        self.assertEqual(cost([a, b], provider="unknown", **attrs)["reason"], "provider_unknown")

    def test_token_buckets_and_ordered_conditional_prices(self):
        price = tariff_price(
            "supplier-a", currency="USD", discount="0.5",
            rates={"input": {"price": "1"}, "output": {"price": "4"},
                   "cacheReadInput": {"price": "0.1"}, "cacheWriteInput": {"price": "2"}},
            overrides=[
                {"when": {"aboveInputTokens": 100},
                 "rates": {"input": {"price": "2"}}},
                {"when": {"window": {"timezone": "Asia/Shanghai", "weekdays": [0],
                                     "startMinute": 540, "endMinute": 720}},
                 "rates": {"output": {"price": "8"}}},
            ],
        )
        attrs = {"gen_ai.usage.input_tokens": 200, "gen_ai.usage.output_tokens": 20,
                 "gen_ai.usage.cache_read_input_tokens": 40, "gen_ai.usage.cache_write_input_tokens": 10}
        # Monday 10:00 Shanghai: 150 ordinary input, 40 read, 10 write, 20 output.
        result = cost([price], **attrs)
        self.assertEqual(Decimal(result["total"]), Decimal("0.000242"))
        self.assertEqual(Decimal(result["details"]["cacheReadInput"]), Decimal("0.000002"))
        self.assertEqual(Decimal(cost([price], when="2026-02-02T07:00:00Z", **attrs)["total"]),
                         Decimal("0.000202"))
        self.assertEqual(cost([price], **{"gen_ai.usage.output_tokens": 20})["reason"],
                         "tariff_condition_missing")

    def test_video_resolution_audio_and_requests_are_measured(self):
        price = tariff_price("supplier-a", currency="USD",
                             rates={"videoSeconds": {"price": "0.2"}, "requests": {"price": "0.01"}},
                             overrides=[{"when": {"dimensions": {"resolution": "1080p"}},
                                         "rates": {"videoSeconds": {"price": "0.5"}}}])
        attrs = {"aivision.billing.usage": '{"videoSeconds":"2.5","requests":1}',
                 "aivision.billing.dimensions": '{"resolution":"1080p"}'}
        self.assertEqual(Decimal(cost([price], **attrs)["total"]), Decimal("1.26"))
        self.assertEqual(cost([price], **{"aivision.billing.usage": attrs["aivision.billing.usage"]})["reason"],
                         "tariff_condition_missing")
        self.assertEqual(cost([price], **{**attrs, "aivision.billing.dimensions": {"resolution": None}})["reason"],
                         "tariff_condition_missing")
        for meter, quantity in (("audioSeconds", "12.5"), ("characters", 500),
                                ("embeddingTokens", 1200), ("requests", 1)):
            with self.subTest(meter=meter):
                p = tariff_price("supplier-a", currency="USD", rates={meter: {"price": "0.01", "per": 1}})
                result = cost([p], **{"aivision.billing.usage": {meter: quantity}})
                self.assertEqual(Decimal(result["total"]), Decimal(str(quantity)) * Decimal("0.01"))
                self.assertEqual(cost([p])["reason"], "usage_missing")

    def test_reported_actual_cost_supersedes_estimate_and_keeps_native_amount(self):
        attrs = {"aivision.billing.cost": '{"currency":"CNY","total":"10","usdPerCurrencyUnit":"0.125"}',
                 "aivision.billing.mode": "pay_as_you_go"}
        result = cost([], **attrs)
        self.assertEqual((result["source"], result["nativeCurrency"], Decimal(result["total"])),
                         ("reported", "CNY", Decimal("1.25")))
        self.assertEqual(cost([], **{"aivision.billing.cost": '{"currency":"CNY","total":"10"}'})["reason"],
                         "invalid_reported_cost")
        self.assertIsNone(cost([], **{**attrs, "aivision.billing.mode": "subscription"})["total"])

    def test_media_span_participates_in_canonical_inventory(self):
        price = tariff_price("supplier-a", currency="USD", rates={"images": {"price": "0.05"}})
        span = {
            "span_id": "image", "trace_id": "trace", "name": "Generate image",
            "start_time_unix_nano": "1770000000000000000",
            "end_time_unix_nano": "1770000001000000000",
            "attributes": {"gen_ai.operation.name": "image_generation", "gen_ai.request.model": "model",
                           "gen_ai.provider.name": "supplier-a", "aivision.billing.usage": '{"images": 2}'},
        }
        observation = project_observation(span, project_id="space", prices=[price])
        self.assertEqual(observation["type"], "GENERATION")
        self.assertEqual(observation["usage"]["cost"]["total"], "0.1")
        coverage = aggregate_usage([observation])["costCoverage"]
        self.assertEqual((coverage["billableCalls"], coverage["knownCostCalls"], coverage["manualCalls"]), (1, 1, 1))
        group = project_pricing_groups([observation])[0]
        self.assertEqual((group["provider"], group["model"]), ("supplier-a", "model"))

    def test_invalid_tariff_fields(self):
        base = {"currency": "CNY", "usdPerCurrencyUnit": "0.125", "rates": {"images": {"price": "1"}}}
        for patch in ({"discount": "1.1"}, {"usdPerCurrencyUnit": "0"}, {"currency": "cny"},
                      {"rates": {"images": {"price": "-1"}}}, {"rates": {"images": {"price": 1, "per": 0}}},
                      {"overrides": [{"when": {}, "rates": {"images": {"price": 2}}}]},
                      {"rates": {"unrecognized": {"price": 1}}}):
            with self.subTest(patch=patch), self.assertRaises(TariffError):
                normalize_tariff({**base, **patch})
