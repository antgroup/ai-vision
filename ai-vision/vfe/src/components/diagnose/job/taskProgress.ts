import { parseTraceErrorRetryAfter } from "@/agents/traces/traceRetryAfter"
import type { TaskDTO } from "../types"

export function retryTaskRead(error: unknown): boolean {
  if (!(error instanceof Error)) return false
  const { statusCode, code, data } = error as Error & {
    statusCode?: number
    code?: number | string
    data?: unknown
  }
  if (Number(code) === 3002 || error.name === "ApiAuthRedirectError")
    return false
  // Django 代理断连时返回 400。上游自身的 400 也可能用 5001，但会带错误详情。
  if (statusCode === 400)
    return (
      Number(code) === 5001 &&
      error.message === "AgentLens request failed" &&
      data === null
    )
  if (statusCode !== undefined)
    return (
      statusCode === 408 ||
      statusCode === 429 ||
      (statusCode >= 500 && statusCode < 600)
    )
  return (
    error instanceof TypeError || error.message === "Token refresh unavailable"
  )
}

export function taskRetryDelay(failures: number, error: unknown) {
  const backoff = Math.min(30_000, 1000 * 2 ** Math.min(failures, 5))
  const retry = parseTraceErrorRetryAfter(error)
  return Math.min(
    2_147_483_647,
    Math.max(backoff, (retry?.retryAt ?? 0) - Date.now())
  )
}

// 同一个查询键只属于同一用户、空间、Agent、Job 与 Task。优先处理数据撤回。
export function newestTask(
  previous: TaskDTO | undefined,
  incoming: TaskDTO
): TaskDTO {
  const next =
    incoming.progress &&
    (incoming.source_data_deleted ||
      incoming.status !== "running" ||
      incoming.progress.attempt !== incoming.attempt)
      ? { ...incoming, progress: null }
      : incoming
  if (
    !previous ||
    previous.uuid !== next.uuid ||
    previous.job_uuid !== next.job_uuid ||
    next.source_data_deleted
  )
    return next
  if (previous.source_data_deleted || previous.attempt > next.attempt)
    return previous
  if (previous.attempt < next.attempt) return next
  if (["succeeded", "failed", "canceled"].includes(previous.status))
    return previous
  if (next.status !== "running") return next
  if (previous.status !== "running" && previous.attempt > 0) return previous
  if (
    previous.progress &&
    (previous.worker !== next.worker ||
      previous.progress.sequence > (next.progress?.sequence ?? 0))
  )
    return previous
  return next
}
