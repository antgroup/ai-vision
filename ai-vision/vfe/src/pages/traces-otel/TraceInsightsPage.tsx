/**
 * Architecture Insights: multi-trace (3–5) service dependency comparison
 * against a user-chosen baseline trace within one project (Space + Agent).
 *
 * Switching the baseline only updates the URL `baseline` parameter and
 * recomputes deltas in memory without refetching already-loaded traces.
 */
import { useMemo, useState } from "react"
import { useQueries, useQuery } from "@tanstack/react-query"
import type { TFunction } from "i18next"
import { useTranslation } from "react-i18next"
import { useLocation, useNavigate, useSearchParams } from "react-router-dom"
import { AlertTriangle, Loader2, Network } from "lucide-react"

import { PageBreadcrumb } from "@/components/layout/PageBreadcrumb"
import { fetchNativeTraceDetail } from "@/components/traces-otel/api"
import type { NativeTraceDetailResponse } from "@/components/traces-otel/types"
import { Button } from "@/components/ui/button"
import { useAgent } from "@/contexts/AgentContext"
import { useSpace } from "@/contexts/SpaceContext"
import { useTimeFilter } from "@/contexts/TimeFilterContext"
import { listMcpConfigs } from "@/labs/mcp/mcpApi"
import { declaredMemorySemantics } from "@/labs/memory/memoryDisplay"
import { getPresetTimeWindow } from "@/lib/timeFilter"
import {
  buildTraceInsightsModel,
  MAX_INSIGHTS_TRACES,
  MIN_INSIGHTS_TRACES,
  parseInsightsSelection,
  shortTraceId,
  type InsightsSelection,
  type TraceInsightsModel,
} from "./traceInsightsData"
import {
  CoverageNotice,
  InsightsCard,
  InsightsTag,
  MetricTiles,
  RetryButton,
  StatePanel,
  TraceCard,
  type TraceHref,
} from "./TraceInsightsParts"
import { DependenciesCard, type RowFilter } from "./TraceInsightsTable"
import { useCompareTraceHref } from "./useCompareTraceHref"

export interface TraceInsightsViewProps {
  model: TraceInsightsModel | null
  loading: boolean
  invalidSelection: boolean
  selectedCount: number
  isRetryingFailed: boolean
  onSelectBaseline: (traceId: string) => void
  onRetryFailed: () => void
  traceHref: TraceHref
}

type LoadedModel = Exclude<TraceInsightsModel, { status: "all_failed" }>

function TracesCard({
  model,
  coverageText,
  ...props
}: TraceInsightsViewProps & { model: LoadedModel; coverageText: string }) {
  const { t } = useTranslation()
  const summary = (
    <>
      <InsightsTag tone={model.coverage.isPartial ? "warning" : "default"}>
        {coverageText}
      </InsightsTag>
      <span>
        {t("traceInsights.activeBaselineLabel", {
          traceId: shortTraceId(model.baselineTraceId),
        })}
      </span>
    </>
  )
  return (
    <InsightsCard
      icon={Network}
      title={t("traceInsights.tracesCardTitle")}
      summary={summary}
    >
      <CoverageNotice model={model} {...props} />
      <div
        role="list"
        aria-label={t("traceInsights.tracesCardTitle")}
        className="grid grid-cols-1 gap-2.5 md:grid-cols-2 xl:grid-cols-3"
      >
        {model.traces.map((trace) => (
          <TraceCard key={trace.traceId} trace={trace} {...props} />
        ))}
      </div>
      <p className="text-xs leading-5 text-[var(--color-text-description)]">
        {t("traceInsights.honestScopeNote")}
      </p>
    </InsightsCard>
  )
}

function coverageLabel(t: TFunction, model: TraceInsightsModel): string {
  const { loaded, total } = model.coverage
  return t("traceInsights.coverageBadge", { loaded, total })
}

