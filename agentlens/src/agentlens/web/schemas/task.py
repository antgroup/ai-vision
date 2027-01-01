from typing import Literal

from pydantic import BaseModel

from agentlens.domain.enums import TaskStatus
from agentlens.domain.judge_usage import JudgeRequestSummary
from agentlens.domain.task_stats import TaskStats
from agentlens.web.schemas.common import LocalDateTime


class JudgeUsageOut(BaseModel):
    attempts: int
    finished_attempts: int
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    usage_known_attempts: dict[str, int]
    known_token_totals: dict[str, int]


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
    judge_usage: JudgeUsageOut | None = None
    definition_source: str = "legacy_current_definition"
    diagnoser_definitions: dict = {}
    gmt_create: LocalDateTime
    gmt_modified: LocalDateTime
