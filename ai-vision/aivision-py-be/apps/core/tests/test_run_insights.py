"""Insight worker retries without logging model or Trace payloads."""

import signal
import threading
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError
from django.test import SimpleTestCase

from apps.core.management.commands import run_insights


class InsightWorkerTests(SimpleTestCase):
    def setUp(self):
        self.stderr = StringIO()
        self.stdout = StringIO()

    def run_worker(self, **options):
        call_command("run_insights", stdout=self.stdout, stderr=self.stderr, **options)

    def test_once_checks_for_one_job_even_when_more_could_be_due(self):
        for processed in (True, False):
            with (
                self.subTest(processed=processed),
                patch.object(
                    run_insights, "run_next", return_value=processed
                ) as next_job,
            ):
                self.run_worker(once=True)
                next_job.assert_called_once_with()

    def test_once_failure_is_sanitized_and_returns_an_error(self):
        with patch.object(run_insights, "run_next", side_effect=RuntimeError("secret")):
            with self.assertRaisesMessage(
                CommandError, "Insight worker unavailable"
            ) as failure:
                self.run_worker(once=True)
        self.assertNotIn(
            "secret",
            str(failure.exception) + self.stderr.getvalue() + self.stdout.getvalue(),
        )

    def test_failures_back_off_ready_jobs_drain_and_idle_wait_is_interruptible(self):
        stop = threading.Event()
        prior = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
        delays = []

        def wait(delay):
            delays.append(delay)
            if len(delays) == 5:
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

        results = [
            OperationalError("secret"),
            RuntimeError("secret"),
            True,
            True,
            False,
            OperationalError("secret"),
            False,
        ]
        with (
            patch.object(run_insights.threading, "Event", return_value=stop),
            patch.object(stop, "wait", side_effect=wait),
            patch.object(run_insights, "run_next", side_effect=results) as next_job,
        ):
            self.run_worker()
        self.assertEqual(next_job.call_count, len(results))
        self.assertEqual(delays, [5, 10, 5, 5, 5])
        self.assertNotIn("secret", self.stderr.getvalue() + self.stdout.getvalue())
        self.assertEqual({s: signal.getsignal(s) for s in prior}, prior)
