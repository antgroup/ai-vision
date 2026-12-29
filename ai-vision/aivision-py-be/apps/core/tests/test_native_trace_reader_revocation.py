"""Exercise real space membership on repeated body and attachment requests."""

from unittest.mock import Mock, patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import AgentTypeConfig, Space
from apps.core.tests.helpers import (
    create_local_user,
    create_test_agent,
    create_test_space_member,
)
from apps.core.trace_query.signoz.provider import SignozTraceProvider


class NativeTraceReaderRevocationTests(TestCase):
    def setUp(self):
        owner = create_local_user("trace-owner")
        member = create_local_user("trace-developer")
        outsider = create_local_user("trace-outsider")
        space = Space.objects.create(
            name="Reader access", type=2, scope=1, creator=owner, owner=owner
        )
        create_test_space_member(space=space, user=owner, role=1)
        self.membership = create_test_space_member(space=space, user=member, role=2)
        kind = AgentTypeConfig.objects.create(
            agent_name="reader-access", agent_product="reader-access", status=1
        )
        agent = create_test_agent(
            space=space,
            agent_type=kind,
            agent_product=kind.agent_product,
            status=1,
            name="Reader access",
        )
        self.owner, self.member, self.outsider = APIClient(), APIClient(), APIClient()
        for client, user in (
            (self.owner, owner),
            (self.member, member),
            (self.outsider, outsider),
        ):
            client.force_authenticate(user)

        trace_id = "8" * 32
        self.span_id = "0000000000000001"
        self.trace = f"/api/v1/spaces/{space.uuid}/signoz/trace/{trace_id}"
        self.params = {
            "agent_uuid": str(agent.uuid),
            "agent_product": kind.agent_product,
        }
        self.attachment = "a" * 64
        self.download = (
            f"/api/v1/trace-attachments/{self.attachment}/content"
            f"?space_id={space.uuid}&agent_uuid={agent.uuid}"
        )
        # Keep the real query service, Agent binding and provider scope checks.
        # Only replace the external SigNoz client and media transport.
        self.backend = Mock(endpoint="http://signoz.invalid", headers={})
        self.backend.post.return_value = {
            "spans": [
                {
                    "trace_id": trace_id,
                    "span_id": self.span_id,
                    "resource_attributes": {
                        "aivision.space.id": str(space.uuid),
                        "aivision.agent.id": str(agent.uuid),
                    },
                    "attributes": {"text": "span body"},
                    "payload": {"type": "aivision_attachment", "id": self.attachment},
                }
            ]
        }
        self.context = self.enterContext(
            patch.object(
                SignozTraceProvider, "_context", return_value=(self.backend, {})
            )
        )
        self.fetch = self.enterContext(
            patch("apps.core.views.trace_attachment.requests.get")
        )
        upstream = self.fetch.return_value.__enter__.return_value
        upstream.status_code = 200
        upstream.headers = {"Content-Type": "application/octet-stream"}
        upstream.iter_content.return_value = [b"attachment bytes"]

    def check_revocation(self, read, expected, denied_status):
        def allowed(client):
            response = read(client)
            self.assertEqual(response.status_code, 200)
            self.assertIn(expected, response.content)

        def denied(client):
            self.context.reset_mock()
            self.backend.post.reset_mock()
            self.fetch.reset_mock()
            response = read(client)
            self.assertEqual(response.status_code, denied_status)
            if denied_status == 400:
                self.assertEqual(response.json()["code"], 3002)
                self.assertIsNone(response.json()["data"])
            self.assertNotIn(self.attachment.encode(), response.content)
            self.assertNotIn(expected, response.content)
            self.context.assert_not_called()
            self.backend.post.assert_not_called()
            self.fetch.assert_not_called()

        allowed(self.owner)
        allowed(self.member)
        denied(self.outsider)
        self.membership.gmt_deleted = timezone.now()
        self.membership.save(update_fields=["gmt_deleted"])
        # Replay the same URL and IDs with the same authenticated API client.
        denied(self.member)
        allowed(self.owner)

    def test_direct_span_batch_denies_revoked_reader_before_dispatch(self):
        def read(client):
            return client.post(
                f"{self.trace}/spans/list?lookup=direct&media_view=1",
                {**self.params, "spanIds": [self.span_id]},
                format="json",
            )

        self.check_revocation(read, b"span body", 400)
        self.assertEqual(
            self.backend.post.call_args.args[0],
            "/api/v1/ai-vision/spans/batch?media_view=1",
        )

    def test_span_detail_denies_revoked_reader_before_dispatch(self):
        url = f"{self.trace}/span/{self.span_id}/detail"
        params = {**self.params, "lookup": "direct", "media_view": "1"}
        self.check_revocation(lambda client: client.get(url, params), b"span body", 400)

    def test_saved_attachment_link_denies_revoked_reader_before_download(self):
        self.check_revocation(
            lambda client: client.get(self.download), b"attachment bytes", 404
        )

    def test_role_downgrade_keeps_text_and_hides_media_from_one_reader(self):
        url = f"{self.trace}/span/{self.span_id}/detail"
        params = {**self.params, "lookup": "direct", "media_view": "1"}
        initial = self.member.get(url, params)
        self.assertIn(b"aivision_attachment", initial.content)
        self.membership.role = 3
        self.membership.save(update_fields=["role"])
        limited = self.member.get(url, params)
        self.assertEqual(limited.status_code, 200)
        self.assertIn(b"span body", limited.content)
        self.assertNotIn(self.attachment.encode(), limited.content)
        self.assertNotIn(b"aivision_attachment", limited.content)
        self.assertIn(b"aivision_media_error", limited.content)
        self.assertEqual(self.member.get(self.download).status_code, 403)
        self.fetch.assert_not_called()
        self.assertIn(b"aivision_attachment", self.owner.get(url, params).content)
