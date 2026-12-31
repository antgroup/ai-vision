import { useMemo } from "react"
import { useTranslation } from "react-i18next"

import { LabsStatStrip } from "@/components/labs/shared/LabsStatStrip"
import { formatPercent } from "@/components/labs/shared/labsFormat"
import { cn } from "@/lib/utils"

import {
  errorRateTone,
  formatMcpDuration,
  mcpMeasurementCoverage,
  mcpStatusCoverage,
} from "./mcpDisplay"
import {
  buildMcpFailedCallsRanking,
  formatFailureSharePercent,
} from "./mcpFailedCallsRanking"
import type {
  McpOverview as McpOverviewData,
  McpScanMeta,
  McpServer,
} from "./types"

export function McpOverview({
  overview,
  servers = [],
  scan,
  onSelectServer,
  slowestServerId,
  slowestP50ServerId,
}: {
  overview: McpOverviewData
  servers?: McpServer[]
  scan?: McpScanMeta
  onSelectServer?: (serverId: string) => void
  slowestServerId?: string
  slowestP50ServerId?: string
}) {
  const { t } = useTranslation()
  const hasCalls = overview.calls > 0
  const coverage = mcpMeasurementCoverage(
    overview.measuredCalls,
    overview.calls,
    t
  )
  const ranking = useMemo(
    () => buildMcpFailedCallsRanking(servers, overview, scan),
    [servers, overview, scan]
  )
  const showRankingSection =
    ranking.showProportions ||
    ranking.scanTruncated ||
    ranking.unknownStatusCalls > 0 ||
    ranking.breakdownIncomplete

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <LabsStatStrip
          items={[
            {
              label: t("labs.mcp.overview.calledTools"),
              value: String(overview.calledToolCount),
            },
            {
              label: t("labs.mcp.overview.calls"),
              value: overview.calls.toLocaleString(),
            },
            {
              label: t("labs.mcp.overview.errorRate"),
              value: hasCalls ? formatPercent(overview.errorRate) : "—",
              hint: mcpStatusCoverage(overview, t),
              tone: hasCalls ? errorRateTone(overview.errorRate) : "default",
            },
            {
              label: t("labs.mcp.overview.slowestP95"),
              value: hasCalls ? formatMcpDuration(overview.p95Ms, t) : "—",
              hint: hasCalls
                ? slowestServerId || t("labs.mcp.overview.slowestP95Hint")
                : undefined,
              help: [
                t("labs.mcp.overview.p95Help"),
                t("labs.common.percentile.p95"),
                t("labs.common.percentile.samples"),
                t("labs.mcp.measurement.help"),
              ].join("\n\n"),
            },
            {
              label: t("labs.mcp.overview.slowestP50"),
              value: hasCalls ? formatMcpDuration(overview.p50Ms, t) : "—",
              hint: hasCalls
                ? slowestP50ServerId || t("labs.mcp.overview.slowestP50Hint")
                : undefined,
              help: [
                t("labs.mcp.overview.p50Help"),
                t("labs.common.percentile.p50"),
                t("labs.common.percentile.samples"),
                t("labs.mcp.measurement.help"),
              ].join("\n\n"),
            },
          ]}
        />
        {coverage ? (
          <p className="text-xs leading-5 text-[var(--color-text-description)]">
            {coverage}
          </p>
        ) : null}
      </div>

      {showRankingSection ? (
        <section
          aria-label={t("labs.mcp.overview.failedCallsTitle")}
          data-mcp-failed-calls-ranking
          className="flex flex-col gap-2.5 rounded-xl border border-border bg-[var(--color-bg-page)] px-4 py-3"
        >
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-sm font-medium text-[var(--color-text-primary)]">
              {t("labs.mcp.overview.failedCallsTitle")}
            </h2>
            {ranking.showProportions ? (
              <span className="font-stats text-xs text-[var(--color-text-description)]">
                {t("labs.mcp.overview.failedCallsTotal", {
                  count: ranking.totalFailures,
                })}
              </span>
            ) : null}
          </div>

          {ranking.showProportions ? (
            <ol className="flex flex-col gap-2">
              {ranking.items.map((item) => {
                const isOther = item.kind === "other"
                const label = isOther
                  ? t("labs.mcp.overview.failedCallsOther")
                  : item.serverId!
                const percentText = formatFailureSharePercent(item.share)
                const ratioText = `${item.errors.toLocaleString()}/${ranking.totalFailures.toLocaleString()}`
                const widthPercent = `${Math.max(0, Math.min(100, item.share * 100)).toFixed(2)}%`
                return (
                  <li
                    key={isOther ? "__other__" : item.serverId}
                    data-mcp-failed-rank-item={
                      isOther ? "other" : item.serverId
                    }
                    className="flex flex-col gap-1"
                  >
                    <div className="flex items-baseline justify-between gap-3 text-xs leading-5">
                      {!isOther && onSelectServer ? (
                        <button
                          type="button"
                          onClick={() => onSelectServer(item.serverId!)}
                          className="min-w-0 truncate rounded text-left font-medium text-[var(--color-text-primary)] hover:text-[var(--color-labs)] hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-labs)]"
                        >
                          {label}
                        </button>
                      ) : (
                        <span className="min-w-0 truncate font-medium text-[var(--color-text-secondary)]">
                          {label}
                        </span>
                      )}
                      <span className="shrink-0 font-stats text-[var(--color-text-secondary)] tabular-nums">
                        {ratioText} ({percentText})
                      </span>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-[var(--color-bg-hover)]">
                      <div
                        role="progressbar"
                        aria-label={label}
                        aria-valuenow={Math.round(item.share * 100)}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        style={{ width: widthPercent }}
                        className={cn(
                          "h-full rounded-full transition-[width]",
                          isOther
                            ? "bg-[var(--color-text-description)]"
                            : "bg-[var(--color-error)]"
                        )}
                      />
                    </div>
                  </li>
                )
              })}
            </ol>
          ) : null}

          {ranking.scanTruncated ||
          ranking.unknownStatusCalls > 0 ||
          ranking.breakdownIncomplete ? (
            <div className="flex flex-col gap-0.5 text-xs leading-5 text-[var(--color-text-description)]">
              {ranking.scanTruncated ? (
                <p role="status">
                  {t("labs.mcp.overview.failedCallsIncompleteScan")}
                </p>
              ) : null}
              {ranking.unknownStatusCalls > 0 ? (
                <p role="status">
                  {t("labs.mcp.overview.failedCallsUnknownStatus", {
                    count: ranking.unknownStatusCalls,
                  })}
                </p>
              ) : null}
              {ranking.breakdownIncomplete ? (
                <p role="status">
                  {t("labs.mcp.overview.failedCallsMissingData")}
                </p>
              ) : null}
            </div>
          ) : null}
        </section>
      ) : null}
    </div>
  )
}
