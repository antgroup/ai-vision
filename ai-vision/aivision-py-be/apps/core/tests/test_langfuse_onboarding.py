import base64
import gzip
import hashlib
import json
import os
import tempfile
from datetime import timedelta
from io import StringIO
from secrets import token_hex, token_urlsafe
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID

import requests
from django.core.management import CommandError, call_command
from django.db import DatabaseError, InterfaceError, OperationalError, connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models.query import QuerySet
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
    ExportLogsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from rest_framework.test import APIClient

from apps.core.models import (
    Agent,
    AgentTypeConfig,
    DataSource,
    Space,
    SpaceKey,
    SpaceObservationProject,
)
from apps.core.models.observation import PilotForwardReceipt, PilotHttpReceipt, PilotToolEvidence, PilotUpgradeReceipt
from apps.core.views.pilot_ingest import _claim_events
from apps.core.services.agent_routing import resolve_space_agent_for_query
from apps.core.services.credential_service import encrypt_secret
from apps.core.services.ingest_token import verify_ingest_token
from apps.core.trace_query.service import TraceQueryService
from apps.core.tests.helpers import (
    SpaceKeyTestCase,
    create_local_user,
    create_test_agent,
    create_test_space_member,
    wrapped_mysql_timeout,
)


@override_settings(CREDENTIAL_ENCRYPTION_KEY=token_hex(32))
class LangfuseOnboardingCredentialsTests(TestCase):
    def setUp(self):
        super().setUp()
        self.user = create_local_user("langfuse-user", name="Langfuse Tester")
        self.space = Space.objects.create(
            name="Langfuse Demo",
            type=2,
            scope=1,
            creator=self.user,
            status=1,
        )
        create_test_space_member(space=self.space, user=self.user, role=1)
        AgentTypeConfig.objects.create(
            agent_name="langfuse",
            agent_product="langfuse",
            runtime_type="langfuse-sdk",
            category="CUSTOM",
            setup_mode="LANGFUSE",
            display_scope="ALL",
            status=1,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.create_url = f"/api/v1/spaces/{self.space.uuid}/agents/create"
        self.settings_url = f"/api/v1/spaces/{self.space.uuid}/settings"

    def test_creating_langfuse_agent_does_not_generate_local_credentials(self):
        response = self.client.post(
            self.create_url,
            {"agent_product": "langfuse", "name": "Langfuse 应用"},
            format="json",
        )

        self.assertEqual(response.data["code"], 0, response.data)
        self.assertFalse(SpaceObservationProject.objects.exists())

    def test_personal_space_langfuse_agent_does_not_generate_local_credentials(self):
        personal_space = Space.objects.create(
            name="Personal Langfuse",
            type=1,
            scope=1,
            creator=self.user,
            status=1,
        )
        create_test_space_member(space=personal_space, user=self.user, role=1)

        response = self.client.post(
            f"/api/v1/spaces/{personal_space.uuid}/agents/create",
            {"agent_product": "langfuse", "name": "个人 Langfuse 应用"},
            format="json",
        )

        self.assertEqual(response.data["code"], 0, response.data)
        self.assertFalse(
            SpaceObservationProject.objects.filter(space=personal_space).exists()
        )

    def test_settings_do_not_expose_fixed_langfuse_placeholder_credentials(self):
        settings_response = self.client.get(self.settings_url)
        self.assertNotIn("langfuse_compatibility", settings_response.data["data"])

    def create_project(self, product="langfuse"):
        response = self.client.post(
            self.create_url,
            {"agent_product": product, "name": "SDK project"},
            format="json",
        )
        self.assertEqual(response.data["code"], 0, response.data)
        return response.data["data"]["agent_uuid"]

    def credential_url(self, project_uuid, space=None):
        return (
            f"/api/v1/spaces/{(space or self.space).uuid}/agents/"
            f"{project_uuid}/onboarding-credential"
        )

    @override_settings(CREDENTIAL_ENCRYPTION_KEY="codex-pilot-test-credential-material-0123456789")
    def test_codex_reuses_setup_credential_after_reconnecting(self):
        AgentTypeConfig.objects.create(
            agent_name="codex",
            agent_product="Codex",
            category="CUSTOM",
            setup_mode="CLI",
            config_guide={"schema": "v2", "plugin_key": "codex"},
            status=1,
        )
        project = self.create_project("Codex")
        url = self.credential_url(project)
        details = {"connection_details": True}
        self.assertFalse(SpaceKey.objects.filter(onboarding_agent__uuid=project).exists())
        Agent.objects.filter(uuid=project).update(status=1)
        self.assertEqual(self.client.post(url).status_code, 404)
        legacy = self.client.post(f"/api/v1/spaces/{self.space.uuid}/space-keys", {"name": "Legacy Pilot"}, format="json")
        self.assertEqual(legacy.data["code"], 0)
        opened = self.client.post(url, details, format="json")
        self.assertEqual(opened.status_code, 200)
        self.assertEqual(opened["Cache-Control"], "private, no-store")
        self.assertTrue(SpaceKey.objects.get(pk=legacy.data["data"]["id"]).enabled)
        viewed = self.client.post(url, details, format="json")
        self.assertEqual(viewed.status_code, 200)
        self.assertEqual(viewed["Cache-Control"], "private, no-store")
        self.assertEqual(viewed.data["data"], opened.data["data"])
        Agent.objects.filter(uuid=project).update(status=0)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.assertEqual(self.client.post(url, details, format="json").status_code, 404)
        self.assertEqual(self.create_project("Codex"), project)
        reopened = self.client.post(url)
        self.assertEqual(reopened.status_code, 200)
        self.assertEqual(reopened.data["data"], opened.data["data"])
        self.assertEqual(SpaceKey.objects.filter(onboarding_agent__uuid=project).count(), 1)

    @override_settings(CREDENTIAL_ENCRYPTION_KEY="pilot-test-credential-material-0123456789")
    def test_pilot_credentials_are_available_for_market_and_pilot_only_projects(self):
        for product, mode, guide, status in (
            ("ClaudeCode", "CLI", {"plugin_key": "claude-code"}, 200),
            ("AntigravityCLI", "OTHER", {"pilot": {"agent_id": "antigravity-cli"}}, 200),
            ("KimiCLI", "CLI", {"plugin_key": "kimi"}, 404),
        ):
            with self.subTest(product=product):
                AgentTypeConfig.objects.create(
                    agent_name=product, agent_product=product, category="CUSTOM",
                    setup_mode=mode, status=1,
                    config_guide={"schema": "v2", "sections": [], **guide},
                )
                project = self.create_project(product)
                Agent.objects.filter(uuid=project).update(status=1)
                self.assertEqual(self.client.post(self.credential_url(project)).status_code, 404)
                self.assertFalse(SpaceKey.objects.filter(onboarding_agent__uuid=project).exists())
                self.assertEqual(self.client.post(self.credential_url(project), {"connection_details": True}, format="json").status_code, status)
                Agent.objects.filter(uuid=project).update(status=2)
                self.assertEqual(self.client.post(self.credential_url(project)).status_code, status)

    def test_setup_credential_requires_private_encryption_material(self):
        for django_key, dedicated in (
            ("aivision-local-django-secret-change-me", ""),
            (
                "your-secret-key-change-in-production",
                "your-shared-credential-encryption-key",
            ),
            ("django-insecure-change-this-in-production", ""),
            ("aivision-container-change-me", ""),
            ("short", "  YOUR-SHARED-CREDENTIAL-ENCRYPTION-KEY  "),
            ("a" * 64, "short"),
        ):
            with (
                self.subTest(django_key=django_key),
                override_settings(
                    SECRET_KEY=django_key, CREDENTIAL_ENCRYPTION_KEY=dedicated
                ),
            ):
                project = self.create_project()
                response = self.client.post(self.credential_url(project))
                self.assertEqual(response.status_code, 503)
                self.assertIsNone(response.data["data"])
                self.assertFalse(
                    SpaceKey.objects.filter(onboarding_agent__uuid=project).exists()
                )

    @override_settings(
        SECRET_KEY="aivision-local-django-secret-change-me",
        CREDENTIAL_ENCRYPTION_KEY="",
    )
    def test_ordinary_space_key_does_not_require_private_encryption_material(self):
        ordinary = self.client.post(
            f"/api/v1/spaces/{self.space.uuid}/space-keys",
            {"name": "Ordinary key"},
            format="json",
        )
        self.assertEqual(ordinary.data["code"], 0)
        self.assertIsNone(SpaceKey.objects.get(space=self.space).onboarding_ciphertext)

    def test_setup_reveals_existing_key_encrypted_with_private_django_secret(self):
        project = self.create_project()
        url = self.credential_url(project)
        django_key = token_urlsafe(16)
        with override_settings(
            SECRET_KEY=django_key,
            CREDENTIAL_ENCRYPTION_KEY="your-shared-credential-encryption-key",
        ):
            first = self.client.post(url)
            self.assertEqual(first.status_code, 200)

        with override_settings(
            SECRET_KEY=django_key, CREDENTIAL_ENCRYPTION_KEY=token_hex(32)
        ):
            reopened = self.client.post(url)
        self.assertEqual(reopened.status_code, 200)
        self.assertTrue(first.data["data"]["key"] == reopened.data["data"]["key"])
        self.assertEqual(SpaceKey.objects.filter(onboarding_agent__uuid=project).count(), 1)

    def test_setup_does_not_reveal_ciphertext_encrypted_with_public_default(self):
        project = self.create_project()
        url = self.credential_url(project)
        django_default = "aivision-local-django-secret-change-me"
        raw_key, prefix, key_hash = SpaceKey.generate_key()
        with override_settings(SECRET_KEY=django_default, CREDENTIAL_ENCRYPTION_KEY=""):
            ciphertext = encrypt_secret(raw_key)
        stored = SpaceKey.objects.create(
            space=self.space,
            onboarding_agent=Agent.objects.get(uuid=project),
            onboarding_ciphertext=ciphertext,
            key_prefix=prefix,
            key_hash=key_hash,
            creator=self.user,
        )
        with override_settings(SECRET_KEY=django_default):
            response = self.client.post(url)
        self.assertEqual(response.status_code, 409)
        self.assertIsNone(response.data["data"])
        stored.refresh_from_db()
        self.assertEqual(stored.onboarding_ciphertext, ciphertext)

    def test_setup_credential_reuses_key_without_exposing_it_in_the_key_list(self):
        AgentTypeConfig.objects.create(
            agent_name="NVIDIA NeMo Relay",
            agent_product="nvidia-nemo-relay",
            category="CUSTOM",
            setup_mode="OTHER",
            status=1,
        )
        _, prefix, key_hash = SpaceKey.generate_key()
        legacy = SpaceKey.objects.create(
            space=self.space, key_prefix=prefix, key_hash=key_hash, creator=self.user
        )
        issued = []
        for product in ("langfuse", "nvidia-nemo-relay"):
            with self.subTest(product=product):
                project = self.create_project(product)
                url = self.credential_url(project)
                self.assertFalse(
                    SpaceKey.objects.filter(onboarding_agent__uuid=project).exists()
                )
                first = self.client.post(url)
                self.assertEqual(first.status_code, 200)
                self.assertEqual(first["Cache-Control"], "private, no-store")
                raw_key = first.data["data"]["key"]
                issued.append(raw_key)
                self.assertEqual(self.client.post(url).data["data"]["key"], raw_key)
                stored = SpaceKey.objects.get(onboarding_agent__uuid=project)
                self.assertNotIn(raw_key, stored.onboarding_ciphertext)
                self.assertNotEqual(stored.key_hash, legacy.key_hash)

        self.assertEqual(len(set(issued)), 2)
        legacy.refresh_from_db()
        self.assertTrue(legacy.enabled)
        self.assertIsNone(legacy.gmt_deleted)
        response = self.client.get(f"/api/v1/spaces/{self.space.uuid}/space-keys")
        self.assertEqual(response.status_code, 200)
        for item in response.data["data"]["items"]:
            for field in ("key", "key_hash", "onboarding_ciphertext"):
                self.assertNotIn(field, item)

    def test_setup_credential_requires_project_space_and_reveal_permissions(self):
        project = self.create_project()
        url = self.credential_url(project)
        users = [create_local_user(f"setup-role-{i}") for i in range(3)]
        for user, role in zip(users, (2, 2, 3), strict=True):
            create_test_space_member(space=self.space, user=user, role=role)

        self.client.force_authenticate(user=users[2])
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertFalse(SpaceKey.objects.filter(space=self.space).exists())

        self.client.force_authenticate(user=users[0])
        created = self.client.post(url)
        self.assertEqual(created.status_code, 200)
        self.client.force_authenticate(user=users[1])
        denied = self.client.post(url)
        self.assertEqual(denied.status_code, 403)
        self.assertIsNone(denied.data["data"])

        self.client.force_authenticate(user=self.user)
        self.assertEqual(self.client.post(url).data["data"], created.data["data"])
        other_space = Space.objects.create(
            name="Other Space", type=2, scope=1, creator=self.user, status=1
        )
        create_test_space_member(space=other_space, user=self.user, role=1)
        self.assertEqual(
            self.client.post(self.credential_url(project, other_space)).status_code,
            404,
        )

        Agent.objects.filter(uuid=project).update(status=0)
        self.assertEqual(self.client.post(url).status_code, 404)

    def test_setup_credential_does_not_silently_replace_disabled_or_unreadable_keys(self):
        project = self.create_project()
        url = self.credential_url(project)
        created = self.client.post(url)
        self.assertEqual(created.status_code, 200)
        stored = SpaceKey.objects.get(onboarding_agent__uuid=project)
        detail_url = f"/api/v1/spaces/{self.space.uuid}/space-keys/{stored.pk}"
        self.assertEqual(
            self.client.put(detail_url, {"enabled": False}, format="json").status_code,
            200,
        )
        self.assertEqual(self.client.post(url).status_code, 409)
        SpaceKey.objects.filter(pk=stored.pk).update(
            enabled=True, onboarding_ciphertext="invalid"
        )
        self.assertEqual(self.client.post(url).status_code, 409)
        self.assertEqual(
            SpaceKey.objects.filter(onboarding_agent__uuid=project).count(), 1
        )

        self.assertEqual(self.client.delete(detail_url).status_code, 200)
        replacement = self.client.post(url)
        self.assertEqual(replacement.status_code, 200)
        self.assertNotEqual(replacement.data["data"], created.data["data"])

    def test_langfuse_agent_requires_project_name(self):
        response = self.client.post(
            self.create_url, {"agent_product": "langfuse"}, format="json"
        )

        self.assertEqual(response.data["code"], 1002, response.data)
        self.assertFalse(Agent.objects.filter(space=self.space).exists())
        self.assertFalse(SpaceObservationProject.objects.exists())

    def test_langfuse_agent_supports_multiple_projects(self):
        first = self.client.post(
            self.create_url,
            {"agent_product": "langfuse", "name": "Billing Assistant"},
            format="json",
        )
        second = self.client.post(
            self.create_url,
            {"agent_product": "langfuse", "name": "Support Assistant"},
            format="json",
        )
        duplicate_name = self.client.post(
            self.create_url,
            {"agent_product": "langfuse", "name": "Billing Assistant"},
            format="json",
        )

        self.assertEqual(first.data["code"], 0, first.data)
        self.assertEqual(second.data["code"], 0, second.data)
        self.assertEqual(duplicate_name.data["code"], 0, duplicate_name.data)
        self.assertEqual(Agent.objects.filter(space=self.space).count(), 3)
        self.assertEqual(
            set(
                Agent.objects.filter(space=self.space).values_list(
                    "custom_name", flat=True
                )
            ),
            {"Billing Assistant", "Support Assistant"},
        )

    def test_mark_connected_promotes_pending_langfuse_application(self):
        created = self.client.post(
            self.create_url,
            {
                "agent_product": "langfuse",
                "name": "Support Assistant",
                "metadata": {"framework": "LangChain"},
            },
            format="json",
        )
        agent_uuid = created.data["data"]["agent_uuid"]

        response = self.client.post(
            f"/api/v1/spaces/{self.space.uuid}/agents/{agent_uuid}/mark-connected"
        )

        self.assertEqual(response.data["code"], 0, response.data)
        self.assertEqual(response.data["data"]["status"], 1)
        self.assertEqual(
            Agent.objects.get(uuid=agent_uuid).metadata,
            {"framework": "LangChain"},
        )

    def test_mark_connected_updates_framework_for_connected_application(self):
        created = self.client.post(
            self.create_url,
            {"agent_product": "langfuse", "name": "Connected Assistant"},
            format="json",
        )
        agent_uuid = created.data["data"]["agent_uuid"]
        agent = Agent.objects.get(uuid=agent_uuid)
        agent.status = 1
        agent.save(update_fields=["status", "gmt_modified"])

        response = self.client.post(
            f"/api/v1/spaces/{self.space.uuid}/agents/{agent_uuid}/mark-connected",
            {"metadata": {"framework": "LlamaIndex"}},
            format="json",
        )

        self.assertEqual(response.data["code"], 0, response.data)
        self.assertEqual(response.data["data"]["status"], 1)
        agent.refresh_from_db()
        self.assertEqual(agent.metadata, {"framework": "LlamaIndex"})

    def test_mark_connected_rejects_non_langfuse_application(self):
        custom = AgentTypeConfig.objects.create(
            agent_name="MANUAL",
            agent_product="Manual",
            setup_mode="CLI",
            category="CUSTOM",
            status=1,
        )
        agent = create_test_agent(
            space=self.space,
            agent_type=custom,
            agent_product=custom.agent_product,
            name="Manual",
            custom_name="Manual",
            status=2,
        )

        response = self.client.post(
            f"/api/v1/spaces/{self.space.uuid}/agents/{agent.uuid}/mark-connected"
        )

        self.assertEqual(response.data["code"], 1012, response.data)
        agent.refresh_from_db()
        self.assertEqual(agent.status, 2)


class PilotIngestFixture:
    def setUp(self):
        super().setUp()
        self.user = create_local_user("langfuse-ingest-user")
        self.space = Space.objects.create(
            name="Langfuse Ingest",
            type=2,
            scope=1,
            creator=self.user,
            status=1,
        )
        create_test_space_member(space=self.space, user=self.user, role=1)
        self.agent_type = AgentTypeConfig.objects.create(
            agent_name="langfuse-ingest",
            agent_product="langfuse",
            runtime_type="langfuse-sdk",
            category="CUSTOM",
            setup_mode="LANGFUSE",
            display_scope="ALL",
            status=1,
        )
        self.agent = create_test_agent(
            space=self.space,
            agent_type=self.agent_type,
            agent_product="langfuse",
            name="Langfuse 应用",
            custom_name="Langfuse 应用",
            status=2,
        )
        self.datasource = DataSource.objects.create(
            agent_type=self.agent_type,
            datasource_type="traces",
            source_system="signoz",
            enabled=1,
            is_default=1,
            config={"agent_product_filter": "langfuse"},
        )
        self.raw_key, key_prefix, key_hash = SpaceKey.generate_key()
        self.space_key = SpaceKey.objects.create(
            space=self.space,
            key_prefix=key_prefix,
            key_hash=key_hash,
            name="Langfuse SDK",
        )
        credentials = f"{self.agent.uuid}:{self.raw_key}".encode()
        self.authorization = "Basic " + base64.b64encode(credentials).decode()
        self.client = APIClient()
        self.url = "/api/public/otel/v1/traces"
        self.payload = self._otlp_payload()

    def _otlp_payload(self):
        request = ExportTraceServiceRequest()
        resource_spans = request.resource_spans.add()
        scope_spans = resource_spans.scope_spans.add()
        span = scope_spans.spans.add()
        span.trace_id = b"0123456789abcdef"
        span.span_id = b"01234567"
        span.name = "Chat"
        model = span.attributes.add()
        model.key = "langfuse.observation.model.name"
        model.value.string_value = "gpt-4o"
        usage = span.attributes.add()
        usage.key = "langfuse.observation.usage_details"
        usage.value.string_value = json.dumps({"input": 3, "output": 5, "total": 8})
        return request.SerializeToString()

    def _pilot_codex(self, payload):
        return self.client.post(
            "/api/public/pilot/v1/events", payload, format="json",
            HTTP_X_AIVISION_PILOT_CODEX=self.authorization,
        )


@override_settings(
    AIVISION_INGEST_SECRET="langfuse-compatibility-signing-secret",
    AIVISION_OTLP_INGEST_ENDPOINT="http://gateway.test",
    CREDENTIAL_ENCRYPTION_KEY=token_hex(32),
)
class PilotReceiptUpgradeTests(PilotIngestFixture, TransactionTestCase):
    def test_import_after_missing_reconciliation(self):
        self.check_retryable_import(503)

    def test_import_after_rate_limit(self):
        self.check_retryable_import(429)

    def test_interrupted_missing(self):
        self.check_retryable_import(503, interrupted='missing')

    def test_interrupted_delivered(self):
        self.check_retryable_import(503, interrupted='delivered')

    def test_keep_retryable_http_after_interrupted_legacy_and_rate_limits(self):
        self.check_both_missing_import(429, 'inflight')

    def test_keep_retryable_http_after_rejected_legacy_and_missing_reconciliation(self):
        self.check_both_missing_import(503, 'settled')

    @patch('apps.core.views.pilot_ingest.requests.post')
    def check_both_missing_import(self, status, legacy_state, post):
        self.agent_type.config_guide = {'pilot': {'agent_id': 'codex'}}
        self.agent_type.save(update_fields=['config_guide'])
        topic = {'topic': 'usage', 'event.id': 'same', 'x': 2, 'count': 1,
                 'model': 'local', 'source': 'pilot', 'version': 1}
        reordered = topic.copy()
        reordered['event.id'] = reordered.pop('event.id')
        post.return_value = SimpleNamespace(status_code=status, content=b'')
        response = self._pilot_codex(reordered)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(post.call_count, 2 if status == 429 else 1)
        post.reset_mock()
        row = PilotHttpReceipt.objects.get()
        if status == 503:
            call_command('reconcile_pilot_http', row.uid, '--attempt', str(row.attempt), '--result', 'missing')
            row.refresh_from_db()
        value = json.dumps(topic, separators=(',', ':'))
        seed = json.dumps([str(self.agent.uuid), 'topic', value], separators=(',', ':'))
        legacy_digest = hashlib.sha256(seed.encode()).hexdigest()
        legacy_content_digest = hashlib.sha256(
            json.dumps([True, topic], sort_keys=True, separators=(',', ':')).encode()
        ).hexdigest()
        snapshot = PilotUpgradeReceipt.objects.create(record_uid=legacy_digest, state=legacy_state)
        decision = dict(digest=row.digest, state='retryable', retain='http')
        record = dict(agent=str(self.agent.uuid), kind='topic', app='codex', entry=topic,
                      disposition='verified-missing', existing_http=decision)

        def load(**fields):
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8') as stream:
                print(json.dumps(dict(record, **fields)), file=stream)
                stream.flush()
                call_command('import_pilot_receipts', stream.name)

        for invalid in (
            dict(existing_http=dict(decision, digest='stale')),
            dict(existing_http=dict(decision, state='delivered')),
            dict(retain=True),
            dict(disposition='verified-delivered'),
        ):
            with self.assertRaises(CommandError):
                load(**invalid)
        with patch('django.utils.timezone.now', return_value=row.lease_until - timedelta(seconds=10)):
            with self.assertRaises(CommandError):
                load()
        row.partial_unknown = True
        row.save(update_fields=['partial_unknown'])
        with self.assertRaises(CommandError):
            load()
        row.partial_unknown = False
        row.save(update_fields=['partial_unknown'])
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.disposition, 'pending')
        load()
        row.refresh_from_db()
        snapshot.refresh_from_db()
        self.assertFalse(PilotUpgradeReceipt.objects.filter(disposition='pending').exists())
        self.assertFalse(row.delivered or row.permanently_rejected or row.partial_unknown or row.evidence_pending)
        self.assertIsNone(row.attempt)
        self.assertLessEqual(row.lease_until, timezone.now())
        self.assertEqual(snapshot.disposition, 'excluded-verified-missing')
        self.assertEqual(json.loads(snapshot.http_decision),
                         dict(decision, uid=row.uid, legacy_digest=legacy_content_digest))
        post.assert_not_called()
        post.return_value = SimpleNamespace(status_code=200, content=b'')
        self.assertEqual(self._pilot_codex(reordered).json(), {'accepted': 1})
        post.assert_called_once()
        row.refresh_from_db()
        self.assertTrue(row.delivered)
        self.assertIsNone(row.lease_until)
        post.reset_mock()
        for payload in (reordered, topic):
            self.assertEqual(self._pilot_codex(payload).json(), {'accepted': 1})
        self.assertEqual(self._pilot_codex({**topic, 'x': 3}).json()['rejected'][0]['reason'],
                         'event_id_conflict')
        post.assert_not_called()
        self.check_other_space(post, topic)

    @patch('apps.core.views.pilot_ingest.requests.post')
    def check_retryable_import(self, status, post, interrupted=None):
        self.agent_type.config_guide = {'pilot': {'agent_id': 'codex'}}
        self.agent_type.save(update_fields=['config_guide'])
        topic = {'topic': 'usage', 'event.id': 'same', 'x': 2, 'count': 1,
                 'model': 'local', 'source': 'pilot', 'version': 1}
        reordered = topic.copy()
        reordered['event.id'] = reordered.pop('event.id')
        post.return_value = SimpleNamespace(status_code=status, content=b'')
        response = self._pilot_codex(reordered)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(post.call_count, 2 if status == 429 else 1)
        post.reset_mock()
        row = PilotHttpReceipt.objects.get()
        value = json.dumps(topic, separators=(',', ':'))
        seed = json.dumps([str(self.agent.uuid), 'topic', value], separators=(',', ':'))
        snapshot = PilotUpgradeReceipt.objects.create(record_uid=hashlib.sha256(seed.encode()).hexdigest(),
                                                      state='settled')
        record = dict(agent=str(self.agent.uuid), kind='topic', app='codex', entry=topic)
        decision = dict(digest=row.digest, state='retryable', retain='legacy')

        def load(**fields):
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8') as stream:
                print(json.dumps(dict(record, **fields)), file=stream)
                stream.flush()
                call_command('import_pilot_receipts', stream.name)

        verified = dict(disposition='verified-delivered', retain=True, existing_http=decision)
        if interrupted:
            row.partial_unknown = False
            row.lease_until = timezone.now() + timedelta(minutes=5)
            row.save(update_fields=['partial_unknown', 'lease_until'])
            command = ('reconcile_pilot_http', row.uid, '--attempt', str(row.attempt), '--result', interrupted)
            with self.assertRaises(CommandError):
                call_command(*command)
            row.lease_until = timezone.now() - timedelta(minutes=5)
            row.save(update_fields=['lease_until'])
            with self.assertRaisesRegex(CommandError, f'uid={row.uid} attempt={row.attempt}'):
                load()
            with self.assertRaises(CommandError):
                call_command('reconcile_pilot_http', row.uid, '--attempt', '0' * 32, '--result', interrupted)
            call_command(*command)
            with self.assertRaises(CommandError):
                call_command(*command)
        elif status == 503:
            with self.assertRaises(CommandError):
                load(**verified)
            call_command('reconcile_pilot_http', row.uid, '--attempt', str(row.attempt), '--result', 'missing')
        row.refresh_from_db()
        if interrupted == 'delivered':
            self.assertTrue(row.delivered and row.evidence_pending)
            self.assertIsNone(row.attempt)
            load()
            self.assertFalse(PilotUpgradeReceipt.objects.filter(disposition='pending').exists())
            self.assertEqual(self._pilot_codex(reordered).json(), {'accepted': 1})
            row.refresh_from_db()
            self.assertFalse(row.evidence_pending)
            post.assert_not_called()
            post.return_value = SimpleNamespace(status_code=200, content=b'')
            self.check_other_space(post, topic)
            return
        self.assertLessEqual(row.lease_until, timezone.now())
        with self.assertRaises(CommandError):
            load()
        with self.assertRaises(CommandError):
            load(**dict(verified, existing_http=dict(decision, digest='stale')))
        with self.assertRaises(CommandError):
            load(disposition='verified-delivered', existing_http=dict(decision, retain='http'))
        with patch('django.utils.timezone.now',
                   return_value=row.lease_until - timedelta(seconds=10)):
            with self.assertRaises(CommandError):
                load(**verified)
        load(**verified)
        row.refresh_from_db()
        snapshot.refresh_from_db()
        self.assertTrue(row.delivered)
        self.assertIsNone(row.lease_until)
        self.assertEqual(snapshot.disposition, 'retained-verified-delivered')
        self.assertEqual(json.loads(snapshot.http_decision)['state'], 'retryable')
        self.assertEqual(self._pilot_codex(reordered).json(), {'accepted': 1})
        changed = self._pilot_codex({**topic, 'x': 3})
        self.assertEqual(changed.json()['rejected'][0]['reason'], 'event_id_conflict')
        post.assert_not_called()
        post.return_value = SimpleNamespace(status_code=200, content=b'')
        self.check_other_space(post, topic)

    @patch('apps.core.views.pilot_ingest.requests.post')
    def test_resolve_existing_http_receipts(self, post):
        self.agent_type.config_guide = {'pilot': {'agent_id': 'codex'}}
        self.agent_type.save(update_fields=['config_guide'])
        records, retained, excluded = [], [], []
        for event_id in ('rejected', 'keep-http', 'keep-legacy', 'pending-evidence'):
            topic = {'topic': 'usage', 'event.id': event_id, 'x': 2, 'count': 1,
                     'model': 'local', 'source': 'pilot', 'version': 1}
            rejected = event_id == 'rejected'
            if rejected:
                payload = topic.copy()
                payload['event.id'] = payload.pop('event.id')
            else:
                payload = {'entries': [{'event.id': event_id, 'gen_ai.agent.type': 'codex',
                                        'event.name': 'agent.input', 'time_unix_nano': '123456789'}]}
            post.return_value = SimpleNamespace(status_code=400 if rejected else 200, content=b'')
            self._pilot_codex(payload)
            row = PilotHttpReceipt.objects.exclude(pk__in=[item['uid'] for item in records]).get()
            if event_id == 'pending-evidence':
                row.evidence_pending = True
                row.save(update_fields=['evidence_pending'])
            self.assertEqual(row.permanently_rejected, rejected)
            keep = event_id == 'keep-http'
            retained.append(payload if keep else topic)
            excluded.append(topic if keep else {**topic, 'x': 3} if rejected else payload)
            decision = dict(digest=row.digest, state='rejected' if rejected else 'delivered',
                            retain='http' if keep else 'legacy')
            record = dict(agent=str(self.agent.uuid), kind='topic', app='codex', entry=topic,
                          disposition='verified-delivered', existing_http=decision, uid=row.uid)
            if not keep:
                record['retain'] = True
            records.append(record)
        self.assertEqual(post.call_count, len(records))
        post.reset_mock()
        for record in records:
            value = json.dumps(record['entry'], separators=(',', ':'))
            seed = json.dumps([record['agent'], 'topic', value], separators=(',', ':'))
            PilotUpgradeReceipt.objects.create(record_uid=hashlib.sha256(seed.encode()).hexdigest(), state='settled')
            record.pop('uid')

        def load():
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8') as stream:
                for record in records:
                    print(json.dumps(record), file=stream)
                stream.flush()
                call_command('import_pilot_receipts', stream.name)

        decision = records[-1].pop('existing_http')
        with self.assertRaises(CommandError):
            load()
        records[-1]['existing_http'] = dict(decision, digest='stale')
        with self.assertRaises(CommandError):
            load()
        self.assertEqual(PilotUpgradeReceipt.objects.filter(disposition='pending').count(), len(records))
        self.assertEqual(PilotHttpReceipt.objects.filter(permanently_rejected=True).count(), 1)
        records[-1]['existing_http'] = decision
        with self.assertRaisesRegex(CommandError, 'pending evidence'):
            load()
        row.refresh_from_db()
        self.assertEqual(row.digest, decision['digest'])
        self.assertTrue(row.delivered and row.evidence_pending)
        self.assertEqual(PilotUpgradeReceipt.objects.filter(disposition='pending').count(), len(records))
        self.assertEqual(PilotHttpReceipt.objects.filter(permanently_rejected=True).count(), 1)
        post.assert_not_called()
        records[-1].pop('retain')
        decision['retain'] = 'http'
        retained[-1], excluded[-1] = excluded[-1], retained[-1]
        load()
        self.assertEqual(PilotHttpReceipt.objects.get(evidence_pending=True).pk, row.pk)
        self.assertFalse(PilotUpgradeReceipt.objects.filter(disposition='pending').exists())
        self.assertCountEqual([json.loads(row.http_decision)['digest'] for row in PilotUpgradeReceipt.objects.all()],
                              [record['existing_http']['digest'] for record in records])
        for payload in retained:
            self.assertEqual(self._pilot_codex(payload).json(), {'accepted': 1})
        self.assertFalse(PilotHttpReceipt.objects.filter(evidence_pending=True).exists())
        for payload in excluded:
            self.assertEqual(self._pilot_codex(payload).json()['rejected'][0]['reason'], 'event_id_conflict')
        post.assert_not_called()
        self.check_other_space(post, topic)

    @patch('apps.core.views.pilot_ingest.requests.post')
    def test_resolve_colliding_legacy_receipts(self, post):
        self.agent_type.config_guide = {'pilot': {'agent_id': 'codex'}}
        self.agent_type.save(update_fields=['config_guide'])
        post.return_value = SimpleNamespace(status_code=200, content=b'')

        def original(entry, kind='topic', state='settled'):
            value = json.dumps(entry, separators=(',', ':')) if kind == 'topic' else entry['event.id']
            seed = json.dumps([str(self.agent.uuid), kind, value], separators=(',', ':'))
            key = hashlib.sha256(seed.encode()).hexdigest()
            PilotUpgradeReceipt.objects.create(record_uid=key, state=state)
            return dict(agent=str(self.agent.uuid), kind=kind, app='codex', entry=entry)

        def load(records):
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8') as stream:
                for record in records:
                    print(json.dumps(record), file=stream)
                stream.flush()
                call_command('import_pilot_receipts', stream.name)

        topic = {'topic': 'usage', 'event.id': 'same', 'x': 2, 'count': 1,
                 'model': 'local', 'source': 'pilot', 'version': 1}
        reordered = topic.copy()
        reordered['event.id'] = reordered.pop('event.id')
        control = [original({**entry, 'event.id': 'control'}) for entry in (topic, reordered)]
        mixed = [original(topic), original(reordered, state='inflight')]
        ordinary = {'event.id': 'collision', 'event.name': 'other', 'time_unix_nano': '123456789',
                    'gen_ai.agent.type': 'codex'}
        different = [original(ordinary, 'event'), original({**topic, 'event.id': 'collision'})]
        for order in (mixed, mixed[::-1]):
            with self.assertRaisesRegex(CommandError, 'verify each'):
                load(control + order + different)
        mixed[0]['disposition'] = 'verified-delivered'
        mixed[1]['disposition'] = 'verified-missing'
        for record in different:
            record['disposition'] = 'verified-delivered'
        with self.assertRaisesRegex(CommandError, 'retain exactly one'):
            load(control + mixed + different)
        self.assertFalse(PilotHttpReceipt.objects.exists())
        different[1]['retain'] = True
        load(control + mixed[::-1] + different)
        self.assertEqual(PilotHttpReceipt.objects.filter(delivered=True).count(), 3)
        self.assertTrue(PilotUpgradeReceipt.objects.filter(disposition='excluded-verified-delivered').exists())
        for entry in (topic, reordered, control[1]['entry'], different[1]['entry']):
            self.assertEqual(self._pilot_codex(entry).json(), {'accepted': 1})
        for payload in ({'entries': [ordinary]}, {**topic, 'x': 3}):
            self.assertEqual(self._pilot_codex(payload).json()['rejected'][0]['reason'], 'event_id_conflict')
        post.assert_not_called()
        self.check_other_space(post, topic)

    def check_other_space(self, post, topic):
        space = Space.objects.create(name='Other', type=2, scope=1, creator=self.user, status=1)
        agent = create_test_agent(space=space, agent_type=self.agent_type, agent_product='langfuse',
                                  name='Other', custom_name='Other', status=2)
        raw, prefix, hashed = SpaceKey.generate_key()
        SpaceKey.objects.create(space=space, key_prefix=prefix, key_hash=hashed, name='Other')
        self.authorization = 'Basic ' + base64.b64encode(f'{agent.uuid}:{raw}'.encode()).decode()
        for _ in range(2):
            self.assertEqual(self._pilot_codex(topic).json(), {'accepted': 1})
        post.assert_called_once()

    @patch('apps.core.views.pilot_ingest.requests.post')
    def test_shared_project_and_mixed_exports(self, post):
        post.return_value = SimpleNamespace(status_code=200, content=b'')
        route, cli = 'antigravity', 'antigravity-cli'
        self.agent_type.config_guide = {'pilot': {'agent_id': route}}
        self.agent_type.save(update_fields=['config_guide'])
        records = []

        def send(payload):
            return self.client.post('/api/public/pilot/v1/events', payload, format='json',
                                    HTTP_X_AIVISION_PILOT_ANTIGRAVITY=self.authorization)

        def add(kind, entry, app, **extra):
            records.append(dict(agent=str(self.agent.uuid), app=app, kind=kind, entry=entry, **extra))
            value = json.dumps(entry, separators=(',', ':')) if kind == 'topic' else entry['event.id']
            seed = json.dumps([str(self.agent.uuid), kind, value], separators=(',', ':'))
            key = hashlib.sha256(seed.encode()).hexdigest()
            PilotForwardReceipt.objects.create(record_uid=key, state='settled',
                                               expires_at=timezone.now() + timedelta(hours=1))
            PilotUpgradeReceipt.objects.create(record_uid=key, state='settled')

        topic = {'topic': 'usage', 'event.id': 'topic', 'gen_ai.agent.type': cli,
                 'versions': [{'v': 1}], 'model': 'm', 'source': 'a', 'count': 10}
        add('topic', topic, cli)
        add('topic', {'topic': 'usage', 'count': 4}, route, disposition='retire-settled')
        for app in (route, cli):
            add('event', {'event.id': app, 'gen_ai.agent.type': app, 'topic': 'extra',
                          'event.name': 'other', 'time_unix_nano': '123456789'}, app)

        def load(items):
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8') as stream:
                for item in items:
                    print(json.dumps(item), file=stream)
                stream.flush()
                call_command('import_pilot_receipts', stream.name)

        with self.assertRaisesRegex(CommandError, 'Line 1: Wrong Pilot application'):
            load([{**records[0], 'app': route}])
        with self.assertRaisesRegex(CommandError, 'retire-settled'):
            load([{key: value for key, value in records[1].items() if key != 'disposition'}])
        load(records)
        self.assertEqual(send(records[1]['entry']).status_code, 400)
        topic['event.id'] = topic.pop('event.id')
        self.assertEqual(send(topic).json(), {'accepted': 1})
        for record in records[2:]:
            self.assertEqual(send({'entries': [record['entry']]}).json(), {'accepted': 1})
        post.assert_not_called()
        for index, record in enumerate(records[2:], 1):
            other = cli if record['app'] == route else route
            payload = {'entries': [{**record['entry'], 'gen_ai.agent.type': other}]}
            for _ in range(2):
                self.assertEqual(send(payload).json(), {'accepted': 1})
            self.assertEqual(post.call_count, index)

    @patch('apps.core.views.pilot_ingest.requests.post')
    def test_large_snapshot(self, post):
        self.agent_type.config_guide = {'pilot': {'agent_id': 'codex'}}
        self.agent_type.save(update_fields=['config_guide'])
        latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
        MigrationExecutor(connection).migrate([('core', '0059_powercontext_connection')])
        rows = []
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8') as stream:
            for index in range(2501):
                entry = {'topic': 'usage', 'event.id': str(index), 'x': index, 'count': 1,
                         'model': 'local', 'source': 'pilot', 'version': 1}
                raw = json.dumps(entry, separators=(',', ':'))
                seed = json.dumps([str(self.agent.uuid), 'topic', raw], separators=(',', ':'))
                rows.append(PilotForwardReceipt(record_uid=hashlib.sha256(seed.encode()).hexdigest(),
                                                state='settled', expires_at=timezone.now() + timedelta(hours=1)))
                print(json.dumps({'agent': str(self.agent.uuid), 'app': 'codex', 'kind': 'topic',
                                  'entry': entry}), file=stream)
            stream.flush()
            PilotForwardReceipt.objects.bulk_create(rows, batch_size=500)
            MigrationExecutor(connection).migrate(latest)
            self.assertEqual(dict(PilotUpgradeReceipt.objects.values_list('pk', 'state')),
                             {row.pk: row.state for row in rows})
            call_command('import_pilot_receipts', stream.name)
        self.assertEqual(PilotHttpReceipt.objects.filter(delivered=True).count(), 2501)
        entry['event.id'] = entry.pop('event.id')
        self.assertEqual(self._pilot_codex(entry).json(), {'accepted': 1})
        post.assert_not_called()

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_upgrade_before_first_replay(self, post):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        post.return_value = SimpleNamespace(status_code=200, content=b"")
        latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
        MigrationExecutor(connection).migrate([("core", "0058_merge_pilot_receipts")])
        records = []
        for name in ("original", "shuffle", "nested", "conflict", "small", "inflight"):
            entry = {"topic": "usage", "event.id": name, "count": 1}
            if name != "small":
                entry.update(data=[{"in": 1, "out": 2}], model="local", source="pilot", version=1)
            records.append({"agent": str(self.agent.uuid), "app": "codex", "kind": "topic", "entry": entry})
            raw = json.dumps(entry, separators=(",", ":"))
            seed = json.dumps([str(self.agent.uuid), "topic", raw], separators=(",", ":"))
            PilotForwardReceipt.objects.create(
                record_uid=hashlib.sha256(seed.encode()).hexdigest(),
                state="inflight" if name == "inflight" else "settled",
                expires_at=timezone.now() + timedelta(minutes=1),
            )
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "pilot.jsonl")
            def write_manifest(items):
                with open(path, "w", encoding="utf-8") as stream:
                    for item in items:
                        print(json.dumps(item), file=stream)

            def interrupt(execute, sql, params, many, context):
                if sql.startswith('INSERT INTO aivision_pilot_upgrade_receipt'):
                    raise OperationalError('interrupted')
                return execute(sql, params, many, context)

            with connection.execute_wrapper(interrupt), self.assertRaisesRegex(OperationalError, 'interrupted'):
                MigrationExecutor(connection).migrate(latest)
            MigrationExecutor(connection).migrate(latest)
            self.assertEqual(PilotUpgradeReceipt.objects.count(), len(records))
            self.assertEqual(self._pilot_codex(records[0]['entry']).status_code, 503)
            PilotForwardReceipt.objects.all().delete()
            write_manifest(records[:-1])
            with self.assertRaisesRegex(CommandError, "Incomplete"):
                call_command('import_pilot_receipts', path)
            self.assertFalse(PilotHttpReceipt.objects.exists())
            wrong = {**records[0], "entry": {**records[0]["entry"], "count": 2}}
            write_manifest([wrong])
            with self.assertRaisesRegex(CommandError, "Unmatched"):
                call_command('import_pilot_receipts', path)
            write_manifest(records)
            call_command('import_pilot_receipts', path)

        for record in records:
            original = record["entry"]
            name = original["event.id"]
            replay = original.copy()
            if name == "inflight":
                self.assertEqual(self._pilot_codex(replay).status_code, 503)
                continue
            if name in ("small", "shuffle"):
                replay["event.id"] = replay.pop("event.id")
            if name == "nested":
                replay["data"] = [{"out": 2, "in": 1}]
            if name == "conflict":
                conflict = self._pilot_codex({**original, "count": 2})
                self.assertEqual(conflict.json()["rejected"][0]["reason"], "event_id_conflict")
            for payload in (replay, original, replay):
                self.assertEqual(self._pilot_codex(payload).json(), {"accepted": 1})
        post.assert_not_called()
        fresh = {**original, "event.id": "fresh"}
        self.assertEqual(self._pilot_codex(fresh).json(), {"accepted": 1})
        post.assert_called_once()


