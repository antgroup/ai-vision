"""Selected native calls expose the same conservative pricing as trace totals."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from apps.core.tests.test_model_pricing_semantics import official_price, price
from apps.core.tests.test_multimodal_tariffs import tariff_price
from apps.core.trace_query.signoz.provider import SignozTraceProvider
from apps.core.trace_query.semantics import usage as usage_semantics
from apps.core.trace_query.types import ObservationDetailQuery, SpanBatchQuery, TraceDetailQuery, TraceQueryServiceError


class NativeSpanPricingTests(SimpleTestCase):
    def setUp(self):
        self.space = SimpleNamespace(type=1, uuid="space-1")
        self.user = SimpleNamespace(observation_subject_id="subject")
        self.provider = SignozTraceProvider()
        self.call = {
            "trace_id": "trace", "span_id": "call", "name": "chat m",
            "start_time_unix_nano": "1790989323000000000",
            "end_time_unix_nano": "1790989324000000000",
            "resource": {"aivision.space.id": "space-1"},
            "attributes": {
                "langfuse.observation.type": "GENERATION", "gen_ai.provider.name": "vendor",
                "gen_ai.request.model": "m", "gen_ai.usage.input_tokens": 100,
                "gen_ai.usage.cache_read.input_tokens": 80, "gen_ai.usage.output_tokens": 20,
            },
        }

    def read(self, spans, prices, *, mode="trace"):
        client = Mock()
        client.get.side_effect = [
            {"traceId": "trace", "spans": deepcopy(spans)},
            {"data": [{"trace_id": "trace", "span_count": len(spans)}]},
        ]
        with (
            patch.object(self.provider, "_context", return_value=(client, {})),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            if mode == "batch":
                return self.provider.get_span_batch(SpanBatchQuery(self.space, self.user, {}, "trace", ["call"]))
            if mode == "observation":
                return self.provider.get_observation_detail(ObservationDetailQuery(self.space, self.user, {}, "call", "trace"))
            return self.provider.get_trace_detail(TraceDetailQuery(self.space, self.user, {}, "trace"))

    def image_outline(self, rows, *, prices=(), count=1, settled=True):
        client = Mock()
        call = {
            **self.call, "outline_pricing_evidence": "complete", "source_row_revision": "v1",
            "attributes": {"gen_ai.operation.name": "image_generation", "gen_ai.provider.name": "vendor",
                           "gen_ai.request.model": "m", "aivision.billing.mode": "pay_as_you_go",
                           "gen_ai.usage.total_cost": "9"},
        }
        if not settled:
            del call["attributes"]["gen_ai.usage.total_cost"]
        others = [{**call, "span_id": f"other-{i}", "parent_span_id": "call", "attributes": {}}
                  for i in range(128)]
        charged = [call, *[{**call, "span_id": f"charged-{i}"} for i in range(1, count)]]
        spans = charged + others
        client.get.side_effect = [
            {"view": "outline", "traceId": "trace", "spans": spans, "fullPreviewAvailable": False},
            {"view": "count", "traceId": "trace", "spanCount": len(spans)},
        ]
        client.post.return_value = {"spans": rows}
        with patch.object(self.provider, "_context", return_value=(client, {})):
            query = TraceDetailQuery(self.space, self.user, {"from": 1000, "to": 2000, "allow_outline": "1"}, "trace")
            detail = self.provider.get_trace_detail(query, _prices=prices)
        return detail, client

    def test_large_outline_uses_only_revision_matched_settlement_evidence(self):
        raw = {**self.call, "source_row_revision": "v1", "attributes": {
            "gen_ai.operation.name": "image_generation", "gen_ai.provider.name": "vendor",
            "gen_ai.request.model": "m", "aivision.billing.mode": "pay_as_you_go",
            "gen_ai.usage.total_cost": "9", "langfuse.observation.input": "private body",
            "aivision.billing.cost": '{"currency":"CNY","total":"3.20","usdPerCurrencyUnit":"0.125"}',
        }}
        full = self.read([raw], [])
        detail, client = self.image_outline([raw])
        self.assertFalse(detail["meta"]["fullPreviewAvailable"])
        self.assertEqual(detail["semantics"]["costCoverage"]["knownSubtotal"], "0.4")
        self.assertEqual(detail["spans"][0]["usage"]["cost"], full["spans"][0]["usage"]["cost"])
        self.assertNotIn("private body", str(detail))
        client.post.assert_called_once()
        self.assertEqual(client.post.call_args.kwargs["payload"]["span_ids"], ["call"])
        for rows in ([], [{**raw, "source_row_revision": "v2"}], [{**raw, "name": "changed"}]):
            coverage = self.image_outline(rows)[0]["semantics"]["costCoverage"]
            self.assertFalse(coverage["additive"])
            self.assertIsNone(coverage["knownSubtotal"])
        oversized, client = self.image_outline([], count=25)
        client.post.assert_not_called()
        self.assertFalse(oversized["semantics"]["costCoverage"]["additive"])
        with self.assertRaises(TraceQueryServiceError) as error:
            self.image_outline([{**raw, "resource": {"aivision.space.id": "other-space"}}])
        self.assertEqual(error.exception.code, 3019)

    def test_large_outline_preserves_measured_usage_and_conditional_rates(self):
        price = tariff_price("vendor", "m", currency="USD", rates={"images": {"price": "1"}},
                             overrides=[{"when": {"dimensions": {"quality": "hd"}},
                                         "rates": {"images": {"price": "2"}}}])
        raw = {**self.call, "source_row_revision": "v1", "attributes": {
            "gen_ai.operation.name": "image_generation", "gen_ai.provider.name": "vendor",
            "gen_ai.request.model": "m", "aivision.billing.mode": "pay_as_you_go",
        }, "payload": {"attributes": {"aivision.billing.usage": '{"images":2}',
                                      "aivision.billing.dimensions": '{"quality":"hd"}'}}}
        detail, _ = self.image_outline([raw], prices=[price], settled=False)
        self.assertEqual(detail["semantics"]["costCoverage"]["knownSubtotal"], "4")
        self.assertNotIn("payload", detail["spans"][0])

    def test_cached_subscription_call_keeps_equivalent_and_source_in_detail_and_batch(self):
        self.call["attributes"]["aivision.billing.mode"] = "subscription"
        prices = [official_price(cacheReadInput="0.1")]
        result = self.read([self.call], prices)
        span = result["spans"][0]
        self.assertIn("usage", span)
        cost = span["usage"]["cost"]
        self.assertIsNone(cost["total"])
        self.assertEqual(cost["listPriceEquivalent"]["total"], "0.000128")
        self.assertEqual(cost["listPriceEquivalent"]["pricingSource"], "official_catalog")
        self.assertEqual(span["costCoverage"], result["semantics"]["costCoverage"])
        self.assertEqual(span["costCoverage"]["listPriceEquivalentSources"], {"official_catalog": 1})
        self.assertEqual({key: value for key, value in span["attributes"].items()
                          if key != "langfuse.trace.tags"}, self.call["attributes"])
        for mode in ("batch", "observation"):
            with self.subTest(mode=mode):
                selected = self.read([self.call], prices, mode=mode)
                self.assertEqual(selected["spans"][0] if mode == "batch" else selected, span)

    def test_explicit_zero_is_visible_and_generic_rollup_has_no_call_price(self):
        self.call["attributes"]["gen_ai.usage.total_cost"] = "0"
        root = {**deepcopy(self.call), "span_id": "root", "attributes": {"langfuse.observation.type": "AGENT"}}
        self.call["parent_span_id"] = "root"
        result = self.read([root, self.call], [])
        selected = {span["span_id"]: span for span in result["spans"]}
        self.assertIn("usage", selected["call"])
        self.assertEqual(selected["call"]["usage"]["cost"]["total"], "0")
        self.assertEqual(selected["call"]["costCoverage"]["reportedCalls"], 1)
        self.assertNotIn("costCoverage", selected["root"])
        self.assertNotIn("usage", selected["root"])

    def test_selected_nested_call_retains_full_trace_ownership_warning(self):
        parent = {**deepcopy(self.call), "span_id": "parent"}
        self.call["parent_span_id"] = "parent"
        separate = {**deepcopy(self.call), "span_id": "separate", "parent_span_id": None}
        result = self.read([parent, self.call, separate], [price(cacheReadInput="0.1")])
        for span in result["spans"][:2]:
            self.assertIn("costCoverage", span)
            self.assertFalse(span["costCoverage"]["additive"])
            self.assertIsNone(span["costCoverage"]["knownSubtotal"])
        self.assertTrue(result["spans"][2]["costCoverage"]["additive"])
        self.assertEqual(result["spans"][2]["costCoverage"]["knownSubtotal"], "0.000128")
        self.assertFalse(result["semantics"]["costCoverage"]["additive"])

    def test_call_coverages_reuse_one_ownership_scan(self):
        calls = [{"traceId": "trace", "id": str(index), "type": "GENERATION",
                  "usage": {"cost": {"total": "0", "source": "reported"}}}
                 for index in range(100)]
        with patch.object(usage_semantics, "_nested_billable_calls",
                          wraps=usage_semantics._nested_billable_calls) as ownership:
            coverages = usage_semantics.observation_cost_coverages(calls)
        self.assertEqual(ownership.call_count, 1)
        self.assertEqual(len(coverages), 100)
        self.assertTrue(all(item["knownSubtotal"] == "0" for item in coverages.values()))

    def test_ownership_scan_bounds_parent_reads_in_a_deep_clipped_trace(self):
        parent_reads = 0

        class Observation(dict):
            def get(self, key, default=None):
                nonlocal parent_reads
                if key == "parentObservationId":
                    parent_reads += 1
                return super().get(key, default)

        chain = [Observation(id=str(i), traceId="trace", parentObservationId=str(i - 1),
                             type="SPAN", pricingEvidenceClipped=True) for i in range(4096)]
        self.assertEqual(usage_semantics.observation_cost_coverages(chain), {})
        self.assertEqual(parent_reads, 0)
        for call in chain[::4]:
            call.update(type="GENERATION", pricingEvidenceClipped=False)
        coverages = usage_semantics.observation_cost_coverages(chain)
        self.assertEqual(len(coverages), 1024)
        self.assertTrue(all(not coverage["additive"] for coverage in coverages.values()))
        self.assertLessEqual(parent_reads, 2 * len(chain))

    def test_cost_ownership_with_shared_paths_and_cycles(self):
        def node(identifier, parent, kind="SPAN", clipped=False):
            return {"traceId": "trace", "id": identifier, "parentObservationId": parent,
                    "type": kind, "pricingEvidenceClipped": clipped}

        observations = [
            node("cycle-call", "cycle-connector", "GENERATION"), node("cycle-connector", "cycle-call"),
            node("cycle-child", "cycle-connector", "EMBEDDING"),
            node("generic-x", "generic-y"), node("generic-y", "generic-x"),
            node("clipped", "generic-x", clipped=True), node("shared", "clipped"),
            node("left", "shared", "GENERATION"), node("right", "shared", "EMBEDDING"),
            node("sibling", "generic-x", "GENERATION"),
        ]
        for order in (observations, reversed(observations)):
            coverages = usage_semantics.observation_cost_coverages(order)
            for identifier in ("cycle-call", "cycle-child"):
                self.assertFalse(coverages[identifier]["additive"])
                self.assertNotIn("ownershipReason", coverages[identifier])
            for identifier in ("left", "right"):
                self.assertFalse(coverages[identifier]["additive"])
                self.assertEqual(coverages[identifier]["ownershipReason"], "outline_pricing_evidence_clipped")
            self.assertTrue(coverages["sibling"]["additive"])
