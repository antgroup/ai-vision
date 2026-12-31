import { Fragment, useEffect, useId, useRef, useState } from "react"
import { useQueries } from "@tanstack/react-query"
import { ChevronRight, Network, SquareArrowOutUpRight, X } from "lucide-react"
import { useTranslation } from "react-i18next"
import { useSearchParams } from "react-router-dom"

import {
  buildTraceDetailHref,
  setTraceSessionTimeRange,
} from "@/agents/traces/sofaTraceTime"
import type { TraceQueryTimeRange } from "@/agents/types/langfuse"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { TraceRecordControls } from "@/components/traces/shared/TraceRecordControls"
import { fetchNativeTraceDetail } from "@/components/traces-otel/api"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { throwOnApiError } from "@/lib/api"
import { cn } from "@/lib/utils"
import {
  collectTraceDependencies,
  compareTraceDependencies,
} from "./traceDependencies"

export interface SelectedTrace {
  traceId: string
  timeRange: Required<TraceQueryTimeRange>
  sessionTimeRange: Required<TraceQueryTimeRange>
}

interface SourceProps {
  traces: SelectedTrace[]
  spaceId: string
  agentUuid: string
  onOpenSource: (trace: SelectedTrace, spanId: string) => void
}

interface InsightsProps extends SourceProps {
  agentProduct: string
  userUuid: string
}

type ComparisonResult = ReturnType<typeof compareTraceDependencies>

const traceLabels = ["A", "B", "C", "D", "E"]

/** Mount the reads only inside the open dialog. A source opens the list's own drawer above it. */
export function TraceDependencyInsights(props: InsightsProps) {
  const { t } = useTranslation()
  const eligible =
    props.traces.length >= 3 && props.traces.length <= traceLabels.length
  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button
          size="sm"
          variant="outline"
          disabled={!eligible}
          title={t("traceInsights.selectionHint")}
        >
          <Network aria-hidden className="size-3.5" />
          {t("traceInsights.title")}
          {!eligible && (
            <span aria-hidden className="text-xs text-muted-foreground">
              {t("traceInsights.range")}
            </span>
          )}
        </Button>
      </DialogTrigger>
      {eligible && (
        <DialogContent
          size="workspace"
          showCloseButton={false}
          className="gap-3 rounded-xl p-4 sm:gap-4 sm:p-5"
        >
          <div className="flex min-w-0 items-start justify-between gap-3">
            <div className="space-y-1">
              <DialogTitle className="flex items-center gap-2 text-base leading-6">
                <Network
                  aria-hidden
                  className="size-4 shrink-0 text-[var(--color-labs)]"
                />
                {t("traceInsights.title")}
              </DialogTitle>
              <DialogDescription>
                {t("traceInsights.description")}
              </DialogDescription>
            </div>
            <DialogClose asChild>
              <Button
                variant="ghost"
                size="icon-sm"
                aria-label={t("common.close")}
              >
                <X aria-hidden />
              </Button>
            </DialogClose>
          </div>
          <Comparison {...props} />
        </DialogContent>
      )}
    </Dialog>
  )
}

