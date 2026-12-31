import { Fragment, useId, useRef, useState } from "react"
import { useQueries } from "@tanstack/react-query"
import { ArrowUpRight, LoaderCircle, TriangleAlert, X } from "lucide-react"
import { useTranslation } from "react-i18next"

import type { DetailTimeRange } from "@/agents/traces/useDetailNavigation"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { TraceRecordControls } from "@/components/traces/shared/TraceRecordControls"
import { fetchNativeTraceDetail } from "@/components/traces-otel/api"
import { formatNanoTimestamp } from "@/components/traces-otel/format"
import { TraceBadge } from "@/components/traces-otel/shared/TraceBadge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { cn } from "@/lib/utils"
import {
  compareTraceDependencies,
  readTraceDependencies,
  type DependencyCall,
  type DependencyRow,
  type TraceDependencies,
} from "./traceDependencies"

/** A trace as it was listed when the user selected it. */
export interface InsightTrace {
  id: string
  name: string
  startedAt?: string
  /** The window its row opens with, and the list window that produced it. */
  timeRange: Required<DetailTimeRange>
  listRange: Required<DetailTimeRange>
}

const letter = (index: number) => String.fromCharCode(65 + index)

function TraceLetter({ index }: { index: number }) {
  return (
    <span className="inline-flex size-5 shrink-0 items-center justify-center rounded border border-[var(--color-border-labs)] bg-[var(--color-bg-labs-tag)] text-xs font-semibold text-[var(--color-labs)]">
      {letter(index)}
    </span>
  )
}

