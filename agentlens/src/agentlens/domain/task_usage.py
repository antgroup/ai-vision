"""Task model usage. Report a total only when every request supplied the field."""

from __future__ import annotations

from typing import Any

TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens")


class TaskUsageAccumulator:
    """Accumulate settled responses across Worker attempts under the Task row lock."""

    def __init__(self, attempt: int, summary: dict | None = None) -> None:
        self._attempt = attempt
        self._confirmed = summary["response_confirmed_attempts"] if summary else 0
        self._errors = summary["request_error_attempts"] if summary else 0
        self._known = (
            dict(summary["usage_known_attempts"]) if summary else dict.fromkeys(TOKEN_FIELDS, 0)
        )
        self._totals = (
            dict(summary["known_token_totals"]) if summary else dict.fromkeys(TOKEN_FIELDS, 0)
        )

    def observe(self, observation: Any) -> None:
        if observation.outcome == "response":
            self._confirmed += 1
        else:
            self._errors += 1
        usage = observation.usage
        for name in usage.known_fields:
            self._known[name] += 1
            self._totals[name] += getattr(usage, name)

    def snapshot(self, *, final: bool, in_flight: int = 0) -> dict[str, Any]:
        attempted = self._confirmed + self._errors + in_flight
        summary: dict[str, Any] = {
            "schema_version": 1,
            "attempt": self._attempt,
            "final": final,
            "attempted_requests": attempted,
            "response_confirmed_attempts": self._confirmed,
            "request_error_attempts": self._errors,
            "usage_known_attempts": dict(self._known),
            "known_token_totals": dict(self._totals),
        }
        for name in TOKEN_FIELDS:
            complete = attempted > 0 and self._known[name] == attempted
            summary[name] = self._totals[name] if complete else None
        return summary
