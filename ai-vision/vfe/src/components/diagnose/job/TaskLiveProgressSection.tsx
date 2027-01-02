import type { ReactNode } from "react"
import { AlertTriangle, Clock, RefreshCw } from "lucide-react"
import { useTranslation } from "react-i18next"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"

import {
  formatProgressDurationMs as formatMs,
  formatThroughputRate as formatRate,
  hasStageActivity,
  isProgressStale,
  progressPercent,
} from "../taskProgress"
import type { DiagnoserEngine, TaskDTO, TaskProgressDTO } from "../types"

const WARNING_BOX =
  "rounded-md border border-[var(--color-warning)]/40 bg-[var(--color-bg-warning)] px-2.5 py-2 text-xs text-[var(--color-warning)]"
const CELL = "px-2 py-1.5 font-mono whitespace-nowrap"
const WARNING_BADGE =
  "border-[var(--color-warning)] text-[var(--color-warning)]"

function useProgressT() {
  const { t, i18n } = useTranslation()
  const tp = (key: string, options?: Record<string, unknown>) =>
    t(`diagnose.job.progress.${key}`, options ?? {})
  return { t, tp, locale: i18n?.resolvedLanguage }
}

export function TaskLiveProgressSection({
  task,
  reconnecting = false,
  onRetry,
}: {
  task: TaskDTO
  reconnecting?: boolean
  onRetry?: () => void
}) {
  const { t, tp } = useProgressT()
  const progress = task.progress
  if (!progress) return null
  const stale = isProgressStale(task)
  const title = tp(task.status === "running" ? "liveTitle" : "completedTitle")
  return (
    <section
      aria-label={title}
      data-live-progress-attempt={progress.attempt}
      data-live-progress-sequence={progress.sequence}
      className="space-y-3 rounded-lg border border-[var(--color-border)] p-3 text-xs leading-relaxed"
    >
      <ProgressHeader title={title} progress={progress} stale={stale} />
      {stale && (
        <p role="status" className={WARNING_BOX}>
          {tp("staleNotice", { seconds: Math.round(progress.stale_after_sec) })}
        </p>
      )}
      {reconnecting && (
        <div
          role="status"
          className={cn(
            "flex flex-wrap items-center justify-between gap-2",
            WARNING_BOX
          )}
        >
          <span>{tp("reconnecting")}</span>
          {onRetry && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-6 px-2 text-xs"
              onClick={onRetry}
            >
              <RefreshCw aria-hidden="true" className="mr-1 size-3" />
              {t("common.retry")}
            </Button>
          )}
        </div>
      )}
      <BottleneckBanner progress={progress} />
      <ProgressMetrics progress={progress} />
      <TimingTables progress={progress} />
    </section>
  )
}

function ProgressHeader({
  title,
  progress,
  stale,
}: {
  title: string
  progress: TaskProgressDTO
  stale: boolean
}) {
  const { tp, locale } = useProgressT()
  return (
    <div className="flex flex-wrap items-center gap-2">
      <h3 className="text-sm font-medium">{title}</h3>
      <Badge variant="outline" className="text-xs font-normal">
        {tp(`phases.${progress.phase}`)}
      </Badge>
      <Badge variant="secondary" className="font-mono text-xs font-normal">
        {tp("attemptBadge", { attempt: progress.attempt })}
      </Badge>
      {stale && (
        <Badge
          role="status"
          data-progress-stale="true"
          variant="outline"
          className={cn("gap-1 bg-[var(--color-bg-warning)]", WARNING_BADGE)}
        >
          <AlertTriangle aria-hidden="true" className="size-3" />
          {tp("staleBadge")}
        </Badge>
      )}
      <span className="ml-auto inline-flex items-center gap-1 font-mono text-[11px] text-muted-foreground tabular-nums">
        <Clock aria-hidden="true" className="size-3" />
        {tp("lastUpdated", {
          time: new Date(progress.updated_at).toLocaleTimeString(locale),
        })}
      </span>
    </div>
  )
}

