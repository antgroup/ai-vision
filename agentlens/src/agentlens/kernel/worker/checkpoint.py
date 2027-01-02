"""Recovery points for frozen, deterministic Rule batches. No sample bodies are stored."""

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from itertools import groupby
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agentlens.domain.check_evidence import CheckExamples
from agentlens.domain.task import Task
from agentlens.domain.task_stats import TaskStats
from agentlens.domain.trace_source import NativeTraceSource
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore

BATCH_SIZE = 10
_VERIFY_BATCHES = 10


def _encode(value: object) -> dict:
    if isinstance(value, bytes):
        return {"bytes": value.hex()}
    if isinstance(value, datetime | Decimal):
        return {type(value).__name__: str(value)}
    raise ValueError("unsupported checkpoint input")


def fingerprint(value: object) -> str:
    data = json.dumps(value, default=_encode, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _span_digest(rows: Sequence[dict]) -> str:
    # Hydration has no SQL ORDER BY. Preserve duplicates but don't mistake the
    # physical row order for the (separately bound) ordered list of samples.
    return fingerprint(sorted(fingerprint(row) for row in rows))


class _SavedBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    attempt: int = Field(gt=0)
    count: int = Field(ge=0)
    record_digest: str


class Progress(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    counters: TaskStats
    examples: dict[str, CheckExamples]
    observed: list[str] | None


class _Checkpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1] = 1
    binding: str
    batches: list[_SavedBatch]
    progress: Progress


class Checkpoints:
    def __init__(
        self,
        task: Task,
        *,
        worker: str,
        tasks: TaskTable,
        records: DiagnosisRecordStore,
        keys: Sequence[str],
        phase_one: dict[str, list[dict]],
        sources: dict[str, NativeTraceSource],
        read_batch: Callable[[Sequence[str]], list[dict]],
    ):
        self.task = task
        self.worker = worker
        self.tasks = tasks
        self.records = records
        self.keys = keys
        # Bind future samples too. Hash one batch at a time rather than retaining
        # all hydrated spans or relying on a Trace ID to identify mutable inputs.
        self._inputs = [
            _span_digest(read_batch(keys[i : i + BATCH_SIZE]))
            for i in range(0, len(keys), BATCH_SIZE)
        ]
        self._binding = fingerprint(
            [
                task.uuid,
                task.job_uuid,
                task.scheduled_at,
                task.execution_snapshot,
                keys,
                {key: _span_digest(rows) for key, rows in phase_one.items()},
                {k: asdict(v) for k, v in sources.items()},
                self._inputs,
            ]
        )
        self._previous: dict | None = None
        self._batches: list[_SavedBatch] = []

    @property
    def completed(self) -> int:
        return BATCH_SIZE * len(self._batches)

    @property
    def saved(self) -> int:
        return sum(batch.count for batch in self._batches)

    def restore(self, previous: dict, record_ids: Callable[[Sequence[str]], list[str]]) -> Progress:
        try:
            data = previous["data"]
            if previous["digest"] != fingerprint(data):
                raise ValueError
            checkpoint = _Checkpoint.model_validate_json(json.dumps(data))
        except (KeyError, TypeError, ValueError):
            raise ValueError("invalid evaluation checkpoint") from None
        if checkpoint.binding != self._binding or not 0 < len(
            checkpoint.batches
        ) * BATCH_SIZE <= len(self.keys):
            raise ValueError("evaluation checkpoint does not match frozen inputs")
        last_attempt = 0
        for start in range(0, len(checkpoint.batches), _VERIFY_BATCHES):
            window = checkpoint.batches[start : start + _VERIFY_BATCHES]
            for attempt, entries in groupby(
                enumerate(window, start), key=lambda pair: pair[1].attempt
            ):
                if not last_attempt <= attempt < self.task.attempt:
                    raise ValueError("invalid checkpoint producer")
                last_attempt = attempt
                proofs = [
                    (batch, record_ids(self.keys[i * BATCH_SIZE : (i + 1) * BATCH_SIZE]))
                    for i, batch in entries
                    if batch.count
                ]
                if proofs:
                    self._verify_records(attempt, proofs)
        self._batches = checkpoint.batches
        self._previous = previous
        return checkpoint.progress

    def _verify_records(self, attempt: int, proofs: list[tuple[_SavedBatch, list[str]]]) -> None:
        # Share bounded reads across adjacent checkpoints from the same producer.
        # A missing record in one batch cannot be offset by an extra in another.
        visible = self.records.checkpoint_records(
            task_uuid=self.task.uuid,
            job_uuid=self.task.job_uuid,
            attempt=attempt,
            record_ids=[uuid for _, ids in proofs for uuid in ids],
        )
        for batch, ids in proofs:
            found = visible.intersection(ids)
            if len(found) != batch.count or fingerprint(sorted(found)) != batch.record_digest:
                raise ValueError("checkpoint diagnosis records no longer available")

    def check_inputs(self, offset: int, spans: list[dict]) -> None:
        if offset != self.completed or _span_digest(spans) != self._inputs[offset // BATCH_SIZE]:
            raise ValueError("evaluation inputs changed while processing")

    def commit(self, progress: Progress, saved: list[str]) -> bool:
        self.records.confirm_checkpoint_records(
            task_uuid=self.task.uuid,
            job_uuid=self.task.job_uuid,
            attempt=self.task.attempt,
            record_ids=saved,
        )
        proof = _SavedBatch(
            attempt=self.task.attempt, count=len(saved), record_digest=fingerprint(sorted(saved))
        )
        data = _Checkpoint(
            binding=self._binding, batches=[*self._batches, proof], progress=progress
        ).model_dump(mode="json")
        document = {"data": data, "digest": fingerprint(data)}
        if not self.tasks.commit_checkpoint(
            self.task, worker=self.worker, previous=self._previous, checkpoint=document
        ):
            return False
        self._previous = document
        self._batches.append(proof)
        return True
