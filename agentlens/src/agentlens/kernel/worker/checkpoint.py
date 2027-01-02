"""确定性规则的输入身份和前缀统计，不保存原始 Span 或诊断记录。"""

import hashlib
import json
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agentlens.diagnoser.executors.rule.builtin.base import BuiltinRuleExecutor
from agentlens.domain.check_evidence import CheckExamples
from agentlens.domain.task_stats import canonical_task_stats

CHECKPOINT_SIZE = 10


def _sql_value(value):
    if isinstance(value, date | Decimal | bytes):
        return [type(value).__name__, str(value)]
    raise TypeError("unsupported evaluation input type")


def _digest(value) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=_sql_value)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _spans_digest(rows):
    # 批量查询不保证物理行顺序。逐行计算摘要，保留重复行的次数。
    return _digest(sorted(_digest(row) for row in rows))


class _Progress(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: Literal[1] = 1
    identity: str
    attempt: int = Field(gt=0)
    completed: int = Field(gt=0, multiple_of=CHECKPOINT_SIZE)
    saved_records: int = Field(ge=0)
    stats: dict
    examples: CheckExamples | None
    observed: list[str] | None


class CheckpointPlan:
    @classmethod
    def prepare(cls, task, prepared, selector, keys, rows, native_sources, hydrate):
        eligible = (
            getattr(task, "execution_snapshot", None)
            and task.execution_snapshot.get("execution_policy") is None
            and selector is None
            and len(keys) >= CHECKPOINT_SIZE
            and prepared
            and all(isinstance(item["executor"], BuiltinRuleExecutor) for item in prepared)
        )
        if not eligible:
            if getattr(task, "evaluation_checkpoint", None) is not None:
                raise ValueError("incompatible evaluation checkpoint")
            return None
        return cls(task, keys, rows, native_sources, hydrate)

    def __init__(self, task, keys, rows, native_sources, hydrate):
        if len(set(keys)) != len(keys) or task.execution_snapshot["job"]["uuid"] != task.job_uuid:
            raise ValueError("invalid evaluation checkpoint inputs")
        # 预读整个有序输入，包括尚未执行的后缀。只在进程内保存每批摘要。
        self.batches = [
            _spans_digest(hydrate(keys[i : i + CHECKPOINT_SIZE]))
            for i in range(0, len(keys), CHECKPOINT_SIZE)
        ]
        self.identity = _digest(
            [
                task.uuid,
                task.job_uuid,
                task.scheduled_at,
                task.execution_snapshot,
                keys,
                _spans_digest(rows),
                self.batches,
                {key: asdict(source) for key, source in native_sources.items()},
            ]
        )

    def verify_batch(self, offset, spans):
        if _spans_digest(spans) != self.batches[offset // CHECKPOINT_SIZE]:
            raise ValueError("evaluation inputs changed during execution")

    @staticmethod
    def _validate_counts(stats, definitions, completed):
        for key, definition in definitions.items():
            for metric in definition["metrics"]:
                counters = stats["diagnosers"][key][metric["name"]]
                if counters["total"] + counters.get("skipped", 0) != completed:
                    raise ValueError

    def restore(self, task, acc) -> tuple[int, int]:
        previous = task.evaluation_checkpoint
        if previous is None:
            return 0, 0
        try:
            data = dict(previous)
            checksum = data.pop("checksum")
            if checksum != _digest(data):
                raise ValueError
            state = _Progress.model_validate(data)
            definitions = acc.stats["diagnoser_definitions"]
            stats = canonical_task_stats({**state.stats, "diagnoser_definitions": definitions})
            total = acc.stats["source"]["total"]
            if (
                state.identity != self.identity
                or state.attempt >= task.attempt
                or state.completed > total
                or stats is None
                or stats["source"].get("total") != total
                or state.saved_records > state.completed * len(definitions)
            ):
                raise ValueError
            self._validate_counts(stats, definitions, state.completed)
        except (TypeError, ValueError, KeyError):
            # 校验错误可能携带持久化值，不能直接写入任务消息或日志。
            raise ValueError("invalid or mismatched evaluation checkpoint") from None
        acc.stats = stats
        if state.examples is not None:
            acc.check_examples[""] = state.examples
        acc.observed_window_ids = set(state.observed) if state.observed is not None else None
        return state.completed, state.saved_records

    def progress(self, task, acc, completed, saved_records) -> dict:
        # 窗口 Runner 只按任务汇总，定义从冻结快照恢复，不重复保存。
        state = _Progress(
            identity=self.identity,
            attempt=task.attempt,
            completed=completed,
            saved_records=saved_records,
            stats={
                key: value for key, value in acc.stats.items() if key != "diagnoser_definitions"
            },
            examples=acc.check_examples.get(""),
            observed=sorted(acc.observed_window_ids)
            if acc.observed_window_ids is not None
            else None,
        ).model_dump(mode="json")
        return {**state, "checksum": _digest(state)}
