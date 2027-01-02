"""Read-side validation of persisted Task.progress snapshots for the task API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, TypeGuard

from agentlens.domain.enums import TaskStatus
from agentlens.domain.task_progress import PROGRESS_SCHEMA_VERSION

DEFAULT_PROGRESS_STALE_AFTER_SEC = 60.0


def _local_naive(value: datetime) -> datetime:
    return value.astimezone().replace(tzinfo=None) if value.tzinfo is not None else value


def _parse_local_datetime(value: Any) -> datetime | None:
    if isinstance(value, str) and value.strip():
        try:
            value = datetime.fromisoformat(value.strip())  # Python 3.11+ accepts a "Z" suffix.
        except ValueError:
            return None
    return _local_naive(value) if isinstance(value, datetime) else None


def _positive_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def normalize_task_progress(
    raw: Any,
    *,
    task_status: TaskStatus,
    task_attempt: int,
    stale_after_sec: float = DEFAULT_PROGRESS_STALE_AFTER_SEC,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Fence stored Task.progress to the current attempt and derive staleness.

    Field shapes are validated once, by the API schema (`TaskProgressOut`).
    """
    if task_status in (TaskStatus.PENDING, TaskStatus.DISPATCHED) or not isinstance(raw, dict):
        return None
    attempt = raw.get("attempt")
    started_at = _parse_local_datetime(raw.get("started_at"))
    updated_at = _parse_local_datetime(raw.get("updated_at"))
    if (
        raw.get("schema_version") != PROGRESS_SCHEMA_VERSION
        or not _positive_int(attempt)
        or attempt < task_attempt
        or started_at is None
        or updated_at is None
    ):
        return None
    age_sec = (_local_naive(now or datetime.now()) - updated_at).total_seconds()
    return {
        **raw,
        "started_at": started_at,
        "updated_at": updated_at,
        "stale": task_status == TaskStatus.RUNNING and age_sec > stale_after_sec,
        "stale_after_sec": round(float(stale_after_sec), 1),
    }
