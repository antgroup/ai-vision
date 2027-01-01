import { useTranslation } from "react-i18next"
import { ArrowUpRight, CircleAlert, CircleCheck } from "lucide-react"
import type { Answer } from "./answers"
import { AssistantPlot } from "./AssistantPlot"
import {
  formatRunRange,
  type ConsecutiveFailureSummary,
} from "./consecutiveFailures"
import type { EvidenceRow } from "./evidence"
import { formatDurationMs } from "../../traces-otel/format"
import { groupMeasures, groupScore } from "./insights"

function ConsecutiveRunsList({
  summary,
  rows,
  onInspect,
}: {
  summary: ConsecutiveFailureSummary
  rows: EvidenceRow[]
  onInspect: (id: string) => void
}) {
  const { t } = useTranslation()
  const key = "traceAssistant.insights."
  const hasImmediateSuccess = summary.runs.some(
    (run) => run.immediateSuccessRef !== null
  )
  return (
    <div
      data-testid="consecutive-failure-runs"
      className="space-y-2 rounded-md border border-destructive/20 bg-destructive/5 p-2.5 text-xs"
    >
      {summary.runCount > 1 && (
        <div className="space-y-0.5 text-muted-foreground tabular-nums">
          <p className="font-medium text-foreground">
            {t(key + "consecutiveRunsHeader", {
              runs: summary.runCount,
              failures: summary.failureCount,
              max: summary.maxRunLength,
            })}
          </p>
          {summary.runCount > summary.runs.length && (
            <p>
              {t(key + "consecutiveRunsTruncated", {
                first: summary.runs.length - 1,
                total: summary.runCount,
              })}
            </p>
          )}
        </div>
      )}
      {summary.runs.map((run) => {
        const firstRow = rows[run.firstRef - 1]
        const successRow =
          run.immediateSuccessRef !== null
            ? rows[run.immediateSuccessRef - 1]
            : undefined
        const elidedRefs = run.count > run.refs.length
        return (
          <div
            key={run.firstRef}
            data-testid="consecutive-failure-run"
            className="space-y-1.5 rounded border border-border/60 bg-background/80 p-2"
          >
            <div className="flex flex-wrap items-center gap-1.5">
              <CircleAlert
                className="size-3.5 shrink-0 text-destructive"
                aria-hidden="true"
              />
              <span className="font-medium tabular-nums">
                {t(key + "consecutiveRun", {
                  count: run.count,
                  range: formatRunRange(run),
                })}
              </span>
              {firstRow?.service && (
                <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">
                  {firstRow.service}
                </span>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              {run.refs.map((ref, idx) => {
                const row = rows[ref - 1]
                if (!row) return null
                const label = row.name || row.id
                return (
                  <span key={ref} className="inline-flex items-center gap-1.5">
                    {elidedRefs && idx === run.refs.length - 1 && (
                      <span
                        aria-hidden="true"
                        className="text-muted-foreground"
                      >
                        …
                      </span>
                    )}
                    <button
                      type="button"
                      data-testid="consecutive-failure-span"
                      data-span-ref={ref}
                      onClick={() => onInspect(row.id)}
                      title={label + " · " + row.id}
                      className="inline-flex max-w-full items-center gap-1 rounded border border-destructive/30 bg-background px-1.5 py-0.5 text-left text-xs hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
                    >
                      <span className="shrink-0 text-muted-foreground tabular-nums">
                        [{ref}]
                      </span>
                      <span className="truncate font-medium">{label}</span>
                      <ArrowUpRight
                        aria-hidden="true"
                        className="size-3 shrink-0 text-muted-foreground"
                      />
                    </button>
                  </span>
                )
              })}
            </div>
            {run.immediateSuccessRef !== null && successRow && (
              <div
                data-testid="consecutive-failure-immediate-success"
                className="flex flex-wrap items-center gap-1.5 border-t border-border/50 pt-1.5"
              >
                <CircleCheck
                  className="size-3.5 shrink-0 text-emerald-600 dark:text-emerald-400"
                  aria-hidden="true"
                />
                <span className="text-muted-foreground">
                  {t(key + "immediateSuccess")}
                </span>
                <button
                  type="button"
                  data-testid="consecutive-success-span"
                  data-span-ref={run.immediateSuccessRef}
                  onClick={() => onInspect(successRow.id)}
                  title={
                    (successRow.name || successRow.id) + " · " + successRow.id
                  }
                  className="inline-flex max-w-full items-center gap-1 rounded border border-emerald-500/30 bg-background px-1.5 py-0.5 text-left text-xs hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
                >
                  <span className="shrink-0 text-muted-foreground tabular-nums">
                    [{run.immediateSuccessRef}]
                  </span>
                  <span className="truncate font-medium">
                    {successRow.name || successRow.id}
                  </span>
                  <ArrowUpRight
                    aria-hidden="true"
                    className="size-3 shrink-0 text-muted-foreground"
                  />
                </button>
              </div>
            )}
          </div>
        )
      })}
      {hasImmediateSuccess && (
        <p
          data-testid="consecutive-recovery-note"
          className="text-[11px] leading-relaxed text-muted-foreground"
        >
          {t(key + "immediateSuccessNote")}
        </p>
      )}
    </div>
  )
}

export function InsightResults({
  answer,
  rows,
  total,
  onInspect,
}: {
  answer: Answer
  rows: EvidenceRow[]
  total: number
  onInspect: (id: string) => void
}) {
  const { t, i18n } = useTranslation()
  const { breakdown, coverage, consecutiveFailures } = answer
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
  if (!breakdown) {
    if (!consecutiveFailures?.length) return null
    return (
      <div
        data-testid="assistant-consecutive-failures"
        className="divide-y rounded-lg border px-3"
      >
        {consecutiveFailures.map((group) => (
          <div
            key={group.label}
            className="space-y-1.5 py-2.5"
            data-testid="assistant-consecutive-group"
          >
            <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
              <span className="min-w-0 font-medium">{group.label}</span>
              <span className="text-xs text-muted-foreground tabular-nums">
                {t("traceAssistant.insights.calls", { n: group.total })}
              </span>
            </div>
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground tabular-nums">
              <span>
                {t("traceAssistant.insights.failures", {
                  n: group.errors,
                  total: group.knownStatus,
                  rate: group.knownStatus
                    ? Number(
                        ((group.errors * 100) / group.knownStatus).toFixed(1)
                      )
                    : 0,
                })}
              </span>
            </div>
            <ConsecutiveRunsList
              summary={group.summary}
              rows={rows}
              onInspect={onInspect}
            />
          </div>
        ))}
      </div>
    )
  }
  const { sort, groups, kind, consecutiveOnly } = breakdown
  const chartRows = consecutiveOnly
    ? []
    : groups.flatMap((group, i) => {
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
            {group.consecutiveFailures && (
              <ConsecutiveRunsList
                summary={group.consecutiveFailures}
                rows={rows}
                onInspect={onInspect}
              />
            )}
          </div>
        ))}
      </div>
    </>
  )
}
