import { useTranslation } from "react-i18next"
import type { Answer } from "./answers"
import { groupMeasures } from "./insights"

export function InsightResults({
  answer,
  total,
}: {
  answer: Answer
  total: number
}) {
  const { t } = useTranslation()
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
  return (
    <div
      data-testid="assistant-groups"
      className="divide-y rounded-lg border px-3"
    >
      {breakdown.groups.map((group) => (
        <div
          key={group.label}
          className="space-y-1.5 py-2.5"
          data-testid="assistant-group-row"
        >
          <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
            <span className="min-w-0 font-medium">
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
  )
}
