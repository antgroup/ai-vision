import { useMemo } from "react"
import { useQueries } from "@tanstack/react-query"
import {
  AlertTriangle,
  ArrowLeft,
  ArrowUpRight,
  Info,
  Layers,
  Loader2,
} from "lucide-react"
import { useTranslation } from "react-i18next"
import {
  Link,
  useLocation,
  useNavigate,
  useSearchParams,
} from "react-router-dom"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { fetchNativeTraceDetail } from "@/components/traces-otel/api"
import { useSpace } from "@/contexts/SpaceContext"
import { useAgent } from "@/contexts/AgentContext"
import { setAgentProductInSearch } from "@/agents/lib/agentDashboardRoute"
import {
  buildTraceDependencySummary,
  compareTraceDependencies,
  parseInsightsSelection,
  type DependencyDiffKind,
  type TraceDependencySummary,
} from "./traceInsightsData"

const DIFF_BADGE_CLASS: Record<DependencyDiffKind, string> = {
  baseline: "bg-muted text-muted-foreground",
  unchanged: "bg-muted/60 text-muted-foreground",
  "extra-call":
    "border border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300",
  "fewer-call":
    "border border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-300",
  "added-service":
    "border border-violet-300 bg-violet-50 text-violet-700 dark:border-violet-700 dark:bg-violet-950/40 dark:text-violet-300",
  "added-tool":
    "border border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
  "missing-dependency":
    "border border-destructive/40 bg-destructive/10 text-destructive",
}

function shortId(traceId: string) {
  return traceId.length > 10
    ? `${traceId.slice(0, 6)}…${traceId.slice(-4)}`
    : traceId
}

