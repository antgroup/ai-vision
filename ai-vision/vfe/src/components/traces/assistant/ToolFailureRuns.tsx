import { useState, type ReactNode } from "react"
import { useTranslation } from "react-i18next"
import { ArrowUpRight, CircleAlert } from "lucide-react"
import { TraceRecordControls } from "../shared/TraceRecordControls"
import type { EvidenceRow } from "./evidence"
import type { ToolFailureRun } from "./grouping"

// Bound the initial render for both many runs and a single long run.
function RunWindow<T>({
  items,
  children,
}: {
  items: T[]
  children: (item: T) => ReactNode
}) {
  const [limit, setLimit] = useState(5)
  return (
    <>
      {items.slice(0, limit).map(children)}
      <TraceRecordControls
        shown={Math.min(limit, items.length)}
        total={items.length}
        onMore={() => setLimit(limit + 5)}
        onAll={() => setLimit(items.length)}
        onCollapse={() => setLimit(5)}
      />
    </>
  )
}

export function ToolFailureRuns({
  runs,
  rows,
  onInspect,
}: {
  runs: ToolFailureRun[]
  rows: EvidenceRow[]
  onInspect: (id: string) => void
}) {
  const { t } = useTranslation()
  const key = "traceAssistant.insights.runs."
  function source(ref: number) {
    const row = rows[ref - 1]
    if (!row) return null
    const label = t(key + "source", { ref })
    return (
      <button
        type="button"
        key={ref}
        title={row.name + " · " + row.id}
        aria-label={[
          label,
          row.name,
          t("traceAssistant.status." + row.status),
        ].join(" · ")}
        className="inline-flex min-h-7 items-center gap-1 rounded-md border bg-background px-2 font-medium hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
        onClick={() => onInspect(row.id)}
      >
        {label}
        <ArrowUpRight
          className="size-3.5 text-muted-foreground"
          aria-hidden="true"
        />
      </button>
    )
  }
  return (
    <section className="space-y-2 rounded-lg border px-3 py-2.5 text-xs tabular-nums">
      <h4 className="flex items-center gap-1.5 text-sm font-medium">
        <CircleAlert
          aria-hidden="true"
          className="size-3.5 shrink-0 text-destructive"
        />
        {t(key + "title")}
      </h4>
      <RunWindow items={runs}>
        {({ first, refs, successRef }) => {
          const row = rows[refs[0] - 1]
          const last = first + refs.length - 1
          return (
            <div
              key={refs[0]}
              data-testid="tool-failure-run"
              className="space-y-1 border-t pt-2"
            >
              <div className="flex flex-wrap items-baseline gap-x-2">
                <bdi className="font-medium">{row.tool}</bdi>
                <span className="text-muted-foreground">
                  {t("dashboard.columns.service_name")} ·{" "}
                  <bdi>{row.service}</bdi>
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <span>{t(key + "range", { first, last })}</span>
                <RunWindow items={refs}>{source}</RunWindow>
              </div>
              {successRef && (
                <>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span>{t(key + "next", { position: last + 1 })}</span>
                    {source(successRef)}
                  </div>
                  <p className="text-muted-foreground">{t(key + "limit")}</p>
                </>
              )}
            </div>
          )
        }}
      </RunWindow>
    </section>
  )
}