/** Invalid selection, loading, or every selected trace failed. */
function InsightsStatePanel(props: TraceInsightsViewProps) {
  const { model, selectedCount, isRetryingFailed, onRetryFailed } = props
  const { t } = useTranslation()
  if (props.invalidSelection) {
    return (
      <StatePanel>
        <Network aria-hidden className="size-7 text-[var(--color-labs)]" />
        <p>
          {t("traceInsights.invalidSelection", {
            min: MIN_INSIGHTS_TRACES,
            max: MAX_INSIGHTS_TRACES,
            count: selectedCount,
          })}
        </p>
      </StatePanel>
    )
  }
  if (props.loading || !model) {
    return (
      <StatePanel role="status">
        <Loader2
          aria-hidden
          className="size-6 animate-spin text-[var(--color-labs)] motion-reduce:animate-none"
        />
        <p>{t("traceInsights.loading", { count: selectedCount })}</p>
      </StatePanel>
    )
  }
  const coverage = coverageLabel(t, model)
  return (
    <StatePanel role="alert">
      <AlertTriangle aria-hidden className="size-6 text-[var(--color-error)]" />
      <p className="font-medium text-[var(--color-text-primary)]">
        {t("traceInsights.allFailedTitle")}
      </p>
      <p>{t("traceInsights.allFailedBody", { coverage })}</p>
      <RetryButton busy={isRetryingFailed} onRetry={onRetryFailed} />
    </StatePanel>
  )
}

export function TraceInsightsView(props: TraceInsightsViewProps) {
  const { model, invalidSelection, loading } = props
  const { t } = useTranslation()
  const [filter, setFilter] = useState<RowFilter>("all")
  const [expandedRowKeys, setExpandedRowKeys] = useState<
    Record<string, boolean>
  >({})
  if (invalidSelection || loading || !model || model.status === "all_failed") {
    return <InsightsStatePanel {...props} />
  }
  const coverageText = coverageLabel(t, model)
  const toggleRow = (key: string) =>
    setExpandedRowKeys((current) => ({ ...current, [key]: !current[key] }))
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <TracesCard {...props} model={model} coverageText={coverageText} />
      {model.status === "ready" ? (
        <>
          <MetricTiles totals={model.totals} coverageText={coverageText} />
          <DependenciesCard
            model={model}
            traceHref={props.traceHref}
            filter={filter}
            onFilterChange={setFilter}
            expandedRowKeys={expandedRowKeys}
            onToggleRow={toggleRow}
          />
        </>
      ) : null}
    </div>
  )
}

function useInsightsScope() {
  const { timeRange, isCustom, fromTimestamp, toTimestamp, queryRefreshTick } =
    useTimeFilter()
  const criteria = useMemo(
    () => ({
      window: isCustom
        ? { from: fromTimestamp, to: toTimestamp }
        : getPresetTimeWindow(timeRange),
      refreshTick: queryRefreshTick,
    }),
    [timeRange, isCustom, fromTimestamp, toTimestamp, queryRefreshTick]
  )
  const { from, to } = criteria.window
  const { refreshTick } = criteria
  const spaceId = useSpace().currentSpace?.id ?? ""
  const { currentAgent, loading: agentLoading } = useAgent()
  const agentProduct = currentAgent?.agent_product ?? ""
  const agentUuid = currentAgent?.uuid ?? null
  const timeKey = isCustom ? [from, to] : timeRange
  // Any scope change remounts the view, resetting filter and expanded rows.
  const viewKey = [spaceId, agentProduct, agentUuid, timeKey, refreshTick]
  return {
    from,
    to,
    refreshTick,
    spaceId,
    agentProduct,
    agentUuid,
    agentLoading,
    viewKey,
  }
}

type InsightsScope = ReturnType<typeof useInsightsScope>

async function fetchInsightsTrace(
  scope: InsightsScope,
  traceId: string,
  signal: AbortSignal
): Promise<NativeTraceDetailResponse> {
  const { spaceId, agentProduct, agentUuid, from, to } = scope
  const resp = await fetchNativeTraceDetail(spaceId, traceId, {
    agentProduct,
    agentUuid,
    from: from || undefined,
    to: to || undefined,
    signal,
  })
  if (resp.code !== 0) {
    throw new Error(resp.message || "trace detail unavailable")
  }
  return resp.data as NativeTraceDetailResponse
}

