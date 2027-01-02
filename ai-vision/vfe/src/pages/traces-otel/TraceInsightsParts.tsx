/** Shared presentational pieces for Architecture Insights. */
import type { ReactNode } from "react"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import {
  AlertTriangle,
  ExternalLink,
  RotateCw,
  type LucideIcon,
} from "lucide-react"

import { TONE_TAG_CLASS } from "@/components/labs/shared/labsFormat"
import { formatDurationMs } from "@/components/traces-otel/format"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import {
  shortTraceId,
  type TraceInsightsModel,
  type TraceInsightsTotals,
  type TraceInsightsTraceSummary,
} from "./traceInsightsData"

const TAG_CLASS = {
  ...TONE_TAG_CLASS,
  labs: "border border-[var(--color-border-labs)] bg-[var(--color-bg-labs-tag)] text-[var(--color-labs)]",
}
export type TagTone = keyof typeof TAG_CLASS

export const LINK_CLASS =
  "inline-flex items-center gap-1 rounded text-xs text-[var(--color-labs)] hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-labs)]"

export type TraceHref = (traceId: string, spanId?: string) => string

export function InsightsTag({
  tone = "default",
  children,
}: {
  tone?: TagTone
  children: ReactNode
}) {
  return (
    <span
      className={cn(
        "inline-flex h-5 items-center rounded-[6px] px-2 text-xs leading-5 font-normal whitespace-nowrap",
        TAG_CLASS[tone]
      )}
    >
      {children}
    </span>
  )
}

export function InsightsCard({
  icon: Icon,
  title,
  summary,
  children,
}: {
  icon: LucideIcon
  title: string
  summary: ReactNode
  children: ReactNode
}) {
  return (
    <section className="flex min-w-0 flex-col gap-3 overflow-hidden rounded-lg border border-[var(--color-border-labs)] bg-[var(--color-bg-labs)] p-3">
      <header className="-mx-3 -mt-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-[var(--color-border-labs)] bg-[var(--color-bg-labs-tag)] px-3 py-3">
        <h2 className="inline-flex min-w-0 items-center gap-2 text-sm leading-[22px] font-medium text-[var(--color-text-primary)]">
          <Icon className="size-4 shrink-0 text-[var(--color-labs)]" />
          <span className="[overflow-wrap:anywhere]">{title}</span>
        </h2>
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-xs leading-5 text-[var(--color-text-description)]">
          {summary}
        </div>
      </header>
      {children}
    </section>
  )
}

/** Full-height placeholder for invalid, loading, and all-failed states. */
export function StatePanel({
  role,
  children,
}: {
  role?: "status" | "alert"
  children: ReactNode
}) {
  return (
    <div
      role={role}
      className={cn(
        "flex min-h-52 flex-col items-center justify-center gap-3 rounded-lg border p-6 text-center text-sm text-[var(--color-text-secondary)]",
        role === "alert"
          ? "border-[var(--color-border)] bg-[var(--color-bg-page)]"
          : "border-[var(--color-border-labs)] bg-[var(--color-bg-labs)]"
      )}
    >
      {children}
    </div>
  )
}

export function RetryButton({
  busy,
  onRetry,
}: {
  busy: boolean
  onRetry: () => void
}) {
  const { t } = useTranslation()
  return (
    <Button size="sm" variant="outline" disabled={busy} onClick={onRetry}>
      <RotateCw
        aria-hidden
        className={cn("size-3.5", busy && "animate-spin")}
      />
      {t("traceInsights.retryFailed")}
    </Button>
  )
}

export function MetricTiles({
  totals,
  coverageText,
}: {
  totals: TraceInsightsTotals
  coverageText: string
}) {
  const { t } = useTranslation()
  const newServices = { count: totals.newServiceCount }
  const tiles = [
    ["total-calls", "TotalCalls", totals.totalCalls, coverageText],
    [
      "service-count",
      "Services",
      totals.serviceCount,
      t("traceInsights.metricNewServices", newServices),
    ],
    [
      "extra-call-paths",
      "ExtraCallPaths",
      totals.extraCallToolCount,
      t("traceInsights.metricExtraCallHint"),
    ],
    [
      "missing-paths",
      "MissingPaths",
      totals.missingToolCount,
      t("traceInsights.metricMissingHint"),
    ],
  ] as const
  return (
    <div className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-[var(--color-border-labs)] bg-[var(--color-border-labs)] lg:grid-cols-4">
      {tiles.map(([id, label, value, hint]) => (
        <div
          key={id}
          className="flex flex-col gap-1 bg-[var(--color-bg-page)] p-3 text-xs"
        >
          <span className="text-[var(--color-text-secondary)]">
            {t(`traceInsights.metric${label}`)}
          </span>
          <span
            data-testid={`insights-${id}`}
            className="font-stats text-xl font-semibold text-[var(--color-text-primary)]"
          >
            {value}
          </span>
          <span className="text-[var(--color-text-description)]">{hint}</span>
        </div>
      ))}
    </div>
  )
}

interface CoverageNoticeProps {
  model: Exclude<TraceInsightsModel, { status: "all_failed" }>
  isRetryingFailed: boolean
  onRetryFailed: () => void
  onSelectBaseline: (traceId: string) => void
}

