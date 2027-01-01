import { useTranslation } from "react-i18next"

import { LabsStatStrip } from "@/components/labs/shared/LabsStatStrip"
import { formatPercent } from "@/components/labs/shared/labsFormat"

import {
  errorRateTone,
  formatMcpDuration,
  mcpFailureRanking,
  mcpMeasurementCoverage,
  mcpStatusCoverage,
} from "./mcpDisplay"
import type {
  McpOverview as McpOverviewData,
  McpScanMeta,
  McpServer,
} from "./types"

function formatFailureShare(share: number): string {
  const pct = share * 100
  return Number.isInteger(pct) ? `${pct}%` : `${pct.toFixed(1)}%`
}

export function McpOverview({
  overview,
  servers = [],
  scan,
  onOpenServer,
  slowestServerId,
  slowestP50ServerId,
}: {
  overview: McpOverviewData
  servers?: McpServer[]
  scan?: McpScanMeta
  onOpenServer?: (serverId: string) => void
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
  const ranking = mcpFailureRanking(servers, overview)
  const notices: string[] = []
  if (scan?.truncated) notices.push(t("labs.mcp.overview.incompleteScan"))
  if (ranking.missingFailureData)
    notices.push(t("labs.mcp.overview.missingFailureData"))
  if (ranking.unknownStatusCalls > 0)
    notices.push(
      t("labs.mcp.overview.unknownStatusNote", {
        count: ranking.unknownStatusCalls,
      })
    )

  return (
    <div className="flex flex-col gap-2">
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
      {ranking.showProportions ? (
        <section
          aria-label={t("labs.mcp.overview.failureRanking")}
          className="flex flex-col gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-card)] px-3 py-2.5"
        >
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-xs font-medium text-[var(--color-text-primary)]">
              {t("labs.mcp.overview.failureRanking")}
            </h2>
            <span className="text-xs text-[var(--color-text-description)] tabular-nums">
              {t("labs.mcp.overview.knownFailuresTotal", {
                count: ranking.totalKnownErrors,
              })}
            </span>
          </div>
          <ul className="flex flex-col gap-1.5">
            {ranking.top.map((item) => {
              const label = `${item.errors} / ${ranking.totalKnownErrors} (${formatFailureShare(item.share)})`
              return (
                <li
                  key={item.serverId}
                  className="grid grid-cols-[minmax(0,180px)_minmax(0,1fr)_auto] items-center gap-3 text-xs"
                >
                  {onOpenServer ? (
                    <button
                      type="button"
                      className="cursor-pointer truncate text-left font-mono text-[var(--color-text-primary)] underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2"
                      onClick={() => onOpenServer(item.serverId)}
                    >
                      {item.serverId}
                    </button>
                  ) : (
                    <span className="truncate font-mono text-[var(--color-text-primary)]">
                      {item.serverId}
                    </span>
                  )}
                  <div
                    className="h-2 overflow-hidden rounded-full bg-[var(--color-bg-hover)]"
                    aria-hidden="true"
                  >
                    <div
                      className="h-full rounded-full bg-[var(--color-error)]"
                      style={{
                        width: `${Math.max(item.share * 100, 1).toFixed(1)}%`,
                      }}
                    />
                  </div>
                  <span className="whitespace-nowrap text-[var(--color-text-description)] tabular-nums">
                    {label}
                  </span>
                </li>
              )
            })}
            {ranking.other ? (
              <li className="grid grid-cols-[minmax(0,180px)_minmax(0,1fr)_auto] items-center gap-3 text-xs">
                <span className="truncate text-[var(--color-text-description)]">
                  {t("labs.mcp.overview.other")}
                </span>
                <div
                  className="h-2 overflow-hidden rounded-full bg-[var(--color-bg-hover)]"
                  aria-hidden="true"
                >
                  <div
                    className="h-full rounded-full bg-[var(--color-text-description)]/60"
                    style={{
                      width: `${Math.max(ranking.other.share * 100, 1).toFixed(1)}%`,
                    }}
                  />
                </div>
                <span className="whitespace-nowrap text-[var(--color-text-description)] tabular-nums">
                  {`${ranking.other.errors} / ${ranking.totalKnownErrors} (${formatFailureShare(ranking.other.share)})`}
                </span>
              </li>
            ) : null}
          </ul>
        </section>
      ) : null}
      {notices.length > 0 ? (
        <p className="text-xs leading-5 text-[var(--color-text-description)]">
          {notices.join(" · ")}
        </p>
      ) : null}
      {coverage ? (
        <p className="text-xs leading-5 text-[var(--color-text-description)]">
          {coverage}
        </p>
      ) : null}
    </div>
  )
}
