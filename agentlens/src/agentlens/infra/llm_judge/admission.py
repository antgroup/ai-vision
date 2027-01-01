"""按模型连接协调同一进程内的 Judge 尝试，不保存请求内容或凭证。"""

from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from threading import Condition, Event, Lock
from time import monotonic, time

# 诊断池有八个线程。计入排队、重试退避和记账，单个连接仍须给其他连接留出线程。
_MAX_CALLS = 6
_MAX_IN_FLIGHT = 4
_MAX_WAIT = 30.0


class AdmissionError(RuntimeError):
    """本地拒绝，不属于一次 HTTP 尝试。"""


def _retry_after(header: str | None) -> float:
    value = (header or "").strip()
    if value.isascii() and value.isdigit() and len(value) <= 10:
        return max(1, int(value))
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is not None:
            return max(1.0, date.timestamp() - time())
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return 1.0


class ConnectionGate:
    def __init__(self) -> None:
        self.calls = 0
        self.changed = Condition()
        self.waiters: deque[object] = deque()
        self.active = 0
        self.limit = _MAX_IN_FLIGHT
        self.cooldown = 0.0
        self.generation = 0
        self.successes = 0

    @contextmanager
    def slot(self, closed: Event) -> Iterator[int]:
        waiter = object()
        deadline = monotonic() + _MAX_WAIT
        with self.changed:
            self.waiters.append(waiter)
            try:
                while True:
                    if closed.is_set():
                        raise AdmissionError("judge closed while waiting")
                    now = monotonic()
                    remaining = deadline - now
                    if remaining <= 0:
                        raise AdmissionError("judge connection queue timed out")
                    delay = self.cooldown - now
                    if self.waiters[0] is waiter and self.active < self.limit and delay <= 0:
                        break
                    self.changed.wait(min(delay, remaining) if delay > 0 else remaining)
            finally:
                # 超时、关闭或等待被打断时，下一位不能被已经离开的队首阻塞。
                self.waiters.remove(waiter)
                self.changed.notify_all()
            self.active += 1
            generation = self.generation
        try:
            yield generation
        finally:
            with self.changed:
                self.active -= 1
                self.changed.notify_all()

    def observe(self, generation: int, status: int, retry_after: str | None) -> None:
        with self.changed:
            if status == 429:
                self.cooldown = max(self.cooldown, monotonic() + _retry_after(retry_after))
                self.generation += 1
                self.limit = 1
                self.successes = 0
            elif (
                generation == self.generation
                and 200 <= status < 300
                and self.limit < _MAX_IN_FLIGHT
            ):
                # 限流前已在途的成功响应不参与恢复。每完成一窗成功请求再增加一个名额。
                self.successes += 1
                if self.successes == self.limit:
                    self.limit += 1
                    self.successes = 0


_registry_lock = Lock()
_gates: dict[str, ConnectionGate] = {}


@contextmanager
def connection_call(connection_uuid: str | None) -> Iterator[ConnectionGate | None]:
    if not connection_uuid:
        yield None
        return
    with _registry_lock:
        gate = _gates.get(connection_uuid)
        if gate is None:
            # 冷却后保留一段恢复期。健康连接在最后一个调用结束时立即回收。
            now = monotonic()
            for key, idle in list(_gates.items()):
                if not idle.calls and now >= idle.cooldown + 60:
                    del _gates[key]
            gate = _gates[connection_uuid] = ConnectionGate()
        if gate.calls >= _MAX_CALLS:
            raise AdmissionError("judge connection queue full")
        gate.calls += 1
    try:
        yield gate
    finally:
        with _registry_lock:
            gate.calls -= 1
            if not gate.calls and gate.limit == _MAX_IN_FLIGHT:
                del _gates[connection_uuid]


def wake_waiters(connection_uuid: str | None) -> None:
    if not connection_uuid:
        return
    with _registry_lock:
        gate = _gates.get(connection_uuid)
    if gate is not None:
        with gate.changed:
            gate.changed.notify_all()
