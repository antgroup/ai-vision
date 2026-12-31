import { useMemo } from "react"
import { useQueries } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import {
  AlertTriangle,
  ExternalLink,
  Loader2,
  Network,
  PauseCircle,
  Plug,
  X,
} from "lucide-react"

import { DialogContent } from "@/components/dialogs/DialogContent"
import { TONE_TAG_CLASS } from "@/components/labs/shared/labsFormat"
import {
  fetchNativeTraceDetail,
  type NativeTraceSourceSystem,
} from "@/components/traces-otel/api"
import type { NativeTraceDetailResponse } from "@/components/traces-otel/types"
import { Button } from "@/components/ui/button"
import { Dialog, DialogTitle } from "@/components/ui/dialog"
import { cn } from "@/lib/utils"
import {
  buildArchitectureInsightsModel,
  type ArchitectureInsightsCallRef,
  type ArchitectureInsightsChange,
  type ArchitectureInsightsChangeKind,
  type ArchitectureInsightsModel,
  type ArchitectureInsightsTraceInput,
} from "./architectureInsightsData"

export interface TraceArchitectureInsightsDialogProps {
  spaceId: string
  agentUuid?: string | null
  agentProduct?: string
  sourceSystem?: NativeTraceSourceSystem
  fromTimestamp?: string
  toTimestamp?: string
  traceIds: readonly string[]
  baselineTraceId: string | null
  onBaselineChange: (traceId: string) => void
  onOpenSourceSpan: (traceId: string, spanId: string) => void
  onClose: () => void
  /** Optional deterministic loader for tests; defaults to `fetchNativeTraceDetail`. */
  loadTraceDetail?: (
    traceId: string,
    signal?: AbortSignal
  ) => Promise<NativeTraceDetailResponse>
}

function shortTraceId(traceId: string): string {
  return traceId.length > 14
    ? `${traceId.slice(0, 6)}…${traceId.slice(-6)}`
    : traceId
}

function shortSpanId(spanId: string): string {
  return spanId.length > 12
    ? `${spanId.slice(0, 5)}…${spanId.slice(-5)}`
    : spanId
}

function displayDependencyLabel(
  service: string,
  tool: string,
  path: string,
  hasPathCollision: boolean
): string {
  return hasPathCollision ? `${service} / ${tool}` : path
}

function changeTone(
  kind: ArchitectureInsightsChangeKind
): keyof typeof TONE_TAG_CLASS {
  switch (kind) {
    case "added_service":
    case "added_tool":
      return "warning"
    case "missing_dependency":
      return "error"
    case "repeated_call":
    case "fewer_calls":
      return "default"
    case "matched":
      return "success"
    default:
      return "default"
  }
}

function SpanLinkChips({
  spans,
  onOpenSourceSpan,
}: {
  spans: readonly ArchitectureInsightsCallRef[]
  onOpenSourceSpan: (traceId: string, spanId: string) => void
}) {
  const { t } = useTranslation()
  if (spans.length === 0) return null
  return (
    <div className="flex flex-wrap items-center gap-1">
      {spans.map((span, idx) => (
        <button
          key={`${span.traceId}:${span.spanId}:${idx}`}
          type="button"
          onClick={() => onOpenSourceSpan(span.traceId, span.spanId)}
          title={t("architectureInsights.openSourceSpanTitle", {
            traceId: span.traceId,
            spanId: span.spanId,
          })}
          className="inline-flex items-center gap-1 rounded border border-border bg-background px-1.5 py-0.5 font-mono text-[11px] leading-4 text-foreground transition-colors hover:border-[var(--color-border-labs)] hover:bg-[var(--color-bg-labs)] hover:text-[var(--color-labs)] focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          <span>{shortSpanId(span.spanId)}</span>
          <ExternalLink className="size-2.5 shrink-0" aria-hidden="true" />
        </button>
      ))}
    </div>
  )
}

