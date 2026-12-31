import { useTranslation } from "react-i18next"

import { LabsStatStrip } from "@/components/labs/shared/LabsStatStrip"
import { formatPercent } from "@/components/labs/shared/labsFormat"

import {
  errorRateTone,
  formatMcpDuration,
  mcpMeasurementCoverage,
  mcpStatusCoverage,
  rankMcpFailures,
} from "./mcpDisplay"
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
      {data.scan?.truncated ? (
        <p role="status" className="text-xs text-muted-foreground">
          {t("labs.mcp.scanTruncated")}
        </p>
      ) : null}
      {hasCalls ? <FailureRanking data={data} onOpen={onOpen} /> : null}
    </div>
  )
}

function FailureRanking({
  data,
  onOpen,
}: {
  data: McpServerListResult
  onOpen: (id: string) => void
}) {
  const { t, i18n } = useTranslation()
  const { rows, total, partial } = rankMcpFailures(data)
  const percent = new Intl.NumberFormat(i18n.language, {
    style: "percent",
    maximumFractionDigits: 2,
  })
  return (
    <section
      aria-label={t("labs.mcp.failures.title")}
      className="mt-2 space-y-2 rounded-xl border px-4 py-3 text-xs"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-1">
        <h3 className="text-sm font-medium">{t("labs.mcp.failures.title")}</h3>
        <span className="text-muted-foreground">
          {total
            ? t("labs.mcp.failures.total", {
                total: total.toLocaleString(i18n.language),
              })
            : t("labs.mcp.failures.empty")}
        </span>
      </div>
      {rows.length ? (
        <ol className="space-y-1">
          {rows.map(({ serverId, errors }) => (
            <li
              key={serverId ? "server-" + serverId : "other"}
              className="grid grid-cols-[minmax(0,24%)_1fr_3rem_4rem] items-center gap-3 tabular-nums"
            >
              {serverId ? (
                <button
                  type="button"
                  title={serverId}
                  onClick={() => onOpen(serverId)}
                  className="min-h-6 truncate rounded text-left font-medium text-[var(--color-labs)] hover:underline focus-visible:outline-2"
                >
                  {serverId}
                </button>
              ) : (
                <span>{t("labs.mcp.failures.other")}</span>
              )}
              <span
                aria-hidden="true"
                className="h-2 overflow-hidden rounded-full bg-muted"
              >
                <span
                  className="block h-full rounded-full bg-[var(--color-error)]"
                  style={{ width: `${(100 * errors) / total}%` }}
                />
              </span>
              <span className="text-right font-medium">
                {errors.toLocaleString(i18n.language)}
              </span>
              <span className="text-right text-muted-foreground">
                {percent.format(errors / total)}
              </span>
            </li>
          ))}
        </ol>
      ) : null}
      {partial ? (
        <p className="text-muted-foreground">
          {t("labs.mcp.failures.partial")}
        </p>
      ) : null}
    </section>
  )
}
