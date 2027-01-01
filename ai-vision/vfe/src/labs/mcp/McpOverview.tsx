import { useId } from "react"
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
import { rankFailedCalls } from "./mcpFailedCalls"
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
      <McpFailedCalls data={data} onOpen={onOpen} />
    </div>
  )
}

function McpFailedCalls({
  data,
  onOpen,
}: {
  data: McpServerListResult
  onOpen: (serverId: string) => void
}) {
  const { t, i18n } = useTranslation()
  const titleId = useId()
  const locale = i18n.resolvedLanguage || i18n.language
  const { top, other, total, missingCounts } = rankFailedCalls(data)
  const unknown = data.overview.unknownStatusCalls ?? 0
  const notes = [
    data.scan?.truncated && t("labs.mcp.scanTruncated"),
    missingCounts && t("labs.mcp.failedCalls.missing"),
    unknown > 0 && t("labs.mcp.failedCalls.unknown", { count: unknown }),
  ].filter((note) => typeof note === "string")
  const measures = (errors: number, barClass: string) => (
    <>
      <td className="w-full min-w-16 py-1.5">
        <div className="h-2 overflow-hidden rounded-full bg-muted">
          <div
            className={cn("h-full rounded-full", barClass)}
            style={{ width: `${(errors / total) * 100}%` }}
          />
        </div>
      </td>
      <td className="py-1.5 pl-4 text-right font-stats whitespace-nowrap">
        {errors.toLocaleString(locale)}/{total.toLocaleString(locale)}
      </td>
      <td className="py-1.5 pl-4 text-right font-stats font-semibold whitespace-nowrap">
        {(errors / total).toLocaleString(locale, {
          style: "percent",
          maximumFractionDigits: 2,
        })}
      </td>
    </>
  )

  return (
    <>
      {top.length ? (
        <div className="mt-2 rounded-xl border border-border bg-[var(--color-bg-page)] px-4 py-3">
          <table aria-labelledby={titleId} className="w-full text-sm">
            <thead>
              <tr className="align-baseline">
                <th
                  id={titleId}
                  scope="col"
                  className="min-w-28 pr-4 pb-1 text-left font-medium sm:min-w-48"
                >
                  {t("labs.mcp.failedCalls.title")}
                </th>
                <th
                  scope="col"
                  colSpan={3}
                  className="pb-1 text-right text-xs font-normal text-[var(--color-text-description)]"
                >
                  {t("labs.mcp.failedCalls.share", { count: total })}
                </th>
              </tr>
            </thead>
            <tbody>
              {top.map(({ serverId, errors }) => (
                <tr key={serverId}>
                  <th scope="row" className="py-1.5 pr-4 text-left font-normal">
                    <button
                      type="button"
                      className="cursor-pointer rounded text-left [overflow-wrap:anywhere] text-[var(--color-labs)] underline decoration-[var(--color-border-labs)] underline-offset-4 hover:decoration-current focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-labs)]"
                      onClick={() => onOpen(serverId)}
                    >
                      {serverId}
                    </button>
                  </th>
                  {measures(errors, "bg-[var(--color-error)]")}
                </tr>
              ))}
            </tbody>
            {other ? (
              <tbody>
                <tr>
                  <th scope="row" className="py-1.5 pr-4 text-left font-normal">
                    {t("labs.mcp.failedCalls.other")}
                  </th>
                  {measures(other, "bg-[var(--color-text-description)]")}
                </tr>
              </tbody>
            ) : null}
          </table>
        </div>
      ) : null}
      {notes.length ? (
        <div
          role="status"
          className="text-xs leading-5 text-[var(--color-text-description)]"
        >
          {notes.map((note) => (
            <p key={note}>{note}</p>
          ))}
        </div>
      ) : null}
    </>
  )
}
