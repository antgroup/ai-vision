import type { ChartSpec } from "@antv/ava/browser"
import type { AnalysisTable, ChartConfig } from "./types"

// AVA chooses the presentation. Build every mark from the same measured rows
// as the accessible list, regardless of model row order or extra fields.
export function measuredConfig(
  config: Exclude<ChartSpec["config"], string>,
  table: AnalysisTable
): ChartConfig | null {
  const { type } = config
  const { metric, data } = table
  if (type === "table") return { type, data }
  if (metric === "tokensDuration") {
    if (type === "scatter")
      return {
        type,
        data: data.map(({ key, tokens, durationMs }) => ({
          key,
          x: tokens,
          y: durationMs,
        })),
      }
    if (type !== "dual-axes" || config.series.length !== 2) return null
    return {
      type,
      categories: data.map((p) => p.key),
      series: config.series.map(({ type }, i) => {
        const axisYTitle = i === 0 ? "tokens" : "durationMs"
        return { type, axisYTitle, data: data.map((p) => p[axisYTitle]) }
      }),
    }
  }

  // A share needs additive measurements and a positive denominator.
  const categories = () =>
    data.map(({ key, value }) => ({ category: key, value }))
  if (type === "pie" || type === "treemap") {
    if (table.mayOverlap)
      return { type: "column", data: categories(), label: data.length <= 8 }
    if (
      !["count", "errors", "tokens"].includes(metric) ||
      !data.some((p) => p.value > 0)
    )
      return null
  }
  switch (type) {
    case "histogram": {
      if (table.dimension !== "record") return null
      // GPT-Vis displays bins in first-seen order.
      const { binNumber } = config
      return {
        type,
        data: data.map((p) => p.value).sort((a, b) => a - b),
        binNumber:
          binNumber && Number.isInteger(binNumber) && binNumber > 0
            ? Math.min(binNumber, data.length)
            : undefined,
      }
    }
    case "boxplot":
    case "violin":
      return {
        type,
        data: data.map(({ value }) => ({ category: metric, value })),
      }
    case "line":
    case "area":
      return {
        type,
        data: data.map(({ key, value }) => ({ time: key, value })),
      }
    case "bar":
    case "column":
      return {
        type,
        data: categories(),
        label:
          typeof config.label === "boolean" ? config.label : data.length <= 8,
      }
    case "pie":
      return { type, data: categories(), innerRadius: config.innerRadius }
    case "treemap":
    case "radar":
      return {
        type,
        data: data.map(({ key, value }) => ({ name: key, value })),
      }
    case "heatmap":
      if (table.dimension !== "hour") return null
      return {
        type,
        data: data.map(({ key, value }) => ({
          row: key.slice(0, 10),
          column: key.slice(11),
          value,
        })),
      }
    default:
      // A single series cannot supply arbitrary relationships or more axes.
      return null
  }
}
