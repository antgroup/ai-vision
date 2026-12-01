"""Cross-repo parity test driven by SigNoz TestAgentPricingInventoryLongWindows."""
import json
import os
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.core.services import model_pricing as pricing
from apps.core.tests import test_model_pricing as fixtures
from apps.core.tests.helpers import create_test_agent
from apps.core.trace_query.pricing_inventory import CONTRACT
from apps.core.trace_query.signoz.provider import _SigNozClient
from apps.core.trace_query.signoz.read_model import PATH, projection_context
from apps.core.trace_query.signoz.read_model_projection import _publish_chunk, _snapshot_chunk, build_projection
from apps.core.trace_query.types import TraceQueryServiceError


@skipUnless(os.environ.get('PRICING_TEST_ORACLE'), 'run through the SigNoz isolated SQL integration test')
@override_settings(AIVISION_QUERY_MODE='auto')
class AgentPricingLiveTests(TestCase):
    def test_long_window_parity(self):
        fixtures.PricingApiTests.setUp(self)
        self.space.uuid = os.environ['PRICING_TEST_SPACE']
        self.space.save(update_fields=['uuid'])
        create_test_agent(space=self.space, uuid='agent', agent_product='langfuse', name='Pricing fixture')
        self.base = f'/api/v1/spaces/{self.space.uuid}/model-pricing'
        pricing.store_catalog(fixtures.catalog())
        for model, rate in (('free', '0'), ('partial', '1.25')):
            pricing.create_rule(space=self.space, user=self.users[0], data={
                'model': model, 'provider': 'openai', 'kind': 'manual',
                'effectiveFrom': '2026-01-01T00:00:00Z', 'rates': {'input': rate, 'output': rate},
            })
        cfg = {'endpoint': os.environ['PRICING_TEST_SIGNOZ'], 'agent_product_filter': 'Codex'}
        self.enterContext(patch('apps.core.services.model_pricing.resolve_signoz_runtime_config', return_value=cfg))
        self.enterContext(patch('apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config', return_value=cfg))
        raw = {d: json.loads((Path(os.environ['PRICING_TEST_ORACLE']) / f'{d}d.json').read_text()) for d in (1, 7)}

        def inventory(days):
            response = self.client.get(self.base + '/inventory', {
                **{key: raw[days]['meta'][key] for key in ('from', 'to')}, 'agent_uuid': 'agent',
            })
            self.assertEqual(response.status_code, 200, response.data)
            return response.data['data']

        def baseline(path, *, params, **kwargs):
            if path.endswith('/metrics-window'):
                return {'supported': False, 'reason': 'use original raw snapshot'}
            payload = next(p for p in raw.values() if p['meta']['from'] == params['from'])
            return {**payload, 'meta': {**payload['meta'], 'projection_context': params['projection_context']}}

        with patch.object(_SigNozClient, 'get', side_effect=baseline):
            expected = {d: inventory(d) for d in raw}
        for d, calls in ((1, 209), (7, 221)):
            totals = expected[d]['costCoverage']
            self.assertEqual(totals['billableCalls'], calls)
            self.assertGreater(totals['subscriptionCalls'], 0)
            self.assertGreater(totals['unknownCalls'], 0)
            self.assertGreater(totals['reportedCalls'], 0)
            self.assertFalse(totals['additive'])
            self.assertIsNone(totals['knownSubtotal'])
            by_model = {row['model']: row for row in expected[d]['models']}
            reported = by_model['reported']['costCoverage']
            self.assertEqual(reported['reportedCalls'], {1: 34, 7: 36}[d])
            self.assertEqual(reported['knownSubtotal'], {1: '0.41973', 7: '0.44442'}[d])
            self.assertEqual(by_model['free']['costCoverage']['knownSubtotal'], '0')
            for model in ('parent', 'child'):
                self.assertEqual(by_model[model]['calls'], 1)
                self.assertFalse(by_model[model]['costCoverage']['additive'])
                self.assertIsNone(by_model[model]['costCoverage']['knownSubtotal'])
        transport = _SigNozClient(cfg)
        prices = pricing.get_space_model_prices(self.space)
        for d in (1, 7):
            with self.assertRaises(TraceQueryServiceError) as failure:
                transport.get(PATH + '/metrics-window', params={
                    **{key: raw[d]['meta'][key] for key in ('from', 'to', 'space_id', 'agent_product', 'agent_uuid')},
                    'projection_context': projection_context(prices), 'raw': 'false',
                })
            self.assertEqual(failure.exception.code, 3036)
        original_get = _SigNozClient.get
        receipts = []

        def actual_get(client, path, **kwargs):
            data = original_get(client, path, **kwargs)
            receipts.append(data)
            return data

        def compare(stage):
            with patch.object(_SigNozClient, 'get', actual_get):
                for d in (1, 7):
                    with self.subTest(stage=stage, days=d):
                        receipts.clear()
                        self.assertEqual(inventory(d), expected[d])
                        self.assertEqual(len(receipts), 1)
                        if stage == 'aggregate':
                            self.assertEqual(receipts[0]['contract'], CONTRACT)
                        else:
                            self.assertEqual(receipts[0]['contract'], 'native-trace-metrics-window-v1')
                            self.assertGreater(receipts[0]['meta']['rawTraceCount'], 0)
                            if stage == 'hybrid':
                                self.assertGreater(receipts[0]['meta']['projectedTraceCount'], 0)

        compare('raw')
        ids = [row['traceId'] for row in raw[7]['raw']]
        nested = next(row['traceId'] for row in raw[7]['raw'] if len(row['spans']) == 2)
        ids.remove(nested)
        def publish(batch, *, facts='current'):
            snapshots = _snapshot_chunk(transport, self.space.uuid, batch)
            documents = [build_projection(s, space_id=str(self.space.uuid), prices=prices) for s in snapshots]
            for document in documents:
                if facts == 'legacy':
                    del document['row']['_pricingInventoryV1']
                elif facts == 'declined':
                    document['row']['_pricingInventoryV1'] = None
            for receipt in _publish_chunk(transport, documents):
                self.assertTrue(receipt.get('published'), receipt)

        def needs_backfill():
            dirty = transport.get(PATH + '/dirty', params={
                'space_id': str(self.space.uuid), 'projection_context': projection_context(prices),
                'required_pricing': CONTRACT, 'limit': 500,
            })
            self.assertTrue(dirty['supported'])
            self.assertFalse(dirty['has_more'])
            return nested in {row['trace_id'] for row in dirty['data']}

        for start in range(0, len(ids), 16):
            publish(ids[start:start + 16])
        compare('hybrid')
        publish([nested], facts='legacy')
        self.assertTrue(needs_backfill())
        publish([nested], facts='declined')
        self.assertFalse(needs_backfill())
        for d in (1, 7):
            self.assertEqual(inventory(d), expected[d])
        publish([nested])
        self.assertFalse(needs_backfill())
        compare('aggregate')
