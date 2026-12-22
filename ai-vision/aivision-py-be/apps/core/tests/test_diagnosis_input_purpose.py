"""Quick input purpose on the real native provider; storage is the external boundary."""

import json
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import requests
from django.test import override_settings

from apps.core.tests.test_native_query import trace
from apps.core.trace_query.signoz.provider import SignozTraceProvider
from apps.core.trace_query.types import TraceListQuery, TraceQueryServiceError


def output(index, name="diagnosis_record"):
    detail = trace(index)
    span = detail["spans"][0]
    span.update(
        name=name, service_name="agentlens", resource={"service.name": "agentlens"}
    )
    span["attributes"].update(
        {"record.body": "{}", "job_uuid": "job", "task_uuid": "task"}
    )
    span["start_time_unix_nano"] = str(1790999323000000000 + index)
    span["end_time_unix_nano"] = str(1790999323100000000 + index)
    return detail


class DiagnosisInputPurposeTests(TestCase):
    def query(self, **params):
        return TraceListQuery(SimpleNamespace(uuid="space", type=2), None, params)

    @patch.object(SignozTraceProvider, "collect_traces")
    def test_business_lookalikes_are_counted_before_pagination_and_facets(self, collect):
        details = [trace(i) for i in range(12)] + [
            output(100 + i, "task_stats" if i % 2 else "diagnosis_record")
            for i in range(15)
        ]
        original = deepcopy(details)
        collect.return_value = {
            "data": details,
            "meta": {"totalItems": 27, "complete": True},
        }
        provider = SignozTraceProvider()
        first = provider.query_traces(
            self.query(purpose="diagnosis_input", limit=10, page=1)
        )
        second = provider.query_traces(
            self.query(purpose="diagnosis_input", limit=10, page=2)
        )
        self.assertEqual(first["meta"]["totalItems"], 27)
        self.assertEqual(len(first["data"]), 10)
        self.assertEqual(len(second["data"]), 10)
        third = provider.query_traces(
            self.query(purpose="diagnosis_input", limit=10, page=3)
        )
        self.assertEqual(
            {r["trace_id"] for r in first["data"] + second["data"] + third["data"]},
            {item["traceId"] for item in details},
        )
        from apps.core.trace_query.native_query import NativeTraceWindow

        self.assertEqual(
            first["facets"],
            NativeTraceWindow(details, project_id="space").facets({}),
        )
        # This test compares the full-window diagnosis and raw contracts; the
        # storage pagination boundary has separate request/response tests.
        with (patch.object(provider, "_query_trace_page", return_value=None),
              patch("apps.core.trace_query.signoz.snapshot_window.query_snapshot_window", return_value=None)):
            raw = provider._query_traces_legacy(self.query(limit=10, page=1))
        self.assertEqual(raw["meta"]["totalItems"], 27)
        self.assertTrue(
            all(r["name"] in {"diagnosis_record", "task_stats"} for r in raw["data"])
        )
        self.assertEqual(details, original)

    @patch.object(SignozTraceProvider, "collect_traces")
    def test_same_name_partial_conflicting_and_mixed_business_traces_remain(
        self, collect
    ):
        details = []
        for index, control in enumerate(
            ("same_name", "other_service", "partial", "conflict", "mixed", "nonroot")
        ):
            item = output(index)
            span = item["spans"][0]
            if control == "same_name":
                span["attributes"] = {}
                span.pop("resource")
                span.pop("service_name")
            elif control == "other_service":
                span["service_name"] = "business"
                span["resource"]["service.name"] = "business"
            elif control == "partial":
                span["attributes"].pop("task_uuid")
            elif control == "conflict":
                span["service_name"] = "business"
            elif control == "mixed":
                child = deepcopy(span)
                child.update(
                    span_id="real-child",
                    parent_span_id=span["span_id"],
                    name="real tool",
                )
                item["spans"].append(child)
            else:
                span.update(name="execute_tool", parent_span_id="external-parent")
            details.append(item)
        collect.return_value = {"data": details, "meta": {"complete": True}}
        result = SignozTraceProvider().query_traces(
            self.query(purpose="diagnosis_input")
        )
        self.assertEqual(result["meta"]["totalItems"], 6)
        self.assertEqual(
            next(r for r in result["data"] if r["trace_id"] == "trace-0004")[
                "span_count"
            ],
            2,
        )

    @patch.object(SignozTraceProvider, "collect_traces")
    def test_invalid_purpose_is_native_400_before_storage(self, collect):
        from apps.core.views.trace_unified import _handle_error

        for value in (None, "", "all", True, [], {}):
            with (
                self.subTest(value=value),
                self.assertRaises(TraceQueryServiceError) as caught,
            ):
                SignozTraceProvider().query_traces(self.query(purpose=value))
            response = _handle_error(caught.exception, "trace list")
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.data["code"], 3027)
        collect.assert_not_called()

    @patch.object(SignozTraceProvider, "collect_traces")
    def test_http_body_purpose_reaches_native_provider_and_invalid_value_rejects(
        self, collect
    ):
        from unittest.mock import Mock

        from rest_framework.test import APIRequestFactory, force_authenticate

        from apps.core.views import trace_unified

        provider = SignozTraceProvider()
        service = Mock()
        service.list_traces.side_effect = lambda **kwargs: provider.query_traces(
            TraceListQuery(kwargs["space"], kwargs["user"], kwargs["query_params"])
        )
        collect.return_value = {
            "data": [output(100), trace(1)],
            "meta": {"complete": True},
        }
        space = SimpleNamespace(uuid="space", type=2)
        view = trace_unified.UnifiedTraceListView.as_view(source_system="signoz")
        with (
            patch.object(
                trace_unified, "_get_space_or_error", return_value=(space, None)
            ),
            patch.object(trace_unified, "_check_access", return_value=None),
            patch.object(
                trace_unified, "get_default_trace_query_service", return_value=service
            ),
        ):
            for purpose, status in (("diagnosis_input", 200), (None, 400)):
                request = APIRequestFactory().post(
                    "/api/v1/spaces/space/signoz/traces/list",
                    {"purpose": purpose},
                    format="json",
                )
                force_authenticate(request, user=SimpleNamespace(is_authenticated=True))
                response = view(request, space_id="space")
                self.assertEqual(response.status_code, status)
                if status == 200:
                    self.assertEqual(response.data["data"]["meta"]["totalItems"], 2)
                else:
                    self.assertEqual(response.data["code"], 3027)


