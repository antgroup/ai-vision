"""Operational observations for one attempt, independent of TaskStats."""

from typing import Literal

from pydantic import AwareDatetime, BaseModel, NonNegativeFloat, NonNegativeInt, PositiveInt

from agentlens.domain.enums import DiagnoserMode

ProgressStage = Literal[
    "preparing",
    "trace_query",
    "selection",
    "pre_evaluate",
    "hydration",
    "projection",
    "evaluation",
    "recording",
    "finalizing",
]


class EvaluatorTiming(BaseModel, extra="forbid"):
    diagnoser_uuid: str
    mode: DiagnoserMode
    work_ms: NonNegativeInt
    active_ms: NonNegativeInt | None


class TaskProgress(BaseModel, extra="forbid"):
    attempt: PositiveInt
    sequence: PositiveInt
    updated_at: AwareDatetime
    completed_samples: NonNegativeInt
    total_samples: NonNegativeInt | None
    completed_checks: NonNegativeInt
    total_checks: NonNegativeInt | None
    recent_window_ms: PositiveInt
    samples_per_second: NonNegativeFloat
    checks_per_second: NonNegativeFloat
    elapsed_ms: NonNegativeInt
    stage: ProgressStage
    stage_ms: dict[ProgressStage, NonNegativeInt]
    cumulative_work_ms: NonNegativeInt
    evaluators: list[EvaluatorTiming]
