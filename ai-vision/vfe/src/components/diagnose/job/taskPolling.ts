import { parseTraceErrorRetryAfter } from "@/agents/traces/traceRetryAfter"
import {
  ApiAuthRedirectError,
  ApiBusinessError,
  isSpaceAccessDenied,
} from "@/lib/api"
import type { TaskDTO, TaskProgress, TaskStatus } from "../types"

export const TASK_POLL_MS = 2_000
const MAX_RETRY_MS = 30_000
const MAX_TIMER_MS = 2_147_483_647

/** A task together with the browser time at which it was received. */
export type ObservedTask = { task: TaskDTO; receivedAt: number }

export function isUnfinishedTask(status: TaskStatus | undefined): boolean {
  return status === "pending" || status === "dispatched" || status === "running"
}

/**
 * Whether reading the task again can succeed without user action. Denied access,
 * a missing task and rejected requests are final.
 */
export function isTransientTaskError(error: Error): boolean {
  if (error instanceof ApiAuthRedirectError || isSpaceAccessDenied(error))
    return false
  const status =
    "statusCode" in error && typeof error.statusCode === "number"
      ? error.statusCode
      : undefined
  // No HTTP status: the network, or a session refresh that was unavailable.
  if (status === undefined) return !(error instanceof ApiBusinessError)
  // The platform reports that it could not reach AgentLens as HTTP 400 with this
  // code and no data. Errors answered by AgentLens itself always carry data.
  if (status === 400)
    return (
      error instanceof ApiBusinessError &&
      Number(error.code) === 5001 &&
      (error.data === null || error.data === undefined)
    )
  return status === 408 || status === 429 || status >= 500
}

export function taskRetryDelay(failureCount: number, error: Error): number {
  const retryAfter = parseTraceErrorRetryAfter(error)
  if (retryAfter)
    return Math.min(
      Math.max(retryAfter.retryAt - Date.now(), TASK_POLL_MS),
      MAX_TIMER_MS
    )
  return Math.min(TASK_POLL_MS * 2 ** failureCount, MAX_RETRY_MS)
}

/** Reject a response that describes an earlier point than the one on screen. */
export function latestTask(
  previous: ObservedTask | undefined,
  next: ObservedTask
): ObservedTask {
  if (!previous || previous.task.uuid !== next.task.uuid) return next
  if (next.task.attempt !== previous.task.attempt)
    return next.task.attempt < previous.task.attempt ? previous : next
  if (isUnfinishedTask(next.task.status)) {
    if (!isUnfinishedTask(previous.task.status)) return previous
    const shown = currentProgress(previous.task)
    const received = currentProgress(next.task)
    if (shown && received && received.sequence < shown.sequence) return previous
  }
  return next
}

/** Progress of the attempt that is running now, and only while it runs. */
export function currentProgress(task: TaskDTO): TaskProgress | null {
  return task.status === "running" && task.progress?.attempt === task.attempt
    ? task.progress
    : null
}
