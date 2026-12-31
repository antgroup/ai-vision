"""Tests for verified trace-outline reuse across direct model-span lookups."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import io
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import requests
from django.test import SimpleTestCase, override_settings

from apps.core.tests.test_model_pricing_semantics import official_price, price
from apps.core.trace_query.signoz.outline_cache import (
    CachedOutlineSnapshot,
    CachedOutlineSpan,
    DirectSpanOutlineCache,
    clear_direct_outline_cache,
    get_direct_outline_cache,
)
from apps.core.trace_query.signoz.provider import (
    TRACE_REVISION_PROOF_TIMEOUT_SECONDS,
    SignozTraceProvider,
    _SigNozClient,
)
from apps.core.trace_query.types import (
    ObservationDetailQuery,
    SpanBatchQuery,
    TraceDetailQuery,
    TraceQueryServiceError,
)

TRACE_ID_1 = "0123456789abcdef0123456789abcdef"
TRACE_ID_2 = "fedcba9876543210fedcba9876543210"
LIST_METADATA_PATH = "/api/v1/ai-vision/traces/read-model/list-metadata"


def _billing_batch(spans, payload):
    return {"spans": [deepcopy(span) for span in spans if span["span_id"] in payload["span_ids"]]}


def _model_span(
    span_id: str,
    *,
    trace_id: str = TRACE_ID_1,
    parent_span_id: str = "root",
    space_id: str = "space-1",
    agent_id: str = "agent-1",
    revision: str | None = "rev-1",
    obs_type: str = "GENERATION",
    model: str = "m",
    provider: str = "vendor",
    input_tokens: int = 100,
    output_tokens: int = 20,
    cache_read_tokens: int = 0,
    extra_attributes: dict | None = None,
    extra_resource: dict | None = None,
    status: dict | None = None,
    outline_pricing_evidence: str = "complete",
) -> dict:
    attrs = {
        "langfuse.observation.type": obs_type,
        "gen_ai.provider.name": provider,
        "gen_ai.request.model": model,
        "gen_ai.usage.input_tokens": input_tokens,
        "gen_ai.usage.output_tokens": output_tokens,
    }
    if cache_read_tokens:
        attrs["gen_ai.usage.cache_read.input_tokens"] = cache_read_tokens
    if extra_attributes:
        attrs.update(extra_attributes)
    resource = {"aivision.space.id": space_id, "aivision.agent.id": agent_id}
    if extra_resource:
        resource.update(extra_resource)
    span = {
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_span_id": parent_span_id,
        "name": f"call-{span_id}",
        "start_time_unix_nano": "1790989323000000000",
        "end_time_unix_nano": "1790989324000000000",
        "resource": resource,
        "attributes": attrs,
        "outline_pricing_evidence": outline_pricing_evidence,
    }
    if revision is not None:
        span["source_row_revision"] = revision
    if status is not None:
        span["status"] = status
    return span


def _root_span(
    *,
    trace_id: str = TRACE_ID_1,
    space_id: str = "space-1",
    agent_id: str = "agent-1",
    revision: str | None = "rev-root",
    extra_attributes: dict | None = None,
    extra_resource: dict | None = None,
    status: dict | None = None,
    outline_pricing_evidence: str = "complete",
) -> dict:
    attrs = {"langfuse.observation.type": "AGENT"}
    if extra_attributes:
        attrs.update(extra_attributes)
    resource = {"aivision.space.id": space_id, "aivision.agent.id": agent_id}
    if extra_resource:
        resource.update(extra_resource)
    span = {
        "trace_id": trace_id,
        "span_id": "root",
        "parent_span_id": "",
        "name": "root",
        "start_time_unix_nano": "1790989320000000000",
        "end_time_unix_nano": "1790989325000000000",
        "resource": resource,
        "attributes": attrs,
        "outline_pricing_evidence": outline_pricing_evidence,
    }
    if revision is not None:
        span["source_row_revision"] = revision
    if status is not None:
        span["status"] = status
    return span


class DirectSpanOutlineCacheTests(SimpleTestCase):
    def setUp(self):
        clear_direct_outline_cache()
        self.addCleanup(clear_direct_outline_cache)
        self.provider = SignozTraceProvider()
        self.space = SimpleNamespace(type=1, uuid="space-1")
        self.user = SimpleNamespace(id=1, uuid="user-1", observation_subject_id="sub-1")
        self.config = {
            "endpoint": "http://signoz-query:8080",
            "api_key": "secret-key-1",
            "agent_product_filter": "Codex",
        }
        self.base_params = {
            "from": 1000,
            "to": 2000,
            "agent_product": "Codex",
            "agent_uuid": "agent-1",
        }

    def _make_client(
        self,
        outline_spans,
        *,
        endpoint="http://signoz-query:8080",
        api_key="secret-key-1",
        source_revision: int = 10,
        maintenance_generation: int = 1,
        metadata_span_count: int | None = None,
        metadata_user: str = "sub-1",
        metadata_product: str = "Codex",
        metadata_agent: str | None = None,
        metadata_response: Any = None,
        metadata_error: Exception | None = None,
    ):
        client = Mock()
        client.endpoint = endpoint
        client.api_key = api_key
        trace_id = outline_spans[0]["trace_id"]
        default_agent = metadata_agent or outline_spans[0]["resource"].get("aivision.agent.id", "agent-1")

        def fake_get(path, *, params=None, **_kwargs):
            params = params or {}
            if path == LIST_METADATA_PATH:
                if metadata_error is not None:
                    raise metadata_error
                if metadata_response is not None:
                    return (
                        metadata_response(params)
                        if callable(metadata_response)
                        else deepcopy(metadata_response)
                    )
                return {
                    "supported": True,
                    "contract": "native-trace-list-metadata-v1",
                    "space_id": params["space_id"],
                    "trace_id": params["trace_id"],
                    "from": params["from"],
                    "to": params["to"],
                    "source_revision": source_revision,
                    "maintenance_generation": maintenance_generation,
                    "source_user_id": metadata_user,
                    "source_agent_product": metadata_product,
                    "scope_valid": True,
                    "span_count": (
                        metadata_span_count
                        if metadata_span_count is not None
                        else len(outline_spans)
                    ),
                    "agent_uuid": default_agent,
                }
            view = params.get("view")
            if view == "outline":
                return {"traceId": trace_id, "view": "outline", "spans": deepcopy(outline_spans)}
            if view == "count":
                return {"traceId": trace_id, "view": "count", "spanCount": len(outline_spans)}
            raise AssertionError(f"Unexpected GET {path} params={params}")

        client.get.side_effect = fake_get
        client.post = Mock(wraps=lambda path, *, payload: _billing_batch(outline_spans, payload))
        return client

    def _outline_call_count(self, client: Mock) -> int:
        return sum(
            1 for call in client.get.call_args_list
            if (call.kwargs.get("params") or {}).get("view") == "outline"
        )

    def _count_call_count(self, client: Mock) -> int:
        return sum(
            1 for call in client.get.call_args_list
            if (call.kwargs.get("params") or {}).get("view") == "count"
        )

    def _metadata_call_count(self, client: Mock) -> int:
        return sum(
            1 for call in client.get.call_args_list
            if call.args and call.args[0] == LIST_METADATA_PATH
        )

    def test_repeated_model_span_clicks_reuse_outline_with_identical_usage_and_cost(self):
        root = _root_span()
        gen_1 = _model_span("gen-1", revision="rev-g1", obs_type="GENERATION", input_tokens=100, output_tokens=20)
        emb_1 = _model_span("emb-1", revision="rev-e1", obs_type="EMBEDDING", input_tokens=200, output_tokens=0)
        nested = _model_span("gen-nested", parent_span_id="gen-1", revision="rev-gn", obs_type="GENERATION", input_tokens=50, output_tokens=10)
        sub_call = _model_span(
            "gen-sub",
            revision="rev-gs",
            obs_type="GENERATION",
            input_tokens=100,
            cache_read_tokens=80,
            output_tokens=20,
            extra_attributes={"aivision.billing.mode": "subscription"},
        )
        outline_spans = [root, gen_1, emb_1, nested, sub_call]
        prices = [price(input="1", output="2"), official_price(cacheReadInput="0.1")]

        # Compute uncached baseline results first with caching disabled.
        baseline = {}
        with override_settings(AIVISION_DIRECT_OUTLINE_CACHE_TTL_SECONDS=0):
            for span in (gen_1, emb_1, nested, sub_call):
                client = self._make_client(outline_spans)
                direct_body = {**deepcopy(span), "attributes": {**span["attributes"], "langfuse.observation.output": f"body-{span['span_id']}"}}
                client.post.return_value = {"spans": [direct_body]}
                with (
                    patch.object(self.provider, "_context", return_value=(client, self.config)),
                    patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
                ):
                    result = self.provider.get_span_batch(
                        SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, [span["span_id"]])
                    )
                self.assertEqual(self._outline_call_count(client), 1)
                self.assertEqual(self._metadata_call_count(client), 0)
                baseline[span["span_id"]] = result["spans"][0]

        # Now run repeated clicks with caching enabled across fresh client instances
        # sharing the same endpoint + API key (simulating separate HTTP requests).
        outline_fetches = 0
        count_fetches = 0
        for index, span in enumerate((gen_1, emb_1, nested, sub_call)):
            client = self._make_client(outline_spans)
            direct_body = {**deepcopy(span), "attributes": {**span["attributes"], "langfuse.observation.output": f"body-{span['span_id']}"}}
            client.post.return_value = {"spans": [direct_body]}
            with (
                patch.object(self.provider, "_context", return_value=(client, self.config)),
                patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
            ):
                result = self.provider.get_span_batch(
                    SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, [span["span_id"]])
                )
            outline_fetches += self._outline_call_count(client)
            count_fetches += self._count_call_count(client)
            self.assertEqual(self._metadata_call_count(client), 1)
            self.assertEqual(result["spans"][0], baseline[span["span_id"]], f"mismatch on click {index}")

        self.assertEqual(outline_fetches, 1)
        self.assertEqual(count_fetches, 1)

    def test_trace_detail_outline_warms_cache_for_first_direct_model_span_click(self):
        root = _root_span()
        gen_1 = _model_span("gen-1", revision="rev-g1")
        emb_1 = _model_span("emb-1", revision="rev-e1", obs_type="EMBEDDING")
        outline_spans = [root, gen_1, emb_1]
        prices = [price(input="1", output="2")]

        # Step 1: Opening Trace Detail drawer with allow_outline=1 and media_view=1.
        detail_client = self._make_client(outline_spans, source_revision=10)
        with (
            patch.object(self.provider, "_context", return_value=(detail_client, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            detail = self.provider.get_trace_detail(
                TraceDetailQuery(
                    self.space,
                    self.user,
                    {**self.base_params, "allow_outline": "1", "media_view": "1"},
                    TRACE_ID_1,
                )
            )
        self.assertEqual(self._outline_call_count(detail_client), 1)
        self.assertEqual(self._metadata_call_count(detail_client), 1)
        detail_client.post.assert_called_once()
        self.assertEqual(detail_client.post.call_args.kwargs["payload"]["span_ids"], ["gen-1", "emb-1"])
        # Mutating the returned detail dict must never corrupt the cached snapshot.
        detail["spans"][1]["source_row_revision"] = "corrupted-by-caller"
        detail["spans"][1]["parent_span_id"] = "mutated"

        # Step 2: Direct model span clicks verify trace revision via list-metadata
        # and reuse the warmed outline with zero outline/count GETs.
        for target in (gen_1, emb_1):
            click_client = self._make_client(outline_spans, source_revision=10)
            click_client.post.return_value = {"spans": [deepcopy(target)]}
            with (
                patch.object(self.provider, "_context", return_value=(click_client, self.config)),
                patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
            ):
                result = self.provider.get_observation_detail(
                    ObservationDetailQuery(
                        self.space,
                        self.user,
                        {**self.base_params, "lookup": "direct", "media_view": "1"},
                        target["span_id"],
                        TRACE_ID_1,
                    )
                )
            self.assertEqual(self._outline_call_count(click_client), 0)
            self.assertEqual(self._count_call_count(click_client), 0)
            self.assertEqual(self._metadata_call_count(click_client), 1)
            click_client.post.assert_called_once()
            self.assertIn("usage", result)
            self.assertIn("costCoverage", result)
            self.assertTrue(result["costCoverage"]["additive"])

    def test_late_nested_child_invalidates_cached_outline_even_when_parent_revision_unchanged(self):
        """Regression test for PR #588 P2: late child C arrives under P while P stays at revision 102."""
        root = _root_span(revision="101")
        parent_p = _model_span("span-p", revision="102", input_tokens=100, output_tokens=20)
        child_c = _model_span(
            "span-c",
            parent_span_id="span-p",
            revision="103",
            input_tokens=50,
            output_tokens=10,
        )
        prices = [price(input="1", output="2")]

        # Step 1: Warm the cache via allow_outline=1 with only [root, P].
        warm_client = self._make_client([root, parent_p], source_revision=10)
        with (
            patch.object(self.provider, "_context", return_value=(warm_client, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            warmed = self.provider.get_trace_detail(
                TraceDetailQuery(
                    self.space,
                    self.user,
                    {**self.base_params, "allow_outline": "1"},
                    TRACE_ID_1,
                )
            )
        self.assertTrue(warmed["spans"][1]["costCoverage"]["additive"])
        self.assertEqual(warmed["spans"][1]["costCoverage"]["knownSubtotal"], "0.00014")

        # Step 2: Late nested generation C arrives under P in the same time window.
        # P's own source_row_revision stays "102", but trace source_revision advances 10 -> 11.
        mutated_spans = [root, parent_p, child_c]

        # Compute uncached fresh read baseline for P.
        with override_settings(AIVISION_DIRECT_OUTLINE_CACHE_TTL_SECONDS=0):
            fresh_client = self._make_client(mutated_spans, source_revision=11)
            fresh_client.post.return_value = {"spans": [deepcopy(parent_p)]}
            with (
                patch.object(self.provider, "_context", return_value=(fresh_client, self.config)),
                patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
            ):
                fresh_result = self.provider.get_observation_detail(
                    ObservationDetailQuery(
                        self.space,
                        self.user,
                        {**self.base_params, "lookup": "direct"},
                        "span-p",
                        TRACE_ID_1,
                    )
                )
        self.assertFalse(fresh_result["costCoverage"]["additive"])
        self.assertIsNone(fresh_result["costCoverage"]["knownSubtotal"])

        # Step 3: Request ONLY P with lookup=direct against the warm cache.
        # Must NOT serve stale additive=True / knownSubtotal="0.00014"!
        click_client = self._make_client(mutated_spans, source_revision=11)
        click_client.post.return_value = {"spans": [deepcopy(parent_p)]}
        with (
            patch.object(self.provider, "_context", return_value=(click_client, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            direct_result = self.provider.get_observation_detail(
                ObservationDetailQuery(
                    self.space,
                    self.user,
                    {**self.base_params, "lookup": "direct"},
                    "span-p",
                    TRACE_ID_1,
                )
            )
        self.assertEqual(self._outline_call_count(click_client), 1)
        self.assertEqual(self._metadata_call_count(click_client), 1)
        self.assertEqual(direct_result["costCoverage"], fresh_result["costCoverage"])
        self.assertFalse(direct_result["costCoverage"]["additive"])
        self.assertIsNone(direct_result["costCoverage"]["knownSubtotal"])

        # Step 4: Subsequent click on P at unchanged revision 11 reuses the refreshed cache.
        hit_client = self._make_client(mutated_spans, source_revision=11)
        hit_client.post.return_value = {"spans": [deepcopy(parent_p)]}
        with (
            patch.object(self.provider, "_context", return_value=(hit_client, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            cached_result = self.provider.get_observation_detail(
                ObservationDetailQuery(
                    self.space,
                    self.user,
                    {**self.base_params, "lookup": "direct"},
                    "span-p",
                    TRACE_ID_1,
                )
            )
        self.assertEqual(self._outline_call_count(hit_client), 0)
        self.assertEqual(self._metadata_call_count(hit_client), 1)
        self.assertEqual(cached_result["costCoverage"], fresh_result["costCoverage"])

    def test_reparenting_existing_sibling_with_same_span_count_invalidates_cached_outline(self):
        """Regression test for PR #588 P2 same-count case: sibling C moves under P while span_count and P rev stay unchanged."""
        root = _root_span(revision="101")
        parent_p = _model_span("span-p", revision="102", input_tokens=100, output_tokens=20)
        sibling_c = _model_span("span-c", parent_span_id="root", revision="103", input_tokens=50, output_tokens=10)
        reparented_c = _model_span("span-c", parent_span_id="span-p", revision="104", input_tokens=50, output_tokens=10)
        prices = [price(input="1", output="2")]

        # Step 1: Warm the cache with [root, P, C-as-sibling] (span_count=3, source_revision=10).
        warm_client = self._make_client([root, parent_p, sibling_c], source_revision=10)
        with (
            patch.object(self.provider, "_context", return_value=(warm_client, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            warmed = self.provider.get_trace_detail(
                TraceDetailQuery(
                    self.space,
                    self.user,
                    {**self.base_params, "allow_outline": "1"},
                    TRACE_ID_1,
                )
            )
        self.assertTrue(warmed["spans"][1]["costCoverage"]["additive"])
        self.assertEqual(warmed["spans"][1]["costCoverage"]["knownSubtotal"], "0.00014")

        # Step 2: Existing sibling C becomes P's child.
        # span_count stays 3, P's own source_row_revision stays "102", trace source_revision advances 10 -> 11.
        mutated_spans = [root, parent_p, reparented_c]

        # Fresh uncached baseline for P.
        with override_settings(AIVISION_DIRECT_OUTLINE_CACHE_TTL_SECONDS=0):
            fresh_client = self._make_client(mutated_spans, source_revision=11)
            fresh_client.post.return_value = {"spans": [deepcopy(parent_p)]}
            with (
                patch.object(self.provider, "_context", return_value=(fresh_client, self.config)),
                patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
            ):
                fresh_result = self.provider.get_span_batch(
                    SpanBatchQuery(
                        self.space,
                        self.user,
                        {**self.base_params, "lookup": "direct"},
                        TRACE_ID_1,
                        ["span-p"],
                    )
                )["spans"][0]
        self.assertFalse(fresh_result["costCoverage"]["additive"])
        self.assertIsNone(fresh_result["costCoverage"]["knownSubtotal"])

        # Step 3: Direct lookup of P detects trace source_revision drift despite same span_count and same P revision.
        click_client = self._make_client(mutated_spans, source_revision=11)
        click_client.post.return_value = {"spans": [deepcopy(parent_p)]}
        with (
            patch.object(self.provider, "_context", return_value=(click_client, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            direct_result = self.provider.get_span_batch(
                SpanBatchQuery(
                    self.space,
                    self.user,
                    {**self.base_params, "lookup": "direct"},
                    TRACE_ID_1,
                    ["span-p"],
                )
            )["spans"][0]
        self.assertEqual(self._outline_call_count(click_client), 1)
        self.assertEqual(self._metadata_call_count(click_client), 1)
        self.assertEqual(direct_result["costCoverage"], fresh_result["costCoverage"])
        self.assertFalse(direct_result["costCoverage"]["additive"])
        self.assertIsNone(direct_result["costCoverage"]["knownSubtotal"])

        # Step 4: Subsequent click at unchanged revision 11 hits the refreshed cache.
        hit_client = self._make_client(mutated_spans, source_revision=11)
        hit_client.post.return_value = {"spans": [deepcopy(parent_p)]}
        with (
            patch.object(self.provider, "_context", return_value=(hit_client, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            cached_result = self.provider.get_span_batch(
                SpanBatchQuery(
                    self.space,
                    self.user,
                    {**self.base_params, "lookup": "direct"},
                    TRACE_ID_1,
                    ["span-p"],
                )
            )["spans"][0]
        self.assertEqual(self._outline_call_count(hit_client), 0)
        self.assertEqual(cached_result["costCoverage"], fresh_result["costCoverage"])

    def test_maintenance_generation_change_invalidates_cached_outline(self):
        root = _root_span(revision="101")
        parent_p = _model_span("span-p", revision="102")
        prices = [price(input="1", output="2")]

        client_1 = self._make_client([root, parent_p], source_revision=10, maintenance_generation=1)
        client_1.post.return_value = {"spans": [deepcopy(parent_p)]}
        with (
            patch.object(self.provider, "_context", return_value=(client_1, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            self.provider.get_span_batch(
                SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["span-p"])
            )
        self.assertEqual(self._outline_call_count(client_1), 1)

        # Same source_revision=10 and span_count=2, but maintenance_generation changed 1 -> 2.
        client_2 = self._make_client([root, parent_p], source_revision=10, maintenance_generation=2)
        client_2.post.return_value = {"spans": [deepcopy(parent_p)]}
        with (
            patch.object(self.provider, "_context", return_value=(client_2, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            self.provider.get_span_batch(
                SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["span-p"])
            )
        self.assertEqual(self._outline_call_count(client_2), 1)

    def test_unavailable_or_invalid_trace_revision_fails_closed_to_fresh_outline(self):
        root = _root_span(revision="101")
        gen_1 = _model_span("gen-1", revision="102")
        prices = [price(input="1", output="2")]

        bad_400 = requests.HTTPError("400 bad request")
        bad_400.response = SimpleNamespace(status_code=400)

        cases = [
            ("endpoint_404", {"metadata_error": TraceQueryServiceError("not found", 3019)}),
            ("range_400", {"metadata_error": bad_400}),
            ("not_enrolled", {"metadata_response": {"supported": False, "reason": "source_not_enrolled"}}),
            ("maintenance_disabled", {"metadata_response": {"supported": False, "reason": "projection_maintenance_unavailable"}}),
            ("wrong_contract", {"metadata_response": {"supported": True, "contract": "other-v1", "scope_valid": True, "space_id": "space-1", "trace_id": TRACE_ID_1, "from": 1000, "to": 2000, "source_revision": 10, "maintenance_generation": 1, "span_count": 2, "source_user_id": "sub-1", "source_agent_product": "Codex", "agent_uuid": "agent-1"}}),
            ("scope_invalid", {"metadata_response": {"supported": True, "contract": "native-trace-list-metadata-v1", "scope_valid": False, "space_id": "space-1", "trace_id": TRACE_ID_1, "from": 1000, "to": 2000, "source_revision": 10, "maintenance_generation": 1, "span_count": 2, "source_user_id": "sub-1", "source_agent_product": "Codex", "agent_uuid": "agent-1"}}),
            ("bool_revision", {"metadata_response": {"supported": True, "contract": "native-trace-list-metadata-v1", "scope_valid": True, "space_id": "space-1", "trace_id": TRACE_ID_1, "from": 1000, "to": 2000, "source_revision": True, "maintenance_generation": 1, "span_count": 2, "source_user_id": "sub-1", "source_agent_product": "Codex", "agent_uuid": "agent-1"}}),
            ("mismatched_user", {"metadata_user": "other-user"}),
            ("mismatched_product", {"metadata_product": "OtherProduct"}),
            ("mismatched_agent", {"metadata_agent": "other-agent"}),
        ]

        for label, kwargs in cases:
            with self.subTest(case=label):
                clear_direct_outline_cache()
                for _ in range(2):
                    client = self._make_client([root, gen_1], **kwargs)
                    client.post.return_value = {"spans": [deepcopy(gen_1)]}
                    with (
                        patch.object(self.provider, "_context", return_value=(client, self.config)),
                        patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
                    ):
                        span = self.provider.get_span_batch(
                            SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["gen-1"])
                        )["spans"][0]
                    self.assertEqual(self._outline_call_count(client), 1)
                    self.assertTrue(span["costCoverage"]["additive"])
                self.assertEqual(get_direct_outline_cache().stats()["entries"], 0)

        # Even if the cache was already warmed, losing the revision proof on a
        # subsequent click must invalidate and fall back to a fresh outline (no duplicate metadata read).
        clear_direct_outline_cache()
        warm_client = self._make_client([root, gen_1], source_revision=10)
        with (
            patch.object(self.provider, "_context", return_value=(warm_client, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            self.provider.get_trace_detail(
                TraceDetailQuery(self.space, self.user, {**self.base_params, "allow_outline": "1"}, TRACE_ID_1)
            )
        self.assertEqual(get_direct_outline_cache().stats()["entries"], 1)

        degraded_client = self._make_client(
            [root, gen_1],
            metadata_response={"supported": False, "reason": "projection_maintenance_unavailable"},
        )
        degraded_client.post.return_value = {"spans": [deepcopy(gen_1)]}
        with (
            patch.object(self.provider, "_context", return_value=(degraded_client, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            self.provider.get_span_batch(
                SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["gen-1"])
            )
        self.assertEqual(self._outline_call_count(degraded_client), 1)
        self.assertEqual(self._metadata_call_count(degraded_client), 1)
        self.assertEqual(get_direct_outline_cache().stats()["entries"], 0)

        # Ineligible requests (non-hex trace_id or >31-day range) skip list-metadata and fail closed.
        for label, tid, params in (
            ("non_hex_trace_id", "trace-non-hex", self.base_params),
            ("over_31_days", TRACE_ID_1, {**self.base_params, "from": 1000, "to": 1000 + 32 * 86400 * 1000}),
        ):
            with self.subTest(case=label):
                clear_direct_outline_cache()
                r = _root_span(trace_id=tid, revision="101")
                g = _model_span("gen-1", trace_id=tid, revision="102")
                client = self._make_client([r, g])
                client.post.return_value = {"spans": [deepcopy(g)]}
                with (
                    patch.object(self.provider, "_context", return_value=(client, self.config)),
                    patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
                ):
                    self.provider.get_span_batch(
                        SpanBatchQuery(self.space, self.user, {**params, "lookup": "direct"}, tid, ["gen-1"])
                    )
                self.assertEqual(self._metadata_call_count(client), 0)
                self.assertEqual(self._outline_call_count(client), 1)
                self.assertEqual(get_direct_outline_cache().stats()["entries"], 0)

    def test_concurrent_growth_between_metadata_and_outline_is_not_cached(self):
        root = _root_span(revision="101")
        parent_p = _model_span("span-p", revision="102")
        child_c = _model_span("span-c", parent_span_id="span-p", revision="103")
        prices = [price(input="1", output="2")]

        # list-metadata observed span_count=2 at rev=10, then child arrived before outline saw 3 spans.
        client = self._make_client(
            [root, parent_p, child_c],
            source_revision=10,
            metadata_span_count=2,
        )
        with (
            patch.object(self.provider, "_context", return_value=(client, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            detail = self.provider.get_trace_detail(
                TraceDetailQuery(self.space, self.user, {**self.base_params, "allow_outline": "1"}, TRACE_ID_1)
            )
        self.assertEqual(len(detail["spans"]), 3)
        self.assertEqual(get_direct_outline_cache().stats()["entries"], 0)

    def test_revision_drift_invalidates_cache_and_refetches_once(self):
        root = _root_span()
        gen_v1 = _model_span("gen-1", revision="rev-1", input_tokens=100, output_tokens=20)
        gen_v2 = _model_span("gen-1", revision="rev-2", input_tokens=250, output_tokens=40)
        prices = [price(input="1", output="2")]

        client_v1 = self._make_client([root, gen_v1], source_revision=10)
        client_v1.post.return_value = {"spans": [deepcopy(gen_v1)]}
        with (
            patch.object(self.provider, "_context", return_value=(client_v1, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            first = self.provider.get_span_batch(
                SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["gen-1"])
            )["spans"][0]
        self.assertEqual(self._outline_call_count(client_v1), 1)
        self.assertEqual(first["usage"]["input"], 100)

        # Now SigNoz has updated gen-1 to rev-2: cached rev-1 must invalidate and refetch once.
        client_v2 = self._make_client([root, gen_v2], source_revision=11)
        client_v2.post.return_value = {"spans": [deepcopy(gen_v2)]}
        with (
            patch.object(self.provider, "_context", return_value=(client_v2, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            second = self.provider.get_span_batch(
                SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["gen-1"])
            )["spans"][0]
        self.assertEqual(self._outline_call_count(client_v2), 1)
        self.assertEqual(second["usage"]["input"], 250)

        # Next click at rev-2 hits the refreshed cache.
        client_v2_hit = self._make_client([root, gen_v2], source_revision=11)
        client_v2_hit.post.return_value = {"spans": [deepcopy(gen_v2)]}
        with (
            patch.object(self.provider, "_context", return_value=(client_v2_hit, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            third = self.provider.get_span_batch(
                SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["gen-1"])
            )["spans"][0]
        self.assertEqual(self._outline_call_count(client_v2_hit), 0)
        self.assertEqual(self._metadata_call_count(client_v2_hit), 1)
        self.assertEqual(third["usage"]["input"], 250)

        # If the fresh outline STILL disagrees with the direct span revision, fail with snapshot_changed after 1 refresh.
        gen_v3 = _model_span("gen-1", revision="rev-3", input_tokens=300, output_tokens=50)
        client_mismatch = self._make_client([root, gen_v2], source_revision=11)  # fresh outline still at rev-2
        client_mismatch.post.return_value = {"spans": [deepcopy(gen_v3)]}
        with (
            patch.object(self.provider, "_context", return_value=(client_mismatch, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            with self.assertRaises(TraceQueryServiceError) as raised:
                self.provider.get_span_batch(
                    SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["gen-1"])
                )
        self.assertEqual((raised.exception.code, raised.exception.reason), (3035, "snapshot_changed"))
        self.assertEqual(self._outline_call_count(client_mismatch), 1)

    def test_missing_span_id_in_cached_outline_triggers_fresh_refetch(self):
        root = _root_span()
        gen_1 = _model_span("gen-1", revision="rev-1")
        gen_2 = _model_span("gen-2", revision="rev-2")
        prices = [price(input="1", output="2")]

        client_1 = self._make_client([root, gen_1], source_revision=10)
        client_1.post.return_value = {"spans": [deepcopy(gen_1)]}
        with (
            patch.object(self.provider, "_context", return_value=(client_1, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            self.provider.get_span_batch(
                SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["gen-1"])
            )
        self.assertEqual(self._outline_call_count(client_1), 1)

        # Trace grew with gen-2; clicking gen-2 must not fail from stale cache — it refreshes once.
        client_2 = self._make_client([root, gen_1, gen_2], source_revision=11)
        client_2.post.return_value = {"spans": [deepcopy(gen_2)]}
        with (
            patch.object(self.provider, "_context", return_value=(client_2, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            span = self.provider.get_span_batch(
                SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["gen-2"])
            )["spans"][0]
        self.assertEqual(self._outline_call_count(client_2), 1)
        self.assertTrue(span["costCoverage"]["additive"])

    def test_pricing_change_invalidates_cached_outline_immediately(self):
        root = _root_span()
        gen_1 = _model_span("gen-1", revision="rev-1", input_tokens=1_000_000, output_tokens=0)
        outline_spans = [root, gen_1]

        prices_v1 = [price(input="1", output="2")]
        prices_v2 = [price(input="5", output="10")]

        client_1 = self._make_client(outline_spans)
        client_1.post.return_value = {"spans": [deepcopy(gen_1)]}
        with (
            patch.object(self.provider, "_context", return_value=(client_1, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices_v1),
        ):
            first = self.provider.get_span_batch(
                SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["gen-1"])
            )["spans"][0]
        self.assertEqual(first["usage"]["cost"]["total"], "1")
        self.assertEqual(self._outline_call_count(client_1), 1)

        # Pricing changed -> cache miss -> fresh outline read and updated cost.
        client_2 = self._make_client(outline_spans)
        client_2.post.return_value = {"spans": [deepcopy(gen_1)]}
        with (
            patch.object(self.provider, "_context", return_value=(client_2, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices_v2),
        ):
            second = self.provider.get_span_batch(
                SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["gen-1"])
            )["spans"][0]
        self.assertEqual(second["usage"]["cost"]["total"], "5")
        self.assertEqual(self._outline_call_count(client_2), 1)

    def test_strict_isolation_across_space_agent_user_endpoint_credentials_and_time_bounds(self):
        prices = [price(input="1", output="2")]

        def run_click(
            *,
            space=None,
            user=None,
            params=None,
            config=None,
            endpoint="http://signoz-query:8080",
            api_key="secret-key-1",
            trace_id=TRACE_ID_1,
            span_space_id="space-1",
            span_agent_id="agent-1",
        ):
            space = space or self.space
            user = user or self.user
            params = {**self.base_params, **(params or {}), "lookup": "direct"}
            config = {**self.config, **(config or {})}
            root = _root_span(trace_id=trace_id, space_id=span_space_id, agent_id=span_agent_id)
            gen = _model_span("gen-1", trace_id=trace_id, space_id=span_space_id, agent_id=span_agent_id, revision="rev-1")
            metadata_user = getattr(user, "observation_subject_id", None) or "biz-owner"
            metadata_product = config.get("agent_product_filter") or params.get("agent_product", "Codex")
            client = self._make_client(
                [root, gen],
                endpoint=endpoint,
                api_key=api_key,
                metadata_user=metadata_user,
                metadata_product=metadata_product,
                metadata_agent=span_agent_id,
            )
            client.post.return_value = {"spans": [deepcopy(gen)]}
            with (
                patch.object(self.provider, "_context", return_value=(client, config)),
                patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
            ):
                self.provider.get_span_batch(SpanBatchQuery(space, user, params, trace_id, ["gen-1"]))
            return self._outline_call_count(client)

        # Warm the baseline scope.
        self.assertEqual(run_click(), 1)
        # Same scope hits cache.
        self.assertEqual(run_click(), 0)

        # Every scope/auth dimension change MUST miss cache (1 outline fetch).
        # 1. Cross-space
        self.assertEqual(
            run_click(space=SimpleNamespace(type=1, uuid="space-2"), span_space_id="space-2"),
            1,
        )
        # 2. Cross-agent_uuid
        self.assertEqual(
            run_click(params={"agent_uuid": "agent-2"}, span_agent_id="agent-2"),
            1,
        )
        # 3. Cross-agent_product
        self.assertEqual(
            run_click(
                params={"agent_product": "ClaudeCode"},
                config={"agent_product_filter": "ClaudeCode"},
            ),
            1,
        )
        # 4. Cross-user (personal space subject)
        self.assertEqual(
            run_click(user=SimpleNamespace(id=2, uuid="user-2", observation_subject_id="sub-2")),
            1,
        )
        # 5. Cross-user in business space (where params["user"] is absent!)
        biz_space = SimpleNamespace(type=2, uuid="space-biz")
        user_a = SimpleNamespace(id=10, uuid="user-a")
        user_b = SimpleNamespace(id=11, uuid="user-b")
        self.assertEqual(run_click(space=biz_space, user=user_a, span_space_id="space-biz"), 1)
        self.assertEqual(run_click(space=biz_space, user=user_a, span_space_id="space-biz"), 0)
        self.assertEqual(run_click(space=biz_space, user=user_b, span_space_id="space-biz"), 1)
        # 6. Different SigNoz endpoint
        self.assertEqual(run_click(endpoint="http://signoz-other:8080"), 1)
        # 7. Rotated SigNoz API key
        self.assertEqual(run_click(api_key="rotated-key-2"), 1)
        # 8. Different time bounds
        self.assertEqual(run_click(params={"from": 1000, "to": 3000}), 1)
        # 9. Different trace_id
        self.assertEqual(run_click(trace_id=TRACE_ID_2), 1)
        # 10. Different filters (extra filters still cache safely under trace_revision)
        self.assertEqual(
            run_click(params={"filters": [{"field": "env", "op": "=", "value": "prod"}]}),
            1,
        )
        self.assertEqual(
            run_click(params={"filters": [{"field": "env", "op": "=", "value": "prod"}]}),
            0,
        )

    def test_revisionless_legacy_outline_is_never_cached(self):
        root = _root_span(revision=None)
        gen_1 = _model_span("gen-1", revision=None)
        outline_spans = [root, gen_1]
        prices = [price(input="1", output="2")]

        for _ in range(2):
            client = self._make_client(outline_spans)
            client.post.return_value = {"spans": [deepcopy(gen_1)]}
            with (
                patch.object(self.provider, "_context", return_value=(client, self.config)),
                patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
            ):
                self.provider.get_span_batch(
                    SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["gen-1"])
                )
            self.assertEqual(self._outline_call_count(client), 1)
        self.assertEqual(get_direct_outline_cache().stats()["entries"], 0)

    def test_failed_trace_detail_outline_evicts_cached_outline(self):
        root = _root_span()
        gen_1 = _model_span("gen-1", revision="rev-1")
        prices = [price(input="1", output="2")]

        # Warm the cache.
        client_1 = self._make_client([root, gen_1])
        client_1.post.return_value = {"spans": [deepcopy(gen_1)]}
        with (
            patch.object(self.provider, "_context", return_value=(client_1, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            self.provider.get_span_batch(
                SpanBatchQuery(self.space, self.user, {**self.base_params, "lookup": "direct"}, TRACE_ID_1, ["gen-1"])
            )
        self.assertEqual(get_direct_outline_cache().stats()["entries"], 1)

        # A subsequent trace detail read detects a scope violation (3019) and evicts the cache.
        foreign_root = _root_span(agent_id="other-agent")
        client_2 = self._make_client([foreign_root, gen_1], metadata_agent="agent-1")
        with (
            patch.object(self.provider, "_context", return_value=(client_2, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            with self.assertRaises(TraceQueryServiceError) as raised:
                self.provider.get_trace_detail(
                    TraceDetailQuery(self.space, self.user, {**self.base_params, "allow_outline": "1"}, TRACE_ID_1)
                )
        self.assertEqual(raised.exception.code, 3019)
        self.assertEqual(get_direct_outline_cache().stats()["entries"], 0)

    def test_pilot_tool_status_reconciliation_works_on_cached_outline(self):
        root = _root_span()
        pilot_tool_outline = {
            "trace_id": TRACE_ID_1,
            "span_id": "tool-1",
            "parent_span_id": "root",
            "name": "execute_tool",
            "start_time_unix_nano": "1790989322000000000",
            "end_time_unix_nano": "1790989322500000000",
            "source_row_revision": "rev-tool",
            "status": {"code": "UNSET"},
            "resource": {
                "aivision.space.id": "space-1",
                "aivision.agent.id": "agent-1",
                "service.namespace": "loongsuite-pilot",
            },
            "attributes": {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.call.id": "call-1",
            },
        }
        pilot_tool_direct = {**deepcopy(pilot_tool_outline), "status": {"code": "OK"}}
        gen_1 = _model_span("gen-1", revision="rev-g1")
        prices = [price(input="1", output="2")]

        # Warm via outline detail.
        detail_client = self._make_client([root, pilot_tool_outline, gen_1])
        with (
            patch.object(self.provider, "_context", return_value=(detail_client, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            self.provider.get_trace_detail(
                TraceDetailQuery(self.space, self.user, {**self.base_params, "allow_outline": "1"}, TRACE_ID_1)
            )

        # Direct batch with reconciled Pilot tool status + model span hits cache cleanly.
        batch_client = self._make_client([root, pilot_tool_outline, gen_1])
        batch_client.post.return_value = {"spans": [pilot_tool_direct, deepcopy(gen_1)]}
        with (
            patch.object(self.provider, "_context", return_value=(batch_client, self.config)),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
        ):
            spans = self.provider.get_span_batch(
                SpanBatchQuery(
                    self.space,
                    self.user,
                    {**self.base_params, "lookup": "direct"},
                    TRACE_ID_1,
                    ["tool-1", "gen-1"],
                )
            )["spans"]
        self.assertEqual(self._outline_call_count(batch_client), 0)
        self.assertEqual(self._metadata_call_count(batch_client), 1)
        self.assertIn("usage", spans[1])
        self.assertTrue(spans[1]["costCoverage"]["additive"])

    def test_ttl_expiration_lru_entry_bound_byte_bound_and_thread_safety(self):
        now = [100.0]

        def snapshot(tag: str, size_bytes: int) -> CachedOutlineSnapshot:
            return CachedOutlineSnapshot(
                spans={
                    f"s-{tag}": CachedOutlineSpan(
                        snapshot_identity=(tag,),
                        source_revision=f"rev-{tag}",
                        status_code=None,
                    )
                },
                observations=({"id": f"s-{tag}", "traceId": tag, "parentObservationId": None, "type": "GENERATION", "pricingEvidenceClipped": False},),
                observation_ids=frozenset({f"s-{tag}"}),
                size_bytes=size_bytes,
                trace_scope=("client-1", "space-1", tag),
                trace_revision=(1, 10),
                trace_span_count=1,
            )

        # 1. TTL expiration
        ttl_cache = DirectSpanOutlineCache(max_entries=4, max_bytes=4096, ttl_seconds=10.0, clock=lambda: now[0])
        s1 = snapshot("t1", 500)
        self.assertTrue(ttl_cache.put("k1", s1))
        self.assertIs(ttl_cache.get("k1"), s1)
        now[0] += 9.9
        self.assertIs(ttl_cache.get("k1"), s1)
        now[0] += 0.2
        self.assertIsNone(ttl_cache.get("k1"))
        self.assertEqual(ttl_cache.stats(), {"entries": 0, "totalBytes": 0})

        # 2. Entry-count bound with LRU refresh
        lru_cache = DirectSpanOutlineCache(max_entries=2, max_bytes=4096, ttl_seconds=30.0, clock=lambda: now[0])
        a, b, c = snapshot("a", 200), snapshot("b", 200), snapshot("c", 200)
        lru_cache.put("ka", a)
        lru_cache.put("kb", b)
        self.assertIs(lru_cache.get("ka"), a)  # refresh ka -> kb becomes LRU
        lru_cache.put("kc", c)
        self.assertIs(lru_cache.get("ka"), a)
        self.assertIsNone(lru_cache.get("kb"))
        self.assertIs(lru_cache.get("kc"), c)
        self.assertEqual(lru_cache.stats(), {"entries": 2, "totalBytes": 400})

        # 3. Byte-size bound & oversized entry rejection
        byte_cache = DirectSpanOutlineCache(max_entries=10, max_bytes=1000, ttl_seconds=30.0, clock=lambda: now[0])
        self.assertTrue(byte_cache.put("k1", snapshot("1", 400)))
        self.assertTrue(byte_cache.put("k2", snapshot("2", 400)))
        self.assertTrue(byte_cache.put("k3", snapshot("3", 400)))  # evicts k1 -> total 800
        self.assertIsNone(byte_cache.get("k1"))
        self.assertIsNotNone(byte_cache.get("k2"))
        self.assertIsNotNone(byte_cache.get("k3"))
        self.assertEqual(byte_cache.stats(), {"entries": 2, "totalBytes": 800})
        # Oversized single entry is not stored and does not corrupt totalBytes.
        self.assertFalse(byte_cache.put("khuge", snapshot("huge", 1500)))
        self.assertIsNone(byte_cache.get("khuge"))
        self.assertEqual(byte_cache.stats(), {"entries": 2, "totalBytes": 800})
        # Re-putting an existing key with an oversized snapshot removes the stale entry.
        self.assertFalse(byte_cache.put("k2", snapshot("2-huge", 1500)))
        self.assertIsNone(byte_cache.get("k2"))
        self.assertEqual(byte_cache.stats(), {"entries": 1, "totalBytes": 400})

        # 4. Concurrent reads/writes/invalidations stay thread-safe and keep accounting exact.
        shared = DirectSpanOutlineCache(max_entries=8, max_bytes=2000, ttl_seconds=30.0)

        def worker(worker_id: int) -> None:
            for step in range(40):
                key = f"k-{(worker_id + step) % 12}"
                snap = snapshot(f"{worker_id}-{step}", 250)
                shared.put(key, snap)
                shared.get(key)
                if step % 7 == 0:
                    shared.invalidate(key)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(worker, range(8)))

        stats = shared.stats()
        self.assertLessEqual(stats["entries"], 8)
        self.assertLessEqual(stats["totalBytes"], 2000)
        self.assertEqual(stats["totalBytes"], stats["entries"] * 250)

    @staticmethod
    def _http_response(
        status_code: int,
        body: bytes | dict[str, Any] | list[Any],
        *,
        headers: dict[str, str] | None = None,
    ) -> requests.Response:
        response = requests.Response()
        response.status_code = status_code
        response.url = "http://signoz-query:8080"
        raw = (
            body
            if isinstance(body, bytes)
            else json.dumps(body, ensure_ascii=False).encode("utf-8")
        )
        response.raw = io.BytesIO(raw)
        response.headers.update({"Content-Type": "application/json", **(headers or {})})
        return response

    def _real_client_transport(
        self,
        outline_spans: list[dict[str, Any]],
        *,
        direct_spans: list[dict[str, Any]] | None = None,
        metadata_handler: Any = None,
        outline_handler: Any = None,
        count_handler: Any = None,
        batch_handler: Any = None,
        source_revision: int = 10,
        maintenance_generation: int = 1,
    ):
        trace_id = outline_spans[0]["trace_id"]
        calls: list[dict[str, Any]] = []

        def fake_requests_get(url, *, params=None, headers=None, timeout=None, stream=None):
            params = params or {}
            calls.append({"method": "GET", "url": url, "params": dict(params), "timeout": timeout})
            if url.endswith(LIST_METADATA_PATH):
                if metadata_handler is not None:
                    result = metadata_handler(params, timeout)
                    if isinstance(result, Exception):
                        raise result
                    return result
                return self._http_response(
                    200,
                    {
                        "supported": True,
                        "contract": "native-trace-list-metadata-v1",
                        "space_id": params["space_id"],
                        "trace_id": params["trace_id"],
                        "from": params["from"],
                        "to": params["to"],
                        "source_revision": source_revision,
                        "maintenance_generation": maintenance_generation,
                        "source_user_id": "sub-1",
                        "source_agent_product": "Codex",
                        "scope_valid": True,
                        "span_count": len(outline_spans),
                        "agent_uuid": "agent-1",
                    },
                )
            view = params.get("view")
            if view == "outline":
                if outline_handler is not None:
                    result = outline_handler(params, timeout)
                    if isinstance(result, Exception):
                        raise result
                    return result
                return self._http_response(
                    200,
                    {"traceId": trace_id, "view": "outline", "spans": deepcopy(outline_spans)},
                )
            if view == "count":
                if count_handler is not None:
                    result = count_handler(params, timeout)
                    if isinstance(result, Exception):
                        raise result
                    return result
                return self._http_response(
                    200,
                    {"traceId": trace_id, "view": "count", "spanCount": len(outline_spans)},
                )
            raise AssertionError(f"Unexpected requests.get {url} params={params}")

        def fake_requests_post(url, *, headers=None, timeout=None, stream=None, **kwargs):
            calls.append({"method": "POST", "url": url, "params": {}, "timeout": timeout})
            if batch_handler is not None:
                result = batch_handler(kwargs, timeout)
                if isinstance(result, Exception):
                    raise result
                return result
            if direct_spans is None:
                return self._http_response(200, _billing_batch(outline_spans, kwargs["json"]))
            return self._http_response(200, {"spans": deepcopy(direct_spans)})

        return fake_requests_get, fake_requests_post, calls

    def test_malformed_or_unavailable_list_metadata_falls_back_on_first_open_and_warm_click_without_stale_cost(self):
        """Regression test for PR #588 P2: metadata decode/5xx/timeout must not block healthy trace reads or serve stale cost."""
        root = _root_span(revision="101")
        parent_p = _model_span("span-p", revision="102", input_tokens=100, output_tokens=20)
        sibling_c = _model_span("span-c", parent_span_id="root", revision="103", input_tokens=50, output_tokens=10)
        reparented_c = _model_span("span-c", parent_span_id="span-p", revision="104", input_tokens=50, output_tokens=10)
        initial_spans = [root, parent_p, sibling_c]
        mutated_spans = [root, parent_p, reparented_c]
        prices = [price(input="1", output="2")]

        self.assertGreater(TRACE_REVISION_PROOF_TIMEOUT_SECONDS, 0)
        self.assertLessEqual(TRACE_REVISION_PROOF_TIMEOUT_SECONDS, 3)

        failure_cases = [
            ("http_200_empty_list", lambda _p, _t: self._http_response(200, b"[]")),
            ("http_200_truncated_json", lambda _p, _t: self._http_response(200, b'{"supported": true, "contract":')),
            ("http_500", lambda _p, _t: self._http_response(500, b"internal server error")),
            ("http_502", lambda _p, _t: self._http_response(502, b"bad gateway")),
            ("read_timeout", lambda _p, _t: requests.ReadTimeout("metadata read timed out")),
        ]

        for label, metadata_handler in failure_cases:
            with self.subTest(case=label):
                clear_direct_outline_cache()

                # 1. First open (allow_outline=1) with unhealthy list-metadata falls back
                # to normal scoped outline + count and succeeds without caching.
                get_fn, post_fn, open_calls = self._real_client_transport(
                    initial_spans,
                    metadata_handler=metadata_handler,
                )
                with (
                    patch("apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config", return_value=self.config),
                    patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
                    patch("apps.core.trace_query.signoz.provider.requests.get", side_effect=get_fn),
                    patch("apps.core.trace_query.signoz.provider.requests.post", side_effect=post_fn),
                ):
                    detail = self.provider.get_trace_detail(
                        TraceDetailQuery(
                            self.space,
                            self.user,
                            {**self.base_params, "allow_outline": "1"},
                            TRACE_ID_1,
                        )
                    )
                self.assertEqual(len(detail["spans"]), 3)
                self.assertTrue(detail["spans"][1]["costCoverage"]["additive"])
                self.assertEqual(detail["spans"][1]["costCoverage"]["knownSubtotal"], "0.00014")
                self.assertEqual(get_direct_outline_cache().stats()["entries"], 0)
                metadata_calls = [c for c in open_calls if c["url"].endswith(LIST_METADATA_PATH)]
                outline_calls = [c for c in open_calls if c["params"].get("view") == "outline"]
                count_calls = [c for c in open_calls if c["params"].get("view") == "count"]
                self.assertEqual(len(metadata_calls), 1)
                self.assertEqual(metadata_calls[0]["timeout"], TRACE_REVISION_PROOF_TIMEOUT_SECONDS)
                self.assertEqual(len(outline_calls), 1)
                self.assertEqual(outline_calls[0]["timeout"], 30)
                self.assertEqual(len(count_calls), 1)
                self.assertEqual(count_calls[0]["timeout"], 30)

                # 2. Warm the cache cleanly via allow_outline=1 with [root, P, C-as-sibling].
                warm_get, warm_post, _ = self._real_client_transport(initial_spans, source_revision=10)
                with (
                    patch("apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config", return_value=self.config),
                    patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
                    patch("apps.core.trace_query.signoz.provider.requests.get", side_effect=warm_get),
                    patch("apps.core.trace_query.signoz.provider.requests.post", side_effect=warm_post),
                ):
                    warmed = self.provider.get_trace_detail(
                        TraceDetailQuery(
                            self.space,
                            self.user,
                            {**self.base_params, "allow_outline": "1"},
                            TRACE_ID_1,
                        )
                    )
                self.assertTrue(warmed["spans"][1]["costCoverage"]["additive"])
                self.assertEqual(get_direct_outline_cache().stats()["entries"], 1)

                # 3. Sibling C moves under P (same span_count=3, P rev stays "102"),
                # while list-metadata fails. Warm-cache lookup=direct MUST invalidate
                # the cached outline, fetch a fresh outline + count, succeed, and
                # never serve stale additive=True / knownSubtotal="0.00014".
                click_get, click_post, click_calls = self._real_client_transport(
                    mutated_spans,
                    direct_spans=[parent_p],
                    metadata_handler=metadata_handler,
                )
                with (
                    patch("apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config", return_value=self.config),
                    patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
                    patch("apps.core.trace_query.signoz.provider.requests.get", side_effect=click_get),
                    patch("apps.core.trace_query.signoz.provider.requests.post", side_effect=click_post),
                ):
                    direct_span = self.provider.get_observation_detail(
                        ObservationDetailQuery(
                            self.space,
                            self.user,
                            {**self.base_params, "lookup": "direct"},
                            "span-p",
                            TRACE_ID_1,
                        )
                    )
                self.assertFalse(direct_span["costCoverage"]["additive"])
                self.assertIsNone(direct_span["costCoverage"]["knownSubtotal"])
                self.assertEqual(get_direct_outline_cache().stats()["entries"], 0)
                click_metadata_calls = [c for c in click_calls if c["url"].endswith(LIST_METADATA_PATH)]
                click_outline_calls = [c for c in click_calls if c["params"].get("view") == "outline"]
                click_count_calls = [c for c in click_calls if c["params"].get("view") == "count"]
                self.assertEqual(len(click_metadata_calls), 1)
                self.assertEqual(click_metadata_calls[0]["timeout"], TRACE_REVISION_PROOF_TIMEOUT_SECONDS)
                self.assertEqual(len(click_outline_calls), 1)
                self.assertEqual(click_outline_calls[0]["timeout"], 30)
                self.assertEqual(len(click_count_calls), 1)

    def test_list_metadata_auth_rate_limit_and_capacity_errors_still_surface(self):
        root = _root_span(revision="101")
        parent_p = _model_span("span-p", revision="102")
        spans = [root, parent_p]
        prices = [price(input="1", output="2")]

        http_error_cases = [
            ("http_401", lambda _p, _t: self._http_response(401, b"unauthorized"), requests.HTTPError, 401, None),
            ("http_403", lambda _p, _t: self._http_response(403, b"forbidden"), requests.HTTPError, 403, None),
            (
                "http_429",
                lambda _p, _t: self._http_response(429, b"rate limited", headers={"Retry-After": "7"}),
                TraceQueryServiceError,
                None,
                3037,
            ),
            ("http_413", lambda _p, _t: self._http_response(413, b"payload too large"), TraceQueryServiceError, None, 3036),
            (
                "byte_budget_exceeded",
                lambda _p, _t: self._http_response(200, b"{}", headers={"Content-Length": str(64 * 1024 * 1024)}),
                TraceQueryServiceError,
                None,
                3036,
            ),
            (
                "capacity_3040",
                lambda _p, _t: TraceQueryServiceError("capability unavailable", 3040),
                TraceQueryServiceError,
                None,
                3040,
            ),
        ]

        for label, metadata_handler, exc_type, expected_status, expected_code in http_error_cases:
            for path_label in ("first_open", "warm_click"):
                with self.subTest(case=label, path=path_label):
                    clear_direct_outline_cache()
                    if path_label == "warm_click":
                        warm_get, warm_post, _ = self._real_client_transport(spans, source_revision=10)
                        with (
                            patch("apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config", return_value=self.config),
                            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
                            patch("apps.core.trace_query.signoz.provider.requests.get", side_effect=warm_get),
                            patch("apps.core.trace_query.signoz.provider.requests.post", side_effect=warm_post),
                        ):
                            self.provider.get_trace_detail(
                                TraceDetailQuery(
                                    self.space,
                                    self.user,
                                    {**self.base_params, "allow_outline": "1"},
                                    TRACE_ID_1,
                                )
                            )
                        self.assertEqual(get_direct_outline_cache().stats()["entries"], 1)

                    get_fn, post_fn, calls = self._real_client_transport(
                        spans,
                        direct_spans=[parent_p],
                        metadata_handler=metadata_handler,
                    )
                    with (
                        patch("apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config", return_value=self.config),
                        patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
                        patch("apps.core.trace_query.signoz.provider.requests.get", side_effect=get_fn),
                        patch("apps.core.trace_query.signoz.provider.requests.post", side_effect=post_fn),
                    ):
                        with self.assertRaises(exc_type) as raised:
                            if path_label == "first_open":
                                self.provider.get_trace_detail(
                                    TraceDetailQuery(
                                        self.space,
                                        self.user,
                                        {**self.base_params, "allow_outline": "1"},
                                        TRACE_ID_1,
                                    )
                                )
                            else:
                                self.provider.get_observation_detail(
                                    ObservationDetailQuery(
                                        self.space,
                                        self.user,
                                        {**self.base_params, "lookup": "direct"},
                                        "span-p",
                                        TRACE_ID_1,
                                    )
                                )
                    if expected_status is not None:
                        self.assertEqual(raised.exception.response.status_code, expected_status)
                    if expected_code is not None:
                        self.assertEqual(raised.exception.code, expected_code)
                        if label == "http_429":
                            self.assertEqual(raised.exception.public_retry_after(), "7")
                    # Must not swallow and silently fall through to outline.
                    self.assertEqual(
                        sum(1 for c in calls if c["params"].get("view") == "outline"),
                        0,
                    )

    def test_actual_outline_count_and_batch_errors_remain_visible(self):
        root = _root_span(revision="101")
        parent_p = _model_span("span-p", revision="102")
        spans = [root, parent_p]
        prices = [price(input="1", output="2")]

        # 1. Outline returns malformed JSON -> 3035 surfaces.
        get_fn, post_fn, _ = self._real_client_transport(
            spans,
            outline_handler=lambda _p, _t: self._http_response(200, b"[]"),
        )
        with (
            patch("apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config", return_value=self.config),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
            patch("apps.core.trace_query.signoz.provider.requests.get", side_effect=get_fn),
            patch("apps.core.trace_query.signoz.provider.requests.post", side_effect=post_fn),
        ):
            with self.assertRaises(TraceQueryServiceError) as raised:
                self.provider.get_trace_detail(
                    TraceDetailQuery(self.space, self.user, {**self.base_params, "allow_outline": "1"}, TRACE_ID_1)
                )
        self.assertEqual(raised.exception.code, 3035)

        # 2. Count returns 502 -> HTTPError surfaces.
        get_fn, post_fn, _ = self._real_client_transport(
            spans,
            count_handler=lambda _p, _t: self._http_response(502, b"bad gateway"),
        )
        with (
            patch("apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config", return_value=self.config),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
            patch("apps.core.trace_query.signoz.provider.requests.get", side_effect=get_fn),
            patch("apps.core.trace_query.signoz.provider.requests.post", side_effect=post_fn),
        ):
            with self.assertRaises(requests.HTTPError) as raised:
                self.provider.get_trace_detail(
                    TraceDetailQuery(self.space, self.user, {**self.base_params, "allow_outline": "1"}, TRACE_ID_1)
                )
        self.assertEqual(raised.exception.response.status_code, 502)

        # 3. Direct spans/batch returns 500 -> HTTPError surfaces.
        get_fn, post_fn, _ = self._real_client_transport(
            spans,
            batch_handler=lambda _k, _t: self._http_response(500, b"batch error"),
        )
        with (
            patch("apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config", return_value=self.config),
            patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value=prices),
            patch("apps.core.trace_query.signoz.provider.requests.get", side_effect=get_fn),
            patch("apps.core.trace_query.signoz.provider.requests.post", side_effect=post_fn),
        ):
            with self.assertRaises(requests.HTTPError) as raised:
                self.provider.get_observation_detail(
                    ObservationDetailQuery(
                        self.space,
                        self.user,
                        {**self.base_params, "lookup": "direct"},
                        "span-p",
                        TRACE_ID_1,
                    )
                )
        self.assertEqual(raised.exception.response.status_code, 500)

        # 4. _SigNozClient.get forwards explicit timeout and keeps default 30s.
        client = _SigNozClient(self.config)
        with patch(
            "apps.core.trace_query.signoz.provider.requests.get",
            side_effect=[
                self._http_response(200, {"ok": True}),
                self._http_response(200, {"ok": True}),
            ],
        ) as mock_get:
            client.get("/api/v1/ai-vision/traces/read-model/list-metadata", timeout=TRACE_REVISION_PROOF_TIMEOUT_SECONDS)
            client.get("/api/v1/ai-vision/traces")
        self.assertEqual(mock_get.call_args_list[0].kwargs["timeout"], TRACE_REVISION_PROOF_TIMEOUT_SECONDS)
        self.assertEqual(mock_get.call_args_list[1].kwargs["timeout"], 30)