function Comparison({ agentProduct, userUuid, ...source }: InsightsProps) {
  const { t } = useTranslation()
  const { traces, spaceId, agentUuid } = source
  const readId = useId()
  const [baselineId, setBaselineId] = useState(
    traces[traces.length - 1].traceId
  )
  const queries = useQueries({
    queries: traces.map(({ traceId, timeRange }) => ({
      queryKey: [
        "trace-dependencies",
        userUuid,
        spaceId,
        agentUuid,
        agentProduct,
        traceId,
        timeRange,
        readId,
      ],
      queryFn: async ({ signal }: { signal: AbortSignal }) => {
        const response = await fetchNativeTraceDetail(spaceId, traceId, {
          agentProduct,
          agentUuid,
          ...timeRange,
          signal,
        })
        return collectTraceDependencies(traceId, throwOnApiError(response).data)
      },
      networkMode: "offlineFirst" as const,
      retry: false,
      gcTime: 0,
      staleTime: Infinity,
    })),
  })
  const failed = queries.filter((query) => query.isError)
  const loading = queries.some((query) => query.isPending)
  const result = compareTraceDependencies(
    traces.map((trace) => trace.traceId),
    queries.map((query) => (query.isSuccess ? query.data : undefined)),
    baselineId
  )

  return (
    <>
      <fieldset className="min-w-0">
        <legend className="sr-only">{t("traceInsights.baseline")}</legend>
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <span className="font-medium">{t("traceInsights.baseline")}</span>
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span role="status">
              {t("traceInsights.coverage", {
                loaded: result.loaded,
                total: traces.length,
              })}
            </span>
            {failed.length > 0 && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => failed.forEach((query) => void query.refetch())}
              >
                {t("common.retry")}
              </Button>
            )}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {traces.map(({ traceId }, index) => {
            const query = queries[index]
            const active = baselineId === traceId
            return (
              <label
                key={traceId}
                className={cn(
                  "flex min-w-0 flex-[1_1_10rem] items-start gap-2 rounded-lg border p-2 text-xs sm:p-3",
                  active &&
                    "border-[var(--color-labs)] bg-[var(--color-bg-labs)]",
                  query.isSuccess
                    ? "cursor-pointer hover:border-[var(--color-labs)]"
                    : "text-muted-foreground"
                )}
              >
                <input
                  type="radio"
                  name={readId}
                  value={traceId}
                  checked={active}
                  disabled={!query.isSuccess}
                  onChange={() => setBaselineId(traceId)}
                  className="mt-0.5 shrink-0 accent-[var(--color-labs)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                />
                <span className="min-w-0">
                  <span className="font-semibold">{traceLabels[index]}</span>
                  {query.isError && (
                    <span className="ml-2 text-destructive">
                      {t("traceInsights.unavailable")}
                    </span>
                  )}
                  {query.isPending && (
                    <span className="ml-2">{t("common.loading")}</span>
                  )}
                  <span className="block font-mono break-all text-muted-foreground sm:mt-1">
                    {traceId}
                  </span>
                </span>
              </label>
            )
          })}
        </div>
      </fieldset>

      {loading ? (
        <p role="status">{t("common.loading")}</p>
      ) : result.issue ? (
        <p role="alert" className="rounded-lg bg-muted p-4">
          {t(`traceInsights.${result.issue}`)}
        </p>
      ) : !result.rows.length ? (
        <p role="status" className="rounded-lg bg-muted p-4">
          {t("traceInsights.empty")}
        </p>
      ) : (
        <DependencyTable {...source} result={result} baselineId={baselineId} />
      )}
    </>
  )
}

const countCell =
  "min-w-0 px-3 py-2 before:mr-2 before:text-xs before:font-normal before:text-muted-foreground before:content-[attr(data-label)] @min-[800px]:table-cell @min-[800px]:py-3 @min-[800px]:before:hidden"