function BaselineMissingNotice({
  model,
  ...props
}: CoverageNoticeProps & {
  model: Extract<TraceInsightsModel, { status: "baseline_missing" }>
}) {
  const { t } = useTranslation()
  const { loaded, total } = model.coverage
  const body = { traceId: model.baselineTraceId, loaded, total }
  return (
    <div
      role="alert"
      data-testid="insights-baseline-missing"
      className="flex flex-col gap-3 rounded-lg border border-[var(--color-error)]/40 bg-[var(--color-bg-page)] p-4 text-sm"
    >
      <div className="flex items-start gap-2.5">
        <AlertTriangle
          aria-hidden
          className="mt-0.5 size-4 shrink-0 text-[var(--color-error)]"
        />
        <div className="flex min-w-0 flex-col gap-1">
          <p className="font-medium text-[var(--color-text-primary)]">
            {t("traceInsights.baselineMissingTitle")}
          </p>
          <p className="text-xs leading-5 text-[var(--color-text-secondary)]">
            {t("traceInsights.baselineMissingBody", body)}
          </p>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {model.availableBaselineIds.map((id) => (
          <Button key={id} size="sm" onClick={() => props.onSelectBaseline(id)}>
            {t("traceInsights.pickBaselineAction", {
              traceId: shortTraceId(id),
            })}
          </Button>
        ))}
        <RetryButton
          busy={props.isRetryingFailed}
          onRetry={props.onRetryFailed}
        />
      </div>
    </div>
  )
}

/** Baseline-missing pause or partial-coverage warning; null when complete. */
export function CoverageNotice(props: CoverageNoticeProps) {
  const { t } = useTranslation()
  const { loaded, total, failedTraceIds, isPartial } = props.model.coverage
  if (props.model.status === "baseline_missing") {
    return <BaselineMissingNotice {...props} model={props.model} />
  }
  if (!isPartial) return null
  const failedIds = failedTraceIds.join(", ")
  return (
    <div
      role="status"
      data-testid="insights-partial-coverage"
      className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-[var(--color-warning)]/40 bg-[var(--color-bg-page)] px-3 py-2.5 text-xs leading-5 text-[var(--color-text-secondary)]"
    >
      <div className="flex min-w-0 items-start gap-2">
        <AlertTriangle
          aria-hidden
          className="mt-0.5 size-4 shrink-0 text-[var(--color-warning)]"
        />
        <span className="[overflow-wrap:anywhere]">
          {t("traceInsights.partialCoverageNotice", {
            loaded,
            total,
            failedIds,
          })}
        </span>
      </div>
      <RetryButton
        busy={props.isRetryingFailed}
        onRetry={props.onRetryFailed}
      />
    </div>
  )
}

function TraceCardTitle({ trace }: { trace: TraceInsightsTraceSummary }) {
  const { t } = useTranslation()
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <span
        className="min-w-0 truncate font-mono font-medium text-[var(--color-text-primary)]"
        title={trace.traceId}
      >
        {trace.traceId}
      </span>
      <div className="flex shrink-0 items-center gap-1">
        {trace.isBaseline ? (
          <InsightsTag tone="labs">
            {t("traceInsights.baselineBadge")}
          </InsightsTag>
        ) : null}
        {trace.status !== "loaded" ? (
          <InsightsTag tone="error">
            {t("traceInsights.traceFailedBadge")}
          </InsightsTag>
        ) : null}
      </div>
    </div>
  )
}

function TraceCardBody({ trace }: { trace: TraceInsightsTraceSummary }) {
  const { t } = useTranslation()
  if (trace.status !== "loaded") {
    return <p>{t("traceInsights.traceLoadFailedNote")}</p>
  }
  const calls = { count: trace.dependencyCallCount ?? 0 }
  const services = { count: trace.serviceCount ?? 0 }
  return (
    <>
      <p className="line-clamp-1 text-[var(--color-text-secondary)]">
        {trace.task || t("traceCompare.metricNotReported")}
      </p>
      <p className="flex flex-wrap gap-x-3 gap-y-1">
        <span>
          {t("traceInsights.traceCallCount", calls)} ·{" "}
          {t("traceInsights.traceServiceCount", services)}
        </span>
        {trace.wallMs !== null ? (
          <span>{formatDurationMs(trace.wallMs)}</span>
        ) : null}
      </p>
    </>
  )
}

export function TraceCard({
  trace,
  onSelectBaseline,
  traceHref,
}: {
  trace: TraceInsightsTraceSummary
  onSelectBaseline: (traceId: string) => void
  traceHref: TraceHref
}) {
  const { t } = useTranslation()
  const { traceId, isBaseline } = trace
  const loaded = trace.status === "loaded"
  return (
    <div
      role="listitem"
      data-testid={`insights-trace-card-${traceId}`}
      className={cn(
        "flex min-w-0 flex-col justify-between gap-2 rounded-lg border bg-[var(--color-bg-page)] p-3 text-xs text-[var(--color-text-description)]",
        isBaseline
          ? "border-[var(--color-labs)] ring-1 ring-[var(--color-border-labs)]"
          : "border-[var(--color-border)]"
      )}
    >
      <div className="flex flex-col gap-1.5">
        <TraceCardTitle trace={trace} />
        <TraceCardBody trace={trace} />
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--color-border)] pt-2">
        <Button
          type="button"
          size="sm"
          variant={isBaseline ? "secondary" : "outline"}
          disabled={!loaded || isBaseline}
          aria-pressed={isBaseline}
          onClick={() => onSelectBaseline(traceId)}
        >
          {t(
            isBaseline
              ? "traceInsights.currentBaseline"
              : "traceInsights.setAsBaseline"
          )}
        </Button>
        {loaded ? (
          <Link to={traceHref(traceId)} className={LINK_CLASS}>
            {t("traceCompare.viewTrace")}
            <ExternalLink aria-hidden className="size-3" />
          </Link>
        ) : null}
      </div>
    </div>
  )
}
