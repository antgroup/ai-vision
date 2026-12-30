import { api, throwOnApiError } from "@/lib/api"
import type { TraceSource } from "@/agents/traces/sourceSelection"
import type { Scope, Topic } from "./analysis"
import type { RunState } from "./runs"
import type { UsageDisplayResult } from "./tokenSummary"

export type DisplayResult = RunState | UsageDisplayResult

type Operation =
  | "ava.analyze"
  | "answer.local"
  | "context.sample"
  | "model.request"
  | "period.fetch"
type Step = {
  name: Operation
  offset_ms: number
  duration_ms: number
  state: "ok" | "failed" | "stopped"
}
type Start = {
  spaceId: string
  source: TraceSource
  scope: Scope
  mode: "local" | "model" | "period"
  topic: Topic | "other" | "period"
  totalRows: number
  attached: boolean
}
export type TraceReceipt = {
  traceId: string
  recorded: Promise<boolean>
  confirmDisplay?: () => void
}

// Keep correlation independent from application traces, user IDs and URLs.
function randomId() {
  try {
    const bytes = crypto.getRandomValues(new Uint8Array(16))
    return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join(
      ""
    )
  } catch {
    // Unavailable browser telemetry must not prevent analysis.
    return undefined
  }
}

export function createConversation() {
  let sessionId: string | undefined
  let turn = 0
  return {
    key: Symbol(),
    start(input: Start, signal: AbortSignal) {
      sessionId ??= randomId()
      const traceId = randomId()
      if (!sessionId || !traceId) return
      return startTrace(input, sessionId, ++turn, traceId, signal)
    },
  }
}

export type AssistantTrace = ReturnType<typeof startTrace>

function startTrace(
  input: Start,
  sessionId: string,
  turn: number,
  traceId: string,
  signal: AbortSignal
) {
  const { spaceId, scope, mode, source, attached, topic } = input
  let totalRows = input.totalRows
  const started = performance.now()
  let offset = 0
  let operation: Operation = mode === "period" ? "period.fetch" : "ava.analyze"
  const steps: Step[] = []
  let sample: number | null = null
  let receipt: TraceReceipt | undefined

  function endStep(state: Step["state"]) {
    const end = Math.round(performance.now() - started)
    steps.push({
      name: operation,
      offset_ms: offset,
      duration_ms: end - offset,
      state,
    })
    offset = end
  }

  function finish(
    state: RunState,
    citations = 0,
    displayResult?: DisplayResult,
    options?: { defer?: boolean }
  ): TraceReceipt {
    if (receipt) return receipt
    signal.removeEventListener("abort", stop)
    endStep(state === "failed" || state === "stopped" ? state : "ok")
    // Only enumerated dimensions and counts cross this boundary. Never
    // serialize the question, answer, model connection, excerpts or evidence.
    const body = {
      trace_id: traceId,
      session_id: sessionId,
      turn,
      source,
      scope,
      mode,
      topic,
      state,
      display_result: displayResult ?? state,
      total_rows: totalRows,
      sample_rows: sample,
      citation_count: citations,
      elapsed_ms: offset,
      attached,
      steps,
    }
    // A stop cancels inference in the browser, not the observation of it.
    const post = () =>
      api
        .post<{ code: number; data: { trace_id: string } }>(
          `/spaces/${encodeURIComponent(spaceId)}/trace-assistant/project/traces`,
          body,
          { keepalive: true, skipAuthRedirect: true, skipAuthRefresh: true }
        )
        .then((result) => throwOnApiError(result).data.trace_id === traceId)
        .catch(() => false)
    if (!options?.defer) {
      receipt = { traceId, recorded: post() }
      return receipt
    }
    let sent = false
    let resolveRecorded!: (ok: boolean) => void
    const recorded = new Promise<boolean>((resolve) => {
      resolveRecorded = resolve
    })
    const confirmDisplay = () => {
      if (sent) return
      sent = true
      void post().then(resolveRecorded)
    }
    receipt = { traceId, recorded, confirmDisplay }
    return receipt
  }

  function stop() {
    finish("stopped")
  }
  signal.addEventListener("abort", stop, { once: true })

  return {
    headers: {
      "X-AVA-Trace-Id": traceId,
      "X-AVA-Session-Id": sessionId,
      "X-AVA-Turn": String(turn),
      "X-AVA-Source": source,
      "X-AVA-Topic": topic,
    },
    next(name: Operation, rowCount?: number) {
      if (receipt) return
      endStep("ok")
      operation = name
      // A period fetch resolves the population size, never a model sample.
      if (rowCount !== undefined) {
        if (mode === "period") totalRows = rowCount
        else sample = rowCount
      }
    },
    finish,
  }
}
