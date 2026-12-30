import { createContext, useContext, useState } from "react"
import type { Analysis, Scope, Topic } from "./analysis"
import type { Answer } from "./answers"
import type { AssistantTrace, TraceReceipt } from "./execution"

export type RunState = "answered" | "insufficient" | "failed" | "stopped"
export type QuestionRun = {
  suggestion?: Topic
  receipt?: TraceReceipt
  savedId?: string
  conversation: symbol
  scope: Scope
  count: number
  started: number
  elapsed: number
  analysisMs?: number
  model?: string
  sample?: number
  summary?: Analysis["summary"]
  state: RunState
  question?: string
  text?: string
  refs: number[]
}

type Store = {
  savedPath?: string
  owner?: string
  markSaved: (run: QuestionRun, id: string) => void
  unmarkSaved: (id: string) => void
  runs: QuestionRun[]
  add: (run: QuestionRun) => void
  clear: () => void
}
export const QuestionRuns = createContext<Store | null>(null)
export const RUN_LIMIT = 40

// A page-local journal, independent of the persisted execution trace.
export function useQuestionRuns(): Store {
  const parent = useContext(QuestionRuns)
  const [runs, setRuns] = useState<QuestionRun[]>([])
  return (
    parent ?? {
      runs,
      add: (run) => setRuns((prev) => [run, ...prev].slice(0, RUN_LIMIT)),
      clear: () => setRuns([]),
      markSaved: (run, id) =>
        setRuns((prev) =>
          prev.map((item) => (item === run ? { ...item, savedId: id } : item))
        ),
      unmarkSaved: (id) =>
        setRuns((prev) =>
          prev.map((item) =>
            item.savedId === id ? { ...item, savedId: undefined } : item
          )
        ),
    }
  )
}

export function recordQuestion(
  start: Pick<
    QuestionRun,
    "scope" | "count" | "model" | "conversation" | "suggestion"
  >,
  question: string,
  privateTurn: boolean,
  signal: AbortSignal,
  add: Store["add"],
  trace?: AssistantTrace
) {
  const started = Date.now()
  const clock = performance.now()
  let stats: Analysis | undefined
  let analysisMs: number | undefined
  let finished = false
  const finish = (state: RunState, answer?: Answer) => {
    if (finished) return
    finished = true
    signal.removeEventListener("abort", cancel)
    const traceState: RunState =
      answer?.displayResult === "verified_withheld" ||
      answer?.displayResult === "verified_unavailable"
        ? "insufficient"
        : state
    const receipt = trace?.finish(
      traceState,
      answer?.refs.length,
      answer?.displayResult ?? traceState,
      answer ? { defer: true } : undefined
    )
    add({
      ...start,
      receipt,
      started,
      state,
      elapsed: performance.now() - clock,
      analysisMs,
      summary: stats?.summary,
      sample: answer?.sampled,
      ...(privateTurn ? {} : { question, text: answer?.text }),
      refs: privateTurn ? [] : (answer?.refs ?? []),
    })
    return receipt
  }
  function cancel() {
    finish("stopped")
  }
  signal.addEventListener("abort", cancel, { once: true })
  return {
    analyzed: (value: Analysis) => {
      stats = value
      analysisMs = performance.now() - clock
    },
    finish,
  }
}
