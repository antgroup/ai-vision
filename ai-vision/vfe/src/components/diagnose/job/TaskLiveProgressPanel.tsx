import { useTranslation } from "react-i18next"

import type {
  TaskLiveProgress,
  TaskLiveProgressStage,
  TaskStatus,
} from "../types"
import { formatDurationMs, progressView } from "./taskLiveProgress"

const STAGES: TaskLiveProgressStage[] = [
  "prepare",
  "trace_discovery",
  "target_selection",
  "pre_evaluate",
  "trace_hydration",
  "projection",
  "evaluation",
  "record_write",
  "finalizing",
]
const STAGE_SHADES = [
  "bg-primary/20",
  "bg-primary/90",
  "bg-primary/30",
  "bg-primary/40",
  "bg-primary/70",
  "bg-primary/50",
  "bg-primary",
  "bg-primary/60",
  "bg-primary/10",
]

interface TaskLiveProgressPanelProps {
  progress: TaskLiveProgress
  status: TaskStatus
  receivedAt: number
  now: number
  pollFailed: boolean
}

function Bar({ pct, label }: { pct: number | null; label: string }) {
  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={pct ?? undefined}
      className="h-2 overflow-hidden rounded-md bg-muted"
    >
      <div
        className={
          pct === null
            ? "h-full w-1/3 animate-pulse bg-primary/40"
            : "h-full bg-primary"
        }
        style={pct === null ? undefined : { width: `${pct}%` }}
      />
    </div>
  )
}

