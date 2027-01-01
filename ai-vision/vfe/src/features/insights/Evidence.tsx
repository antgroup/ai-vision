import { useState } from "react"
import { ArrowUpRight } from "lucide-react"
import { useTranslation } from "react-i18next"

import { Button } from "@/components/ui/button"
import { formatDuration } from "@/lib/formatters"
import { cn } from "@/lib/utils"
import type { Scope, Trace } from "./api"
import { sourceTraceUrl } from "./sourceTraceUrl"

function Sample({
  row,
  scope,
  comparison = false,
  timeZone,
}: {
  row: Trace
  scope: Scope
  comparison?: boolean
  timeZone?: string
}) {
  const { t, i18n } = useTranslation()
  return (
    <div className="min-w-0 space-y-1.5">
      {row.reason && (
        <>
          <div className="flex flex-wrap items-center gap-2 text-xs font-medium">
            <span
              className={cn(
                "size-2 rounded-full",
                row.outcome === "success"
                  ? "bg-chart-2"
                  : row.outcome === "problem"
                    ? "bg-chart-3"
                    : "bg-muted-foreground"
              )}
            />
            {t(
              "insights." +
                (comparison ? "comparison." : "outcomes.") +
                row.outcome
            )}
          </div>
          <p className="leading-relaxed wrap-anywhere">{row.reason}</p>
        </>
      )}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground tabular-nums">
        <time>
          {new Date(row.start_ms).toLocaleString(i18n.language, { timeZone })}
        </time>
        <span className={row.is_error ? "text-destructive" : ""}>
          {row.is_error === null
            ? t("insights.unknownStatus")
            : t(row.is_error ? "insights.failed" : "insights.ok")}
        </span>
        <span>
          {t("insights.duration")}{" "}
          {row.duration_ms === null ? "—" : formatDuration(row.duration_ms)}
        </span>
        <span>
          {t("insights.totalTokens")}{" "}
          {row.total_tokens?.toLocaleString(i18n.language) ?? "—"}
        </span>
        {row.truncated && <span>{t("insights.clipped")}</span>}
      </div>
      <a
        className="inline-flex max-w-full items-center gap-1 font-mono text-xs underline decoration-border underline-offset-4 hover:decoration-current"
        href={sourceTraceUrl(scope, row)}
        target="_blank"
        rel="noopener noreferrer"
      >
        <span className="wrap-anywhere">{row.trace_id}</span>
        <ArrowUpRight className="size-3 shrink-0" />
      </a>
    </div>
  )
}

export function Evidence({
  rows,
  cohort,
  timeZone,
  scope,
}: {
  rows: Trace[]
  cohort: Trace[]
  timeZone?: string
  scope: Scope
}) {
  const { t } = useTranslation()
  const [limit, setLimit] = useState(5)
  const byId = new Map(cohort.map((row) => [row.trace_id, row]))
  return (
    <section className="mb-4 rounded-lg bg-muted/40 p-3 text-sm sm:p-4">
      <h3 className="mb-1 font-medium">
        {t("insights.evidence")} · {rows.length}
      </h3>
      <ul className="divide-y">
        {rows.slice(0, limit).map((row) => {
          const comparison = byId.get(row.comparison_id)
          return (
            <li
              key={row.trace_id}
              className={cn("grid gap-4 py-3", comparison && "lg:grid-cols-2")}
            >
              <Sample row={row} scope={scope} timeZone={timeZone} />
              {comparison && (
                <div className="border-l-2 border-border pl-4">
                  <Sample
                    comparison
                    row={comparison}
                    scope={scope}
                    timeZone={timeZone}
                  />
                </div>
              )}
            </li>
          )
        })}
      </ul>
      {limit < rows.length && (
        <Button
          size="sm"
          variant="outline"
          onClick={() => setLimit(limit + 20)}
        >
          {t("insights.more")} · {limit} / {rows.length}
        </Button>
      )}
    </section>
  )
}
