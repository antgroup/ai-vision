import { useTranslation } from "react-i18next"
import type { Answer } from "./answers"
import { AssistantPlot } from "./AssistantPlot"
import { formatDurationMs } from "../../traces-otel/format"
import { groupMeasures, groupScore } from "./insights"

export function InsightResults({
  answer,
  total,
  onInspect,
}: {
  answer: Answer
  total: number
  onInspect: (ref: number) => void
}) {
  const { t, i18n } = useTranslation()
  const { breakdown, coverage } = answer
  if (coverage)
    return (
      <dl
        data-testid="assistant-coverage"
        className="divide-y rounded-lg border px-3 text-sm"
      >
        {Object.entries(coverage).map(([field, value]) => (
          <div
            key={field}
            className="flex items-center justify-between gap-3 py-2"
          >
            <dt>{t("traceAssistant.insights.field." + field)}</dt>
            <dd className="flex items-center gap-3 tabular-nums">
              {value}/{total}
              <span
                className="h-1.5 w-16 overflow-hidden rounded-full bg-muted"
                aria-hidden="true"
              >
                <span
                  className="block h-full bg-chart-1"
                  style={{ width: `${(value / total) * 100}%` }}
                />
              </span>
            </dd>
          </div>
        ))}
      </dl>
    )
  if (!breakdown) return null
  const { sort, groups, kind } = breakdown
  const citation = (ref: number, label: string) => (
    <button
      type="button"
      key={ref}
      aria-label={`${label} [${ref}]`}
      onClick={() => onInspect(ref)}
      className="rounded px-1 text-chart-1 tabular-nums underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-ring"
    >
      [{ref}]
    </button>
  )
  const rows = groups.flatMap((group, i) => {
    const value = groupScore(group, sort)
    if (value < 0) return []
    return [
      {
        label:
          kind === "media"
            ? t("traceAssistant.kinds." + group.label)
            : group.label,
        tick: String(i + 1),
        value,
        display:
          sort === "latency"
            ? formatDurationMs(value)
            : sort === "rate"
              ? value.toLocaleString(i18n.language, {
                  style: "percent",
                  maximumFractionDigits: 1,
                })
              : value.toLocaleString(i18n.language),
      },
    ]
  })
  const plot = rows.length >= 2 && rows.some((row) => row.value > 0)
  return (
    <>
      {plot && (
        <AssistantPlot
          kind="column"
          rows={rows}
          title={t("traceAssistant.insights.ask." + sort, {
            dimension: t("traceAssistant.insights.kind." + kind),
          })}
        />
      )}
      <div
        data-testid="assistant-groups"
        className="divide-y rounded-lg border px-3"
      >
        {groups.map((group, i) => (
          <div
            key={group.label}
            className="space-y-1.5 py-2.5"
            data-testid="assistant-group-row"
          >
            <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
              <span className="min-w-0 font-medium">
                {plot && i + 1 + ". "}
                {group.kind === "media"
                  ? t("traceAssistant.kinds." + group.label)
                  : group.label}
              </span>
              <span className="text-xs text-muted-foreground tabular-nums">
                {t("traceAssistant.insights.calls", { n: group.total })}
              </span>
            </div>
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground tabular-nums">
              {groupMeasures(group, t).map((text, i) => (
                <span key={i}>{text}</span>
              ))}
            </div>
            {(sort === "errors" || sort === "rate") &&
              group.runs?.map((run) => (
                <div
                  key={run.failures[0]}
                  data-testid="assistant-failure-run"
                  className="flex flex-wrap items-center gap-1.5 pt-0.5 text-xs"
                >
                  <span className="inline-flex flex-wrap items-center gap-0.5 rounded-md bg-[var(--color-bg-error)] px-2 py-0.5 text-[var(--color-error)]">
                    <span>{t("traceAssistant.insights.consecutive")}</span>
                    {run.failures.map((ref) =>
                      citation(ref, t("traceAssistant.failed"))
                    )}
                  </span>
                  {run.nextSuccess && (
                    <span className="inline-flex flex-wrap items-center gap-0.5 rounded-md bg-[var(--color-bg-success)] px-2 py-0.5 text-[var(--color-success)]">
                      <span>{t("traceAssistant.insights.nextSuccess")}</span>
                      {citation(
                        run.nextSuccess,
                        t("traceAssistant.insights.nextSuccess")
                      )}
                    </span>
                  )}
                </div>
              ))}
          </div>
        ))}
      </div>
    </>
  )
}
