import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol, TypeVar

from agentlens.infra.ob.tables.heartbeat_table import HeartbeatTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.logging import get_logger

_T = TypeVar("_T")


async def _finish_on_cancel(operation: Awaitable[_T]) -> _T:
    worker = asyncio.ensure_future(operation)
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not worker.cancelled():
            worker.exception()
        raise


class Notifier(Protocol):
    async def push_execute(self, worker_uuid: str, task_uuid: str, fenced_token: int) -> bool: ...


class DispatchLoop:
    def __init__(
        self,
        *,
        task_table: TaskTable,
        heartbeat_table: HeartbeatTable,
        notify: Notifier,
        self_uuid: str,
        fenced_token_provider: Callable[[], int],
        master_execute_tasks: bool = False,
        local_execute: Callable[[str], Awaitable[None]] | None = None,
        interval_sec: float = 3.0,
        batch: int = 50,
        alive_threshold_sec: int = 30,
        local_execute_concurrency: int = 1,
        worker_execute_concurrency: int = 10,
    ) -> None:
        self.tasks = task_table
        self.heartbeats = heartbeat_table
        self.notify = notify
        self.self_uuid = self_uuid
        self.fenced_token_provider = fenced_token_provider
        self.master_execute_tasks = master_execute_tasks
        # 派给自己的任务进程内直跑（绕开 HTTP loopback 自推，自连不可靠/端口漂移时仍能执行）
        self.local_execute = local_execute
        self.local_execute_concurrency = max(1, local_execute_concurrency)
        self.worker_execute_concurrency = max(1, worker_execute_concurrency)
        self._local_running: set[asyncio.Task] = set()
        self._wake = asyncio.Event()
        self._stopped = False
        self.interval = interval_sec
        self.batch = batch
        self.alive_threshold = alive_threshold_sec
        self._log = get_logger("dispatch")

    def request_dispatch(self) -> None:
        if not self._stopped:
            self._wake.set()

    def stop(self) -> None:
        self._stopped = True
        self._wake.set()

    async def tick(self) -> None:
        if self._stopped:
            return
        try:
            await self._dispatch_once()
        except (Exception, asyncio.CancelledError):
            await _finish_on_cancel(asyncio.to_thread(self.tasks.s.rollback))
            raise

    async def _dispatch_once(self) -> None:
        self._reap_local_tasks()
        local_slots = self._local_available_slots()
        fenced = self.fenced_token_provider()
        # Cancelling an await does not stop the thread using the database session.
        workers, pending_ids, assigned_counts = await _finish_on_cancel(
            asyncio.to_thread(self._scan_pending, local_slots)
        )
        local_worker = self.self_uuid if self.local_execute is not None else None
        dispatched_count = ok_count = 0
        for task_uuid in pending_ids:
            if self._stopped:
                break
            eligible_workers = [
                worker
                for worker in workers
                if worker == local_worker
                or assigned_counts.get(worker, 0) < self.worker_execute_concurrency
            ]
            if not eligible_workers:
                break
            worker = min(
                eligible_workers,
                key=lambda worker: (
                    assigned_counts.get(worker, 0),
                    worker == self.self_uuid,
                    worker,
                ),
            )
            # Drain an in-flight claim and its handoff together. Later tasks stay pending.
            accepted = await _finish_on_cancel(self._dispatch_task(worker, task_uuid, fenced))
            if accepted is None:
                continue
            dispatched_count += 1
            ok_count += int(accepted)
            assigned_counts[worker] = assigned_counts.get(worker, 0) + 1
            if worker == local_worker:
                local_slots -= 1
                if local_slots == 0:
                    workers.remove(worker)
        if dispatched_count:
            self._log.info(
                "dispatch.tick", dispatched_ok=ok_count, dispatched_total=dispatched_count
            )

    async def _dispatch_task(self, worker: str, task_uuid: str, fenced: int) -> bool | None:
        if self._stopped or not await asyncio.to_thread(self.tasks.cas_dispatch, task_uuid, worker):
            return None
        # The local Runner claims the task just as /internal/execute does.
        if self.local_execute is not None and worker == self.self_uuid:
            task = asyncio.create_task(self.local_execute(task_uuid))
            self._local_running.add(task)
            task.add_done_callback(self._on_local_done)
            self._log.info("dispatch.local_execute", task_uuid=task_uuid)
            return True
        ok = await self.notify.push_execute(worker, task_uuid, fenced)
        if ok:
            self._log.info(
                "dispatch.push_ok", task_uuid=task_uuid, target_worker=worker, fenced_token=fenced
            )
        else:
            # Once stopped, a retry may already belong to the new leader. Leave
            # any still-undelivered claim to the existing rescue loop.
            if not self._stopped:
                await asyncio.to_thread(self.tasks.defer_dispatched, task_uuid, worker)
            self._log.warning("dispatch.push_fail", task_uuid=task_uuid, target_worker=worker)
        return ok

    def _local_available_slots(self) -> int:
        if self.local_execute is None:
            return 0
        return max(0, self.local_execute_concurrency - len(self._local_running))

    def _reap_local_tasks(self) -> None:
        self._local_running = {t for t in self._local_running if not t.done()}

    def _on_local_done(self, task: asyncio.Task) -> None:
        self._local_running.discard(task)
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception as e:  # noqa: BLE001
            self._log.warning("dispatch.local_execute_fail", err=str(e))

    async def wait_local_tasks(self) -> None:
        """Drain in-process Runners after the dispatch loop has stopped."""
        while self._local_running:
            await asyncio.gather(*self._local_running, return_exceptions=True)
            self._reap_local_tasks()

    def _scan_pending(self, local_slots: int) -> tuple[list[str], list[str], dict[str, int]]:
        alive = self.heartbeats.list_alive(self.alive_threshold)
        if self.master_execute_tasks:
            workers = [h.uuid for h in alive]
        else:
            workers = [h.uuid for h in alive if h.uuid != self.self_uuid]
        if self.local_execute is not None and self.self_uuid in workers and local_slots <= 0:
            workers = [w for w in workers if w != self.self_uuid]
        if not workers:
            self._log.info(
                "dispatch.no_workers",
                alive_instances=len(alive),
                master_execute_tasks=self.master_execute_tasks,
            )
            return [], [], {}
        pending = self.tasks.list_pending(limit=self.batch)
        assigned_counts = self.tasks.count_assigned_by_workers(workers)
        self._log.info(
            "dispatch.scan",
            available_workers=len(workers),
            pending_tasks=len(pending),
            assigned_tasks_by_worker=assigned_counts,
        )
        return workers, [task.uuid for task in pending], assigned_counts

    async def run(self) -> None:
        self._log.info("dispatch.start")
        while not self._stopped:
            # A notification during this scan requests one follow-up scan.
            self._wake.clear()
            try:
                await self.tick()
            except Exception as e:  # noqa: BLE001
                self._log.warning("dispatch.tick_fail", err=str(e))
            try:
                async with asyncio.timeout(self.interval):
                    await self._wake.wait()
            except TimeoutError:
                pass
