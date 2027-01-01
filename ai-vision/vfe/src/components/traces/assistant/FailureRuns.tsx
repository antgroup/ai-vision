import { useState } from "react"
import { useTranslation } from "react-i18next"
import { ArrowUpRight, CircleAlert, CircleCheck } from "lucide-react"
import { TraceRecordControls } from "../shared/TraceRecordControls"
import type { EvidenceRow } from "./evidence"
import type { FailureRun } from "./grouping"

const key = "traceAssistant.insights.runs."

type Source = { rows: EvidenceRow[]; onInspect: (id: string) => void }

// A dense trace can hold hundreds of runs, and one run hundreds of calls.
function useRecordWindow(total: number) {
  const [limit, setLimit] = useState(5)
  return {
    limit,
    controls: (
      <TraceRecordControls
        shown={Math.min(limit, total)}
        total={total}
        onMore={() => setLimit(limit + 5)}
        onAll={() => setLimit(total)}
        onCollapse={() => setLimit(5)}
      />
    ),
  }
}

function CallLink({ item, rows, onInspect }: Source & { item: number }) {
  const { t } = useTranslation()
  const row = rows[item - 1]
  if (!row) return null
  return (
    <button
      type="button"
      data-testid="failure-run-call"
      onClick={() => onInspect(row.id)}
      title={(row.name || row.id) + " · " + row.id}
      aria-label={t(key + "open", { ref: item, name: row.name || row.id })}
      className="group inline-flex min-h-7 items-center gap-1 rounded-md border px-2 text-xs font-medium tabular-nums hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
    >
      [{item}]
      <ArrowUpRight
        aria-hidden="true"
        className="size-3.5 text-muted-foreground group-hover:text-foreground"
      />
    </button>
  )
}

function Run({ run, ...source }: Source & { run: FailureRun }) {
  const { t } = useTranslation()
  const { label, service, first, refs, successRef } = run
  const last = first + refs.length - 1
  const { limit, controls } = useRecordWindow(refs.length)
  return (
    <div data-testid="failure-run" className="space-y-1.5 py-2.5">
      <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
        <bdi className="min-w-0 font-medium">{label}</bdi>
        <span className="min-w-0 text-xs text-muted-foreground">
          {service ? <bdi>{service}</bdi> : t(key + "noService")}
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-1.5 text-xs tabular-nums">
        <CircleAlert
          aria-hidden="true"
          className="size-3.5 shrink-0 text-destructive"
        />
        <span>{t(key + "range", { first, last })}</span>
        {refs.slice(0, limit).map((ref) => (
          <CallLink key={ref} item={ref} {...source} />
        ))}
      </div>
      {controls}
      {successRef && (
        <div
          data-testid="failure-run-success"
          className="flex flex-wrap items-center gap-1.5 text-xs tabular-nums"
        >
          <CircleCheck
            aria-hidden="true"
            className="size-3.5 shrink-0 text-muted-foreground"
          />
          <span>{t(key + "next", { n: last + 1 })}</span>
          <CallLink item={successRef} {...source} />
        </div>
      )}
    </div>
  )
}

export function FailureRuns({
  runs,
  ...source
}: Source & { runs: FailureRun[] }) {
  const { t } = useTranslation()
  const { limit, controls } = useRecordWindow(runs.length)
  return (
    <section className="space-y-1.5" data-testid="failure-runs">
      <h4 className="text-xs font-medium text-muted-foreground">
        {t(key + "title")}
      </h4>
      <div className="divide-y rounded-lg border px-3">
        {runs.slice(0, limit).map((run) => (
          <Run key={run.refs[0]} run={run} {...source} />
        ))}
      </div>
      {controls}
      <p className="text-xs text-muted-foreground">
        {t(key + "order")}
        {runs.some((run) => run.successRef) && " " + t(key + "limit")}
      </p>
    </section>
  )
}
