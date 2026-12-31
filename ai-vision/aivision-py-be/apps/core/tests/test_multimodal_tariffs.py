"""Multi-provider tariff and reported-cost contract."""
from decimal import Decimal

from django.test import SimpleTestCase

from apps.core.services.tariffs import TariffError, normalize_tariff
from apps.core.trace_query.langfuse.native import observation_wire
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
    attrs.setdefault("aivision.billing.mode", "pay_as_you_go")
    return normalize_usage(attrs, model="model", provider=provider, prices=prices,
                           observed_at=when)["cost"]


def media_call(price, operation="image_generation", **attrs):
    span = {
        "span_id": "media", "trace_id": "trace", "name": "Generate media",
        "start_time_unix_nano": "1770000000000000000",
        "end_time_unix_nano": "1770000001000000000",
        "attributes": {"gen_ai.operation.name": operation, "gen_ai.request.model": "model",
                       "gen_ai.provider.name": "supplier-a", **attrs},
    }
    return project_observation(span, project_id="space", prices=[price])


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
        missing = cost([price], **{"gen_ai.usage.output_tokens": 20})
        self.assertEqual((missing["reason"], missing.get("knownSubtotal")), ("usage_missing", "0.00008"))

    def test_missing_token_bucket_excludes_only_its_dependent_base(self):
        for base, bucket, field in (
            ("input", "cacheReadInput", "cache_read_input_tokens"),
            ("input", "cacheWriteInput", "cache_write_input_tokens"),
            ("output", "reasoning", "reasoning_tokens"),
        ):
            price = tariff_price("supplier-a", currency="USD", rates={
                base: {"price": "2"}, bucket: {"price": "0.1"}, "images": {"price": "1"},
            })
            attrs = {"aivision.billing.mode": "pay_as_you_go", "aivision.billing.usage": {"images": 2},
                     f"gen_ai.usage.{base}_tokens": 100}
            for count, total in ((None, None), (0, "2.0002"), (100, "2.00001")):
                with self.subTest(bucket=bucket, count=count):
                    measured = {} if count is None else {f"gen_ai.usage.{field}": count}
                    call = media_call(price, **attrs, **measured)
                    span = call["usage"]["cost"]
                    trace = aggregate_usage([call])
                    self.assertEqual((span["total"], trace["cost"]["total"]), (total, total))
                    coverage = trace["costCoverage"]
                    self.assertEqual(coverage["knownCostCalls"], int(count is not None))
                    self.assertEqual(coverage["knownSubtotal"], total or "2")
                    if count is None:
                        self.assertEqual((span["reason"], span["knownSubtotal"], span["details"]),
                                         ("usage_missing", "2", {"images": "2"}))
                        inventory = project_pricing_groups([call])[0]["values"]
                        self.assertEqual(inventory["knownSubtotal"], "2000000000000")

    def test_missing_cache_read_preserves_measured_write_and_inclusive_context_tier(self):
        price = tariff_price("supplier-a", currency="USD", rates={
            "input": {"price": "2"}, "cacheReadInput": {"price": "0.1"}, "cacheWriteInput": {"price": "4"},
            "output": {"price": "1"}, "images": {"price": "1"},
        }, overrides=[{"when": {"aboveInputTokens": 99}, "rates": {"images": {"price": "3"}}}])
        attrs = {"gen_ai.usage.input_tokens": 100, "gen_ai.usage.cache_write_input_tokens": 25,
                 "gen_ai.usage.output_tokens": 30, "aivision.billing.usage": {"images": 2}}
        partial = cost([price], **attrs)
        self.assertEqual(partial["details"], {"cacheWriteInput": "0.0001", "output": "0.00003", "images": "6"})
        self.assertEqual((partial["total"], partial["knownSubtotal"]), (None, "6.00013"))
        attrs["gen_ai.usage.cache_write_input_tokens"] = 101
        self.assertEqual(cost([price], **attrs)["reason"], "overlapping_usage_buckets")

    def test_image_quality_is_required_only_for_positive_image_usage(self):
        price = tariff_price("supplier-a", currency="USD",
                             rates={"input": {"price": "2"}, "images": {"price": "1"}},
                             overrides=[{"when": {"dimensions": {"quality": "hd"}},
                                         "rates": {"images": {"price": "3"}}}])
        attrs = {"gen_ai.usage.input_tokens": 100, "aivision.billing.usage": {"images": 0}}
        self.assertEqual(cost([price], **attrs)["total"], "0.0002")
        attrs["aivision.billing.usage"] = {"images": 1}
        partial = cost([price], **attrs)
        self.assertEqual((partial["total"], partial["reason"], partial.get("knownSubtotal")),
                         (None, "tariff_condition_missing", "0.0002"))
        attrs["aivision.billing.dimensions"] = {"quality": "hd"}
        self.assertEqual(cost([price], **attrs)["total"], "3.0002")

    def test_later_override_can_resolve_an_uncertain_rate_for_one_meter(self):
        price = tariff_price("supplier-a", currency="USD",
                             rates={"images": {"price": "1"}, "requests": {"price": "2"}},
                             overrides=[
                                 {"when": {"dimensions": {"quality": "hd"}},
                                  "rates": {"images": {"price": "3"}, "requests": {"price": "4"}}},
                                 {"when": {"dimensions": {"tier": "pro"}}, "rates": {"images": {"price": "5"}}},
                             ])
        attrs = {"aivision.billing.usage": {"images": 2, "requests": 1},
                 "aivision.billing.dimensions": {"tier": "pro"}}
        result = cost([price], **attrs)
        self.assertEqual((result["total"], result["knownSubtotal"], result["details"]), (None, "10", {"images": "10"}))
        attrs["aivision.billing.usage"]["requests"] = 0
        self.assertEqual(cost([price], **attrs)["total"], "10")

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
                 "aivision.billing.usage": "not-json",
                 "gen_ai.usage.total_cost": "7", "aivision.billing.mode": "pay_as_you_go"}
        result = cost([], **attrs)
        self.assertEqual((result["source"], result["nativeCurrency"], Decimal(result["total"])),
                         ("reported", "CNY", Decimal("1.25")))
        self.assertEqual(cost([], **{"aivision.billing.cost": '{"currency":"CNY","total":"10"}'})["reason"],
                         "invalid_reported_cost")
        plan = cost([], **{**attrs, "aivision.billing.mode": "subscription"})
        self.assertIsNone(plan["total"])
        self.assertEqual((plan["reportedCost"]["total"], plan["reportedCost"]["nativeTotal"]), ("1.25", "10"))

    def test_media_span_participates_in_canonical_inventory(self):
        price = tariff_price("supplier-a", currency="USD", rates={"images": {"price": "0.05"}})
        observation = media_call(price, **{"aivision.billing.usage": '{"images": 2}',
                                           "aivision.billing.mode": "pay_as_you_go"})
        self.assertEqual(observation["type"], "GENERATION")
        self.assertEqual(observation["usage"]["cost"]["total"], "0.1")
        coverage = aggregate_usage([observation])["costCoverage"]
        self.assertEqual((coverage["billableCalls"], coverage["knownCostCalls"], coverage["manualCalls"]), (1, 1, 1))
        group = project_pricing_groups([observation])[0]
        self.assertEqual((group["provider"], group["model"]), ("supplier-a", "model"))

    def test_operation_alone_cannot_establish_per_call_billing(self):
        price = tariff_price("supplier-a", currency="USD", rates={"requests": {"price": "0.05"}})
        for operation in ("image_generation", "video_generation", "audio_generation",
                          "speech_synthesis", "speech_recognition", "model_request"):
            with self.subTest(operation=operation):
                unclassified = media_call(price, operation, **{"gen_ai.usage.total_cost": "2"})
                self.assertEqual(unclassified["type"], "GENERATION")
                self.assertEqual(unclassified["usage"]["cost"]["reason"], "cost_missing")
                self.assertIsNone(aggregate_usage([unclassified])["costCoverage"]["knownSubtotal"])
                paid = media_call(price, operation, **{"aivision.billing.mode": "pay_as_you_go",
                                                      "aivision.billing.usage": {"requests": 1}})
                self.assertEqual(paid["usage"]["cost"]["total"], "0.05")
                chain = media_call(price, operation, **{"gen_ai.span.kind": "CHAIN", "gen_ai.usage.total_cost": "2"})
                self.assertEqual(chain["usage"]["cost"]["reportedCost"]["total"], "2")
                self.assertIsNone(aggregate_usage([chain])["cost"]["total"])

    def test_billing_objects_require_mode_even_on_existing_model_calls(self):
        price = tariff_price("supplier-a", currency="USD", rates={"images": {"price": "1"}})
        for operation, kind in (("image_generation", "LLM"), ("chat", "GENERATION"), ("embeddings", "EMBEDDING")):
            attrs = {"gen_ai.span.kind": kind, "gen_ai.usage.total_cost": "7"}
            legacy = media_call(price, operation, **attrs)
            self.assertEqual(legacy["usage"]["cost"]["total"], "7")
            for key, value, evidence in (("usage", {"images": 2}, "7"), ("dimensions", {"size": "large"}, "7"),
                                         ("cost", {"currency": "USD", "total": "3"}, "3")):
                with self.subTest(operation=operation, key=key):
                    call = media_call(price, operation, **{**attrs, f"aivision.billing.{key}": value})
                    self.assertEqual(call["usage"]["cost"]["reportedCost"]["total"], evidence)
                    self.assertIsNone(aggregate_usage([call])["costCoverage"]["knownSubtotal"])
        usage_only = media_call(price, "chat", **{"aivision.billing.usage": {"images": 2}})
        self.assertIsNone(usage_only["usage"]["cost"]["total"])
        legacy_outline = media_call(price, "chat", **{
            "gen_ai.usage.total_cost": "9",
            "aivision.normalization.sources": {"aivision.billing.cost": "langfuse.observation.metadata.aivisionBillingCost"},
        })
        self.assertIsNone(legacy_outline["usage"]["cost"]["total"])

    def test_unpriced_cache_keeps_the_same_subtotal_and_source_as_scalar_prices(self):
        price = tariff_price("supplier-a", currency="USD",
                             rates={"input": {"price": "2"}, "output": {"price": "4"}})
        legacy = {key: value for key, value in price.items() if key != "tariff"}
        legacy.update(unitTokens=1000000, input="2", output="4")
        attrs = {"gen_ai.usage.input_tokens": 100, "gen_ai.usage.output_tokens": 20,
                 "gen_ai.usage.cache_read.input_tokens": 40}
        actual = cost([price], **attrs)
        self.assertEqual(actual, cost([legacy], **attrs))
        self.assertEqual(actual["knownSubtotal"], "0.0002")
        attrs.update({"gen_ai.usage.cache_read.input_tokens": 100, "gen_ai.usage.reasoning_tokens": 20})
        self.assertIsNone(cost([price], **attrs).get("knownSubtotal"))

    def test_invalid_metered_usage_cannot_produce_a_complete_estimate(self):
        price = tariff_price("supplier-a", currency="USD", rates={"images": {"price": "1"}})
        legacy = {key: value for key, value in price.items() if key != "tariff"}
        legacy.update(unitTokens=1000000, input="2", output="4")
        tokens = {"gen_ai.usage.input_tokens": 100, "gen_ai.usage.output_tokens": 20}
        for usage in ("not-json", "[]", None, '{"images":"bad","images":1}', {"gpuSeconds": 2},
                      {"images": 2, "gpuSeconds": 3}, {"images": 1, "audioSeconds": "bad"},
                      {"images": "bad"}, {"images": -1}, {"images": "NaN"}, {"images": "Infinity"},
                      {"images": None}, {"images": True}):
            for rule, attrs in ((legacy, tokens), (price, {})):
                with self.subTest(usage=usage, tariff="tariff" in rule):
                    result = cost([rule], **{**attrs, "aivision.billing.usage": usage})
                    self.assertEqual((result["total"], result["reason"]), (None, "invalid_metered_usage"))

    def test_missing_input_preserves_discounted_and_converted_image_subtotal(self):
        price = tariff_price("supplier-a", currency="CNY", usdPerCurrencyUnit="0.125", discount="0.8",
                             rates={"input": {"price": "2"}, "images": {"price": "1.25"}})
        call = media_call(price, **{"aivision.billing.mode": "pay_as_you_go",
                                   "aivision.billing.usage": {"images": 2}})
        result = call["usage"]["cost"]
        self.assertIsNone(result["total"])
        self.assertIsNone(result.get("nativeTotal"))
        self.assertEqual((result.get("knownSubtotal"), result.get("details")), ("0.25", {"images": "0.25"}))
        coverage = aggregate_usage([call])["costCoverage"]
        self.assertEqual((coverage["knownCostCalls"], coverage["knownSubtotal"]), (0, "0.25"))
        self.assertEqual(coverage["partialCostSources"], {"manual": 1})
        self.assertEqual(coverage["unknownReasons"], {"usage_missing": 1})

    def test_missing_meter_prices_preserve_only_converted_priced_usage(self):
        price = tariff_price("supplier-a", currency="CNY", usdPerCurrencyUnit="0.125",
                             discount="0.5", rates={"images": {"price": "2"}})
        for extra in ({"aivision.billing.usage": {"images": 2, "requests": 1}},
                      {"gen_ai.usage.input_tokens": 100}, {"gen_ai.usage.output_tokens": 1},
                      {"gen_ai.usage.reasoning_tokens": 3}):
            with self.subTest(extra=extra):
                call = media_call(price, **{"aivision.billing.mode": "pay_as_you_go",
                                           "aivision.billing.usage": {"images": 2}, **extra})
                result = call["usage"]["cost"]
                self.assertIsNone(result["total"])
                self.assertIsNone(result.get("nativeTotal"))
                self.assertEqual((result["knownSubtotal"], result["details"]), ("0.25", {"images": "0.25"}))
                coverage = aggregate_usage([call])["costCoverage"]
                self.assertEqual((coverage["knownCostCalls"], coverage["knownSubtotal"]), (0, "0.25"))
                self.assertEqual(coverage["partialCostSources"], {"manual": 1})
                self.assertEqual(coverage["unknownReasons"], {"price_bucket_missing": 1})

    def test_token_and_media_components_are_independent(self):
        price = tariff_price("supplier-a", currency="USD", rates={
            "images": {"price": "0.1"}, "input": {"price": "2"}, "output": {"price": "4"},
        })
        attrs = {"gen_ai.usage.input_tokens": 100, "gen_ai.usage.output_tokens": 20,
                 "aivision.billing.usage": {"images": 2}, "gen_ai.usage.input_cost": "0.0002"}
        result = cost([price], **attrs)
        self.assertEqual((result["total"], result["input"], result["output"]), ("0.20028", "0.0002", "0.00008"))
        self.assertEqual(result["reportedCost"]["input"], "0.0002")
        legacy = {key: value for key, value in price.items() if key != "tariff"}
        legacy.update(unitTokens=1000000, input="2", output="4")
        result = cost([legacy], **attrs)
        self.assertEqual((result["total"], result["knownSubtotal"]), (None, "0.00028"))

    def test_zero_quantities_and_explicit_free_rates_are_distinct_from_absent_prices(self):
        price = tariff_price("supplier-a", currency="USD", rates={"images": {"price": "0"}})
        for images, requests, total, subtotal in ((0, 0, "0", None), (0, 1, None, None), (1, 1, None, "0")):
            with self.subTest(images=images, requests=requests):
                result = cost([price], **{"aivision.billing.usage": {"images": images, "requests": requests}})
                self.assertEqual((result["total"], result.get("knownSubtotal")), (total, subtotal))

    def test_partial_reported_direction_does_not_mix_with_media_estimates(self):
        price = tariff_price("supplier-a", currency="CNY", usdPerCurrencyUnit="0.125",
                             rates={"images": {"price": "1"}})
        for direction in ("input", "output"):
            with self.subTest(direction=direction):
                call = media_call(price, **{"aivision.billing.mode": "pay_as_you_go",
                                           "aivision.billing.usage": {"images": 2},
                                           f"gen_ai.usage.{direction}_cost": "2"})
                result = call["usage"]["cost"]
                trace = aggregate_usage([call])
                for amount in (result, trace["cost"]):
                    self.assertIsNone(amount[direction])
                    self.assertIsNone(amount["total"])
                self.assertEqual(result["reportedCost"][direction], "2")
                self.assertEqual(trace["costCoverage"]["knownCostCalls"], 0)
                self.assertEqual(trace["costCoverage"]["knownSubtotal"], "0.25")

    def test_sdk_cost_fragments_do_not_settle_metered_calls(self):
        price = tariff_price("supplier-a", currency="CNY", usdPerCurrencyUnit="0.125", discount="0.8",
                             rates={"images": {"price": "1.25"}})
        for attrs in ({"langfuse.observation.cost_details": '{"input":2}'},
                      {"langfuse.observation.cost_details": '{"input":2,"output":1}'},
                      {"gen_ai.usage.input_cost": "2", "gen_ai.usage.output_cost": "1"}):
            with self.subTest(attrs=attrs):
                partial = cost([price], **attrs, **{"aivision.billing.usage": {"images": 2}})
                self.assertIsNone(partial["total"])
                self.assertEqual(partial["reportedCost"]["input"], "2")
                self.assertIsNone(partial["reportedCost"]["total"])
                self.assertEqual(partial["knownSubtotal"], "0.25")
                missing = cost([price], **attrs)
                self.assertEqual((missing["total"], missing["reason"]), (None, "usage_missing"))
                self.assertEqual(missing["reportedCost"]["input"], "2")
                settled = cost([price], **attrs, **{"gen_ai.usage.total_cost": "0"})
                self.assertEqual((settled["total"], settled["source"]), ("0", "reported"))
        extra = cost([price], **{"aivision.billing.usage": {"images": 2},
                                 "langfuse.observation.cost_details": '{"request_fee":2}'})
        self.assertEqual((extra["total"], extra["knownSubtotal"]), (None, "0.25"))
        self.assertEqual(extra["reportedCost"]["details"], {"request_fee": "2"})

    def test_sdk_cost_aliases_must_agree_before_reconciling_a_metered_call(self):
        for direction in ("input", "output"):
            price = tariff_price("supplier-a", currency="USD", rates={
                direction: {"price": "2"}, "images": {"price": "1"},
            })
            attrs = {"aivision.billing.mode": "pay_as_you_go", "aivision.billing.usage": {"images": 2},
                     f"gen_ai.usage.{direction}_tokens": 100}
            for alias, total in ((5, None), (0, None), ("2.00e-4", "2.0002")):
                with self.subTest(direction=direction, alias=alias):
                    details = {direction: 0.0002, f"{direction}_cost": alias}
                    call = media_call(price, **attrs, **{"langfuse.observation.cost_details": details})
                    span = call["usage"]["cost"]
                    trace = aggregate_usage([call])
                    self.assertEqual((span["total"], trace["cost"]["total"]), (total, total))
                    self.assertEqual(trace["costCoverage"]["knownCostCalls"], int(total is not None))
                    if total is None:
                        self.assertEqual(span["reason"], "price_bucket_missing")
                        self.assertEqual(span["reportedCost"]["details"],
                                         {direction: "0.0002", f"{direction}_cost": str(alias)})
                        self.assertNotIn("knownCostCalls", project_pricing_groups([call])[0]["values"])
            attrs["langfuse.observation.cost_details"] = {direction: 0.0002, f"{direction}_cost": 5}
            for settlement in ({"aivision.billing.cost": {"currency": "USD", "total": 0}},
                               {"gen_ai.usage.total_cost": 0}):
                settled = media_call(price, **attrs, **settlement)
                self.assertEqual(settled["usage"]["cost"]["total"], "0")
                self.assertEqual(aggregate_usage([settled])["costCoverage"]["knownCostCalls"], 1)

    def test_conflicting_sdk_totals_cannot_settle_a_call_or_fall_back_to_an_estimate(self):
        price = tariff_price("supplier-a", currency="USD", rates={"images": {"price": "1"}})
        attrs = {"aivision.billing.mode": "pay_as_you_go", "aivision.billing.usage": {"images": 2}}
        for first, second in ((0, 5), (5, 0)):
            with self.subTest(first=first):
                attrs["langfuse.observation.cost_details"] = {"total": first, "total_cost": second}
                call = media_call(price, **attrs)
                span = call["usage"]["cost"]
                trace = aggregate_usage([call])
                self.assertEqual((span["total"], span["reason"]), (None, "invalid_reported_cost"))
                self.assertIsNone(span["reportedCost"]["total"])
                self.assertEqual(span["reportedCost"]["details"], {"total": str(first), "total_cost": str(second)})
                self.assertNotIn("total", observation_wire(call)["costDetails"])
                self.assertIsNone(trace["cost"]["total"])
                self.assertIsNone(trace["costCoverage"]["knownSubtotal"])
                self.assertEqual(trace["costCoverage"]["knownCostCalls"], 0)
                self.assertNotIn("knownSubtotal", project_pricing_groups([call])[0]["values"])
                settled = media_call(price, **attrs, **{"aivision.billing.cost": {"currency": "USD", "total": 3}})
                self.assertEqual(aggregate_usage([settled])["cost"]["total"], "3")
        for raw in ('{"total":0,"total_cost":"bad"}', '{"total":-2}', '{"total":1e1000}',
                    '{"total":0.1,"total_cost":0.10000000000000001}'):
            with self.subTest(raw=raw):
                attrs["langfuse.observation.cost_details"] = raw
                invalid = cost([price], **attrs)
                self.assertEqual((invalid["total"], invalid["reason"]), (None, "invalid_reported_cost"))
        for details, expected in (({"total": 0}, "0"), ({"total_cost": 0}, "0"),
                                  ({"total": "5.00", "total_cost": "5e0"}, "5")):
            with self.subTest(details=details):
                attrs["langfuse.observation.cost_details"] = details
                trace = aggregate_usage([media_call(price, **attrs)])
                self.assertEqual((trace["cost"]["total"], trace["costCoverage"]["knownCostCalls"]), (expected, 1))

    def test_metered_sdk_aliases_are_compared_before_adding_token_subtotals(self):
        for direction, bucket, field, aliases in (
            ("input", "cacheReadInput", "cache_read_input_tokens", ("input_cache_read", "cached_tokens")),
            ("input", "cacheWriteInput", "cache_write_input_tokens", ("input_cache_creation", "cache_write_input_tokens")),
            ("output", "reasoning", "reasoning_tokens", ("output_reasoning", "output_reasoning_tokens")),
        ):
            with self.subTest(bucket=bucket):
                price = tariff_price("supplier-a", currency="USD", rates={
                    direction: {"price": "2"}, bucket: {"price": "0.1"}, "images": {"price": "1"},
                })
                details = {direction: "0.00012", f"{direction}_cost": "12e-5",
                           aliases[0]: "0.000004", aliases[1]: "4e-6"}
                attrs = {f"gen_ai.usage.{direction}_tokens": 100, f"gen_ai.usage.{field}": 40,
                         "aivision.billing.usage": {"images": 2}, "langfuse.observation.cost_details": details}
                self.assertEqual(cost([price], **attrs)["total"], "2.000124")
                details[aliases[1]] = "5"
                self.assertIsNone(cost([price], **attrs)["total"])
                for name in (direction, f"{direction}_cost"):
                    attrs["aivision.billing.mode"] = "pay_as_you_go"
                    attrs["langfuse.observation.cost_details"] = {name: "0.00012", aliases[0]: "0.000004"}
                    call = media_call(price, **attrs)
                    self.assertEqual(call["usage"]["cost"]["reportedCost"][direction], "0.000124")
                    trace = aggregate_usage([call])
                    self.assertEqual((trace["cost"]["total"], trace["costCoverage"]["knownCostCalls"]),
                                     ("2.000124", 1))
                # Equal directional sums cannot reconcile two incorrect components.
                attrs["langfuse.observation.cost_details"] = {direction: "0.000119", aliases[0]: "0.000005"}
                self.assertIsNone(cost([price], **attrs)["total"])
                # A standard OTel direction already includes its sub-buckets.
                attrs["langfuse.observation.cost_details"] = {aliases[0]: "0.000004"}
                attrs[f"gen_ai.usage.{direction}_cost"] = "0.000124"
                self.assertEqual(cost([price], **attrs)["total"], "2.000124")

    def test_partial_sdk_breakdowns_match_only_the_supplied_components(self):
        for direction, bucket, field, sdk_bucket in (
            ("input", "cacheReadInput", "cache_read_input_tokens", "input_cache_read"),
            ("input", "cacheWriteInput", "cache_write_input_tokens", "input_cache_creation"),
            ("output", "reasoning", "reasoning_tokens", "output_reasoning"),
        ):
            price = tariff_price("supplier-a", currency="USD", rates={
                direction: {"price": "2"}, bucket: {"price": "0.1"}, "images": {"price": "1"},
            })
            attrs = {"aivision.billing.mode": "pay_as_you_go", "aivision.billing.usage": {"images": 2},
                     f"gen_ai.usage.{direction}_tokens": 100, f"gen_ai.usage.{field}": 40}
            for name in (direction, f"{direction}_cost"):
                for details in ({}, {sdk_bucket: "0.000004"}, {name: "0.00012"},
                                {name: "0.00012", sdk_bucket: "0.000004"}):
                    with self.subTest(bucket=bucket, details=details):
                        call = media_call(price, **attrs, **{"langfuse.observation.cost_details": details})
                        span = call["usage"]["cost"]
                        trace = aggregate_usage([call])
                        self.assertEqual((span[direction], span["total"], span["reason"]),
                                         ("0.000124", "2.000124", None))
                        self.assertEqual((trace["cost"]["total"], trace["costCoverage"]["knownCostCalls"]),
                                         ("2.000124", 1))
                        if details:
                            self.assertEqual(span["reportedCost"]["details"], details)
            # A base charge equal to the inclusive amount is still wrong.
            for reported in ({"langfuse.observation.cost_details": {direction: "0.000124"}},
                             {f"gen_ai.usage.{direction}_cost": "0.00012"},
                             {"langfuse.observation.cost_details": {direction: "0.00012"},
                              f"gen_ai.usage.{direction}_cost": "0.00012"}):
                with self.subTest(bucket=bucket, reported=reported):
                    call = media_call(price, **attrs, **reported)
                    self.assertIsNone(call["usage"]["cost"]["total"])
                    trace = aggregate_usage([call])
                    self.assertEqual((trace["cost"]["total"], trace["costCoverage"]["knownCostCalls"]), (None, 0))

    def test_scalar_rule_reconciles_a_measured_zero_cache_charge(self):
        price = {"provider": "supplier-a", "model": "model", "version": "legacy",
                 "effectiveFrom": "2026-01-01T00:00:00Z", "currency": "USD", "unitTokens": 1000000,
                 "input": "2", "output": "2", "cacheReadInput": "0.1"}
        attrs = {"gen_ai.usage.input_tokens": 100, "gen_ai.usage.output_tokens": 0,
                 "aivision.billing.usage": {}, "langfuse.observation.cost_details": {"input_cache_read": 0}}
        self.assertIsNone(cost([price], **attrs)["total"])
        attrs["gen_ai.usage.cache_read_input_tokens"] = 0
        self.assertEqual(cost([price], **attrs)["total"], "0.0002")

    def test_matching_reported_token_directions_still_include_image_charge(self):
        price = tariff_price("supplier-a", currency="USD", rates={
            "input": {"price": "2"}, "output": {"price": "4"}, "images": {"price": "0.1"},
        })
        attrs = {"gen_ai.usage.input_tokens": 100, "gen_ai.usage.output_tokens": 20,
                 "langfuse.observation.cost_details": '{"input":0.0002,"output":0.00008}',
                 "aivision.billing.usage": {"images": 2}}
        estimate = cost([price], **attrs)
        self.assertEqual((estimate["total"], estimate["source"]), ("0.20028", "estimated"))
        self.assertEqual(estimate["reportedCost"]["output"], "0.00008")
        plan = cost([price], **attrs, **{"aivision.billing.mode": "subscription"})
        self.assertIsNone(plan["total"])
        self.assertEqual(plan["reportedCost"]["input"], "0.0002")
        self.assertIsNone(plan["reportedCost"]["total"])

    def test_invalid_tariff_fields(self):
        base = {"currency": "CNY", "usdPerCurrencyUnit": "0.125", "rates": {"images": {"price": "1"}}}
        for patch in ({"discount": "1.1"}, {"usdPerCurrencyUnit": "0"}, {"currency": "cny"},
                      {"rates": {"images": {"price": "-1"}}}, {"rates": {"images": {"price": 1, "per": 0}}},
                      {"overrides": [{"when": {}, "rates": {"images": {"price": 2}}}]},
                      {"rates": {"unrecognized": {"price": 1}}}):
            with self.subTest(patch=patch), self.assertRaises(TariffError):
                normalize_tariff({**base, **patch})
        for value in ("bad\x00value", "\ud800", " "):
            with self.subTest(value=value), self.assertRaises(TariffError):
                normalize_tariff({**base, "overrides": [
                    {"when": {"dimensions": {"size": value}}, "rates": base["rates"]},
                ]})
