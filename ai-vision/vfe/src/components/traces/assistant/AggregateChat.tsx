import { useLayoutEffect, useRef, useState, type ReactNode } from "react"
import { ArrowUpRight } from "lucide-react"
import { useTranslation } from "react-i18next"
import { QuestionDraftDialog } from "./QuestionDraftDialog"
import { AggregateComposer } from "./AggregateComposer"
import type { AggregateQuestion, AggregateReply } from "./aggregateTypes"
import type { AssistantTrace, TraceReceipt } from "./execution"
import { AssistantPlot } from "./AssistantPlot"
import { CostComparisonChart } from "./CostComparisonChart"
import { ExecutionLink } from "./ExecutionLink"

import { appendTurn, type AggregateThread } from "./useAggregateSession"

export type AggregateControls = {
  draft: string
  setDraft: (text: string) => void
  onReset: () => void
  route?: (
    question: string,
    context?: AggregateReply,
    unanswered?: AggregateQuestion
  ) => boolean
  startQuestion: (total: number) => AssistantTrace | undefined
}

type Props = AggregateControls & {
  thread: AggregateThread
  setThread: (thread: AggregateThread) => void
  scope: "window" | "cost"
  total: number
  receipt?: TraceReceipt
  prompts?: string[]
  guideAttributes?: Record<string, string>
  answer: (question: string, previous?: AggregateReply) => AggregateReply
  children: (select: (topic: string) => void) => ReactNode
}

// One conversation per validated snapshot. Amounts, model names and text
// stay in memory, outside the page journal and the model request path.
export function AggregateChat({
  scope,
  thread,
  setThread,
  draft,
  setDraft,
  onReset,
  startQuestion,
  total,
  receipt,
  prompts,
  guideAttributes,
  answer,
  route,
  children,
}: Props) {
  const { t } = useTranslation()
  const { turns, selected } = thread
  const input = useRef<HTMLTextAreaElement>(null)
  const [replacement, setReplacement] = useState<string>()
  const viewport = useRef<HTMLDivElement>(null)
  const latest = useRef<HTMLDivElement>(null)
  const last = turns.at(-1)
  const unanswered = last?.unanswered
  const promptsToShow =
    selected || !total || unanswered || last?.reply.choices
      ? []
      : (last?.reply.followUps ?? prompts)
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

  function ask(raw: string, reset = false, display?: string) {
    const question = raw.trim()
    const context = reset
      ? undefined
      : selected
        ? { topic: selected, supported: true, text: "" }
        : last?.reply
    if (!question) return
    // Clarifying a previous turn should leave an unrelated draft intact.
    if (!display) setDraft("")
    if (
      route?.(question, context, selected || reset ? undefined : unanswered)
    ) {
      if (selected) setThread({ turns })
      return
    }
    if (!total) return
    const trace = startQuestion(total)
    const reply = answer(question, context)
    trace?.next("answer.local")
    const turn = {
      question: display ?? question,
      reply,
      receipt: trace?.finish(reply.supported ? "answered" : "insufficient"),
    }
    setThread({ turns: appendTurn(turns, turn) })
  }

  return (
    <div
      className="flex h-full min-h-0 flex-col"
      data-testid="aggregate-chat"
      {...guideAttributes}
    >
      <div
        ref={viewport}
        className="relative min-h-0 flex-1 overflow-y-auto overscroll-contain"
      >
        <div className="mx-auto max-w-xl space-y-3 p-4 text-sm [overflow-wrap:anywhere]">
          {children((topic) => setThread({ turns, selected: topic }))}
          {receipt && (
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
                {reply.comparison ? (
                  <CostComparisonChart {...reply.comparison} />
                ) : (
                  reply.chart && <AssistantPlot {...reply.chart} />
                )}
                {turnReceipt && (
                  <div className="min-h-7">
                    <ExecutionLink receipt={turnReceipt} />
                  </div>
                )}
              </div>
            ))}
          </div>
          {!!total && !!last?.reply.choices?.length && (
            <div
              data-testid="assistant-options"
              className="flex flex-wrap gap-2"
            >
              {last.reply.choices.map(({ label, question, reset }) => (
                <button
                  type="button"
                  key={label}
                  className="max-w-full rounded-lg border px-3 py-2 text-left text-sm break-all text-primary hover:bg-muted"
                  onClick={() => ask(question, reset, label)}
                >
                  {label}
                </button>
              ))}
            </div>
          )}
          {!!promptsToShow?.length && (
            <div
              className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,12rem),1fr))] gap-2"
              data-testid="aggregate-prompts"
            >
              {promptsToShow.map((prompt) => (
                <button
                  type="button"
                  key={prompt}
                  onClick={() =>
                    draft.trim() ? setReplacement(prompt) : ask(prompt)
                  }
                  className="flex min-h-10 items-center justify-between gap-2 rounded-lg border px-3 py-2 text-left text-xs leading-5 hover:border-chart-1/40 hover:bg-chart-1/5 focus-visible:outline-2 focus-visible:outline-ring"
                >
                  {prompt}
                  <ArrowUpRight
                    aria-hidden="true"
                    className="size-3.5 shrink-0 text-muted-foreground"
                  />
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
      {replacement && (
        <QuestionDraftDialog
          input={input}
          question={replacement}
          onCancel={() => setReplacement(undefined)}
          onReplace={() => {
            setDraft(replacement)
          }}
        />
      )}
      <AggregateComposer
        inputRef={input}
        scope={scope}
        text={draft}
        setText={setDraft}
        disabled={!total && !(unanswered && route)}
        onSubmit={ask}
        onClear={
          last
            ? () => {
                setThread({ turns: [] })
                setDraft("")
                onReset()
              }
            : undefined
        }
      />
    </div>
  )
}
