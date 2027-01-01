import { useEffect, useId, useState } from "react"
import { useTranslation } from "react-i18next"
import { formatDuration } from "@/lib/formatters"
import { frozenDiagnoserName } from "../diagnosisResultLabels"
import { progressStages, type TaskDTO } from "../types"

const labels = "diagnose.job.task.progress"
const staleAfterMs = 10_000

export function TaskProgressPanel({ task }: { task: TaskDTO }) {
  const { t, i18n } = useTranslation()
  const heading = useId()
  const progress =
    task.progress?.attempt === task.attempt ? task.progress : null
  const updated = progress?.updated_at ?? task.started_at
  const deadline = Date.parse(updated ?? "") + staleAfterMs
  const [expired, setExpired] = useState<number | null>(null)
  // Repeated reads of the same snapshot, and an offline browser, must still go stale.
  useEffect(() => {
    if (!Number.isFinite(deadline)) return
    const timer = window.setTimeout(
      () => setExpired(deadline),
      Math.max(0, deadline - Date.now())
    )
    return () => window.clearTimeout(timer)
  }, [deadline])

  const locale = i18n.resolvedLanguage
  const stale = expired === deadline
  const rate = (value: number) =>
    value.toLocaleString(locale, { maximumFractionDigits: 3 })
  return (
    <section
      aria-labelledby={heading}
      className="space-y-3 rounded-lg border p-3 text-xs tabular-nums"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-1">
        <h3 id={heading} className="text-sm font-medium">
          {t(`${labels}.title`)}
        </h3>
        {progress ? (
          <time
            dateTime={progress.updated_at}
            className="text-muted-foreground"
          >
            {t(`${labels}.updated`, {
              time: new Date(progress.updated_at).toLocaleString(locale),
            })}
          </time>
        ) : null}
      </div>
      {stale ? (
        <p role="status" className="text-[var(--color-warning)]">
          {t(`${labels}.stale`, { seconds: staleAfterMs / 1000 })}
        </p>
      ) : null}
      {!progress ? (
        <p className="text-muted-foreground">{t(`${labels}.waiting`)}</p>
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-2 sm:gap-6">
            <ProgressCount
              label={t(`${labels}.samples`)}
              completed={progress.completed_samples}
              total={progress.total_samples}
            />
            <ProgressCount
              label={t(`${labels}.checks`)}
              completed={progress.completed_checks}
              total={progress.total_checks}
            />
          </div>
          <div className="space-y-1 text-muted-foreground">
            <p>
              {t(`${labels}.throughput`, {
                window: formatDuration(progress.recent_window_ms),
                samples: rate(progress.samples_per_second),
                checks: rate(progress.checks_per_second),
              })}
            </p>
            <p>{t(`${labels}.unit`)}</p>
          </div>
          <div className="grid gap-4 border-t pt-3 sm:grid-cols-2 sm:gap-6">
            <div>
              <h4 className="mb-2 flex justify-between gap-2 font-medium">
                {t(`${labels}.wall`)}
                <span className="shrink-0">
                  {formatDuration(progress.elapsed_ms)}
                </span>
              </h4>
              <ul className="space-y-1.5">
                {progressStages.map((stage) => {
                  const duration = progress.stage_ms[stage]
                  if (duration === undefined) return null
                  return (
                    <li
                      key={stage}
                      className="flex items-baseline justify-between gap-2 text-muted-foreground aria-[current=step]:font-medium aria-[current=step]:text-foreground"
                      aria-current={
                        stage === progress.stage ? "step" : undefined
                      }
                    >
                      <span>
                        {t(`${labels}.stages.${stage}`)}
                        {stage === progress.stage ? (
                          <span className="ml-1.5 text-[var(--color-auxiliary)]">
                            {t(`${labels}.current`)}
                          </span>
                        ) : null}
                      </span>
                      <span className="shrink-0">
                        {formatDuration(duration)}
                      </span>
                    </li>
                  )
                })}
              </ul>
            </div>
            <div>
              <h4 className="mb-2 flex justify-between gap-2 font-medium">
                {t(`${labels}.work`)}
                <span className="shrink-0">
                  {formatDuration(progress.cumulative_work_ms)}
                </span>
              </h4>
              <ul className="space-y-2">
                {progress.evaluators.map(
                  ({ diagnoser_uuid: uuid, mode, work_ms, active_ms }) => {
                    const definition = task.diagnoser_definitions?.[uuid]
                    return (
                      <li key={uuid}>
                        <div className="flex items-baseline justify-between gap-2">
                          <span>
                            {definition
                              ? frozenDiagnoserName(definition, t)
                              : uuid}
                          </span>
                          <span className="shrink-0">
                            {formatDuration(work_ms)}
                          </span>
                        </div>
                        <div className="flex flex-wrap justify-between gap-x-2 text-muted-foreground">
                          {t(`${labels}.${mode}`)}
                          {active_ms !== null ? (
                            <span className="font-medium text-[var(--color-auxiliary)]">
                              {t(`${labels}.active`, {
                                time: formatDuration(active_ms),
                              })}
                            </span>
                          ) : null}
                        </div>
                      </li>
                    )
                  }
                )}
              </ul>
              <p className="mt-2 text-muted-foreground">
                {t(`${labels}.parallel`)}
              </p>
            </div>
          </div>
        </>
      )}
    </section>
  )
}

function ProgressCount({
  label,
  completed,
  total,
}: {
  label: string
  completed: number
  total: number | null
}) {
  return (
    <div>
      <div className="flex items-baseline justify-between gap-2">
        <span>{label}</span>
        <span className="shrink-0 font-medium">
          {completed} / {total ?? "—"}
        </span>
      </div>
      {total !== null && total > 0 ? (
        <progress
          aria-label={label}
          value={completed}
          max={total}
          className="mt-1.5 block h-1.5 w-full overflow-hidden rounded-full bg-muted accent-primary [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:bg-primary"
        />
      ) : null}
    </div>
  )
}
