import { useEffect, useEffectEvent, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  initialAggregateTurn,
  type AggregateQuestion,
  type AggregateReply,
} from "./aggregateTypes"
import type { AssistantTrace, TraceReceipt } from "./execution"

type Turn = {
  id: number
  question: string
  reply: AggregateReply
  unanswered?: AggregateQuestion
  receipt?: TraceReceipt
}

export type AggregateThread = {
  turns: Turn[]
  selected?: string
}

export type AggregateSession<Data> = AggregateThread & {
  data: Data
  receipt?: TraceReceipt
}

export type AggregateRequest<Data> = {
  session?: AggregateSession<Data>
  setSession: (session?: AggregateSession<Data>) => void
  initialQuestion?: AggregateQuestion
  onValidated: (question: AggregateQuestion, empty: boolean) => void
  startTrace: (signal: AbortSignal) => AssistantTrace | undefined
  startQuestion: (total: number) => AssistantTrace | undefined
}

export function appendTurn(turns: Turn[], turn: Omit<Turn, "id">) {
  return [...turns.slice(-11), { id: (turns.at(-1)?.id ?? 0) + 1, ...turn }]
}

// The parent retains only validated results for this evidence snapshot.
// Leaving a panel still cancels in-flight reads. Returning to a loaded
// panel neither fetches metrics nor records a question unless one was routed.
export function useAggregateSession<Data>(
  props: AggregateRequest<Data>,
  analysis: {
    read: (signal: AbortSignal, trace?: AssistantTrace) => Promise<Data>
    total: (data: Data) => number
    current: (data: Data) => number | undefined
    supported: (data: Data) => boolean
    local?: boolean
    answer: (
      data: Data,
      text: string,
      context?: AggregateReply
    ) => AggregateReply
  }
) {
  const { t } = useTranslation()
  const [question, setQuestion] = useState(props.initialQuestion)
  const [attempt, setAttempt] = useState(0)
  const [failure, setFailure] = useState<{ receipt?: TraceReceipt }>()
  const { session, setSession } = props

  function retry() {
    if (session && !session.turns.at(-1)?.unanswered) setQuestion(undefined)
    setSession(undefined)
    setFailure(undefined)
    setAttempt((n) => n + 1)
  }

  const run = useEffectEvent(async (signal: AbortSignal) => {
    if (session && !question) return
    const trace = session
      ? props.startQuestion(analysis.total(session.data))
      : props.startTrace(signal)
    try {
      const data = session ? session.data : await analysis.read(signal, trace)
      if (signal.aborted) return
      if (session || analysis.local) trace?.next("answer.local")
      const count = analysis.current(data)
      const turn = question
        ? initialAggregateTurn(question, count, t, () =>
            analysis.answer(data, question.text, question.context)
          )
        : undefined
      if (question?.confirmedText) props.onValidated(question, count === 0)
      const receipt = trace?.finish(
        (turn?.reply.supported ?? analysis.supported(data))
          ? "answered"
          : "insufficient"
      )
      setSession({
        data,
        receipt: turn ? session?.receipt : receipt,
        turns: turn
          ? appendTurn(session?.turns ?? [], { ...turn, receipt })
          : [],
      })
    } catch {
      if (!signal.aborted) setFailure({ receipt: trace?.finish("failed") })
    }
  })
  useEffect(() => {
    const controller = new AbortController()
    queueMicrotask(() => {
      if (!controller.signal.aborted) void run(controller.signal)
    })
    return () => controller.abort()
  }, [attempt])

  return { session, failure, retry }
}
