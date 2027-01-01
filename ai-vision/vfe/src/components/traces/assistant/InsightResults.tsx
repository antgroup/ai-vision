import { useState, type ReactNode } from "react"
import { ArrowUpRight, CircleAlert } from "lucide-react"
import { useTranslation } from "react-i18next"
import type { Answer } from "./answers"
import type { ConsecutiveRun } from "./consecutiveFailures"
import type { EvidenceRow } from "./evidence"
import { AssistantPlot } from "./AssistantPlot"
import { formatDurationMs } from "../../traces-otel/format"
import { TraceRecordControls } from "../shared/TraceRecordControls"
import { groupMeasures, groupScore } from "./insights"

type EvidenceProps = {
  rows: EvidenceRow[]
  onInspect: (id: string) => void
}

function RunList<T>({
  items,
  children,
}: {
  items: T[]
  children: (item: T) => ReactNode
}) {
  const [limit, setLimit] = useState(5)
  const shown = items.slice(0, limit)
  return (
    <>
      {shown.map(children)}
      <TraceRecordControls
        shown={shown.length}
        total={items.length}
        onMore={() => setLimit(limit + 5)}
        onAll={() => setLimit(items.length)}
        onCollapse={() => setLimit(5)}
      />
    </>
  )
}

function FailureRun({
  run,
  rows,
  onInspect,
}: EvidenceProps & { run: ConsecutiveRun }) {
  const { t } = useTranslation()
  const key = "traceAssistant.insights."
  function evidence(ref: number) {
    const row = rows[ref - 1]
    const label = row.name || row.id
    const failed = row.status === "error"
    return (
      <button
        key={ref}
        type="button"
        data-testid="consecutive-evidence"
        data-role={failed ? "failure" : "success"}
        onClick={() => onInspect(row.id)}
        title={label + " · " + row.id}
        className="group flex w-full min-w-0 items-center gap-2 rounded-md px-1.5 py-2 text-left hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
      >
        <span className="text-xs text-muted-foreground tabular-nums">
          [{ref}]
        </span>
        {failed && (
          <CircleAlert
            className="size-3.5 shrink-0 text-destructive"
            aria-label={t("traceAssistant.failed")}
          />
        )}
        <bdi className="min-w-0 flex-1 truncate font-medium">{label}</bdi>
        <ArrowUpRight
          aria-hidden="true"
          className="size-3.5 shrink-0 text-muted-foreground group-hover:text-foreground"
        />
      </button>
    )
  }
  return (
    <div data-testid="consecutive-run" className="space-y-1.5 py-2.5">
      <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
        <bdi className="min-w-0 font-medium">{run.label}</bdi>
        {(run.service || run.mcp) && (
          <bdi className="min-w-0 text-xs text-muted-foreground">
            {[run.service, run.mcp].filter(Boolean).join(" · ")}
          </bdi>
        )}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground tabular-nums">
        <span>
          {t(key + "consecutiveRange", {
            start: run.start,
            end: run.end,
            count: run.refs.length,
          })}
        </span>
        <span>
          {t(key + "consecutiveTotal", {
            errors: run.toolErrors,
            known: run.toolKnown,
          })}
        </span>
      </div>
      <div>
        <RunList items={run.refs}>{evidence}</RunList>
      </div>
      {run.success && (
        <div data-testid="consecutive-success" className="border-t pt-2">
          <p className="text-xs font-medium">
            {t(key + "consecutiveSuccess", { position: run.success.position })}
          </p>
          {evidence(run.success.ref)}
          <p className="text-xs text-muted-foreground">
            {t(key + "consecutiveRecoveryCaveat")}
          </p>
        </div>
      )}
    </div>
  )
}

export function InsightResults({
  answer,
  total,
  rows: evidence,
  onInspect,
}: EvidenceProps & {
  answer: Answer
  total: number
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
  if (consecutiveFailures)
    return (
      <div
        data-testid="assistant-consecutive"
        className="divide-y rounded-lg border px-3"
      >
        <RunList items={consecutiveFailures.runs}>
          {(run) => (
            <FailureRun
              key={run.refs[0]}
              run={run}
              rows={evidence}
              onInspect={onInspect}
            />
          )}
        </RunList>
      </div>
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
    </>
  )
}