function ChangeKindBadge({
  kind,
  delta,
}: {
  kind: ArchitectureInsightsChangeKind
  delta: number
}) {
  const { t } = useTranslation()
  const label = (() => {
    switch (kind) {
      case "baseline":
        return t("architectureInsights.badgeBaseline")
      case "matched":
        return t("architectureInsights.badgeMatched")
      case "absent":
        return t("architectureInsights.badgeNotCalled")
      case "added_service":
        return t("architectureInsights.badgeAddedService")
      case "added_tool":
        return t("architectureInsights.badgeAddedTool")
      case "repeated_call":
        return t("architectureInsights.badgeRepeatedCall", {
          delta: Math.abs(delta),
        })
      case "missing_dependency":
        return t("architectureInsights.badgeMissing")
      case "fewer_calls":
        return t("architectureInsights.badgeFewerCalls", {
          delta: Math.abs(delta),
        })
    }
  })()

  return (
    <span
      className={cn(
        "inline-flex h-5 items-center rounded-[6px] px-2 text-xs leading-5 font-normal whitespace-nowrap",
        kind === "baseline"
          ? "border border-[var(--color-border-labs)] bg-[var(--color-bg-labs-tag)] text-[var(--color-labs)]"
          : TONE_TAG_CLASS[changeTone(kind)]
      )}
    >
      {label}
    </span>
  )
}

function ChangeSummaryLine({ change }: { change: ArchitectureInsightsChange }) {
  const { t } = useTranslation()
  const label = displayDependencyLabel(
    change.service,
    change.tool,
    change.path,
    change.hasPathCollision
  )
  switch (change.kind) {
    case "added_service":
      return (
        <>
          {t("architectureInsights.changeDescAddedService", {
            service: change.service,
            path: label,
            count: change.traceCount,
          })}
        </>
      )
    case "added_tool":
      return (
        <>
          {t("architectureInsights.changeDescAddedTool", {
            service: change.service,
            path: label,
            count: change.traceCount,
          })}
        </>
      )
    case "repeated_call":
      return (
        <>
          {t("architectureInsights.changeDescRepeatedCall", {
            path: label,
            count: change.traceCount,
            baselineCount: change.baselineCount,
            extra: change.delta,
          })}
        </>
      )
    case "missing_dependency":
      return (
        <>
          {t("architectureInsights.changeDescMissing", {
            path: label,
            baselineCount: change.baselineCount,
          })}
        </>
      )
    case "fewer_calls":
      return (
        <>
          {t("architectureInsights.changeDescFewerCalls", {
            path: label,
            count: change.traceCount,
            baselineCount: change.baselineCount,
          })}
        </>
      )
  }
}

