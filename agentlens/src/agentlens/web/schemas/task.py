from typing import Literal

from pydantic import BaseModel, Field

from agentlens.domain.enums import TaskStatus
from agentlens.domain.judge_usage import JudgeRequestSummary
from agentlens.domain.task_stats import TaskStats
from agentlens.web.schemas.common import LocalDateTime


class TaskUsageSummaryOut(BaseModel):
    """Known totals are null unless every attempted request reported them."""

    schema_version: int = 1
    attempt: int
    final: bool
    attempted_requests: int
    response_confirmed_attempts: int
    request_error_attempts: int
    usage_known_attempts: dict[str, int]
    known_token_totals: dict[str, int]
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


class TaskCancelIn(BaseModel):
    modifier: str | None = Field(default=None, max_length=64)


class TaskOut(BaseModel):
    uuid: str
    job_uuid: str
    status: TaskStatus
    worker: str | None
    scheduled_at: LocalDateTime
    started_at: LocalDateTime | None
    finished_at: LocalDateTime | None
    attempt: int
    msg: str
    stats: TaskStats | None = None
    source_data_deleted: bool = False
    judge_request_summary: JudgeRequestSummary | None = None
    judge_request_summary_state: Literal["not_enabled", "available", "unavailable"] = "not_enabled"
    definition_source: str = "legacy_current_definition"
    diagnoser_definitions: dict = {}
    cancel_requested_at: LocalDateTime | None = None
    cancel_acknowledged_at: LocalDateTime | None = None
    usage_summary: TaskUsageSummaryOut | None = None
    gmt_create: LocalDateTime
    gmt_modified: LocalDateTime
