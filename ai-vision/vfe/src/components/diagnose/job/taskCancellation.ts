import type { TaskDTO, TaskStatus } from "../types"

export function isUnfinished(status: TaskStatus): boolean {
  return status === "pending" || status === "dispatched" || status === "running"
}

export function taskDisplayStatus(
  status: TaskStatus,
  cancelRequestedAt?: string | null
): TaskStatus | "canceling" {
  return status === "running" && cancelRequestedAt ? "canceling" : status
}

export function canCancelTask(task: TaskDTO | undefined, canManage: boolean) {
  return (
    canManage &&
    !!task &&
    !task.quick_run &&
    !task.cancel_requested_at &&
    isUnfinished(task.status)
  )
}
