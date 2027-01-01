import type { TaskLiveProgress, TaskStatus } from "../types"

export const RUNNING_POLL_MS = 2000
export const QUEUED_POLL_MS = 5000
export const MAX_POLL_BACKOFF_MS = 15000

const TERMINAL_STATUSES: ReadonlySet<TaskStatus | undefined> = new Set([
  "succeeded",
  "failed",
  "canceled",
])
const PROGRESS_STATUSES: ReadonlySet<TaskStatus | undefined> = new Set([
  "running",
  "succeeded",
  "failed",
])

/** Poll while the task can still change; back off after failed polls. */
export function pollIntervalMs(
  status: TaskStatus | undefined,
  failureCount: number
): number | false {
  if (TERMINAL_STATUSES.has(status)) return false
  if (failureCount > 0)
    return Math.min(
      RUNNING_POLL_MS * 2 ** (failureCount - 1),
      MAX_POLL_BACKOFF_MS
    )
  if (status === "running") return RUNNING_POLL_MS
  if (status === "pending" || status === "dispatched") return QUEUED_POLL_MS
  return false
}

export interface AcceptedProgress {
  accepted: boolean
  progress: TaskLiveProgress | null
}

/** Keep the high-water snapshot by (attempt, seq); never step back to an older attempt. */
export function acceptProgress(
  prev: TaskLiveProgress | null,
  next: TaskLiveProgress | null | undefined
): AcceptedProgress {
  if (!next) return { accepted: false, progress: prev }
  if (
    !prev ||
    next.attempt > prev.attempt ||
    (next.attempt === prev.attempt && (next.is_final || next.seq >= prev.seq))
  )
    return { accepted: true, progress: next }
  return { accepted: false, progress: prev }
}

/** Held progress belongs to the task's current attempt and a status that exposes it. */
export function visibleProgress(
  progress: TaskLiveProgress | null,
  status: TaskStatus | undefined,
  attempt: number | undefined
): TaskLiveProgress | null {
  return progress &&
    PROGRESS_STATUSES.has(status) &&
    progress.attempt === attempt
    ? progress
    : null
}

export type ProgressConnection = "live" | "reconnecting"

export interface ProgressView {
  ageMs: number
  isStale: boolean
  connection: ProgressConnection
  interrupted: boolean
  samplesPct: number | null
  checksPct: number | null
}

function percent(completed: number, total: number | null): number | null {
  if (total === null) return null
  if (total === 0) return 100
  return Math.min(100, Math.round((completed / total) * 100))
}

/** Age is anchored to the server-computed age, so browser/server clock skew never matters. */
export function progressView(
  progress: TaskLiveProgress,
  status: TaskStatus,
  receivedAtMs: number,
  nowMs: number,
  pollFailed: boolean
): ProgressView {
  const ageMs = progress.age_ms + Math.max(0, nowMs - receivedAtMs)
  return {
    ageMs,
    isStale: status === "running" && ageMs >= progress.stale_after_ms,
    connection: pollFailed ? "reconnecting" : "live",
    interrupted: status !== "running" && !progress.is_final,
    samplesPct: percent(progress.samples.completed, progress.samples.total),
    checksPct: percent(progress.checks.completed, progress.checks.planned),
  }
}

/** Elapsed run time measured on the server clock, advanced locally since receipt. */
export function runningElapsedMs(
  startedAt: string | null,
  serverTime: string | null | undefined,
  receivedAtMs: number,
  nowMs: number
): number | null {
  if (!startedAt || !serverTime) return null
  const elapsed = Date.parse(serverTime) - Date.parse(startedAt)
  if (Number.isNaN(elapsed)) return null
  return Math.max(0, elapsed + Math.max(0, nowMs - receivedAtMs))
}

export function formatDurationMs(ms: number): string {
  if (ms <= 0) return "0ms"
  if (ms < 1000) return `${Math.round(ms)}ms`
  const s = Math.floor(ms / 1000)
  if (s < 60) return `${s}s`
  return `${Math.floor(s / 60)}m${s % 60}s`
}
