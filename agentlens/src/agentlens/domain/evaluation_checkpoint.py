"""Committed progress of one deterministic Task evaluation."""

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agentlens.domain.check_evidence import CheckExamples

CHECKPOINT_INTERVAL = 10


def checkpoint_digest(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


class EvaluationProgress(BaseModel):
    """Everything the Runner accumulates over completed input samples; no Trace content."""

    model_config = ConfigDict(extra="forbid")
    stats: dict[str, Any]
    owner_stats: dict[str, dict[str, Any]]
    # Pairs, because the Task-wide scope is an empty string and a poor JSON object key.
    check_examples: list[tuple[str, CheckExamples]]
    observed_window_ids: list[str] | None
    consecutive_failures: dict[str, int]


class EvaluationCheckpoint(BaseModel):
    """The first ``completed`` ordered inputs are final and their records are readable."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1] = 1
    task_uuid: str
    input_digest: str
    snapshot_digest: str
    attempt: int = Field(ge=1)
    completed: int = Field(gt=0, multiple_of=CHECKPOINT_INTERVAL)
    saved_records: int = Field(ge=0)
    progress: EvaluationProgress
