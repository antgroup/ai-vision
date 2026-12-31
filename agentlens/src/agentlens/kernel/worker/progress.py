"""任务内计时，按固定频率从独立会话发布。网络调用和持久化均不占用计时锁。"""

from collections import defaultdict, deque
from contextvars import copy_context
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Event, Lock, Thread
from time import monotonic

from agentlens.domain.errors import Conflict
from agentlens.domain.task_progress import MAX_EVALUATORS, EvaluatorTiming, Stage, TaskProgress
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.logging import get_logger

PUBLISH_INTERVAL = 2.0
RATE_WINDOW = 30.0


@dataclass
class _Timing:
    name: str
    mode: str
    started: float | None = None
    seconds: float = 0
    completed: int = 0


class EvaluationProgress:
    def __init__(self, *, clock=monotonic):
        self._clock = clock
        self._lock = Lock()
        self._stop = Event()
        self._thread: Thread | None = None
        self._start = self._stage_start = clock()
        self._stage: Stage = "starting"
        self._stages: dict[Stage, float] = defaultdict(float)
        self._timings: dict[str, _Timing] = {}
        self._sequence = self._samples = self._checks = 0
        self._total: int | None = None
        self._per_sample = 0
        self._recent = deque([(self._start, 0, 0)], maxlen=32)

    def start(self, session_factory, uuid: str, worker: str, attempt: int) -> None:
        def publish():
            while not self._stop.is_set():
                try:
                    progress = self.snapshot(attempt)
                    with session_factory() as session:
                        if not TaskTable(session).publish_progress(uuid, worker, progress):
                            return
                except Conflict:
                    # Trace 写权限已过期，停止在后台发布。
                    return
                except Exception as exc:  # noqa: BLE001
                    # 进度不可用不影响任务结果，日志不包含查询参数和样本。
                    get_logger("runner").warning(
                        "runner.progress_unavailable", error_type=type(exc).__name__
                    )
                self._stop.wait(PUBLISH_INTERVAL)

        # 沿用 Runner 的 Trace 写入租约，跨线程不共享数据库会话。
        thread = Thread(
            target=copy_context().run, args=(publish,), name="evaluation-progress", daemon=True
        )
        try:
            thread.start()
        except RuntimeError:
            get_logger("runner").warning("runner.progress_thread_unavailable")
            return
        self._thread = thread

    def close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)

    def stage(self, stage: Stage):
        with self._lock:
            now = self._clock()
            self._stages[self._stage] += now - self._stage_start
            self._stage, self._stage_start = stage, now

    def plan(self, total: int, per_sample: int):
        with self._lock:
            self._total, self._per_sample = total, per_sample

    def evaluate(self, run, diagnoser, executor, trace):
        # 在线程池内计时，排队时间不归因到诊断器。
        with self._lock:
            timing = self._timings.setdefault(
                diagnoser.uuid, _Timing(diagnoser.name, diagnoser.mode)
            )
            started = timing.started = self._clock()
        try:
            return run(executor, trace)
        finally:
            with self._lock:
                timing.seconds += self._clock() - started
                timing.started = None
                timing.completed += 1
                self._checks += 1

    def complete_sample(self):
        with self._lock:
            self._samples += 1
            # 补齐预评估、跳过及无需进入线程池的检查，不能按写出的记录数量计算。
            self._checks = self._samples * self._per_sample

    def snapshot(self, attempt: int) -> TaskProgress:
        with self._lock:
            now = self._clock()
            self._sequence += 1
            self._recent.append((now, self._samples, self._checks))
            while len(self._recent) > 1 and self._recent[0][0] < now - RATE_WINDOW:
                self._recent.popleft()
            then, samples, checks = self._recent[0]
            duration = now - then
            stages = dict(self._stages)
            stages[self._stage] = stages.get(self._stage, 0) + now - self._stage_start
            timings = [
                EvaluatorTiming(
                    uuid=uuid,
                    name=t.name[:128],
                    mode=t.mode,
                    active=t.started is not None,
                    work_ms=round(
                        1000 * (t.seconds + (now - t.started if t.started is not None else 0))
                    ),
                    completed=t.completed,
                )
                for uuid, t in self._timings.items()
            ]
            timings.sort(key=lambda item: (item.active, item.work_ms), reverse=True)
            return TaskProgress(
                attempt=attempt,
                sequence=self._sequence,
                updated_at=datetime.now(UTC),
                stage=self._stage,
                elapsed_ms=round(1000 * (now - self._start)),
                stage_ms={key: round(1000 * value) for key, value in stages.items()},
                completed_samples=self._samples,
                total_samples=self._total,
                completed_checks=self._checks,
                total_checks=self._total * self._per_sample if self._total is not None else None,
                samples_per_second=round((self._samples - samples) / duration, 3)
                if duration
                else 0,
                checks_per_second=round((self._checks - checks) / duration, 3) if duration else 0,
                cumulative_work_ms=sum(item.work_ms for item in timings),
                evaluators=timings[:MAX_EVALUATORS],
            )