export function TraceInsightsPage() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const location = useLocation()
  const [searchParams, setSearchParams] = useSearchParams()
  const { currentSpace } = useSpace()
  const { currentAgent } = useAgent()

  const spaceId = searchParams.get("spaceId") || currentSpace?.id || ""
  const agentProduct =
    searchParams.get("agent") || currentAgent?.agent_product || ""
  const agentUuid = searchParams.get("agent_uuid") || currentAgent?.uuid || ""
  const from = searchParams.get("from") || undefined
  const to = searchParams.get("to") || undefined
  const { traceIds, baselineId } = useMemo(
    () =>
      parseInsightsSelection(
        searchParams.get("traces"),
        searchParams.get("baseline")
      ),
    [searchParams]
  )

  const queries = useQueries({
    queries: traceIds.map((traceId) => ({
      queryKey: ["traceInsightsDetail", spaceId, traceId, agentUuid, from, to],
      enabled: Boolean(spaceId && traceId),
      retry: false,
      queryFn: async ({ signal }) => {
        const resp = await fetchNativeTraceDetail(spaceId, traceId, {
          agentProduct,
          agentUuid,
          from,
          to,
          signal,
        })
        if (resp.code !== 0 || !resp.data) {
          throw new Error(resp.message || "trace detail unavailable")
        }
        return resp.data
      },
    })),
  })

  const isLoading = queries.some((query) => query.isLoading)

  const comparison = useMemo(() => {
    const inputs: Array<
      TraceDependencySummary | { traceId: string; state: "error" }
    > = traceIds.map((traceId, index) => {
      const q = queries[index]
      if (!q || q.isError || !q.data) {
        return { traceId, state: "error" }
      }
      return buildTraceDependencySummary(traceId, q.data.spans ?? [])
    })
    return compareTraceDependencies(inputs, baselineId)
  }, [traceIds, queries, baselineId])

  const backToListSearch = useMemo(() => {
    const params = new URLSearchParams()
    if (spaceId) params.set("spaceId", spaceId)
    params.set("source_system", "signoz")
    if (from) params.set("from", from)
    if (to) params.set("to", to)
    return setAgentProductInSearch(params.toString(), agentProduct, {
      agentUuid,
    })
  }, [spaceId, from, to, agentProduct, agentUuid])

  const selectBaseline = (nextBaseline: string) => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        next.set("baseline", nextBaseline)
        return next
      },
      { replace: true }
    )
  }

  const buildSpanHref = (traceId: string, spanId: string) => {
    const params = new URLSearchParams()
    if (spaceId) params.set("spaceId", spaceId)
    params.set("source_system", "signoz")
    params.set("traceId", traceId)
    params.set("focus_span", spanId)
    if (from) params.set("from", from)
    if (to) params.set("to", to)
    return `/trace?${setAgentProductInSearch(params.toString(), agentProduct, { agentUuid })}`
  }

  return (
    <div className="flex flex-col gap-5 p-6" data-testid="trace-insights-page">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <Button
            variant="ghost"
            size="sm"
            className="-ml-2 h-8 text-muted-foreground"
            onClick={() => navigate(`/trace?${backToListSearch}`)}
          >
            <ArrowLeft className="mr-1 size-4" aria-hidden="true" />
            {t("traceInsights.back")}
          </Button>
          <div className="flex flex-wrap items-center gap-2">
            <Layers className="size-5 text-primary" aria-hidden="true" />
            <h1 className="text-xl font-semibold">
              {t("traceInsights.title")}
            </h1>
            <Badge variant="secondary" data-testid="insights-coverage">
              {t("traceInsights.coverage", {
                loaded: comparison.coverage.loaded,
                total: comparison.coverage.total,
              })}
            </Badge>
          </div>
          <p className="text-sm text-muted-foreground">
            {t("traceInsights.subtitle")}
          </p>
        </div>

        <label className="flex items-center gap-2 text-sm">
          <span className="font-medium text-muted-foreground">
            {t("traceInsights.baselineLabel")}
          </span>
          <select
            data-testid="insights-baseline-select"
            className="h-9 rounded-md border bg-background px-2.5 text-sm"
            value={comparison.baselineTraceId ?? ""}
            disabled={isLoading || comparison.loadedTraceIds.length === 0}
            onChange={(event) => selectBaseline(event.target.value)}
          >
            {!comparison.baselineTraceId && (
              <option value="">{t("traceInsights.selectBaseline")}</option>
            )}
            {comparison.loadedTraceIds.map((traceId) => (
              <option key={traceId} value={traceId} title={traceId}>
                {shortId(traceId)}
              </option>
            ))}
          </select>
        </label>
      </div>

      <div className="flex items-start gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
        <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
        <p>{t("traceInsights.disclaimer")}</p>
      </div>

      {isLoading ? (
        <div className="flex items-center gap-2 py-12 text-sm text-muted-foreground">
          <Loader2 className="size-4 animate-spin" aria-hidden="true" />
          {t("common.loading")}
        </div>
      ) : comparison.status === "invalid-selection" ? (
        <div
          data-testid="insights-invalid-selection"
          className="rounded-lg border p-6 text-sm text-muted-foreground"
        >
          {t("traceInsights.needRange")}
        </div>
      ) : (
        <>
          {comparison.failedTraceIds.length > 0 && (
            <div
              data-testid="insights-failed-traces"
              className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2.5 text-xs text-amber-800 dark:text-amber-200"
            >
              <AlertTriangle
                className="mt-0.5 size-4 shrink-0"
                aria-hidden="true"
              />
              <span>
                {t("traceInsights.failedNotice", {
                  ids: comparison.failedTraceIds.join(", "),
                })}
              </span>
            </div>
          )}

          {comparison.status === "baseline-missing" && (
            <div
              data-testid="insights-baseline-missing"
              className="rounded-lg border border-destructive/40 bg-destructive/10 px-4 py-3 text-sm text-destructive"
            >
              {t("traceInsights.baselineMissing")}
            </div>
          )}

          <div className="overflow-x-auto rounded-lg border">
            <table
              data-testid="insights-dependency-table"
              className="w-full min-w-[680px] border-collapse text-sm"
            >
              <thead className="border-b bg-muted/40 text-left text-xs text-muted-foreground">
                <tr>
                  <th className="px-3 py-2.5 font-medium">
                    {t("traceInsights.colDependency")}
                  </th>
                  <th className="px-3 py-2.5 font-medium">
                    {t("traceInsights.colTotal")}
                  </th>
                  {comparison.loadedTraceIds.map((traceId) => (
                    <th key={traceId} className="px-3 py-2.5 font-medium">
                      <div className="flex items-center gap-1.5">
                        <span className="font-mono">{shortId(traceId)}</span>
                        {traceId === comparison.baselineTraceId && (
                          <Badge variant="outline" className="text-[10px]">
                            {t("traceInsights.baselineTag")}
                          </Badge>
                        )}
                      </div>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y">
                {comparison.rows.map((row) => (
                  <tr
                    key={row.dependencyId}
                    data-dependency-id={row.dependencyId}
                    data-testid={`insights-row-${row.dependencyKey}`}
                  >
                    <td className="px-3 py-3 align-top">
                      <div className="font-mono font-medium">
                        {row.dependencyKey}
                      </div>
                      <div className="text-xs text-muted-foreground">
                        {row.service} · {row.tool}
                      </div>
                    </td>
                    <td
                      data-testid={`insights-total-${row.dependencyKey}`}
                      className="px-3 py-3 align-top font-semibold tabular-nums"
                    >
                      {row.totalCalls}
                    </td>
                    {row.cells.map((cell) => (
                      <td
                        key={cell.traceId}
                        data-testid={`insights-cell-${row.dependencyKey}-${cell.traceId}`}
                        className="px-3 py-3 align-top"
                      >
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-medium tabular-nums">
                            {cell.count}
                          </span>
                          {comparison.status === "ready" && (
                            <span
                              className={`inline-flex items-center rounded px-1.5 py-0.5 text-[11px] font-medium ${DIFF_BADGE_CLASS[cell.kind]}`}
                            >
                              {t(`traceInsights.diff.${cell.kind}`, {
                                delta:
                                  cell.delta !== null
                                    ? Math.abs(cell.delta)
                                    : 0,
                              })}
                            </span>
                          )}
                        </div>
                        {cell.spans.length > 0 && (
                          <div className="mt-1.5 flex flex-wrap gap-1">
                            {cell.spans.map((span, idx) => (
                              <Link
                                key={span.spanId}
                                data-testid="insights-span-link"
                                to={buildSpanHref(cell.traceId, span.spanId)}
                                state={{
                                  fromInsights:
                                    location.pathname + location.search,
                                }}
                                className="inline-flex items-center gap-0.5 rounded border bg-background px-1.5 py-0.5 font-mono text-[11px] hover:bg-muted"
                              >
                                <span>#{idx + 1}</span>
                                <ArrowUpRight
                                  className="size-3"
                                  aria-hidden="true"
                                />
                              </Link>
                            ))}
                          </div>
                        )}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  )
}
