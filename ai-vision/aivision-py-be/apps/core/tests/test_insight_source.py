"""Exercise the native query stack with only the SigNoz transport stubbed."""

import json
from unittest.mock import patch

from django.test import TestCase, override_settings
from requests.exceptions import Timeout

from apps.core.models import AgentTypeConfig, DataSource, Space
from apps.core.services.insight_source import InsightSourceError, sample_traces
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)
from apps.core.tests.test_native_query import trace
from apps.core.trace_query.native_query import NativeTraceWindow
from apps.core.trace_query.signoz.read_model import CONTRACT, PATH


@override_settings(AIVISION_QUERY_MODE="auto")
class InsightSourceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_local_user("insight-reader")
        cls.space = Space.objects.create(name="Insights", type=1, creator=cls.user)
        create_test_space_member(space=cls.space, user=cls.user, role=1)
        kind = AgentTypeConfig.objects.create(agent_name="SDK", agent_product="sdk")
        for name in ("first", "second"):
            cls.agent = create_test_agent(
                space=cls.space, agent_type=kind, agent_product="sdk", name=name
            )
        cls.source = DataSource.objects.create(
            agent_type=kind,
            source_system="signoz",
            datasource_type="traces",
            enabled=1,
            config={
                "endpoint": "https://signoz.invalid",
                "agent_product_filter": "stored-sdk",
            },
        )

    def setUp(self):
        get = patch("apps.core.trace_query.signoz.provider._SigNozClient.get")
        self.get = get.start()
        self.addCleanup(get.stop)
        self.params = dict(
            space=self.space,
            user=self.user,
            agent=self.agent,
            start_ms=1790989323000,
            end_ms=1790989324000,
            limit=1,
        )

    def page(self, detail, *, total=1):
        detail["spans"][0]["resource_attributes"] = {
            "aivision.space.id": self.space.uuid,
            "aivision.agent.id": self.agent.uuid,
        }
        window = NativeTraceWindow(
            [detail], project_id=self.space.uuid, include_previews=True
        )
        row = dict(window.rows[0], _traceTags=[], _sceneValues=[], sourceRevision=1)
        # Metadata-only pages carry bounded previews but no original messages.
        for side in ("input", "output"):
            row.pop(f"attributes.gen_ai.{side}.messages")

        def read(path, *, params):
            self.assertEqual(path, PATH + "/page")
            self.assertEqual(params["metadata_only"], "true")
            return {
                "supported": True,
                "data": [row],
                "facets": window.facets({}),
                "meta": {
                    "contract": CONTRACT,
                    "complete": True,
                    "environmentSemantics": "root-span-resource-v1",
                    "userIdentitySemantics": "trace-sdk-user-id-v1",
                    "from": self.params["start_ms"],
                    "to": self.params["end_ms"],
                    "space_id": self.space.uuid,
                    "agent_uuid": self.agent.uuid,
                    "agent_product": "stored-sdk",
                    "user": self.user.uuid,
                    "page": 1,
                    "limit": 1,
                    "totalItems": total,
                    "totalPages": total,
                    "projection_context": params["projection_context"],
                },
            }

        self.get.side_effect = read
        return row

    def test_scoped_latest_error_page_preserves_sampling_and_preview_semantics(self):
        detail = trace(1, status=2)
        text = '{"content":"literal user message"}'
        detail["spans"][0]["attributes"].update(
            {
                "langfuse.trace.input": [
                    {"role": "system", "content": "private history"},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": "https://private.invalid/secret",
                            },
                            {"type": "text", "text": text},
                        ],
                    },
                ],
                "langfuse.trace.output": "答" * 1600,
            }
        )
        self.page(detail, total=17)
        samples, matched = sample_traces(**self.params, errors_only=True)
        self.get.assert_called_once()
        params = self.get.call_args.kwargs["params"]
        self.assertEqual(params["orderBy"], "start_time_unix_nano.desc")
        self.assertEqual(
            json.loads(params["filters"]),
            [{"field": "status_code", "op": "=", "value": 2}],
        )
        self.assertEqual(matched, 17)
        [sample] = samples
        self.assertEqual(sample["trace_id"], "trace-0001")
        self.assertEqual(sample["start_ms"], 1790989323000)
        self.assertEqual(sample["end_ms"], 1790989323100)
        self.assertEqual(sample["input"], text)
        self.assertTrue(sample["truncated"])
        self.assertTrue(0 < len(sample["output"]) <= 1024)
        self.assertIs(sample["is_error"], True)
        self.assertEqual(sample["duration_ms"], 100)
        self.assertEqual(sample["total_tokens"], 12)

    def test_missing_io_and_usage_stay_in_sample(self):
        self.page(trace(1, usage=False))
        [sample], matched = sample_traces(**self.params)
        self.assertEqual(matched, 1)
        self.assertEqual((sample["input"], sample["output"]), ("", ""))
        self.assertIsNone(sample["total_tokens"])
        self.assertIs(sample["is_error"], False)

    def test_wrong_agent_and_transport_errors_do_not_become_empty_reports(self):
        row = self.page(trace(1))
        row["resource.attributes.aivision.agent.id"] = "different-instance"
        with self.assertRaisesRegex(InsightSourceError, "^source_unavailable$"):
            sample_traces(**self.params)
        self.get.side_effect = Timeout("sensitive endpoint")
        with self.assertRaisesRegex(InsightSourceError, "^source_unavailable$"):
            sample_traces(**self.params)

    def test_rejects_oversized_sample_and_non_signoz_route_before_storage(self):
        for limit in (True, 0, 501):
            with self.subTest(limit=limit), self.assertRaises(InsightSourceError):
                sample_traces(**{**self.params, "limit": limit})
        self.source.source_system = "langfuse"
        self.source.save()
        with self.assertRaisesRegex(InsightSourceError, "^unsupported_source$"):
            sample_traces(**self.params)
        self.get.assert_not_called()
