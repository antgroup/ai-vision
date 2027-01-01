import { useEffect, useState } from "react"
import { useTranslation } from "react-i18next"
import type { TaskProgress } from "../types"

function duration(ms: number) {
  if (ms < 1000) return ms + " ms"
  return (ms / 1000).toFixed(1) + " s"
}

export function TaskProgressPanel({
  progress,
  reconnecting,
}: {
  progress?: TaskProgress | null
  reconnecting: boolean
}) {
  const { t, i18n } = useTranslation()
  const label = (key: string) => t("diagnose.job.progress." + key)
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])
  if (!progress)
    return (
      <p role="status">{label(reconnecting ? "reconnecting" : "waiting")}</p>
    )
  const updated = new Date(progress.updated_at)
  const stale = now - updated.getTime() > 10_000
  const maxWork = Math.max(
    1,
    ...progress.evaluators.map((item) => item.work_ms)
  )
  return (
    <section
      aria-label={label("title")}
      className="space-y-3 rounded-lg border p-3 text-xs tabular-nums"
    >
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-medium">
          {label("stages." + progress.stage)}
        </h3>
        <div className="flex flex-wrap gap-x-2 text-muted-foreground">
          {reconnecting && <span role="status">{label("reconnecting")}</span>}
          {stale && (
            <span
              role="status"
              className="font-medium text-[var(--color-warning)]"
            >
              {label("stale")}
            </span>
          )}
          <time dateTime={progress.updated_at}>
            {label("updated")} {updated.toLocaleString(i18n.resolvedLanguage)}
          </time>
        </div>
      </header>
      <div className="grid gap-3 sm:grid-cols-2">
        {(["samples", "checks"] as const).map((unit) => {
          const done = progress[`completed_${unit}`]
          const total = progress[`total_${unit}`]
          const rate = progress[`${unit}_per_second`]
          return (
            <div key={unit} className="space-y-1">
              <div className="flex flex-wrap items-baseline justify-between gap-x-2">
                <span>
                  {label(unit)}{" "}
                  <strong>
                    {done} / {total ?? "—"}
                  </strong>
                </span>
                <span className="text-muted-foreground">
                  {label("recent")} {rate.toFixed(2)}/s
                </span>
              </div>
              <progress
                aria-label={label(unit)}
                className="block h-1.5 w-full accent-primary"
                max={total || 1}
                value={total === null ? undefined : done}
              />
            </div>
          )
        })}
      </div>
      <div className="flex flex-wrap gap-x-5 gap-y-1 border-t pt-2">
        <strong>
          {label("elapsed")} {duration(progress.elapsed_ms)}
        </strong>
        {Object.entries(progress.stage_ms).map(([stage, ms]) =>
          ms > 0 || progress.stage === stage ? (
            <span
              key={stage}
              className={
                stage === progress.stage
                  ? "font-medium"
                  : "text-muted-foreground"
              }
            >
              {label("stages." + stage)} {duration(ms)}
            </span>
          ) : null
        )}
      </div>
      {progress.evaluators.length > 0 && (
        <div className="space-y-1.5 border-t pt-2">
          <div className="flex flex-wrap justify-between gap-x-2">
            <strong>
              {label("work")} {duration(progress.cumulative_work_ms)}
            </strong>
            <span className="text-muted-foreground">{label("parallel")}</span>
          </div>
          {progress.evaluators.map((item) => (
            <div
              key={item.uuid}
              className="grid grid-cols-[minmax(0,1fr)_minmax(3rem,1fr)_5rem] items-center gap-3"
            >
              <div className="min-w-0 break-words">
                {item.name || item.uuid}{" "}
                <span className="text-muted-foreground">
                  {label(item.mode)}
                </span>
                {item.active && (
                  <span className="ml-1 font-medium text-primary">
                    {label("active")}
                  </span>
                )}
              </div>
              <div className="h-1.5 overflow-hidden rounded-full bg-muted">
                <div
                  className="h-full rounded-full bg-primary"
                  style={{ width: (item.work_ms / maxWork) * 100 + "%" }}
                />
              </div>
              <span className="text-right">{duration(item.work_ms)}</span>
            </div>
          ))}
        </div>
      )}
    </section>
  )
}