function useInsightsModel(selection: InsightsSelection, scope: InsightsScope) {
  const { spaceId, from, to, agentProduct, agentUuid, agentLoading } = scope
  const enabled = !!spaceId && selection.isValid
  const configsQuery = useQuery({
    queryKey: ["labs", "mcp", "configs", spaceId],
    queryFn: ({ signal }) => listMcpConfigs(spaceId, signal),
    staleTime: 60_000,
    enabled,
    retry: false,
  })
  const declared = useMemo(
    () => declaredMemorySemantics(configsQuery.data ?? []),
    [configsQuery.data]
  )
  // The baseline stays out of every query key so switching it never refetches.
  const detailScope = [from, to, agentProduct, agentUuid, scope.refreshTick]
  const traceQueries = useQueries({
    queries: (selection.isValid ? selection.traceIds : []).map((traceId) => ({
      queryKey: ["trace-insights", "detail", spaceId, traceId, ...detailScope],
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        fetchInsightsTrace(scope, traceId, signal),
      enabled: enabled && !agentLoading,
      staleTime: Infinity,
      refetchOnWindowFocus: false,
      refetchOnMount: false,
      retry: false,
    })),
  })
  const loading =
    enabled &&
    (agentLoading ||
      configsQuery.isPending ||
      traceQueries.some((query) => query.isPending))
  const model = useMemo(() => {
    if (!selection.isValid || loading) return null
    const detailsByTraceId = new Map<string, NativeTraceDetailResponse>()
    selection.traceIds.forEach((traceId, index) => {
      const query = traceQueries[index]
      if (query?.isSuccess && !query.isFetching && query.data) {
        detailsByTraceId.set(traceId, query.data)
      }
    })
    return buildTraceInsightsModel({
      selectedTraceIds: selection.traceIds,
      baselineTraceId: selection.baselineTraceId,
      detailsByTraceId,
      declared,
    })
  }, [selection, loading, traceQueries, declared])
  return { model, loading, traceQueries }
}

function useInsightsNavigation(selection: InsightsSelection, spaceId: string) {
  const [searchParams] = useSearchParams()
  const { state } = useLocation()
  const navigate = useNavigate()
  const selectBaseline = (nextBaseline: string) => {
    if (!selection.traceIds.includes(nextBaseline)) return
    if (nextBaseline === selection.baselineTraceId) return
    const next = new URLSearchParams(searchParams)
    next.set("baseline", nextBaseline)
    navigate(
      { search: next.toString() },
      { replace: true, state: state ?? undefined }
    )
  }
  const backToTraceList = () => {
    if (state?.fromTraceList === true) {
      // A Personal list entry omits its Space, so plain Back would reopen it
      // in the currently selected Space.
      if (typeof state.implicitSpaceReturnSearch === "string") {
        const params = new URLSearchParams(state.implicitSpaceReturnSearch)
        if (params.get("spaceId") !== spaceId) {
          const search = params.toString()
          navigate({ pathname: "/trace", search }, { replace: true })
          return
        }
      }
      navigate(-1)
      return
    }
    const params = new URLSearchParams(searchParams)
    for (const key of ["trace", "baseline"]) params.delete(key)
    const search = params.toString()
    navigate({ pathname: "/trace", search }, { replace: true })
  }
  return { selectBaseline, backToTraceList }
}

export function TraceInsightsPage() {
  const { t } = useTranslation()
  const [searchParams] = useSearchParams()
  const scope = useInsightsScope()
  const selection = useMemo(
    () => parseInsightsSelection(searchParams),
    [searchParams]
  )
  const { model, loading, traceQueries } = useInsightsModel(selection, scope)
  const nav = useInsightsNavigation(selection, scope.spaceId)
  const traceHref = useCompareTraceHref(scope.from, scope.to)
  const retryFailed = () => {
    for (const query of traceQueries) {
      if (query.isError) void query.refetch()
    }
  }
  return (
    <div className="flex min-w-0 flex-col gap-4 overflow-x-clip px-4 pt-3 pb-6">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <PageBreadcrumb
          pageTitle={t("traceInsights.title")}
          agentProduct={scope.agentProduct}
        />
        <Button variant="outline" size="sm" onClick={nav.backToTraceList}>
          ← {t("traceCompare.back")}
        </Button>
      </div>
      <TraceInsightsView
        key={JSON.stringify([scope.viewKey, selection.traceIds])}
        model={model}
        loading={loading}
        invalidSelection={!selection.isValid}
        selectedCount={selection.traceIds.length}
        isRetryingFailed={traceQueries.some((q) => q.isError && q.isFetching)}
        onSelectBaseline={nav.selectBaseline}
        onRetryFailed={retryFailed}
        traceHref={traceHref}
      />
    </div>
  )
}
