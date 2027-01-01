import type { NativeTraceDetailResponse } from "@/components/traces-otel/types"
import { api, throwOnApiError } from "@/lib/api"

export interface Scope {
  user: string
  space: string
  agent: string
  product: string
}

export type ModelStep = "assess" | "discover" | "classify" | "plan" | "review"

export interface Config {
  direction: "negative" | "positive" | "usage"
  question: string
  model_connection_uuid: string
  node_model_connections?: Partial<Record<ModelStep, string>>
  interval_minutes: number | null
  days: number
  period?: "rolling" | "yesterday" | "previous_week"
  time_zone?: string
  sample_size: number
  errors_only: boolean
  record_execution: boolean
  investigate?: boolean
}

export interface Insight extends Config {
  uuid: string
  state: "queued" | "running" | "active" | "complete" | "paused" | "failed"
  error: string
  due_at: string | null
  through_ms: number | null
  window_start_ms?: number | null
  window_end_ms?: number | null
  gmt_create: string
  summary: string
  summary_at: string | null
  matched: number
  sampled: number
  analyzed: number
}

export interface Trace {
  outcome: "problem" | "success" | "unknown" | ""
  reason: string
  comparison_id: string
  trace_id: string
  start_ms: number
  end_ms: number
  duration_ms: number | null
  is_error: boolean | null
  total_tokens: number | null
  truncated: boolean
  category: string
  subcategory: string
}

export interface Investigation {
  verdict: "supported" | "contradicted" | "inconclusive"
  category: string
  subcategory: string
  finding: string
  next_step: string
  evidence: { trace_id: string; span_id: string; operation?: string }[]
}

export interface Report extends Insight {
  categories: {
    name: string
    description: string
    subcategories: { name: string; action?: string }[]
  }[]
  traces: Trace[]
  investigation?: Investigation | { verdict?: never }
}

export interface AnalysisRun {
  trace_id: string
  started_at: string
  finished_at: string | null
  state: "running" | "succeeded" | "failed" | "interrupted"
  error: string
  matched: number
  sampled: number
  analyzed: number
  trace: Pick<NativeTraceDetailResponse, "traceId" | "spans">
}

export type Action = "pause" | "resume" | "retry" | "update" | "delete"

interface Envelope<T> {
  code: number
  message: string
  data: T
}

function path({ space, agent }: Scope, id?: string, suffix = "") {
  const base = `/spaces/${encodeURIComponent(space)}/insights`
  return `${base}${id ? "/" + encodeURIComponent(id) : ""}${suffix}?agent_uuid=${encodeURIComponent(agent)}`
}

export async function listAnalysisRuns(
  scope: Scope,
  id: string,
  page: number,
  signal: AbortSignal
) {
  const result = await api.get<
    Envelope<{ items: AnalysisRun[]; total: number }>
  >(path(scope, id, "/runs") + "&page=" + page, { signal })
  return throwOnApiError(result).data
}

export async function listInsights(
  scope: Scope,
  page: number,
  signal: AbortSignal
) {
  const result = await api.get<Envelope<{ items: Insight[]; total: number }>>(
    path(scope) + "&page=" + page,
    { signal }
  )
  return throwOnApiError(result).data
}

export async function getInsight(
  scope: Scope,
  id: string,
  signal: AbortSignal
) {
  const result = await api.get<Envelope<Report>>(path(scope, id), { signal })
  return throwOnApiError(result).data
}

export async function createInsight(scope: Scope, config: Config) {
  return throwOnApiError(await api.post<Envelope<Insight>>(path(scope), config))
    .data
}

export async function changeInsight(scope: Scope, id: string, action: Action) {
  const url = path(scope, id)
  if (action === "delete") {
    throwOnApiError(await api.delete<Envelope<unknown>>(url))
    return
  }
  return throwOnApiError(await api.patch<Envelope<Insight>>(url, { action }))
    .data
}
