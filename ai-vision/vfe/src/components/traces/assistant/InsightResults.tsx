import { useTranslation } from "react-i18next"
import type { Answer } from "./answers"
import { AssistantPlot } from "./AssistantPlot"
import { formatDurationMs } from "../../traces-otel/format"
import type { EvidenceRow } from "./evidence"
import { FailureRuns } from "./FailureRuns"
import { groupMeasures, groupScore } from "./insights"

export function InsightResults({
  answer,
  rows: records,
  onInspect,
}: {
  answer: Answer
  rows: EvidenceRow[]
  onInspect: (id: string) => void
}) {
  const { t, i18n } = useTranslation()
  const { breakdown, coverage } = answer
  const total = records.length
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
          </div>
        ))}
      </div>
      {!!breakdown.runs?.length && (
        <FailureRuns
          runs={breakdown.runs}
          rows={records}
          onInspect={onInspect}
        />
      )}
    </>
  )
}
