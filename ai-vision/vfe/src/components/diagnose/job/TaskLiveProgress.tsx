import { useEffect, useId, useState } from "react"
import { useTranslation } from "react-i18next"

import { Badge } from "@/components/ui/badge"
import { formatDuration } from "@/lib/formatters"
import { frozenDiagnoserName } from "../diagnosisResultLabels"
import type { TaskEvaluatorProgress } from "../types"
import { currentProgress, type ObservedTask } from "./taskPolling"

const wholeSeconds = (ms: number) =>
  ms < 60_000 ? `${Math.max(1, Math.floor(ms / 1000))} s` : formatDuration(ms)

export function TaskLiveProgress({
  observed: { task, receivedAt },
  reconnecting,
}: {
  observed: ObservedTask
  reconnecting: boolean
}) {
  const { t, i18n } = useTranslation()
  const titleId = useId()
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1_000)
    return () => window.clearInterval(timer)
  }, [])
  const label = (key: string, values?: Record<string, unknown>) =>
    t(`diagnose.job.task.progress.${key}`, values)
  const progress = currentProgress(task)
  const locale = i18n?.resolvedLanguage
  const rate = (value: number) =>
    value.toLocaleString(locale, { maximumFractionDigits: 1 })
  const evaluatorName = ({ uuid, name }: TaskEvaluatorProgress) => {
    const definition =
      task.definition_source === "task_snapshot"
        ? task.diagnoser_definitions?.[uuid]
        : undefined
    return definition ? frozenDiagnoserName(definition, t) : name
  }

  const notice = reconnecting ? (
    <p role="status" className="text-[var(--color-warning)]">
      {label("reconnecting")}
    </p>
  ) : null
  if (!progress)
    return (
      <Section titleId={titleId} title={label("title")} attempt={null}>
        {notice}
        <p className="text-muted-foreground">
          {label(task.status === "running" ? "notReported" : "notStarted")}
        </p>
      </Section>
    )

  // The service measured the age when it answered; only the time since then is
  // taken from the browser clock.
  const age = progress.age_ms + Math.max(0, now - receivedAt)
  const stale = age > progress.stale_after_ms
  const slowest = progress.slowest
  const slowEvaluator = progress.evaluators.find(
    ({ uuid }) => uuid === slowest?.evaluator_uuid
  )
  const recentWindow = wholeSeconds(progress.throughput.window_ms)

  return (
    <Section
      titleId={titleId}
      title={label("title")}
      attempt={label("attempt", { attempt: progress.attempt })}
    >
      {notice}
      <p className={stale ? undefined : "text-muted-foreground"}>
        {label("updated", {
          age: wholeSeconds(age),
          time: new Date(progress.updated_at).toLocaleTimeString(locale),
        })}
      </p>
      {stale ? (
        <p role="alert" className="font-medium text-[var(--color-warning)]">
          {label("stale")}
        </p>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-2">
        <Meter
          label={label("samples")}
          hint={label("samplesHint")}
          completed={progress.samples.completed}
          total={progress.samples.total}
          pending={label("totalPending")}
        />
        <Meter
          label={label("checks")}
          hint={label("checksHint", { number: progress.evaluator_count })}
          completed={progress.checks.completed}
          total={progress.checks.total}
          pending={label("totalPending")}
          note={
            progress.checks.skipped
              ? label("skipped", { number: progress.checks.skipped })
              : undefined
          }
        />
      </div>

      <dl className="grid grid-cols-1 gap-x-4 gap-y-1 sm:grid-cols-[max-content_minmax(0,1fr)]">
        <dt className="text-muted-foreground">{label("now")}</dt>
        <dd>
          {label("nowValue", {
            stage: label(`stage.${progress.stage}`),
            duration: formatDuration(progress.stage_ms),
          })}
        </dd>
        <dt className="text-muted-foreground">
          {label("throughput", { window: recentWindow })}
        </dt>
        <dd>
          {label("throughputValue", {
            samples: rate(progress.throughput.samples_per_minute),
            checks: rate(progress.throughput.checks_per_minute),
          })}
        </dd>
        <dt className="text-muted-foreground">{label("elapsed")}</dt>
        <dd>{formatDuration(progress.elapsed_ms)}</dd>
        <dt className="text-muted-foreground">{label("cumulative")}</dt>
        <dd>
          {formatDuration(progress.cumulative_check_ms)}{" "}
          <span className="text-muted-foreground">
            {label("cumulativeHint")}
          </span>
        </dd>
      </dl>

      {slowest ? (
        <p className="rounded-md border border-[var(--color-warning)] px-2 py-1.5">
          <span className="font-medium">
            {label("slowest", { window: recentWindow })}{" "}
            {slowEvaluator
              ? label("slowestEvaluator", {
                  name: evaluatorName(slowEvaluator),
                  mode: label(`mode.${slowEvaluator.mode}`),
                })
              : label(`stage.${slowest.stage}`)}
          </span>{" "}
          ({formatDuration(slowest.spent_ms)})
        </p>
      ) : null}

      <Timings
        caption={label("stages")}
        columns={[label("stageColumn"), label("wallTime")]}
        rows={progress.stages.map((item) => ({
          key: item.stage,
          slow: slowest?.stage === item.stage && !slowEvaluator,
          cells: [label(`stage.${item.stage}`), formatDuration(item.wall_ms)],
        }))}
      />
      {progress.evaluators.length ? (
        <Timings
          caption={label("evaluators")}
          columns={[
            label("evaluatorColumn"),
            label("checksDone"),
            label("workTime"),
            label("currentCall"),
          ]}
          rows={progress.evaluators.map((item) => ({
            key: item.uuid,
            slow: item === slowEvaluator,
            cells: [
              label("slowestEvaluator", {
                name: evaluatorName(item),
                mode: label(`mode.${item.mode}`),
              }),
              `${item.completed} / ${progress.samples.total ?? "—"}`,
              formatDuration(item.work_ms),
              item.current_call_ms === null
                ? label("idle")
                : formatDuration(item.current_call_ms),
            ],
          }))}
        />
      ) : null}
      {progress.evaluator_count > progress.evaluators.length ? (
        <p className="text-muted-foreground">
          {label("evaluatorsShown", {
            shown: progress.evaluators.length,
            total: progress.evaluator_count,
          })}
        </p>
      ) : null}
      <p className="text-muted-foreground">{label("scoreHint")}</p>
    </Section>
  )
}

function Section({
  titleId,
  title,
  attempt,
  children,
}: {
  titleId: string
  title: string
  attempt: string | null
  children: React.ReactNode
}) {
  return (
    <section
      aria-labelledby={titleId}
      className="space-y-3 rounded-lg border border-[var(--color-border)] p-3 text-xs leading-relaxed"
    >
      <div className="flex flex-wrap items-center gap-2">
        <h3 id={titleId} className="text-sm font-medium">
          {title}
        </h3>
        {attempt ? (
          <Badge variant="outline" className="text-xs">
            {attempt}
          </Badge>
        ) : null}
      </div>
      {children}
    </section>
  )
}

function Meter({
  label,
  hint,
  completed,
  total,
  pending,
  note,
}: {
  label: string
  hint: string
  completed: number
  total: number | null
  pending: string
  note?: string
}) {
  const percent = total ? Math.min(100, (completed / total) * 100) : 0
  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-baseline justify-between gap-x-2">
        <span className="font-medium">{label}</span>
        <span className="tabular-nums">
          {total === null ? pending : `${completed} / ${total}`}
          {note ? ` (${note})` : ""}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={total ?? undefined}
        aria-valuenow={total === null ? undefined : completed}
        className="h-1.5 overflow-hidden rounded-full bg-muted"
      >
        <div
          className="h-full rounded-full bg-primary"
          style={{ width: `${percent}%` }}
        />
      </div>
      <p className="text-muted-foreground">{hint}</p>
    </div>
  )
}

function Timings({
  caption,
  columns,
  rows,
}: {
  caption: string
  columns: string[]
  rows: { key: string; slow: boolean; cells: string[] }[]
}) {
  const { t } = useTranslation()
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left">
        <caption className="pb-1 text-left font-medium">{caption}</caption>
        <thead className="text-muted-foreground">
          <tr>
            {columns.map((column, index) => (
              <th
                key={column}
                scope="col"
                className={`py-1 font-normal ${index ? "pl-3 text-right" : ""}`}
              >
                {column}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(({ key, slow, cells }) => (
            <tr
              key={key}
              className="border-t border-[var(--color-border)]"
              data-slowest={slow || undefined}
            >
              {cells.map((cell, index) => (
                <td
                  key={columns[index]}
                  className={`py-1 ${
                    index
                      ? "pl-3 text-right whitespace-nowrap tabular-nums"
                      : "[overflow-wrap:anywhere]"
                  } ${slow ? "font-medium" : ""}`}
                >
                  {cell}
                  {slow && index === 0 ? (
                    <Badge
                      variant="outline"
                      className="ml-2 border-[var(--color-warning)] text-xs"
                    >
                      {t("diagnose.job.task.progress.slowestBadge")}
                    </Badge>
                  ) : null}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
