"""Operational progress of a running Task attempt.

This is the persisted and public shape. It holds counts and durations only: no Trace
content, prompts, verdicts or scores. TaskStats remains the only source of results.
"""

from datetime import datetime
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt

ProgressStage = Literal[
    "preparing",
    "trace_query",
    "selection",
    "pre_evaluation",
    "trace_loading",
    "evaluation",
    "saving",
]
STAGE_ORDER: tuple[ProgressStage, ...] = get_args(ProgressStage)
MAX_PROGRESS_EVALUATORS = 20
MAX_EVALUATOR_NAME = 128
# The publisher writes every two seconds, also while a call is blocked. Several
# missed writes in a row mean the worker or its database connection has stopped.
STALE_AFTER_MS = 15_000


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)


class StageTiming(_Model):
    stage: ProgressStage
    wall_ms: NonNegativeInt


class SampleProgress(_Model):
    completed: NonNegativeInt
    # Unknown until the Trace query and the optional selector have finished.
    total: NonNegativeInt | None


class CheckProgress(_Model):
    """One check is one (Trace, Diagnoser) pair; skipped pairs count as completed."""

    completed: NonNegativeInt
    skipped: NonNegativeInt
    total: NonNegativeInt | None


class Throughput(_Model):
    window_ms: NonNegativeInt
    samples_per_minute: float = Field(ge=0)
    checks_per_minute: float = Field(ge=0)


class EvaluatorTiming(_Model):
    uuid: str = Field(min_length=1, max_length=64)
    name: str = Field(max_length=MAX_EVALUATOR_NAME)
    mode: Literal["rule", "llm"]
    completed: NonNegativeInt
    skipped: NonNegativeInt
    work_ms: NonNegativeInt
    # Age of the call in flight; null while this evaluator is idle.
    current_call_ms: NonNegativeInt | None


class Slowest(_Model):
    """Where most of the recent window went; evaluator_uuid only if one stands out."""

    stage: ProgressStage
    evaluator_uuid: str | None
    spent_ms: NonNegativeInt


class TaskProgress(_Model):
    attempt: PositiveInt
    sequence: PositiveInt
    updated_at: datetime
    stage: ProgressStage
    stage_ms: NonNegativeInt
    elapsed_ms: NonNegativeInt
    samples: SampleProgress
    checks: CheckProgress
    throughput: Throughput
    stages: list[StageTiming] = Field(max_length=len(STAGE_ORDER))
    # Sum over evaluators that overlap in time, so it can exceed elapsed_ms.
    cumulative_check_ms: NonNegativeInt
    evaluators: list[EvaluatorTiming] = Field(max_length=MAX_PROGRESS_EVALUATORS)
    evaluator_count: NonNegativeInt
    slowest: Slowest | None
