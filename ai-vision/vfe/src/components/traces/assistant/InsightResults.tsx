import { ArrowUpRight, CheckCircle2, CircleAlert } from "lucide-react"
import { useTranslation } from "react-i18next"
import type { Answer } from "./answers"
import { AssistantPlot } from "./AssistantPlot"
import type { EvidenceRow } from "./evidence"
import { formatDurationMs } from "../../traces-otel/format"
import { groupMeasures, groupScore } from "./insights"

export function InsightResults({
  answer,
  rows,
  total,
  onInspect,
}: {
  answer: Answer
  rows?: EvidenceRow[]
  total: number
  onInspect?: (id: string) => void
}) {
  const { t, i18n } = useTranslation()
  const { breakdown, consecutiveFailures, coverage } = answer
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
  const renderSpanButton = (ref: number, variant: "failure" | "success") => {
    const row = rows?.[ref - 1]
    const label = row ? row.name || row.id : `[${ref}]`
    return (
      <button
        key={ref}
        type="button"
        data-testid={
          variant === "failure"
            ? "consecutive-failure-span"
            : "consecutive-failure-success-span"
        }
        disabled={!row || !onInspect}
        onClick={() => row && onInspect?.(row.id)}
        title={row ? `${label} · ${row.id}` : `[${ref}]`}
        className="inline-flex items-center gap-1 rounded-md border bg-background px-2 py-0.5 text-xs font-medium tabular-nums hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50"
      >
        {variant === "failure" ? (
          <CircleAlert
            className="size-3 shrink-0 text-destructive"
            aria-hidden="true"
          />
        ) : (
          <CheckCircle2
            className="size-3 shrink-0 text-emerald-600 dark:text-emerald-400"
            aria-hidden="true"
          />
        )}
        <span>[{ref}]</span>
        <ArrowUpRight
          className="size-3 shrink-0 text-muted-foreground"
          aria-hidden="true"
        />
      </button>
    )
  }
  const consecutiveSection =
    consecutiveFailures && consecutiveFailures.runs.length > 0 ? (
      <div
        data-testid="assistant-consecutive-failures"
        className="space-y-2 rounded-lg border px-3 py-2.5"
      >
        <p className="text-xs font-medium text-muted-foreground">
          {t("traceAssistant.insights.consecutiveHeading")}
        </p>
        <div className="divide-y">
          {consecutiveFailures.runs.map((run) => {
            const totals = consecutiveFailures.totals[run.tool]
            const runKey = [
              run.service ?? "",
              run.tool,
              run.refs[0],
              run.refs[run.refs.length - 1],
            ].join(":")
            return (
              <div
                key={runKey}
                data-testid="assistant-consecutive-run"
                className="space-y-2 py-2.5 first:pt-0 last:pb-0"
              >
                <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
                  <span className="min-w-0 font-medium">
                    {run.service ? `${run.service} / ${run.tool}` : run.tool}
                  </span>
                  {totals && totals.knownStatus > 0 && (
                    <span className="text-xs text-muted-foreground tabular-nums">
                      {t("traceAssistant.insights.failures", {
                        n: totals.errors,
                        total: totals.knownStatus,
                        rate: Number(
                          ((totals.errors * 100) / totals.knownStatus).toFixed(
                            1
                          )
                        ),
                      })}
                    </span>
                  )}
                </div>
                <div className="space-y-1.5">
                  <p className="text-xs text-muted-foreground tabular-nums">
                    {t("traceAssistant.insights.consecutiveRange", {
                      n: run.refs.length,
                      start: run.refs[0],
                      end: run.refs[run.refs.length - 1],
                    })}
                  </p>
                  <div className="flex flex-wrap gap-1.5">
                    {run.refs.map((ref) => renderSpanButton(ref, "failure"))}
                  </div>
                </div>
                {run.immediateSuccessRef !== undefined && (
                  <div
                    data-testid="consecutive-immediate-success"
                    className="flex flex-wrap items-center gap-2 pt-0.5 text-xs text-muted-foreground"
                  >
                    <span>{t("traceAssistant.insights.immediateSuccess")}</span>
                    {renderSpanButton(run.immediateSuccessRef, "success")}
                  </div>
                )}
              </div>
            )
          })}
        </div>
        {consecutiveFailures.runs.some(
          (run) => run.immediateSuccessRef !== undefined
        ) && (
          <p
            data-testid="consecutive-recovery-note"
            className="text-xs text-muted-foreground"
          >
            {t("traceAssistant.insights.consecutiveRecoveryNote")}
          </p>
        )}
      </div>
    ) : null

  if (!breakdown) return consecutiveSection
  const { sort, groups, kind } = breakdown
  const chartRows = groups.flatMap((group, i) => {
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
  const plot = chartRows.length >= 2 && chartRows.some((row) => row.value > 0)
  return (
    <>
      {plot && (
        <AssistantPlot
          kind="column"
          rows={chartRows}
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
              {groupMeasures(group, t).map((text, idx) => (
                <span key={idx}>{text}</span>
              ))}
            </div>
          </div>
        ))}
      </div>
      {consecutiveSection}
    </>
  )
}
