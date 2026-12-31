import { useId, useMemo } from "react"
import { ChevronRight } from "lucide-react"
import { useTranslation } from "react-i18next"

import { LabsStatStrip } from "@/components/labs/shared/LabsStatStrip"
import { formatPercent } from "@/components/labs/shared/labsFormat"

import {
  errorRateTone,
  formatMcpDuration,
  mcpMeasurementCoverage,
  mcpStatusCoverage,
} from "./mcpDisplay"
import { rankMcpFailures } from "./mcpFailureRanking"
import type { McpServerListResult } from "./types"

export function McpOverview({
  data,
  onOpen,
  slowestServerId,
  slowestP50ServerId,
}: {
  data: McpServerListResult
  onOpen: (serverId: string) => void
  slowestServerId?: string
  slowestP50ServerId?: string
}) {
  const { t } = useTranslation()
  const { overview } = data
  const hasCalls = overview.calls > 0
  const coverage = mcpMeasurementCoverage(
    overview.measuredCalls,
    overview.calls,
    t
  )

  return (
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
      <McpFailureRanking data={data} onOpen={onOpen} />
    </div>
  )
}

function McpFailureRanking({
  data,
  onOpen,
}: {
  data: McpServerListResult
  onOpen: (serverId: string) => void
}) {
  const { t, i18n } = useTranslation()
  const headingId = useId()
  const { rows, total, missingCounts, unknownStatus } = useMemo(
    () => rankMcpFailures(data),
    [data]
  )

  return (
    <>
      {rows.length > 0 ? (
        <section
          aria-labelledby={headingId}
          className="mt-2 rounded-xl border border-border bg-[var(--color-bg-page)] px-4 py-3"
        >
          <div className="mb-1 flex flex-wrap items-baseline justify-between gap-x-2">
            <h2 id={headingId} className="text-sm font-medium">
              {t("labs.mcp.failureRanking.title")}
            </h2>
            <span className="text-xs text-muted-foreground">
              {t("labs.mcp.failureRanking.share")}
            </span>
          </div>
          <ol className="grid grid-cols-[minmax(0,1fr)_auto_auto] gap-x-3 text-sm sm:grid-cols-[minmax(0,20%)_minmax(0,1fr)_auto_auto]">
            {rows.map(({ serverId, errors }) => {
              const share = errors / total
              return (
                <li
                  key={serverId === null ? "other" : `server:${serverId}`}
                  className="col-span-full grid min-h-8 grid-cols-subgrid items-center max-sm:pb-2"
                >
                  {serverId === null ? (
                    <span className="text-muted-foreground">
                      {t("labs.mcp.failureRanking.other")}
                    </span>
                  ) : (
                    <button
                      type="button"
                      className="flex min-h-8 min-w-0 cursor-pointer items-center gap-1 justify-self-start rounded text-left text-[var(--color-labs)] hover:underline focus-visible:outline-2 focus-visible:outline-offset-2"
                      onClick={() => onOpen(serverId)}
                    >
                      <span className="[overflow-wrap:anywhere]">
                        {serverId}
                      </span>
                      <ChevronRight
                        className="size-3.5 shrink-0"
                        aria-hidden="true"
                      />
                    </button>
                  )}
                  <span
                    aria-hidden="true"
                    className="h-2 rounded-full bg-muted max-sm:col-span-full max-sm:row-start-2"
                  >
                    <span
                      className="block h-full rounded-full bg-[var(--color-error)]"
                      style={{ width: `${share * 100}%` }}
                    />
                  </span>
                  <span className="text-right font-stats">
                    {errors}/{total}
                  </span>
                  <span className="text-right font-stats font-medium">
                    {share.toLocaleString(i18n.resolvedLanguage, {
                      style: "percent",
                      maximumFractionDigits: 2,
                    })}
                  </span>
                </li>
              )
            })}
          </ol>
        </section>
      ) : null}
      {data.scan?.truncated || missingCounts || unknownStatus ? (
        <p role="status" className="text-xs leading-5 text-muted-foreground">
          {[
            data.scan?.truncated && t("labs.mcp.scanTruncated"),
            missingCounts && t("labs.mcp.failureRanking.incomplete"),
            unknownStatus && t("labs.mcp.failureRanking.unknown"),
          ]
            .filter(Boolean)
            .join(" ")}
        </p>
      ) : null}
    </>
  )
}
