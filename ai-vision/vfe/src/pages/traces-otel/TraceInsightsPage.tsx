/**
 * Architecture Insights: MCP service and tool calls across 3–5 traces picked
 * on the trace list, compared against a user-chosen baseline. The URL is the
 * only state (`trace` repeated, `baseline`); switching the baseline replaces
 * the entry without refetching, and source spans open with a plain link so
 * browser Back restores the selection. See ./traceInsightsData for the
 * counting contract.
 */
import {
  Fragment,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react"
import {
  useQueries,
  useQuery,
  type UseQueryResult,
} from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import {
  Link,
  useLocation,
  useNavigate,
  useSearchParams,
} from "react-router-dom"
import { AlertTriangle, ChevronDown, Loader2, Network } from "lucide-react"

import { parseTraceErrorRetryAfter } from "@/agents/traces/traceRetryAfter"
import { PageBreadcrumb } from "@/components/layout/PageBreadcrumb"
import { LabsSection } from "@/components/labs/shared/LabsSection"
import { fetchNativeTraceDetail } from "@/components/traces-otel/api"
import { formatDurationMs } from "@/components/traces-otel/format"
import { TraceBadge } from "@/components/traces-otel/shared/TraceBadge"
import type { NativeTraceDetailResponse } from "@/components/traces-otel/types"
import { Button } from "@/components/ui/button"
import { useAgent } from "@/contexts/AgentContext"
import { useSpace } from "@/contexts/SpaceContext"
import { useTimeFilter } from "@/contexts/TimeFilterContext"
import { listMcpConfigs } from "@/labs/mcp/mcpApi"
import { declaredMemorySemantics } from "@/labs/memory/memoryDisplay"
import { throwOnApiError } from "@/lib/api"
import {
  capacityErrorMessageKey,
  classifyCapacityError,
} from "@/lib/queryCapacityError"
import { getPresetTimeWindow } from "@/lib/timeFilter"
import { cn } from "@/lib/utils"
import {
  buildTraceInsightsModel,
  type CellKind,
  type InsightsCell,
  type InsightsTraceInput,
  type InsightsTraceSummary,
} from "./traceInsightsData"
import {
  INSIGHTS_MAX_TRACES,
  INSIGHTS_MIN_TRACES,
  buildInsightsSourceTraceHref,
  parseInsightsParams,
  withBaseline,
} from "./traceInsightsNavigation"

const KIND_LABEL_KEYS: Partial<Record<CellKind, string>> = {
  matched: "traceInsights.kind.matched",
  count_increased: "traceInsights.kind.countIncreased",
  count_decreased: "traceInsights.kind.countDecreased",
  added_service: "traceInsights.kind.addedService",
  added_tool: "traceInsights.kind.addedTool",
  missing_service: "traceInsights.kind.missingService",
  missing_tool: "traceInsights.kind.missingTool",
}

const STATE_CARD =
  "flex min-h-52 flex-col items-center justify-center gap-3 rounded-lg border border-[var(--color-border-labs)] bg-[var(--color-bg-labs)] p-6 text-center text-sm text-[var(--color-text-secondary)]"

const signed = (delta: number) => (delta > 0 ? `+${delta}` : `−${-delta}`)

function combineDetails(results: UseQueryResult<NativeTraceDetailResponse>[]) {
  return results.map((result) => ({
    status: (result.isFetching || result.isPending
      ? "loading"
      : result.isError
        ? "error"
        : "loaded") as InsightsTraceInput["status"],
    data: result.data,
    capacity: classifyCapacityError(result.error),
    retryAt: parseTraceErrorRetryAfter(result.error)?.retryAt,
    refetch: result.refetch,
  }))
}

function CellValue({ cell }: { cell: InsightsCell }) {
  const { t } = useTranslation()
  if (cell.count === null)
    return (
      <span title={t("traceInsights.kind.unavailable")}>
        —<span className="sr-only">{t("traceInsights.kind.unavailable")}</span>
      </span>
    )
  const label = KIND_LABEL_KEYS[cell.kind]
  return (
    <span className="inline-flex flex-wrap items-center justify-end gap-1.5">
      <span className="tabular-nums">{cell.count}</span>
      {label ? (
        <TraceBadge>
          {t(label)}
          {cell.delta ? ` ${signed(cell.delta)}` : ""}
        </TraceBadge>
      ) : null}
    </span>
  )
}

export function TraceInsightsPage() {
  const { t } = useTranslation()
  const [searchParams, setSearchParams] = useSearchParams()
  const location = useLocation()
  const navigate = useNavigate()
  const { traceIds, baselineTraceId } = useMemo(
    () => parseInsightsParams(searchParams),
    [searchParams]
  )
  const validCount =
    traceIds.length >= INSIGHTS_MIN_TRACES &&
    traceIds.length <= INSIGHTS_MAX_TRACES
  const { timeRange, isCustom, fromTimestamp, toTimestamp, queryRefreshTick } =
    useTimeFilter()
  const { from, to } = useMemo(
    () =>
      isCustom
        ? { from: fromTimestamp, to: toTimestamp }
        : getPresetTimeWindow(timeRange),
    [timeRange, isCustom, fromTimestamp, toTimestamp]
  )

  const { currentSpace } = useSpace()
  const { currentAgent, loading: agentLoading } = useAgent()
  const spaceId = currentSpace?.id ?? ""
  const agentProduct = currentAgent?.agent_product ?? ""
  const agentUuid = currentAgent?.uuid ?? null
  const scopeReady =
    !!spaceId &&
    !!agentProduct &&
    !!agentUuid &&
    agentUuid === searchParams.get("agent_uuid") &&
    !agentLoading
  const canRead = validCount && scopeReady
  const readId = useId()
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set())

  const details = useQueries({
    queries: (canRead ? traceIds : []).map((traceId) => ({
      queryKey: [
        "trace-insights",
        "detail",
        spaceId,
        traceId,
        from,
        to,
        agentProduct,
        agentUuid,
        readId,
      ],
      queryFn: async ({ signal }: { signal: AbortSignal }) => {
        const resp = await fetchNativeTraceDetail(spaceId, traceId, {
          agentProduct,
          agentUuid,
          from: from || undefined,
          to: to || undefined,
          signal,
        })
        return throwOnApiError(resp).data
      },
      staleTime: 0,
      gcTime: 0,
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
      retry: false,
    })),
    combine: combineDetails,
  })
  const lastRefresh = useRef(queryRefreshTick)
  useEffect(() => {
    if (lastRefresh.current === queryRefreshTick) return
    lastRefresh.current = queryRefreshTick
    if (details.some((detail) => detail.status === "loading")) return
    for (const detail of details) {
      if (detail.capacity?.retryable === false) continue
      if (detail.retryAt && detail.retryAt > Date.now()) continue
      void detail.refetch({ cancelRefetch: false })
    }
  }, [details, queryRefreshTick])

  const configsQuery = useQuery({
    queryKey: ["labs", "mcp", "configs", spaceId],
    queryFn: ({ signal }) => listMcpConfigs(spaceId, signal),
    staleTime: 60_000,
    enabled: canRead,
    retry: false,
  })
  const declared = useMemo(
    () => declaredMemorySemantics(configsQuery.data ?? []),
    [configsQuery.data]
  )
  const configsPending = canRead && configsQuery.isPending

  const model = useMemo(
    () =>
      buildTraceInsightsModel({
        selectedTraceIds: traceIds,
        baselineTraceId,
        traces: traceIds.map((traceId, index): InsightsTraceInput => {
          const detail = details[index]
          if (!detail || configsPending || detail.status === "loading")
            return { traceId, status: "loading" }
          if (detail.status === "error" || !detail.data)
            return { traceId, status: "error" }
          return { traceId, status: "loaded", detail: detail.data }
        }),
        declared,
      }),
    [traceIds, baselineTraceId, details, configsPending, declared]
  )

  const setBaseline = (traceId: string) =>
    setSearchParams(withBaseline(searchParams, traceId), {
      replace: true,
      state: location.state,
    })
  const reload = (traceId: string) =>
    details[traceIds.indexOf(traceId)]?.refetch()

  const backToTraceList = () => {
    const state = location.state
    if (state?.fromTraceList === true && validCount) {
      // A Personal list history entry omits its Space, so browser Back alone
      // would reopen that list in the currently selected Space.
      if (typeof state.implicitSpaceReturnSearch === "string") {
        const params = new URLSearchParams(state.implicitSpaceReturnSearch)
        if (params.get("spaceId") !== spaceId) {
          navigate(
            { pathname: "/trace", search: params.toString() },
            { replace: true }
          )
          return
        }
      }
      navigate(-1)
      return
    }
    const params = new URLSearchParams(searchParams)
    for (const key of ["trace", "baseline"]) params.delete(key)
    navigate(
      { pathname: "/trace", search: params.toString() },
      { replace: true }
    )
  }

  const traceById = new Map(model.traces.map((trace) => [trace.traceId, trace]))
  const ready =
    model.phase === "ready_partial" || model.phase === "ready_complete"
  const columns: InsightsTraceSummary[] = ready
    ? [
        traceById.get(model.baselineTraceId!)!,
        ...model.traces.filter(
          (trace) => trace.traceId !== model.baselineTraceId
        ),
      ]
    : model.traces
  const columnIndex = columns.map((trace) =>
    model.selectedTraceIds.indexOf(trace.traceId)
  )
  const comparing = ready && model.coverage.loaded > 1
  const failedTraces = model.traces.filter((trace) => trace.status === "error")
  const baselineSlot = model.baselineTraceId
    ? traceById.get(model.baselineTraceId)?.slotLabel
    : undefined

  const reloadButtons = (traces: InsightsTraceSummary[]) =>
    traces.map((trace) => {
      const capacity = details[traceIds.indexOf(trace.traceId)]?.capacity
      return capacity && !capacity.retryable ? (
        <p key={trace.traceId}>
          {trace.slotLabel} · {t(capacityErrorMessageKey(capacity, "detail"))}
        </p>
      ) : (
        <Button
          key={trace.traceId}
          size="sm"
          variant="outline"
          onClick={() => reload(trace.traceId)}
        >
          {t("traceInsights.reload", { slot: trace.slotLabel })}
        </Button>
      )
    })

  let body: ReactNode
  if (model.phase === "invalid_selection") {
    body = (
      <div className={STATE_CARD}>
        <Network aria-hidden className="size-7 text-[var(--color-labs)]" />
        <p>{t("traceInsights.invalid")}</p>
      </div>
    )
  } else if (!spaceId || (!agentLoading && !scopeReady)) {
    body = (
      <div role="alert" className={STATE_CARD}>
        {t(
          spaceId ? "error.agentNotInSpaceTitle" : "appState.spaceUnavailable"
        )}
      </div>
    )
  } else if (model.phase === "loading") {
    body = (
      <div role="status" className={STATE_CARD}>
        <Loader2
          aria-hidden
          className="size-6 animate-spin text-[var(--color-labs)] motion-reduce:animate-none"
        />
        <p>
          {t("traceInsights.loading", {
            loaded: model.coverage.loaded,
            total: model.coverage.total,
          })}
        </p>
      </div>
    )
  } else if (model.phase === "all_failed") {
    body = (
      <div
        role="alert"
        className="flex min-h-52 flex-col items-center justify-center gap-3 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-page)] p-6 text-center text-sm text-[var(--color-text-secondary)]"
      >
        <AlertTriangle
          aria-hidden
          className="size-6 text-[var(--color-error)]"
        />
        <p>{t("traceInsights.allFailed")}</p>
        <div className="flex flex-wrap justify-center gap-2">
          {reloadButtons(failedTraces)}
        </div>
      </div>
    )
  } else {
    body = (
      <>
        {model.phase === "baseline_missing" ? (
          <div
            role="alert"
            className="flex flex-col gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-page)] p-3 text-sm"
          >
            <p>
              {model.baselineMissingReason === "load_failed"
                ? t("traceInsights.paused.loadFailed", { slot: baselineSlot })
                : model.baselineMissingReason === "not_in_selection"
                  ? t("traceInsights.paused.notInSelection")
                  : t("traceInsights.paused.notSpecified")}
            </p>
            <div className="flex flex-wrap gap-2">
              {model.traces
                .filter((trace) => trace.status === "loaded")
                .map((trace) => (
                  <Button
                    key={trace.traceId}
                    size="sm"
                    variant="outline"
                    onClick={() => setBaseline(trace.traceId)}
                  >
                    {t("traceInsights.setBaseline", { slot: trace.slotLabel })}
                  </Button>
                ))}
              {reloadButtons(failedTraces)}
            </div>
          </div>
        ) : null}
        {model.phase === "ready_partial" ? (
          <div
            role="status"
            className="flex flex-col gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-page)] p-3 text-sm"
          >
            <p>
              {t("traceInsights.partial", {
                loaded: model.coverage.loaded,
                total: model.coverage.total,
              })}
            </p>
            {!comparing ? <p>{t("traceInsights.baselineOnly")}</p> : null}
            {failedTraces.length ? (
              <div className="flex flex-wrap gap-2">
                {reloadButtons(failedTraces)}
              </div>
            ) : null}
          </div>
        ) : null}

        <dl className="grid grid-cols-2 gap-2 lg:grid-cols-5">
          {[
            ["traceInsights.summary.totalCalls", model.summary.totalCalls],
            [
              "traceInsights.summary.servicesTools",
              `${model.summary.services} / ${model.summary.tools}`,
            ],
            [
              "traceInsights.summary.added",
              comparing
                ? t("traceInsights.summary.addedValue", {
                    services: model.summary.addedServices,
                    tools: model.summary.addedTools,
                  })
                : "—",
            ],
            [
              "traceInsights.summary.missing",
              comparing ? model.summary.missingDependencies : "—",
            ],
            [
              "traceInsights.summary.countChanges",
              comparing ? model.summary.countChanges : "—",
            ],
          ].map(([key, value]) => (
            <div
              key={key}
              className="flex min-w-0 flex-col gap-1 rounded-lg border border-[var(--color-border)] p-3"
            >
              <dt className="text-xs text-[var(--color-text-secondary)]">
                {t(String(key))}
              </dt>
              <dd className="text-base font-medium [overflow-wrap:anywhere] tabular-nums">
                {value}
              </dd>
            </div>
          ))}
        </dl>

        <LabsSection
          icon={Network}
          feature="mcp"
          title={t("traceInsights.title")}
        >
          {model.services.length === 0 ? (
            <p className="text-sm text-[var(--color-text-secondary)]">
              {t("traceInsights.noCalls")}
            </p>
          ) : (
            <div className="max-w-full overflow-x-auto">
              <table className="w-full min-w-[640px] border-collapse text-sm">
                <thead>
                  <tr className="border-b border-[var(--color-border-labs)] text-left text-xs text-[var(--color-text-secondary)]">
                    <th scope="col" className="px-2 py-2 font-medium">
                      {t("traceInsights.columns.service")}
                    </th>
                    <th
                      scope="col"
                      className="px-2 py-2 text-right font-medium"
                    >
                      {t("traceInsights.columns.total")}
                    </th>
                    <th
                      scope="col"
                      className="px-2 py-2 text-right font-medium"
                    >
                      {t("traceInsights.columns.traces")}
                    </th>
                    {columns.map((trace) => (
                      <th
                        key={trace.traceId}
                        scope="col"
                        className="px-2 py-2 text-right font-medium"
                      >
                        <span className="inline-flex flex-wrap items-center justify-end gap-1">
                          {trace.slotLabel}
                          {ready && trace.traceId === model.baselineTraceId ? (
                            <TraceBadge>
                              {t("traceInsights.baseline")}
                            </TraceBadge>
                          ) : null}
                          {trace.incomplete ? (
                            <TraceBadge>
                              {t("traceInsights.incomplete")}
                            </TraceBadge>
                          ) : null}
                        </span>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {model.services.map((group) => (
                    <Fragment key={JSON.stringify(group.serviceId)}>
                      <tr className="border-b border-[var(--color-border-labs)] font-medium">
                        <th scope="row" className="px-2 py-2 text-left">
                          <span className="inline-flex flex-wrap items-center gap-1.5">
                            <span className="font-mono [overflow-wrap:anywhere]">
                              {group.serviceId ??
                                t("traceInsights.serviceUnknown")}
                            </span>
                            {group.addedVsBaseline ? (
                              <TraceBadge>
                                {t("traceInsights.kind.addedService")}
                              </TraceBadge>
                            ) : null}
                          </span>
                        </th>
                        <td className="px-2 py-2 text-right tabular-nums">
                          {group.totalCalls}
                        </td>
                        <td className="px-2 py-2 text-right tabular-nums">
                          {group.tracesUsing}/{model.coverage.loaded}
                        </td>
                        {columnIndex.map((index) => {
                          const counts = group.tools.map(
                            (row) => row.cells[index].count
                          )
                          return (
                            <td
                              key={index}
                              className="px-2 py-2 text-right tabular-nums"
                            >
                              {counts[0] === null
                                ? "—"
                                : counts.reduce<number>(
                                    (sum, count) => sum + (count ?? 0),
                                    0
                                  )}
                            </td>
                          )
                        })}
                      </tr>
                      {group.tools.map((row) => {
                        const open = expanded.has(row.toolKey)
                        const listId = `trace-insights-${readId}-${encodeURIComponent(row.toolKey)}`
                        return (
                          <Fragment key={row.toolKey}>
                            <tr
                              data-tool-key={row.toolKey}
                              className="border-b border-[var(--color-border-labs)]"
                            >
                              <th
                                scope="row"
                                className="px-2 py-2 pl-5 text-left font-normal"
                              >
                                <button
                                  type="button"
                                  aria-expanded={open}
                                  aria-controls={listId}
                                  aria-label={t("traceInsights.showCalls", {
                                    tool: row.displayPath,
                                  })}
                                  className="inline-flex items-center gap-1.5 rounded text-left focus-visible:ring-2 focus-visible:ring-[var(--color-border-labs)] focus-visible:outline-none"
                                  onClick={() =>
                                    setExpanded((current) => {
                                      const next = new Set(current)
                                      if (!next.delete(row.toolKey))
                                        next.add(row.toolKey)
                                      return next
                                    })
                                  }
                                >
                                  <ChevronDown
                                    aria-hidden
                                    className={cn(
                                      "size-3.5 shrink-0 transition-transform motion-reduce:transition-none",
                                      !open && "-rotate-90"
                                    )}
                                  />
                                  <span className="font-mono [overflow-wrap:anywhere]">
                                    {row.displayPath}
                                  </span>
                                </button>
                                {row.category === "memory" ? (
                                  <TraceBadge className="ml-1.5">
                                    {t("traceInsights.memory")}
                                  </TraceBadge>
                                ) : null}
                              </th>
                              <td className="px-2 py-2 text-right tabular-nums">
                                {row.totalCalls}
                              </td>
                              <td className="px-2 py-2 text-right tabular-nums">
                                {row.tracesUsing}/{model.coverage.loaded}
                              </td>
                              {columnIndex.map((index) => (
                                <td
                                  key={index}
                                  data-trace-id={row.cells[index].traceId}
                                  data-kind={row.cells[index].kind}
                                  className="px-2 py-2 text-right"
                                >
                                  <CellValue cell={row.cells[index]} />
                                </td>
                              ))}
                            </tr>
                            {open ? (
                              <tr className="border-b border-[var(--color-border-labs)]">
                                <td
                                  colSpan={3 + columns.length}
                                  className="px-2 py-2 pl-8"
                                >
                                  <ul
                                    id={listId}
                                    className="flex flex-col gap-1"
                                  >
                                    {columnIndex.flatMap((index) =>
                                      row.cells[index].calls.map((call) => (
                                        <li
                                          key={`${call.traceId}:${call.spanId}`}
                                          data-span-id={call.spanId}
                                          className="flex flex-wrap items-center gap-2 text-xs"
                                        >
                                          <span className="font-medium">
                                            {model.traces[index].slotLabel}
                                          </span>
                                          <span className="font-mono [overflow-wrap:anywhere] text-[var(--color-text-secondary)]">
                                            {call.spanId}
                                          </span>
                                          <span className="tabular-nums">
                                            {formatDurationMs(call.durationMs)}
                                          </span>
                                          {call.status === "error" ? (
                                            <TraceBadge tone="error">
                                              {t("traceInsights.errorStatus")}
                                            </TraceBadge>
                                          ) : null}
                                          {call.argsSummary ? (
                                            <span className="min-w-0 truncate text-[var(--color-text-secondary)]">
                                              {call.argsSummary}
                                            </span>
                                          ) : null}
                                          <Link
                                            to={buildInsightsSourceTraceHref(
                                              searchParams,
                                              from,
                                              to,
                                              call.traceId,
                                              call.spanId
                                            )}
                                            className="text-[var(--color-labs)] underline-offset-2 hover:underline focus-visible:underline"
                                          >
                                            {t("traceInsights.openSpan")} ↗
                                          </Link>
                                        </li>
                                      ))
                                    )}
                                  </ul>
                                </td>
                              </tr>
                            ) : null}
                          </Fragment>
                        )
                      })}
                    </Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </LabsSection>
      </>
    )
  }

  return (
    <div className="flex min-w-0 flex-col gap-4 overflow-x-clip px-4 pt-3 pb-6">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <PageBreadcrumb
          pageTitle={t("traceInsights.title")}
          agent={currentAgent}
        />
        <Button variant="outline" size="sm" onClick={backToTraceList}>
          ← {t("traceInsights.back")}
        </Button>
      </div>
      {canRead ? (
        <section className="flex flex-col gap-2 rounded-lg border border-[var(--color-border-labs)] bg-[var(--color-bg-labs)] p-3 text-sm">
          <p className="font-medium">
            {t("traceInsights.coverage", {
              loaded: model.coverage.loaded,
              total: model.coverage.total,
            })}
          </p>
          <ul className="flex flex-wrap gap-2">
            {model.traces.map((trace) => {
              const isBaseline =
                ready && trace.traceId === model.baselineTraceId
              return (
                <li
                  key={trace.traceId}
                  className="flex max-w-full min-w-0 flex-wrap items-center gap-1.5 rounded-md border border-[var(--color-border)] bg-[var(--color-bg-page)] px-2 py-1"
                >
                  <span className="font-medium">{trace.slotLabel}</span>
                  <span
                    className="max-w-48 truncate font-mono text-xs"
                    title={trace.traceId}
                  >
                    {trace.traceId}
                  </span>
                  {trace.status === "loaded" ? (
                    <span className="text-xs text-[var(--color-text-secondary)]">
                      {trace.totalMcpCalls !== null
                        ? t("traceInsights.traceCalls", {
                            count: trace.totalMcpCalls,
                          })
                        : null}
                    </span>
                  ) : trace.status === "error" ? (
                    <TraceBadge>
                      {t("traceInsights.kind.unavailable")}
                    </TraceBadge>
                  ) : null}
                  {isBaseline ? (
                    <TraceBadge>{t("traceInsights.baseline")}</TraceBadge>
                  ) : ready && trace.status === "loaded" ? (
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-6 px-1.5 text-xs"
                      onClick={() => setBaseline(trace.traceId)}
                    >
                      {t("traceInsights.setBaseline", {
                        slot: trace.slotLabel,
                      })}
                    </Button>
                  ) : null}
                </li>
              )
            })}
          </ul>
          <p className="text-xs text-[var(--color-text-secondary)]">
            {t("traceInsights.disclaimer")}
          </p>
        </section>
      ) : null}
      {body}
    </div>
  )
}
