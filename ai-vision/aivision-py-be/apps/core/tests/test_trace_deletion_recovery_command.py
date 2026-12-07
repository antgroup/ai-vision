import json
from datetime import timedelta
from io import StringIO
from unittest.mock import Mock, call, patch
from uuid import uuid4

from django.core.management import CommandError, call_command
from django.db import InterfaceError, OperationalError
from django.test import SimpleTestCase, TransactionTestCase
from django.utils import timezone

from apps.core.models import TraceDeletionCommand

COMMAND = "recover_native_trace_deletions"
MODULE = f"apps.core.management.commands.{COMMAND}"


class RecoverySweepTests(SimpleTestCase):
    @patch(f"{MODULE}.recover_native_trace_deletions")
    def test_once_retries_immediately_without_the_projector(self, recover):
        call_command(COMMAND, "--once", "--limit", "3", stdout=StringIO())
        recover.assert_called_once_with(limit=3)

    @patch(f"{MODULE}.recover_native_trace_deletions")
    @patch(f"{MODULE}.threading.Event")
    @patch(f"{MODULE}.signal.signal")
    def test_loop_recovers_again_after_database_failure(
        self, set_signal, make_event, recover
    ):
        event = Mock()
        event.is_set.side_effect = [False, False, False, True]
        make_event.return_value = event
        recover.side_effect = [
            OperationalError("private database credentials"),
            InterfaceError("closed database connection"),
            None,
        ]
        stderr = StringIO()

        call_command(COMMAND, "--interval", "0.2", stderr=stderr)

        self.assertEqual(
            recover.call_args_list,
            [
                call(limit=2, respect_backoff=True),
                call(limit=2, respect_backoff=True),
                call(limit=2, respect_backoff=True),
            ],
        )
        self.assertEqual(event.wait.call_args_list, [call(0.2), call(0.2), call(0.2)])
        self.assertEqual(set_signal.call_count, 4)
        self.assertIn("OperationalError", stderr.getvalue())
        self.assertIn("InterfaceError", stderr.getvalue())
        self.assertNotIn("private database credentials", stderr.getvalue())
        self.assertNotIn("closed database connection", stderr.getvalue())

    @patch(f"{MODULE}.recover_native_trace_deletions")
    def test_once_reports_database_failure(self, recover):
        recover.side_effect = OperationalError("private database credentials")
        with (
            patch(
                f"{MODULE}.close_old_connections",
                side_effect=InterfaceError("closed database connection"),
            ),
            self.assertRaisesMessage(
                CommandError, "Native Trace deletion recovery unavailable"
            ),
        ):
            call_command(COMMAND, "--once")


class RecoveryRequestTests(TransactionTestCase):
    """Run the standalone command without an outer test transaction during connection cleanup."""

    def setUp(self):
        fields = {
            "space_id_at_admission": 1,
            "agent_id_at_admission": 2,
            "actor_key_id": 3,
            "org_uuid": "fixture-org",
            "space_uuid": "fixture-space",
            "storage_url": "http://original-storage.test",
            "diagnosis_url": "http://original-diagnosis.test",
            "submitted_count": 1,
            "phase": TraceDeletionCommand.Phase.COMMITTED,
        }
        self.command = TraceDeletionCommand.objects.create(
            agent_uuid="fixture-agent", **fields
        )
        self.other = TraceDeletionCommand.objects.create(
            agent_uuid="other-agent", **fields
        )

    @patch(
        "apps.core.services.trace_deletion._storage", return_value={"phase": "complete"}
    )
    def test_request_id_touches_only_that_durable_command(self, storage):
        stdout = StringIO()

        call_command(
            COMMAND, "--request-id", self.command.request_id.hex, stdout=stdout
        )

        self.assertEqual(
            json.loads(stdout.getvalue()),
            {
                "request_id": self.command.request_id.hex,
                "phase": "complete",
            },
        )
        storage.assert_called_once_with(self.command, "finish")
        self.command.refresh_from_db()
        self.assertEqual(self.command.phase, TraceDeletionCommand.Phase.COMPLETE)
        self.other.refresh_from_db()
        self.assertEqual(self.other.phase, TraceDeletionCommand.Phase.COMMITTED)

    @patch("apps.core.services.trace_deletion._storage")
    def test_request_id_obeys_existing_driver_lease(self, storage):
        token = uuid4()
        driver_until = timezone.now() + timedelta(seconds=30)
        TraceDeletionCommand.objects.filter(pk=self.command.pk).update(
            driver_token=token,
            driver_until=driver_until,
        )

        with (
            patch(
                f"{MODULE}.close_old_connections",
                side_effect=InterfaceError("closed database connection"),
            ),
            self.assertRaisesMessage(CommandError, "committed (deletion_unavailable)"),
        ):
            call_command(COMMAND, "--request-id", self.command.request_id.hex)

        storage.assert_not_called()
        self.command.refresh_from_db()
        self.assertEqual(self.command.driver_token, token)
        self.assertEqual(self.command.driver_until, driver_until)

    @patch(f"{MODULE}.drive_native_trace_deletion")
    def test_unknown_request_id_does_not_drive_other_commands(self, drive):
        with self.assertRaisesMessage(
            CommandError, "Native Trace deletion request not found"
        ):
            call_command(COMMAND, "--request-id", "1" * 32)

        drive.assert_not_called()
