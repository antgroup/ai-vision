import json
"""Standard default queries, complete snapshots, and managed projection lifecycle."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, TransactionTestCase, override_settings

from apps.core.tests import test_native_read_model as read_model_tests
from apps.core.trace_query.signoz.provider import SignozTraceProvider
from apps.core.trace_query.types import TraceListQuery, TraceQueryServiceError


class StandardQueryControlTests(SimpleTestCase):
    def test_only_explicit_operator_recovery_has_a_longer_http_deadline(self):
        from apps.core.trace_query.signoz.provider import _SigNozClient
        from apps.core.trace_query.signoz.read_model import PATH
        client = _SigNozClient({'endpoint': 'http://query.invalid', 'api_key': 'fixture-key'})
        response = Mock(status_code=200)
        response.json.return_value = {'supported': True}
        response.headers = {}
        response.iter_content.return_value = [json.dumps(response.json.return_value).encode()]
        with patch('apps.core.trace_query.signoz.provider.requests.post', return_value=response) as post:
            client.post(PATH + '/backfill', payload={'space_id': 'space'})
            self.assertEqual(post.call_args.kwargs['timeout'], 30)
            self.assertNotIn('timeout', post.call_args.kwargs['headers'])
            client.post(PATH + '/maintenance/resume', payload={}, headers={'X-Signoz-Ingest-Key': 'fixture-operator'})
            self.assertEqual(post.call_args.kwargs['timeout'], 245)
            self.assertEqual(post.call_args.kwargs['headers']['timeout'], '240')
            self.assertEqual(post.call_args.kwargs['headers']['X-Signoz-Ingest-Key'], 'fixture-operator')

    def test_projection_semantics_header_tracks_context_but_not_prices(self):
        from apps.core.trace_query.signoz.provider import _SigNozClient
        from apps.core.trace_query.signoz.read_model import PATH, SUMMARY_SEMANTICS, projection_context
        client = _SigNozClient({'endpoint': 'http://query.invalid'})
        self.assertNotEqual(projection_context([]), projection_context([{'model': 'changed'}]))
        with (patch.object(client, '_decode', return_value={}),
              patch('apps.core.trace_query.signoz.provider.requests.get') as get,
              patch('apps.core.trace_query.signoz.provider.requests.post') as post):
            client.get(PATH + '/dirty')
            self.assertEqual(get.call_args.kwargs['headers']['X-AIVision-Projection-Semantics'], SUMMARY_SEMANTICS)
            for action in ('publish', 'batch-publish'):
                client.post(PATH + '/' + action, payload={}, headers={'X-AIVision-Require-Dirty': '1'})
                headers = post.call_args.kwargs['headers']
                self.assertEqual(headers['X-AIVision-Projection-Semantics'], SUMMARY_SEMANTICS)
                self.assertEqual(headers['X-AIVision-Require-Dirty'], '1')
            client.post(PATH + '/backfill', payload={})
            self.assertNotIn('X-AIVision-Projection-Semantics', post.call_args.kwargs['headers'])

    def test_only_auto_and_raw_are_valid(self):
        from apps.core.trace_query.signoz.query_control import query_mode
        with override_settings(AIVISION_QUERY_MODE='auto'):
            self.assertEqual(query_mode(), 'auto')
        with override_settings(AIVISION_QUERY_MODE='raw'):
            self.assertEqual(query_mode(), 'raw')
        with override_settings(AIVISION_QUERY_MODE='shadow'), self.assertRaises(TraceQueryServiceError):
            query_mode()


class SnapshotWindowTests(SimpleTestCase):
    setUp = read_model_tests.ReadModelTests.setUp

    def test_sdk_username_is_not_a_business_space_physical_subject(self):
        from apps.core.trace_query.signoz.snapshot_window import query_snapshot_window
        row = deepcopy(self.payload['data'][0])
        row['userId'] = 'sdk-task-user'
        self.client.get.return_value = self.snapshot_payload(rows=[row])
        query = TraceListQuery(self.space, None, {**self.query.query_params, 'username': 'sdk-task-user'})
        window, _ = query_snapshot_window(self.provider, query)
        self.assertNotIn('user', self.client.get.call_args.kwargs['params'])
        self.assertEqual(window.list({'username': 'sdk-task-user'})['meta']['totalItems'], 1)
    def snapshot_payload(self, *, rows=None, raw=None, mode=False):
        rows, raw = rows or [], raw or []
        return {'supported': True, 'contract': 'native-trace-window-v1', 'complete': True,
                'rows': rows, 'raw': raw, 'meta': {
                    'from': self.query.get_param('from'), 'to': self.query.get_param('to'),
                    'space_id': 'space', 'user': '', 'agent_product': 'stored-product',
                    'agent_uuid': 'agent-a', 'projection_context': self.payload['meta']['projection_context'],
                    'raw': mode, 'traceCount': len(rows) + len(raw),
                    'projectedTraceCount': len(rows), 'rawTraceCount': len(raw), 'omittedAgentTraceCount': 0,
                    'spanCount': sum(row['span_count'] for row in rows) + sum(len(item['spans']) for item in raw),
                    'rawSpanCount': sum(len(item['spans']) for item in raw)}}

    def test_hybrid_uses_full_canonical_content_and_no_per_trace_fetch(self):
        from apps.core.trace_query.signoz.snapshot_window import query_snapshot_window
        row = deepcopy(self.payload['data'][0])
        row['attributes.gen_ai.input.messages'] = 'x' * 1500 + 'needle-at-end'
        row['ioPreview']['input'] = 'x' * 1024
        self.client.get.return_value = self.snapshot_payload(rows=[row])
        with patch.object(self.provider, 'get_trace_detail') as detail:
            window, meta = query_snapshot_window(self.provider, self.query)
        self.assertEqual(window.list({'searchType': 'input', 'keyword': 'needle-at-end'})['meta']['totalItems'], 1)
        self.assertEqual(meta['queryMode'], 'hybrid_snapshot')
        detail.assert_not_called()
        self.client.get.assert_called_once()

    def test_incomplete_content_search_recovers_raw_even_with_metadata_projection(self):
        from apps.core.trace_query.native_query import NativeTraceWindow
        from apps.core.trace_query.signoz.snapshot_window import query_snapshot_window
        detail = deepcopy(self.detail)
        detail['spans'][0]['attributes'].update({
            'gen_ai.input.messages': 'question needle-at-end',
            'gen_ai.output.messages': 'answer needle-at-end',
        })
        row = deepcopy(self.payload['data'][0])
        row.update(_contentComplete=False)
        row['attributes.gen_ai.input.messages'] = None
        row['attributes.gen_ai.output.messages'] = None
        for predicate in (
            {'searchType': 'input', 'keyword': 'needle-at-end'},
            {'searchType': 'output', 'keyword': 'needle-at-end'},
            {'input_keyword': 'needle-at-end'},
            {'filters': [{'field': 'attributes.gen_ai.input.messages', 'op': 'LIKE', 'value': '%needle-at-end%'}]},
        ):
            with self.subTest(predicate=predicate):
                self.client.reset_mock()
                self.client.get.side_effect = [self.snapshot_payload(rows=[row]),
                                              self.snapshot_payload(raw=[detail], mode=True)]
                query = TraceListQuery(self.space, None, {**self.query.query_params,
                                       'fields': ['trace_id', 'usage'], **predicate})
                window, meta = query_snapshot_window(self.provider, query)
                self.assertEqual(window.list(query.query_params)['data'],
                                 NativeTraceWindow([detail], project_id='space', prices=[], include_previews=True).list(query.query_params)['data'])
                self.assertEqual(meta['queryMode'], 'raw_snapshot')
                self.assertEqual([call.kwargs['params']['raw'] for call in self.client.get.call_args_list],
                                 ['false', 'true'])

    def test_raw_mode_ignores_clean_projections_and_checks_scope(self):
        from apps.core.trace_query.signoz.snapshot_window import query_snapshot_window
        self.client.get.return_value = self.snapshot_payload(raw=[self.detail], mode=True)
        window, meta = query_snapshot_window(self.provider, self.query, raw=True)
        self.assertEqual(len(window.rows), 1)
        self.assertEqual(meta['queryMode'], 'raw_snapshot')
        self.assertEqual(self.client.get.call_args.kwargs['params']['raw'], 'true')
        bad = deepcopy(self.detail)
        bad['spans'][0]['resource_attributes']['aivision.space.id'] = 'other'
        self.client.get.return_value = self.snapshot_payload(raw=[bad], mode=True)
        with self.assertRaises(TraceQueryServiceError):
            query_snapshot_window(self.provider, self.query, raw=True)

    def test_incomplete_duplicate_and_scope_mismatch_never_become_empty_success(self):
        from apps.core.trace_query.signoz.snapshot_window import query_snapshot_window
        good = self.snapshot_payload(rows=[self.payload['data'][0]])
        for mutation in (lambda p: p.update(complete=False), lambda p: p['meta'].update(space_id='other'),
                         lambda p: p['meta'].update(traceCount=2), lambda p: p['rows'].append(p['rows'][0])):
            candidate = deepcopy(good)
            mutation(candidate)
            self.client.get.return_value = candidate
            with self.assertRaises(TraceQueryServiceError):
                query_snapshot_window(self.provider, self.query)

    def test_snapshot_beyond_old_10k_limit_keeps_all_rows(self):
        from apps.core.trace_query.signoz.snapshot_window import query_snapshot_window
        row = self.payload['data'][0]
        rows = [{**row, 'trace_id': f'{i:032x}'} for i in range(10001)]
        self.client.get.return_value = self.snapshot_payload(rows=rows)
        window, meta = query_snapshot_window(self.provider, self.query)
        self.assertEqual(len(window.rows), 10001)
        self.assertTrue(meta['complete'])

    def test_multiple_agents_count_clean_omissions_and_filter_raw_identities(self):
        from apps.core.trace_query.signoz.snapshot_window import query_snapshot_window
        row = self.payload['data'][0]
        other = deepcopy(self.detail)
        other['traceId'] = other['spans'][0]['trace_id'] = 'other-trace'
        other['spans'][0]['resource_attributes']['aivision.agent.id'] = 'other-agent'
        payload = self.snapshot_payload(rows=[row], raw=[other])
        payload['meta'].update(omittedAgentTraceCount=2, traceCount=4, projectedTraceCount=3, spanCount=4)
        self.client.get.return_value = payload
        window, meta = query_snapshot_window(self.provider, self.query)
        self.assertEqual([item['trace_id'] for item in window.rows], [row['trace_id']])
        self.assertEqual(meta['totalItems'], 1)

    def test_10k_sessions_keep_all_turns_when_one_trace_remains_raw(self):
        from apps.core.trace_query.canonical_sessions import CanonicalSessionWindow
        from apps.core.trace_query.signoz.snapshot_window import query_snapshot_window
        row = self.payload['data'][0]
        rows = [{**row, 'trace_id': f'{i:032x}', 'session_id': f'session-{i//3:05d}'} for i in range(30000)]
        raw = deepcopy(self.detail)
        raw['traceId'] = raw['spans'][0]['trace_id'] = rows.pop()['trace_id']
        raw['spans'][0]['session_id'] = 'session-09999'
        raw['spans'][0]['attributes']['langfuse.session.id'] = 'session-09999'
        self.client.get.return_value = self.snapshot_payload(rows=rows, raw=[raw])
        window, _ = query_snapshot_window(self.provider, self.query)
        result = CanonicalSessionWindow([{**item, '_traceTags': trace['tags']}
                                        for item, trace in zip(window.rows, window.traces)]).list({
            'session_semantics': 'canonical-trace-v1', 'session_id': 'session-09999'})
        self.assertEqual(result['meta']['windowTotalItems'], 10000)
        self.assertEqual(result['data'][0]['trace_count'], 3)

    def test_observation_filters_and_dynamic_sort_require_raw(self):
        from apps.core.trace_query.signoz.snapshot_window import needs_raw_observations
        self.assertTrue(needs_raw_observations({'filters': [{'field': 'attributes.gen_ai.tool.call.name', 'value': 'read'}]}))
        self.assertTrue(needs_raw_observations({'orderBy': 'attributes.custom_priority.desc'}))
        self.assertFalse(needs_raw_observations({'filters': [{'field': 'total_tokens', 'op': '>=', 'value': 5000}]}))

    @override_settings(AIVISION_QUERY_MODE='raw')
    def test_session_fallback_counts_sessions_and_keeps_all_matching_turns(self):
        from apps.core.tests.test_native_sessions import detail, usage
        from apps.core.trace_query.types import SessionListQuery
        rows = [detail('session', 0, attrs={**usage(4, 1, 5), 'langfuse.trace.input': 'needle', 'gen_ai.user.id': 'alice'}),
                detail('session', 1, attrs={**usage(6, 2, 8), 'gen_ai.user.id': 'bob'})]
        for item in rows:
            item['spans'][0]['resource_attributes']['aivision.space.id'] = 'space'
        self.client.get.return_value = self.snapshot_payload(raw=rows, mode=True)
        query = SessionListQuery(self.space, None, {**self.query.query_params, 'session_semantics': 'canonical-trace-v1',
            'username': 'alice', 'keyword': 'needle', 'searchType': 'input'})
        for field in ('fields',):
            query.query_params.pop(field, None)
        with patch.object(self.provider, 'collect_traces') as scan:
            result = self.provider.list_sessions(query)
        scan.assert_not_called()
        self.assertEqual(result['meta']['totalItems'], 1)
        self.assertEqual(result['data'][0]['trace_count'], 2)
        self.assertEqual(result['data'][0]['total_tokens'], 13)
        self.assertEqual(result['data'][0]['matched_trace_ids'], ['trace-0'])


class BatchProjectorTests(SimpleTestCase):
    setUp = read_model_tests.ReadModelTests.setUp
    snapshot = read_model_tests.ReadModelTests.snapshot

    def test_pending_page_uses_its_own_ordering_and_preserves_revision_conflicts(self):
        from apps.core.trace_query.signoz.read_model_projection import project_batch
        snapshot = self.snapshot()
        snapshot['trace_id'] = snapshot['spans'][0]['trace_id'] = '02'
        client = Mock()
        client.get.side_effect = [
            {'supported': True, 'pending_only': True, 'data': [{'trace_id': '02'}]},
            {'supported': True, 'contract': 'native-trace-source-batch-v1', 'data': [snapshot]}]
        client.post.return_value = {'supported': True, 'contract': 'native-trace-publish-batch-v1', 'data': [
            {'trace_id': '02', 'supported': False, 'reason': 'source_revision_changed'}]}
        result = project_batch(client, space_id='space', prices=[], limit=1,
                               after_trace_id='ff', pending_after_trace_id='01')
        params = client.get.call_args_list[0].kwargs['params']
        self.assertEqual((params['after_trace_id'], params['pending_after_trace_id']), ('ff', '01'))
        self.assertTrue(result['pendingOnly'])
        self.assertEqual((result['afterTraceId'], result['conflicts'], result['published']), ('02', 1, 0))

    def test_ignored_pending_cursor_keeps_ordinary_validation(self):
        from apps.core.trace_query.signoz.read_model_projection import project_batch
        client = Mock()
        client.get.return_value = {'supported': True, 'data': []}
        result = project_batch(client, space_id='space', prices=[], pending_after_trace_id='')
        self.assertFalse(result['pendingOnly'])
        for fields in ({}, {'pending_only': 'true'}, {'pending_only': True}):
            client.get.return_value = {'supported': True, 'data': [{'trace_id': '01'}], **fields}
            with self.assertRaises(TraceQueryServiceError):
                project_batch(client, space_id='space', prices=[], after_trace_id='ff',
                              pending_after_trace_id='01')
        client.post.assert_not_called()

    @override_settings(AIVISION_TRACE_QUERY_CONCURRENCY=2)
    def test_two_pending_projectors_race_without_duplicate_statistics(self):
        from concurrent.futures import ThreadPoolExecutor
        import hashlib
        from threading import Barrier, Lock
        from apps.core.trace_query.signoz.read_model_projection import project_batch

        # Give both publishers the same snapshot before either can commit.
        # The lock models the server's source transaction, tested separately.
        dirty = {'01', '02', '03', '04'}
        committed = {}
        lock, barrier = Lock(), Barrier(2, timeout=5)

        def get(path, *, params):
            if path.endswith('/dirty'):
                with lock:
                    ids = sorted(dirty)[:params['limit']]
                return {'supported': True, 'pending_only': True, 'data': [{'trace_id': t} for t in ids]}
            snapshots = []
            for identifier in json.loads(params['trace_ids']):
                snapshot = self.snapshot()
                snapshot['trace_id'] = snapshot['spans'][0]['trace_id'] = identifier
                snapshots.append(snapshot)
            barrier.wait()
            return {'supported': True, 'contract': 'native-trace-source-batch-v1', 'data': snapshots}

        def post(path, *, payload, headers):
            self.assertEqual(headers['X-AIVision-Require-Dirty'], '1')
            receipts = []
            with lock:
                for item in payload['projections']:
                    trace = item['trace_id']
                    if trace in dirty:
                        dirty.remove(trace)
                        committed[trace] = item
                        result = dict(supported=True, published=True, source_revision=item['source_revision'])
                    else:
                        result = dict(supported=False, reason='source_already_projected')
                    receipts.append(dict(trace_id=trace, **result))
            return {'supported': True, 'contract': 'native-trace-publish-batch-v1', 'data': receipts}

        clients = [SimpleNamespace(get=get, post=post) for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as workers:
            for arrival in ('05', '06', '07'):
                dirty.add(arrival)
                runs = [workers.submit(project_batch, client, space_id='space', prices=[], limit=2,
                                       pending_after_trace_id='') for client in clients]
                results = [run.result(timeout=10) for run in runs]
                self.assertEqual(sum(r['published'] for r in results), 2)
                self.assertEqual(sum(r['conflicts'] for r in results), 2)
                self.assertEqual(sum(r['alreadyProjected'] for r in results), 2)
        self.assertEqual(dirty, {'07'})
        self.assertEqual(len(committed), 6)
        for item in committed.values():
            self.assertEqual((item['source_revision'], item['node_count']), (3, 1))
            facts = dict(item['row']['_statistics'])
            facts.pop('_pricingInventoryV1', None)
            receipt = facts.pop('receipt')
            encoded = json.dumps(facts, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
            self.assertEqual(receipt, hashlib.sha256(encoded).hexdigest())

    def test_pending_condition_survives_single_fallback_and_does_not_leak_to_repairs(self):
        from apps.core.trace_query.signoz.read_model_projection import _publish_chunk
        client = Mock()
        client.post.side_effect = [TraceQueryServiceError('missing', 3019),
                                   {'supported': False, 'reason': 'source_already_projected'},
                                   {'supported': True, 'published': True}]
        list(_publish_chunk(client, [{'trace_id': 'a'}], pending_only=True))
        list(_publish_chunk(client, [{'trace_id': 'a'}]))
        calls = client.post.call_args_list
        self.assertEqual([c.kwargs.get('headers') for c in calls],
                         [{'X-AIVision-Require-Dirty': '1'}, {'X-AIVision-Require-Dirty': '1'}, None])

    def test_batching_reduces_two_sources_to_three_calls_and_keeps_conflicts(self):
        from apps.core.trace_query.signoz.read_model_projection import project_batch
        first, second = self.snapshot(), self.snapshot()
        for identifier, value in (('01', first), ('02', second)):
            value['trace_id'] = value['spans'][0]['trace_id'] = identifier
        client = Mock()
        client.get.side_effect = [
            {'supported': True, 'data': [{'trace_id': '01'}, {'trace_id': '02'}]},
            {'supported': True, 'contract': 'native-trace-source-batch-v1', 'data': [first, second]}]
        client.post.return_value = {'supported': True, 'contract': 'native-trace-publish-batch-v1', 'data': [
            {'trace_id': '01', 'supported': True, 'published': True, 'source_revision': 3},
            {'trace_id': '02', 'supported': False, 'reason': 'source_revision_changed'}]}
        result = project_batch(client, space_id='space', prices=[], limit=100)
        self.assertEqual((result['published'], result['conflicts']), (1, 1))
        self.assertEqual(client.get.call_count + client.post.call_count, 3)

    def test_older_backend_missing_batch_capabilities_falls_back_once(self):
        from apps.core.trace_query.signoz.read_model_projection import project_batch
        snapshot = self.snapshot()
        client = Mock()
        client.get.side_effect = [
            {'supported': True, 'data': [{'trace_id': snapshot['trace_id']}]},
            TraceQueryServiceError('missing', 3019), snapshot]
        client.post.side_effect = [TraceQueryServiceError('missing', 3019),
                                  {'supported': True, 'published': True, 'source_revision': 3}]
        result = project_batch(client, space_id='space', prices=[], limit=100)
        self.assertEqual(result['published'], 1)
        self.assertIs(client._projection_batch_sources, False)
        self.assertIs(client._projection_batch_publish, False)

    def test_wrong_receipt_order_and_database_errors_do_not_clear_dirty(self):
        from apps.core.trace_query.signoz.read_model_projection import project_batch
        client = Mock()
        client.get.side_effect = [
            {'supported': True, 'data': [{'trace_id': self.detail['traceId']}]},
            {'supported': True, 'contract': 'native-trace-source-batch-v1', 'data': [self.snapshot()]}]
        client.post.return_value = {'supported': True, 'contract': 'native-trace-publish-batch-v1', 'data': [
            {'trace_id': 'wrong', 'supported': True, 'published': True, 'source_revision': 3}]}
        with self.assertRaises(TraceQueryServiceError):
            project_batch(client, space_id='space', prices=[], limit=100)


class ManagedProjectorTests(SimpleTestCase):
    def target(self, key, client=None):
        from apps.core.trace_query.signoz.managed_projection import ProjectionTarget
        if client is None:
            client = Mock()
            client.get.return_value = {'supported': False, 'reason': 'preparation_unavailable'}
        return ProjectionTarget(key=key, space_id=key, client=client)

    @override_settings(AIVISION_PROJECTION_PUBLISH_LIMIT=2)
    def test_publication_cap_preserves_smaller_route_limits_and_list_capacity(self):
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector

        with (patch('apps.core.trace_query.signoz.managed_projection.discover_targets',
                    return_value=[self.target('space')]),
              patch('apps.core.trace_query.signoz.managed_projection.project_batch',
                    return_value={'afterTraceId': ''}) as project,
              patch('apps.core.trace_query.signoz.list_preparation.process_prepared_list_batch',
                    return_value={'claimed': 0}) as prepare):
            for limit in (1, 20):
                ManagedProjector(limit=limit).iteration()
        self.assertEqual([call.kwargs['limit'] for call in project.call_args_list], [1, 2])
        self.assertEqual([call.kwargs['limit'] for call in prepare.call_args_list], [1, 20])

    def test_discovery_timeout_discards_connection_before_next_iteration(self):
        from mysql.connector.errors import ReadTimeoutError
        from apps.core.tests.helpers import wrapped_mysql_timeout

        for failure in (ReadTimeoutError("private details"), wrapped_mysql_timeout()):
            with self.subTest(error=type(failure)):
                self._assert_discovery_retry(failure)

    def _assert_discovery_retry(self, failure):
        from apps.core.management.commands import maintain_trace_read_model as command

        stopped = Mock()
        stopped.is_set.side_effect = [False, False, True]
        with (patch.object(command, 'threading') as threads,
              patch.object(command, 'connection') as db,
              patch.object(command, 'ManagedProjector') as projector):
            threads.Event.return_value = stopped
            worker = projector.return_value
            worker.iteration.side_effect = [failure, []]
            stderr = Mock()
            command.Command(stderr=stderr).handle(limit=1, interval=2, resume_maintenance=False, once=False)
            db.close.assert_called_once()
            self.assertEqual(worker.iteration.call_count, 2)
            worker.wait_for_next_iteration.assert_called_with(stopped, 2)
            self.assertIn(f'Projection discovery will retry: {type(failure).__name__}', str(stderr.write.call_args))
            self.assertNotIn(str(failure), str(stderr.write.call_args))

    def test_continuous_worker_fills_idle_interval_fairly_within_route_limit(self):
        from threading import Event
        from apps.core.management.commands import maintain_trace_read_model as command

        targets = [self.target(name) for name in ('first', 'second', 'short')]
        requests = []
        stopped = Event()
        stopped.wait = Mock(side_effect=lambda seconds: stopped.set())

        def prepare(client, *, space_id, limit, **kwargs):
            requests.append((space_id, limit))
            count = 1 if space_id == 'short' else limit
            return {'claimed': count, 'published': count, 'failed': 0, 'conflicts': 0}

        with (patch.object(command, 'threading') as threads,
              patch('apps.core.trace_query.signoz.managed_projection.monotonic', lambda: len(requests) / 8),
              patch('apps.core.trace_query.signoz.managed_projection.discover_targets', side_effect=[targets, targets]),
              patch('apps.core.trace_query.signoz.managed_projection.project_batch',
                    return_value={'afterTraceId': ''}) as project,
              patch('apps.core.trace_query.signoz.list_preparation.process_prepared_list_batch', prepare)):
            threads.Event.return_value = stopped
            options = {'limit': 58, 'interval': 2, 'resume_maintenance': False}
            command.Command(stdout=Mock()).handle(**options, once=True)
            first_round = [('first', 25), ('second', 25), ('short', 25)]
            self.assertEqual(requests, first_round)
            stopped.wait.assert_not_called()
            requests.clear()
            command.Command(stdout=Mock()).handle(**options, once=False)
        self.assertEqual(requests, first_round + [('first', 25), ('second', 25), ('first', 8), ('second', 8)])
        self.assertEqual(project.call_count, 6)
        stopped.wait.assert_called_once_with(1.5)

    def test_idle_work_stops_at_deadline_and_resumes_fairly_after_rediscovery(self):
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector

        worker = ManagedProjector()
        targets = [self.target(name) for name in ('first', 'second')]
        stopped = Mock()
        stopped.is_set.return_value = False
        requests = []
        now = 0

        def prepare(client, *, space_id, limit, **kwargs):
            nonlocal now
            requests.append(space_id)
            now += 2
            return {'claimed': limit, 'published': limit, 'failed': 0, 'conflicts': 0}

        with (patch('apps.core.trace_query.signoz.managed_projection.discover_targets', return_value=targets),
              patch('apps.core.trace_query.signoz.managed_projection.project_batch', return_value={'afterTraceId': ''}),
              patch('apps.core.trace_query.signoz.list_preparation.process_prepared_list_batch', prepare),
              patch('apps.core.trace_query.signoz.managed_projection.monotonic', lambda: now)):
            for _ in range(2):
                worker.iteration()
                worker.wait_for_next_iteration(stopped, 2)
            self.assertEqual(requests, ['first', 'second', 'first', 'first', 'second', 'second'])
            worker.iteration()
            stopped.is_set.return_value = True
            worker.wait_for_next_iteration(stopped, 2)
        self.assertEqual(len(requests), 8)
        stopped.wait.assert_not_called()

    def test_idle_work_does_not_spin_on_failed_short_or_conflicting_batches(self):
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector, ProjectionDeferred

        worker = ManagedProjector()
        targets = [self.target(str(i)) for i in range(5)]
        stopped = Mock()
        stopped.is_set.return_value = False
        outcomes = [
            {'claimed': 0, 'published': 0, 'failed': 0, 'conflicts': 0},
            {'claimed': 25, 'published': 24, 'failed': 0, 'conflicts': 1},
            {'claimed': 25, 'published': 24, 'failed': 1, 'conflicts': 0},
            ProjectionDeferred('unavailable'),
            {'claimed': 25, 'published': 25, 'failed': 0, 'conflicts': 0},
            TraceQueryServiceError('busy', 3037),
        ]
        with (patch('apps.core.trace_query.signoz.managed_projection.discover_targets', return_value=targets),
              patch('apps.core.trace_query.signoz.managed_projection.project_batch', return_value={'afterTraceId': ''}),
              patch('apps.core.trace_query.signoz.list_preparation.process_prepared_list_batch',
                    side_effect=outcomes) as prepare):
            self.assertEqual(len(worker.iteration()), 5)
            worker.wait_for_next_iteration(stopped, 2)
        self.assertEqual([call.kwargs['space_id'] for call in prepare.call_args_list], ['0', '1', '2', '3', '4', '4'])
        stopped.wait.assert_called_once()

    def test_unsuccessful_refresh_discards_previous_route_credentials(self):
        from django.db import DatabaseError
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector

        worker = ManagedProjector()
        stopped = Mock()
        stopped.is_set.return_value = False
        full = {'claimed': 25, 'published': 25, 'failed': 0, 'conflicts': 0}
        with (patch('apps.core.trace_query.signoz.managed_projection.discover_targets',
                    side_effect=[[self.target('old')], DatabaseError(), [self.target('new')]]),
              patch('apps.core.trace_query.signoz.managed_projection.project_batch',
                    side_effect=[{'afterTraceId': ''}, DatabaseError()]),
              patch('apps.core.trace_query.signoz.list_preparation.process_prepared_list_batch',
                    return_value=full) as prepare):
            worker.iteration()
            for _ in range(2):
                with self.assertRaises(DatabaseError):
                    worker.iteration()
                worker.wait_for_next_iteration(stopped, 2)
        self.assertEqual([call.kwargs['space_id'] for call in prepare.call_args_list], ['old', 'new'])
        self.assertEqual(stopped.wait.call_count, 2)

    @override_settings(AIVISION_PROJECTION_PUBLISH_LIMIT=1)
    def test_pending_sweep_reserves_repair_and_survives_errors_and_route_changes(self):
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector
        worker = ManagedProjector()
        first, new = self.target('first'), self.target('new')
        with (patch('apps.core.trace_query.signoz.managed_projection.discover_targets',
                    side_effect=[[first]] * 5 + [[new], [first]]),
              patch('apps.core.trace_query.signoz.managed_projection.project_batch', side_effect=[
                  {'afterTraceId': '01', 'pendingOnly': True},
                  TraceQueryServiceError('timeout', 3035),
                  {'afterTraceId': '02', 'pendingOnly': True},
                  {'afterTraceId': 'af'},
                  {'afterTraceId': '03', 'pendingOnly': True},
                  {'afterTraceId': '04'}, {'afterTraceId': '05'}]) as project):
            results = [worker.iteration()[0] for _ in range(7)]
        self.assertEqual(results[1]['state'], 'retry')
        calls = [call.kwargs for call in project.call_args_list]
        self.assertEqual([(c['after_trace_id'], c['pending_after_trace_id']) for c in calls],
                         [('', ''), ('', '01'), ('', '01'), ('', None), ('af', '02'), ('', ''), ('', '')])
        self.assertTrue(all(c['limit'] == 1 for c in calls))

    def test_only_a_full_peer_race_separates_pending_cursors_and_keeps_repair_progress(self):
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector
        target = self.target('space')
        winner, peer = ManagedProjector(limit=2), ManagedProjector(limit=2)
        peer.worker_id = '8' * 32
        first = dict(pendingOnly=True, pendingHasMore=True, seen=2, afterTraceId='02')
        with (patch('apps.core.trace_query.signoz.managed_projection.discover_targets', return_value=[target]),
              patch('apps.core.trace_query.signoz.managed_projection.project_batch', side_effect=[
                  dict(first, alreadyProjected=0), dict(first, alreadyProjected=2),
                  dict(first, alreadyProjected=1), dict(afterTraceId='bb'),
                  dict(afterTraceId='cc')]) as project):
            winner.iteration()
            peer.iteration()
            winner.iteration()
            peer.iteration()
            peer.iteration()
        calls = [call.kwargs for call in project.call_args_list]
        self.assertEqual([c['pending_after_trace_id'] for c in calls], ['', '', '02', peer.worker_id, ''])
        self.assertEqual([c['after_trace_id'] for c in calls], ['', '', '', '', 'bb'])

    def test_new_routes_and_context_changes_are_discovered_each_iteration(self):
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector
        first, second = self.target('first'), self.target('new-space')
        worker = ManagedProjector()
        with patch('apps.core.trace_query.signoz.managed_projection.discover_targets', side_effect=[[first], [first, second]]), \
             patch('apps.core.trace_query.signoz.managed_projection.project_batch', return_value={'afterTraceId': 'abc'}) as batch:
            worker.iteration()
            worker.iteration()
        self.assertEqual(batch.call_count, 3)
        self.assertEqual(batch.call_args_list[1].kwargs['after_trace_id'], 'abc')
        self.assertEqual(batch.call_args_list[2].kwargs['after_trace_id'], '')
        self.assertTrue(all(call.kwargs['backfill'] for call in batch.call_args_list))

    def test_one_unavailable_source_does_not_block_other_spaces_and_retries(self):
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector
        worker = ManagedProjector()
        first, second = self.target('first'), self.target('second')
        with patch('apps.core.trace_query.signoz.managed_projection.discover_targets', return_value=[first, second]), \
             patch('apps.core.trace_query.signoz.managed_projection.project_batch', side_effect=[
                 TraceQueryServiceError('unavailable', 3035), {'afterTraceId': ''},
                 {'afterTraceId': ''}, {'afterTraceId': ''}]) as batch:
            result = worker.iteration()
            self.assertEqual([item['state'] for item in result], ['retry', 'ready'])
            worker.iteration()
        self.assertEqual(batch.call_count, 4)
        self.assertEqual(batch.call_args_list[2].kwargs['after_trace_id'], '')

    @override_settings(AIVISION_QUERY_MODE='raw')
    def test_raw_reader_emergency_does_not_stop_maintenance(self):
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector
        with patch('apps.core.trace_query.signoz.managed_projection.discover_targets', return_value=[self.target('space')]), \
             patch('apps.core.trace_query.signoz.managed_projection.project_batch', return_value={'afterTraceId': ''}) as batch:
            ManagedProjector().iteration()
        batch.assert_called_once()

    def test_explicit_resume_needs_operator_secret_and_ordinary_iteration_never_resumes(self):
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector
        worker = ManagedProjector()
        with self.assertRaises(TraceQueryServiceError):
            worker.resume_maintenance('')
        target = self.target('space')
        target.client.post.return_value = {'supported': True, 'resumed': True}
        with patch('apps.core.trace_query.signoz.managed_projection.discover_targets', return_value=[target]):
            self.assertEqual(worker.resume_maintenance('fixture-operator-key'), 1)
        self.assertEqual(target.client.post.call_args.kwargs['headers'], {'X-Signoz-Ingest-Key': 'fixture-operator-key'})


class ProjectionDiscoveryTests(TransactionTestCase):
    # The worker refreshes database connections between iterations. TestCase's
    # enclosing transaction makes Django close the still-needed connection.
    def setUp(self):
        preparation = patch('apps.core.trace_query.signoz.list_preparation.process_prepared_list_batch',
                            return_value={'claimed': 0, 'published': 0, 'failed': 0, 'conflicts': 0})
        preparation.start()
        self.addCleanup(preparation.stop)
        from apps.core.models import AgentTypeConfig, DataSource, Space
        from apps.core.tests.helpers import create_local_user, create_test_agent
        self.user = create_local_user('projection-discovery@example.test')
        self.space = Space.objects.create(name='projection', type=2, creator=self.user)
        self.agent_type = AgentTypeConfig.objects.create(agent_name='projection', agent_product='public-product', status=1)
        self.agent = create_test_agent(space=self.space, agent_type=self.agent_type, agent_product='public-product', status=1)
        self.datasource = DataSource.objects.create(agent_type=self.agent_type, datasource_type='traces',
            source_system='signoz', enabled=1, config={'endpoint': 'http://private-query', 'api_key': 'fixture-key',
                                                     'agent_product_filter': 'stored-product'})

    def test_agents_in_one_space_share_a_price_snapshot_only_until_rediscovery(self):
        from apps.core.models import Space
        from apps.core.tests.helpers import create_test_agent
        from apps.core.trace_query.signoz.managed_projection import discover_targets

        other = Space.objects.create(name='other', type=2, creator=self.user)
        for space in (self.space, other):
            create_test_agent(space=space, agent_type=self.agent_type, agent_product='public-product', status=1)
        versions = iter(range(1, 7))
        with patch('apps.core.trace_query.signoz.managed_projection.get_space_model_prices',
                   side_effect=lambda space: [{'version': next(versions)}]):
            first = discover_targets()
            second = discover_targets()
        self.assertEqual([target.prices for target in first], [[{'version': 1}], [{'version': 2}]])
        self.assertEqual([target.prices for target in second], [[{'version': 3}], [{'version': 4}]])

    def test_caption_context_upgrade_restarts_managed_cursor_for_the_same_route(self):
        import hashlib
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector, discover_targets
        old_context = hashlib.sha256(
            b'{"prices":[],"semantics":"native-trace-summary-pricing-v9-publisher-price-supplements"}'
        ).hexdigest()
        with patch('apps.core.trace_query.signoz.managed_projection.projection_context', return_value=old_context):
            old_key = discover_targets()[0].key
        current = discover_targets()[0]
        self.assertNotEqual(current.key, old_key)
        worker = ManagedProjector(limit=7)
        worker.cursors[old_key] = 'old-context-cursor'
        with patch('apps.core.trace_query.signoz.managed_projection.project_batch', return_value={'afterTraceId': 'new-cursor'}) as batch:
            worker.iteration()
        self.assertEqual(batch.call_args.kwargs['after_trace_id'], '')
        self.assertEqual(batch.call_args.kwargs['limit'], 7)
        self.assertNotIn(old_key, worker.cursors)
        self.assertEqual(worker.cursors[current.key], 'new-cursor')

    def test_v10_media_context_restarts_managed_cursor_for_the_same_route(self):
        import hashlib
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector, discover_targets
        old_context = hashlib.sha256(
            b'{"prices":[],"semantics":"native-trace-summary-pricing-v10-multimodal-preview-captions"}'
        ).hexdigest()
        with patch('apps.core.trace_query.signoz.managed_projection.projection_context', return_value=old_context):
            old_key = discover_targets()[0].key
        current = discover_targets()[0]
        self.assertNotEqual(current.key, old_key)
        worker = ManagedProjector(limit=7)
        worker.cursors[old_key] = 'old-context-cursor'
        with patch('apps.core.trace_query.signoz.managed_projection.project_batch', return_value={'afterTraceId': 'new-cursor'}) as batch:
            worker.iteration()
        self.assertEqual(batch.call_args.kwargs['after_trace_id'], '')
        self.assertNotIn(old_key, worker.cursors)
        self.assertEqual(worker.cursors[current.key], 'new-cursor')

    def test_enabled_routes_auto_discover_without_space_flags_and_refresh_credentials(self):
        from apps.core.trace_query.signoz.managed_projection import discover_targets
        target = discover_targets()[0]
        self.assertEqual(target.space_id, str(self.space.uuid))
        self.datasource.config['api_key'] = 'rotated-fixture-key'
        self.datasource.save(update_fields=['config'])
        self.assertNotEqual(discover_targets()[0].key, target.key)
        self.datasource.enabled = 0
        self.datasource.save(update_fields=['enabled'])
        self.assertEqual(discover_targets(), [])

    def test_optional_agent_queries_use_discovered_route_and_no_agent_cannot_enqueue(self):
        from apps.core.trace_query.signoz.managed_projection import discover_targets
        from apps.core.trace_query.types import BaseTraceQuery
        provider = SignozTraceProvider()
        client, config = provider._context(BaseTraceQuery(self.space, None, {}))
        target = discover_targets()[0]
        self.assertEqual((client.endpoint, client.api_key), (target.client.endpoint, target.client.api_key))
        self.assertNotIn('agent_product_filter', config)
        self.agent.delete()
        self.assertEqual(discover_targets(), [])
        for params in ({}, {'agent_product': 'public-product'}):
            with self.subTest(params=params), patch('apps.core.trace_query.signoz.provider._SigNozClient.post') as post:
                with self.assertRaises(TraceQueryServiceError) as error:
                    provider.query_traces(TraceListQuery(self.space, None,
                        {'from': 0, 'to': 1, 'fields': ['trace_id'], **params}))
                self.assertEqual(error.exception.code, 3011)
                post.assert_not_called()

    def test_explicit_has_more_false_resets_only_pending_cursor_preserving_repair_state(self):
        from apps.core.trace_query.signoz.managed_projection import ManagedProjector
        from apps.core.trace_query.signoz.read_model_projection import project_batch

        client = Mock()
        client.get.return_value = {
            'supported': True,
            'pending_only': True,
            'has_more': False,
            'data': [{'trace_id': 'f0' + '0' * 30}],
        }
        with (patch('apps.core.trace_query.signoz.read_model_projection._bounded_snapshot_chunks',
                    return_value=(item for item in [(['f0' + '0' * 30], [{'trace_id': 'f0' + '0' * 30, 'source_revision': 1, 'spans': []}])])),
              patch('apps.core.trace_query.signoz.read_model_projection.build_projection',
                    return_value={'trace_id': 'f0' + '0' * 30, 'source_revision': 1, 'row': {}}),
              patch('apps.core.trace_query.signoz.read_model_projection._publish_chunk',
                    return_value=[{'supported': True, 'published': True, 'source_revision': 1, 'trace_id': 'f0' + '0' * 30}])):
            res = project_batch(client, space_id='space-1', prices=[], limit=1, pending_after_trace_id='')
        self.assertTrue(res['pendingOnly'])
        self.assertFalse(res['pendingHasMore'])
        self.assertEqual(res['afterTraceId'], '')

        # In ManagedProjector, resetting only the pending cursor preserves ordinary cursor and attempt counter
        from apps.core.trace_query.signoz.managed_projection import ProjectionTarget
        target = ProjectionTarget(key='space-1', space_id='space-1', client=Mock())
        worker = ManagedProjector(limit=1)
        worker.cursors[target.key] = '01' + '0' * 30
        seen_pending_cursors = []

        def fake_project_batch(_client, *, pending_after_trace_id=None, **kwargs):
            seen_pending_cursors.append(pending_after_trace_id)
            if len(seen_pending_cursors) == 1:
                return {'pendingOnly': True, 'pendingHasMore': False, 'afterTraceId': '',
                        'alreadyProjected': 0, 'seen': 1, 'published': 1}
            return {'pendingOnly': True, 'pendingHasMore': False, 'afterTraceId': '',
                    'alreadyProjected': 0, 'seen': 1, 'published': 1}

        with (patch('apps.core.trace_query.signoz.managed_projection.discover_targets', return_value=[target]),
              patch('apps.core.trace_query.signoz.managed_projection.project_batch', side_effect=fake_project_batch),
              patch.object(worker, '_prepare_batch', return_value=0)):
            worker.iteration()
            self.assertEqual(worker._pending_pages[target.key], ('', 1))
            self.assertEqual(worker.cursors[target.key], '01' + '0' * 30)
            worker.iteration()
            self.assertEqual(seen_pending_cursors, ['', ''])
            self.assertEqual(worker._pending_pages[target.key], ('', 2))
            self.assertEqual(worker.cursors[target.key], '01' + '0' * 30)
