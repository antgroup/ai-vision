import { useEffect, useState } from "react"
import { useTranslation } from "react-i18next"

import { formatDuration } from "@/lib/formatters"
import { Badge } from "@/components/ui/badge"
import type { AttemptProgress, EvaluationStage } from "../types"

const phases: EvaluationStage[] = [
  "prepare",
  "traces",
  "select",
  "precheck",
  "evaluate",
  "write",
  "finish",
]
const staleAfter = 12_000

function duration(ms: number) {
  return ms < 1000 ? `${ms} ms` : formatDuration(ms)
}

export function TaskProgressRows({
  progress: p,
  disconnected,
}: {
  progress: AttemptProgress
  disconnected: boolean
}) {
  const { t, i18n } = useTranslation()
  const [expired, setExpired] = useState(false)
  // The server supplies the age. A delayed fetch or an offline tab can still expire locally.
  useEffect(() => {
    const timer = window.setTimeout(
      () => setExpired(true),
      Math.max(0, staleAfter - p.age_ms)
    )
    return () => window.clearTimeout(timer)
  }, [p.age_ms])

  const stale = expired || p.age_ms >= staleAfter || disconnected
  const total = p.samples_total
  const rate = p.recent_samples_per_second.toLocaleString(
    i18n.resolvedLanguage,
    { maximumFractionDigits: 2 }
  )
  const active = p.evaluators.find((item) => item.active_ms !== null)
  const label = "diagnose.job.task.progress"
  const checkPct =
    p.checks_total > 0
      ? Math.min(100, (100 * p.checks_done) / p.checks_total)
      : 0
  return (
    <dd className="col-span-full my-1.5 min-w-0">
      <div className="space-y-3 rounded-xl border border-border/80 bg-muted/20 p-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="text-xs font-medium text-muted-foreground">
              {t(`${label}.stage`)}
            </span>
            <Badge variant="secondary" className="text-xs font-medium">
              {t(`${label}.${p.stage}`)}
            </Badge>
            {active && active.active_ms !== null && (
              <span className="inline-flex min-w-0 flex-wrap items-center gap-1.5 rounded-md border border-amber-300/70 bg-amber-50/80 px-2 py-0.5 text-xs text-amber-950 dark:border-amber-800/60 dark:bg-amber-950/30 dark:text-amber-100">
                {active.name || active.uuid}{" "}
                <span className="font-mono font-medium tabular-nums">
                  {duration(active.active_ms)}
                </span>
              </span>
            )}
          </div>
          {stale && (
            <Badge variant="outline" role="status" className="text-xs">
              {t(`${label}.stale`)}
            </Badge>
          )}
        </div>

        {total !== null && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="min-w-0 space-y-1.5">
              <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
                <span className="text-muted-foreground">
                  {t(`${label}.samples`)}
                </span>
                <span className="font-mono font-semibold tabular-nums">
                  {p.samples_done} / {total}
                </span>
              </div>
              {total > 0 && (
                <div
                  className="h-1.5 w-full overflow-hidden rounded-full bg-muted"
                  role="progressbar"
                  aria-label={t(`${label}.samples`)}
                  aria-valuenow={p.samples_done}
                  aria-valuemax={total}
                >
                  <div
                    className="h-full rounded-full bg-primary transition-[width]"
                    style={{ width: `${Math.min(100, (100 * p.samples_done) / total)}%` }}
                  />
                </div>
              )}
              {!stale && (
                <p className="text-[11px] text-muted-foreground tabular-nums">
                  {t(`${label}.throughput`, { rate })}
                </p>
              )}
            </div>

            <div className="min-w-0 space-y-1.5">
              <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
                <span className="text-muted-foreground">
                  {t(`${label}.checks`)}
                </span>
                <span className="font-mono font-semibold tabular-nums">
                  {p.checks_done} / {p.checks_total}
                </span>
              </div>
              {p.checks_total > 0 && (
                <div
                  aria-hidden="true"
                  className="h-1.5 w-full overflow-hidden rounded-full bg-muted"
                >
                  <div
                    className="h-full rounded-full bg-primary/70 transition-[width]"
                    style={{ width: `${checkPct}%` }}
                  />
                </div>
              )}
              {p.checks_skipped > 0 && (
                <p className="text-[11px] text-muted-foreground tabular-nums">
                  {t(`${label}.skipped`, { count: p.checks_skipped })}
                </p>
              )}
            </div>
          </div>
        )}

        <div className="space-y-2 border-t border-border/60 pt-2.5 text-xs">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <span className="shrink-0 font-medium text-muted-foreground">
              {t(`${label}.timings`)}
            </span>
            <div className="flex flex-wrap items-center gap-1.5">
              {phases.map((stage) => {
                const ms = p.stage_ms[stage]
                if (ms === undefined || (ms < 1 && stage !== p.stage)) return null
                return (
                  <span
                    key={stage}
                    className="inline-flex items-center gap-1 rounded-md border border-border/70 bg-background px-2 py-0.5"
                  >
                    <span className="text-muted-foreground">
                      {t(`${label}.${stage}`)}
                    </span>
                    <span className="font-mono font-medium tabular-nums">
                      {duration(ms)}
                    </span>
                  </span>
                )
              })}
            </div>
          </div>

          {p.evaluators.length > 0 && (
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
              <span className="shrink-0 font-medium text-muted-foreground">
                {t(`${label}.work`)}
              </span>
              <div className="flex flex-wrap items-center gap-1.5">
                {p.evaluators.length > 1 && (
                  <span className="inline-flex items-center rounded-md bg-muted px-2 py-0.5 font-mono font-semibold tabular-nums">
                    {duration(p.evaluator_work_ms)}
                  </span>
                )}
                {p.evaluators.map((item) => (
                  <span
                    className="inline-flex min-w-0 items-center gap-1 rounded-md border border-border/70 bg-background px-2 py-0.5"
                    key={item.uuid}
                  >
                    <span className="text-muted-foreground">
                      {item.name || item.uuid}
                    </span>
                    <span className="font-mono font-medium tabular-nums">
                      {duration(item.work_ms)}
                    </span>
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </dd>
  )
}
