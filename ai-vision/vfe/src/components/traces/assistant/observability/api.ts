import type { Scope, Topic } from "@/components/traces/assistant/analysis"
import type { DisplayResult } from "@/components/traces/assistant/execution"
import type { RunState } from "@/components/traces/assistant/runs"
import { api, throwOnApiError } from "@/lib/api"

export type ModelVerdict = Exclude<RunState, "stopped">
export type ServerSummary = "available" | "withheld" | "unavailable" | "none"

export type DisplayKind =
  | "verified_answer"
  | "verified_withheld"
  | "verified_unavailable"
  | "pending_corroboration"
  | "unverified_conflict"
  | "browser_unconfirmed"
  | "legacy_unrecorded"
  | "answered"
  | "insufficient"
  | "failed"
  | "stopped"

export function resolveDisplayKind(trace: AssistantTrace): DisplayKind {
  if (trace.mode === "model" && !trace.display_result) {
    const hasBrowser = (trace.spans ?? []).some(
      (span) => span.origin === "browser"
    )
    return hasBrowser ? "legacy_unrecorded" : "browser_unconfirmed"
  }
  if (trace.state === "failed" || trace.state === "stopped") return trace.state
  if (trace.verified_answer) return "verified_answer"
  if (
    trace.display_result === "verified_withheld" &&
    trace.server_summary === "withheld"
  )
    return "verified_withheld"
  if (
    trace.display_result === "verified_unavailable" &&
    trace.server_summary === "unavailable"
  )
    return "verified_unavailable"
  if (
    trace.display_result === "verified_answer" ||
    trace.display_result === "verified_withheld" ||
    trace.display_result === "verified_unavailable"
  ) {
    return !trace.server_state ? "pending_corroboration" : "unverified_conflict"
  }
  return trace.state
}

export type AssistantVerdictSummary = {
  answered: number
  insufficient: number
  failed: number
  verified_answers: number
  verified_with_negative_verdict: number
  withheld: number
  unavailable: number
}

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
  server_state: ModelVerdict | null
  server_summary?: ServerSummary | null
  display_result?: DisplayResult | null
  verified_answer?: boolean
  total_rows: number
  sample_rows: number | null
  citation_count: number
  elapsed_ms: number
  attached: boolean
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
  summary: Record<RunState, number>
  verdicts?: AssistantVerdictSummary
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
