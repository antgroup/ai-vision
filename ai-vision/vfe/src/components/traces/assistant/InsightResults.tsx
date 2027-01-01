import { useTranslation } from "react-i18next"
import { ArrowUpRight, CheckCircle2, CircleAlert } from "lucide-react"
import type { Answer } from "./answers"
import type { EvidenceRow } from "./evidence"
import { AssistantPlot } from "./AssistantPlot"
import { formatDurationMs } from "../../traces-otel/format"
import { groupMeasures, groupScore } from "./insights"

export function InsightResults({
  answer,
  total,
  rows,
  onInspect,
}: {
  answer: Answer
  total: number
  rows?: EvidenceRow[]
  onInspect?: (id: string) => void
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
  const consecutiveSection = consecutiveFailures?.length ? (
    <div
      data-testid="assistant-consecutive-failures"
      className="space-y-2 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2.5 text-xs"
    >
      <p className="font-medium text-foreground">
        {t("traceAssistant.insights.consecutive.title")}
      </p>
      <div className="divide-y divide-border/60">
        {consecutiveFailures.map((run) => {
          const runKey = `${run.parentId ?? "root"}:${run.service ?? ""}:${run.tool}:${run.refs.join(",")}`
          const successRow =
            run.immediateSuccessRef !== null
              ? rows?.[run.immediateSuccessRef - 1]
              : undefined
          return (
            <div
              key={runKey}
              data-testid="consecutive-failure-run"
              className="space-y-1.5 py-2 first:pt-0 last:pb-0"
            >
              <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
                <span className="flex min-w-0 flex-wrap items-center gap-1.5 font-medium text-foreground">
                  <CircleAlert
                    className="size-3.5 shrink-0 text-destructive"
                    aria-hidden="true"
                  />
                  <bdi className="truncate">{run.tool}</bdi>
                  {run.service && (
                    <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] font-normal text-muted-foreground">
                      {run.service}
                    </span>
                  )}
                </span>
                <span className="text-muted-foreground tabular-nums">
                  {t("traceAssistant.insights.consecutive.range", {
                    start: run.startPosition,
                    end: run.endPosition,
                  })}{" "}
                  ·{" "}
                  {t("traceAssistant.insights.consecutive.count", {
                    n: run.refs.length,
                  })}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {run.refs.map((ref) => {
                  const row = rows?.[ref - 1]
                  const label = row?.name || row?.id || run.tool
                  return (
                    <button
                      key={ref}
                      type="button"
                      data-testid="consecutive-failure-span"
                      disabled={!row || !onInspect}
                      onClick={() => row && onInspect?.(row.id)}
                      title={row ? `${label} · ${row.id}` : undefined}
                      className="inline-flex min-h-7 items-center gap-1 rounded border bg-background px-2 py-0.5 font-medium text-foreground tabular-nums hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-60"
                    >
                      <span>[{ref}]</span>
                      <ArrowUpRight
                        aria-hidden="true"
                        className="size-3 shrink-0 text-muted-foreground"
                      />
                    </button>
                  )
                })}
              </div>
              {run.immediateSuccessRef !== null && (
                <div
                  data-testid="consecutive-failure-success"
                  className="flex flex-wrap items-center gap-1.5 text-muted-foreground"
                >
                  <CheckCircle2
                    className="size-3.5 shrink-0 text-emerald-600 dark:text-emerald-400"
                    aria-hidden="true"
                  />
                  <span>
                    {t("traceAssistant.insights.consecutive.immediateSuccess", {
                      pos: run.immediateSuccessPosition,
                    })}
                  </span>
                  <button
                    type="button"
                    data-testid="consecutive-failure-recovery"
                    disabled={!successRow || !onInspect}
                    onClick={() => successRow && onInspect?.(successRow.id)}
                    title={
                      successRow
                        ? `${successRow.name || successRow.id} · ${successRow.id}`
                        : undefined
                    }
                    className="inline-flex min-h-7 items-center gap-1 rounded border bg-background px-2 py-0.5 font-medium text-foreground tabular-nums hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-60"
                  >
                    <span>[{run.immediateSuccessRef}]</span>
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
      </div>
      {consecutiveFailures.some((run) => run.immediateSuccessRef !== null) && (
        <p
          data-testid="consecutive-failure-note"
          className="text-muted-foreground"
        >
          {t("traceAssistant.insights.consecutive.note")}
        </p>
      )}
    </div>
  ) : null
  if (!breakdown) return consecutiveSection
  const { sort, groups, kind } = breakdown
  const plotRows = groups.flatMap((group, i) => {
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
  const plot = plotRows.length >= 2 && plotRows.some((row) => row.value > 0)
  return (
    <>
      {plot && (
        <AssistantPlot
          kind="column"
          rows={plotRows}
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
      {consecutiveSection}
    </>
  )
}
