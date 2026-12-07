from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from apps.core.trace_query.signoz.provider import SignozTraceProvider, _SigNozClient
from apps.core.trace_query.types import TraceListQuery, TraceQueryServiceError


class ExactContentTraceTests(SimpleTestCase):
    trace_id = "0123456789abcdef0123456789abcdef"
    detail_path = f"/api/v1/ai-vision/traces/{trace_id}"

    def setUp(self):
        self.provider = SignozTraceProvider()
        self.space = SimpleNamespace(type=1, uuid="space-1")
        self.user = SimpleNamespace(observation_subject_id="collector-user")
        self.config = {"agent_product_filter": "Codex"}
        self.client = Mock(spec=_SigNozClient)
        for target in (
            patch.object(self.provider, "_context", return_value=(self.client, self.config)),
            patch("apps.core.trace_query.signoz.content_trace.get_space_model_prices", return_value=[]),
        ):
            target.start()
            self.addCleanup(target.stop)

        root = {
            "trace_id": self.trace_id, "span_id": "root", "name": "root",
            "start_time_unix_nano": "1000000000", "end_time_unix_nano": "1500000000",
            "space_id": "space-1", "user_id": "collector-user", "agent_product": "Codex",
            "resource": {"aivision.space.id": "space-1", "aivision.agent.id": "agent-1",
                         "deployment.environment.name": "production"},
            "attributes": {"langfuse.user.id": "sdk-user"},
        }
        child = {
            **root, "span_id": "child", "parent_span_id": "root", "name": "Report tool",
            "start_time_unix_nano": "1100000000", "end_time_unix_nano": "1400000000",
            "attributes": {"gen_ai.output.messages": [
                {"type": "file", "filename": "report.pdf", "url": "https://example.test/report.pdf"},
            ]},
        }
        self.detail = {"traceId": self.trace_id, "spans": [root, child]}
        self.count = {"traceId": self.trace_id, "view": "count", "spanCount": 2}

    def query(self, **overrides):
        params = {
            "agent_uuid": "agent-1", "agent_product": "runtime-codex", "from": 1000, "to": 2000,
            "keyword": self.trace_id.upper(), "searchType": "traceId", "content_types": "pdf",
            "content_direction": "output", "fields": ["trace_id"], "page": 1, "limit": 1,
        }
        return TraceListQuery(self.space, self.user, {**params, **overrides})

    def read_only_target(self, path, *, params):
        if path != self.detail_path:
            raise AssertionError(f"Exact filter read beyond target: {path}")
        self.assertEqual(params, {
            "space_id": "space-1", "agent_product": "Codex", "user": "collector-user",
            "from": 1000, "to": 2000, "media_view": "1", **({"view": "count"} if "view" in params else {}),
        })
        return self.count if "view" in params else self.detail

    def test_exact_keyword_matches_nonroot_content_and_combines_canonical_predicates(self):
        # A raw-window call in this fixture would fail before fetching any rows,
        # because another trace has an over-budget body.
        self.client.get.side_effect = self.read_only_target
        query = self.query(env="production", username="sdk-user", filters=[
            {"field": "span_count", "op": ">=", "value": 2},
        ])
        listing = self.provider.query_traces(query)
        self.assertEqual(listing["meta"]["totalItems"], 1)
        self.assertEqual(listing["meta"]["queryMode"], "exact_trace")
        self.assertEqual(listing["data"][0]["trace_id"], self.trace_id)
        self.assertEqual(listing["data"][0]["matchedContentTypes"], ["pdf"])
        self.assertEqual(listing["facets"]["env"], [{"value": "production", "count": 1}])
        self.assertEqual(listing["facets"]["username"], [{"value": "sdk-user", "count": 1}])
        self.assertEqual(self.provider.list_facets(query)["data"], listing["facets"])
        self.assertEqual(self.client.get.call_count, 4)

    def test_exact_alias_composes_with_content_misses_and_out_of_range_page(self):
        self.client.get.side_effect = self.read_only_target
        for overrides, total in (
            ({"content_direction": "input"}, 0), ({"username": "someone-else"}, 0), ({"page": 2}, 1),
        ):
            with self.subTest(overrides=overrides):
                result = self.provider.query_traces(self.query(traceId=self.trace_id, keyword="", **overrides))
                self.assertEqual(result["data"], [])
                self.assertEqual(result["meta"]["totalItems"], total)
        redacted = replace(self.query(), allow_sensitive_media=False)
        self.assertEqual(self.provider.query_traces(redacted)["meta"]["totalItems"], 0)
        self.assertEqual(self.provider.list_facets(redacted)["data"]["env"], [])

    def test_authoritative_absence_is_complete_and_capacity_failure_propagates(self):
        self.client.get.side_effect = TraceQueryServiceError("Telemetry record not found", 3019)
        result = self.provider.query_traces(self.query())
        self.assertEqual(result["data"], [])
        self.assertEqual(result["meta"]["totalItems"], 0)
        self.assertTrue(result["meta"]["complete"])
        self.assertTrue(all(not values for values in result["facets"].values()))
        self.assertEqual(self.client.get.call_args.args, (self.detail_path,))
        self.client.reset_mock()
        self.client.get.side_effect = TraceQueryServiceError("Trace response exceeds the byte budget", 3036)
        with self.assertRaises(TraceQueryServiceError) as error:
            self.provider.query_traces(self.query())
        self.assertEqual(error.exception.code, 3036)
        self.assertIn("The selected Trace", error.exception.message)
        self.client.get.assert_called_once()

    def test_inconsistent_scope_or_incomplete_bodies_fail_closed(self):
        root, child = self.detail["spans"]
        for replacement in (
            {"start_time_unix_nano": "999999999"}, {"start_time_unix_nano": "2000000000"},
            {"space_id": "another-space"}, {"user_id": "another-user"}, {"agent_product": "another-product"},
            {"resource": {**child["resource"], "aivision.agent.id": "another-agent"}},
            {"span_id": "root"}, {"trace_id": "f" * 32},
        ):
            with self.subTest(replacement=replacement):
                self.client.get.side_effect = [{**self.detail, "spans": [root, {**child, **replacement}]}, self.count]
                with self.assertRaises(TraceQueryServiceError) as error:
                    self.provider.query_traces(self.query())
                self.assertEqual(error.exception.code, 3035)
        for detail, count in (
            ({**self.detail, "spans": [root]}, self.count),
            ({**self.detail, "view": "outline"}, self.count),
            (self.detail, TraceQueryServiceError("Telemetry record not found", 3019)),
        ):
            self.client.get.side_effect = [detail, count]
            with self.assertRaises(TraceQueryServiceError) as error:
                self.provider.query_traces(self.query())
            self.assertEqual(error.exception.code, 3035)

    def test_different_uniform_agent_is_excluded(self):
        spans = [{**span, "resource": {**span["resource"], "aivision.agent.id": "another-agent"}}
                 for span in self.detail["spans"]]
        self.client.get.side_effect = [{**self.detail, "spans": spans}, self.count]
        result = self.provider.query_traces(self.query())
        self.assertEqual(result["data"], [])
        self.assertEqual(result["meta"]["totalItems"], 0)

    def test_pre_count_storage_uses_exact_legacy_summary(self):
        self.client.get.side_effect = [self.detail, self.detail,
                                      {"data": [{"trace_id": self.trace_id, "span_count": 2}]}]
        self.assertEqual(self.provider.query_traces(self.query())["meta"]["totalItems"], 1)
        self.assertEqual(self.client.get.call_args.args, ("/api/v1/ai-vision/traces",))
        self.assertEqual(self.client.get.call_args.kwargs["params"]["trace_id"], self.trace_id)

    def test_partial_id_search_keeps_window_and_unfiltered_lookup_keeps_default_pipeline(self):
        with patch.object(self.provider, "_query_traces_legacy") as legacy, patch(
            "apps.core.trace_query.signoz.read_model.query_read_model", return_value=({"meta": {}}, {}),
        ) as projection:
            self.provider.query_traces(self.query(keyword=self.trace_id[:12]))
            legacy.assert_called_once()
            projection.assert_not_called()
            self.provider.query_traces(self.query(content_types="", content_direction="any"))
            projection.assert_called_once()
        self.client.get.assert_not_called()
