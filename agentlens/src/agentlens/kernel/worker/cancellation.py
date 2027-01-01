"""在样本边界使用独立事务读取任务所有权，避免复用 Runner 的旧快照。"""

from agentlens.infra.ob.tables.task_table import TaskTable


class EvaluationStopped(RuntimeError):
    """当前 Worker 已失去继续评估的权限。"""


class TaskControl:
    def __init__(self, session_factory, uuid: str, worker: str, attempt: int):
        self._sf = session_factory
        self._owner = (uuid, worker, attempt)

    def check(self) -> None:
        with self._sf() as session:
            if not TaskTable(session).owns_running(*self._owner):
                raise EvaluationStopped()