@override_settings(
    AIVISION_INGEST_SECRET="langfuse-compatibility-signing-secret",
    AIVISION_OTLP_INGEST_ENDPOINT="http://gateway.test",
    CREDENTIAL_ENCRYPTION_KEY=token_hex(32),
)
class LangfuseOtelCompatibilityTests(PilotIngestFixture, SpaceKeyTestCase):
    @patch("apps.core.views.langfuse_ingest.requests.post")
    def test_loongsuite_otlp_routes_only_to_the_bound_project(self, post):
        call_command(
            "configure_third_party_agents", endpoint="http://query.test",
            agent_product=["loongsuite"], stdout=StringIO(),
        )
        console = APIClient()
        console.force_authenticate(user=self.user)
        projects_url = f"/api/v1/spaces/{self.space.uuid}/agents"

        def create_project(name):
            created = console.post(
                f"{projects_url}/create", {"agent_product": "loongsuite", "name": name}, format="json",
            )
            self.assertEqual(created.data["code"], 0, created.data)
            uuid = created.data["data"]["agent_uuid"]
            credential = console.post(f"{projects_url}/{uuid}/onboarding-credential")
            self.assertEqual(credential.status_code, 200)
            return uuid, credential.data["data"]["key"]

        def send(uuid, key, trace_id):
            batch = ExportTraceServiceRequest()
            scope = batch.resource_spans.add().scope_spans.add()
            scope.scope.name = "@loongsuite/otel-util-genai"
            span = scope.spans.add(trace_id=trace_id, span_id=b"01234567", name="chat offline-mock")
            span.attributes.add(key="gen_ai.operation.name").value.string_value = "chat"
            credentials = base64.b64encode(f"{uuid}:{key}".encode()).decode()
            return self.client.post(
                self.url, data=batch.SerializeToString(), content_type="application/x-protobuf",
                HTTP_AUTHORIZATION=f"Basic {credentials}",
            )

        first, first_key = create_project("Calculator")
        second, second_key = create_project("Assistant")
        self.assertNotEqual(first, second)
        post.return_value = SimpleNamespace(status_code=200, content=b"", headers={})
        for uuid, key, trace_id in ((first, first_key, b"a" * 16), (second, second_key, b"b" * 16)):
            response = send(uuid, key, trace_id)
            self.assertEqual(response.status_code, 200, response.content)
            post.assert_called_once()
            forwarded = post.call_args.kwargs
            token = forwarded["headers"]["Authorization"].removeprefix("Bearer ")
            claims = verify_ingest_token(token, b"langfuse-compatibility-signing-secret")
            self.assertEqual(
                (claims["sp"], claims["ap"], claims["aid"]), (self.space.uuid, "loongsuite", uuid)
            )
            resource = ExportTraceServiceRequest.FromString(forwarded["data"]).resource_spans[0]
            products = [
                item.value.string_value for item in resource.resource.attributes if item.key == "ant.agent.product"
            ]
            self.assertEqual(products, ["loongsuite"])
            self.assertEqual(resource.scope_spans[0].spans[0].trace_id, trace_id)
            if uuid == first:
                self.assertEqual(Agent.objects.get(uuid=second).status, 2)
            post.reset_mock()

        other_space = Space.objects.create(name="Other", type=2, scope=1, creator=self.user)
        other_key, prefix, key_hash = SpaceKey.generate_key()
        SpaceKey.objects.create(space=other_space, key_prefix=prefix, key_hash=key_hash)
        self.assertEqual(send(first, second_key, b"c" * 16).status_code, 404)
        self.assertEqual(send(first, other_key, b"d" * 16).status_code, 404)
        revoked = SpaceKey.objects.get(onboarding_agent__uuid=first)
        revoked.enabled = False
        revoked.save(update_fields=["enabled"])
        self.assertEqual(send(first, first_key, b"e" * 16).status_code, 401)
        post.assert_not_called()

    def test_database_failure_during_auth_retries_without_forwarding(self):
        from mysql.connector.errors import ConnectionTimeoutError, ReadTimeoutError, WriteTimeoutError

        view = "apps.core.views.langfuse_ingest"
        for failure in (
            OperationalError("private details"), InterfaceError("private details"),
            ConnectionTimeoutError(), ReadTimeoutError(), WriteTimeoutError(), wrapped_mysql_timeout(),
        ):
            with (
                self.subTest(error=failure),
                patch(f"{view}.key_cache.get_space_key", side_effect=failure) as lookup,
                patch(f"{view}.connection.close") as close,
                patch(f"{view}.forward_otlp_traces") as send,
            ):
                response = self.client.post(
                    self.url, data=self.payload, content_type="application/x-protobuf",
                    HTTP_AUTHORIZATION=self.authorization,
                )
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response["Retry-After"], "1")
                self.assertNotIn(b"private details", response.content)
                lookup.assert_called_once()
                close.assert_called_once()
                send.assert_not_called()

    def test_timeout_after_authentication_does_not_forward(self):
        from mysql.connector.errors import ReadTimeoutError

        view = "apps.core.views.langfuse_ingest"
        with (
            patch(f"{view}.active_ingest_agents", side_effect=ReadTimeoutError()) as agents,
            patch(f"{view}.connection.close") as close,
            patch(f"{view}.forward_otlp_traces") as send,
        ):
            response = self.client.post(
                self.url, data=self.payload, content_type="application/x-protobuf",
                HTTP_AUTHORIZATION=self.authorization,
            )
        agents.assert_called_once_with(self.space)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Retry-After"], "1")
        close.assert_called_once()
        send.assert_not_called()

    def test_timeout_after_acceptance_preserves_collector_response(self):
        from mysql.connector.errors import WriteTimeoutError

        view = "apps.core.views.langfuse_ingest"
        with (
            patch(f"{view}.forward_otlp_traces", return_value=SimpleNamespace(
                status_code=200, content=b"", headers={},
            )) as send,
            patch(f"{view}.sync_personal_diagnosis_after_commit", side_effect=WriteTimeoutError()),
            patch(f"{view}.connection.close") as close,
            self.assertLogs(view, level="ERROR"),
        ):
            response = self.client.post(
                self.url, data=self.payload, content_type="application/x-protobuf",
                HTTP_AUTHORIZATION=self.authorization,
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Retry-After", response)
        send.assert_called_once()
        close.assert_called_once()

    def test_wrapped_timeout_during_agent_update_preserves_collector_response(self):
        view = "apps.core.views.langfuse_ingest"
        with (
            patch(f"{view}.forward_otlp_traces", return_value=SimpleNamespace(
                status_code=200, content=b"", headers={},
            )) as send,
            patch.object(QuerySet, "update", side_effect=wrapped_mysql_timeout()),
            patch(f"{view}.connection.close") as close,
            self.assertLogs(view, level="ERROR"),
        ):
            response = self.client.post(
                self.url, data=self.payload, content_type="application/x-protobuf",
                HTTP_AUTHORIZATION=self.authorization,
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Retry-After", response)
        send.assert_called_once()
        close.assert_called_once()

    def test_forwards_official_langfuse_otlp_using_the_revealed_project_key(self):
        console = APIClient()
        console.force_authenticate(user=self.user)
        credential_url = (
            f"/api/v1/spaces/{self.space.uuid}/agents/"
            f"{self.agent.uuid}/onboarding-credential"
        )
        self.assertEqual(console.post(credential_url).status_code, 200)
        revealed = console.post(credential_url)
        self.assertEqual(revealed.status_code, 200)
        credentials = f"{self.agent.uuid}:{revealed.data['data']['key']}".encode()

        with patch("apps.core.views.langfuse_ingest.requests.post") as upstream_post:
            upstream_post.return_value = SimpleNamespace(
                status_code=202, content=b"", headers={}
            )

            response = self.client.post(
                self.url,
                data=self.payload,
                content_type="application/x-protobuf",
                HTTP_AUTHORIZATION="Basic " + base64.b64encode(credentials).decode(),
            )

        self.assertEqual(response.status_code, 202, response.content)
        upstream_post.assert_called_once()
        kwargs = upstream_post.call_args.kwargs
        self.assertEqual(kwargs["headers"]["Content-Type"], "application/x-protobuf")

        token = kwargs["headers"]["Authorization"].removeprefix("Bearer ")
        claims = verify_ingest_token(token, b"langfuse-compatibility-signing-secret")
        self.assertEqual(claims["aid"], self.agent.uuid)
        self.assertEqual(claims["ap"], "langfuse")
        self.assertEqual(claims["sp"], self.space.uuid)

        forwarded = ExportTraceServiceRequest()
        forwarded.ParseFromString(kwargs["data"])
        attributes = forwarded.resource_spans[0].scope_spans[0].spans[0].attributes
        values = {item.key: item.value for item in attributes}
        self.assertEqual(values["gen_ai.request.model"].string_value, "gpt-4o")
        self.assertEqual(values["gen_ai.usage.input_tokens"].int_value, 3)
        self.assertEqual(values["gen_ai.usage.output_tokens"].int_value, 5)
        self.assertEqual(values["gen_ai.usage.total_tokens"].int_value, 8)

    def test_rejects_invalid_basic_credentials(self):
        with patch("apps.core.views.langfuse_ingest.requests.post") as upstream_post:
            response = self.client.post(
                self.url,
                data=self.payload,
                content_type="application/x-protobuf",
                HTTP_AUTHORIZATION="Basic invalid",
            )

        self.assertEqual(response.status_code, 401)
        upstream_post.assert_not_called()

    def test_pending_agent_waits_for_a_valid_trace_accepted_by_the_collector(self):
        empty_batch = ExportTraceServiceRequest()
        empty_batch.resource_spans.add()
        invalid_batch = ExportTraceServiceRequest.FromString(self.payload)
        invalid_batch.resource_spans[0].scope_spans[0].spans[0].trace_id = bytes(16)
        rejected = ExportTraceServiceResponse(partial_success={"rejected_spans": 1})

        with patch("apps.core.views.langfuse_ingest.requests.post") as post:
            for payload, status, receipt in (
                (empty_batch.SerializeToString(), 200, b""),
                (invalid_batch.SerializeToString(), 200, b""),
                (self.payload, 200, rejected.SerializeToString()),
                (self.payload, 200, b"not an OTLP receipt"),
                (self.payload, 503, b""),
            ):
                with self.subTest(status=status, receipt=receipt):
                    post.return_value = SimpleNamespace(
                        status_code=status, content=receipt, headers={}
                    )
                    response = self.client.post(
                        self.url, data=payload, content_type="application/x-protobuf",
                        HTTP_AUTHORIZATION=self.authorization,
                    )
                    self.assertEqual(response.status_code, status)
                    self.agent.refresh_from_db()
                    self.assertEqual(self.agent.status, 2)

    @override_settings(AIVISION_OTLP_MEDIA_REQUEST_MAX_BYTES=1)
    def test_pilot_http_rejects_oversized_payload(self):
        response = self.client.post(
            "/api/public/pilot/v1/events", {"entries": []}, format="json",
            HTTP_X_AIVISION_PILOT_CODEX=self.authorization,
        )
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json(), {"message": "Pilot request exceeds ingestion limit"})

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_same_batch_conflict_keeps_first_entry_in_either_order(self, post):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        post.return_value = SimpleNamespace(status_code=200, content=b"")
        for first, second in ((100, 200), (200, 100)):
            with self.subTest(first=first):
                post.reset_mock()
                event = {
                    "event.id": f"batch-{first}", "event.name": "usage",
                    "gen_ai.agent.type": "codex", "time_unix_nano": str(first),
                }
                changed = {**event, "time_unix_nano": str(second)}
                result = self._pilot_codex({"entries": [event, changed, event]})
                self.assertEqual(result.json(), {
                    "accepted": 2,
                    "rejected": [{"app": "codex", "reason": "event_id_conflict", "count": 1}],
                })
                self.assertEqual(self._pilot_codex({"entries": [event]}).json(), {"accepted": 1})
                post.assert_called_once()
                exported = ExportLogsServiceRequest.FromString(post.call_args.kwargs["data"])
                records = exported.resource_logs[0].scope_logs[0].log_records
                self.assertEqual([record.time_unix_nano for record in records], [first])

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_overlapping_retry_waits_for_collector_confirmation(self, post):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        payload = {"entries": [{
            "event.id": "in-flight", "event.name": "usage",
            "gen_ai.agent.type": "codex", "time_unix_nano": "100",
        }]}

        def during_forward(*args, **kwargs):
            post.side_effect = None
            retry = self._pilot_codex(payload)
            self.assertEqual(retry.status_code, 503)
            self.assertEqual(retry.json(), {"accepted": 0, "retryable": 1})
            return SimpleNamespace(status_code=200, content=b"")

        post.side_effect = during_forward
        self.assertEqual(self._pilot_codex(payload).json(), {"accepted": 1})
        self.assertEqual(self._pilot_codex(payload).json(), {"accepted": 1})
        post.assert_called_once()

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_replay_after_tool_evidence_cleanup(self, post):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        post.return_value = SimpleNamespace(status_code=200, content=b"")
        event = {
            "event.id": "tool-1", "event.name": "tool.result",
            "time_unix_nano": "1796969440028000000", "trace_id": "ab" * 16,
            "gen_ai.agent.type": "codex", "gen_ai.agent.id": "instance",
            "gen_ai.session.id": "session", "gen_ai.turn.id": "turn",
            "gen_ai.tool.name": "lookup", "gen_ai.tool.call.id": "one",
            "tool.result.status": "success",
        }
        self.assertEqual(self._pilot_codex({"entries": [event]}).json(), {"accepted": 1})
        self.assertTrue(PilotToolEvidence.objects.exists())
        PilotToolEvidence.objects.all().delete()
        replay = self._pilot_codex({"entries": [
            event,
            {**event, "time_unix_nano": "1796969440028000001"},
            {**event, "gen_ai.agent.type": "codex-session", "tool.result.status": "error"},
        ]})
        self.assertEqual(replay.json(), {
            "accepted": 1,
            "rejected": [{"app": "codex", "reason": "event_id_conflict", "count": 2}],
        })
        for invalid in ({"event.name": ""}, {"time_unix_nano": "0"}, {"extra": 1}):
            self.assertEqual(self._pilot_codex({"entries": [{**event, **invalid}]}).status_code, 400)
        self.assertFalse(PilotToolEvidence.objects.exists())
        post.assert_called_once()

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_topic_requires_stable_id_and_shares_ordinary_namespace(self, post):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        post.return_value = SimpleNamespace(status_code=200, content=b"")
        topic = {"topic": "usage", "time_unix_nano": "100", "data": {"in": 2, "out": 1}}
        self.assertEqual(self._pilot_codex(topic).status_code, 400)
        for invalid in (None, 1, "", " ", "x" * 256):
            self.assertEqual(self._pilot_codex({**topic, "event.id": invalid}).status_code, 400)
        post.assert_not_called()

        conflict = {
            "accepted": 0,
            "rejected": [{"app": "codex", "reason": "event_id_conflict", "count": 1}],
        }
        for event_id in ("topic-first", "ordinary-first"):
            raw = {**topic, "event.id": event_id}
            ordinary = {"entries": [{
                "gen_ai.agent.type": "codex", "event.id": event_id,
                "event.name": "usage", "time_unix_nano": "100",
            }]}
            first, second = (raw, ordinary) if event_id == "topic-first" else (ordinary, raw)
            self.assertEqual(self._pilot_codex(first).json(), {"accepted": 1})
            self.assertEqual(self._pilot_codex(second).json(), conflict)
            self.assertEqual(self._pilot_codex(first).json(), {"accepted": 1})
        reordered = {"event.id": "topic-first", **topic, "data": {"out": 1, "in": 2}}
        self.assertEqual(self._pilot_codex(reordered).json(), {"accepted": 1})
        for change in ({"time_unix_nano": "101"}, {"data": {"in": 3, "out": 1}}):
            self.assertEqual(self._pilot_codex({**reordered, **change}).json(), conflict)
        self.assertEqual(post.call_count, 2)

    def test_pilot_http_maps_request_and_usage_without_raw_event_copy(self):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        request = {
            "event.id": "request-1",
            "event.name": "llm.request",
            "time_unix_nano": "1796969440028000000",
            "gen_ai.agent.type": "codex",
            "gen_ai.session.id": "session-1",
            "gen_ai.turn.id": "turn-1",
            "gen_ai.step.id": "step-1",
            "trace_id": "a" * 32,
            "space.id": "untrusted-space",
            "user.id": "local-user",
        }
        reply = {
            **request, "event.id": "response-1", "event.name": "llm.response",
            "time_unix_nano": "1796969440564000000", "http.response.status_code": "200",
            "gen_ai.usage.input_tokens": "11575", "gen_ai.usage.output_tokens": "13",
            "gen_ai.usage.cache_read.input_tokens": "0", "agent.codex.new_field": '{"x":true}',
        }
        with patch("apps.core.views.pilot_ingest.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.content = b""
            for entries in ([request, reply], [reply]):
                result = self.client.post(
                    "/api/public/pilot/v1/events", {"entries": entries}, format="json",
                    HTTP_X_AIVISION_PILOT_CODEX=self.authorization,
                )
                self.assertEqual(result.status_code, 200, result.content)

            def attributes(call):
                exported = ExportLogsServiceRequest.FromString(call.kwargs["data"])
                records = exported.resource_logs[0].scope_logs[0].log_records
                self.assertEqual(records[0].trace_id.hex(), "a" * 32)
                return [{item.key: item.value for item in record.attributes} for record in records]

            sent, received = attributes(post.call_args_list[0])
            self.assertEqual(post.call_args.args[0], "http://gateway.test/v1/logs")
            claims = verify_ingest_token(
                post.call_args.kwargs["headers"]["Authorization"].removeprefix("Bearer "),
                b"langfuse-compatibility-signing-secret",
            )
            self.assertEqual((claims["sp"], claims["aid"]), (self.space.uuid, self.agent.uuid))
            self.assertIs(claims.get("fwd"), True)
            self.assertEqual(sent["event.name"].string_value, "codex.api_request")
            self.assertEqual(sent["duration_ms"].double_value, 536)
            self.assertEqual(sent["http.response.status_code"].int_value, 200)
            self.assertNotIn("pilot.raw_event", sent)
            self.assertNotIn("duration_ms", received)
            self.assertNotIn("input_token_count", sent)
            self.assertEqual(received["event.name"].string_value, "codex.sse_event")
            self.assertEqual(received["event.kind"].string_value, "response.completed")
            self.assertEqual(received["input_token_count"].int_value, 11575)
            self.assertEqual(received["output_token_count"].int_value, 13)
            self.assertEqual(received["cached_token_count"].int_value, 0)
            self.assertEqual(received["gen_ai.turn.id"].string_value, "turn-1")
            self.assertNotIn("pilot.raw_event", received)
            self.assertNotIn("space.id", received)
            self.assertNotIn("user.id", received)
            self.assertNotEqual(sent["log.record.uid"], received["log.record.uid"])
            post.assert_called_once()
            self.assertTrue(
                PilotHttpReceipt.objects.filter(
                    uid=received["log.record.uid"].string_value, delivered=True,
                ).exists()
            )

            post.reset_mock()
            result = self.client.post(
                "/api/public/pilot/v1/events",
                {
                    "entries": [
                        {**request, "event.id": "request-2"},
                        {**reply, "event.id": "response-dsh", "gen_ai.agent.type": "dsh"},
                    ]
                },
                format="json", HTTP_X_AIVISION_PILOT_CODEX=self.authorization,
            )
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json(), {
                "accepted": 1,
                "rejected": [{"app": "dsh", "reason": "missing_route", "count": 1}],
            })
            post.assert_called_once()
            post.reset_mock()

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_full_collector_refusal_is_terminal(self, post):
        entries = self._pilot_http_events(2, prefix="refused")
        receipt = ExportLogsServiceResponse(partial_success={"rejected_log_records": 2})
        post.return_value = SimpleNamespace(status_code=200, content=receipt.SerializeToString())
        for batch in (entries, entries, entries[:1], entries[1:]):
            response = self._pilot_codex({"entries": batch})
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("Retry-After", response)
            self.assertEqual(response.json(), {
                "accepted": 0,
                "rejected": [{"app": "codex", "reason": "collector_rejected_records", "count": len(batch)}],
            })
            post.assert_called_once()

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_restart_after_rate_limit(self, post):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        event = {
            "event.id": "restart", "event.name": "llm.response", "gen_ai.agent.type": "codex",
            "time_unix_nano": "100", "gen_ai.usage.input_tokens": "12",
        }
        def send(observed, **changes):
            return self._pilot_codex({"entries": [
                {**event, "observed_time_unix_nano": observed, **changes}
            ]})

        post.return_value = SimpleNamespace(status_code=429)
        self.assertEqual(send("101").status_code, 503)
        self.assertEqual(post.call_count, 2)
        post.return_value = SimpleNamespace(status_code=200, content=b"")
        for observed in ("102", "103"):
            self.assertEqual(send(observed).json(), {"accepted": 1})
        for change in ({"time_unix_nano": "99"}, {"gen_ai.usage.input_tokens": "13"}):
            result = send("104", **change)
            self.assertEqual(result.json()["rejected"][0]["reason"], "event_id_conflict")
        self.assertEqual(post.call_count, 3)

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_mixed_collector_receipt_blocks_batch_and_subset_replays(self, post):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        receipt = ExportLogsServiceResponse(partial_success={"rejected_log_records": 1})
        post.return_value = SimpleNamespace(status_code=200, content=receipt.SerializeToString())
        events = [
            {"event.id": event_id, "event.name": "usage", "gen_ai.agent.type": "codex",
             "time_unix_nano": "1796969440028000000"}
            for event_id in ("first", "second")
        ]
        def forwarded_ids():
            exported = ExportLogsServiceRequest.FromString(post.call_args.kwargs["data"])
            records = exported.resource_logs[0].scope_logs[0].log_records
            fields = [{item.key: item.value.string_value for item in record.attributes} for record in records]
            return {field["event.id"]: field["log.record.uid"] for field in fields}

        attempts = {}
        for entries in (events, events, events[:1], events[1:]):
            result = self._pilot_codex({"entries": entries})
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result["Retry-After"], "5")
            post.assert_called_once()
            uids = forwarded_ids()
            body = result.json()
            unresolved = body.pop("unresolved")
            for item in unresolved:
                attempts.setdefault(item["event.id"], str(UUID(item["attempt"])))
            self.assertCountEqual(unresolved, [
                {"app": "codex", "event.id": entry["event.id"], "uid": uids[entry["event.id"]],
                 "attempt": attempts[entry["event.id"]]}
                for entry in entries
            ])
            self.assertEqual(body, {
                "accepted": 0,
                "rejected": [{
                    "app": "codex", "reason": "collector_partial_unknown", "count": len(entries),
                }],
            })
        for event_id, outcome in (("first", "delivered"), ("second", "missing")):
            call_command("reconcile_pilot_http", uids[event_id], "--attempt", attempts[event_id],
                         "--result", outcome)
        post.return_value.content = b""
        for _ in range(2):
            self.assertEqual(self._pilot_codex({"entries": events}).json(), {"accepted": 2})
        self.assertEqual(post.call_count, 2)
        self.assertEqual(forwarded_ids(), {"second": uids["second"]})

    @patch("apps.core.views.pilot_ingest.requests.post", side_effect=requests.Timeout)
    def test_pilot_http_timeout_needs_reconciliation_for_current_attempt(self, post):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        event = {"topic": "usage", "event.id": "timeout"}
        response = self._pilot_codex(event)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Retry-After"], "5")
        first = response.json()
        self.assertEqual(first["accepted"], 0)
        self.assertEqual(first["rejected"], [
            {"app": "codex", "reason": "collector_partial_unknown", "count": 1},
        ])
        self.assertEqual(self._pilot_codex(event).json(), first)
        post.assert_called_once()

        original, = first["unresolved"]
        command = ("reconcile_pilot_http", original["uid"], "--attempt", original["attempt"], "--result")
        call_command(*command, "missing")
        post.side_effect = None
        post.return_value = SimpleNamespace(status_code=503)
        response = self._pilot_codex(event)
        self.assertEqual(response.status_code, 503)
        second = response.json()
        current, = second["unresolved"]
        self.assertEqual(current["uid"], original["uid"])
        self.assertNotEqual(UUID(current["attempt"]), UUID(original["attempt"]))
        for outcome in ("delivered", "missing"):
            with self.assertRaises(CommandError):
                call_command(*command, outcome)
            replay = self._pilot_codex(event)
            self.assertEqual(replay.status_code, 503)
            self.assertEqual(replay["Retry-After"], "5")
            self.assertEqual(replay.json(), second)
        self.assertEqual(post.call_count, 2)

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_replay_repairs_pending_evidence_without_resending(self, post):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        post.return_value = SimpleNamespace(status_code=200, content=b"")
        payload = {"entries": [{
            "event.id": "tool", "event.name": "tool.result",
            "time_unix_nano": "1796969440028000000", "trace_id": "ab" * 16,
            "gen_ai.agent.type": "codex", "gen_ai.agent.id": "instance",
            "gen_ai.session.id": "session", "gen_ai.turn.id": "turn",
            "gen_ai.tool.name": "lookup", "gen_ai.tool.call.id": "one",
            "tool.result.status": "success",
        }]}
        def fail_confirmed_insert(execute, sql, params, many, context):
            if (sql.startswith("INSERT") and PilotToolEvidence._meta.db_table in sql
                    and PilotHttpReceipt.objects.filter(delivered=True).exists()):
                raise OperationalError("evidence unavailable")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(fail_confirmed_insert):
            pending = self._pilot_codex(payload)
            self.assertEqual(pending.status_code, 503)
            self.assertEqual(pending["Retry-After"], "5")
            self.assertEqual(pending.json(), {"accepted": 1, "evidence_pending": 1})
        self.assertTrue(PilotHttpReceipt.objects.get().delivered)
        self.assertTrue(PilotHttpReceipt.objects.get().evidence_pending)
        self.assertFalse(PilotToolEvidence.objects.exists())
        repaired = self._pilot_codex(payload)
        self.assertEqual(repaired.status_code, 200)
        self.assertEqual(repaired.json(), {"accepted": 1})
        self.assertFalse(PilotHttpReceipt.objects.get().evidence_pending)
        self.assertTrue(PilotToolEvidence.objects.exists())
        post.assert_called_once()

    @patch("apps.core.views.pilot_ingest._FORWARD_MAX_RECORDS", 1)
    @patch("apps.core.views.pilot_ingest._forward_logs")
    def test_pilot_http_deadline_does_not_store_unsent_tool_evidence(self, forward):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        tool = {
            "event.id": "tool", "event.name": "tool.result",
            "time_unix_nano": "1796969440028000000", "trace_id": "ab" * 16,
            "gen_ai.agent.type": "codex", "gen_ai.agent.id": "instance",
            "gen_ai.session.id": "session", "gen_ai.turn.id": "turn",
            "gen_ai.tool.name": "lookup", "gen_ai.tool.call.id": "one",
            "tool.result.status": "success",
        }
        first = {"event.id": "first", "event.name": "usage", "gen_ai.agent.type": "codex",
                 "time_unix_nano": "1796969440027000000"}
        payload = {"entries": [first, tool]}
        with patch("apps.core.views.pilot_ingest._FORWARD_BUDGET_SECONDS", 0):
            result = self._pilot_codex(payload)
            self.assertEqual(result.json(), {"accepted": 0, "retryable": 2})
        forward.assert_not_called()
        self.assertFalse(PilotToolEvidence.objects.exists())
        self.assertFalse(PilotHttpReceipt.objects.exists())

        with patch("apps.core.views.pilot_ingest.time") as clock:
            clock.monotonic.return_value = 0

            def expire_after_first(endpoint, token, payload, deadline):
                clock.monotonic.return_value = deadline + 1

            forward.side_effect = expire_after_first
            result = self._pilot_codex(payload)
            self.assertEqual(result.json(), {"accepted": 1, "retryable": 1})
        forward.assert_called_once()
        self.assertFalse(PilotToolEvidence.objects.exists())
        self.assertTrue(PilotHttpReceipt.objects.get().delivered)
        forward.side_effect = None
        forward.return_value = None
        self.assertEqual(self._pilot_codex(payload).json(), {"accepted": 2})
        self.assertEqual(forward.call_count, 2)
        self.assertTrue(PilotToolEvidence.objects.exists())

    @patch("apps.core.views.pilot_ingest._forward_logs")
    def test_pilot_unresolved_replay_preserves_timing_without_resending(self, forward):
        self.agent_type.config_guide = {"pilot": {"agent_id": "opencode"}}
        self.agent_type.save(update_fields=["config_guide"])
        base = {
            "gen_ai.agent.type": "opencode", "gen_ai.session.id": "session",
            "gen_ai.turn.id": "turn", "gen_ai.step.id": "call",
        }
        start = {**base, "event.id": "req", "event.name": "llm.request",
                 "time_unix_nano": "1796969440028000000", "gen_ai.turn.start": "true"}
        end = {**base, "event.id": "res", "event.name": "llm.response",
               "time_unix_nano": "1796969440040500000", "gen_ai.turn.end": "true"}

        def send(entries):
            return self.client.post(
                "/api/public/pilot/v1/events", {"entries": entries}, format="json",
                HTTP_X_AIVISION_PILOT_OPENCODE=self.authorization,
            ).json()

        forward.side_effect = ["collector_partial_unknown", None]
        unresolved = send([start])["unresolved"]
        result = send([start, end])
        self.assertEqual(result["unresolved"], unresolved)
        self.assertEqual(result["accepted"], 1)
        records = forward.call_args.args[2].resource_logs[0].scope_logs[0].log_records
        self.assertEqual(len(records), 1)
        fields = {item.key: item.value for item in records[0].attributes}
        self.assertEqual(fields["event.id"].string_value, "res")
        self.assertEqual(fields["duration_ms"].double_value, 12.5)
        self.assertEqual(fields["pilot.turn.elapsed_ms"].double_value, 12.5)
        call_command("reconcile_pilot_http", unresolved[0]["uid"], "--attempt",
                     unresolved[0]["attempt"], "--result", "delivered")
        self.assertEqual(send([start, end]), {"accepted": 2})
        self.assertEqual(forward.call_count, 2)

    def test_pilot_expired_inflight_requires_reconciliation(self):
        from collections import Counter

        event = {"event.id": "interrupted", "topic": "usage"}
        rejected = Counter()
        args = ([event], ("space", "agent"), "codex", "usage", rejected)
        original = _claim_events(*args)
        attempt = original.begin(original.pending)
        self.assertIsNotNone(attempt)
        with patch("apps.core.views.pilot_ingest.timezone.now", return_value=original.lease):
            replay = _claim_events(*args)
        self.assertFalse(replay.pending)
        self.assertEqual(rejected["codex", "collector_partial_unknown"], 1)
        self.assertEqual(list(replay.unresolved.values()), [("interrupted", attempt)])
        self.assertEqual(original.finish(original.pending, attempt=attempt, delivered=True), 0)

    def test_pilot_expired_claim_cannot_override_new_delivery(self):
        event = {"event.id": "retry", "topic": "usage"}
        args = ([event], ("space", "agent"), "codex", "usage", {})
        expired = _claim_events(*args)
        with patch("apps.core.views.pilot_ingest.timezone.now", return_value=expired.lease):
            retry = _claim_events(*args)
        self.assertEqual(list(retry.pending.values()), [event])
        expired.finish(expired.pending, unsent=True)
        self.assertEqual(PilotHttpReceipt.objects.get().lease_until, retry.lease)
        retry.finish(retry.pending, delivered=True)
        self.assertEqual(_claim_events(*args).replayed, 1)

    def test_pilot_receipts_isolate_each_project_dimension(self):
        event = {"event.id": "shared", "topic": "usage"}
        for space, agent, app in (
            ("space", "agent", "codex"), ("other", "agent", "codex"),
            ("space", "other", "codex"), ("space", "agent", "opencode"),
        ):
            claims = _claim_events([event], (space, agent), app, "usage", {})
            self.assertEqual(list(claims.pending.values()), [event])
            claims.finish(claims.pending, delivered=True)

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_unsent_oversize_does_not_reserve_id(self, post):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        post.return_value = SimpleNamespace(status_code=200, content=b"")
        event = {"event.id": "size", "topic": "usage"}
        with patch("apps.core.views.pilot_ingest._FORWARD_MAX_BYTES", 1024):
            result = self._pilot_codex({**event, "data": "x" * 2048})
            self.assertEqual(result.json()["rejected"][0]["reason"], "event_too_large")
            self.assertEqual(self._pilot_codex(event).json(), {"accepted": 1})
        post.assert_called_once()

    @patch("apps.core.views.pilot_ingest._FORWARD_MAX_RECORDS", 1)
    @patch("apps.core.views.pilot_ingest._forward_logs")
    def test_pilot_http_partial_retry_preserves_pairing(self, forward):
        self.agent_type.config_guide = {"pilot": {"agent_id": "opencode"}}
        self.agent_type.save(update_fields=["config_guide"])
        base = {
            "gen_ai.agent.type": "opencode", "gen_ai.session.id": "session",
            "gen_ai.turn.id": "turn", "gen_ai.step.id": "call",
        }
        events = [
            {**base, "event.id": "req", "event.name": "llm.request",
             "gen_ai.turn.start": "true", "time_unix_nano": "1796969440028000000"},
            {**base, "event.id": "res", "event.name": "llm.response",
             "gen_ai.turn.end": "true", "time_unix_nano": "1796969440040500000"},
        ]
        forward.side_effect = [None, "upstream_unavailable", None]
        for expected in ({"accepted": 1, "retryable": 1}, {"accepted": 2}):
            result = self.client.post(
                "/api/public/pilot/v1/events", {"entries": events}, format="json",
                HTTP_X_AIVISION_PILOT_OPENCODE=self.authorization,
            )
            self.assertEqual(result.json(), expected)
        self.assertEqual(forward.call_count, 3)
        original = forward.call_args_list[1].args[2]
        self.assertEqual(original, forward.call_args.args[2])
        record = original.resource_logs[0].scope_logs[0].log_records[0]
        fields = {item.key: item.value for item in record.attributes}
        self.assertEqual(fields["duration_ms"].double_value, 12.5)
        self.assertEqual(fields["pilot.turn.elapsed_ms"].double_value, 12.5)

    @patch("apps.core.views.pilot_ingest._FORWARD_MAX_BYTES", 2048)
    @patch("apps.core.views.pilot_ingest._forward_logs", return_value=None)
    def test_pilot_http_oversize_excluded_from_timing_and_tool_evidence(self, forward):
        self.agent_type.config_guide = {"pilot": {"agent_id": "opencode"}}
        self.agent_type.save(update_fields=["config_guide"])
        base = {
            "gen_ai.agent.type": "opencode", "gen_ai.session.id": "session",
            "gen_ai.turn.id": "turn", "gen_ai.step.id": "call",
            "time_unix_nano": "1796969440028000000",
        }
        events = [
            {**base, "event.id": "req", "event.name": "llm.request",
             "gen_ai.request.model": "x" * 4096},
            {**base, "event.id": "res", "event.name": "llm.response",
             "time_unix_nano": "1796969440040500000"},
            {**base, "event.id": "tool", "event.name": "tool.result",
             "trace_id": "ab" * 16, "gen_ai.agent.id": "instance",
             "gen_ai.tool.name": "lookup", "gen_ai.tool.call.id": "one",
             "tool.result.status": "success", "gen_ai.request.model": "x" * 4096},
        ]
        result = self.client.post(
            "/api/public/pilot/v1/events", {"entries": events}, format="json",
            HTTP_X_AIVISION_PILOT_OPENCODE=self.authorization,
        )
        self.assertEqual(result.json(), {
            "accepted": 1,
            "rejected": [{"app": "opencode", "reason": "event_too_large", "count": 2}],
        })
        forward.assert_called_once()
        record = forward.call_args.args[2].resource_logs[0].scope_logs[0].log_records[0]
        fields = {item.key: item.value for item in record.attributes}
        self.assertNotIn("duration_ms", fields)
        self.assertEqual(fields["pilot.duration_state"].string_value, "unknown")
        self.assertFalse(PilotToolEvidence.objects.exists())

    def _pilot_http_events(self, count, prefix="event"):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        return [
            {
                "event.id": f"{prefix}-{index}",
                "event.name": "other",
                "time_unix_nano": str(1796969440028000000 + index),
                "gen_ai.agent.type": "codex",
            }
            for index in range(count)
        ]

    def _pilot_http_log_uids(self, payload):
        exported = ExportLogsServiceRequest.FromString(payload)
        return [
            {item.key: item.value for item in record.attributes}[
                "log.record.uid"
            ].string_value
            for resource in exported.resource_logs
            for scope in resource.scope_logs
            for record in scope.log_records
        ]


    @patch("apps.core.views.pilot_ingest._FORWARD_MAX_RECORDS", 2)
    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_replay_skips_settled_chunks_and_retains_receipts(self, post):
        payload = {"entries": self._pilot_http_events(3)}
        ok = SimpleNamespace(status_code=200, content=b"")
        limited = SimpleNamespace(status_code=429)
        post.side_effect = [ok, limited, limited, ok]
        first = self._pilot_codex(payload)
        self.assertEqual(first.status_code, 503)
        self.assertEqual(first.json(), {"accepted": 2, "retryable": 1})
        self.assertEqual(PilotHttpReceipt.objects.filter(delivered=True).count(), 2)
        self.assertEqual(post.call_count, 3)
        pending = self._pilot_http_log_uids(post.call_args.kwargs["data"])
        self.assertEqual(len(pending), 1)
        for _ in range(2):
            replay = self._pilot_codex(payload)
            self.assertEqual(replay.status_code, 200)
            self.assertEqual(replay.json(), {"accepted": 3})
            self.assertEqual(post.call_count, 4)
            self.assertEqual(self._pilot_http_log_uids(post.call_args.kwargs["data"]), pending)
        self.assertEqual(PilotHttpReceipt.objects.filter(delivered=True).count(), 3)

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_legacy_topic_reordered_before_first_replay(self, post):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        original = {"topic": "usage", "event.id": "old", "data": {"in": 2, "out": 1}}
        raw = json.dumps(original, separators=(",", ":"))
        seed = json.dumps([str(self.agent.uuid), "topic", raw], separators=(",", ":"))
        receipt = PilotForwardReceipt.objects.create(
            record_uid=hashlib.sha256(seed.encode()).hexdigest(),
            state=PilotForwardReceipt.State.SETTLED, expires_at=timezone.now() + timedelta(minutes=1),
        )
        reordered = {"data": {"out": 1, "in": 2}, "event.id": "old", "topic": "usage"}
        self.assertEqual(self._pilot_codex(reordered).json(), {"accepted": 1})
        receipt.delete()
        self.assertEqual(self._pilot_codex(original).json(), {"accepted": 1})
        conflict = self._pilot_codex({**original, "data": {"in": 3, "out": 1}})
        self.assertEqual(conflict.json()["rejected"][0]["reason"], "event_id_conflict")
        post.assert_not_called()

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_foreign_legacy_hash_cannot_confirm_delivery(self, post):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        post.return_value = SimpleNamespace(status_code=200, content=b"")
        entry = {"topic": "usage", "event.id": "same", "count": 1}
        raw = json.dumps(entry, separators=(",", ":"))
        seed = json.dumps(["other-project", "topic", raw], separators=(",", ":"))
        PilotForwardReceipt.objects.create(
            record_uid=hashlib.sha256(seed.encode()).hexdigest(),
            state=PilotForwardReceipt.State.SETTLED, expires_at=timezone.now() + timedelta(minutes=1),
        )
        self.assertEqual(self._pilot_codex(entry).json(), {"accepted": 1})
        self.assertEqual(self._pilot_codex(entry).json(), {"accepted": 1})
        post.assert_called_once()

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_legacy_receipts_during_upgrade(self, post):
        post.return_value = SimpleNamespace(status_code=200, content=b"")
        settled, busy, stale = self._pilot_http_events(3)
        now = timezone.now()
        for entry, state, seconds in (
            (settled, PilotForwardReceipt.State.SETTLED, 60),
            (busy, PilotForwardReceipt.State.IN_FLIGHT, 60),
            (stale, PilotForwardReceipt.State.SETTLED, -60),
        ):
            seed = json.dumps([str(self.agent.uuid), "event", entry["event.id"]], separators=(",", ":"))
            PilotForwardReceipt.objects.create(
                record_uid=hashlib.sha256(seed.encode()).hexdigest(), state=state,
                expires_at=now + timedelta(seconds=seconds),
            )
        payload = {"entries": [settled, busy, stale]}
        response = self._pilot_codex(payload)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["retryable"], 1)
        post.assert_called_once()
        self.assertEqual(len(self._pilot_http_log_uids(post.call_args.kwargs["data"])), 1)
        PilotForwardReceipt.objects.filter(state=PilotForwardReceipt.State.IN_FLIGHT).update(
            expires_at=now - timedelta(seconds=1)
        )
        self.assertEqual(self._pilot_codex(payload).status_code, 200)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(len(self._pilot_http_log_uids(post.call_args.kwargs["data"])), 1)

    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_receipt_read_and_claim_failures_defer_without_forwarding(self, post):
        post.return_value = SimpleNamespace(status_code=200, content=b"")
        for method in ("select_for_update", "bulk_create"):
            with self.subTest(method=method):
                payload = {"entries": self._pilot_http_events(2, prefix=method)}
                post.reset_mock()
                with patch.object(PilotHttpReceipt.objects, method, side_effect=DatabaseError(method)):
                    response = self._pilot_codex(payload)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), {"accepted": 0, "retryable": 2})
                post.assert_not_called()
                self.assertEqual(self._pilot_codex(payload).json(), {"accepted": 2})
                post.assert_called_once()

    @patch("apps.core.views.pilot_ingest._FORWARD_MAX_RECORDS", 2)
    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_settlement_write_failure_keeps_claims_and_pending_subset(self, post):
        payload = {"entries": self._pilot_http_events(3)}
        post.return_value = SimpleNamespace(status_code=200, content=b"")
        update = QuerySet.update

        def fail_settlement(queryset, **kwargs):
            if queryset.model is PilotHttpReceipt and kwargs.get("delivered"):
                raise DatabaseError("settlement unavailable")
            return update(queryset, **kwargs)

        with patch.object(QuerySet, "update", fail_settlement):
            first = self._pilot_codex(payload)
        self.assertEqual(first.status_code, 503)
        post.assert_called_once()
        attempted = self._pilot_http_log_uids(post.call_args.kwargs["data"])
        self.assertEqual(len(attempted), 2)
        self.assertEqual(self._pilot_codex(payload).status_code, 503)
        self.assertEqual(post.call_count, 2)
        pending = self._pilot_http_log_uids(post.call_args.kwargs["data"])
        self.assertEqual(len(pending), 1)
        self.assertNotIn(pending[0], attempted)
        PilotHttpReceipt.objects.filter(uid__in=attempted).update(lease_until=timezone.now())
        unresolved = self._pilot_codex(payload).json()["unresolved"]
        self.assertCountEqual([item["uid"] for item in unresolved], attempted)
        for item in unresolved:
            call_command("reconcile_pilot_http", item["uid"], "--attempt", item["attempt"],
                         "--result", "delivered")
        self.assertEqual(self._pilot_codex(payload).json(), {"accepted": 3})
        self.assertEqual(post.call_count, 2)

    def test_pilot_http_ambiguous_collector_results_block_retries(self):
        cases = [(status, b"") for status in (500, 502, 503, 504)]
        cases.append((200, b"not an OTLP receipt"))
        for rejected in (-1, 99):
            cases.append((200, ExportLogsServiceResponse(
                partial_success={"rejected_log_records": rejected}
            ).SerializeToString()))
        for index, (status, content) in enumerate(cases):
            with self.subTest(index=index), patch("apps.core.views.pilot_ingest.requests.post") as post:
                post.return_value = SimpleNamespace(status_code=status, content=content)
                payload = {"entries": self._pilot_http_events(2, prefix=f"unknown-{index}")}
                for _ in range(2):
                    response = self._pilot_codex(payload)
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(len(response.json()["unresolved"]), 2)
                post.assert_called_once()

    def test_pilot_http_does_not_retry_permanent_collector_rejections(self):
        for status in (400, 401, 403, 413, 422):
            with self.subTest(status=status), patch("apps.core.views.pilot_ingest.requests.post") as post:
                post.return_value = SimpleNamespace(status_code=status, content=b"")
                payload = {"entries": self._pilot_http_events(1, prefix=f"permanent-{status}")}
                response = self._pilot_codex(payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {
                    "accepted": 0,
                    "rejected": [{"app": "codex", "reason": "collector_rejected_records", "count": 1}],
                })
                self.assertNotIn("Retry-After", response)
                self._pilot_codex(payload)
                post.assert_called_once()

    @patch("apps.core.views.pilot_ingest._FORWARD_MAX_RECORDS", 2)
    @patch("apps.core.views.pilot_ingest.requests.post")
    def test_pilot_http_deduplicates_uids_within_and_across_chunks(self, post):
        first, second, third = self._pilot_http_events(3)
        payload = {"entries": [first, first, second, third, first]}
        post.return_value = SimpleNamespace(status_code=200, content=b"")
        for _ in range(2):
            self.assertEqual(self._pilot_codex(payload).json(), {"accepted": 5})
        self.assertEqual(post.call_count, 2)
        uids = [uid for call in post.call_args_list for uid in self._pilot_http_log_uids(call.kwargs["data"])]
        self.assertEqual(len(set(uids)), 3)
        self.assertCountEqual(uids, PilotHttpReceipt.objects.filter(delivered=True).values_list("uid", flat=True))

    def test_pilot_http_splits_large_uploads_and_only_times_matched_model_calls(self):
        self.agent_type.config_guide = {"pilot": {"agent_id": "opencode"}}
        self.agent_type.save(update_fields=["config_guide"])
        start = 1796969440028000000
        base = {
            "gen_ai.agent.type": "opencode",
            "gen_ai.session.id": "session",
            "gen_ai.turn.id": "turn",
            "gen_ai.step.id": "call",
            "time_unix_nano": str(start),
        }
        events = [
            {**base, "event.id": "req", "event.name": "llm.request", "gen_ai.turn.start": "true",
             "gen_ai.request.id": "provider-request-1"},
            {**base, "event.id": "res", "event.name": "llm.response",
             "time_unix_nano": str(start + 12_500_000)},
            {**base, "event.id": "other-response", "event.name": "llm.response",
             "gen_ai.step.id": "unmatched", "gen_ai.turn.end": "true",
             "time_unix_nano": str(start + 23_000_000)},
            {**base, "event.id": "read", "event.name": "tool.result",
             "gen_ai.tool.name": "read", "gen_ai.tool.call.duration": "9"},
            {**base, "event.id": "unknown-tool", "event.name": "tool.result",
             "gen_ai.tool.name": "custom_tool"},
            {**base, "event.id": "mcp-tool", "event.name": "tool.result",
             "gen_ai.tool.name": "lookup", "mcp.server_id": "search", "mcp.tool_name": "lookup"},
            {**base, "event.id": "conflicting-start", "event.name": "llm.request",
             "gen_ai.step.id": "conflicting", "gen_ai.request.id": "a"},
            {**base, "event.id": "conflicting-end", "event.name": "llm.response",
             "gen_ai.step.id": "conflicting", "gen_ai.request.id": "b",
             "time_unix_nano": str(start + 12_500_000)},
        ]
        events.append(events[0].copy())
        events.extend({**base, "event.id": f"other-{n}", "event.name": "other"} for n in range(1024))
        with patch("apps.core.views.pilot_ingest.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.content = b""
            result = self.client.post(
                "/api/public/pilot/v1/events", {"entries": events}, format="json",
                HTTP_X_AIVISION_PILOT_OPENCODE=self.authorization,
            )
        self.assertEqual(result.json(), {"accepted": len(events)})
        self.assertEqual(post.call_count, 11)
        forwarded_uids = [
            uid
            for call in post.call_args_list
            for uid in self._pilot_http_log_uids(call.kwargs["data"])
        ]
        self.assertEqual(len(forwarded_uids), 1032)
        self.assertEqual(len(set(forwarded_uids)), 1032)
        first = ExportLogsServiceRequest.FromString(post.call_args_list[0].kwargs["data"])
        records = first.resource_logs[0].scope_logs[0].log_records
        self.assertEqual(len(records), 100)
        fields = [{item.key: item.value for item in record.attributes} for record in records[:8]]
        self.assertEqual(fields[0]["gen_ai.turn.start"].string_value, "true")
        self.assertEqual(fields[1]["duration_ms"].double_value, 12.5)
        self.assertEqual(fields[1]["pilot.operation.started_at_unix_nano"].string_value, str(start))
        self.assertEqual(
            fields[1]["pilot.operation.ended_at_unix_nano"].string_value, str(start + 12_500_000)
        )
        self.assertNotIn("duration_ms", fields[2])
        self.assertEqual(fields[2]["pilot.duration_state"].string_value, "unknown")
        self.assertEqual(fields[2]["gen_ai.turn.end"].string_value, "true")
        self.assertEqual(fields[2]["pilot.turn.elapsed_ms"].double_value, 23)
        self.assertEqual(fields[3]["agentic.tool.type"].string_value, "builtin")
        self.assertEqual(fields[4]["agentic.tool.type"].string_value, "unknown")
        self.assertNotIn("duration_ms", fields[4])
        self.assertEqual(fields[5]["agentic.tool.type"].string_value, "mcp")
        self.assertNotIn("duration_ms", fields[7])

    def test_pilot_http_preserves_explicit_request_status_in_batch_and_split_delivery(self):
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["config_guide"])
        request = {
            "event.id": "request-1",
            "event.name": "llm.request",
            "time_unix_nano": "1796969440028000000",
            "gen_ai.agent.type": "codex",
            "gen_ai.session.id": "session-1",
            "gen_ai.turn.id": "turn-1",
            "gen_ai.step.id": "step-1",
            "trace_id": "a" * 32,
            "http.response.status_code": "200",
        }
        reply = {
            **request,
            "event.id": "response-1",
            "event.name": "llm.response",
            "time_unix_nano": "1796969440564000000",
            "http.response.status_code": "503",
        }

        def exported(call):
            payload = ExportLogsServiceRequest.FromString(call.kwargs["data"])
            records = payload.resource_logs[0].scope_logs[0].log_records
            return [
                {item.key: item.value for item in record.attributes}
                for record in records
            ]

        with patch("apps.core.views.pilot_ingest.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.content = b""
            for entries in (
                [request, reply],
                [{**request, "event.id": "split-request"}],
                [{**reply, "event.id": "split-reply"}],
            ):
                result = self.client.post(
                    "/api/public/pilot/v1/events", {"entries": entries}, format="json",
                    HTTP_X_AIVISION_PILOT_CODEX=self.authorization,
                )
                self.assertEqual(result.status_code, 200, result.content)

            self.assertEqual(post.call_count, 3)
            paired_request, paired_reply = exported(post.call_args_list[0])
            split_request = exported(post.call_args_list[1])[0]
            split_reply = exported(post.call_args_list[2])[0]

            self.assertEqual(paired_request["http.response.status_code"].int_value, 200)
            self.assertEqual(split_request["http.response.status_code"].int_value, 200)
            self.assertEqual(paired_request["duration_ms"].double_value, 536)
            self.assertEqual(paired_reply["http.response.status_code"].int_value, 503)
            self.assertEqual(split_reply["http.response.status_code"].int_value, 503)

    def test_pilot_codex_otlp_routes_with_project_key_and_preserves_call_evidence(self):
        self.agent_type.agent_product = "Codex"
        self.agent_type.config_guide = {"pilot": {"agent_id": "codex"}}
        self.agent_type.save(update_fields=["agent_product", "config_guide"])
        self.agent.agent_product = "Codex"
        self.agent.save(update_fields=["agent_product"])
        self.space_key.onboarding_agent = self.agent
        self.space_key.save(update_fields=["onboarding_agent"])
        self.datasource.config = {"agent_product_filter": "Codex"}
        self.datasource.save(update_fields=["config"])

        request = ExportTraceServiceRequest()
        resource = request.resource_spans.add()
        for key, value in {
            "service.name": "loongsuite-pilot-codex",
            "service.namespace": "loongsuite-pilot",
            "service.version": "1.22.0",
            "gen_ai.agent.type": "codex",
            "ant.agent.product": "WrongProduct",
        }.items():
            resource.resource.attributes.add(key=key).value.string_value = value
        scope = resource.scope_spans.add()
        scope.scope.name = "@loongsuite/otel-util-genai"
        trace_id = b"a" * 16
        sentinel = bytes.fromhex("0000000000000001")
        root_id = b"b" * 8
        root = scope.spans.add(
            trace_id=trace_id, span_id=root_id, parent_span_id=sentinel
        )
        root.attributes.add(key="gen_ai.span.kind").value.string_value = "ENTRY"
        model = scope.spans.add(trace_id=trace_id, span_id=b"c" * 8, parent_span_id=root_id)
        model.attributes.add(key="gen_ai.span.kind").value.string_value = "LLM"
        model.attributes.add(key="gen_ai.request.model").value.string_value = "test-model"
        model.attributes.add(key="gen_ai.usage.input_tokens").value.int_value = 11
        model.attributes.add(key="gen_ai.usage.output_tokens").value.int_value = 7
        model.attributes.add(key="product").value.string_value = "WrongProduct"
        model.attributes.add(key="product").value.string_value = "DuplicateProduct"
        tool = scope.spans.add(trace_id=trace_id, span_id=b"d" * 8, parent_span_id=root_id)
        tool.attributes.add(key="gen_ai.span.kind").value.string_value = "TOOL"
        tool.status.code = 2

        other_scope = resource.scope_spans.add()
        other_scope.scope.name = "unrelated-instrumentation"
        other_scope.spans.add().CopyFrom(root)
        other_scope.spans[0].trace_id = b"e" * 16
        other_scope.spans[0].span_id = b"e" * 8

        external_trace_id = b"f" * 16
        external_root = scope.spans.add()
        external_root.CopyFrom(root)
        external_root.trace_id = external_trace_id
        other_scope.spans.add(trace_id=external_trace_id, span_id=sentinel)

        wrong_space = Space.objects.create(
            name="Other Space", type=2, scope=1, creator=self.user
        )
        other_key, prefix, key_hash = SpaceKey.generate_key()
        SpaceKey.objects.create(space=wrong_space, key_prefix=prefix, key_hash=key_hash)
        wrong_authorization = "Basic " + base64.b64encode(
            f"{self.agent.uuid}:{other_key}".encode()
        ).decode()
        payload = gzip.compress(request.SerializeToString())

        with patch("apps.core.views.langfuse_ingest.requests.post") as post:
            post.return_value = SimpleNamespace(status_code=200, content=b"", headers={})
            for authorization, expected_status in (
                (wrong_authorization, 404),
                (self.authorization, 200),
            ):
                response = self.client.post(
                    self.url,
                    data=payload,
                    content_type="application/x-protobuf",
                    HTTP_CONTENT_ENCODING="gzip",
                    HTTP_AUTHORIZATION=authorization,
                )
                self.assertEqual(response.status_code, expected_status, response.content)
            post.assert_called_once()

        forwarded = post.call_args.kwargs
        self.assertEqual(forwarded["headers"]["Content-Encoding"], "gzip")
        token = forwarded["headers"]["Authorization"].removeprefix("Bearer ")
        claims = verify_ingest_token(token, b"langfuse-compatibility-signing-secret")
        self.assertEqual(
            (claims["sp"], claims["aid"], claims["ap"]),
            (self.space.uuid, self.agent.uuid, "Codex"),
        )
        output = ExportTraceServiceRequest.FromString(gzip.decompress(forwarded["data"]))
        resource = output.resource_spans[0]
        resources = {item.key: item.value.string_value for item in resource.resource.attributes}
        self.assertEqual(resources["ant.agent.product"], "Codex")
        self.assertEqual(resources["service.namespace"], "loongsuite-pilot")
        for forwarded_scope in resource.scope_spans:
            for span in forwarded_scope.spans:
                self.assertEqual(
                    [item.value.string_value for item in span.attributes if item.key == "product"],
                    ["Codex"],
                )
        root, model, tool, external_root = resource.scope_spans[0].spans
        self.assertEqual(root.parent_span_id, b"")
        self.assertEqual(
            (model.parent_span_id, tool.parent_span_id), (root.span_id, root.span_id)
        )
        self.assertEqual(tool.status.code, 2)
        self.assertEqual(resource.scope_spans[1].spans[0].parent_span_id, sentinel)
        self.assertEqual(external_root.parent_span_id, sentinel)
        usage = {item.key: item.value.int_value for item in model.attributes}
        self.assertEqual(usage["gen_ai.usage.input_tokens"], 11)
        self.assertEqual(usage["gen_ai.usage.output_tokens"], 7)
        self.assertFalse(any(item.key.startswith("gen_ai.usage.") for item in tool.attributes))

    def test_pilot_routes_respect_application_and_key_scope(self):
        other_space = Space.objects.create(name="Team", type=2, scope=1, creator=self.user)

        def project(product, app, space, agent_type=None):
            if agent_type is None:
                agent_type = AgentTypeConfig.objects.create(
                    agent_product=product, agent_name=product, setup_mode="CLI",
                    config_guide={"pilot": {"agent_id": app}},
                )
                DataSource.objects.create(
                    agent_type=agent_type, datasource_type="traces", source_system="signoz",
                    enabled=1, is_default=1, config={"agent_product_filter": product},
                )
            agent = create_test_agent(
                space=space, agent_type=agent_type, agent_product=product, status=2
            )
            raw, prefix, key_hash = SpaceKey.generate_key()
            key = SpaceKey.objects.create(
                space=space, onboarding_agent=agent, key_prefix=prefix, key_hash=key_hash,
            )
            return agent, key, raw

        def basic(agent, raw):
            return "Basic " + base64.b64encode(f"{agent.uuid}:{raw}".encode()).decode()

        def payload(*apps):
            request = ExportTraceServiceRequest()
            for app in apps:
                resource = request.resource_spans.add()
                attributes = resource.resource.attributes
                attributes.add(key="service.namespace").value.string_value = "loongsuite-pilot"
                attributes.add(key="gen_ai.agent.type").value.string_value = app
                resource.scope_spans.add().spans.add(trace_id=b"a" * 16, span_id=b"b" * 8)
            return gzip.compress(request.SerializeToString())

        codex, codex_key, codex_raw = project("Codex", "codex", self.space)
        opencode, _, opencode_raw = project("OpenCode", "opencode", self.space)
        team_opencode, _, team_opencode_raw = project("OpenCode", "opencode", other_space, opencode.agent_type)
        team_codex, _, team_codex_raw = project("Codex", "codex", other_space, codex.agent_type)
        antigravity, _, antigravity_raw = project("Antigravity", "antigravity", self.space)
        legacy_cli, _, legacy_cli_raw = project("AntigravityCLI", "antigravity-cli", other_space)
        routes = {"HTTP_X_AIVISION_PILOT_CODEX": basic(codex, codex_raw)}
        antigravity_route = {"HTTP_X_AIVISION_PILOT_ANTIGRAVITY": basic(antigravity, antigravity_raw)}
        legacy_route = {"HTTP_X_AIVISION_PILOT_ANTIGRAVITY_CLI": basic(legacy_cli, legacy_cli_raw)}

        def send(body, **headers):
            return self.client.post(
                self.url, data=body, content_type="application/x-protobuf",
                HTTP_CONTENT_ENCODING="gzip", **headers,
            )

        with patch("apps.core.views.langfuse_ingest.requests.post") as post:
            post.return_value = SimpleNamespace(status_code=200, content=b"", headers={})
            local_routes = {**routes, "HTTP_X_AIVISION_PILOT_OPENCODE": basic(opencode, opencode_raw)}
            cross_space_routes = {**routes, "HTTP_X_AIVISION_PILOT_OPENCODE": basic(team_opencode, team_opencode_raw)}
            projects = (codex, opencode, team_opencode, team_codex)
            for index, (app, headers) in enumerate((
                ("codex-session", local_routes),
                ("opencode", local_routes),
                ("opencode", cross_space_routes),
                ("codex", {"HTTP_X_AIVISION_PILOT_CODEX": basic(team_codex, team_codex_raw)}),
            )):
                response = send(payload(app), **headers)
                self.assertEqual(response.status_code, 200, response.content)
                for project_index, agent in enumerate(projects):
                    agent.refresh_from_db()
                    self.assertEqual(agent.status, 1 if project_index <= index else 2)
            for target, call in zip(projects, post.call_args_list, strict=True):
                token = call.kwargs["headers"]["Authorization"].removeprefix("Bearer ")
                claims = verify_ingest_token(token, b"langfuse-compatibility-signing-secret")
                self.assertEqual((claims["sp"], claims["aid"]), (target.space.uuid, target.uuid))

            for app, headers, target in (
                ("antigravity", antigravity_route, antigravity),
                ("antigravity-cli", legacy_route, legacy_cli),
                ("antigravity-cli", antigravity_route, antigravity),
                ("antigravity-cli", {**antigravity_route, **legacy_route}, legacy_cli),
            ):
                response = send(payload(app), **headers)
                self.assertEqual(response.status_code, 200, response.content)
                forwarded = post.call_args.kwargs
                token = forwarded["headers"]["Authorization"].removeprefix("Bearer ")
                claims = verify_ingest_token(token, b"langfuse-compatibility-signing-secret")
                self.assertEqual((claims["sp"], claims["aid"], claims["ap"]), (
                    target.space.uuid, target.uuid, target.agent_product,
                ))
                request = ExportTraceServiceRequest.FromString(gzip.decompress(forwarded["data"]))
                resources = {
                    item.key: item.value.string_value for item in request.resource_spans[0].resource.attributes
                }
                self.assertEqual(resources["gen_ai.agent.type"], app)
                self.assertEqual(resources["ant.agent.product"], target.agent_product)

            post.reset_mock()
            shared_routes = {
                "HTTP_X_AIVISION_PILOT_CODEX": basic(codex, self.raw_key),
                "HTTP_X_AIVISION_PILOT_OPENCODE": basic(opencode, self.raw_key),
            }
            for app, headers, target in (
                ("codex", shared_routes, codex),
                ("opencode", shared_routes, opencode),
                ("codex", {"HTTP_AUTHORIZATION": basic(codex, self.raw_key)}, codex),
            ):
                response = send(payload(app), **headers)
                self.assertEqual(response.status_code, 200, response.content)
                token = post.call_args.kwargs["headers"]["Authorization"].removeprefix("Bearer ")
                claims = verify_ingest_token(token, b"langfuse-compatibility-signing-secret")
                self.assertEqual((claims["sp"], claims["aid"]), (self.space.uuid, target.uuid))

            post.reset_mock()
            for body, headers, status in (
                (payload("opencode"), routes, 403),
                (payload("codex"), {"HTTP_AUTHORIZATION": basic(opencode, opencode_raw)}, 403),
                (payload("codex"), {"HTTP_X_AIVISION_PILOT_CODEX": basic(opencode, opencode_raw)}, 403),
                (payload("codex"), {"HTTP_X_AIVISION_PILOT_CODEX": basic(opencode, codex_raw)}, 404),
                (payload("codex"), {"HTTP_X_AIVISION_PILOT_CODEX": basic(team_codex, codex_raw)}, 404),
                (payload("codex"), {"HTTP_X_AIVISION_PILOT_CODEX": basic(team_codex, self.raw_key)}, 404),
                (payload("codex"), {"HTTP_X_AIVISION_PILOT_CODEX": basic(opencode, self.raw_key)}, 403),
                (payload("codex", "opencode"), routes, 400),
                (payload("codex"), {"HTTP_AUTHORIZATION": self.authorization}, 403),
                (gzip.compress(self.payload), routes, 400),
                (payload("antigravity"), legacy_route, 403),
                (payload("antigravity-cli"), {
                    "HTTP_X_AIVISION_PILOT_ANTIGRAVITY": basic(legacy_cli, legacy_cli_raw),
                }, 403),
                (payload("antigravity-cli"), {
                    **antigravity_route, "HTTP_X_AIVISION_PILOT_ANTIGRAVITY_CLI": "Basic invalid",
                }, 401),
            ):
                response = send(body, **headers)
                self.assertEqual(response.status_code, status, response.content)
            codex_key.enabled = False
            codex_key.save(update_fields=["enabled"])
            self.assertEqual(send(payload("codex"), **routes).status_code, 401)
            post.assert_not_called()

    def test_ingest_uses_trusted_datasource_filter_not_agent_routing_id(self):
        self.datasource.config = {"agent_product_filter": "ConfiguredLangfuseRows"}
        self.datasource.save(update_fields=["config"])
        with patch("apps.core.views.langfuse_ingest.requests.post") as post:
            post.return_value = SimpleNamespace(
                status_code=200, content=b"", headers={}
            )
            response = self.client.post(
                self.url,
                data=self.payload,
                content_type="application/x-protobuf",
                HTTP_AUTHORIZATION=self.authorization,
            )
        self.assertEqual(response.status_code, 200, response.content)
        forwarded = ExportTraceServiceRequest.FromString(post.call_args.kwargs["data"])
        values = {
            item.key: item.value.string_value
            for item in forwarded.resource_spans[0].resource.attributes
        }
        self.assertEqual(values["ant.agent.product"], "ConfiguredLangfuseRows")
        token = post.call_args.kwargs["headers"]["Authorization"].removeprefix(
            "Bearer "
        )
        self.assertEqual(
            verify_ingest_token(token, b"langfuse-compatibility-signing-secret")["ap"],
            "langfuse",
        )

    def test_missing_storage_filter_rejects_ingest_before_forwarding(self):
        for configuration in ({}, {"agent_product_filter": "   "}):
            self.datasource.config = configuration
            self.datasource.save(update_fields=["config"])
            with patch("apps.core.views.langfuse_ingest.requests.post") as post:
                post.return_value = SimpleNamespace(
                    status_code=200, content=b"", headers={}
                )
                response = self.client.post(
                    self.url,
                    data=self.payload,
                    content_type="application/x-protobuf",
                    HTTP_AUTHORIZATION=self.authorization,
                )
            self.assertEqual(response.status_code, 503, response.content)
            self.assertIn("agent_product_filter", response.json()["error"])
            post.assert_not_called()

    def test_trace_query_resolves_each_langfuse_project(self):
        second_agent = create_test_agent(
            space=self.space,
            agent_type=self.agent_type,
            agent_product="langfuse",
            name="Second Langfuse Project",
            custom_name="Second Langfuse Project",
            status=2,
        )

        resolved_first = resolve_space_agent_for_query(
            self.space,
            "langfuse",
            agent_uuid=self.agent.uuid,
            active_statuses=(1, 2),
        )
        resolved_second = resolve_space_agent_for_query(
            self.space,
            "langfuse",
            agent_uuid=second_agent.uuid,
            active_statuses=(1, 2),
        )

        self.assertEqual(resolved_first.pk, self.agent.pk)
        self.assertEqual(resolved_second.pk, second_agent.pk)


class LangfuseAutoPromoteTests(TestCase):
    """后台兜底：Pending Agent 有对应 agent_product 的 trace 数据时自动升级为已接入。

    修复场景：用户在 onboarding 页面创建 Agent（langfuse 应用、nvidia-nemo-relay
    等）后离开，trace 数据在之后才上报，status 停留在 Pending(2) 而不会自动
    升级。trace 列表查询发现真实数据时，应将匹配的 Pending Agent 提升为已接入(1)。
    """

    def setUp(self):
        super().setUp()
        self.user = create_local_user("langfuse-auto-promote")
        self.space = Space.objects.create(
            name="Langfuse Auto Promote",
            type=1,
            scope=1,
            creator=self.user,
            status=1,
        )
        create_test_space_member(space=self.space, user=self.user, role=1)
        self.agent_type = AgentTypeConfig.objects.create(
            agent_name="langfuse",
            agent_product="langfuse",
            runtime_type="langfuse-sdk",
            category="CUSTOM",
            setup_mode="LANGFUSE",
            display_scope="ALL",
            status=1,
        )
        self.agent = create_test_agent(
            space=self.space,
            agent_type=self.agent_type,
            agent_product="langfuse",
            name="langfuse_test_trace",
            custom_name="langfuse_test_trace",
            status=2,
        )

    def _service_with_provider(self, total_items: int) -> TraceQueryService:
        svc = TraceQueryService()
        provider = Mock()
        provider.list_traces.return_value = {
            "data": [{"id": "t1"}] if total_items > 0 else [],
            "meta": {"totalItems": total_items},
        }
        svc.register_provider("signoz", provider, source_systems=("signoz",))
        return svc

    def test_trace_list_with_data_promotes_pending_langfuse_agent(self):
        svc = self._service_with_provider(total_items=1)
        result = svc.list_traces(
            space=self.space,
            user=self.user,
            query_params={"agent_product": "langfuse", "page": 1, "limit": 1},
            source_system_override="signoz",
        )
        self.assertEqual(result["meta"]["totalItems"], 1)
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.status, 1)

    def test_trace_list_without_data_keeps_pending_status(self):
        svc = self._service_with_provider(total_items=0)
        svc.list_traces(
            space=self.space,
            user=self.user,
            query_params={"agent_product": "langfuse", "page": 1, "limit": 1},
            source_system_override="signoz",
        )
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.status, 2)

    def test_relay_pending_agent_is_promoted_by_own_trace_data(self):
        """nvidia-nemo-relay（setup_mode=OTHER）有 trace 时同样自动升级。"""
        relay_type = AgentTypeConfig.objects.create(
            agent_name="nvidia-nemo-relay",
            agent_product="nvidia-nemo-relay",
            runtime_type="signoz",
            category="CUSTOM",
            setup_mode="OTHER",
            display_scope="HIDDEN",
            status=1,
        )
        relay = create_test_agent(
            space=self.space,
            agent_type=relay_type,
            agent_product="nvidia-nemo-relay",
            name="relay_test_trace",
            status=2,
        )
        svc = self._service_with_provider(total_items=1)
        svc.list_traces(
            space=self.space,
            user=self.user,
            query_params={
                "agent_product": "nvidia-nemo-relay",
                "page": 1,
                "limit": 1,
            },
            source_system_override="signoz",
        )
        relay.refresh_from_db()
        self.assertEqual(relay.status, 1)
        # 查询未命中 langfuse，langfuse Pending Agent 不受影响
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.status, 2)

    def test_other_product_pending_agent_is_not_promoted(self):
        """升级严格按 agent_product 隔离：查 codex 的数据只升级 codex 自身。"""
        other_type = AgentTypeConfig.objects.create(
            agent_name="codex",
            agent_product="codex",
            runtime_type="codex",
            category="BUILT_IN",
            setup_mode="AUTO",
            display_scope="ALL",
            status=1,
        )
        other = create_test_agent(
            space=self.space,
            agent_type=other_type,
            agent_product="codex",
            name="codex",
            status=2,
        )
        svc = self._service_with_provider(total_items=1)
        svc.list_traces(
            space=self.space,
            user=self.user,
            query_params={"agent_product": "codex", "page": 1, "limit": 1},
            source_system_override="signoz",
        )
        other.refresh_from_db()
        self.assertEqual(other.status, 1)
        # langfuse agent 不被别的产品的查询牵连
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.status, 2)

    def test_promotion_triggers_personal_diagnosis_sync(self):
        with patch(
            "apps.core.trace_query.service.sync_personal_diagnosis_after_commit"
        ) as mock_sync:
            svc = self._service_with_provider(total_items=1)
            svc.list_traces(
                space=self.space,
                user=self.user,
                query_params={
                    "agent_product": "langfuse",
                    "page": 1,
                    "limit": 1,
                },
                source_system_override="signoz",
            )
            self.agent.refresh_from_db()
            self.assertEqual(self.agent.status, 1)
            mock_sync.assert_called_once()
