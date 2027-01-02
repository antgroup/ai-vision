"""Operational observations for one running attempt, independent of TaskStats."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator

Stage = Literal["prepare", "traces", "select", "precheck", "evaluate", "write", "finish"]
MAX_TIMINGS = 5
WINDOW_SECONDS = 30


class EvaluatorTiming(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    uuid: str = Field(min_length=1, max_length=128)
    name: str = Field(max_length=128)
    mode: Literal["rule", "llm"]
    work_ms: NonNegativeInt
    active_ms: NonNegativeInt | None


class AttemptProgress(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[1] = 1
    attempt: PositiveInt
    sequence: PositiveInt
    updated_at_ms: PositiveInt
    elapsed_ms: NonNegativeInt
    stage: Stage
    stage_ms: dict[Stage, NonNegativeInt]
    samples_done: NonNegativeInt
    samples_total: NonNegativeInt | None
    recent_samples_per_second: float = Field(ge=0, allow_inf_nan=False)
    checks_done: NonNegativeInt
    checks_skipped: NonNegativeInt
    checks_total: NonNegativeInt | None
    evaluator_work_ms: NonNegativeInt
    evaluators: list[EvaluatorTiming] = Field(max_length=MAX_TIMINGS)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.stage not in self.stage_ms:
            raise ValueError("missing active stage")
        if (self.samples_total is None) != (self.checks_total is None):
            raise ValueError("incomplete selection")
        if self.samples_done > (self.samples_total or 0):
            raise ValueError("too many samples")
        if self.checks_done + self.checks_skipped > (self.checks_total or 0):
            raise ValueError("too many checks")
        return self
