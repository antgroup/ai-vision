from datetime import timedelta
from unittest.mock import Mock, patch

from django.test import TestCase
from django.utils import timezone

from apps.core.models import TraceDeletionCommand
from apps.core.services.trace_deletion import (
    TraceDeletionError,
    _post,
    recover_native_trace_deletions,
)


class TraceDeletionRetryPolicyTests(TestCase):
    def command(self, *, age_seconds, idle_seconds):
        command = TraceDeletionCommand.objects.create(
            space_id_at_admission=1,
            agent_id_at_admission=2,
            actor_key_id=3,
            org_uuid="org",
            space_uuid="space",
            agent_uuid="agent",
            storage_url="http://storage.test",
            diagnosis_url="http://diagnosis.test",
            submitted_count=1,
            phase=TraceDeletionCommand.Phase.COMMITTED,
        )
        now = timezone.now()
        TraceDeletionCommand.objects.filter(pk=command.pk).update(
            gmt_create=now - timedelta(seconds=age_seconds),
            gmt_modified=now - timedelta(seconds=idle_seconds),
        )
        return command

    def test_recent_failure_backs_off_without_starving_other_commands(self):
        stuck = self.command(age_seconds=500, idle_seconds=12)
        due = self.command(age_seconds=20, idle_seconds=5)
        with patch(
            "apps.core.services.trace_deletion.drive_native_trace_deletion"
        ) as drive:
            recover_native_trace_deletions(limit=1, respect_backoff=True)
            drive.assert_called_once_with(due.pk)

            TraceDeletionCommand.objects.filter(pk=stuck.pk).update(
                gmt_modified=timezone.now() - timedelta(seconds=36),
            )
            drive.reset_mock()
            recover_native_trace_deletions(limit=1, respect_backoff=True)
            drive.assert_called_once_with(stuck.pk)

    def test_config_error_alerts_with_safe_dependency_context(self):
        pending = self.command(age_seconds=20, idle_seconds=5)
        response = Mock(status_code=401)
        with patch(
            "apps.core.services.trace_deletion.requests.post", return_value=response
        ):
            with self.assertRaises(TraceDeletionError) as caught:
                _post(
                    "https://private.example.test/internal/trace-deletion/withdraw",
                    {},
                    {},
                )
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(caught.exception.code, "deletion_unavailable")
        self.assertNotIn("private.example.test", str(caught.exception))
        response.json.assert_not_called()

        with patch(
            "apps.core.services.trace_deletion.drive_native_trace_deletion",
            side_effect=caught.exception,
        ):
            with self.assertLogs("apps.core.services.trace_deletion", "ERROR") as logs:
                recover_native_trace_deletions(limit=1, respect_backoff=True)
        output = logs.output[0]
        self.assertIn(f"request={pending.request_id.hex}", output)
        self.assertIn("phase=committed", output)
        self.assertIn("upstream=AgentLens/withdraw/401", output)
        self.assertNotIn("private.example.test", output)
