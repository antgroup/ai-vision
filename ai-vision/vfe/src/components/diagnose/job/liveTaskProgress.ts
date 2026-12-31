import type { TaskDTO } from "../types"
import {
  ApiBusinessError,
  ApiTokenRefreshUnavailableError,
  isSpaceAccessDenied,
} from "@/lib/api"
import { parseErrorRetryAfter } from "@/lib/retryAfter"

export const TASK_POLL_INTERVAL_MS = 2_500
const MIN_TASK_RETRY_DELAY_MS = 1_000
const MAX_TASK_RETRY_DELAY_MS = 60_000
const STALE_UPDATE_MS = 15_000

export function isTransientTaskReadError(error: Error) {
  if (isSpaceAccessDenied(error)) return false
  const status = "statusCode" in error ? error.statusCode : undefined
  if (
    status === 408 ||
    status === 429 ||
    (typeof status === "number" && status >= 500 && status < 600)
  )
    return true
  if (
    status === undefined &&
    (error instanceof ApiTokenRefreshUnavailableError ||
      error instanceof TypeError)
  )
    return true

  // The AgentLens proxy also reports transport failures with this business code.
  return (
    (status === undefined || status === 400) &&
    error instanceof ApiBusinessError &&
    Number(error.code) === 5001
  )
}

export function taskReadRetryDelay(
  failures: number,
  error: Error,
  now = Date.now()
) {
  const retryAfter = parseErrorRetryAfter(error, now)
  const delay = retryAfter
    ? retryAfter.retryAt - now
    : TASK_POLL_INTERVAL_MS * 2 ** failures
  return Math.min(
    MAX_TASK_RETRY_DELAY_MS,
    Math.max(MIN_TASK_RETRY_DELAY_MS, delay)
  )
}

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
