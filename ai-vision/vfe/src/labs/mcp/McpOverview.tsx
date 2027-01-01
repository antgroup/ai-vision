import { ChevronRight } from "lucide-react"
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
  formatFailureShare,
  rankMcpServiceFailures,
  type McpFailureRanking,
} from "./mcpFailureRanking"
import type {
  McpOverview as McpOverviewData,
  McpScanMeta,
  McpServer,
} from "./types"

export function McpOverview({
  overview,
  servers = [],
  scan,
  slowestServerId,
  slowestP50ServerId,
  onSelectServer,
}: {
  overview: McpOverviewData
  servers?: McpServer[]
  scan?: McpScanMeta
  slowestServerId?: string
  slowestP50ServerId?: string
  onSelectServer?: (serverId: string) => void
}) {
  const { t } = useTranslation()
  const hasCalls = overview.calls > 0
  const coverage = mcpMeasurementCoverage(
    overview.measuredCalls,
    overview.calls,
    t
  )
  const failureRanking = rankMcpServiceFailures(servers, overview, scan)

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
      {failureRanking.showProportions || failureRanking.hasCaveats ? (
        <McpFailureRankingCard
          ranking={failureRanking}
          onSelectServer={onSelectServer}
        />
      ) : null}
    </div>
  )
}

function McpFailureRankingCard({
  ranking,
  onSelectServer,
}: {
  ranking: McpFailureRanking
  onSelectServer?: (serverId: string) => void
}) {
  const { t } = useTranslation()
  const caveats: string[] = []
  if (ranking.scanTruncated) {
    caveats.push(t("labs.mcp.overview.failureRanking.scanTruncated"))
  }
  if (ranking.hasMissingErrorCounts) {
    caveats.push(t("labs.mcp.overview.failureRanking.missingCounts"))
  }
  if (ranking.hasUnknownStatuses) {
    caveats.push(
      ranking.unknownStatusCalls > 0
        ? t("labs.mcp.overview.failureRanking.unknownCalls", {
            count: ranking.unknownStatusCalls,
          })
        : t("labs.mcp.overview.failureRanking.unknownCallsGeneric")
    )
  }

  return (
    <section
      aria-label={t("labs.mcp.overview.failureRanking.title")}
      data-mcp-failure-ranking
      className="rounded-xl border border-border bg-[var(--color-bg-page)] px-4 py-3"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-medium text-[var(--color-text-primary)]">
          {t("labs.mcp.overview.failureRanking.title")}
        </h3>
        {ranking.showProportions ? (
          <span className="font-stats text-xs text-[var(--color-text-description)]">
            {t("labs.mcp.overview.failureRanking.totalFailures", {
              count: ranking.totalKnownFailures,
            })}
          </span>
        ) : null}
      </div>
      {ranking.showProportions ? (
        <ol className="mt-2.5 flex flex-col gap-2">
          {ranking.rows.map((row) => {
            const shareText = formatFailureShare(row.share)
            const ratioText = `${row.errors}/${ranking.totalKnownFailures}`
            const barWidth = `${Math.max(0, Math.min(100, row.share * 100))}%`
            if (row.kind === "server") {
              const content = (
                <>
                  <div className="flex items-center justify-between gap-3">
                    <span className="flex min-w-0 items-center gap-1 font-mono text-xs font-medium text-[var(--color-text-primary)]">
                      <span className="truncate">{row.serverId}</span>
                      {onSelectServer ? (
                        <ChevronRight
                          className="size-3.5 shrink-0 text-[var(--color-text-description)] transition-transform group-hover:translate-x-0.5"
                          aria-hidden="true"
                        />
                      ) : null}
                    </span>
                    <span className="flex shrink-0 items-center gap-2 font-stats text-xs tabular-nums">
                      <span className="text-[var(--color-text-description)]">
                        {ratioText}
                      </span>
                      <span className="min-w-11 text-right font-medium text-[var(--color-error)]">
                        {shareText}
                      </span>
                    </span>
                  </div>
                  <div
                    className="h-2 w-full overflow-hidden rounded-full bg-muted"
                    aria-hidden="true"
                  >
                    <div
                      className="h-full rounded-full bg-[var(--color-error)] transition-[width]"
                      style={{ width: barWidth }}
                    />
                  </div>
                </>
              )
              return (
                <li
                  key={`server:${row.serverId}`}
                  data-mcp-failure-row={`server:${row.serverId}`}
                >
                  {onSelectServer ? (
                    <button
                      type="button"
                      onClick={() => onSelectServer(row.serverId)}
                      className={cn(
                        "group flex w-full cursor-pointer flex-col gap-1 rounded-md px-1.5 py-1 text-left transition-colors",
                        "hover:bg-[var(--color-bg-hover)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-labs)]"
                      )}
                    >
                      {content}
                    </button>
                  ) : (
                    <div className="flex flex-col gap-1 px-1.5 py-1">
                      {content}
                    </div>
                  )}
                </li>
              )
            }
            return (
              <li key="aggregate:other" data-mcp-failure-row="aggregate:other">
                <div className="flex flex-col gap-1 px-1.5 py-1">
                  <div className="flex items-center justify-between gap-3">
                    <span className="text-xs font-medium text-[var(--color-text-secondary)]">
                      {t("labs.mcp.overview.failureRanking.other")}
                    </span>
                    <span className="flex shrink-0 items-center gap-2 font-stats text-xs tabular-nums">
                      <span className="text-[var(--color-text-description)]">
                        {ratioText}
                      </span>
                      <span className="min-w-11 text-right font-medium text-[var(--color-text-secondary)]">
                        {shareText}
                      </span>
                    </span>
                  </div>
                  <div
                    className="h-2 w-full overflow-hidden rounded-full bg-muted"
                    aria-hidden="true"
                  >
                    <div
                      className="h-full rounded-full bg-[var(--color-text-description)]/60 transition-[width]"
                      style={{ width: barWidth }}
                    />
                  </div>
                </div>
              </li>
            )
          })}
        </ol>
      ) : null}
      {caveats.length > 0 ? (
        <div
          role="status"
          className={cn(
            "flex flex-col gap-0.5 text-xs leading-5 text-[var(--color-text-description)]",
            ranking.showProportions ? "mt-2.5" : "mt-1"
          )}
        >
          {caveats.map((note) => (
            <p key={note}>{note}</p>
          ))}
        </div>
      ) : null}
    </section>
  )
}
