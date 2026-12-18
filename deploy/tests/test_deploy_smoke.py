"""Offline harness checks; these do not substitute for real candidate deployment."""

import contextlib
import base64
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.parse
from unittest.mock import patch

import seekdb_deploy_smoke as deploy


def pinned_images():
    return {key: f'example/{key}@sha256:{number:064x}'
            for number, key in enumerate(deploy.IMAGE_VARS, 1)}


def ingest_token(claims=None):
    payload = {
        'v': 2,
        'sp': 'space',
        'org': 'org-1',
        'u': 'user-1',
        'kid': 'key-1',
        'aid': 'primary-agent',
        'ap': 'langfuse',
        'iat': 1,
        'exp': 2,
    }
    payload.update(claims or {})
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b'=').decode()
    return encoded + '.signature'


def smoke_values(backend):
    database, _ = deploy.database_config(backend, 'test')
    return {**database, 'NAMESPACE': 'test', 'OB_BACKEND': backend,
            **{key: 'secret-' + key for key in deploy.SECRET_VARS},
            'SIGNOZ_USER_ROOT_PASSWORD': 'private-password', 'DOCKER_NETWORK': 'test-net',
            **{key: 'test-' + name for key, name in zip(deploy.CONTAINER_VARS, deploy.COMPONENTS)},
            **{deploy.IMAGE_VARS[key]: value for key, value in pinned_images().items()}}


def trace_canary(*, legacy_source=False, verify_identity=False):
    smoke = types.SimpleNamespace(
        values={
            'FE_PORT': '18000',
            'GATEWAY_HTTP_PORT': '4318',
            'SIGNOZ_USER_ROOT_PASSWORD': 'private-password',
        },
        private=[],
    )
    canary = deploy.TraceCanary(
        smoke,
        'fixture',
        legacy_source=legacy_source,
        verify_identity=verify_identity,
        organization_id='org-1' if verify_identity else None,
    )
    canary.space_id, canary.agent_uuid = 'space', 'agent'
    if verify_identity:
        canary.observer_agent_uuid = 'observer'
        canary.expected_identity = {
            'space_id': 'space',
            'agent_id': 'agent',
            'agent_product': 'langfuse',
            'user_id': 'user-1',
            'key_id': 'key-1',
            'org_id': 'org-1',
        }
    return canary


