import type { TaskDTO, TaskProgressDTO, TaskStatus } from "./types"

export const TASK_LIVE_POLL_INTERVAL_MS = 2_000
export const HISTORY_LIVE_POLL_INTERVAL_MS = 4_000
const PERMANENT_BUSINESS_CODES = new Set([3002, 4010, 4030, 4040])

export function isActiveTaskStatus(status: TaskStatus): boolean {
  return status === "pending" || status === "dispatched" || status === "running"
}

/** Drops a snapshot left over from an earlier attempt of the same task. */
export function sanitizeTaskProgress(task: TaskDTO): TaskDTO {
  return task.progress && task.progress.attempt < task.attempt
    ? { ...task, progress: null }
    : task
}

/**
 * Monotonic client-side guard for polling and reconnection:
 * - Rejects updates from older attempts (attempt < previous.attempt).
 * - Rejects regressions from terminal to active status within the same attempt.
 * - Rejects out-of-order lower progress sequences within the same attempt/status.
 */
export function acceptTaskUpdate(
  previous: TaskDTO | undefined,
  incomingRaw: TaskDTO
): TaskDTO {
  const incoming = sanitizeTaskProgress(incomingRaw)
  if (!previous || previous.uuid !== incoming.uuid) return incoming
  if (incoming.attempt !== previous.attempt) {
    return incoming.attempt > previous.attempt ? incoming : previous
  }
  if (
    !isActiveTaskStatus(previous.status) &&
    isActiveTaskStatus(incoming.status)
  ) {
    return previous
  }
  if (previous.status !== incoming.status) return incoming
  const prev = previous.progress
  const next = incoming.progress
  if (prev && next) {
    const older =
      next.attempt < prev.attempt ||
      (next.attempt === prev.attempt && next.sequence < prev.sequence)
    return older ? previous : incoming
  }
  return previous.status === "running" && prev && !next ? previous : incoming
}

/**
 * Permanent 4xx / authentication failures should stop background polling rather
 * than looping forever or presenting a transient reconnecting banner.
 */
export function isPermanentPollError(error: unknown): boolean {
  if (!error || typeof error !== "object") return false
  const { name, statusCode, code } = error as Record<string, unknown>
  if (name === "ApiAuthRedirectError") return true
  if (typeof statusCode === "number") {
    return (
      statusCode >= 400 &&
      statusCode < 500 &&
      statusCode !== 408 &&
      statusCode !== 429
    )
  }
  return (
    name === "ApiBusinessError" && PERMANENT_BUSINESS_CODES.has(Number(code))
  )
}

/**
 * Computes the next polling interval for TaskDetailDialog using the guarded
 * acceptedTask when available so stale responses cannot restart polling after
 * terminal completion, and stopping immediately on permanent 4xx/auth errors.
 */
export function resolveTaskPollInterval(
  taskUuid: string | null,
  acceptedTask: TaskDTO | undefined,
  queryData: TaskDTO | undefined,
  queryError: unknown
): number | false {
  if (!taskUuid || isPermanentPollError(queryError)) {
    return false
  }
  const guarded =
    acceptedTask && acceptedTask.uuid === taskUuid
      ? acceptedTask
      : queryData && queryData.uuid === taskUuid
        ? sanitizeTaskProgress(queryData)
        : undefined
  if (!guarded) return false
  return isActiveTaskStatus(guarded.status) ? TASK_LIVE_POLL_INTERVAL_MS : false
}

/**
 * Trusts server-derived `progress.stale` as the single source of truth so
 * client clock skew cannot trigger false-positive stall warnings.
 */
export function isProgressStale(
  task: Pick<TaskDTO, "status" | "progress">
): boolean {
  return task.status === "running" && Boolean(task.progress?.stale)
}

export function progressPercent(
  completed: number,
  total: number | null
): number | null {
  if (total === null || total <= 0) return null
  return Math.min(100, Math.max(0, Math.round((completed / total) * 100)))
}

export function formatProgressDurationMs(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return "0 ms"
  if (ms < 1000) return `${Math.round(ms)} ms`
  const seconds = ms / 1000
  if (seconds < 10) return `${seconds.toFixed(2)} s`
  if (seconds < 60) return `${seconds.toFixed(1)} s`
  const minutes = Math.floor(seconds / 60)
  const remainder = Math.round(seconds % 60)
  return `${minutes}m ${remainder}s`
}

export function formatThroughputRate(rate: number): string {
  if (!Number.isFinite(rate) || rate <= 0) return "0"
  if (rate >= 100) return rate.toFixed(0)
  if (rate >= 10) return rate.toFixed(1)
  return rate.toFixed(2)
}

export function hasStageActivity(progress: TaskProgressDTO): boolean {
  return progress.stages.some(
    (stage) => stage.wall_ms > 0 || stage.count > 0 || stage.active
  )
}
