import { useEffect, useId, useState } from "react"
import { useTranslation } from "react-i18next"
import { Badge } from "@/components/ui/badge"
import { cn } from "@/lib/utils"
import type { TaskDTO } from "../types"
import { currentTaskProgress, isTaskUpdateStale } from "./liveTaskProgress"

export function TaskLiveProgress({ task }: { task: TaskDTO }) {
  const { t, i18n } = useTranslation(undefined, {
    keyPrefix: "diagnose.job.task.liveProgress",
  })
  const headingId = useId()
  const progress = currentTaskProgress(task)
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1_000)
    return () => window.clearInterval(timer)
  }, [])

  const locale = i18n.resolvedLanguage
  const number = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 })
  const seconds = new Intl.NumberFormat(locale, {
    style: "unit",
    unit: "second",
    maximumFractionDigits: 2,
  })
  const milliseconds = new Intl.NumberFormat(locale, {
    style: "unit",
    unit: "millisecond",
  })
  const duration = (ms: number | null) =>
    ms === null
      ? "—"
      : ms >= 1_000
        ? seconds.format(ms / 1_000)
        : milliseconds.format(ms)
  const updatedAt = progress?.updated_at
  const isStale = isTaskUpdateStale(updatedAt ?? task.started_at, now)
  const retrieval = progress?.stages.trace_retrieval
  const bottleneck = progress?.bottleneck
  const slowRetrieval = bottleneck?.kind === "trace_retrieval"
  const slowClass = "border-amber-500/60 bg-amber-500/5"
  const slowBadge = (
    <Badge
      className="border-amber-500/50 bg-amber-500/10 text-amber-800 dark:text-amber-300"
      variant="outline"
    >
      {t("slowStage")}
    </Badge>
  )

  return (
    <section
      aria-labelledby={headingId}
      className="space-y-4 rounded-lg border bg-card p-4 text-sm"
    >
      <header className="flex flex-wrap items-center gap-2">
        <h3 id={headingId} className="mr-auto font-semibold">
          {t("title")}
        </h3>
        <Badge variant="outline">
          {t("attempt", { attempt: number.format(task.attempt) })}
        </Badge>
        {isStale ? (
          <Badge variant="destructive" role="status">
            {t("stale")}
          </Badge>
        ) : null}
      </header>
      {!progress || !retrieval ? (
        <p className="text-muted-foreground">{t("waiting")}</p>
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-2">
            {(["samples", "checks"] as const).map((kind) => {
              const { completed, total } = progress[kind]
              return (
                <div
                  key={kind}
                  className="space-y-2 rounded-md bg-muted/50 p-3"
                >
                  <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                    <span className="font-medium">{t(kind)}</span>
                    <span className="tabular-nums">
                      {number.format(completed)} /{" "}
                      {total === null ? "—" : number.format(total)}
                    </span>
                  </div>
                  {total !== null && total > 0 ? (
                    <progress
                      aria-label={t(kind)}
                      value={completed}
                      max={total}
                      className="block h-1.5 w-full appearance-none overflow-hidden rounded-full bg-border [&::-moz-progress-bar]:bg-primary [&::-webkit-progress-bar]:bg-border [&::-webkit-progress-value]:bg-primary"
                    />
                  ) : null}
                </div>
              )
            })}
          </div>
          <dl className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
            <Timing
              label={t("currentStage")}
              value={t(`stages.${progress.current_stage}`)}
            />
            <Timing
              label={t("elapsed")}
              value={duration(progress.elapsed_ms)}
            />
            <Timing
              label={t("updated")}
              value={new Date(progress.updated_at).toLocaleString(locale)}
            />
            <Timing
              label={t("throughput", {
                seconds: progress.recent_throughput.window_seconds,
              })}
              value={t("rates", {
                samples: number.format(
                  progress.recent_throughput.samples_per_sec
                ),
                checks: number.format(
                  progress.recent_throughput.checks_per_sec
                ),
              })}
            />
          </dl>
          <div
            className={cn("rounded-md border p-3", slowRetrieval && slowClass)}
          >
            <div className="mb-2 flex flex-wrap items-center gap-2">
              <h4 className="font-medium">{t("stages.trace_retrieval")}</h4>
              {slowRetrieval ? slowBadge : null}
            </div>
            <dl className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
              <Timing label={t("wall")} value={duration(retrieval.wall_ms)} />
              <Timing
                label={t("phase1")}
                value={duration(retrieval.phase1_ms)}
              />
              <Timing
                label={t("stages.hydration")}
                value={duration(retrieval.hydrate_ms)}
              />
              <Timing
                label={t("batches")}
                value={number.format(retrieval.batch_count)}
              />
            </dl>
          </div>
          {progress.stages.evaluators.length ? (
            <div className="space-y-2">
              <h4 className="font-medium">{t("evaluators")}</h4>
              {progress.stages.evaluators.map((item) => {
                const slow =
                  bottleneck?.kind === "evaluator" &&
                  bottleneck.diagnoser_uuid === item.diagnoser_uuid
                return (
                  <div
                    key={item.diagnoser_uuid}
                    className={cn("rounded-md border p-3", slow && slowClass)}
                  >
                    <div className="mb-2 flex flex-wrap items-center gap-2">
                      <h5 className="min-w-0 font-medium [overflow-wrap:anywhere]">
                        {item.name}
                      </h5>
                      <Badge variant="secondary">
                        {t(`modes.${item.mode}`, { defaultValue: item.mode })}
                      </Badge>
                      {slow ? slowBadge : null}
                    </div>
                    <dl className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-5">
                      <Timing
                        label={t("checks")}
                        value={`${number.format(item.completed_checks)} / ${number.format(item.total_checks)}`}
                      />
                      <Timing
                        label={t("wall")}
                        value={duration(item.wall_ms)}
                      />
                      <Timing
                        label={t("work")}
                        value={duration(item.cumulative_work_ms)}
                      />
                      <Timing
                        label={t("average")}
                        value={duration(item.avg_ms)}
                      />
                      <Timing label={t("p95")} value={duration(item.p95_ms)} />
                    </dl>
                  </div>
                )
              })}
              {progress.stages.omitted_evaluators > 0 ? (
                <p className="text-xs text-muted-foreground">
                  {t("omitted", { count: progress.stages.omitted_evaluators })}
                </p>
              ) : null}
            </div>
          ) : null}
        </>
      )}
    </section>
  )
}

function Timing({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="mt-0.5 font-medium [overflow-wrap:anywhere] tabular-nums">
        {value}
      </dd>
    </div>
  )
}