class DeploymentSmokeTests(unittest.TestCase):
    def test_source_fixture_reads_its_authenticated_signoz_contract(self):
        smoke = types.SimpleNamespace(values={'FE_PORT': '18000'}, private=[])
        canary = deploy.TraceCanary(smoke, 'fixture', legacy_source=True)
        canary.space_id, canary.agent_uuid = 'space', 'agent'
        canary.expected_spans = {canary.span_id}
        payload = {'code': 0, 'data': {'traceId': canary.trace_id, 'spans': [
            {'span_id': canary.span_id, 'name': 'fixture'}]}}
        with patch.object(canary, 'request', return_value=(200, payload)) as request:
            result = canary.read()
        self.assertEqual(result['verified_spans'], 1)
        self.assertEqual(result['readback'], 'SigNoz v1 (legacy source fixture)')
        self.assertEqual(request.call_args.args[0],
                         f'/api/v1/spaces/space/signoz/trace/{canary.trace_id}/detail?agent_product=langfuse&agent_uuid=agent')
        self.assertNotIn('headers', request.call_args.kwargs)
        with patch.object(canary, 'request', return_value=(200, {
                'code': 0, 'data': {'traceId': 'another-trace', 'spans': payload['data']['spans']}})):
            with self.assertRaisesRegex(AssertionError, 'unexpected canary identity'):
                canary.read()

    def test_candidate_authentication_failure_never_uses_legacy_readback(self):
        smoke = types.SimpleNamespace(values={'FE_PORT': '18000'}, private=[])
        canary = deploy.TraceCanary(smoke, 'fixture')
        canary.basic = 'synthetic-credentials'
        with patch.object(canary, 'request', return_value=(401, {})) as request:
            with self.assertRaisesRegex(RuntimeError, 'HTTP 401'):
                canary.read()
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.args[0], '/api/public/traces/' + canary.trace_id)

    def test_candidate_ingest_creates_observer_credentials_before_isolation_checks(self):
        canary = trace_canary(verify_identity=True)
        responses = iter([
            {},
            {'user': {'user_uuid': 'user-1'}, 'personal_space': {'space_id': 'space'}},
            {},
            {'key': 'sk-aiv-primary'},
            {'agent_uuid': 'primary-agent'},
            {'agent_uuid': 'primary-agent', 'agent_product': 'langfuse',
             'token': ingest_token(), 'key_id': 'key-1', 'space_id': 'space'},
            {},
            {'agent_uuid': 'observer-agent'},
            {'key': 'sk-aiv-observer'},
        ])
        calls = []

        def management(path, body=None, headers=None):
            calls.append((path, body, headers))
            return next(responses)

        with patch.object(canary, 'management', side_effect=management), \
             patch.object(canary, 'write_trace') as write_trace, \
             patch.object(canary, 'reject_invalid_tokens') as reject:
            canary.ingest(span_count=3)
        self.assertEqual([call[0] for call in calls], [
            '/api/v1/auth/csrf',
            '/api/v1/auth/register',
            '/api/v1/auth/csrf',
            '/api/v1/spaces/space/space-keys',
            '/api/v1/spaces/space/agents/create',
            '/openapi/v1/ingest-tokens',
            '/api/v1/auth/csrf',
            '/api/v1/spaces/space/agents/create',
            '/api/v1/spaces/space/space-keys',
        ])
        self.assertEqual(calls[7][1], {'agent_product': 'langfuse', 'name': 'fixture-observer'})
        self.assertEqual(calls[8][1], {'name': 'fixture-observer'})
        self.assertEqual(canary.agent_uuid, 'primary-agent')
        self.assertEqual(canary.observer_agent_uuid, 'observer-agent')
        self.assertEqual(
            canary.observer_basic,
            base64.b64encode(b'observer-agent:sk-aiv-observer').decode(),
        )
        self.assertIn('sk-aiv-observer', canary.smoke.private)
        write_trace.assert_called_once_with(3)
        reject.assert_called_once_with()
        self.assertEqual(canary.expected_identity, {
            'space_id': 'space',
            'agent_id': 'primary-agent',
            'agent_product': 'langfuse',
            'user_id': 'user-1',
            'key_id': 'key-1',
            'org_id': 'org-1',
        })

    def test_candidate_ingest_skips_collector_only_checks_by_default(self):
        canary = trace_canary()
        responses = iter([
            {},
            {'personal_space': {'space_id': 'space'}},
            {},
            {'key': 'sk-aiv-primary'},
            {'agent_uuid': 'primary-agent'},
            {'agent_uuid': 'primary-agent', 'agent_product': 'langfuse',
             'token': 'payload.signature'},
        ])
        calls = []

        def management(path, body=None, headers=None):
            calls.append((path, body, headers))
            return next(responses)

        with patch.object(canary, 'management', side_effect=management), \
             patch.object(canary, 'write_trace') as write_trace, \
             patch.object(canary, 'reject_invalid_tokens') as reject:
            canary.ingest()
        self.assertEqual([call[0] for call in calls], [
            '/api/v1/auth/csrf',
            '/api/v1/auth/register',
            '/api/v1/auth/csrf',
            '/api/v1/spaces/space/space-keys',
            '/api/v1/spaces/space/agents/create',
            '/openapi/v1/ingest-tokens',
        ])
        self.assertIsNone(canary.observer_agent_uuid)
        self.assertIsNone(canary.observer_basic)
        write_trace.assert_called_once_with(1)
        reject.assert_not_called()

    def test_default_candidate_writes_do_not_send_forged_identity(self):
        canary = trace_canary()
        canary.ingest_token = 'payload.signature'
        flags = []
        original = canary.trace_payload

        def capture(*args, **kwargs):
            flags.append(kwargs.get('forged'))
            return original(*args, **kwargs)

        with patch.object(canary, 'trace_payload', side_effect=capture), \
             patch.object(canary, 'send_trace', return_value=(200, {})), \
             patch.object(
                 canary,
                 'send_backend_trace',
                 return_value=(200, b'', 'application/x-protobuf'),
             ):
            canary.write_trace()
            canary.write_backend_trace()
        self.assertEqual(flags, [False, False])

    def test_backend_compatibility_trace_runs_between_gateway_write_and_token_rejection(self):
        canary = trace_canary(verify_identity=True)
        canary.require_backend_otlp = True
        responses = iter([
            {},
            {'user': {'user_uuid': 'user-1'}, 'personal_space': {'space_id': 'space'}},
            {},
            {'key': 'sk-aiv-primary'},
            {'agent_uuid': 'primary-agent'},
            {'agent_uuid': 'primary-agent', 'agent_product': 'langfuse',
             'token': ingest_token(), 'key_id': 'key-1', 'space_id': 'space'},
            {},
            {'agent_uuid': 'observer-agent'},
            {'key': 'sk-aiv-observer'},
        ])
        events = []

        with patch.object(canary, 'management', side_effect=lambda *a, **k: next(responses)), \
             patch.object(canary, 'write_trace', side_effect=lambda *a: events.append('gateway')), \
             patch.object(canary, 'write_backend_trace', side_effect=lambda: events.append('backend')), \
             patch.object(canary, 'reject_invalid_tokens', side_effect=lambda: events.append('reject')):
            canary.ingest()
        self.assertEqual(events, ['gateway', 'backend', 'reject'])

    def test_ingest_token_claims_must_match_authenticated_identity(self):
        canary = trace_canary(verify_identity=True)
        canary.space_id, canary.agent_uuid, canary.user_uuid = 'space', 'primary-agent', 'user-1'
        minted = {
            'token': ingest_token(),
            'space_id': 'space',
            'agent_uuid': 'primary-agent',
            'agent_product': 'langfuse',
            'key_id': 'key-1',
        }
        self.assertEqual(canary.authenticated_identity(minted), {
            'space_id': 'space',
            'agent_id': 'primary-agent',
            'agent_product': 'langfuse',
            'user_id': 'user-1',
            'key_id': 'key-1',
            'org_id': 'org-1',
        })
        for claim, value, message in (
            ('sp', 'other-space', 'space_id'),
            ('aid', 'other-agent', 'agent_id'),
            ('ap', 'codex', 'agent_product'),
            ('u', 'other-user', 'user_id'),
            ('kid', 'space-key:other', 'key_id'),
            ('org', 'other-org', 'org_id'),
        ):
            with self.subTest(claim=claim), self.assertRaisesRegex(AssertionError, message):
                canary.authenticated_identity(dict(minted, token=ingest_token({claim: value})))
        with self.assertRaisesRegex(AssertionError, 'missing authenticated identity claims'):
            canary.authenticated_identity(dict(minted, token=ingest_token({'org': ''})))
        with self.assertRaisesRegex(AssertionError, 'no signature'):
            canary.authenticated_identity(dict(minted, token='unsigned'))
        with self.assertRaisesRegex(AssertionError, 'token response does not match'):
            canary.authenticated_identity(dict(minted, space_id='other-space'))
        with self.assertRaisesRegex(AssertionError, 'key_id claim'):
            canary.authenticated_identity(dict(minted, key_id='space-key:other'))
        with self.assertRaisesRegex(AssertionError, 'missing the key id'):
            canary.authenticated_identity(dict(minted, key_id=''))
        with self.assertRaisesRegex(ValueError, 'organization id'):
            deploy.TraceCanary(
                types.SimpleNamespace(values={'FE_PORT': '18000'}, private=[]),
                'fixture',
                verify_identity=True,
            )

    def test_forged_payload_exercises_every_client_identity_key(self):
        canary = trace_canary(verify_identity=True)
        payload, expected_spans = canary.trace_payload(
            'a' * 32, 'b' * 16, span_count=2, forged=True)
        resource = payload['resourceSpans'][0]['resource']['attributes']
        span = payload['resourceSpans'][0]['scopeSpans'][0]['spans'][0]['attributes']
        resource_values = {item['key']: item['value']['stringValue'] for item in resource}
        span_values = {item['key']: item['value']['stringValue'] for item in span}
        identity_keys = {
            'space_id', 'space.id', 'aivision.space.id', 'ai.vision.space.id',
            'ant.space.id', 'user_id', 'user.id', 'aivision.user.id', 'agent_id',
            'agent.id', 'aivision.agent.id', 'agent_product', 'agent.product',
            'aivision.agent.product', 'aivision.ingest.key_id', 'aivision.org.id',
            'aivision.internal.evidence_publisher', 'aivision.internal.source_refs',
        }
        self.assertTrue(identity_keys <= resource_values.keys())
        self.assertTrue(identity_keys <= span_values.keys())
        self.assertEqual(resource_values['service.name'], 'fixture')
        self.assertEqual(resource_values['space.id'], canary.forged_space_id)
        self.assertEqual(resource_values['aivision.agent.id'], 'observer')
        self.assertEqual(span_values['agent.id'], 'observer')
        self.assertEqual(len(expected_spans), 2)
        self.assertIn('b' * 16, expected_spans)

    def test_otlp_protobuf_encoder_matches_export_trace_service_wire_layout(self):
        canary = trace_canary(verify_identity=True)
        payload, _ = canary.trace_payload('a' * 32, 'b' * 16, span_count=2, forged=True)
        encoded = deploy._otlp_trace_request(payload)
        outer = deploy._proto_fields(encoded)
        self.assertEqual([field for field, _, _ in outer], [1])
        resource_spans = deploy._proto_fields(outer[0][2])

        def key_values(fields, field_number):
            result = {}
            for field, wire, value in fields:
                if field != field_number or wire != 2:
                    continue
                parts = {
                    inner_field: inner_value
                    for inner_field, inner_wire, inner_value in deploy._proto_fields(value)
                    if inner_wire == 2
                }
                any_value = {
                    inner_field: inner_value
                    for inner_field, inner_wire, inner_value in deploy._proto_fields(parts[2])
                    if inner_wire == 2
                }
                result[parts[1].decode('utf-8')] = any_value[1].decode('utf-8')
            return result

        resource = deploy._proto_fields(
            next(value for field, wire, value in resource_spans if field == 1 and wire == 2)
        )
        self.assertEqual(
            key_values(resource, 1)['space.id'], canary.forged_space_id
        )
        scope_spans = deploy._proto_fields(
            next(value for field, wire, value in resource_spans if field == 2 and wire == 2)
        )
        spans = [
            deploy._proto_fields(value)
            for field, wire, value in scope_spans
            if field == 2 and wire == 2
        ]
        self.assertEqual(len(spans), 2)
        root = {field: value for field, wire, value in spans[0] if wire in (0, 1, 2)}
        self.assertEqual(root[1], bytes.fromhex('a' * 32))
        self.assertEqual(root[2], bytes.fromhex('b' * 16))
        self.assertEqual(root[5], b'fixture')
        self.assertEqual(root[6], 2)
        raw_payload = payload['resourceSpans'][0]['scopeSpans'][0]['spans'][0]
        self.assertEqual(
            int.from_bytes(root[7], 'little'),
            int(raw_payload['startTimeUnixNano']),
        )
        self.assertEqual(
            int.from_bytes(root[8], 'little'),
            int(raw_payload['endTimeUnixNano']),
        )
        status = deploy._proto_fields(root[15])
        self.assertIn((3, 0, 1), status)
        self.assertEqual(
            key_values(spans[0], 9)['aivision.agent.id'], 'observer'
        )
        child = {field: value for field, wire, value in spans[1] if wire in (0, 1, 2)}
        self.assertEqual(child[4], bytes.fromhex('b' * 16))

    def test_otlp_partial_failure_parses_protobuf_and_json_responses(self):
        partial = deploy._proto_uint(1, 2) + deploy._proto_bytes(2, b'overflow')
        response = deploy._proto_bytes(1, partial)
        self.assertEqual(
            deploy._otlp_partial_failure(response, 'application/x-protobuf'),
            (2, True),
        )
        self.assertEqual(
            deploy._otlp_partial_failure(
                b'{"partialSuccess":{"rejectedSpans":3,"errorMessage":"bad"}}',
                'application/json',
            ),
            (3, True),
        )
        self.assertEqual(
            deploy._otlp_partial_failure(b'', 'application/x-protobuf'),
            (0, False),
        )

    def test_backend_trace_uses_basic_protobuf_transport_and_fails_closed(self):
        canary = trace_canary()
        canary.basic = 'primary-basic'
        with patch.object(
            canary,
            'raw_request',
            return_value=(200, b'', 'application/x-protobuf'),
        ) as raw:
            self.assertEqual(
                canary.send_backend_trace(b'wire'),
                (200, b'', 'application/x-protobuf'),
            )
        raw.assert_called_once_with(
            '/api/public/otel/v1/traces',
            body=b'wire',
            headers={
                'Authorization': 'Basic primary-basic',
                'Content-Type': 'application/x-protobuf',
            },
        )
        sent = []
        with patch.object(
            canary,
            'send_backend_trace',
            side_effect=lambda payload: sent.append(payload)
            or (200, b'', 'application/x-protobuf'),
        ):
            canary.write_backend_trace()
        self.assertEqual(len(canary.backend_trace_id), 32)
        self.assertEqual(len(canary.backend_span_id), 16)
        self.assertNotEqual(canary.backend_trace_id, canary.trace_id)
        self.assertEqual(
            canary.backend_expected_spans, {canary.backend_span_id}
        )
        self.assertEqual(len(sent), 1)
        for response, pattern in (
            ((401, b'', ''), 'HTTP 401'),
            (
                (
                    200,
                    deploy._proto_bytes(1, deploy._proto_uint(1, 1)),
                    'application/x-protobuf',
                ),
                'rejected=1',
            ),
        ):
            with self.subTest(response=response), patch.object(
                canary, 'send_backend_trace', return_value=response
            ), self.assertRaisesRegex(AssertionError, pattern):
                canary.write_backend_trace()

    def test_backend_protobuf_request_does_not_force_unsupported_accept(self):
        canary = trace_canary()
        canary.basic = 'primary-basic'
        requests = []

        class Response:
            status = 200

            def __init__(self):
                self.headers = types.SimpleNamespace(
                    get_content_type=lambda: 'application/x-protobuf'
                )

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self):
                return b''

        def open_request(request, timeout=30):
            self.assertEqual(timeout, 30)
            requests.append(request)
            return Response()

        with patch.object(canary.client, 'open', side_effect=open_request):
            self.assertEqual(
                canary.send_backend_trace(b'wire'),
                (200, b'', 'application/x-protobuf'),
            )
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertIsNone(request.get_header('Accept'))
        self.assertEqual(request.get_header('Content-type'), 'application/x-protobuf')
        self.assertEqual(request.get_header('Authorization'), 'Basic primary-basic')

    def test_invalid_tokens_must_return_401_before_absence_is_checked(self):
        canary = trace_canary()
        canary.ingest_token = 'payload.signature'
        sent = []

        def send(payload, token):
            sent.append(token)
            return 401, {}

        with patch.object(canary, 'send_trace', side_effect=send):
            canary.reject_invalid_tokens()
        self.assertEqual(sent[0], 'invalid-ingest-token')
        self.assertNotEqual(sent[1], canary.ingest_token)
        self.assertTrue(sent[1].startswith('payload.'))
        self.assertEqual(canary.invalid_token_statuses, [401, 401])
        self.assertEqual(len(canary.invalid_trace_ids), 2)
        self.assertEqual(len(set(canary.invalid_trace_ids)), 2)

        rejected = trace_canary()
        rejected.ingest_token = 'payload.signature'
        with patch.object(rejected, 'send_trace', side_effect=[(200, {}), (401, {})]):
            with self.assertRaisesRegex(AssertionError, 'wrong ingest token returned HTTP 200'):
                rejected.reject_invalid_tokens()

    def test_isolation_checks_observer_and_invalid_token_visibility(self):
        canary = trace_canary(verify_identity=True)
        canary.basic = 'primary-basic'
        canary.observer_basic = 'observer-basic'
        canary.invalid_trace_ids = ['a' * 32, 'b' * 32]
        canary.invalid_token_statuses = [401, 401]
        calls = []

        def absent(trace_id, *, basic, label):
            calls.append((trace_id, basic, label))

        with patch.object(canary, 'assert_trace_absent', side_effect=absent):
            result = canary.verify_isolation()
        self.assertEqual(calls, [
            (canary.trace_id, 'observer-basic', 'trace owned by another Agent'),
            ('a' * 32, 'primary-basic', 'trace submitted with an invalid token'),
            ('b' * 32, 'primary-basic', 'trace submitted with an invalid token'),
        ])
        self.assertEqual(result, {
            'observer_trace_http_status': 404,
            'invalid_token_http_statuses': [401, 401],
            'invalid_trace_http_statuses': [404, 404],
        })
        self.assertNotIn('identity_override_verified', result)
        canary.observer_basic = None
        with self.assertRaisesRegex(RuntimeError, 'observer credentials'):
            canary.verify_isolation()

    def test_isolation_checks_require_explicit_identity_verification(self):
        canary = trace_canary()
        with patch.object(canary, 'assert_trace_absent') as absent:
            self.assertEqual(canary.verify_isolation(), {})
        absent.assert_not_called()

    def test_isolation_hides_backend_compatibility_trace_from_observer(self):
        canary = trace_canary(verify_identity=True)
        canary.basic = 'primary-basic'
        canary.observer_basic = 'observer-basic'
        canary.backend_trace_id = 'c' * 32
        calls = []
        with patch.object(
            canary,
            'assert_trace_absent',
            side_effect=lambda trace_id, **kwargs: calls.append((trace_id, kwargs)),
        ):
            result = canary.verify_isolation()
        self.assertEqual(calls, [
            (canary.trace_id, {'basic': 'observer-basic',
                               'label': 'trace owned by another Agent'}),
            (canary.backend_trace_id, {
                'basic': 'observer-basic',
                'label': 'backend compatibility trace owned by another Agent',
            }),
        ])
        self.assertEqual(result['observer_backend_trace_http_status'], 404)

    def test_trace_absence_requires_an_authenticated_404(self):
        canary = trace_canary()
        with patch.object(canary, 'request', return_value=(200, {'id': canary.trace_id})) as request:
            with self.assertRaisesRegex(AssertionError, 'another Agent is visible'):
                canary.assert_trace_absent(
                    canary.trace_id, basic='observer', label='another Agent')
        self.assertEqual(request.call_args.args[0], '/api/public/traces/' + canary.trace_id)
        self.assertEqual(request.call_args.kwargs['headers'], {'Authorization': 'Basic observer'})
        with patch.object(canary, 'request', return_value=(404, {})):
            self.assertIsNone(canary.assert_trace_absent(
                'a' * 32, basic='observer', label='another Agent'))

    def test_candidate_read_merges_identity_checks_when_requested(self):
        canary = trace_canary(verify_identity=True)
        canary.basic = 'primary-basic'
        canary.expected_spans = {canary.span_id}
        trace = {'id': canary.trace_id, 'name': canary.name, 'observations': []}
        with patch.object(canary, 'request', return_value=(200, trace)), \
             patch.object(canary, 'verify_isolation',
                          return_value={'observer_trace_http_status': 404}) as isolation, \
             patch.object(canary, 'verify_stored_identity',
                          return_value={'identity_override_verified': True}) as identity:
            result = canary.read()
        isolation.assert_called_once_with()
        identity.assert_called_once_with()
        self.assertEqual(result['verified_spans'], 1)
        self.assertEqual(result['observer_trace_http_status'], 404)
        self.assertTrue(result['identity_verification']['identity_override_verified'])

    def test_default_candidate_read_skips_collector_only_checks(self):
        canary = trace_canary()
        canary.basic = 'primary-basic'
        canary.expected_spans = {canary.span_id}
        trace = {'id': canary.trace_id, 'name': canary.name, 'observations': []}
        with patch.object(canary, 'request', return_value=(200, trace)), \
             patch.object(canary, 'verify_isolation') as isolation, \
             patch.object(canary, 'verify_stored_identity') as identity:
            result = canary.read()
        isolation.assert_not_called()
        identity.assert_not_called()
        self.assertEqual(result['verified_spans'], 1)
        self.assertNotIn('observer_trace_http_status', result)
        self.assertNotIn('identity_verification', result)

    def test_trace_readback_retries_retryable_incomplete_responses(self):
        canary = trace_canary()
        canary.basic = 'primary-basic'
        canary.expected_spans = {canary.span_id}
        trace = {'id': canary.trace_id, 'name': canary.name, 'observations': []}
        with patch.object(
            canary,
            'request',
            side_effect=[(400, {'code': 3035}), (200, trace)],
        ) as request, patch.object(deploy.time, 'sleep') as sleep:
            result = canary.read()
        self.assertEqual(result['http_status'], 200)
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_stored_trace_detail_retries_transient_errors_and_empty_spans(self):
        canary = trace_canary()
        spans = [{'span_id': 'a' * 16}]
        responses = [
            (404, {}),
            (400, {'code': 3035}),
            (429, {'code': 3037}),
            (200, {'code': 0, 'data': {'spans': []}}),
            (200, {'code': 0, 'data': {'spans': spans}}),
        ]
        with patch.object(canary, 'request', side_effect=responses) as request, \
             patch.object(deploy.time, 'sleep') as sleep:
            self.assertEqual(canary.stored_trace_spans('b' * 32), spans)
        self.assertEqual(request.call_count, 5)
        self.assertEqual(sleep.call_count, 4)

        with patch.object(canary, 'request', return_value=(403, {})), \
             patch.object(deploy.time, 'sleep') as sleep, \
             self.assertRaisesRegex(RuntimeError, 'HTTP 403'):
            canary.stored_trace_spans('b' * 32)
        sleep.assert_not_called()

        with patch.object(canary, 'request', return_value=(400, {'code': 3027})), \
             patch.object(deploy.time, 'sleep') as sleep, \
             self.assertRaisesRegex(RuntimeError, 'HTTP 400'):
            canary.stored_trace_spans('b' * 32)
        sleep.assert_not_called()

        with patch.object(
            canary, 'request',
            return_value=(200, {'code': 0, 'data': {'spans': []}}),
        ), patch.object(deploy.time, 'monotonic', side_effect=[0, 31]), \
             patch.object(deploy.time, 'sleep'):
            with self.assertRaisesRegex(AssertionError, 'returned no spans'):
                canary.stored_trace_spans('b' * 32)

    def test_candidate_read_verifies_backend_compatibility_trace(self):
        canary = trace_canary()
        canary.basic = 'primary-basic'
        canary.expected_spans = {canary.span_id}
        canary.backend_trace_id = 'c' * 32
        canary.backend_span_id = 'd' * 16
        canary.backend_expected_spans = {canary.backend_span_id}

        def request(path, **kwargs):
            trace_id = path.rsplit('/', 1)[-1]
            return 200, {'id': trace_id, 'name': canary.name, 'observations': []}

        with patch.object(canary, 'request', side_effect=request) as request_mock:
            result = canary.read()
        self.assertEqual(result['trace_id'], canary.trace_id)
        self.assertEqual(result['backend_otlp']['trace_id'], 'c' * 32)
        self.assertEqual(
            result['backend_otlp']['ingest'],
            'backend compatibility OTLP protobuf',
        )
        self.assertEqual(request_mock.call_count, 2)

    def test_stored_identity_verification_rejects_forged_attributes(self):
        canary = trace_canary(verify_identity=True)
        canary.basic = 'primary-basic'
        canary.backend_trace_id = 'c' * 32
        canary.backend_span_id = 'd' * 16

        def detail(trace_id, span_id, *, resource=None, attributes=None):
            resource_attributes = {
                'aivision.space.id': 'space',
                'aivision.agent.id': 'agent',
                'aivision.agent.product': 'langfuse',
                'aivision.user.id': 'user-1',
                'aivision.ingest.key_id': 'key-1',
                'aivision.org.id': 'org-1',
            }
            resource_attributes.update(resource or {})
            span_attributes = {'gen_ai.span.kind': 'CHAT'}
            span_attributes.update(attributes or {})
            return {
                'code': 0,
                'data': {
                    'spans': [{
                        'span_id': span_id,
                        'resource_attributes': resource_attributes,
                        'attributes': span_attributes,
                    }]
                },
            }

        def request(path, **kwargs):
            if canary.trace_id in path:
                return 200, detail(canary.trace_id, canary.span_id)
            return 200, detail('c' * 32, 'd' * 16)

        with patch.object(canary, 'request', side_effect=request) as request_mock:
            result = canary.verify_stored_identity()
        self.assertTrue(result['identity_override_verified'])
        self.assertEqual(set(result['traces']), {'gateway', 'backend_compatibility'})
        self.assertEqual(result['traces']['gateway']['scope'], 'matched')
        self.assertEqual(result['traces']['backend_compatibility']['scope'], 'matched')
        self.assertIn(
            'agent_product=' + urllib.parse.quote('langfuse'),
            request_mock.call_args_list[0].args[0],
        )

        failure_cases = (
            ('authenticated Agent', {'resource': {'aivision.agent.id': 'observer'}}),
            ('authenticated Agent', {'resource': {'aivision.agent.product': 'codex'}}),
            ('authenticated observation subject',
             {'resource': {'aivision.user.id': 'another-user'}}),
            ('authenticated Space key',
             {'resource': {'aivision.ingest.key_id': 'space-key:other'}}),
            ('authenticated organization',
             {'resource': {'aivision.org.id': 'another-org'}}),
            ('authenticated observation subject',
             {'resource': {'aivision.user.id': None}}),
            ('forged resource attribute space.id', {'resource': {'space.id': 'forged'}}),
            ('forged span attribute aivision.agent.id',
             {'attributes': {'aivision.agent.id': 'observer'}}),
        )
        for target in ('gateway', 'backend_compatibility'):
            for message, overrides in failure_cases:
                def failing_request(path, **kwargs):
                    trace_id = canary.trace_id if canary.trace_id in path else 'c' * 32
                    is_gateway = trace_id == canary.trace_id
                    span_id = canary.span_id if is_gateway else canary.backend_span_id
                    applied = overrides if is_gateway == (target == 'gateway') else {}
                    return 200, detail(trace_id, span_id, **applied)

                with self.subTest(target=target, message=message), patch.object(
                    canary,
                    'request',
                    side_effect=failing_request,
                ), self.assertRaisesRegex(AssertionError, message):
                    canary.verify_stored_identity()

    def test_legacy_source_cannot_enable_candidate_only_checks(self):
        smoke = types.SimpleNamespace(values={'FE_PORT': '18000'}, private=[])
        for option in ({'require_backend_otlp': True}, {'verify_identity': True}):
            with self.subTest(option=option), self.assertRaisesRegex(
                ValueError, 'legacy source smoke'
            ):
                deploy.TraceCanary(smoke, 'fixture', legacy_source=True, **option)

    def test_optional_installed_release_record_is_passed_to_both_database_profiles(self):
        manifest = {'product_version': '0.1.0', 'channel': 'stable', 'source_sha': 'a' * 40,
                    'build_id': '123.1', 'component_builds': {'aivision-be': {}, 'aivision-fe': {}}}
        encoded = base64.b64encode(json.dumps(manifest).encode()).decode()
        for backend in ('seekdb', 'oceanbase'):
            with self.subTest(backend=backend), patch.dict(deploy.os.environ, {
                'AIVISION_RELEASE_MANIFEST_BASE64': encoded
            }):
                values = dict(deploy.database_config(backend, 'fixture')[0], **deploy.release_metadata_vars())
                self.assertEqual(values['AIVISION_RELEASE_MANIFEST_BASE64'], encoded)
        with patch.dict(deploy.os.environ, {'AIVISION_RELEASE_MANIFEST_BASE64': ''}):
            self.assertEqual(deploy.release_metadata_vars(), {})
        for invalid in ('bad-base64', 'bnVsbA==', 'x' * 90000):
            with self.subTest(invalid=invalid[:20]), patch.dict(deploy.os.environ, {
                'AIVISION_RELEASE_MANIFEST_BASE64': invalid
            }), self.assertRaises(ValueError):
                deploy.release_metadata_vars()

    def test_version_canary_compares_installed_release_and_own_backend_build(self):
        builds = {name: {'component': name, 'source_sha': character * 40}
                  for name, character in (('aivision-be', 'a'), ('aivision-fe', 'b'))}
        manifest = {'product_version': '0.1.0', 'channel': 'stable', 'source_sha': 'c' * 40,
                    'build_id': '123.1', 'component_builds': builds}
        encoded = base64.b64encode(json.dumps(manifest).encode()).decode()
        expected = {key: manifest[key] for key in ('product_version', 'channel', 'source_sha', 'build_id')}
        expected['components'] = builds
        smoke = types.SimpleNamespace(values={'FE_PORT': '18000', 'AIVISION_RELEASE_MANIFEST_BASE64': encoded})
        canary = deploy.TraceCanary(smoke, 'version-fixture')
        payload = {'backend': builds['aivision-be'], 'expected': expected}
        with patch.object(canary, 'management', return_value=payload):
            self.assertEqual(canary.version()['product_version'], '0.1.0')
        for invalid in ({**payload, 'expected': None},
                        {**payload, 'backend': builds['aivision-fe']},
                        {**payload, 'expected': {**expected, 'product_version': '0.0.1'}}):
            with self.subTest(invalid=invalid), patch.object(canary, 'management', return_value=invalid):
                with self.assertRaises(AssertionError):
                    canary.version()

    def test_backend_accounts_and_persistent_resources_are_distinct(self):
        cases = [('seekdb', 'root', ['aivforge-seekdb-data-test'], deploy.SEEKDB_IMAGE),
                 ('oceanbase', 'root@aivision', ['aivforge-ob-data-test', 'aivforge-ob-config-test'],
                  deploy.OCEANBASE_IMAGE)]
        with patch.dict(deploy.os.environ, {}, clear=True):
            for backend, user, volumes, image in cases:
                with self.subTest(backend=backend):
                    config, actual_volumes = deploy.database_config(backend, 'test')
                    self.assertEqual(config['OB_USER'], user)
                    self.assertEqual(config['OB_IMAGE'], image)
                    self.assertEqual(actual_volumes, volumes)
                    if backend == 'oceanbase':
                        self.assertEqual(config['OB_TENANT'], 'aivision')
        with patch.dict(deploy.os.environ, {'SEEKDB_IMAGE': 'seekdb:test', 'OCEANBASE_IMAGE': 'ce:test'}):
            self.assertEqual(deploy.database_config('seekdb', 'test')[0]['OB_IMAGE'], 'seekdb:test')
            self.assertEqual(deploy.database_config('oceanbase', 'test')[0]['OB_IMAGE'], 'ce:test')
        with self.assertRaises(ValueError):
            deploy.database_config('unexpected', 'test')

    def test_release_mode_rejects_missing_or_mutable_images(self):
        images = pinned_images()
        self.assertEqual(deploy.image_overrides(json.dumps(images), deploy.SEEKDB_IMAGE,
                                               require_pinned=True), images)
        for invalid, database in [({}, deploy.SEEKDB_IMAGE),
                                  ({**images, 'backend': 'example/backend:dev'}, deploy.SEEKDB_IMAGE),
                                  (images, 'oceanbase/oceanbase-ce:latest'),
                                  ({**images, 'extra': deploy.SEEKDB_IMAGE}, deploy.SEEKDB_IMAGE),
                                  ({**images, 'backend': ''}, deploy.SEEKDB_IMAGE),
                                  ([], deploy.SEEKDB_IMAGE)]:
            with self.subTest(images=invalid, database=database), self.assertRaises(ValueError):
                deploy.image_overrides(json.dumps(invalid), database, require_pinned=True)
        self.assertEqual(deploy.image_overrides('{"frontend":"local/frontend:dev"}', deploy.SEEKDB_IMAGE),
                         {'frontend': 'local/frontend:dev'})

    def test_release_mode_requires_an_existing_executable_cli_before_docker(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / 'aiv'
            binary.write_text('not executable')
            command = [sys.executable, deploy.__file__, '--out', str(Path(folder) / 'evidence'),
                       '--require-pinned-images']
            for extra in [[], ['--aiv', str(binary)]]:
                with self.subTest(extra=extra):
                    result = subprocess.run(command + extra, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn('executable release candidate', result.stderr)
                    self.assertFalse((Path(folder) / 'evidence').exists())

    def test_legacy_baseline_modes_cannot_weaken_candidate_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / 'evidence'
            for legacy in (['--source-baseline-legacy-health'], ['--baseline-aiv', '/older/aiv']):
                result = subprocess.run([sys.executable, deploy.__file__, '--out', str(out),
                    *legacy, '--require-pinned-images'], capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn('cannot be combined', result.stderr)
                self.assertFalse(out.exists())

    def test_legacy_baseline_export_changes_only_product_marker_and_four_known_probes(self):
        source = (Path(deploy.__file__).resolve().parents[1] / 'blueprints/aivision.yaml').read_text()
        with tempfile.TemporaryDirectory() as folder:
            runtime = Path(folder)
            smoke = deploy.Smoke(runtime, runtime, smoke_values('seekdb'))
            with patch.object(smoke, 'run', return_value=subprocess.CompletedProcess([], 0, source)) as run:
                blueprint = deploy.source_baseline_blueprint(smoke, Path('/matching/aiv'))
            self.assertEqual(run.call_args.args[1], ['/matching/aiv', 'gen', '-o', '-'])
            actual = blueprint.read_text()
            expected = source.replace('  product: aivision\n', '').replace('execArgv: ["/app/signoz", "healthcheck", "--ready"]',
                'http: http://127.0.0.1:${SIGNOZ_PORT}/api/v1/health').replace(
                'execArgv: ["/app/collector", "healthcheck", "--ready"]',
                'http: http://127.0.0.1:${GATEWAY_HEALTH_PORT}/debug/pprof/').replace(
                'http: http://127.0.0.1:${BE_PORT}/api/v1/ready',
                'http: http://127.0.0.1:${BE_PORT}/api/v1/health').replace(
                'http: http://127.0.0.1:${AGENTLENS_PORT}/internal/readyz',
                'http: http://127.0.0.1:${AGENTLENS_PORT}/internal/healthz')
            self.assertEqual(actual, expected)
            self.assertEqual(blueprint.stat().st_mode & 0o777, 0o600)
            self.assertIn('execArgv: ["/app/collector", "healthcheck", "--ready"]', source)
            for invalid in (source.replace('execArgv: ["/app/signoz", "healthcheck", "--ready"]', 'execArgv: ["changed"]'),
                            source + '\n      execArgv: ["/app/collector", "healthcheck", "--ready"]\n',
                            source.replace('/api/v1/ready', '/api/v1/changed'),
                            source + '\n      http: http://127.0.0.1:${AGENTLENS_PORT}/internal/readyz\n',
                            source.replace('  product: aivision\n', ''),
                            source.replace('metadata:\n', 'different:\n'),
                            source + '\n  product: aivision\n'):
                with self.subTest(invalid=invalid[-80:]):
                    with patch.object(smoke, 'run', return_value=subprocess.CompletedProcess([], 0, invalid)):
                        with self.assertRaises(ValueError):
                            deploy.source_baseline_blueprint(smoke, Path('/matching/aiv'))

    def test_legacy_and_candidate_runs_keep_their_own_blueprint_for_every_command(self):
        source = (Path(deploy.__file__).resolve().parents[1] / 'blueprints/aivision.yaml').read_text()
        metadata = base64.b64encode(json.dumps({'product_version': '0.1.0'}).encode()).decode()
        for backend, legacy in ((backend, legacy) for backend in ('seekdb', 'oceanbase') for legacy in (False, True)):
            with self.subTest(backend=backend, legacy=legacy), tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                binary = root / 'aiv'
                binary.write_text('synthetic CLI; commands are captured')
                binary.chmod(0o700)
                commands = []

                def run(smoke, label, command, **kwargs):
                    commands.append(command)
                    if label == 'export-source-blueprint':
                        return subprocess.CompletedProcess(command, 0, source)
                    if label.startswith('check-absent-'):
                        return subprocess.CompletedProcess(command, 1, '')
                    if label in ('cast', 'recast'):
                        self.assertEqual(smoke.values['AIVISION_RELEASE_MANIFEST_BASE64'], metadata)
                        saved = smoke.runtime / 'work' / smoke.values['DOCKER_NETWORK'].removesuffix('-net') / 'state/vars.json'
                        saved.parent.mkdir(parents=True, exist_ok=True)
                        saved.write_text(json.dumps(smoke.values))
                        saved.chmod(0o600)
                    if label == 'external-reject-wrong-password':
                        return subprocess.CompletedProcess(command, 1, '1045 access denied')
                    if label == 'initial-database-entrypoint':
                        return subprocess.CompletedProcess(command, 0, '["/bin/sh"]')
                    return subprocess.CompletedProcess(command, 0, 'linux/amd64' if label == 'docker-info' else '')

                argv = [deploy.__file__, '--out', str(root / 'evidence'), '--runtime-base', str(root),
                        '--aiv', str(binary), '--backend', backend,
                        '--source-baseline-legacy-health' if legacy else '--require-pinned-images']
                with patch('sys.argv', argv), patch.object(deploy, 'ports', return_value={key: str(20000 + i) for i, key in enumerate(deploy.PORT_VARS)}), patch.dict(deploy.os.environ, {
                    'AIVISION_SEEKDB_SMOKE_IMAGES_JSON': json.dumps(pinned_images()),
                    'AIVISION_RELEASE_MANIFEST_BASE64': metadata,
                }), patch.object(deploy.Smoke, 'run', new=run), \
                     patch.object(deploy.Smoke, 'images', return_value={'platforms': ['linux/amd64'] * 6}), \
                     patch.object(deploy.Smoke, 'healthy', return_value=True), \
                     patch.object(deploy.Smoke, 'sql', return_value={'canary': True}), \
                     patch.object(deploy.Smoke, 'database_identity', return_value={
                         'fixture': 'unchanged', 'organization_id': 'org-1'}), \
                     patch.object(deploy.Smoke, 'cleanup', return_value=[]) as cleanup, \
                     patch.object(deploy, 'TraceCanary', return_value=types.SimpleNamespace(ingest=lambda: None, read=lambda: {'trace_id': 'synthetic'}, version=lambda: {'fixture': 'matched'})), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(deploy.main(), 0)
                cli_commands = [command for command in commands if command[0] == str(binary)]
                if legacy:
                    self.assertEqual(cli_commands[0], [str(binary), 'gen', '-o', '-'])
                    cli_commands = cli_commands[1:]
                else:
                    self.assertFalse(any('gen' in command for command in cli_commands))
                cli_commands.append(cleanup.call_args.args[0])
                self.assertTrue(any(command[1] == 'gauge' for command in cli_commands))
                self.assertEqual(sum(command[1] == 'cast' for command in cli_commands), 2)
                for command in cli_commands:
                    self.assertEqual('--file' in command, legacy, command)
                    if legacy:
                        self.assertTrue(command[command.index('--file') + 1].endswith('source-baseline-blueprint.yaml'))
                summary = json.loads((root / 'evidence/summary.json').read_text())
                self.assertEqual(summary['health_probe_mode'], 'legacy-source-baseline-http' if legacy else 'native')
                self.assertEqual(summary['lifecycle_mode'], 'legacy-source-fixture' if legacy else 'product')
                self.assertEqual(summary['strict_product_shutdown_checked'], not legacy)
                self.assertEqual(summary['initial_version'], {'fixture': 'matched'})
                self.assertEqual(summary['recast_version'], {'fixture': 'matched'})

    def test_database_probe_uses_selected_account_and_rejects_empty_password(self):
        class OperationalError(Exception):
            pass

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def execute(self, query, parameters=None):
                if query.startswith('INSERT'):
                    stored[parameters[0]] = parameters[1]
                if query.startswith('SELECT value'):
                    self.row = (stored.get(parameters[0]),)

            def fetchall(self):
                return [(name,) for name in ('aivision', 'signoz', 'agentlens')]

            def fetchone(self):
                return self.row

        class Connection:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def cursor(self):
                return Cursor()

            def close(self):
                pass

        for backend, expected_user in [('seekdb', 'root'), ('oceanbase', 'root@aivision')]:
            for empty_result in ['rejected', 'accepted', 'unreachable']:
                with self.subTest(backend=backend, empty_result=empty_result), tempfile.TemporaryDirectory() as folder:
                    stored, connections = {}, []
                    smoke = deploy.Smoke(Path(folder), Path(folder), smoke_values(backend))

                    def connect(**options):
                        connections.append(options)
                        self.assertEqual(options['user'], expected_user)
                        self.assertEqual(options['host'], 'test-database')
                        if not options['password'] and empty_result != 'accepted':
                            raise OperationalError(1045 if empty_result == 'rejected' else 2003, 'test rejection')
                        return Connection()

                    def run_sql(label, command, *, stdin):
                        self.assertNotIn(smoke.values['OB_TENANT_PASSWORD'], ' '.join(command))
                        output = io.StringIO()
                        module = types.SimpleNamespace(connect=connect, err=types.SimpleNamespace(OperationalError=OperationalError))
                        with patch.dict(sys.modules, {'pymysql': module}), patch('sys.stdin', io.StringIO(stdin)), contextlib.redirect_stdout(output):
                            exec(command[-1], {})
                        return subprocess.CompletedProcess(command, 0, output.getvalue())

                    with patch.object(smoke, 'run', side_effect=run_sql):
                        if empty_result == 'rejected':
                            self.assertTrue(smoke.sql('initial', write=True)['canary'])
                            self.assertTrue(smoke.sql('recast')['canary'])
                            self.assertEqual(len(connections), 4)
                        else:
                            with self.assertRaises(AssertionError):
                                smoke.sql('initial', write=True)

    def test_release_checks_running_image_content_and_private_mounts(self):
        for failure in [None, 'reference', 'content', 'source-mount', 'missing-mounts',
                        'all-arm64', 'one-arm64', 'wrong-platform-image-id', 'malformed-platform']:
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as folder:
                runtime = Path(folder).resolve()
                smoke = deploy.Smoke(runtime, runtime, smoke_values('oceanbase'))
                expected = [smoke.values[key] for key in ('OB_IMAGE', *deploy.IMAGE_VARS.values())]
                ids = [f'sha256:{index:064x}' for index in range(6)]
                refs = list(expected)
                if failure == 'reference':
                    refs[-1] = 'example/frontend:dev'
                resolved = ids[:-1] + ['unexpected'] if failure == 'content' else ids
                mount = {'Type': 'bind', 'Source': str(runtime / 'work/config.yaml')}
                if failure == 'source-mount':
                    mount['Source'] = str(runtime.parent / 'checkout/application.py')
                outputs = {
                    'images': '\n'.join(f'{identity} {ref}' for identity, ref in zip(ids, refs)),
                    'images-platforms': '\n'.join('linux/amd64 ' + identity for identity in ids),
                    'images-expected': '\n'.join(resolved),
                    'images-mounts': '\n'.join([json.dumps([mount])] * (5 if failure == 'missing-mounts' else 6)),
                }
                platforms = outputs['images-platforms'].splitlines()
                if failure == 'all-arm64':
                    platforms = [row.replace('linux/amd64', 'linux/arm64') for row in platforms]
                elif failure == 'one-arm64':
                    platforms[3] = platforms[3].replace('linux/amd64', 'linux/arm64')
                elif failure == 'wrong-platform-image-id':
                    platforms[3] = 'linux/amd64 sha256:' + 'f' * 64
                elif failure == 'malformed-platform':
                    platforms[3] = 'linux/amd64'
                outputs['images-platforms'] = '\n'.join(platforms)
                with patch.object(smoke, 'run', side_effect=lambda label, command: subprocess.CompletedProcess(command, 0, outputs[label])):
                    if failure:
                        with self.assertRaises(AssertionError):
                            smoke.images('images', require_pinned=True)
                    else:
                        result = smoke.images('images', require_pinned=True)
                        self.assertTrue(result['pinned_content_verified'])
                        self.assertEqual(result['references']['backend'], expected[3])
                        self.assertEqual(len(result['platforms']), 6)
                    if failure == 'all-arm64':
                        source_result = smoke.images('images')
                        self.assertFalse(source_result['pinned_content_verified'])
                        self.assertTrue(all(row.startswith('linux/arm64 ') for row in source_result['platforms'].values()))

    def test_candidate_main_checks_actual_platforms_during_both_casts(self):
        for backend in ('oceanbase', 'seekdb'):
            for wrong_phase in (None, 'deployed-images', 'recast-images'):
                with self.subTest(backend=backend, wrong_phase=wrong_phase), tempfile.TemporaryDirectory() as folder:
                    root = Path(folder).resolve()
                    binary = root / 'aiv'
                    binary.write_text('external CLI boundary')
                    binary.chmod(0o700)
                    ids = [f'sha256:{index:064x}' for index in range(6)]
                    labels = []

                    def run(smoke, label, command, **kwargs):
                        labels.append(label)
                        if label.startswith('check-absent-'):
                            return subprocess.CompletedProcess(command, 1, '')
                        if label in ('cast', 'recast'):
                            saved = smoke.runtime / 'work' / smoke.values['NAMESPACE'] / 'state/vars.json'
                            saved.parent.mkdir(parents=True, exist_ok=True)
                            saved.write_text(json.dumps(smoke.values))
                            saved.chmod(0o600)
                        if label in ('deployed-images', 'recast-images'):
                            refs = [smoke.values[key] for key in ('OB_IMAGE', *deploy.IMAGE_VARS.values())]
                            output = '\n'.join(f'{identity} {ref}' for identity, ref in zip(ids, refs))
                        elif label.endswith('-platforms'):
                            platforms = ['linux/amd64 ' + identity for identity in ids]
                            if wrong_phase and label == wrong_phase + '-platforms':
                                platforms[3] = 'linux/arm64 ' + ids[3]
                            output = '\n'.join(platforms)
                        elif label.endswith('-expected'):
                            output = '\n'.join(ids)
                        elif label.endswith('-mounts'):
                            output = '\n'.join(['[]'] * 6)
                        elif label == 'docker-info':
                            output = 'linux/x86_64'
                        elif label == 'initial-database-entrypoint':
                            output = '["/usr/bin/seekdb"]'
                        elif label == 'external-reject-wrong-password':
                            return subprocess.CompletedProcess(command, 1, '1045 access denied')
                        else:
                            output = ''
                        return subprocess.CompletedProcess(command, 0, output)

                    argv = [deploy.__file__, '--backend', backend, '--aiv', str(binary),
                            '--require-pinned-images', '--runtime-base', str(root), '--out', str(root / 'evidence')]
                    with patch('sys.argv', argv), patch.object(deploy, 'ports', return_value={
                            key: str(20000 + i) for i, key in enumerate(deploy.PORT_VARS)}), \
                         patch.dict(deploy.os.environ, {
                             'AIVISION_SEEKDB_SMOKE_IMAGES_JSON': json.dumps(pinned_images()),
                             'AIVISION_RELEASE_MANIFEST_BASE64': '', 'DOCKER_DEFAULT_PLATFORM': 'linux/arm64'}), \
                         patch.object(deploy.Smoke, 'run', new=run), \
                         patch.object(deploy.Smoke, 'healthy', return_value=True), \
                         patch.object(deploy.Smoke, 'sql', return_value={'canary': True}), \
                         patch.object(deploy.Smoke, 'database_identity', return_value={
                             'identity': 'same', 'organization_id': 'org-1'}), \
                         patch.object(deploy.Smoke, 'cleanup', return_value=[]) as cleanup, \
                         patch.object(deploy, 'TraceCanary', return_value=types.SimpleNamespace(
                             ingest=lambda: None, read=lambda: {'trace': 'fixture'})), \
                         contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(deploy.main(), 1 if wrong_phase else 0)
                    summary = json.loads((root / 'evidence/summary.json').read_text())
                    self.assertEqual(summary['status'], 'failed' if wrong_phase else 'passed')
                    self.assertEqual(cleanup.call_count, 1)
                    if wrong_phase:
                        self.assertIn('platform', summary['error'])
                    else:
                        for phase in ('deployed-images', 'recast-images'):
                            self.assertIn(phase + '-platforms', labels)

    def test_cleanup_checks_both_oceanbase_volumes_without_global_prune(self):
        for leftover in [None, 'aivforge-ob-config-test']:
            with self.subTest(leftover=leftover), tempfile.TemporaryDirectory() as folder:
                smoke = deploy.Smoke(Path(folder), Path(folder), smoke_values('oceanbase'))
                _, volumes = deploy.database_config('oceanbase', 'test')
                commands = []

                def run(label, command, **kwargs):
                    commands.append(command)
                    output = leftover if label == 'check-removed-' + str(leftover) else ''
                    return subprocess.CompletedProcess(command, 0, output)

                with patch.object(smoke, 'run', side_effect=run):
                    errors = smoke.cleanup(['aiv', 'destroy'], ['test-container'], volumes, ['test-network'])
                self.assertEqual(bool(errors), bool(leftover))
                for volume in volumes:
                    self.assertIn(['docker', 'volume', 'rm', volume], commands)
                self.assertFalse(any('prune' in command for command in commands))


if __name__ == '__main__':
    unittest.main()
