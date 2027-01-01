export interface TaskProgressEvaluator {
  name: string
  completed_checks: number
  cumulative_ms: number
  in_flight: number
}

export interface TaskProgressBottleneck {
  kind: "stage" | "evaluator"
  id: string
  label: string
  duration_ms: number
  in_flight: number
}

export interface TaskProgressDTO {
  schema_version: number
  worker_uuid: string
  attempt: number
  sequence: number
  updated_at: string
  samples: { completed: number; total: number }
  checks: { completed: number; total: number }
  wall_elapsed_ms: number
  cumulative_work_ms: number
  throughput_samples_per_sec: number
  active_stage: string | null
  stages: Record<string, number>
  evaluators: Record<string, TaskProgressEvaluator>
  bottleneck: TaskProgressBottleneck | null
}

/**
 * Accept an incoming progress snapshot only if it is strictly newer than the
 * current snapshot by (attempt, sequence). Rejects stale updates on reconnect.
 */
export function acceptProgressSnapshot(
  current: TaskProgressDTO | null | undefined,
  incoming: TaskProgressDTO | null | undefined
): TaskProgressDTO | null {
  if (!incoming) return current ?? null
  if (!current) return incoming
  if (incoming.attempt > current.attempt) return incoming
  if (incoming.attempt < current.attempt) return current
  return incoming.sequence > current.sequence ? incoming : current
}

export function isProgressStale(
  progress: TaskProgressDTO | null | undefined,
  nowMs: number,
  thresholdMs = 10_000
): boolean {
  if (!progress?.updated_at) return false
  const updatedMs = new Date(progress.updated_at).getTime()
  if (!Number.isFinite(updatedMs)) return false
  return nowMs - updatedMs > thresholdMs
}

export function progressAgeMs(
  progress: TaskProgressDTO | null | undefined,
  nowMs: number
): number | null {
  if (!progress?.updated_at) return null
  const updatedMs = new Date(progress.updated_at).getTime()
  if (!Number.isFinite(updatedMs)) return null
  return Math.max(0, nowMs - updatedMs)
}
