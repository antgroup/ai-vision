/** Expandable source-span panel for one dependency path. */
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import { ExternalLink } from "lucide-react"

import { formatDurationMs } from "@/components/traces-otel/format"
import { cn } from "@/lib/utils"
import {
  shortTraceId,
  type TraceInsightsSpanRef,
  type TraceInsightsToolRow,
} from "./traceInsightsData"
import { InsightsTag, LINK_CLASS, type TraceHref } from "./TraceInsightsParts"

const SPAN_TD = "px-2.5 py-2"
const SECONDARY = "text-[var(--color-text-secondary)]"

const SPAN_STATUS = {
  error: ["error", "traceCompare.statusError"],
  ok: ["success", "traceCompare.statusOk"],
  unknown: ["default", "spanContent.statusUnknown"],
} as const

const SPAN_COLUMNS = [
  "traceInsights.colSpanTrace",
  "traceCompare.colSpanId",
  "traceCompare.colStatus",
  "traceCompare.colDuration",
  "traceCompare.colArgs",
  "traceCompare.colViewRun",
]

interface SpanRowProps {
  span: TraceInsightsSpanRef
  isBaseline: boolean
  traceHref: TraceHref
}

function SpanRow({ span, isBaseline, traceHref }: SpanRowProps) {
  const { t } = useTranslation()
  const [tone, statusKey] = SPAN_STATUS[span.status]
  const { traceId, spanId, durationMs } = span
  return (
    <tr className="border-t border-[var(--color-border)]">
      <td className={SPAN_TD}>
        <div className="flex items-center gap-1.5">
          <span
            className="font-mono text-[var(--color-text-primary)]"
            title={traceId}
          >
            {shortTraceId(traceId)}
          </span>
          {isBaseline ? (
            <InsightsTag tone="labs">
              {t("traceInsights.baselineBadge")}
            </InsightsTag>
          ) : null}
        </div>
      </td>
      <td className={cn(SPAN_TD, SECONDARY, "font-mono")}>{spanId}</td>
      <td className={SPAN_TD}>
        <InsightsTag tone={tone}>{t(statusKey)}</InsightsTag>
      </td>
      <td className={cn(SPAN_TD, SECONDARY, "font-stats")}>
        {durationMs !== null
          ? formatDurationMs(durationMs)
          : t("traceCompare.metricNotReported")}
      </td>
      <td className={cn(SPAN_TD, SECONDARY, "max-w-xs truncate font-mono")}>
        {span.argsSummary || "—"}
      </td>
      <td className={cn(SPAN_TD, "text-right")}>
        <Link
          to={traceHref(traceId, spanId)}
          aria-label={t("traceInsights.openSourceSpanAria", {
            traceId,
            spanId,
          })}
          className={LINK_CLASS}
        >
          {t("traceInsights.openSpan")}
          <ExternalLink aria-hidden className="size-3" />
        </Link>
      </td>
    </tr>
  )
}

export function SourceSpans({
  id,
  row,
  colSpan,
  baselineTraceId,
  traceHref,
}: {
  id: string
  row: TraceInsightsToolRow
  colSpan: number
  baselineTraceId: string
  traceHref: TraceHref
}) {
  const { t } = useTranslation()
  const count = row.spans.length
  return (
    <tr
      id={id}
      data-testid={`insights-spans-${row.path}`}
      className="border-b border-[var(--color-border)] bg-[var(--color-bg-labs)]/60"
    >
      <td colSpan={colSpan} className="px-4 py-3">
        <p className="mb-2 text-xs font-medium text-[var(--color-text-primary)]">
          {t("traceInsights.sourceSpansHeading", { path: row.path, count })}
        </p>
        <div className="overflow-x-auto rounded-md border border-[var(--color-border)] bg-[var(--color-bg-page)]">
          <table className="w-full min-w-[600px] border-collapse text-left text-xs">
            <thead>
              <tr
                className={cn(
                  "border-b border-[var(--color-border)]",
                  SECONDARY
                )}
              >
                {SPAN_COLUMNS.map((key) => (
                  <th
                    key={key}
                    scope="col"
                    className={cn(SPAN_TD, "font-medium last:text-right")}
                  >
                    {t(key)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {row.spans.map((span) => (
                <SpanRow
                  key={`${span.traceId}:${span.spanId}`}
                  span={span}
                  isBaseline={span.traceId === baselineTraceId}
                  traceHref={traceHref}
                />
              ))}
            </tbody>
          </table>
        </div>
      </td>
    </tr>
  )
}