function BottleneckBanner({ progress }: { progress: TaskProgressDTO }) {
  const { tp } = useProgressT()
  const bottleneck = progress.bottleneck
  if (!bottleneck) return null
  const isEvaluator = bottleneck.kind === "evaluator"
  return (
    <div
      data-progress-bottleneck={bottleneck.kind}
      data-bottleneck-stage={bottleneck.stage}
      data-bottleneck-evaluator={bottleneck.diagnoser_uuid ?? ""}
      className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-md border border-[var(--color-border)] bg-[var(--color-bg-subtle)] px-2.5 py-2"
    >
      <span className="font-medium text-foreground">
        {tp("bottleneckTitle")}:{" "}
        {isEvaluator ? bottleneck.label : tp(`stages.${bottleneck.stage}`)}
      </span>
      {isEvaluator && (
        <Tags tags={modelTags(tp, bottleneck.mode, bottleneck.model_name)} />
      )}
      <span className="text-muted-foreground tabular-nums">
        {tp(
          isEvaluator ? "bottleneckEvaluatorDetail" : "bottleneckStageDetail",
          {
            duration: formatMs(bottleneck.elapsed_ms),
            share: bottleneck.share_pct,
          }
        )}
      </span>
    </div>
  )
}

function ProgressMetrics({ progress }: { progress: TaskProgressDTO }) {
  const { tp } = useProgressT()
  const { samples, checks, timing, throughput } = progress
  return (
    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
      <MetricCard
        title={tp("samplesTitle")}
        primary={samples}
        detail={tp("samplesDetail", {
          inProgress: samples.in_progress,
          failed: samples.failed,
        })}
      />
      <MetricCard
        title={tp("checksTitle")}
        primary={checks}
        detail={tp("checksDetail", {
          ...checks,
          inProgress: checks.in_progress,
        })}
      />
      <MetricCard
        title={tp("timingTitle")}
        primary={[
          tp("wallTime", { value: formatMs(timing.wall_elapsed_ms) }),
          tp("cumulativeWork", { value: formatMs(timing.cumulative_work_ms) }),
        ]}
        detail={tp("parallelismHint", {
          ratio: timing.parallelism_ratio.toFixed(2),
        })}
      />
      <MetricCard
        title={tp("throughputTitle", {
          seconds: Math.round(throughput.window_sec),
        })}
        primary={[
          tp("samplesPerSec", { rate: formatRate(throughput.samples_per_sec) }),
          tp("checksPerSec", { rate: formatRate(throughput.checks_per_sec) }),
        ]}
        detail={tp("scoringIsolationNote")}
      />
    </div>
  )
}

/** A count renders a progress bar; a pair of readings renders "left · right". */
function MetricCard({
  title,
  primary,
  detail,
}: {
  title: string
  primary: { completed: number; total: number | null } | [string, string]
  detail: string
}) {
  const percent = Array.isArray(primary)
    ? null
    : progressPercent(primary.completed, primary.total)
  return (
    <div className="rounded-md border border-[var(--color-border)] p-2.5">
      <div className="flex justify-between gap-2 text-[11px] text-muted-foreground">
        <span className="font-medium">{title}</span>
        {percent !== null && <span className="font-mono">{percent}%</span>}
      </div>
      {Array.isArray(primary) ? (
        <div className="mt-1 flex flex-wrap gap-x-3 tabular-nums">
          <span>{primary[0]}</span>
          <span className="text-muted-foreground">·</span>
          <span>{primary[1]}</span>
        </div>
      ) : (
        <>
          <div className="mt-1 font-mono text-sm font-medium tabular-nums">
            {`${primary.completed} / ${primary.total ?? "—"}`}
          </div>
          <div
            aria-hidden="true"
            className="mt-1.5 h-1.5 rounded-full bg-muted"
          >
            <div
              className="h-full rounded-full bg-primary transition-[width] duration-300"
              style={{ width: `${percent ?? 0}%` }}
            />
          </div>
        </>
      )}
      <p className="mt-1 text-[11px] text-muted-foreground tabular-nums">
        {detail}
      </p>
    </div>
  )
}

type TimingRowData = {
  id: string
  label: string
  slowest: boolean
  tags: Tag[]
  cells: ReactNode[]
}
type ProgressT = ReturnType<typeof useProgressT>["tp"]

function stageRows(progress: TaskProgressDTO, tp: ProgressT) {
  const { bottleneck } = progress
  return progress.stages.map<TimingRowData>((stage) => ({
    id: stage.stage,
    label: tp(`stages.${stage.stage}`),
    slowest: bottleneck?.kind === "stage" && bottleneck.stage === stage.stage,
    tags: [stage.active && { text: tp("activeBadge") }],
    cells: [
      formatMs(stage.wall_ms),
      formatMs(stage.cumulative_ms),
      stage.count,
      formatMs(stage.max_ms),
      `${stage.share_pct.toFixed(1)}%`,
    ],
  }))
}

