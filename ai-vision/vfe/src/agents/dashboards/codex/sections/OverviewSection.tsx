import { useEventWindow } from "@/agents/shared/hooks/useEventWindow"
import { useDashboardSectionPresentation } from "@/agents/shared/dashboardSectionPresentation"
import {
  measurementNumber,
  completeMeasurementSum,
  measurementSeconds,
} from "@/components/bizcharts/helpers/measurements"
import { QueryStateNotice } from "@/components/bizcharts/QueryStateNotice"
/**
 * Overview section for Codex dashboard.
 *
 * Grid layout:
 *   Row 1: hero-metrics (col 7) + event-stream (col 17)
 *   Row 2: token-trend (col 12) + token-trend-by-model (col 12)
 *
 * Differences from Claude Code:
 *   - 输入 Tokens（含缓存） instead of （不含缓存）
 */

import { useMemo, useState } from "react"
import { useTranslation } from "react-i18next"
import { ChevronDown, ChevronRight } from "lucide-react"

import type { DashboardScope, QueryTimeRange } from "@/agents/types"
import {
  useSectionQuery,
  type UseSectionQueryReturn,
} from "@/agents/shared/hooks/useSectionQuery"
import { StatsCard } from "@/components/bizcharts/statscard/StatsCard"
import { ChartPanel } from "@/components/bizcharts/charts/ChartPanel"
import type { ChartMetricConfig } from "@/components/bizcharts/charts/ChartPanel"
import { formatToken } from "@/lib/formatters"
import { cn } from "@/lib/utils"
import { useSourceSystem } from "@/contexts/SourceSystemContext"
import { selectQuery } from "../queries-select"
import {
  seriesColors,
  prepareTimeseriesRows,
  buildTokenComposition,
  pivotTimeseries,
} from "@/components/bizcharts/helpers/chartHelpers"

export interface OverviewSectionProps {
  scope: DashboardScope
  spaceId: string
  agentProduct: string
  timeRange: QueryTimeRange
  refreshTick?: number
  dashboardSummary?: UseSectionQueryReturn
}

