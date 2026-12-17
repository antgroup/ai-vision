import { Suspense, use } from "react"
import type { TFunction } from "i18next"
import { useTranslation } from "react-i18next"
import type { EvidenceRow } from "../../evidence"
import type {
  AnalysisTable,
  AnswerVisualization,
  LocalChart,
  ChartDatum,
  ChartRecommendation,
} from "../types"
import { formatDurationMs } from "@/components/traces-otel/format"
import { AssistantChart } from "./AssistantChart"

type Props = {
  rows: EvidenceRow[]
}

export function AnswerChart({
  visualization,
  ...props
}: Props & { visualization: AnswerVisualization }) {
  const { t } = useTranslation()
  if (!visualization.chart) return null
  if (visualization.source === "rules") {
    return (
      <AnalysisChart
        {...props}
        chart={visualization.chart}
        title={t("traceAssistant.plots." + visualization.chart.metric)}
      />
    )
  }
  return (
    <Suspense
      fallback={
        <p role="status" className="text-xs text-muted-foreground">
          {t("traceAssistant.autoChart.busy")}
        </p>
      }
    >
      <RecommendedChart result={visualization.chart} {...props} />
    </Suspense>
  )
}

function RecommendedChart({
  result,
  ...props
}: Props & { result: Promise<ChartRecommendation | null> }) {
  const { t } = useTranslation()
  const chart = use(result)
  if (!chart) return null
  return (
    <div data-testid="ava-recommended-chart" className="space-y-1">
      <AnalysisChart {...props} chart={chart} />
      <p className="text-xs text-muted-foreground">
        {t("traceAssistant.autoChart.coverage", {
          shown: chart.covered,
          total: props.rows.length,
        })}
      </p>
    </div>
  )
}

function AnalysisChart({
  chart,
  rows,
  title,
}: Props & {
  chart: ChartRecommendation | LocalChart
  title?: string
}) {
  const { t, i18n } = useTranslation()
  const { metric, dimension } = chart
  const paired = metric === "tokensDuration"
  const heading = paired
    ? t("traceAssistant.autoChart.title")
    : (title ??
      t("traceAssistant.autoChart.metrics." + metric) +
        " · " +
        t("traceAssistant.autoChart.dimensions." + dimension))
  const series = buildChartSeries(chart, rows, t, i18n.language)
  if ("kind" in chart)
    return <AssistantChart kind={chart.kind} title={heading} rows={series} />
  return (
    <AssistantChart
      config={localizeChartConfig(chart, series, t)}
      title={heading}
      rows={series}
      showLabels={dimension === "model"}
    />
  )
}

function localizeChartConfig(
  chart: ChartRecommendation,
  series: ChartDatum[],
  t: TFunction
) {
  const { metric, config } = chart
  const ticks = series.map((p) => p.tick)
  const labels = new Map<string, string>()
  if (new Set(ticks).size === ticks.length)
    chart.data.forEach(({ key }, i) => labels.set(key, ticks[i]))
  const elapsed = t("traceAssistant.autoChart.elapsed")
  const tokens = t("traceAssistant.autoChart.tokens")
  labels.set("tokens", tokens)
  labels.set("durationMs", elapsed)
  // Localize only verified identifiers, retaining AVA's row and series order.
  const display = { ...config }
  if (display.type === "dual-axes") {
    display.categories = display.categories.map((key) => labels.get(key) ?? key)
    display.series = display.series.map((s) => ({
      ...s,
      axisYTitle: labels.get(s.axisYTitle ?? ""),
    }))
  } else if ("data" in display && Array.isArray(display.data)) {
    if (typeof display.data[0] === "number") {
      Object.assign(display, {
        axisXTitle: metric === "tokens" ? tokens : elapsed,
        axisYTitle: t("traceAssistant.autoChart.metrics.count"),
      })
    } else if (display.type === "scatter") {
      Object.assign(display, { axisXTitle: tokens, axisYTitle: elapsed })
    } else {
      display.data = display.data.map((row) =>
        Object.fromEntries(
          Object.entries(row).map(([k, v]) => [
            k,
            typeof v === "string" ? (labels.get(v) ?? v) : v,
          ])
        )
      )
    }
  }
  return display
}

function buildChartSeries(
  chart: AnalysisTable,
  rows: EvidenceRow[],
  t: TFunction,
  locale: string
): ChartDatum[] {
  const { metric, dimension } = chart
  return chart.data.map((point, i) => {
    const { key } = point
    let tick = key
    let label = key
    if (dimension === "record" || dimension === "model") {
      const ref = Number(key.slice(1))
      const row = rows[ref - 1]
      if (dimension === "model") {
        tick = String(i + 1)
        label = row?.model || t("traceAssistant.window.unknownModel")
      } else {
        tick = "[" + ref + "]"
        label = row ? tick + " " + (row.name || row.id) : tick
      }
    } else if (dimension === "status") {
      tick = t("traceAssistant.autoChart.status." + key)
      label = tick
    } else {
      tick = dimension === "day" ? key.slice(5) : key.slice(-5)
    }

    const value = "durationMs" in point ? point.durationMs : point.value
    const display =
      "tokens" in point
        ? t("traceAssistant.autoChart.readout", {
            n: point.tokens.toLocaleString(locale),
            time: formatDurationMs(value),
          })
        : metric.endsWith("Ms")
          ? formatDurationMs(value)
          : value.toLocaleString(locale)
    return { tick, label, value, display }
  })
}