function evaluatorRows(progress: TaskProgressDTO, tp: ProgressT) {
  const { bottleneck } = progress
  const slowestUuid =
    bottleneck?.kind === "evaluator" ? bottleneck.diagnoser_uuid : null
  return [...progress.evaluators]
    .sort((a, b) => b.cumulative_ms - a.cumulative_ms || b.max_ms - a.max_ms)
    .map<TimingRowData>((ev) => ({
      id: ev.diagnoser_uuid,
      label: ev.name,
      slowest: slowestUuid === ev.diagnoser_uuid,
      tags: [
        ...modelTags(tp, ev.mode, ev.model_name),
        ev.in_progress > 0 && {
          text: tp("inProgressCount", { count: ev.in_progress }),
        },
      ],
      cells: [
        [
          ev.completed,
          ev.skipped > 0 && ` (${ev.skipped} ${tp("skippedShort")})`,
          ev.failed > 0 && ` · ${ev.failed} ${tp("failedShort")}`,
        ],
        formatMs(ev.cumulative_ms),
        formatMs(ev.avg_ms),
        formatMs(ev.max_ms),
        `${ev.share_pct.toFixed(1)}%`,
      ],
    }))
}

function TimingTables({ progress }: { progress: TaskProgressDTO }) {
  const { tp } = useProgressT()
  const tables = [
    hasStageActivity(progress) && (
      <TimingTable
        key="stage"
        kind="stage"
        title={tp("stageBreakdownTitle")}
        columns={["stage", "wall", "cumulative", "count", "max", "share"]}
        rows={stageRows(progress, tp)}
      />
    ),
    progress.evaluators.length > 0 && (
      <TimingTable
        key="evaluator"
        kind="evaluator"
        title={tp("evaluatorBreakdownTitle")}
        columns={["evaluator", "checks", "cumulative", "avg", "max", "share"]}
        rows={evaluatorRows(progress, tp)}
      />
    ),
  ]
  // Lead with the breakdown that contains the primary bottleneck.
  return progress.bottleneck?.kind === "evaluator" ? tables.reverse() : tables
}

function TimingTable({
  kind,
  title,
  columns,
  rows,
}: {
  kind: "stage" | "evaluator"
  title: string
  columns: string[]
  rows: TimingRowData[]
}) {
  const { tp } = useProgressT()
  const slowestTag: Tag = { text: tp("slowestBadge"), tone: "warning" }
  return (
    <div className="space-y-1.5">
      <h4 className="text-xs font-medium text-foreground">{title}</h4>
      <div className="overflow-x-auto rounded-md border border-[var(--color-border)]">
        <table className="w-full border-collapse text-left text-xs">
          <thead className="bg-[var(--color-bg-subtle)] text-muted-foreground">
            <tr>
              {columns.map((column) => (
                <th key={column} className="px-2 py-1.5 font-normal">
                  {tp(`columns.${column}`)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr
                key={row.id}
                {...{ [`data-${kind}-row`]: row.id }}
                data-slowest={row.slowest ? "true" : undefined}
                className={cn(
                  "border-t border-[var(--color-border)] tabular-nums",
                  row.slowest && "bg-[var(--color-bg-warning)]/40"
                )}
              >
                <td className="px-2 py-1.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-medium text-foreground">
                      {row.label}
                    </span>
                    <Tags tags={[...row.tags, row.slowest && slowestTag]} />
                  </div>
                </td>
                {row.cells.map((cell, index) => (
                  <td key={index} className={CELL}>
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

type Tag = { text: string; tone?: "model" | "warning" } | false | null

function modelTags(
  tp: ProgressT,
  mode: DiagnoserEngine | null,
  model: string | null
): Tag[] {
  return [
    mode && { text: tp(`modes.${mode}`) },
    !!model && { text: model, tone: "model" },
  ]
}

function Tags({ tags }: { tags: Tag[] }) {
  return tags.map(
    (tag, index) =>
      tag && (
        <Badge
          key={index}
          variant={tag.tone === "model" ? "secondary" : "outline"}
          className={cn(
            "text-[10px] font-normal",
            tag.tone === "model" && "font-mono",
            tag.tone === "warning" && WARNING_BADGE
          )}
        >
          {tag.text}
        </Badge>
      )
  )
}