export function TraceArchitectureInsightsView({
  model,
  onBaselineChange,
  onOpenSourceSpan,
}: {
  model: ArchitectureInsightsModel
  onBaselineChange: (traceId: string) => void
  onOpenSourceSpan: (traceId: string, spanId: string) => void
}) {
  const { t } = useTranslation()
  const isPartialCoverage =
    model.coverage.loaded < model.coverage.total &&
    model.loadingTraceIds.length === 0

  return (
    <div className="flex min-w-0 flex-col gap-4">
      {/* Scope & coverage strip */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-muted/30 px-3 py-2.5 text-xs">
        <span className="text-muted-foreground">
          {t("architectureInsights.subtitle")}
        </span>
        <span
          data-testid="insights-coverage"
          className={cn(
            "inline-flex h-5 items-center rounded-[6px] px-2 text-xs font-medium whitespace-nowrap",
            isPartialCoverage ? TONE_TAG_CLASS.warning : TONE_TAG_CLASS.default
          )}
        >
          {t("architectureInsights.coverage", {
            loaded: model.coverage.loaded,
            total: model.coverage.total,
          })}
        </span>
      </div>

      {/* Baseline selector */}
      <section
        aria-label={t("architectureInsights.baselineSectionLabel")}
        className="flex flex-col gap-2"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-xs font-medium text-muted-foreground">
            {t("architectureInsights.baselineLabel")}
          </h3>
          <span className="text-xs text-muted-foreground">
            {t("architectureInsights.baselineHint")}
          </span>
        </div>
        <div className="flex flex-wrap gap-2">
          {model.traces.map((trace) => {
            const canSelect = trace.status === "loaded"
            return (
              <button
                key={trace.traceId}
                type="button"
                disabled={!canSelect}
                aria-pressed={trace.isBaseline}
                data-testid={`insights-baseline-option-${trace.traceId}`}
                onClick={() => {
                  if (canSelect) onBaselineChange(trace.traceId)
                }}
                title={trace.traceId}
                className={cn(
                  "inline-flex items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-60",
                  trace.isBaseline
                    ? "border-[var(--color-border-labs)] bg-[var(--color-bg-labs)] text-[var(--color-labs)]"
                    : "border-border bg-card text-foreground hover:bg-muted/50"
                )}
              >
                <span className="font-mono">{shortTraceId(trace.traceId)}</span>
                {trace.isBaseline ? (
                  <span className="rounded bg-[var(--color-bg-labs-tag)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--color-labs)]">
                    {t("architectureInsights.badgeBaseline")}
                  </span>
                ) : null}
                {trace.status === "loading" ? (
                  <Loader2
                    className="size-3 animate-spin text-muted-foreground"
                    aria-hidden="true"
                  />
                ) : trace.status === "error" ? (
                  <span className="text-[11px] text-destructive">
                    {t("architectureInsights.traceFailedShort")}
                  </span>
                ) : (
                  <span className="text-[11px] text-muted-foreground">
                    {t("architectureInsights.traceCallCount", {
                      count: trace.totalMcpCalls,
                    })}
                  </span>
                )}
              </button>
            )
          })}
        </div>
      </section>

      {/* Partial-load warning when baseline is still available */}
      {isPartialCoverage && model.comparisonState === "ready" ? (
        <div
          role="status"
          className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2.5 text-xs text-foreground"
        >
          <AlertTriangle
            className="mt-0.5 size-4 shrink-0 text-amber-600 dark:text-amber-400"
            aria-hidden="true"
          />
          <div className="min-w-0">
            <p className="font-medium">
              {t("architectureInsights.partialCoverageTitle", {
                loaded: model.coverage.loaded,
                total: model.coverage.total,
              })}
            </p>
            <p className="mt-0.5 text-muted-foreground">
              {t("architectureInsights.partialCoverageDescription", {
                failedIds: model.failedTraceIds.join(", "),
              })}
            </p>
          </div>
        </div>
      ) : null}

      {/* Loading state */}
      {model.comparisonState === "loading" ? (
        <div className="flex items-center justify-center gap-2 rounded-lg border border-border py-10 text-sm text-muted-foreground">
          <Loader2 className="size-4 animate-spin" aria-hidden="true" />
          <span>{t("architectureInsights.loadingTraces")}</span>
        </div>
      ) : null}

      {/* Paused: missing or failed baseline */}
      {model.comparisonState === "paused_missing_baseline" ? (
        <div
          role="alert"
          data-testid="insights-missing-baseline-alert"
          className="flex flex-col gap-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-4"
        >
          <div className="flex items-start gap-2.5">
            <PauseCircle
              className="mt-0.5 size-4 shrink-0 text-amber-600 dark:text-amber-400"
              aria-hidden="true"
            />
            <div className="min-w-0">
              <h3 className="text-sm font-medium text-foreground">
                {t("architectureInsights.baselinePausedTitle")}
              </h3>
              <p className="mt-1 text-xs text-muted-foreground">
                {model.baselineIssue === "failed_to_load" &&
                model.baselineTraceId
                  ? t("architectureInsights.baselineFailedDescription", {
                      traceId: model.baselineTraceId,
                    })
                  : t("architectureInsights.baselineMissingDescription")}
              </p>
            </div>
          </div>

          {model.availableBaselineIds.length > 0 ? (
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-medium text-foreground">
                {t("architectureInsights.selectNewBaselinePrompt")}
              </span>
              {model.availableBaselineIds.map((traceId) => (
                <Button
                  key={traceId}
                  size="sm"
                  variant="outline"
                  data-testid={`insights-pick-baseline-${traceId}`}
                  onClick={() => onBaselineChange(traceId)}
                >
                  {t("architectureInsights.useAsBaseline", {
                    traceId: shortTraceId(traceId),
                  })}
                </Button>
              ))}
            </div>
          ) : (
            <p className="text-xs text-muted-foreground">
              {t("architectureInsights.noLoadedTracesForBaseline")}
            </p>
          )}
        </div>
      ) : null}

      {/* Insufficient peers: only baseline loaded, all peer traces failed */}
      {model.comparisonState === "insufficient_peers" ? (
        <div
          role="alert"
          data-testid="insights-insufficient-peers-alert"
          className="flex items-start gap-2.5 rounded-lg border border-amber-500/40 bg-amber-500/10 p-4"
        >
          <AlertTriangle
            className="mt-0.5 size-4 shrink-0 text-amber-600 dark:text-amber-400"
            aria-hidden="true"
          />
          <div className="min-w-0">
            <h3 className="text-sm font-medium text-foreground">
              {t("architectureInsights.insufficientPeersTitle", {
                loaded: model.coverage.loaded,
                total: model.coverage.total,
              })}
            </h3>
            <p className="mt-1 text-xs text-muted-foreground">
              {t("architectureInsights.insufficientPeersDescription", {
                failedIds: model.failedTraceIds.join(", "),
              })}
            </p>
          </div>
        </div>
      ) : null}

      {/* Ready comparison view */}
      {model.comparisonState === "ready" ? (
        <>
          {/* Observed differences vs baseline */}
          <section
            aria-label={t("architectureInsights.changesTitle")}
            className="flex flex-col gap-2 rounded-lg border border-[var(--color-border-labs)] bg-[var(--color-bg-labs)] p-3"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="inline-flex items-center gap-1.5 text-sm font-medium text-foreground">
                <Plug
                  className="size-4 text-[var(--color-labs)]"
                  aria-hidden="true"
                />
                {t("architectureInsights.changesTitle")}
              </h3>
              <span className="text-xs text-muted-foreground">
                {t("architectureInsights.changesCount", {
                  count: model.changes.length,
                })}
              </span>
            </div>

            {model.changes.length === 0 ? (
              <p className="text-xs text-muted-foreground">
                {model.paths.length === 0
                  ? t("architectureInsights.noMcpCalls")
                  : t("architectureInsights.noDifferences")}
              </p>
            ) : (
              <ul
                data-testid="insights-changes-list"
                className="flex flex-col gap-2"
              >
                {model.changes.map((change) => (
                  <li
                    key={change.id}
                    data-testid={`insights-change-${change.kind}-${change.traceId}-${change.key}`}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-card px-3 py-2 text-xs"
                  >
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <ChangeKindBadge
                        kind={change.kind}
                        delta={change.delta}
                      />
                      <span
                        className="font-mono text-muted-foreground"
                        title={change.traceId}
                      >
                        {shortTraceId(change.traceId)}
                      </span>
                      <span className="font-mono font-medium text-foreground">
                        {displayDependencyLabel(
                          change.service,
                          change.tool,
                          change.path,
                          change.hasPathCollision
                        )}
                      </span>
                      <span className="text-muted-foreground">
                        <ChangeSummaryLine change={change} />
                      </span>
                    </div>
                    <SpanLinkChips
                      spans={change.sourceSpans}
                      onOpenSourceSpan={onOpenSourceSpan}
                    />
                  </li>
                ))}
              </ul>
            )}
          </section>

          {/* Service & tool paths table */}
          <section
            aria-label={t("architectureInsights.pathsTitle")}
            className="flex flex-col gap-2"
          >
            <h3 className="text-sm font-medium text-foreground">
              {t("architectureInsights.pathsTitle")}
            </h3>
            {model.paths.length === 0 ? (
              <div className="rounded-lg border border-border px-4 py-6 text-center text-xs text-muted-foreground">
                {t("architectureInsights.noMcpCalls")}
              </div>
            ) : (
              <div className="overflow-x-auto rounded-lg border border-border">
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-border bg-muted/40 text-muted-foreground">
                      <th className="px-3 py-2 font-medium">
                        {t("architectureInsights.colPath")}
                      </th>
                      <th className="px-3 py-2 font-medium whitespace-nowrap">
                        {t("architectureInsights.colTotalCalls")}
                      </th>
                      <th className="px-3 py-2 font-medium whitespace-nowrap">
                        {t("architectureInsights.colBaselineCalls")}
                      </th>
                      {model.traces
                        .filter((trace) => trace.status === "loaded")
                        .map((trace) => (
                          <th
                            key={trace.traceId}
                            className="px-3 py-2 font-medium whitespace-nowrap"
                            title={trace.traceId}
                          >
                            <span className="font-mono">
                              {shortTraceId(trace.traceId)}
                            </span>
                            {trace.isBaseline ? (
                              <span className="ml-1.5 rounded bg-[var(--color-bg-labs-tag)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--color-labs)]">
                                {t("architectureInsights.badgeBaseline")}
                              </span>
                            ) : null}
                          </th>
                        ))}
                    </tr>
                  </thead>
                  <tbody>
                    {model.paths.map((row) => (
                      <tr
                        key={row.key}
                        data-testid={`insights-path-row-${row.key}`}
                        className="border-b border-border last:border-b-0"
                      >
                        <td className="px-3 py-2.5 align-top">
                          <div className="flex flex-col gap-0.5">
                            <span className="font-mono font-medium text-foreground">
                              {displayDependencyLabel(
                                row.service,
                                row.tool,
                                row.path,
                                row.hasPathCollision
                              )}
                            </span>
                            <span className="text-[11px] text-muted-foreground">
                              {row.hasPathCollision
                                ? t("architectureInsights.serviceToolLabel", {
                                    service: row.service,
                                    tool: row.tool,
                                  })
                                : t("architectureInsights.serviceLabel", {
                                    service: row.service,
                                  })}
                            </span>
                          </div>
                        </td>
                        <td
                          data-testid={`insights-total-${row.key}`}
                          className="px-3 py-2.5 align-top font-mono font-medium text-foreground"
                        >
                          {row.totalCalls}
                        </td>
                        <td className="px-3 py-2.5 align-top font-mono text-muted-foreground">
                          {row.baselineCalls}
                        </td>
                        {row.perTrace.map((cell) => (
                          <td
                            key={cell.traceId}
                            className="px-3 py-2.5 align-top"
                          >
                            <div className="flex flex-col gap-1">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="font-mono font-medium text-foreground">
                                  {cell.count}
                                </span>
                                {cell.changeKind !== "absent" ? (
                                  <ChangeKindBadge
                                    kind={cell.changeKind}
                                    delta={cell.delta}
                                  />
                                ) : null}
                              </div>
                              <SpanLinkChips
                                spans={cell.spans}
                                onOpenSourceSpan={onOpenSourceSpan}
                              />
                            </div>
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      ) : null}
    </div>
  )
}

export function TraceArchitectureInsightsDialog({
  spaceId,
  agentUuid,
  agentProduct,
  sourceSystem = "signoz",
  fromTimestamp,
  toTimestamp,
  traceIds,
  baselineTraceId,
  onBaselineChange,
  onOpenSourceSpan,
  onClose,
  loadTraceDetail,
}: TraceArchitectureInsightsDialogProps) {
  const { t } = useTranslation()

  const detailQueries = useQueries({
    queries: traceIds.map((traceId) => ({
      queryKey: [
        "architecture-insights-trace-detail",
        spaceId,
        sourceSystem,
        traceId,
        fromTimestamp ?? "",
        toTimestamp ?? "",
        agentProduct ?? "",
        agentUuid ?? "",
      ],
      queryFn: async ({ signal }: { signal: AbortSignal }) => {
        if (loadTraceDetail) {
          return loadTraceDetail(traceId, signal)
        }
        const resp = await fetchNativeTraceDetail(spaceId, traceId, {
          agentProduct,
          agentUuid,
          from: fromTimestamp || undefined,
          to: toTimestamp || undefined,
          sourceSystem,
          signal,
        })
        if (resp.code !== 0) {
          throw new Error(resp.message || "trace detail unavailable")
        }
        return resp.data
      },
      enabled: Boolean(spaceId && traceId),
      staleTime: 30_000,
      refetchOnWindowFocus: false,
      retry: false,
    })),
  })

  const traceInputs = useMemo<ArchitectureInsightsTraceInput[]>(
    () =>
      traceIds.map((traceId, index) => {
        const query = detailQueries[index]
        if (!query || query.isPending) {
          return { traceId, status: "loading" }
        }
        if (query.isError || !query.data) {
          return {
            traceId,
            status: "error",
            errorMessage:
              query.error instanceof Error ? query.error.message : null,
          }
        }
        return {
          traceId,
          status: "loaded",
          detail: query.data,
        }
      }),
    [traceIds, detailQueries]
  )

  const model = useMemo(
    () =>
      buildArchitectureInsightsModel({
        selectedTraceIds: traceIds,
        traces: traceInputs,
        baselineTraceId,
      }),
    [traceIds, traceInputs, baselineTraceId]
  )

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
    >
      <DialogContent
        size="workspace"
        showCloseButton={false}
        aria-describedby={undefined}
        className="gap-4 overflow-y-auto rounded-xl p-4 sm:p-5"
      >
        <div className="flex items-center justify-between gap-3">
          <DialogTitle className="inline-flex items-center gap-2 text-base leading-6">
            <Network
              className="size-4 text-[var(--color-labs)]"
              aria-hidden="true"
            />
            {t("architectureInsights.title")}
          </DialogTitle>
          <Button
            variant="ghost"
            size="icon"
            className="size-8"
            aria-label={t("common.close")}
            onClick={onClose}
          >
            <X className="size-4" />
          </Button>
        </div>

        <TraceArchitectureInsightsView
          model={model}
          onBaselineChange={onBaselineChange}
          onOpenSourceSpan={onOpenSourceSpan}
        />
      </DialogContent>
    </Dialog>
  )
}