function DependencyTable({
  result,
  baselineId,
  ...source
}: SourceProps & { result: ComparisonResult; baselineId: string }) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState<string | null>(null)
  const headers = source.traces.map(({ traceId }, index) =>
    traceId === baselineId
      ? t("traceInsights.baselineTrace", { label: traceLabels[index] })
      : traceLabels[index]
  )
  return (
    <div className="@container min-w-0 rounded-lg border">
      <table
        aria-label={t("traceInsights.paths")}
        className="block w-full text-left text-sm tabular-nums @min-[800px]:table"
      >
        <thead className="hidden bg-muted/60 text-xs text-muted-foreground @min-[800px]:table-header-group">
          <tr>
            <th scope="col" className="min-w-36 px-3 py-3 font-medium">
              {t("traceInsights.path")}
            </th>
            <th scope="col" className="px-3 py-3 font-medium">
              {t("traceInsights.calls")}
            </th>
            <th scope="col" className="px-3 py-3 font-medium">
              {t("traceInsights.traces")}
            </th>
            {headers.map((header, index) => (
              <th
                scope="col"
                key={header}
                className={cn(
                  "min-w-24 px-3 py-3 font-medium",
                  source.traces[index].traceId === baselineId &&
                    "text-[var(--color-labs)]"
                )}
              >
                {header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="block @min-[800px]:table-row-group">
          {result.rows.map((row) => (
            <Fragment key={row.key}>
              <tr className="grid grid-cols-2 border-t py-1 first:border-t-0 @min-[800px]:table-row @min-[800px]:first:border-t">
                <th
                  scope="row"
                  className="col-span-2 min-w-0 px-3 py-2 font-medium @min-[800px]:max-w-72"
                >
                  <button
                    type="button"
                    aria-expanded={expanded === row.key}
                    onClick={() =>
                      setExpanded(expanded === row.key ? null : row.key)
                    }
                    className="flex min-h-7 max-w-full items-center gap-1 rounded-sm text-left font-mono break-all hover:underline focus-visible:outline-2 focus-visible:outline-ring"
                  >
                    <ChevronRight
                      aria-hidden
                      className={cn(
                        "size-4 shrink-0 text-muted-foreground",
                        expanded === row.key && "rotate-90"
                      )}
                    />
                    {row.serverId.includes(".") ||
                    row.toolName.includes(".") ? (
                      <span className="grid gap-1">
                        <span>
                          <span className="font-sans text-xs text-muted-foreground">
                            {t("labs.mcp.span.server")}
                          </span>{" "}
                          {row.serverId}
                        </span>
                        <span>
                          <span className="font-sans text-xs text-muted-foreground">
                            {t("labs.mcp.span.tool")}
                          </span>{" "}
                          {row.toolName}
                        </span>
                      </span>
                    ) : (
                      <span>
                        {row.serverId}.{row.toolName}
                      </span>
                    )}
                  </button>
                </th>
                <td
                  data-label={t("traceInsights.calls")}
                  className={cn(countCell, "font-semibold")}
                >
                  {row.calls}
                </td>
                <td
                  data-label={t("traceInsights.traces")}
                  className={countCell}
                >
                  {row.traceCount}/{result.loaded}
                </td>
                {row.cells.map((cell, index) => (
                  <td
                    key={source.traces[index].traceId}
                    data-label={headers[index]}
                    className={cn(
                      countCell,
                      "col-span-2 flex flex-wrap items-center gap-x-2 before:min-w-20",
                      source.traces[index].traceId === baselineId &&
                        "bg-[var(--color-bg-labs)]"
                    )}
                  >
                    {cell
                      ? cell.spanIds.length
                      : t("traceInsights.unavailable")}
                    {cell && cell.change !== null && (
                      <span className="block text-xs font-medium text-[var(--color-labs)] @min-[800px]:mt-1">
                        {typeof cell.change === "number"
                          ? t(
                              cell.change > 0
                                ? "traceInsights.more"
                                : "traceInsights.fewer",
                              { count: Math.abs(cell.change) }
                            )
                          : t(`traceInsights.${cell.change}`)}
                      </span>
                    )}
                  </td>
                ))}
              </tr>
              {expanded === row.key && (
                <tr className="block border-t bg-muted/30 @min-[800px]:table-row">
                  <td
                    colSpan={source.traces.length + 3}
                    className="block px-4 py-3 @min-[800px]:table-cell"
                  >
                    <SourceSpans {...source} row={row} />
                  </td>
                </tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  )
}

const SOURCE_PAGE_SIZE = 5

function SourceSpans({
  traces,
  spaceId,
  agentUuid,
  onOpenSource,
  row,
}: SourceProps & { row: ComparisonResult["rows"][number] }) {
  const { t } = useTranslation()
  const [params] = useSearchParams()
  const [limit, setLimit] = useState(SOURCE_PAGE_SIZE)
  const opener = useRef<HTMLAnchorElement>(null)
  useEffect(() => {
    if (params.has("traceId") || !opener.current) return
    opener.current.focus({ preventScroll: true })
    opener.current = null
  }, [params])

  const search = new URLSearchParams(params)
  search.set("spaceId", spaceId)
  search.set("agent_uuid", agentUuid)
  search.set("source_system", "signoz")

  // Each path has one display limit across all traces in selection order.
  const shown = Math.min(limit, row.calls)
  const visible: string[][] = []
  let remaining = shown
  for (const cell of row.cells) {
    if (!remaining) break
    const ids = cell?.spanIds.slice(0, remaining) ?? []
    visible.push(ids)
    remaining -= ids.length
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="text-muted-foreground">
          {t("traceInsights.sources")}
        </span>
        {visible.map((spanIds, index) => {
          if (!spanIds.length) return null
          const trace = traces[index]
          const base = setTraceSessionTimeRange(
            new URLSearchParams(search),
            trace.sessionTimeRange
          )
          return spanIds.map((spanId) => (
            <a
              key={JSON.stringify([trace.traceId, spanId])}
              href={buildTraceDetailHref(
                base,
                trace.traceId,
                trace.timeRange,
                spanId
              )}
              onClick={(event) => {
                if (
                  event.ctrlKey ||
                  event.metaKey ||
                  event.shiftKey ||
                  event.altKey
                )
                  return
                event.preventDefault()
                opener.current = event.currentTarget
                onOpenSource(trace, spanId)
              }}
              className="inline-flex min-w-0 items-center gap-2 rounded-md border bg-card px-2 py-1.5 hover:underline focus-visible:outline-2 focus-visible:outline-ring"
            >
              <span className="font-semibold">{traceLabels[index]}</span>
              <span className="font-mono break-all">{spanId}</span>
              <SquareArrowOutUpRight
                aria-hidden
                className="size-3 shrink-0 text-muted-foreground"
              />
            </a>
          ))
        })}
      </div>
      <TraceRecordControls
        shown={shown}
        total={row.calls}
        onMore={() => setLimit(shown + SOURCE_PAGE_SIZE)}
        onAll={() => setLimit(row.calls)}
        onCollapse={() => setLimit(SOURCE_PAGE_SIZE)}
      />
    </div>
  )
}
