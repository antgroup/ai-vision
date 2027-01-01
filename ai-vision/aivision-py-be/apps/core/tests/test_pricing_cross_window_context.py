"""Cross-window pricing context validation, opt-in headers, and fallback handling."""
import json
from copy import deepcopy
from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.core.services import model_pricing as pricing
from apps.core.services.onboarding_demo import DEMO_METADATA_KEY, demo_agent_uuid
from apps.core.tests import test_model_pricing as pricing_tests
from apps.core.tests.helpers import create_test_agent
from apps.core.tests.test_trace_query_memory import response
from apps.core.trace_query.metrics_projection import ROW_FIELDS
from apps.core.trace_query.native_query import NativeTraceWindow
from apps.core.trace_query.pricing_inventory import (
    CONTRACT,
    MIXED_CONTRACT,
    project_pricing_groups,
)
from apps.core.trace_query.semantics import usage as usage_semantics
from apps.core.trace_query.signoz.provider import SignozTraceProvider
from apps.core.trace_query.signoz.read_model import projection_context
from apps.core.trace_query.signoz.read_model_projection import build_projection
from apps.core.trace_query.types import BaseTraceQuery


@override_settings(AIVISION_QUERY_MODE='auto')
class PricingCrossWindowContextTests(TestCase):
    def setUp(self):
        pricing_tests.PricingApiTests.setUp(self)
        pricing.store_catalog(pricing_tests.catalog())
        self.t_ms = 1790980000000
        self.u_ms = self.t_ms + 10000
        self.agent = create_test_agent(space=self.space, agent_product='langfuse', name='Primary')
        self.config = {
            'endpoint': 'http://signoz.test',
            'api_key': 'fixture-key',
            'agent_product_filter': 'langfuse',
        }
        self.enterContext(patch('apps.core.services.model_pricing.resolve_signoz_runtime_config', return_value=self.config))
        self.enterContext(patch('apps.core.trace_query.signoz.provider.resolve_signoz_runtime_config', return_value=self.config))
        self.legacy = self.enterContext(patch.object(
            SignozTraceProvider,
            'collect_traces',
            side_effect=AssertionError('pricing must not invoke collect_traces on snapshot-capable storage'),
        ))
        self.get = self.enterContext(patch('apps.core.trace_query.signoz.provider.requests.get'))

    def make_span(
        self,
        trace_id,
        span_id,
        start_ms,
        *,
        parent_span_id='',
        obs_type='GENERATION',
        provider='openai',
        model='gpt-4.1',
        cost='0.01',
        agent_uuid=None,
        space_id=None,
        extra_attrs=None,
    ):
        attrs = {'langfuse.observation.type': obs_type}
        if obs_type in {'GENERATION', 'EMBEDDING'}:
            attrs.update({
                'gen_ai.provider.name': provider,
                'gen_ai.request.model': model,
            })
            if cost is not None:
                attrs['gen_ai.usage.total_cost'] = cost
        if extra_attrs:
            attrs.update(extra_attrs)
        start_ns = start_ms * 1000000
        return {
            'trace_id': trace_id,
            'span_id': span_id,
            'parent_span_id': parent_span_id,
            'name': span_id,
            'start_time_unix_nano': str(start_ns),
            'end_time_unix_nano': str(start_ns + 500000),
            'resource_attributes': {
                'aivision.space.id': str(space_id or self.space.uuid),
                'aivision.agent.id': agent_uuid if agent_uuid is not None else self.agent.uuid,
                'aivision.agent.product': 'langfuse',
            },
            'attributes': attrs,
        }

    @staticmethod
    def context_span(span):
        """Mimic SigNoz's allowlisted out-of-window contextSpan projection."""
        keep_res = {'aivision.space.id', 'aivision.agent.id', 'aivision.agent.product'}
        keep_attrs = {
            'langfuse.observation.type', 'gen_ai.span.kind', 'openinference.span.kind',
            'gen_ai.operation.name', 'aivision.normalization.sources',
            'agentic.decision.type', 'agentic.decision.model',
            'gen_ai.request.model', 'gen_ai.response.model',
            'langfuse.observation.model.name', 'llm.model_name',
            'gen_ai.usage.input_tokens', 'gen_ai.usage.output_tokens', 'gen_ai.usage.total_tokens',
        }
        return {
            'trace_id': span['trace_id'],
            'span_id': span['span_id'],
            'parent_span_id': span.get('parent_span_id', ''),
            'start_time_unix_nano': span['start_time_unix_nano'],
            'end_time_unix_nano': span['end_time_unix_nano'],
            'resource_attributes': {
                k: v for k, v in (span.get('resource_attributes') or {}).items() if k in keep_res
            },
            'attributes': {
                k: v for k, v in (span.get('attributes') or {}).items() if k in keep_attrs
            },
        }

    def _prices(self):
        return pricing.get_space_model_prices(self.space)

    def _project_row(self, detail):
        source = {
            'supported': True, 'complete': True, 'contract': 'native-trace-source-v1',
            'trace_id': detail['traceId'], 'source_revision': 1, 'maintenance_generation': 1,
            'span_count': len(detail['spans']), 'spans': detail['spans'], 'scope_valid': True,
            'source_user_id': 'collector', 'source_agent_product': 'langfuse',
        }
        projected = build_projection(source, space_id=str(self.space.uuid), prices=self._prices())
        return {**{k: v for k, v in projected['row'].items() if k in ROW_FIELDS}, 'sourceRevision': 1}

    def _project_receipt_groups(self, details):
        combined = {}
        for detail in details:
            window = NativeTraceWindow([detail], project_id=str(self.space.uuid), prices=self._prices())
            for row in project_pricing_groups(window.traces[0]['observations']):
                key = (row['provider'], row['model'])
                target = combined.setdefault(key, {})
                for field, amount in row['values'].items():
                    target[field] = str(int(target.get(field, '0')) + int(amount))
        return [{'provider': k[0], 'model': k[1], 'values': v} for k, v in combined.items()]

    def _slice_traces(self, all_traces, lower, upper):
        from_ns, to_ns = lower * 1000000, upper * 1000000
        in_traces = []
        for trace_id, spans in all_traces:
            in_win = [s for s in spans if from_ns <= int(s['start_time_unix_nano']) < to_ns]
            if not in_win:
                continue
            out_win = [self.context_span(s) for s in spans if not (from_ns <= int(s['start_time_unix_nano']) < to_ns)]
            in_traces.append({'traceId': trace_id, 'spans': in_win, 'contextSpans': out_win})
        return in_traces

    def _build_wire_payload(
        self,
        *,
        all_traces,
        lower,
        upper,
        mode,
        agent_uuid='',
        projected_ids=frozenset(),
        include_context=True,
    ):
        sliced = self._slice_traces(all_traces, lower, upper)
        clean_details = [d for d in sliced if d['traceId'] in projected_ids and not d['contextSpans']]
        raw_details = [d for d in sliced if d not in clean_details]
        ctx_hash = projection_context(self._prices())

        def raw_entry(d):
            if include_context:
                return {'traceId': d['traceId'], 'spans': d['spans'], 'contextSpans': d['contextSpans']}
            return {'traceId': d['traceId'], 'spans': d['spans']}

        if mode in {'inventory', 'mixed'}:
            proj_groups = self._project_receipt_groups(clean_details)
            proj_calls = sum(int(row['values']['billableCalls']) for row in proj_groups)
            proj_spans = sum(len(d['spans']) for d in clean_details)
            proj_meta = {
                'from': lower, 'to': upper, 'space_id': str(self.space.uuid),
                'user': '', 'agent_product': 'langfuse', 'agent_uuid': agent_uuid,
                'projection_context': ctx_hash,
                'traceCount': len(clean_details), 'spanCount': proj_spans, 'billableCalls': proj_calls,
            }
            if include_context:
                proj_meta.update(pricingContext='v1', contextSpanCount=0)
            projected = {
                'supported': True, 'complete': True, 'contract': CONTRACT,
                'meta': proj_meta, 'groups': proj_groups,
            }
            if not raw_details:
                return projected
            raw_list = [raw_entry(d) for d in raw_details]
            mixed = {
                'supported': True, 'complete': True, 'contract': MIXED_CONTRACT,
                'projected': projected, 'raw': raw_list,
                'traceCount': len(clean_details) + len(raw_list),
                'spanCount': proj_spans + sum(len(d['spans']) for d in raw_details),
            }
            if include_context:
                mixed.update(
                    pricingContext='v1',
                    contextSpanCount=sum(len(d['contextSpans']) for d in raw_details),
                )
            return mixed

        rows = [self._project_row(d) for d in clean_details] if mode == 'metrics' else []
        raw_src = raw_details if mode == 'metrics' else sliced
        raw_list = [raw_entry(d) for d in raw_src]
        meta = {
            'from': lower, 'to': upper, 'space_id': str(self.space.uuid),
            'user': '', 'agent_product': 'langfuse', 'agent_uuid': agent_uuid,
            'projection_context': ctx_hash,
            'raw': mode == 'window',
            'traceCount': len(rows) + len(raw_list),
            'projectedTraceCount': len(rows),
            'rawTraceCount': len(raw_list),
            'omittedAgentTraceCount': 0,
            'spanCount': sum(r['span_count'] for r in rows) + sum(len(d['spans']) for d in raw_src),
            'rawSpanCount': sum(len(d['spans']) for d in raw_src),
        }
        if mode == 'metrics':
            meta['representation'] = 'metrics-v1'
        if include_context:
            meta.update(
                pricingContext='v1',
                contextSpanCount=sum(len(d['contextSpans']) for d in raw_src),
            )
        return {
            'supported': True, 'complete': True,
            'contract': 'native-trace-metrics-window-v1' if mode == 'metrics' else 'native-trace-window-v1',
            'rows': rows, 'raw': raw_list, 'meta': meta,
        }

    def _option_a_traces(self):
        return [
            ('traceA', [
                self.make_span('traceA', 'spanP', self.t_ms - 1, model='parent-model', cost='0.01'),
                self.make_span('traceA', 'spanC', self.t_ms, parent_span_id='spanP', model='child-model', cost='0.01'),
            ]),
            # Reused span_id 'spanC' in another trace must stay completely isolated.
            ('traceB', [
                self.make_span('traceB', 'spanC', self.t_ms + 1, model='independent-model', cost='0.01'),
            ]),
            # Exclusive upper bound U must never enter [from, U).
            ('traceC', [
                self.make_span('traceC', 'spanU', self.u_ms, model='upper-model', cost='0.01'),
            ]),
        ]

    def test_four_option_a_windows_across_scopes_and_contracts(self):
        traces = self._option_a_traces()
        windows = [
            (
                'parent_window',
                self.t_ms - 1000,
                self.t_ms,
                1,
                {'parent-model': (1, None, False)},
                None,
                False,
            ),
            (
                'child_window',
                self.t_ms,
                self.u_ms,
                2,
                {'child-model': (1, None, False), 'independent-model': (1, '0.01', True)},
                None,
                False,
            ),
            (
                'combined_window',
                self.t_ms - 1000,
                self.u_ms,
                3,
                {
                    'parent-model': (1, None, False),
                    'child-model': (1, None, False),
                    'independent-model': (1, '0.01', True),
                },
                None,
                False,
            ),
            (
                'independent_window',
                self.t_ms + 1,
                self.u_ms,
                1,
                {'independent-model': (1, '0.01', True)},
                '0.01',
                True,
            ),
        ]
        scenarios = [
            ('space_raw_metrics', {}, 'metrics', frozenset()),
            ('space_hybrid_metrics', {}, 'metrics', frozenset({'traceB'})),
            ('product_hybrid_metrics', {'agent_product': 'langfuse'}, 'metrics', frozenset({'traceB'})),
            ('agent_mixed', {'agent_uuid': self.agent.uuid}, 'mixed', frozenset({'traceB'})),
            ('agent_inventory_or_mixed', {'agent_uuid': self.agent.uuid}, 'inventory', frozenset({'traceA', 'traceB'})),
            ('space_window_raw_retry', {}, 'window', frozenset()),
        ]
        for sc_name, scope_params, mode, projected_ids in scenarios:
            for win_name, lower, upper, want_calls, want_models, want_total, want_additive in windows:
                with self.subTest(scenario=sc_name, window=win_name):
                    self.get.reset_mock()
                    payload = self._build_wire_payload(
                        all_traces=traces,
                        lower=lower,
                        upper=upper,
                        mode=mode,
                        agent_uuid=scope_params.get('agent_uuid', ''),
                        projected_ids=projected_ids,
                    )
                    if mode == 'window':
                        self.get.side_effect = [
                            response(json.dumps({'supported': False, 'reason': 'metrics unavailable'}).encode()),
                            response(json.dumps(payload).encode()),
                        ]
                    else:
                        self.get.side_effect = [response(json.dumps(payload).encode())]

                    res = self.client.get(self.base + '/inventory', {'from': str(lower), 'to': str(upper), **scope_params})
                    self.assertEqual(res.status_code, 200, res.data)
                    data = res.data['data']
                    cov = data['costCoverage']
                    self.assertEqual(cov['billableCalls'], want_calls)
                    self.assertEqual(cov['knownSubtotal'], want_total)
                    self.assertEqual(cov['additive'], want_additive)
                    self.assertNotIn('ownershipReason', cov)
                    got_models = {
                        row['model']: (row['calls'], row['costCoverage']['knownSubtotal'], row['costCoverage']['additive'])
                        for row in data['models']
                    }
                    self.assertEqual(got_models, want_models)
                    for row in data['models']:
                        self.assertNotIn('ownershipReason', row['costCoverage'])

                    # Verify opt-in header sent on every call and independent of Pricing-Inventory.
                    for call in self.get.call_args_list:
                        headers = call.kwargs['headers']
                        self.assertEqual(headers.get('X-AIVision-Pricing-Context'), '1')
                        if scope_params.get('agent_uuid'):
                            self.assertEqual(headers.get('X-AIVision-Pricing-Inventory'), '1')
                        else:
                            self.assertNotIn('X-AIVision-Pricing-Inventory', headers)
                    if mode == 'window':
                        self.assertEqual(self.get.call_count, 2)
                        self.assertTrue(self.get.call_args_list[1].args[0].endswith('/read-model/window'))
                    else:
                        self.assertEqual(self.get.call_count, 1)

    def test_controls_non_billable_parent_grandparent_through_tool_and_promoted_decision(self):
        # Control (a): non-billable TOOL parent out-of-window -> child + independent stay additive ('0.02').
        tool_traces = [
            ('traceTool', [
                self.make_span('traceTool', 'toolP', self.t_ms - 1, obs_type='TOOL', extra_attrs={'gen_ai.operation.name': 'execute_tool'}),
                self.make_span('traceTool', 'genC', self.t_ms, parent_span_id='toolP', model='gpt-4.1', cost='0.01'),
            ]),
            ('traceIndep', [
                self.make_span('traceIndep', 'indep', self.t_ms + 1, model='gpt-4.1', cost='0.01'),
            ]),
        ]
        for mode, scope_params in (('metrics', {}), ('mixed', {'agent_uuid': self.agent.uuid})):
            with self.subTest(control='non_billable_parent', mode=mode):
                payload = self._build_wire_payload(
                    all_traces=tool_traces, lower=self.t_ms, upper=self.u_ms,
                    mode=mode, agent_uuid=scope_params.get('agent_uuid', ''),
                )
                self.get.side_effect = [response(json.dumps(payload).encode())]
                res = self.client.get(self.base + '/inventory', {'from': str(self.t_ms), 'to': str(self.u_ms), **scope_params})
                self.assertEqual(res.status_code, 200, res.data)
                cov = res.data['data']['costCoverage']
                self.assertEqual((cov['billableCalls'], cov['knownSubtotal'], cov['additive']), (2, '0.02', True))

        # Control (b): billable grandparent -> non-billable TOOL wrapper -> billable child.
        gp_traces = [
            ('traceGrand', [
                self.make_span('traceGrand', 'gp', self.t_ms - 2, model='gp-model', cost='0.01'),
                self.make_span('traceGrand', 'wrap', self.t_ms - 1, parent_span_id='gp', obs_type='TOOL', extra_attrs={'gen_ai.operation.name': 'execute_tool'}),
                self.make_span('traceGrand', 'child', self.t_ms, parent_span_id='wrap', model='child-model', cost='0.01'),
            ]),
        ]
        for mode, scope_params in (('metrics', {}), ('mixed', {'agent_uuid': self.agent.uuid})):
            with self.subTest(control='billable_grandparent', mode=mode):
                payload = self._build_wire_payload(
                    all_traces=gp_traces, lower=self.t_ms, upper=self.u_ms,
                    mode=mode, agent_uuid=scope_params.get('agent_uuid', ''),
                )
                self.get.side_effect = [response(json.dumps(payload).encode())]
                res = self.client.get(self.base + '/inventory', {'from': str(self.t_ms), 'to': str(self.u_ms), **scope_params})
                self.assertEqual(res.status_code, 200, res.data)
                data = res.data['data']
                self.assertEqual((data['costCoverage']['billableCalls'], data['costCoverage']['knownSubtotal'], data['costCoverage']['additive']), (1, None, False))
                self.assertEqual(len(data['models']), 1)
                self.assertEqual(data['models'][0]['model'], 'child-model')
                self.assertFalse(data['models'][0]['costCoverage']['additive'])
                self.assertIsNone(data['models'][0]['costCoverage']['knownSubtotal'])

        # Control (c): promoted model-backed DECISION parent out-of-window marks child non-additive.
        decision_traces = [
            ('traceDecision', [
                self.make_span(
                    'traceDecision', 'decP', self.t_ms - 1, obs_type='DECISION',
                    extra_attrs={
                        'agentic.decision.type': 'model_routing',
                        'agentic.decision.model': 'router-v1',
                        'gen_ai.usage.input_tokens': 12,
                    },
                ),
                self.make_span('traceDecision', 'genC', self.t_ms, parent_span_id='decP', model='child-model', cost='0.01'),
            ]),
        ]
        payload = self._build_wire_payload(
            all_traces=decision_traces, lower=self.t_ms, upper=self.u_ms,
            mode='mixed', agent_uuid=self.agent.uuid,
        )
        self.get.side_effect = [response(json.dumps(payload).encode())]
        res = self.client.get(self.base + '/inventory', {'from': str(self.t_ms), 'to': str(self.u_ms), 'agent_uuid': self.agent.uuid})
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['data']['costCoverage']['billableCalls'], 1)
        self.assertFalse(res.data['data']['costCoverage']['additive'])
        self.assertIsNone(res.data['data']['costCoverage']['knownSubtotal'])

    def test_single_nested_ownership_scan_in_mixed_pricing_and_native_inventory(self):
        traces = self._option_a_traces()
        # 1) read_mixed_pricing end-to-end: strictly 1 call to _nested_billable_calls.
        mixed = self._build_wire_payload(
            all_traces=traces, lower=self.t_ms, upper=self.u_ms,
            mode='mixed', agent_uuid=self.agent.uuid, projected_ids=frozenset({'traceB'}),
        )
        self.get.side_effect = [response(json.dumps(mixed).encode())]
        with patch.object(usage_semantics, '_nested_billable_calls', wraps=usage_semantics._nested_billable_calls) as scans:
            res = self.client.get(self.base + '/inventory', {'from': str(self.t_ms), 'to': str(self.u_ms), 'agent_uuid': self.agent.uuid})
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(scans.call_count, 1)
        self.assertFalse(res.data['data']['costCoverage']['additive'])

        # 2) native_inventory with pre-built window + pricingContextObservations: strictly 1 scan across models + overall.
        in_details = [
            {'traceId': 'traceA', 'spans': [self.make_span('traceA', 'spanC', self.t_ms, parent_span_id='spanP', model='child-model', cost='0.01')]},
            {'traceId': 'traceB', 'spans': [self.make_span('traceB', 'spanC', self.t_ms + 1, model='independent-model', cost='0.01')]},
        ]
        window = NativeTraceWindow(in_details, project_id=str(self.space.uuid), prices=self._prices())
        from apps.core.trace_query.semantics.observations import project_observation
        ctx_obs = (project_observation(
            self.context_span(self.make_span('traceA', 'spanP', self.t_ms - 1, model='parent-model', cost='0.01')),
            project_id=str(self.space.uuid), trace_id='traceA', prices=(),
        ),)
        meta = {
            'complete': True, 'totalItems': 2, 'from': self.t_ms, 'to': self.u_ms,
            'pricingContext': 'v1', 'pricingContextObservations': ctx_obs, 'unverifiedRawTraceIds': frozenset(),
        }
        with (
            patch.object(SignozTraceProvider, '_window', return_value=(window, meta)),
            patch.object(usage_semantics, '_nested_billable_calls', wraps=usage_semantics._nested_billable_calls) as scans,
        ):
            res = self.client.get(self.base + '/inventory', {'from': str(self.t_ms), 'to': str(self.u_ms)})
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(scans.call_count, 1)
        by_model = {row['model']: row['costCoverage'] for row in res.data['data']['models']}
        self.assertEqual((by_model['child-model']['additive'], by_model['child-model']['knownSubtotal']), (False, None))
        self.assertEqual((by_model['independent-model']['additive'], by_model['independent-model']['knownSubtotal']), (True, '0.01'))

    def test_precision_fallback_preserves_pricing_context_and_cross_window_overlap(self):
        traces = [
            ('traceA', [
                self.make_span('traceA', 'spanP', self.t_ms - 1, model='parent-model', cost='0.01'),
                self.make_span('traceA', 'spanC', self.t_ms, parent_span_id='spanP', model='precise-child', cost='0.0000000000005'),
            ]),
            ('traceB', [
                self.make_span('traceB', 'spanB', self.t_ms + 1, model='independent-model', cost='0.01'),
            ]),
        ]
        mixed = self._build_wire_payload(
            all_traces=traces, lower=self.t_ms, upper=self.u_ms,
            mode='mixed', agent_uuid=self.agent.uuid, projected_ids=frozenset({'traceB'}),
        )
        obs_fallback = self._build_wire_payload(
            all_traces=traces, lower=self.t_ms, upper=self.u_ms,
            mode='metrics', agent_uuid=self.agent.uuid, projected_ids=frozenset({'traceB'}),
        )
        self.get.side_effect = [response(json.dumps(mixed).encode()), response(json.dumps(obs_fallback).encode())]
        res = self.client.get(self.base + '/inventory', {'from': str(self.t_ms), 'to': str(self.u_ms), 'agent_uuid': self.agent.uuid})
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(
            [c.kwargs['headers'].get('X-AIVision-Pricing-Inventory') for c in self.get.call_args_list],
            ['1', 'observations'],
        )
        self.assertEqual(
            [c.kwargs['headers'].get('X-AIVision-Pricing-Context') for c in self.get.call_args_list],
            ['1', '1'],
        )
        by_model = {row['model']: row['costCoverage'] for row in res.data['data']['models']}
        self.assertEqual((by_model['precise-child']['additive'], by_model['precise-child']['knownSubtotal']), (False, None))
        self.assertEqual((by_model['independent-model']['additive'], by_model['independent-model']['knownSubtotal']), (True, '0.01'))
        self.assertFalse(res.data['data']['costCoverage']['additive'])
        self.assertIsNone(res.data['data']['costCoverage']['knownSubtotal'])

    def test_ordinary_non_pricing_callers_omit_header_and_reject_unexpected_context(self):
        provider = SignozTraceProvider()
        query = BaseTraceQuery(self.space, self.users[0], {'from': self.t_ms, 'to': self.u_ms})
        clean = self._build_wire_payload(
            all_traces=[('traceB', [self.make_span('traceB', 'spanB', self.t_ms + 1)])],
            lower=self.t_ms, upper=self.u_ms, mode='metrics', include_context=False,
        )
        self.get.side_effect = [response(json.dumps(clean).encode())]
        window, meta = provider._window(query, _metrics=True)
        self.assertEqual(len(window.traces), 1)
        self.assertNotIn('X-AIVision-Pricing-Context', self.get.call_args.kwargs['headers'])
        self.assertNotIn('pricingContext', meta)
        self.assertNotIn('pricingContextObservations', meta)

        # If a broken server leaks pricingContext to a non-pricing caller, reject fail-closed (3035).
        leaked = self._build_wire_payload(
            all_traces=[('traceB', [self.make_span('traceB', 'spanB', self.t_ms + 1)])],
            lower=self.t_ms, upper=self.u_ms, mode='metrics', include_context=True,
        )
        self.get.side_effect = [response(json.dumps(leaked).encode())]
        with self.assertRaises(Exception) as exc:
            provider._window(query, _metrics=True)
        self.assertEqual(exc.exception.code, 3035)

    def test_context_spans_apply_demo_exclusion_consistently_at_space_and_agent_scopes(self):
        demo = create_test_agent(
            uuid=demo_agent_uuid(self.space.uuid), space=self.space, name='Example',
            agent_product='langfuse', metadata={DEMO_METADATA_KEY: {'sample_digest': 'fixture'}},
        )
        # Mixed demo out-of-window parent + production in-window child: at Space scope demo parent is excluded.
        mixed_demo_parent = [
            ('traceDemoParent', [
                self.make_span('traceDemoParent', 'demoP', self.t_ms - 1, model='demo-model', cost='0.5', agent_uuid=demo.uuid),
                self.make_span('traceDemoParent', 'prodC', self.t_ms, parent_span_id='demoP', model='prod-model', cost='0.25', agent_uuid=self.agent.uuid),
            ]),
        ]
        payload = self._build_wire_payload(all_traces=mixed_demo_parent, lower=self.t_ms, upper=self.u_ms, mode='metrics')
        self.get.side_effect = [response(json.dumps(payload).encode())]
        space_res = self.client.get(self.base + '/inventory', {'from': str(self.t_ms), 'to': str(self.u_ms)})
        self.assertEqual(space_res.status_code, 200, space_res.data)
        self.assertEqual([row['model'] for row in space_res.data['data']['models']], ['prod-model'])
        self.assertEqual(space_res.data['data']['costCoverage']['knownSubtotal'], '0.25')
        self.assertTrue(space_res.data['data']['costCoverage']['additive'])

        # Demo-only trace queried at Agent scope for demo.uuid DOES apply demo context overlap.
        demo_only = [
            ('traceDemoOnly', [
                self.make_span('traceDemoOnly', 'demoP', self.t_ms - 1, model='demo-parent', cost='0.5', agent_uuid=demo.uuid),
                self.make_span('traceDemoOnly', 'demoC', self.t_ms, parent_span_id='demoP', model='demo-child', cost='0.25', agent_uuid=demo.uuid),
            ]),
        ]
        demo_payload = self._build_wire_payload(
            all_traces=demo_only, lower=self.t_ms, upper=self.u_ms, mode='mixed', agent_uuid=demo.uuid,
        )
        self.get.side_effect = [response(json.dumps(demo_payload).encode())]
        demo_res = self.client.get(self.base + '/inventory', {'from': str(self.t_ms), 'to': str(self.u_ms), 'agent_uuid': demo.uuid})
        self.assertEqual(demo_res.status_code, 200, demo_res.data)
        self.assertEqual([row['model'] for row in demo_res.data['data']['models']], ['demo-child'])
        self.assertFalse(demo_res.data['data']['costCoverage']['additive'])
        self.assertIsNone(demo_res.data['data']['costCoverage']['knownSubtotal'])

    def test_validation_and_authorization_reject_malformed_or_unauthorized_context_spans(self):
        base_traces = [
            ('traceA', [
                self.make_span('traceA', 'spanP', self.t_ms - 1, model='parent-model', cost='0.01'),
                self.make_span('traceA', 'spanC', self.t_ms, parent_span_id='spanP', model='child-model', cost='0.01'),
            ]),
        ]

        # 1) Rejections on snapshot_window (metrics-window / window)
        valid_metrics = self._build_wire_payload(
            all_traces=base_traces, lower=self.t_ms, upper=self.u_ms, mode='metrics', agent_uuid=self.agent.uuid,
        )
        metrics_mutations = [
            ('foreign_space', 422, 3019, lambda p: p['raw'][0]['contextSpans'][0]['resource_attributes'].__setitem__('aivision.space.id', 'other-space')),
            ('foreign_agent', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0]['resource_attributes'].__setitem__('aivision.agent.id', 'other-agent')),
            ('missing_agent', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0]['resource_attributes'].pop('aivision.agent.id')),
            ('in_window_start_eq_from', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('start_time_unix_nano', str(self.t_ms * 1000000))),
            ('in_window_start_lt_to', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('start_time_unix_nano', str(self.u_ms * 1000000 - 1))),
            ('missing_timestamp', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].pop('start_time_unix_nano')),
            ('overflow_start_timestamp', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('start_time_unix_nano', '1000000000000000000000000000000')),
            ('overflow_end_timestamp', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('end_time_unix_nano', '1000000000000000000000000000000')),
            ('colliding_span_id', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('span_id', 'spanC')),
            ('duplicate_context_span_id', 422, 3035, lambda p: (p['raw'][0]['contextSpans'].append(deepcopy(p['raw'][0]['contextSpans'][0])), p['meta'].__setitem__('contextSpanCount', 2))),
            ('wrong_trace_id', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('trace_id', 'otherTrace')),
            ('missing_trace_id', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].pop('trace_id')),
            ('missing_context_spans_key', 422, 3035, lambda p: p['raw'][0].pop('contextSpans')),
            ('null_context_spans', 422, 3035, lambda p: p['raw'][0].__setitem__('contextSpans', None)),
            ('mismatched_context_count_high', 422, 3035, lambda p: p['meta'].__setitem__('contextSpanCount', 2)),
            ('mismatched_context_count_low', 422, 3035, lambda p: p['meta'].__setitem__('contextSpanCount', 0)),
            ('negative_context_count', 422, 3035, lambda p: p['meta'].__setitem__('contextSpanCount', -1)),
            ('bool_context_count', 422, 3035, lambda p: p['meta'].__setitem__('contextSpanCount', True)),
            ('exceeds_500k_span_limit', 422, 3035, lambda p: p['meta'].__setitem__('contextSpanCount', 500000)),
            ('unsupported_version', 422, 3035, lambda p: p['meta'].__setitem__('pricingContext', 'v2')),
            ('count_without_version', 422, 3035, lambda p: p['meta'].pop('pricingContext')),
            ('context_spans_without_pricing_context', 422, 3035, lambda p: (p['meta'].pop('pricingContext'), p['meta'].pop('contextSpanCount'))),
            ('bad_attributes_type', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('attributes', [])),
            ('bad_parent_id_type', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('parent_span_id', 123)),
        ]
        for label, status, code, mutate in metrics_mutations:
            with self.subTest(contract='metrics', case=label):
                bad = deepcopy(valid_metrics)
                mutate(bad)
                self.get.side_effect = [response(json.dumps(bad).encode())]
                res = self.client.get(
                    self.base + '/inventory',
                    {'from': str(self.t_ms), 'to': str(self.u_ms), 'agent_uuid': self.agent.uuid},
                )
                self.assertEqual(res.status_code, status, (label, res.data))
                self.assertEqual(res.data['code'], code)
                self.assertIsNone(res.data.get('data'))

        # 2) Rejections on mixed-v1 and inventory-v1
        valid_mixed = self._build_wire_payload(
            all_traces=self._option_a_traces(), lower=self.t_ms, upper=self.u_ms,
            mode='mixed', agent_uuid=self.agent.uuid, projected_ids=frozenset({'traceB'}),
        )
        mixed_mutations = [
            ('foreign_space', 422, 3019, lambda p: p['raw'][0]['contextSpans'][0]['resource_attributes'].__setitem__('aivision.space.id', 'other-space')),
            ('mixed_agent', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0]['resource_attributes'].__setitem__('aivision.agent.id', 'other-agent')),
            ('missing_agent', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0]['resource_attributes'].pop('aivision.agent.id')),
            ('in_window_context_span', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('start_time_unix_nano', str(self.t_ms * 1000000))),
            ('overflow_start_timestamp', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('start_time_unix_nano', '1000000000000000000000000000000')),
            ('overflow_end_timestamp', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('end_time_unix_nano', '1000000000000000000000000000000')),
            ('colliding_span_id', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('span_id', 'spanC')),
            ('duplicate_context_span_id', 422, 3035, lambda p: (p['raw'][0]['contextSpans'].append(deepcopy(p['raw'][0]['contextSpans'][0])), p.__setitem__('contextSpanCount', 2))),
            ('wrong_trace_id', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].__setitem__('trace_id', 'wrong')),
            ('missing_trace_id', 422, 3035, lambda p: p['raw'][0]['contextSpans'][0].pop('trace_id')),
            ('missing_context_spans', 422, 3035, lambda p: p['raw'][0].pop('contextSpans')),
            ('mismatched_context_count', 422, 3035, lambda p: p.__setitem__('contextSpanCount', 0)),
            ('top_without_projected_context', 422, 3035, lambda p: (p['projected']['meta'].pop('pricingContext'), p['projected']['meta'].pop('contextSpanCount'))),
            ('projected_without_top_context', 422, 3035, lambda p: (p.pop('pricingContext'), p.pop('contextSpanCount'))),
            ('nonzero_projected_context_count', 422, 3035, lambda p: p['projected']['meta'].__setitem__('contextSpanCount', 1)),
            ('unsupported_top_version', 422, 3035, lambda p: p.__setitem__('pricingContext', 'v2')),
            ('context_spans_without_header_version', 422, 3035, lambda p: (
                p.pop('pricingContext'), p.pop('contextSpanCount'),
                p['projected']['meta'].pop('pricingContext'), p['projected']['meta'].pop('contextSpanCount'),
            )),
        ]
        for label, status, code, mutate in mixed_mutations:
            with self.subTest(contract='mixed', case=label):
                bad = deepcopy(valid_mixed)
                mutate(bad)
                self.get.side_effect = [response(json.dumps(bad).encode())]
                res = self.client.get(
                    self.base + '/inventory',
                    {'from': str(self.t_ms), 'to': str(self.u_ms), 'agent_uuid': self.agent.uuid},
                )
                self.assertEqual(res.status_code, status, (label, res.data))
                self.assertEqual(res.data['code'], code)
                self.assertIsNone(res.data.get('data'))

        # 3) Exact exclusive upper bound start == to*1e6 in contextSpans IS valid; foreign-agent raw trace contextSpans counted & skipped.
        upper_child_and_foreign = [
            ('traceA', [
                self.make_span('traceA', 'spanP', self.t_ms, model='parent-model', cost='0.01'),
                self.make_span('traceA', 'spanAtU', self.u_ms, parent_span_id='spanP', model='child-at-u', cost='0.01'),
            ]),
            ('traceForeign', [
                self.make_span('traceForeign', 'fIn', self.t_ms + 1, model='foreign-model', cost='0.5', agent_uuid='foreign-agent'),
                self.make_span('traceForeign', 'fOut', self.t_ms - 5, model='foreign-parent', cost='0.5', agent_uuid='foreign-agent'),
            ]),
        ]
        for mode in ('metrics', 'mixed'):
            with self.subTest(valid_edge='upper_bound_and_foreign', mode=mode):
                payload = self._build_wire_payload(
                    all_traces=upper_child_and_foreign, lower=self.t_ms, upper=self.u_ms,
                    mode=mode, agent_uuid=self.agent.uuid,
                )
                self.get.side_effect = [response(json.dumps(payload).encode())]
                res = self.client.get(
                    self.base + '/inventory',
                    {'from': str(self.t_ms), 'to': str(self.u_ms), 'agent_uuid': self.agent.uuid},
                )
                self.assertEqual(res.status_code, 200, res.data)
                data = res.data['data']
                self.assertEqual([row['model'] for row in data['models']], ['parent-model'])
                self.assertFalse(data['costCoverage']['additive'])
                self.assertIsNone(data['costCoverage']['knownSubtotal'])

    def test_older_server_omitting_pricing_context_withholds_unverified_raw_and_keeps_projected_additive(self):
        traces = [
            ('traceRaw', [
                self.make_span('traceRaw', 'rawCall', self.t_ms, model='raw-model', cost='0.02'),
            ]),
            ('traceClean', [
                self.make_span('traceClean', 'cleanCall', self.t_ms + 1, model='clean-model', cost='0.01'),
            ]),
            ('traceSharedProj', [
                self.make_span('traceSharedProj', 'sharedProj', self.t_ms + 2, model='shared-model', cost='0.03'),
            ]),
            ('traceSharedRaw', [
                self.make_span('traceSharedRaw', 'sharedRaw', self.t_ms + 3, model='shared-model', cost='0.04'),
            ]),
        ]
        projected_ids = frozenset({'traceClean', 'traceSharedProj'})

        for mode, scope_params in (
            ('metrics', {}),
            ('mixed', {'agent_uuid': self.agent.uuid}),
        ):
            with self.subTest(older_server_mode=mode):
                self.get.reset_mock()
                payload = self._build_wire_payload(
                    all_traces=traces,
                    lower=self.t_ms,
                    upper=self.u_ms,
                    mode=mode,
                    agent_uuid=scope_params.get('agent_uuid', ''),
                    projected_ids=projected_ids,
                    include_context=False,
                )
                self.get.side_effect = [response(json.dumps(payload).encode())]
                res = self.client.get(
                    self.base + '/inventory',
                    {'from': str(self.t_ms), 'to': str(self.u_ms), **scope_params},
                )
                self.assertEqual(res.status_code, 200, res.data)
                # Never perform a second Django lookup outside the snapshot!
                self.get.assert_called_once()
                data = res.data['data']
                by_model = {row['model']: row for row in data['models']}

                # Projected-only model stays verified & additive.
                clean = by_model['clean-model']['costCoverage']
                self.assertEqual((clean['billableCalls'], clean['knownSubtotal'], clean['additive']), (1, '0.01', True))
                self.assertNotIn('ownershipReason', clean)

                # Raw-only model is withheld with explicit ownershipReason.
                raw_cov = by_model['raw-model']['costCoverage']
                self.assertEqual((raw_cov['billableCalls'], raw_cov['knownCostCalls']), (1, 1))
                self.assertFalse(raw_cov['additive'])
                self.assertIsNone(raw_cov['knownSubtotal'])
                self.assertIsNone(raw_cov['referenceSubtotal'])
                self.assertIsNone(raw_cov['listPriceEquivalentSubtotal'])
                self.assertEqual(raw_cov['ownershipReason'], 'window_boundary_ownership_unverified')

                # Shared model (projected + raw) preserves total call counts and withholds subtotal.
                shared_cov = by_model['shared-model']['costCoverage']
                self.assertEqual((shared_cov['billableCalls'], shared_cov['knownCostCalls']), (2, 2))
                self.assertFalse(shared_cov['additive'])
                self.assertIsNone(shared_cov['knownSubtotal'])
                self.assertEqual(shared_cov['ownershipReason'], 'window_boundary_ownership_unverified')

                # Overall coverage preserves total call counts and withholds subtotal with ownershipReason.
                overall = data['costCoverage']
                self.assertEqual((overall['billableCalls'], overall['knownCostCalls']), (4, 4))
                self.assertFalse(overall['additive'])
                self.assertIsNone(overall['knownSubtotal'])
                self.assertEqual(overall['ownershipReason'], 'window_boundary_ownership_unverified')

    def test_older_server_pure_projected_and_non_billable_raw_remain_verified_and_additive(self):
        # 1) Older server pure projected metrics-window (0 raw) & inventory-v1 remain verified & additive.
        clean_only = [
            ('traceClean', [self.make_span('traceClean', 'c1', self.t_ms + 1, model='clean-model', cost='0.01')]),
        ]
        for mode, scope_params in (('metrics', {}), ('inventory', {'agent_uuid': self.agent.uuid})):
            with self.subTest(pure_projected=mode):
                payload = self._build_wire_payload(
                    all_traces=clean_only, lower=self.t_ms, upper=self.u_ms,
                    mode=mode, agent_uuid=scope_params.get('agent_uuid', ''),
                    projected_ids=frozenset({'traceClean'}), include_context=False,
                )
                self.get.side_effect = [response(json.dumps(payload).encode())]
                res = self.client.get(
                    self.base + '/inventory',
                    {'from': str(self.t_ms), 'to': str(self.u_ms), **scope_params},
                )
                self.assertEqual(res.status_code, 200, res.data)
                cov = res.data['data']['costCoverage']
                self.assertEqual((cov['billableCalls'], cov['knownSubtotal'], cov['additive']), (1, '0.01', True))
                self.assertNotIn('ownershipReason', cov)

        # 2) Older server mixed/metrics where raw trace has only a non-billable TOOL span keeps projected additive.
        with_tool_raw = [
            ('traceClean', [self.make_span('traceClean', 'c1', self.t_ms + 1, model='clean-model', cost='0.01')]),
            ('traceToolRaw', [self.make_span('traceToolRaw', 't1', self.t_ms + 2, obs_type='TOOL')]),
        ]
        for mode, scope_params in (('metrics', {}), ('mixed', {'agent_uuid': self.agent.uuid})):
            with self.subTest(non_billable_raw=mode):
                payload = self._build_wire_payload(
                    all_traces=with_tool_raw, lower=self.t_ms, upper=self.u_ms,
                    mode=mode, agent_uuid=scope_params.get('agent_uuid', ''),
                    projected_ids=frozenset({'traceClean'}), include_context=False,
                )
                self.get.side_effect = [response(json.dumps(payload).encode())]
                res = self.client.get(
                    self.base + '/inventory',
                    {'from': str(self.t_ms), 'to': str(self.u_ms), **scope_params},
                )
                self.assertEqual(res.status_code, 200, res.data)
                cov = res.data['data']['costCoverage']
                self.assertEqual((cov['billableCalls'], cov['knownSubtotal'], cov['additive']), (1, '0.01', True))
                self.assertNotIn('ownershipReason', cov)

    def test_confirmed_overlap_never_relabeled_as_unverified_on_older_server_or_fallback(self):
        # (a) Confirmed in-window nested overlap in raw trace on older SigNoz (no pricingContext)
        # keeps additive=False with NO ownershipReason across metrics-window, mixed-v1, and collect_traces.
        in_window_nested = [
            ('traceNested', [
                self.make_span('traceNested', 'p1', self.t_ms, model='nested-model', cost='0.01'),
                self.make_span('traceNested', 'c1', self.t_ms + 1, parent_span_id='p1', model='nested-model', cost='0.01'),
            ]),
        ]
        for mode, scope_params in (('metrics', {}), ('mixed', {'agent_uuid': self.agent.uuid})):
            with self.subTest(case='raw_confirmed_overlap', mode=mode):
                payload = self._build_wire_payload(
                    all_traces=in_window_nested, lower=self.t_ms, upper=self.u_ms,
                    mode=mode, agent_uuid=scope_params.get('agent_uuid', ''),
                    include_context=False,
                )
                self.get.side_effect = [response(json.dumps(payload).encode())]
                res = self.client.get(
                    self.base + '/inventory',
                    {'from': str(self.t_ms), 'to': str(self.u_ms), **scope_params},
                )
                self.assertEqual(res.status_code, 200, res.data)
                data = res.data['data']
                self.assertFalse(data['costCoverage']['additive'])
                self.assertIsNone(data['costCoverage']['knownSubtotal'])
                self.assertNotIn('ownershipReason', data['costCoverage'])
                self.assertFalse(data['models'][0]['costCoverage']['additive'])
                self.assertNotIn('ownershipReason', data['models'][0]['costCoverage'])

        with self.subTest(case='collect_traces_confirmed_overlap'):
            self.get.side_effect = lambda *args, **kwargs: response(b'not found', status=404)
            self.legacy.side_effect = None
            self.legacy.return_value = {
                'data': [{'traceId': 'traceNested', 'spans': in_window_nested[0][1]}],
                'meta': {'complete': True, 'totalItems': 1, 'from': self.t_ms, 'to': self.u_ms},
            }
            res = self.client.get(self.base + '/inventory', {'from': str(self.t_ms), 'to': str(self.u_ms)})
            self.assertEqual(res.status_code, 200, res.data)
            self.assertFalse(res.data['data']['costCoverage']['additive'])
            self.assertNotIn('ownershipReason', res.data['data']['costCoverage'])
            self.assertNotIn('ownershipReason', res.data['data']['models'][0]['costCoverage'])
            self.legacy.side_effect = AssertionError('unexpected collect_traces')

        # (b) Mixed projected confirmed overlap + unverified raw trace:
        # projected overlapping model & shared overlapping model & overall keep additive=False
        # with NO ownershipReason, while raw-only unverified model surfaces ownershipReason.
        mixed_overlap_and_unverified = [
            ('traceProjOverlap', [
                self.make_span('traceProjOverlap', 'pp', self.t_ms, model='proj-overlap', cost='0.01'),
                self.make_span('traceProjOverlap', 'pc', self.t_ms + 1, parent_span_id='pp', model='proj-overlap', cost='0.01'),
            ]),
            ('traceProjSharedOverlap', [
                self.make_span('traceProjSharedOverlap', 'sp', self.t_ms, model='shared-overlap', cost='0.01'),
                self.make_span('traceProjSharedOverlap', 'sc', self.t_ms + 1, parent_span_id='sp', model='shared-overlap', cost='0.01'),
            ]),
            ('traceRawShared', [
                self.make_span('traceRawShared', 'sr', self.t_ms + 2, model='shared-overlap', cost='0.02'),
            ]),
            ('traceRawOnly', [
                self.make_span('traceRawOnly', 'r1', self.t_ms + 3, model='raw-unverified', cost='0.03'),
            ]),
        ]
        projected_ids = frozenset({'traceProjOverlap', 'traceProjSharedOverlap'})
        for mode, scope_params in (('metrics', {}), ('mixed', {'agent_uuid': self.agent.uuid})):
            with self.subTest(case='projected_overlap_plus_unverified_raw', mode=mode):
                payload = self._build_wire_payload(
                    all_traces=mixed_overlap_and_unverified, lower=self.t_ms, upper=self.u_ms,
                    mode=mode, agent_uuid=scope_params.get('agent_uuid', ''),
                    projected_ids=projected_ids, include_context=False,
                )
                self.get.side_effect = [response(json.dumps(payload).encode())]
                res = self.client.get(
                    self.base + '/inventory',
                    {'from': str(self.t_ms), 'to': str(self.u_ms), **scope_params},
                )
                self.assertEqual(res.status_code, 200, res.data)
                data = res.data['data']
                by_model = {row['model']: row['costCoverage'] for row in data['models']}

                self.assertFalse(by_model['proj-overlap']['additive'])
                self.assertNotIn('ownershipReason', by_model['proj-overlap'])

                self.assertFalse(by_model['shared-overlap']['additive'])
                self.assertEqual(by_model['shared-overlap']['billableCalls'], 3)
                self.assertNotIn('ownershipReason', by_model['shared-overlap'])

                self.assertFalse(by_model['raw-unverified']['additive'])
                self.assertEqual(
                    by_model['raw-unverified']['ownershipReason'],
                    'window_boundary_ownership_unverified',
                )

                self.assertFalse(data['costCoverage']['additive'])
                self.assertIsNone(data['costCoverage']['knownSubtotal'])
                self.assertNotIn('ownershipReason', data['costCoverage'])

    def test_pricing_inventory_contracts_reject_unexpected_pricing_context_when_not_requested(self):
        from apps.core.trace_query.signoz.snapshot_window import query_snapshot_window
        from apps.core.trace_query.types import TraceQueryServiceError

        provider = SignozTraceProvider()
        traces = self._option_a_traces()
        inventory_payload = self._build_wire_payload(
            all_traces=traces, lower=self.t_ms + 1, upper=self.u_ms,
            mode='inventory', agent_uuid=self.agent.uuid, projected_ids=frozenset({'traceB'}),
            include_context=True,
        )
        mixed_payload = self._build_wire_payload(
            all_traces=traces, lower=self.t_ms, upper=self.u_ms,
            mode='mixed', agent_uuid=self.agent.uuid, projected_ids=frozenset({'traceB'}),
            include_context=True,
        )
        for name, lower, payload in (
            ('inventory_v1', self.t_ms + 1, inventory_payload),
            ('mixed_v1', self.t_ms, mixed_payload),
        ):
            with self.subTest(contract=name):
                scoped = BaseTraceQuery(
                    self.space, self.users[0],
                    {'from': lower, 'to': self.u_ms, 'agent_uuid': self.agent.uuid, 'agent_product': 'langfuse'},
                )
                self.get.side_effect = [response(json.dumps(payload).encode())]
                with self.assertRaises(TraceQueryServiceError) as exc:
                    query_snapshot_window(
                        provider, scoped, include_metrics=True,
                        pricing_inventory=True, pricing_context=False,
                    )
                self.assertEqual(exc.exception.code, 3035)
                self.assertNotIn('X-AIVision-Pricing-Context', self.get.call_args.kwargs['headers'])

    def test_missing_or_null_context_span_ownership_fields_fail_closed(self):
        traces = self._option_a_traces()
        scopes = (
            ('metrics_space', 'metrics', {}, frozenset({'traceB'})),
            ('metrics_product', 'metrics', {'agent_product': 'langfuse'}, frozenset({'traceB'})),
            ('mixed_agent', 'mixed', {'agent_uuid': self.agent.uuid}, frozenset({'traceB'})),
        )

        # [T-1000ms, T): mutating only raw[0].contextSpans[0].parent_span_id (omit or null)
        # must fail closed with 422 / 3035 instead of making parent appear additive.
        for label, mode, scope_params, projected_ids in scopes:
            valid = self._build_wire_payload(
                all_traces=traces,
                lower=self.t_ms - 1000,
                upper=self.t_ms,
                mode=mode,
                agent_uuid=scope_params.get('agent_uuid', ''),
                projected_ids=projected_ids,
            )
            self.get.side_effect = [response(json.dumps(valid).encode())]
            baseline = self.client.get(
                self.base + '/inventory',
                {'from': str(self.t_ms - 1000), 'to': str(self.t_ms), **scope_params},
            )
            self.assertEqual(baseline.status_code, 200, (label, baseline.data))
            self.assertFalse(baseline.data['data']['costCoverage']['additive'])
            self.assertIsNone(baseline.data['data']['costCoverage']['knownSubtotal'])

            for kind, mutate in (
                ('omit_parent_span_id', lambda p: p['raw'][0]['contextSpans'][0].pop('parent_span_id')),
                ('null_parent_span_id', lambda p: p['raw'][0]['contextSpans'][0].__setitem__('parent_span_id', None)),
            ):
                with self.subTest(window='parent', scope=label, mutation=kind):
                    bad = deepcopy(valid)
                    mutate(bad)
                    self.get.side_effect = [response(json.dumps(bad).encode())]
                    res = self.client.get(
                        self.base + '/inventory',
                        {'from': str(self.t_ms - 1000), 'to': str(self.t_ms), **scope_params},
                    )
                    self.assertEqual(res.status_code, 422, (label, kind, res.data))
                    self.assertEqual(res.data['code'], 3035)
                    self.assertIsNone(res.data.get('data'))

            # Explicit root parent_span_id ("") on contextSpans remains valid (200).
            with self.subTest(window='parent', scope=label, control='explicit_empty_root_parent_span_id'):
                root_ctx = deepcopy(valid)
                root_ctx['raw'][0]['contextSpans'][0]['parent_span_id'] = ''
                self.get.side_effect = [response(json.dumps(root_ctx).encode())]
                res = self.client.get(
                    self.base + '/inventory',
                    {'from': str(self.t_ms - 1000), 'to': str(self.t_ms), **scope_params},
                )
                self.assertEqual(res.status_code, 200, (label, res.data))
                cov = res.data['data']['costCoverage']
                self.assertEqual((cov['billableCalls'], cov['knownSubtotal'], cov['additive']), (1, '0.01', True))

        # [T, U): mutating only raw[0].contextSpans[0].attributes or resource_attributes
        # (omit or null) must fail closed with 422 / 3035 instead of making child appear additive.
        for label, mode, scope_params, projected_ids in scopes:
            valid = self._build_wire_payload(
                all_traces=traces,
                lower=self.t_ms,
                upper=self.u_ms,
                mode=mode,
                agent_uuid=scope_params.get('agent_uuid', ''),
                projected_ids=projected_ids,
            )
            self.get.side_effect = [response(json.dumps(valid).encode())]
            baseline = self.client.get(
                self.base + '/inventory',
                {'from': str(self.t_ms), 'to': str(self.u_ms), **scope_params},
            )
            self.assertEqual(baseline.status_code, 200, (label, baseline.data))
            self.assertEqual(baseline.data['data']['costCoverage']['billableCalls'], 2)
            self.assertFalse(baseline.data['data']['costCoverage']['additive'])
            by_model = {row['model']: row['costCoverage'] for row in baseline.data['data']['models']}
            self.assertEqual(by_model['independent-model']['knownSubtotal'], '0.01')
            self.assertTrue(by_model['independent-model']['additive'])
            self.assertIsNone(by_model['child-model']['knownSubtotal'])
            self.assertFalse(by_model['child-model']['additive'])

            for kind, mutate in (
                ('omit_attributes', lambda p: p['raw'][0]['contextSpans'][0].pop('attributes')),
                ('null_attributes', lambda p: p['raw'][0]['contextSpans'][0].__setitem__('attributes', None)),
                ('omit_resource_attributes', lambda p: p['raw'][0]['contextSpans'][0].pop('resource_attributes')),
                ('null_resource_attributes', lambda p: p['raw'][0]['contextSpans'][0].__setitem__('resource_attributes', None)),
                ('raw_omit_attributes', lambda p: p['raw'][0]['spans'][0].pop('attributes')),
                ('raw_null_attributes', lambda p: p['raw'][0]['spans'][0].__setitem__('attributes', None)),
                ('raw_omit_parent_span_id', lambda p: p['raw'][0]['spans'][0].pop('parent_span_id')),
                ('raw_null_parent_span_id', lambda p: p['raw'][0]['spans'][0].__setitem__('parent_span_id', None)),
            ):
                with self.subTest(window='child', scope=label, mutation=kind):
                    bad = deepcopy(valid)
                    mutate(bad)
                    self.get.side_effect = [response(json.dumps(bad).encode())]
                    res = self.client.get(
                        self.base + '/inventory',
                        {'from': str(self.t_ms), 'to': str(self.u_ms), **scope_params},
                    )
                    self.assertEqual(res.status_code, 422, (label, kind, res.data))
                    self.assertEqual(res.data['code'], 3035)
                    self.assertIsNone(res.data.get('data'))

            # Explicit empty attributes ({}) + explicit root parent_span_id ("") remain valid (200).
            with self.subTest(window='child', scope=label, control='explicit_empty_root_and_attrs'):
                empty_root_attrs = deepcopy(valid)
                self.assertEqual(empty_root_attrs['raw'][0]['contextSpans'][0]['parent_span_id'], '')
                empty_root_attrs['raw'][0]['contextSpans'][0]['attributes'] = {}
                self.get.side_effect = [response(json.dumps(empty_root_attrs).encode())]
                res = self.client.get(
                    self.base + '/inventory',
                    {'from': str(self.t_ms), 'to': str(self.u_ms), **scope_params},
                )
                self.assertEqual(res.status_code, 200, (label, res.data))
                cov = res.data['data']['costCoverage']
                self.assertEqual((cov['billableCalls'], cov['knownSubtotal'], cov['additive']), (2, '0.02', True))
                by_model = {row['model']: row['costCoverage'] for row in res.data['data']['models']}
                self.assertEqual(by_model['independent-model']['knownSubtotal'], '0.01')
                self.assertEqual(by_model['child-model']['knownSubtotal'], '0.01')

    def test_invalid_calendar_date_in_context_spans_and_timestamp_ns_fails_closed(self):
        from apps.core.trace_query.semantics.observations import timestamp_ns

        for invalid_value in (
            '2026-02-31T12:00:00Z',
            '2026-01-01T25:00:00Z',
            '2026-01-01T12:00:00+25:00',
            '0001-01-01T00:00:00+05:00',
        ):
            with self.subTest(timestamp_ns_invalid=invalid_value):
                self.assertIsNone(timestamp_ns(invalid_value))
        self.assertIsInstance(timestamp_ns('2026-02-28T12:00:00Z'), int)

        traces = self._option_a_traces()
        for label, mode, scope_params in (
            ('metrics', 'metrics', {}),
            ('mixed', 'mixed', {'agent_uuid': self.agent.uuid}),
        ):
            valid = self._build_wire_payload(
                all_traces=traces,
                lower=self.t_ms,
                upper=self.u_ms,
                mode=mode,
                agent_uuid=scope_params.get('agent_uuid', ''),
                projected_ids=frozenset({'traceB'}),
            )
            self.get.side_effect = [response(json.dumps(valid).encode())]
            ok = self.client.get(
                self.base + '/inventory',
                {'from': str(self.t_ms), 'to': str(self.u_ms), **scope_params},
            )
            self.assertEqual(ok.status_code, 200, (label, ok.data))

            for field in ('start_time_unix_nano', 'end_time_unix_nano'):
                with self.subTest(contract=label, field=field):
                    bad = deepcopy(valid)
                    bad['raw'][0]['contextSpans'][0][field] = '2026-02-31T12:00:00Z'
                    self.get.side_effect = [response(json.dumps(bad).encode())]
                    res = self.client.get(
                        self.base + '/inventory',
                        {'from': str(self.t_ms), 'to': str(self.u_ms), **scope_params},
                    )
                    self.assertEqual(res.status_code, 422, (label, field, res.data))
                    self.assertEqual(res.data['code'], 3035)
                    self.assertIsNone(res.data.get('data'))