export function OverviewSection({
  scope,
  spaceId,
  agentProduct,
  timeRange,
  refreshTick,
  dashboardSummary: sharedDashboardSummary,
}: OverviewSectionProps) {
  const { t } = useTranslation()
  const [collapsed, setCollapsed] = useState(false)

  const sourceSystem = useSourceSystem()
  const eventStreamQuery = selectQuery("eventStreamQuery", sourceSystem)
  const tokenByModelTimeseriesQuery = selectQuery(
    "tokenByModelTimeseriesQuery",
    sourceSystem
  )
  const dashboardSummaryQuery = selectQuery(
    "dashboardSummaryQuery",
    sourceSystem
  )
  const tokenTimeseriesQuery = selectQuery("tokenTimeseriesQuery", sourceSystem)

  // ── Queries ──────────────────────────────────────────────────
  const localDashboardSummary = useSectionQuery({
    queryKey: dashboardSummaryQuery.queryKey,
    scope,
    spaceId,
    agentProduct,
    timeRange,
    refreshTick,
    enabled: !sharedDashboardSummary,
  })
  const dashboardSummary = sharedDashboardSummary ?? localDashboardSummary

  const eventQuery = {
    queryKey: eventStreamQuery.queryKey,
    scope,
    spaceId,
    agentProduct,
    timeRange,
    refreshTick,
  }
  const { events, eventTable } = useEventWindow(eventQuery)
  const tokenTimeseries = useSectionQuery({
    queryKey: tokenTimeseriesQuery.queryKey,
    scope,
    spaceId,
    agentProduct,
    timeRange,
    refreshTick,
  })
  const tokenByModel = useSectionQuery({
    queryKey: tokenByModelTimeseriesQuery.queryKey,
    scope,
    spaceId,
    agentProduct,
    timeRange,
    refreshTick,
  })

  // ── Summary metrics ──────────────────────────────────────────
  const summaryRow = dashboardSummary.data?.rows?.[0]

  const inputTokens = measurementNumber(summaryRow?.input_tokens)
  const outputTokens = measurementNumber(summaryRow?.output_tokens)
  const cacheReadTokens = measurementNumber(summaryRow?.cache_read_tokens)

  // input_tokens already includes cached tokens ("含缓存"), so don't add cache_read again
  const totalTokens = completeMeasurementSum(inputTokens, outputTokens)
  const cacheHitRate =
    inputTokens !== null && inputTokens > 0 && cacheReadTokens !== null
      ? `${((cacheReadTokens / inputTokens) * 100).toFixed(1)}%`
      : undefined

  const activeTimeSeconds = measurementSeconds(summaryRow?.active_time_ms)

  // ── Event stream pagination (matches EventStreamTableWidget) ─

  // ── Token trend chart data ──────────────────────────────────
  const tokenTrendCharts = useMemo(() => {
    const rows = (tokenTimeseries.data?.rows ?? []) as Record<string, unknown>[]
    if (rows.length === 0) return undefined

    const metrics: ChartMetricConfig[] = [
      {
        key: "input_tokens",
        name: t("dashboard.input"),
        color: seriesColors[0],
      },
      {
        key: "output_tokens",
        name: t("dashboard.output"),
        color: seriesColors[1],
      },
      {
        key: "cache_read_tokens",
        name: t("dashboard.cacheInput"),
        color: seriesColors[2],
      },
    ]

    if (
      rows.some((row) => measurementNumber(row.cache_creation_tokens) !== null)
    )
      metrics.push({
        key: "cache_creation_tokens",
        name: t("metrics.tokensCacheCreation"),
        color: seriesColors[3],
        strokeDasharray: "6 3",
      })
    const trend = prepareTimeseriesRows(rows, metrics, timeRange, undefined, {
      preserveMissingValues: true,
    })
    const composition = buildTokenComposition(rows, {
      input: { ...metrics[0], name: t("charts.inputUncached") },
      output: metrics[1],
      cache: metrics[2],
    })
    return trend
      ? { ...trend, bar: composition?.bar, pie: composition?.pie }
      : undefined
  }, [tokenTimeseries.data, timeRange, t])

  // ── Token-by-model chart data ────────────────────────────────
  const tokenByModelCharts = useMemo(() => {
    const rows = (tokenByModel.data?.rows ?? []) as Record<string, unknown>[]
    if (rows.length === 0) return undefined

    return pivotTimeseries(rows, "model", "value", {
      timeRange,
    })
  }, [tokenByModel.data, timeRange])

  // ── Render ───────────────────────────────────────────────────
  const embedded = useDashboardSectionPresentation([
    dashboardSummary.error,
    events.error,
    tokenTimeseries.error,
    tokenByModel.error,
  ])

  return (
    <section className={embedded ? "min-w-0" : "px-4 pb-3"}>
      {/* Section header — matches FetchGroupSection */}
      {!embedded ? (
        <button
          type="button"
          className="flex items-center gap-2 hover:opacity-80"
          onClick={() => setCollapsed((prev) => !prev)}
        >
          {collapsed ? (
            <ChevronRight className="size-4 text-muted-foreground" />
          ) : (
            <ChevronDown className="size-4 text-muted-foreground" />
          )}
          <h2 className="text-base font-medium">{t("dashboard.overview")}</h2>
        </button>
      ) : null}

      <div
        className={cn(
          "mt-4 grid grid-cols-[repeat(24,minmax(0,1fr))] gap-4 transition-all",
          collapsed && "hidden",
          embedded && "mt-0 gap-3"
        )}
      >
        {/* ── Hero metrics (col-span-7) ─────────────────────── */}
        <div className="col-span-24 grid grid-cols-6 gap-4 xl:col-span-7">
          <QueryStateNotice
            className="col-span-6"
            error={dashboardSummary.error}
            loading={dashboardSummary.loading}
            hasData={!!dashboardSummary.data}
            updatedAt={dashboardSummary.updatedAt}
            onRetry={dashboardSummary.refetch}
          />
          <StatsCard
            className="col-span-6"
            title={t("dashboard.codexTotal")}
            helpText={t("dashboard.codexTotalHelp")}
            value={totalTokens}
            unitType="token"
            tone="info"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-3"
            title={t("dashboard.inputTokens")}
            helpText={t("dashboard.inputHelp")}
            value={inputTokens}
            unitType="token"
            tone="error"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-3"
            title={t("dashboard.outputTokens")}
            helpText={t("dashboard.outputHelp")}
            value={outputTokens}
            unitType="token"
            tone="warning"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-2"
            title={t("dashboard.cacheTokens")}
            helpText={t("dashboard.cacheHelp")}
            value={cacheReadTokens}
            unitType="token"
            tone="auxiliary"
            metricRole="detail"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-2"
            title={t("metrics.tokensCacheCreation")}
            helpText={t("dashboard.cacheWriteHelp")}
            value={measurementNumber(summaryRow?.cache_creation_tokens)}
            unitType="token"
            tone="info"
            metricRole="detail"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-2"
            title={t("dashboard.cacheHitRate")}
            helpText={t("dashboard.cacheHitHelp")}
            value={cacheHitRate}
            tone="success"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-2"
            title={t("dashboard.sessionCount")}
            value={measurementNumber(summaryRow?.total_sessions)}
            unitType="plain"
            tone="success"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-2"
            title={t("dashboard.requests")}
            value={measurementNumber(summaryRow?.request_count)}
            unitType="plain"
            tone="auxiliary"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-2"
            title={t(
              summaryRow?.pilot_activity_partial === true
                ? "dashboard.partialActiveTime"
                : "dashboard.activeTime"
            )}
            helpText={
              summaryRow?.pilot_activity_partial === true
                ? t("dashboard.partialActiveTimeHelp")
                : undefined
            }
            value={activeTimeSeconds}
            unitType="duration"
            tone="error"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
        </div>

        {/* ── Event stream (col-span-17) ────────────────────── */}
        {eventTable}

        {/* ── Token trend (col-span-12) ─────────────────────── */}
        <ChartPanel
          className="col-span-24 xl:col-span-12"
          title={t("metrics.tokenTrend")}
          tooltip={t("charts.tokenCompositionHelp")}
          series={tokenTrendCharts?.series}
          bar={tokenTrendCharts?.bar}
          pie={tokenTrendCharts?.pie}
          height={embedded ? 240 : 320}
          statsKeys={["min", "max"]}
          valueFormatter={formatToken}
          loading={tokenTimeseries.loading}
          error={
            tokenTimeseries.error ? String(tokenTimeseries.error) : undefined
          }
          emptyText={t("dashboard.emptyTrend")}
          updatedAt={tokenTimeseries.updatedAt}
          onRetry={tokenTimeseries.refetch}
        />

        {/* ── Token by model (col-span-12) ──────────────────── */}
        <ChartPanel
          className="col-span-24 xl:col-span-12"
          title={t("metrics.tokenByModel")}
          series={tokenByModelCharts?.series}
          bar={tokenByModelCharts?.bar}
          pie={tokenByModelCharts?.pie}
          height={embedded ? 240 : 320}
          valueFormatter={formatToken}
          loading={tokenByModel.loading}
          error={tokenByModel.error ?? undefined}
          emptyText={t("dashboard.emptyModels")}
          updatedAt={tokenByModel.updatedAt}
          onRetry={tokenByModel.refetch}
        />
      </div>
    </section>
  )
}
