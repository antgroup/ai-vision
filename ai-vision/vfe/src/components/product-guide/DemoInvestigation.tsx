import { useEffect, useRef, useState, type ReactNode } from "react"
import { useTranslation } from "react-i18next"
import { Button } from "@/components/ui/button"
import { analyze } from "@/components/traces/assistant/analysis"
import { answerLocally } from "@/components/traces/assistant/local"
import type { Answer } from "@/components/traces/assistant/answers"
import type { EvidenceRow } from "@/components/traces/assistant/evidence"
import { TraceAnswer } from "@/components/traces/assistant/TraceAnswer"
import type { DemoExercise } from "./useProductGuide"

export type InvestigationView = DemoExercise & {
  side: "A" | "B"
  compare: () => void
  selected?: string | null
  detail: ReactNode
}

export function DemoInvestigation({
  exercise,
  rows,
  onInspect,
}: {
  exercise: InvestigationView
  rows: EvidenceRow[]
  onInspect: (id: string) => void
}) {
  const { t } = useTranslation()
  const key = "productGuide.investigation."
  const [answer, setAnswer] = useState<Answer>()
  const [inspected, setInspected] = useState<string>()
  const [state, setState] = useState<"idle" | "loading" | "failed">("idle")
  const pending = useRef<AbortController | null>(null)
  useEffect(() => () => pending.current?.abort(), [])
  // 只走本地分析。每次切换 Trace 或数据快照都会卸载旧问题并取消正在运行的查询。
  async function ask() {
    pending.current?.abort()
    const controller = new AbortController()
    pending.current = controller
    setState("loading")
    try {
      const stats = await analyze(rows, controller.signal)
      if (controller.signal.aborted) return
      setAnswer(
        answerLocally({
          question: t(key + "ask"),
          rows,
          stats,
          scope: "spans",
          t,
        })
      )
      setState("idle")
    } catch {
      if (!controller.signal.aborted) setState("failed")
    }
  }
  const second = exercise.side === "A"
  const opened = !!inspected && inspected === exercise.selected
  const ready = !!answer && (second || !answer.refs.length || opened)
  let hint = "askB"
  if (second) hint = answer ? "repeat" : "askA"
  else if (opened) hint = "inspect"
  else if (answer) hint = answer.refs.length ? "open" : "compare"

  return (
    <section
      data-testid="demo-investigation"
      aria-label={t(key + "title")}
      className="flex h-full min-h-0 flex-col"
    >
      <div
        className={
          opened
            ? "max-h-[45%] shrink-0 overflow-auto border-b bg-muted/30"
            : "min-h-0 overflow-y-auto"
        }
      >
        <div className="mx-auto max-w-2xl space-y-4 px-5 py-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold">
              {t(key + "title")} · {t(key + "side", { side: exercise.side })}
            </h3>
            <Button variant="ghost" size="sm" onClick={exercise.resume}>
              {t(key + (second && answer ? "continue" : "skip"))}
            </Button>
          </div>
          <p className="text-sm text-muted-foreground">{t(key + hint)}</p>
          <div aria-live="polite">
            {!answer ? (
              <Button onClick={() => void ask()} disabled={state === "loading"}>
                {t(key + "ask")}
              </Button>
            ) : !opened ? (
              <TraceAnswer
                answer={answer}
                rows={rows}
                scope="spans"
                onInspect={(id) => {
                  setInspected(id)
                  onInspect(id)
                }}
              />
            ) : null}
            {state === "failed" && (
              <p role="alert" className="mt-2 text-sm text-destructive">
                {t(key + "retry")}
              </p>
            )}
          </div>
          {ready && (
            <Button
              size="sm"
              onClick={second ? exercise.project : exercise.compare}
            >
              {t(key + (second ? "project" : "switch"))}
            </Button>
          )}
        </div>
      </div>
      {opened && <div className="min-h-0 flex-1">{exercise.detail}</div>}
    </section>
  )
}
