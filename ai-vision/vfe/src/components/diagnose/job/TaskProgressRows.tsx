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
  return (
    <>
      <dt className="text-muted-foreground">{t(`${label}.stage`)}</dt>
      <dd className="flex flex-wrap items-center gap-2">
        <Badge variant="secondary" className="text-xs font-medium">
          {t(`${label}.${p.stage}`)}
        </Badge>
        {active && active.active_ms !== null && (
          <span className="inline-flex min-w-0 flex-wrap items-center gap-1.5 rounded-md border bg-muted/40 px-2 py-0.5 text-xs">
            {active.name || active.uuid}{" "}
            <span className="font-mono text-muted-foreground tabular-nums">
              {duration(active.active_ms)}
            </span>
          </span>
        )}
        {stale && (
          <Badge variant="outline" role="status" className="text-xs">
            {t(`${label}.stale`)}
          </Badge>
        )}
      </dd>
      {total !== null && (
        <>
          <dt className="text-muted-foreground">{t(`${label}.samples`)}</dt>
          <dd className="flex flex-wrap items-center gap-x-3 gap-y-1.5 tabular-nums">
            <span className="font-medium">
              {p.samples_done} / {total}
            </span>
            {total > 0 && (
              <div
                className="h-1.5 min-w-24 flex-1 overflow-hidden rounded-full bg-muted"
                role="progressbar"
                aria-label={t(`${label}.samples`)}
                aria-valuenow={p.samples_done}
                aria-valuemax={total}
              >
                <div
                  className="h-full rounded-full bg-primary transition-[width]"
                  style={{ width: `${(100 * p.samples_done) / total}%` }}
                />
              </div>
            )}
            {!stale && (
              <span className="text-muted-foreground">
                {t(`${label}.throughput`, { rate })}
              </span>
            )}
          </dd>
          <dt className="text-muted-foreground">{t(`${label}.checks`)}</dt>
          <dd className="tabular-nums">
            {p.checks_done} / {p.checks_total}
            {p.checks_skipped > 0 && (
              <span className="ml-2 inline-flex items-center rounded-md bg-muted px-1.5 py-0.5 text-muted-foreground">
                {t(`${label}.skipped`, { count: p.checks_skipped })}
              </span>
            )}
          </dd>
        </>
      )}
      <dt className="text-muted-foreground">{t(`${label}.timings`)}</dt>
      <dd className="flex flex-wrap gap-1.5">
        {phases.map((stage) => {
          const ms = p.stage_ms[stage]
          if (ms === undefined || (ms < 1 && stage !== p.stage)) return null
          return (
            <span
              key={stage}
              className="inline-flex items-center gap-1 rounded-md border bg-muted/40 px-2 py-0.5"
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
      </dd>
      {p.evaluators.length > 0 && (
        <>
          <dt className="text-muted-foreground">{t(`${label}.work`)}</dt>
          <dd className="flex flex-wrap items-center gap-1.5">
            {p.evaluators.length > 1 && (
              <span className="inline-flex items-center rounded-md bg-muted px-2 py-0.5 font-mono font-medium tabular-nums">
                {duration(p.evaluator_work_ms)}
              </span>
            )}
            {p.evaluators.map((item) => (
              <span
                className="inline-flex min-w-0 items-center gap-1 rounded-md border bg-muted/40 px-2 py-0.5"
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
          </dd>
        </>
      )}
    </>
  )
}