/** Compares MCP dependencies of the traces selected in the native list. */
export function TraceInsightsDialog({
  traces,
  userUuid,
  spaceId,
  agentUuid,
  agentProduct,
  suspended,
  onOpenCall,
  onClose,
}: {
  traces: readonly InsightTrace[]
  userUuid: string
  spaceId: string
  agentUuid: string
  agentProduct: string
  /** Hidden while a source call is open. Results and choices are kept. */
  suspended: boolean
  onOpenCall: (trace: InsightTrace, spanId: string) => void
  onClose: () => void
}) {
  const { t, i18n } = useTranslation()
  const readId = useId()
  const [baselineId, setBaselineId] = useState(traces[traces.length - 1].id)
  // Lives here because the content unmounts while a source call is open.
  const [expanded, setExpanded] = useState<{
    key: string
    traceId: string
    /** How many calls are listed per trace. */
    limits: Record<string, number>
  } | null>(null)
  const openedCall = useRef<string | null>(null)
  // The dialog reopens after a source call, when its opener is out of focus.
  const [opener] = useState(() => document.activeElement)
  // Reopening content that is still fading out would skip onOpenAutoFocus and
  // could put its new overlay on top, so every opening mounts its own content.
  const [opening, setOpening] = useState({ suspended, count: 0 })
  if (opening.suspended !== suspended)
    setOpening({ suspended, count: opening.count + (suspended ? 0 : 1) })
  const queries = useQueries({
    queries: traces.map((trace) => ({
      queryKey: [
        "traceInsights",
        userUuid,
        spaceId,
        agentUuid,
        agentProduct,
        trace.id,
        trace.timeRange,
        readId,
      ],
      queryFn: async ({ signal }: { signal: AbortSignal }) => {
        const response = await fetchNativeTraceDetail(spaceId, trace.id, {
          agentProduct,
          agentUuid,
          ...trace.timeRange,
          sourceSystem: "signoz",
          mediaView: true,
          signal,
        })
        if (response.code !== 0) throw new Error(response.message)
        return readTraceDependencies(trace.id, response.data)
      },
      // One comparison uses one read per trace. Only Retry reads again.
      networkMode: "offlineFirst" as const,
      staleTime: Infinity,
      gcTime: 0,
      refetchOnReconnect: false,
      refetchOnWindowFocus: false,
      retry: false,
    })),
  })

  const loaded = new Map<string, TraceDependencies>()
  queries.forEach(({ data }, index) => {
    if (data) loaded.set(traces[index].id, data)
  })
  const { comparing, rows } = compareTraceDependencies(loaded, baselineId)
  const baselineIndex = traces.findIndex((trace) => trace.id === baselineId)
  const pending = queries.some((query) => query.isPending)
  const unidentified = traces.flatMap((trace, index) =>
    loaded.get(trace.id)?.unidentified ? [letter(index)] : []
  )
  const notice = queries[baselineIndex].isError
    ? t("architectureInsights.baselineMissing", {
        trace: letter(baselineIndex),
      })
    : !pending && loaded.size === 1
      ? t("architectureInsights.noPeers")
      : null

  const callId = (traceId: string, spanId: string) =>
    `${readId}-${traceId}-${spanId}`

  return (
    <Dialog
      open={!suspended}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
    >
      <DialogContent
        key={opening.count}
        size="workspace"
        showCloseButton={false}
        onOpenAutoFocus={(event) => {
          // Coming back from a source call continues from its link.
          const link =
            openedCall.current && document.getElementById(openedCall.current)
          if (!link) return
          event.preventDefault()
          link.focus()
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault()
          if (!suspended && opener instanceof HTMLElement)
            opener.focus({ preventScroll: true })
        }}
      >
        <div className="flex items-start justify-between gap-3">
          <DialogHeader className="min-w-0">
            <DialogTitle>{t("architectureInsights.title")}</DialogTitle>
            <DialogDescription>
              {t("architectureInsights.description")}
            </DialogDescription>
          </DialogHeader>
          <Button
            variant="ghost"
            size="icon"
            className="size-8 shrink-0"
            aria-label={t("common.close")}
            onClick={onClose}
          >
            <X aria-hidden="true" className="size-4" />
          </Button>
        </div>

        <div
          role="radiogroup"
          aria-labelledby={`${readId}-baseline-label`}
          className="min-w-0 space-y-2"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span
              id={`${readId}-baseline-label`}
              className="text-sm font-medium"
            >
              {t("architectureInsights.chooseBaseline")}
            </span>
            <span
              role="status"
              className="inline-flex items-center gap-1.5 text-xs text-muted-foreground"
            >
              {pending && (
                <LoaderCircle
                  aria-hidden="true"
                  className="size-3.5 animate-spin motion-reduce:animate-none"
                />
              )}
              {t("architectureInsights.coverage", {
                loaded: loaded.size,
                total: traces.length,
              })}
            </span>
          </div>
          <div className="grid gap-2 sm:grid-cols-[repeat(auto-fit,minmax(11rem,1fr))]">
            {traces.map((trace, index) => {
              const query = queries[index]
              const checked = trace.id === baselineId
              return (
                <div
                  key={trace.id}
                  className={cn(
                    "flex min-w-0 flex-col gap-1 rounded-lg border p-3 text-xs",
                    checked &&
                      "border-[var(--color-labs)] bg-[var(--color-bg-labs)]"
                  )}
                >
                  <label
                    className={cn(
                      "flex min-w-0 items-center gap-2",
                      query.isSuccess ? "cursor-pointer" : "cursor-not-allowed"
                    )}
                  >
                    <input
                      type="radio"
                      name={`${readId}-baseline`}
                      checked={checked}
                      disabled={!query.isSuccess}
                      onChange={() => setBaselineId(trace.id)}
                      className="shrink-0 accent-[var(--color-labs)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-labs)]"
                    />
                    <TraceLetter index={index} />
                    <span
                      className="min-w-0 truncate text-sm font-medium"
                      title={trace.name}
                    >
                      {trace.name}
                    </span>
                  </label>
                  <span className="text-muted-foreground">
                    {formatNanoTimestamp(
                      trace.startedAt,
                      i18n.resolvedLanguage
                    )}
                  </span>
                  <span
                    className="truncate font-mono text-muted-foreground"
                    title={trace.id}
                  >
                    {trace.id}
                  </span>
                  <span className="flex min-h-6 flex-wrap items-center gap-x-2">
                    {query.isPending ? (
                      t("common.loading")
                    ) : query.isError ? (
                      <>
                        <span className="text-destructive">
                          {t("architectureInsights.loadFailed")}
                        </span>
                        <Button
                          size="sm"
                          variant="link"
                          className="h-6 px-0 text-xs"
                          aria-label={t("architectureInsights.retry", {
                            trace: letter(index),
                          })}
                          onClick={() => void query.refetch()}
                        >
                          {t("common.retry")}
                        </Button>
                      </>
                    ) : (
                      t("architectureInsights.callCount", {
                        count: query.data.calls.length,
                      })
                    )}
                    {checked && (
                      <TraceBadge>
                        {t("architectureInsights.baseline")}
                      </TraceBadge>
                    )}
                  </span>
                </div>
              )
            })}
          </div>
        </div>

        {notice && (
          <p
            role="alert"
            className="flex items-start gap-2 rounded-lg border bg-muted/50 p-3 text-sm"
          >
            <TriangleAlert
              aria-hidden="true"
              className="mt-0.5 size-4 shrink-0"
            />
            {notice}
          </p>
        )}
        {unidentified.length > 0 && (
          <p className="text-xs text-muted-foreground">
            {t("architectureInsights.unidentified", {
              traces: unidentified.join(", "),
            })}
          </p>
        )}

        {rows.length > 0 ? (
          <div
            className="overflow-x-auto rounded-lg border"
            tabIndex={0}
            role="region"
            aria-label={t("architectureInsights.dependencies")}
          >
            <table className="w-full text-left text-xs tabular-nums">
              <thead className="bg-muted/50 whitespace-nowrap text-muted-foreground">
                <tr>
                  <th scope="col" className="px-3 py-2 font-medium">
                    {t("architectureInsights.dependency")}
                  </th>
                  <th scope="col" className="px-3 py-2 font-medium">
                    {t("architectureInsights.totalCalls")}
                  </th>
                  <th scope="col" className="px-3 py-2 font-medium">
                    {t("architectureInsights.usedBy")}
                  </th>
                  {traces.map((trace, index) => (
                    <th
                      key={trace.id}
                      scope="col"
                      className="px-3 py-2 font-medium"
                    >
                      <span className="flex items-center gap-1.5">
                        <TraceLetter index={index} />
                        {trace.id === baselineId &&
                          t("architectureInsights.baseline")}
                      </span>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((row, rowIndex) => {
                  const detailId = `${readId}-row-${rowIndex}`
                  const open =
                    expanded?.key === row.key &&
                    // A new baseline can leave nothing to show for this cell.
                    (row.calls.has(expanded.traceId) ||
                      row.changes.has(expanded.traceId))
                      ? expanded
                      : null
                  return (
                    <Fragment key={row.key}>
                      <tr className="border-t align-top">
                        <th
                          scope="row"
                          className="sticky left-0 min-w-32 bg-popover px-3 py-2 font-mono font-normal [overflow-wrap:anywhere]"
                        >
                          <span className="block text-muted-foreground">
                            {row.service}
                          </span>
                          <span className="font-medium">{row.tool}</span>
                        </th>
                        <td className="px-3 py-2 text-sm font-semibold">
                          {row.total}
                        </td>
                        <td className="px-3 py-2 text-sm whitespace-nowrap">
                          {t("architectureInsights.traceCount", {
                            used: row.traceCount,
                            loaded: loaded.size,
                          })}
                        </td>
                        {traces.map((trace, index) => (
                          <td
                            key={trace.id}
                            className={cn(
                              "min-w-28 px-3 py-2",
                              trace.id === baselineId && "bg-muted/40"
                            )}
                          >
                            <DependencyCell
                              row={row}
                              traceId={trace.id}
                              trace={letter(index)}
                              loaded={loaded.has(trace.id)}
                              expanded={open?.traceId === trace.id}
                              controls={detailId}
                              onToggle={() =>
                                setExpanded(
                                  open?.traceId === trace.id
                                    ? null
                                    : {
                                        key: row.key,
                                        traceId: trace.id,
                                        limits: {},
                                      }
                                )
                              }
                            />
                          </td>
                        ))}
                      </tr>
                      {open && (
                        <tr className="border-t bg-muted/20">
                          <td
                            id={detailId}
                            colSpan={traces.length + 3}
                            className="p-3"
                          >
                            <div className="sticky left-3 flex w-fit max-w-[calc(100vw-6rem)] flex-col gap-3 sm:max-w-full">
                              {traces.map((trace, index) =>
                                trace.id === open.traceId ||
                                // The baseline shows what a change is against.
                                (index === baselineIndex &&
                                  row.changes.has(open.traceId)) ? (
                                  <SourceCalls
                                    key={trace.id}
                                    index={index}
                                    baseline={index === baselineIndex}
                                    calls={row.calls.get(trace.id) ?? []}
                                    limit={open.limits[trace.id] ?? 5}
                                    onLimit={(limit) =>
                                      setExpanded({
                                        ...open,
                                        limits: {
                                          ...open.limits,
                                          [trace.id]: limit,
                                        },
                                      })
                                    }
                                    callId={(spanId) =>
                                      callId(trace.id, spanId)
                                    }
                                    onOpen={(spanId) => {
                                      openedCall.current = callId(
                                        trace.id,
                                        spanId
                                      )
                                      onOpenCall(trace, spanId)
                                    }}
                                  />
                                ) : null
                              )}
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>
        ) : (
          !pending &&
          loaded.size > 0 && (
            <p className="rounded-lg border p-6 text-center text-sm text-muted-foreground">
              {t("architectureInsights.empty")}
            </p>
          )
        )}
        {rows.length > 0 && (
          <p className="text-xs text-muted-foreground">
            {comparing && !pending && !rows.some((row) => row.changes.size)
              ? t("architectureInsights.noDifferences")
              : t("architectureInsights.hint")}
          </p>
        )}
      </DialogContent>
    </Dialog>
  )
}

function DependencyCell({
  row,
  traceId,
  trace,
  loaded,
  expanded,
  controls,
  onToggle,
}: {
  row: DependencyRow
  traceId: string
  trace: string
  loaded: boolean
  expanded: boolean
  controls: string
  onToggle: () => void
}) {
  const { t } = useTranslation()
  if (!loaded)
    return (
      <span className="text-muted-foreground">
        <span aria-hidden="true">—</span>
        <span className="sr-only">{t("architectureInsights.notLoaded")}</span>
      </span>
    )
  const count = row.calls.get(traceId)?.length ?? 0
  const change = row.changes.get(traceId)
  const label =
    change &&
    t(`architectureInsights.change.${change.kind}`, { count: change.calls })
  // A missing dependency still opens the baseline calls it refers to.
  if (!count && !change) return <span className="px-2 text-sm">0</span>
  return (
    <span className="flex flex-col items-start gap-1">
      <Button
        size="sm"
        variant={expanded ? "secondary" : "outline"}
        className="h-7 min-w-8 px-2"
        aria-expanded={expanded}
        aria-controls={expanded ? controls : undefined}
        aria-label={t("architectureInsights.showCalls", {
          trace,
          service: row.service,
          tool: row.tool,
          count,
        })}
        onClick={onToggle}
      >
        {count}
      </Button>
      {label && (
        <TraceBadge
          className={cn(
            change.kind !== "moreCalls" &&
              change.kind !== "fewerCalls" &&
              "bg-[var(--color-bg-labs-tag)] font-medium text-[var(--color-labs)]"
          )}
        >
          {label}
        </TraceBadge>
      )}
    </span>
  )
}

function SourceCalls({
  index,
  baseline,
  calls,
  limit,
  onLimit,
  callId,
  onOpen,
}: {
  index: number
  baseline: boolean
  calls: DependencyCall[]
  limit: number
  onLimit: (limit: number) => void
  callId: (spanId: string) => string
  onOpen: (spanId: string) => void
}) {
  const { t, i18n } = useTranslation()
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <span className="flex items-center gap-1.5 text-xs">
        <TraceLetter index={index} />
        {baseline && t("architectureInsights.baseline")}
        {!calls.length && (
          <span className="text-muted-foreground">
            {t("architectureInsights.noCalls")}
          </span>
        )}
      </span>
      <div className="flex flex-wrap gap-2">
        {calls.slice(0, limit).map((call, position) => (
          <Button
            key={call.spanId}
            id={callId(call.spanId)}
            size="sm"
            variant="outline"
            className="h-auto min-h-8 max-w-full flex-wrap justify-start gap-x-2 gap-y-0 py-1 text-left text-xs whitespace-normal"
            onClick={() => onOpen(call.spanId)}
          >
            <span>
              {t("architectureInsights.call", { number: position + 1 })}
            </span>
            <span className="text-muted-foreground">
              {formatNanoTimestamp(call.startedAt, i18n.resolvedLanguage)}
            </span>
            <span className="font-mono [overflow-wrap:anywhere] text-muted-foreground">
              {call.spanId}
            </span>
            <ArrowUpRight aria-hidden="true" className="size-3.5" />
          </Button>
        ))}
      </div>
      <TraceRecordControls
        shown={Math.min(limit, calls.length)}
        total={calls.length}
        onMore={() => onLimit(limit + 5)}
        onAll={() => onLimit(calls.length)}
        onCollapse={() => onLimit(5)}
      />
    </div>
  )
}
