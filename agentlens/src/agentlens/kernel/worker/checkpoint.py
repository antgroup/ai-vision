"""Private recovery state for fixed, ordered Rule evaluations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt

from agentlens.diagnoser.definitions.specialists import SPECIALIST_EXECUTORS
from agentlens.diagnoser.executors.rule.builtin.registry import BuiltinRuleRegistry
from agentlens.diagnoser.registry import is_python_rule
from agentlens.domain.check_evidence import CheckExamples
from agentlens.domain.diagnoser import Diagnoser
from agentlens.domain.enums import DiagnoserMode
from agentlens.domain.specialist_policy import canonical_digest
from agentlens.domain.task import EVALUATION_BATCH_SIZE, Task
from agentlens.domain.task_stats import canonical_task_stats
from agentlens.domain.trace_source import NativeTraceSource

if TYPE_CHECKING:
    from agentlens.domain.diagnosis_record import DiagnosisRecord
    from agentlens.kernel.worker.runner import _RunAcc
    from agentlens.service.datasource.selector import SelectedTargetMetadata
    from agentlens.service.diagnosis_record_store import DiagnosisRecordStore


def deterministic_rules(diagnosers: list[Diagnoser]) -> bool:
    """Only code-owned Rule implementations, including version-checked copies."""
    if not diagnosers or len({d.uuid for d in diagnosers}) != len(diagnosers):
        return False
    for d in diagnosers:
        if d.mode != DiagnoserMode.RULE or is_python_rule(d.type, d.mode, d.spec):
            return False
        key = d.spec.get("executor")
        if not isinstance(key, str):
            return False
        if BuiltinRuleRegistry.get(key) is None and key not in SPECIALIST_EXECUTORS:
            return False
    return True


def _task_digest(task: Task) -> str:
    return canonical_digest(
        [task.uuid, task.job_uuid, task.scheduled_at.isoformat(), task.execution_snapshot]
    )


def _batch_digest(batch: list[str], grouped: dict[str, list[dict]], hydrated: list[str]) -> str:
    # Hydration SQL has no row order. Bind the multiset of spans for each ordered target.
    # A lightweight-only target differs from a requested Trace with no returned spans.
    return canonical_digest(
        [
            sorted(canonical_digest(row) for row in grouped.get(key, []))
            if key in hydrated
            else None
            for key in batch
        ]
    )


class _Prefix(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1] = 1
    task_uuid: str
    attempt: int = Field(gt=0)
    task_digest: str
    inputs_digest: str
    spans_digest: str
    records_digest: str
    phase1_only: list[NonNegativeInt]
    completed: int = Field(gt=0, multiple_of=EVALUATION_BATCH_SIZE)
    saved_records: NonNegativeInt
    stats: dict
    examples: CheckExamples
    observed: list[NonNegativeInt]

    def restore_stats(self, definitions: dict, total: int) -> dict:
        stats = canonical_task_stats({**self.stats, "diagnoser_definitions": definitions})
        if stats is None or stats["source"]["total"] != total:
            raise ValueError
        for uuid, definition in definitions.items():
            for metric in definition["metrics"]:
                counters = stats["diagnosers"][uuid][metric["name"]]
                if counters["total"] + counters.get("skipped", 0) != self.completed:
                    raise ValueError
        return stats


def validate_checkpoint_task(task: Task) -> None:
    """Reject a different Task or snapshot before resolving any execution resources."""
    raw = getattr(task, "evaluation_checkpoint", None)
    if raw is None:
        return
    if (
        not isinstance(raw, dict)
        or raw.get("version") != 1
        or raw.get("task_uuid") != task.uuid
        or not task.execution_snapshot
        or raw.get("task_digest") != _task_digest(task)
    ):
        raise ValueError("evaluation checkpoint Task or snapshot mismatch")


class EvaluationCheckpoints:
    def __init__(
        self,
        task: Task,
        keys: list[str],
        rows: dict[str, list[dict]],
        metadata: dict[str, SelectedTargetMetadata],
        sources: dict[str, NativeTraceSource],
        acc: _RunAcc,
        *,
        org_id: str | None,
    ) -> None:
        self.task = task
        self.keys = keys
        self.positions = {key: i for i, key in enumerate(keys)}
        self.acc = acc
        self.task_digest = _task_digest(task)
        self.inputs_digest = canonical_digest(
            [
                org_id,
                keys,
                rows,
                {k: asdict(v) for k, v in metadata.items()},
                {k: asdict(v) for k, v in sources.items()},
                acc.stats.get("selector"),
            ]
        )
        self._batch_digests: list[str] = []
        self.records_digest = ""
        self.phase1_only: list[int] = []
        self.completed = 0
        self.saved_records = 0

    def _read_prefix(self, raw: dict | None) -> _Prefix:
        try:
            if raw is None:
                raise ValueError
            payload = raw.copy()
            checksum = payload.pop("checksum")
            if checksum != canonical_digest(payload):
                raise ValueError
            state = _Prefix.model_validate(payload)
            definitions = self.acc.stats["diagnoser_definitions"]
            if (
                state.attempt >= self.task.attempt
                or state.completed > len(self.keys)
                or state.inputs_digest != self.inputs_digest
                or state.saved_records > state.completed * len(definitions)
                or any(i >= len(self.keys) for i in state.phase1_only)
            ):
                raise ValueError
            return state
        except (ValueError, KeyError, TypeError):
            # Never expose rejected JSON through the Task message or Runner log.
            raise ValueError("invalid evaluation checkpoint or changed inputs") from None

    def _include_records(self, versions: dict[str, dict[str, int]]) -> None:
        if versions:
            self.records_digest = canonical_digest([self.records_digest, versions])

    def _verify_retention(self, state: _Prefix, store: DiagnosisRecordStore) -> None:
        if not state.saved_records:
            return
        if self.task.execution_snapshot is None:
            raise ValueError("evaluation checkpoint Task or snapshot mismatch")
        versions = store.retained_record_versions(
            task_uuid=self.task.uuid,
            job_uuid=self.task.job_uuid,
            space_uuid=self.task.execution_snapshot["job"]["space_uuid"],
        )
        # Ignore any physical tail exported before an interrupted commit. Older attempts
        # cannot stand in for missing committed versions, even with the same record UUID.
        for start in range(0, state.completed, EVALUATION_BATCH_SIZE):
            batch = self.keys[start : start + EVALUATION_BATCH_SIZE]
            self._include_records({key: versions[key] for key in batch if key in versions})
        if self.records_digest != state.records_digest:
            raise ValueError("evaluation checkpoint records expired or changed")

    def prepare(
        self,
        hydrate: Callable[[list[str]], dict[str, list[dict]]],
        plans: dict | None,
        store: DiagnosisRecordStore,
    ) -> None:
        """Bind the whole input, including the unevaluated suffix, in bounded reads."""
        state = None
        if plans is not None:
            self.phase1_only = [
                i for i, key in enumerate(self.keys) if not plans[key]["evaluate_diagnoser_uuids"]
            ]
        else:
            state = self._read_prefix(self.task.evaluation_checkpoint)
            self.phase1_only = state.phase1_only

        omitted = set(self.phase1_only)
        for start in range(0, len(self.keys), EVALUATION_BATCH_SIZE):
            batch = self.keys[start : start + EVALUATION_BATCH_SIZE]
            full = [key for i, key in enumerate(batch, start) if i not in omitted]
            self._batch_digests.append(_batch_digest(batch, hydrate(full), full))
        self.spans_digest = canonical_digest(self._batch_digests)
        if state is None:
            return
        if self.spans_digest != state.spans_digest:
            raise ValueError("evaluation checkpoint Trace content changed")
        self._verify_retention(state, store)

        try:
            stats = state.restore_stats(self.acc.stats["diagnoser_definitions"], len(self.keys))
            prefix = self.keys[: state.completed]
            for entry in (*state.examples.skipped, *state.examples.evaluated):
                if not entry.trace_id.isdecimal():
                    raise ValueError
                entry.trace_id = prefix[int(entry.trace_id)]
            observed = {prefix[i] for i in state.observed}
        except (ValueError, KeyError, IndexError, TypeError):
            raise ValueError("invalid evaluation checkpoint statistics") from None

        self.completed = state.completed
        self.saved_records = state.saved_records
        self.acc.stats = stats
        self.acc.check_examples[""] = state.examples
        if self.acc.observed_window_ids is not None:
            self.acc.observed_window_ids = observed

    def verify_batch(
        self, batch: list[str], grouped: dict[str, list[dict]], hydrated: list[str]
    ) -> None:
        expected = self._batch_digests[self.completed // EVALUATION_BATCH_SIZE]
        if _batch_digest(batch, grouped, hydrated) != expected:
            raise ValueError("evaluation checkpoint input changed during execution")

    def advance(self, records: list[DiagnosisRecord], saved_records: int) -> dict:
        versions: dict[str, dict[str, int]] = {}
        for record in records:
            versions.setdefault(record.target_id, {})[record.uuid] = self.task.attempt
        self._include_records(versions)
        self.completed += EVALUATION_BATCH_SIZE
        # Positions are meaningful only under the verified ordered-input digest. Do not
        # retain Trace identifiers, raw examples or copies of the frozen definitions.
        examples = self.acc.check_examples.get("", CheckExamples()).model_copy(deep=True)
        for entry in (*examples.skipped, *examples.evaluated):
            entry.trace_id = str(self.positions[entry.trace_id])
        state = _Prefix(
            task_uuid=self.task.uuid,
            attempt=self.task.attempt,
            task_digest=self.task_digest,
            inputs_digest=self.inputs_digest,
            spans_digest=self.spans_digest,
            records_digest=self.records_digest,
            phase1_only=self.phase1_only,
            completed=self.completed,
            saved_records=saved_records,
            stats={k: v for k, v in self.acc.stats.items() if k != "diagnoser_definitions"},
            examples=examples,
            observed=sorted(self.positions[k] for k in self.acc.observed_window_ids or ()),
        ).model_dump()
        state["checksum"] = canonical_digest(state)
        return state
