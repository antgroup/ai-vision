import type { Scope, Topic } from "@/components/traces/assistant/analysis"
import type { RunState } from "@/components/traces/assistant/runs"
import { api, throwOnApiError } from "@/lib/api"

export type AssistantSpan = {
  span_id: string
  parent_span_id: string | null
  name:
    | "assistant.turn"
    | "ava.analyze"
    | "answer.local"
    | "model.request"
    | "context.sample"
    | "period.fetch"
    | "model.trial"
    | "answer.validate"
  origin: "browser" | "server"
  offset_ms: number
  duration_ms: number
  state: "ok" | "failed" | "stopped" | "timeout"
}

export type AssistantTrace = {
  trace_id: string
  session_id: string
  turn: number
  created_at: string
  mode: "local" | "model" | "period"
  scope: Scope
  topic: Topic | "other" | "period"
  state: RunState
  server_state: Exclude<RunState, "stopped"> | null
  total_rows: number
  sample_rows: number | null
  citation_count: number
  elapsed_ms: number
  attached: boolean
  helpful: boolean | null
  can_rate: boolean
  version: string
  source: "signoz" | "langfuse" | null
  spans: AssistantSpan[]
}

export type AssistantProject = {
  project: "ava"
  space_wide: boolean
  page: number
  total: number
  items: AssistantTrace[]
  summary: Record<RunState | "helpful" | "unhelpful", number>
}

type Response<T> = { code: number; message: string; data: T }

function collection(spaceId: string) {
  return `/spaces/${encodeURIComponent(spaceId)}/trace-assistant/project/traces`
}

function detail(spaceId: string, id: string) {
  if (!/^[0-9a-f]{32}$/.test(id)) throw new Error("Invalid assistant trace ID")
  return `${collection(spaceId)}/${id}`
}

export async function getProject(
  spaceId: string,
  search: string,
  signal: AbortSignal
) {
  const response = await api.get<Response<AssistantProject>>(
    `${collection(spaceId)}?${search}`,
    { signal }
  )
  return throwOnApiError(response).data
}

export async function getTrace(
  spaceId: string,
  id: string,
  signal: AbortSignal
) {
  const response = await api.get<Response<AssistantTrace>>(
    detail(spaceId, id),
    { signal }
  )
  return throwOnApiError(response).data
}

export async function rateTrace(
  spaceId: string,
  id: string,
  helpful: boolean | null
) {
  const response = await api.patch<Response<AssistantTrace>>(
    detail(spaceId, id),
    { helpful }
  )
  return throwOnApiError(response).data
}