export function TaskLiveProgressPanel({
  progress,
  status,
  receivedAt,
  now,
  pollFailed,
}: TaskLiveProgressPanelProps) {
  const { t, i18n } = useTranslation()
  const view = progressView(progress, status, receivedAt, now, pollFailed)
  const label = (key: string, values?: Record<string, unknown>) =>
    t(`diagnose.job.task.liveProgress.${key}`, values)
  const stageLabel = (stage: TaskLiveProgressStage) => label(`stage.${stage}`)
  const { samples, checks, throughput, timings, bottleneck } = progress
  const wall = Math.max(timings.wall_ms, 1)
  const share = bottleneck.stage_share_pct ?? 0

  let bottleneckText = label("bottleneck.none")
  if (bottleneck.kind === "trace_retrieval" && bottleneck.stage)
    bottleneckText = label("bottleneck.trace_retrieval", {
      stage: stageLabel(bottleneck.stage),
      share,
    })
  else if (bottleneck.kind === "evaluator")
    bottleneckText = label("bottleneck.evaluator", {
      name: bottleneck.diagnoser_name ?? bottleneck.diagnoser_uuid ?? "",
      share: bottleneck.evaluator_share_pct ?? 0,
    })
  else if (bottleneck.kind === "evaluation_balanced")
    bottleneckText = label("bottleneck.evaluation_balanced", { share })
  else if (bottleneck.kind !== "none" && bottleneck.stage)
    bottleneckText = label("bottleneck.stage", {
      stage: stageLabel(bottleneck.stage),
      share,
    })

  return (
    <section
      aria-label={label("title")}
      className="mb-3 space-y-3 rounded-lg border p-3 text-xs"
      data-live-progress-attempt={progress.attempt}
    >
      <header className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-medium">{label("title")}</h3>
        <span className="rounded-md border px-2 py-0.5">
          {label("attempt", { attempt: progress.attempt })}
        </span>
        <span className="rounded-md border px-2 py-0.5">
          {stageLabel(progress.active_stage)}
        </span>
        <time dateTime={progress.updated_at} className="text-muted-foreground">
          {label("updatedAgo", { seconds: Math.floor(view.ageMs / 1000) })} ·{" "}
          {new Date(progress.updated_at).toLocaleString(i18n.resolvedLanguage)}
        </time>
      </header>

      {view.connection === "reconnecting" ? (
        <p role="status" className="text-warning">
          {label("reconnecting")}
        </p>
      ) : null}
      {view.isStale ? (
        <p role="status" className="text-warning">
          {label("stale", { seconds: Math.floor(view.ageMs / 1000) })}
        </p>
      ) : null}
      {view.interrupted ? (
        <p role="status" className="text-muted-foreground">
          {label("interrupted")}
        </p>
      ) : null}

      <div className="rounded-md bg-muted p-2" data-live-progress="bottleneck">
        <span className="font-medium">{label("bottleneck.title")}</span>{" "}
        <span>{bottleneckText}</span>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1" data-live-progress="samples">
          <div className="flex justify-between gap-2">
            <span className="font-medium">{label("samples")}</span>
            <span className="tabular-nums">
              {samples.total === null
                ? label("pendingTotal", { completed: samples.completed })
                : `${samples.completed} / ${samples.total}`}
            </span>
          </div>
          <Bar pct={view.samplesPct} label={label("samples")} />
          <p className="text-muted-foreground">
            {label("hydrated", { count: samples.hydrated })}
          </p>
        </div>
        <div className="space-y-1" data-live-progress="checks">
          <div className="flex justify-between gap-2">
            <span className="font-medium">{label("checks")}</span>
            <span className="tabular-nums">
              {checks.planned === null
                ? label("pendingTotal", { completed: checks.completed })
                : `${checks.completed} / ${checks.planned}`}
            </span>
          </div>
          <Bar pct={view.checksPct} label={label("checks")} />
          <p className="text-muted-foreground">
            {label("checksBreakdown", {
              evaluated: checks.evaluated,
              preEvaluated: checks.pre_evaluated,
              skipped: checks.skipped,
              failed: checks.failed,
              inFlight: checks.in_flight,
            })}
          </p>
          <p className="text-muted-foreground">
            {label("checksHint", { diagnosers: checks.diagnosers })}
          </p>
        </div>
      </div>
      <p className="text-muted-foreground">{label("scoreNote")}</p>

      <div data-live-progress="throughput">
        <span className="font-medium">
          {label("throughput", { window: throughput.window_sec })}
        </span>{" "}
        <span className="tabular-nums">
          {throughput.samples_per_min === null
            ? label("noThroughput")
            : label("throughputValue", {
                samples: throughput.samples_per_min,
                checks: throughput.checks_per_min ?? 0,
              })}
        </span>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1" data-live-progress="wall">
          <span className="font-medium">
            {label("wallTime", { value: formatDurationMs(timings.wall_ms) })}
          </span>
          <div className="flex h-2 overflow-hidden rounded-md bg-muted">
            {STAGES.map((stage, index) =>
              timings.stages_ms[stage] > 0 ? (
                <div
                  key={stage}
                  className={STAGE_SHADES[index]}
                  style={{
                    width: `${(timings.stages_ms[stage] / wall) * 100}%`,
                  }}
                  title={`${stageLabel(stage)} ${formatDurationMs(timings.stages_ms[stage])}`}
                />
              ) : null
            )}
          </div>
          <ul className="space-y-0.5 tabular-nums">
            {STAGES.filter((stage) => timings.stages_ms[stage] > 0).map(
              (stage) => (
                <li key={stage} className="flex justify-between gap-2">
                  <span
                    className={
                      stage === bottleneck.stage ? "font-medium" : undefined
                    }
                  >
                    {stageLabel(stage)}
                  </span>
                  <span>{formatDurationMs(timings.stages_ms[stage])}</span>
                </li>
              )
            )}
          </ul>
          <p className="text-muted-foreground">{label("wallTimeHint")}</p>
        </div>
        <div className="space-y-1" data-live-progress="work">
          <span className="font-medium">{label("cumulativeWork")}</span>
          <p className="tabular-nums">
            {label("cumulativeWorkValue", {
              value: formatDurationMs(timings.evaluation_work_ms),
            })}
          </p>
          <p className="tabular-nums">
            {label("parallelism", { value: timings.parallelism })}
          </p>
          <p className="tabular-nums">
            {label("queueWait", {
              value: formatDurationMs(timings.queue_wait_ms),
            })}
          </p>
          <p className="text-muted-foreground">{label("cumulativeWorkHint")}</p>
        </div>
      </div>

      {progress.evaluators.length ? (
        <div className="overflow-x-auto">
          <table className="w-full text-left tabular-nums">
            <caption className="pb-1 text-left font-medium">
              {label("evaluators")}
            </caption>
            <thead className="text-muted-foreground">
              <tr>
                {[
                  "name",
                  "mode",
                  "done",
                  "skipped",
                  "failed",
                  "inFlight",
                  "avg",
                  "max",
                  "critical",
                ].map((column) => (
                  <th key={column} scope="col" className="px-1 font-normal">
                    {label(`column.${column}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {progress.evaluators.map((evaluator) => (
                <tr
                  key={evaluator.diagnoser_uuid}
                  className={
                    evaluator.diagnoser_uuid === bottleneck.diagnoser_uuid
                      ? "font-medium"
                      : undefined
                  }
                >
                  <td className="px-1 [overflow-wrap:anywhere]">
                    {evaluator.name}
                  </td>
                  <td className="px-1">{evaluator.mode}</td>
                  <td className="px-1">{evaluator.completed}</td>
                  <td className="px-1">{evaluator.skipped}</td>
                  <td className="px-1">{evaluator.failed}</td>
                  <td className="px-1">
                    {evaluator.in_flight}
                    {evaluator.in_flight > 0
                      ? ` (${formatDurationMs(evaluator.in_flight_max_ms)})`
                      : null}
                  </td>
                  <td className="px-1">
                    {evaluator.avg_ms === null
                      ? "—"
                      : formatDurationMs(evaluator.avg_ms)}
                  </td>
                  <td className="px-1">{formatDurationMs(evaluator.max_ms)}</td>
                  <td className="px-1">{evaluator.critical_count}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {progress.evaluators_truncated ? (
            <p className="text-muted-foreground">
              {label("truncated", { count: progress.evaluators.length })}
            </p>
          ) : null}
        </div>
      ) : null}
    </section>
  )
}
