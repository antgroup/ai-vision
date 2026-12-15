import { useLayoutEffect, useRef, useState, type ReactNode } from "react"
import { useTranslation } from "react-i18next"
import { ArrowUp, RotateCcw } from "lucide-react"
import { Button } from "@/components/ui/button"
import type { AggregateReply } from "./aggregateTypes"
import type { AssistantTrace, TraceReceipt } from "./execution"
import { AssistantPlot } from "./AssistantPlot"
import { ExecutionLink } from "./ExecutionLink"

type Turn = {
  id: number
  question: string
  reply: AggregateReply
  receipt?: TraceReceipt
}

export type AggregateRequest = {
  initialQuestion?: { text: string; context?: AggregateReply }
  startQuestion: (total: number) => AssistantTrace | undefined
}

type Props = AggregateRequest & {
  scope: "window" | "cost"
  total: number
  receipt?: TraceReceipt
  prompts?: string[]
  answer: (question: string, previous?: AggregateReply) => AggregateReply
  route?: (question: string, context?: AggregateReply) => boolean
  children: (select: (topic: string) => void) => ReactNode
}

// One conversation per validated snapshot. Amounts, model names and text
// stay in memory, outside the page journal and the model request path.
export function AggregateChat({
  scope,
  initialQuestion,
  startQuestion,
  total,
  receipt,
  prompts,
  answer,
  route,
  children,
}: Props) {
  const { t } = useTranslation()
  const [text, setText] = useState("")
  const [turns, setTurns] = useState<Turn[]>(() =>
    initialQuestion
      ? [
          {
            id: 1,
            question: initialQuestion.text,
            reply: answer(initialQuestion.text, initialQuestion.context),
            receipt,
          },
        ]
      : []
  )
  const [selected, setSelected] = useState<string>()
  const input = useRef<HTMLTextAreaElement>(null)
  const viewport = useRef<HTMLDivElement>(null)
  const latest = useRef<HTMLDivElement>(null)
  const last = turns.at(-1)
  const promptsToShow = selected ? [] : (last?.reply.followUps ?? prompts)
  useLayoutEffect(() => {
    const element = viewport.current
    if (!element) return
    const target = latest.current
    element.scrollTop = target
      ? Math.min(
          target.offsetTop - 12,
          element.scrollHeight - element.clientHeight
        )
      : 0
  }, [last])

  function ask(raw: string) {
    const question = raw.trim()
    const context = selected
      ? { topic: selected, supported: true, text: "" }
      : last?.reply
    if (!question || route?.(question, context)) return
    const trace = startQuestion(total)
    const reply = answer(question, context)
    trace?.next("answer.local")
    const turn = {
      id: (last?.id ?? 0) + 1,
      question,
      reply,
      receipt: trace?.finish(reply.supported ? "answered" : "insufficient"),
    }
    setTurns([...turns.slice(-11), turn])
    setText("")
    setSelected(undefined)
    input.current?.focus()
  }

  return (
    <div className="flex h-full min-h-0 flex-col" data-testid="aggregate-chat">
      <div
        ref={viewport}
        className="relative min-h-0 flex-1 overflow-y-auto overscroll-contain"
      >
        <div className="mx-auto max-w-xl space-y-3 p-4 text-sm [overflow-wrap:anywhere]">
          {children(setSelected)}
          {receipt && (!initialQuestion || !turns.length) && (
            <div className="min-h-7">
              <ExecutionLink receipt={receipt} />
            </div>
          )}
          <div
            role="log"
            aria-label={t("traceAssistant.title")}
            className="space-y-5"
          >
            {turns.map(({ id, question, reply, receipt: turnReceipt }) => (
              <div
                key={id}
                ref={id === last?.id ? latest : undefined}
                data-testid="aggregate-turn"
                className="space-y-3"
              >
                <p className="ml-auto w-fit max-w-[90%] rounded-xl bg-muted px-3 py-2 whitespace-pre-wrap">
                  {question}
                </p>
                <p
                  data-testid="aggregate-answer"
                  className="leading-relaxed whitespace-pre-line"
                >
                  {reply.text}
                </p>
                {reply.chart && <AssistantPlot {...reply.chart} />}
                {turnReceipt && (
                  <div className="min-h-7">
                    <ExecutionLink receipt={turnReceipt} />
                  </div>
                )}
              </div>
            ))}
          </div>
          {!!promptsToShow?.length && (
            <div
              className="flex flex-wrap gap-1.5"
              data-testid="aggregate-prompts"
            >
              {promptsToShow.map((prompt) => (
                <button
                  type="button"
                  key={prompt}
                  onClick={() => ask(prompt)}
                  className="max-w-full rounded-lg border px-2.5 py-1.5 text-left text-xs hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
                >
                  {prompt}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
      <footer className="mx-auto w-full max-w-xl shrink-0 space-y-2 p-4 pt-2">
        <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
          <span>{t("traceAssistant.aggregate.local")}</span>
          {last && (
            <Button
              type="button"
              size="xs"
              variant="ghost"
              onClick={() => {
                setTurns([])
                setSelected(undefined)
                setText("")
                input.current?.focus()
              }}
            >
              <RotateCcw />
              {t("traceAssistant.clear")}
            </Button>
          )}
        </div>
        <div className="flex items-end gap-1.5 rounded-xl border bg-background p-2.5 focus-within:border-chart-1/70 focus-within:ring-2 focus-within:ring-chart-1/10">
          <textarea
            ref={input}
            data-testid="aggregate-input"
            aria-label={t("traceAssistant.question")}
            placeholder={t("traceAssistant.aggregate." + scope)}
            rows={2}
            maxLength={1000}
            className="min-w-0 flex-1 resize-none px-1 py-0.5 text-sm outline-none placeholder:text-muted-foreground"
            value={text}
            onChange={(event) => setText(event.target.value)}
            onKeyDown={(event) => {
              if (
                event.key === "Enter" &&
                !event.shiftKey &&
                !event.nativeEvent.isComposing
              ) {
                event.preventDefault()
                ask(text)
              }
            }}
          />
          <Button
            type="button"
            size="icon-sm"
            disabled={!text.trim()}
            aria-label={t("traceAssistant.send")}
            onClick={() => ask(text)}
          >
            <ArrowUp />
          </Button>
        </div>
      </footer>
    </div>
  )
}
