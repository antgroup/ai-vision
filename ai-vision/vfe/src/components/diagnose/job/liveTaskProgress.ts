import type { TaskDTO } from "../types"

export const TASK_POLL_INTERVAL_MS = 2_500
const STALE_UPDATE_MS = 15_000

export function isTaskUnfinished(status: TaskDTO["status"]) {
  return status === "pending" || status === "dispatched" || status === "running"
}

export function currentTaskProgress(task: TaskDTO) {
  return task.status === "running" &&
    !task.source_data_deleted &&
    task.progress?.attempt === task.attempt
    ? task.progress
    : null
}

export function newestTaskResponse(
  previous: TaskDTO | undefined,
  incoming: TaskDTO
) {
  if (!previous || previous.uuid !== incoming.uuid) return incoming
  if (incoming.attempt < previous.attempt) return previous
  if (incoming.attempt > previous.attempt || incoming.source_data_deleted)
    return incoming
  if (!isTaskUnfinished(incoming.status)) return incoming
  if (!isTaskUnfinished(previous.status)) return previous
  if (Date.parse(incoming.gmt_modified) < Date.parse(previous.gmt_modified))
    return previous

  const oldProgress = currentTaskProgress(previous)
  const newProgress = currentTaskProgress(incoming)
  if (
    incoming.status === "running" &&
    oldProgress &&
    (!newProgress ||
      Date.parse(newProgress.updated_at) < Date.parse(oldProgress.updated_at))
  ) {
    return previous
  }
  return incoming
}

export function isTaskUpdateStale(updatedAt: string | null, now: number) {
  return updatedAt !== null && now - Date.parse(updatedAt) >= STALE_UPDATE_MS
}
