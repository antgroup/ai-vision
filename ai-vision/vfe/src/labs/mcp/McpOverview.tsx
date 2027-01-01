import { useTranslation } from "react-i18next"

import { LabsStatStrip } from "@/components/labs/shared/LabsStatStrip"
import { formatPercent } from "@/components/labs/shared/labsFormat"
import { cn } from "@/lib/utils"

import {
  errorRateTone,
  formatMcpDuration,
  mcpMeasurementCoverage,
  mcpStatusCoverage,
  rankMcpFailures,
} from "./mcpDisplay"
import type { McpOverview as McpOverviewData, McpServer } from "./types"

export function McpOverview({
  overview,
  servers,
  onOpen,
  slowestServerId,
  slowestP50ServerId,
}: {
  overview: McpOverviewData
  servers: McpServer[]
  onOpen: (serverId: string) => void
  slowestServerId?: string
  slowestP50ServerId?: string
}) {
  const { t } = useTranslation()
  const hasCalls = overview.calls > 0
  const { rows, total, incomplete } = rankMcpFailures(servers, overview.errors)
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
      {rows.length > 0 ? (
        <figure className="mt-3 rounded-xl border border-border bg-[var(--color-bg-page)] px-4 py-3">
          <figcaption className="mb-1 flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <h2 className="text-sm font-medium">
              {t("labs.mcp.overview.failedCalls")}
            </h2>
            <span className="text-xs text-muted-foreground">
              {t("labs.mcp.overview.failureShare")}
            </span>
          </figcaption>
          <ol>
            {rows.map(({ serverId, errors }) => {
              const share = errors / total
              const tenths = Math.round((errors * 1000) / total)
              const isOther = serverId === null
              const Row = isOther ? "div" : "button"
              return (
                <li key={isOther ? "aggregate:other" : `server:${serverId}`}>
                  <Row
                    type={isOther ? undefined : "button"}
                    onClick={isOther ? undefined : () => onOpen(serverId)}
                    className={cn(
                      "grid min-h-8 w-full grid-cols-[minmax(0,1fr)_auto_4rem] items-center gap-x-3 gap-y-1 rounded-md py-1 text-left text-sm tabular-nums sm:grid-cols-[minmax(0,18%)_1fr_6rem_4rem]",
                      !isOther &&
                        "cursor-pointer hover:bg-[var(--color-bg-labs)] focus-visible:outline-2 focus-visible:outline-[var(--color-labs)]"
                    )}
                  >
                    <span
                      title={serverId ?? undefined}
                      className={
                        isOther
                          ? "text-muted-foreground"
                          : "truncate text-[var(--color-labs)] underline underline-offset-2"
                      }
                    >
                      {serverId ?? t("labs.mcp.overview.other")}
                    </span>{" "}
                    <span
                      aria-hidden="true"
                      className="col-span-full row-start-2 h-2 overflow-hidden rounded-full bg-muted sm:col-span-1 sm:col-start-2 sm:row-start-1"
                    >
                      <span
                        className="block h-full rounded-full bg-[var(--color-error)]"
                        style={{ width: `${share * 100}%` }}
                      />
                    </span>
                    <span className="text-right">
                      {errors}/{total}
                    </span>{" "}
                    <span className="text-right font-medium">
                      {formatPercent(tenths / 1000)}
                    </span>
                  </Row>
                </li>
              )
            })}
          </ol>
        </figure>
      ) : null}
      {incomplete ? (
        <p role="status" className="text-xs leading-5 text-muted-foreground">
          {t("labs.mcp.overview.incompleteFailures")}
        </p>
      ) : null}
    </div>
  )
}