class DiagnosisStorageTests(TestCase):
    def setUp(self):
        self.enterContext(
            override_settings(
                AIVISION_DIAGNOSIS_STORAGE_MODE="split",
                AIVISION_DIAGNOSIS_STORAGE_KEY="synthetic-key",
                SIGNOZ_INTERNAL_URL="http://internal/",
                AIVISION_SIGNOZ_QUERY_ENDPOINT="http://internal",
                SIGNOZ_SPANS_TABLE="signoz_traces",
            )
        )

    @patch("apps.core.trace_query.diagnosis_storage.httpx.get")
    def test_fail_closed_at_startup(self, get):
        from django.core.exceptions import ImproperlyConfigured

        from apps.core.trace_query.diagnosis_storage import verify_diagnosis_storage

        descriptor = {
            "schema_version": 1,
            "installation_id": "f" * 32,
            "mode": "split",
            "prefix": "signoz",
            "business_table": "signoz_traces",
            "result_table": "signoz_diagnosis_outputs",
        }
        get.return_value.status_code = 200
        get.return_value.json.return_value = descriptor
        verify_diagnosis_storage()
        get.assert_called_once_with(
            "http://internal/v1/diagnosis-storage",
            headers={"X-AIVision-Diagnosis-Storage-Key": "synthetic-key"},
            timeout=2,
            follow_redirects=False,
            trust_env=False,
        )
        for change in (
            {"mode": "legacy"},
            {"installation_id": ""},
            {"schema_version": True},
            {"result_table": "signoz_traces"},
            {"prefix": "other"},
        ):
            get.return_value.json.return_value = {**descriptor, **change}
            with self.assertRaises(ImproperlyConfigured):
                verify_diagnosis_storage()
        get.return_value.status_code = 302
        with self.assertRaises(ImproperlyConfigured):
            verify_diagnosis_storage()
        get.reset_mock()
        with override_settings(AIVISION_SIGNOZ_QUERY_ENDPOINT="http://other"):
            with self.assertRaises(ImproperlyConfigured):
                verify_diagnosis_storage()
        with override_settings(AIVISION_DIAGNOSIS_STORAGE_KEY=""):
            with self.assertRaises(ImproperlyConfigured):
                verify_diagnosis_storage()
        for invalid in (
            {"AIVISION_DIAGNOSIS_STORAGE_MODE": "legacy"},
            {"SIGNOZ_INTERNAL_URL": "https://user:pass@host"},
        ):
            with override_settings(**invalid), self.assertRaises(ImproperlyConfigured):
                verify_diagnosis_storage()
        get.assert_not_called()

    @patch("apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config")
    @patch("apps.core.trace_query.signoz.provider._SigNozClient")
    def test_diagnosis_checks_every_source_before_reading(self, client, config):
        query = TraceListQuery(
            SimpleNamespace(uuid="space", type=2), None, {"purpose": "diagnosis_input"}
        )
        config.return_value = {"endpoint": "http://other"}
        with self.assertRaises(TraceQueryServiceError) as error:
            SignozTraceProvider().query_traces(query)
        self.assertEqual(error.exception.code, 3011)
        client.assert_not_called()

        # Reconfiguration between list and detail cannot redirect a material read.
        config.side_effect = [{"endpoint": "http://internal/"}, {"endpoint": "http://other"}]
        client.return_value.get.return_value = {
            "data": [{"trace_id": "trace-1"}],
            "meta": {"page": 1, "totalItems": 1, "totalPages": 1, "limit": 200},
        }
        with self.assertRaises(TraceQueryServiceError) as error:
            SignozTraceProvider().query_traces(query)
        self.assertEqual(error.exception.code, 3011)
        client.assert_called_once()
        self.assertEqual(
            client.return_value.get.call_args.kwargs["params"]["purpose"], "diagnosis_input"
        )

    @patch("apps.core.trace_query.signoz.provider.get_space_model_prices", return_value={})
    @patch("apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config",
           return_value={"endpoint": "http://internal"})
    @patch("apps.core.trace_query.signoz.provider.requests.get")
    def test_diagnosis_list_facets_and_detail_counts_require_filtered_storage(self, get, *_):
        detail = trace(1)
        detail["spans"][0]["resource"] = {"aivision.space.id": "space"}
        listing = {
            "data": [{"trace_id": detail["traceId"], "span_count": 1}],
            "meta": {"page": 1, "totalItems": 1, "totalPages": 1, "limit": 200},
        }

        def response(body, confirmed=True):
            result = requests.Response()
            result.status_code = 200
            result._content = json.dumps(body).encode()
            result._content_consumed = True
            if confirmed:
                result.headers["X-AIVision-Trace-Purpose"] = "diagnosis_input"
            return result

        query = TraceListQuery(
            SimpleNamespace(uuid="space", type=2), None, {"purpose": "diagnosis_input"}
        )
        provider = SignozTraceProvider()
        for read in (provider.query_traces, provider.list_facets):
            get.reset_mock()
            get.side_effect = [response(listing), response(detail), response(listing)]
            self.assertEqual(read(query)["meta"]["totalItems"], 1)
            self.assertEqual(get.call_count, 3)
            for call in get.call_args_list:
                self.assertEqual(call.kwargs["params"]["purpose"], "diagnosis_input")

        for missing in range(3):
            get.side_effect = [
                response(body, i != missing)
                for i, body in enumerate((listing, detail, listing))
            ]
            with self.subTest(missing=missing), self.assertRaises(TraceQueryServiceError) as error:
                provider.query_traces(query)
            self.assertEqual(error.exception.code, 3035)

        get.side_effect = [response(listing, False)]
        self.assertEqual(provider.list_traces(TraceListQuery(query.space, None, {})), listing)
        self.assertNotIn("purpose", get.call_args.kwargs["params"])

    @override_settings(AIVISION_DIAGNOSIS_STORAGE_KEY="")
    def test_serving_entrypoints_require_storage_even_when_management_is_offline(self):
        import runpy

        from django.core.exceptions import ImproperlyConfigured

        for entrypoint in ("asgi", "wsgi"):
            with self.subTest(entrypoint=entrypoint), self.assertRaises(ImproperlyConfigured):
                runpy.run_module(f"aivision_backend.{entrypoint}")
