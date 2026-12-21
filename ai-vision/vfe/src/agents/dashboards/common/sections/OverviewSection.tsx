import { useEventWindow } from "@/agents/shared/hooks/useEventWindow"
import { useDashboardSectionPresentation } from "@/agents/shared/dashboardSectionPresentation"
import {
  measurementNumber,
  completeMeasurementSum,
  measurementSeconds,
} from "@/components/bizcharts/helpers/measurements"
import { QueryStateNotice } from "@/components/bizcharts/QueryStateNotice"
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
  pivotTimeseries,
} from "../shared/chartHelpers"

export interface OverviewSectionProps {
  scope: DashboardScope
  spaceId: string
  agentProduct: string
  timeRange: QueryTimeRange
  refreshTick?: number
  dashboardSummary?: UseSectionQueryReturn
  eventStream?: UseSectionQueryReturn
  confirmedEmpty?: boolean
}

export function OverviewSection({
  scope,
  spaceId,
  agentProduct,
  timeRange,
  refreshTick,
  dashboardSummary: sharedDashboardSummary,
  eventStream: sharedEventStream,
  confirmedEmpty = false,
}: OverviewSectionProps) {
  const { t } = useTranslation()
  const [collapsed, setCollapsed] = useState(false)
  const sourceSystem = useSourceSystem()

  const dashboardSummaryQuery = selectQuery(
    "dashboardSummaryQuery",
    sourceSystem
  )
  const eventStreamQuery = selectQuery("eventStreamQuery", sourceSystem)
  const tokenTimeseriesQuery = selectQuery("tokenTimeseriesQuery", sourceSystem)
  const tokenByModelTimeseriesQuery = selectQuery(
    "tokenByModelTimeseriesQuery",
    sourceSystem
  )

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
  const { events, eventTable } = useEventWindow(eventQuery, sharedEventStream)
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

  const summaryRow = dashboardSummary.data?.rows?.[0]
  const measurements = confirmedEmpty ? undefined : summaryRow

  const totalTokens = completeMeasurementSum(
    measurements?.input_tokens,
    measurements?.output_tokens
  )

  const activeTimeSeconds = measurementSeconds(measurements?.active_time_ms)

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
        name: t("dashboard.cacheRead"),
        color: seriesColors[2],
        strokeDasharray: "6 3",
      },
      {
        key: "reasoning_tokens",
        name: t("dashboard.reasoning"),
        color: seriesColors[3],
        strokeDasharray: "6 3",
      },
    ]

    if (
      rows.some((row) => measurementNumber(row.cache_creation_tokens) !== null)
    )
      metrics.push({
        key: "cache_creation_tokens",
        name: t("metrics.tokensCacheCreation"),
        color: seriesColors[4],
        strokeDasharray: "6 3",
      })
    return prepareTimeseriesRows(rows, metrics, timeRange, undefined, {
      preserveMissingValues: true,
    })
  }, [tokenTimeseries.data, timeRange, t])

  const tokenByModelCharts = useMemo(() => {
    const rows = (tokenByModel.data?.rows ?? []) as Record<string, unknown>[]
    if (rows.length === 0) return undefined

    return pivotTimeseries(rows, "model", "value", {
      timeRange,
    })
  }, [tokenByModel.data, timeRange])

  const embedded = useDashboardSectionPresentation([
    dashboardSummary.error,
    events.error,
    tokenTimeseries.error,
    tokenByModel.error,
  ])

  return (
    <section className={embedded ? "min-w-0" : "px-4 pb-3"}>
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
        {/* Hero metrics */}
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
            title={t("dashboard.tokenUsage")}
            helpText={t("dashboard.totalInputOutputHelp")}
            value={totalTokens}
            unitType="token"
            tone="info"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-3"
            title={t("dashboard.inputTokensPlain")}
            helpText={t("dashboard.inputHelp")}
            value={measurementNumber(measurements?.input_tokens)}
            unitType="token"
            tone="error"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-3"
            title={t("dashboard.outputTokens")}
            helpText={t("dashboard.outputGeneratedHelp")}
            value={measurementNumber(measurements?.output_tokens)}
            unitType="token"
            tone="warning"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-2"
            title={t("metrics.tokensCacheRead")}
            helpText={t("dashboard.cacheHelp")}
            value={measurementNumber(measurements?.cache_read_tokens)}
            unitType="token"
            tone="info"
            metricRole="detail"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-2"
            title={t("metrics.tokensCacheCreation")}
            helpText={t("dashboard.cacheWriteHelp")}
            value={measurementNumber(measurements?.cache_creation_tokens)}
            unitType="token"
            tone="info"
            metricRole="detail"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-2"
            title={t("metrics.tokensReasoning")}
            helpText={t("dashboard.reasoningHelp")}
            value={measurementNumber(measurements?.reasoning_tokens)}
            unitType="token"
            tone="auxiliary"
            metricRole="detail"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-2"
            title={t("dashboard.sessionCount")}
            value={
              measurementNumber(summaryRow?.total_sessions) ??
              (confirmedEmpty ? 0 : null)
            }
            unitType="plain"
            tone="success"
            loading={dashboardSummary.loading && !dashboardSummary.data}
            error={dashboardSummary.error}
          />
          <StatsCard
            className="col-span-2"
            title={t("dashboard.requests")}
            value={
              measurementNumber(summaryRow?.request_count) ??
              (confirmedEmpty ? 0 : null)
            }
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

        {/* Event stream */}
        {eventTable}

        {/* Token trend (4 lines: input/output/cache/reasoning) */}
        <ChartPanel
          className="col-span-24 xl:col-span-12"
          title={t("metrics.tokenTrend")}
          tooltip={t("charts.overlappingTokenHelp")}
          series={tokenTrendCharts?.series}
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

        {/* Token by model */}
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
