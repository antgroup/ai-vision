import { useMemo } from "react"
import { ChevronRight, Activity } from "lucide-react"
import { useTranslation } from "react-i18next"
import type { Analysis, Scope } from "./analysis"
import { insightQuestion, leads, type Insight } from "./insights"

export function LocalSuggestions({
  stats,
  scope,
  ask,
  after,
}: {
  stats: Analysis
  scope: Scope
  ask: (question: string) => void
  after?: string
}) {
  const { t } = useTranslation()
  const { featured, dimensions } = useMemo(
    () => leads(stats, scope, t),
    [stats, scope, t]
  )
  const key = "traceAssistant.insights."
  if (after) {
    const next = featured.find(({ id }) => insightQuestion(id, t) !== after)
    if (!next) return null
    const question = insightQuestion(next.id, t)
    return (
      <button
        type="button"
        className="rounded-full border px-3 py-1.5 text-left text-xs text-muted-foreground hover:bg-muted"
        onClick={() => ask(question)}
      >
        {question}
      </button>
    )
  }
  const other: Insight[] = dimensions
    .filter((kind) => !featured.some((x) => x.id === kind + "-count"))
    .map((kind): Insight => `${kind}-count`)
  if (!featured.some((x) => x.id === "coverage")) other.push("coverage")
  return (
    <div className="space-y-3">
      {featured.length > 0 && (
        <div className="divide-y rounded-xl border bg-muted/20">
          {featured.map(({ id, hint, label }) => {
            const question = insightQuestion(id, t)
            return (
              <button
                key={id}
                type="button"
                data-testid={"ask-insight-" + id}
                className="flex w-full items-center gap-3 px-3 py-2.5 text-left hover:bg-muted/70 focus-visible:outline-2 focus-visible:outline-ring"
                onClick={() => ask(question)}
              >
                <Activity
                  className="size-4 shrink-0 text-chart-1"
                  aria-hidden="true"
                />
                <span className="min-w-0 flex-1 space-y-1">
                  <span className="block text-sm font-medium">{question}</span>
                  <span className="flex flex-wrap items-baseline gap-x-1 text-xs text-muted-foreground tabular-nums">
                    {label && (
                      <bdi className="max-w-full truncate font-medium">
                        {label}
                      </bdi>
                    )}
                    <span>{hint}</span>
                  </span>
                </span>
                <ChevronRight
                  className="size-4 shrink-0 text-muted-foreground"
                  aria-hidden="true"
                />
              </button>
            )
          })}
        </div>
      )}
      {other.length > 0 && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
          {dimensions.length > 0 && (
            <span className="text-muted-foreground">{t(key + "group")}</span>
          )}
          {other.map((id) => (
            <button
              key={id}
              type="button"
              className={
                "min-h-7 font-medium text-chart-1 hover:underline" +
                (id === "coverage" && dimensions.length ? " ml-auto" : "")
              }
              data-testid={"ask-insight-" + id}
              onClick={() => ask(insightQuestion(id, t))}
            >
              {t(
                key +
                  (id === "coverage" ? "quality" : "kind." + id.split("-")[0])
              )}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
