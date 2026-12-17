import type { ChartSpec } from "@antv/ava/browser"
import type {
  AnalysisTable,
  ChartRecommendation,
  ChartConfig,
} from "./types.ts"

// Match complete rows, including duplicate observations. Mark field names
// vary across AVA configs, but record keys and measured values must not.
function sameRows(left: unknown[], right: unknown[]) {
  if (left.length !== right.length) return false
  const keys = (rows: unknown[]) =>
    rows
      .map((row) =>
        JSON.stringify(
          row,
          typeof row === "object" && row ? Object.keys(row).sort() : undefined
        )
      )
      .sort()
  const source = keys(left)
  return keys(right).every((key, i) => key === source[i])
}

const dimensions = ["key", "category", "name", "time", "text"]

export function validateChartRecommendation(
  spec: ChartSpec | null,
  table: AnalysisTable
): ChartRecommendation | null {
  if (!spec || typeof spec.config === "string") return null
  const { config } = spec
  const { type } = config
  // AVA schemas allow extension fields. Use its native data and options,
  // keeping titles, styling, annotations and formatters outside model control.
  if (type === "dual-axes") {
    if (table.metric !== "tokensDuration" || config.series.length !== 2)
      return null
    const { categories, series } = config
    if (series.some((axis) => axis.data.length !== categories.length))
      return null
    const index = [0, 1].find((i) =>
      sameRows(
        table.data,
        categories.map((key, j) => ({
          key,
          tokens: series[i].data[j],
          durationMs: series[1 - i].data[j],
        }))
      )
    )
    if (index === undefined) return null
    return {
      ...table,
      config: {
        type,
        categories,
        series: series.map(({ type, data }, i) => ({
          type,
          data,
          axisYTitle: index === i ? "tokens" : "durationMs",
        })),
      },
    }
  }

  if (
    type === "summary" ||
    type === "liquid" ||
    !("data" in config) ||
    !Array.isArray(config.data)
  )
    return null
  let data: unknown[] = config.data
  if (!data.length || data.length !== table.data.length) return null
  if (table.metric === "tokensDuration") {
    if (
      !sameRows(data, table.data) &&
      !sameRows(
        data,
        table.data.map(({ tokens, durationMs }) => ({
          x: tokens,
          y: durationMs,
        }))
      )
    )
      return null
  } else {
    // Shares require disjoint, additive measurements with a nonzero total.
    if (
      (type === "pie" || type === "treemap") &&
      (table.overlapping ||
        !["count", "errors", "tokens"].includes(table.metric) ||
        !table.data.some((p) => p.value > 0))
    )
      return null
    const sample = table.data.map((p) => p.value)
    if (typeof data[0] === "number") {
      if (table.dimension !== "record" || !sameRows(data, sample)) return null
      // GPT-Vis displays numeric bins in first-seen order.
      data = [...(config.data as number[])].sort((a, b) => a - b)
    } else if (type === "boxplot" || type === "violin") {
      const category = config.data[0].category
      if (
        table.dimension !== "record" ||
        !sameRows(
          data,
          sample.map((value) => ({ category, value }))
        )
      )
        return null
      data = config.data.map((p) => ({ ...p, category: table.metric }))
    } else {
      const first = data[0]
      if (!first || typeof first !== "object") return null
      const field = dimensions.find((key) => Object.hasOwn(first, key))
      if (field) {
        if (
          !sameRows(
            data,
            table.data.map(({ key, value }) => ({ [field]: key, value }))
          )
        )
          return null
      } else if (
        table.dimension !== "hour" ||
        !sameRows(
          data,
          table.data.map(({ key, value }) => ({
            row: key.slice(0, 10),
            column: key.slice(11),
            value,
          }))
        )
      )
        return null
    }
  }
  const native = Object.fromEntries(
    Object.entries(config).filter(
      ([key, value]) =>
        key === "type" ||
        key === "data" ||
        (["label", "group", "stack", "align"].includes(key) &&
          typeof value === "boolean") ||
        (key === "innerRadius" &&
          typeof value === "number" &&
          value >= 0 &&
          value < 1) ||
        (key === "binNumber" &&
          typeof value === "number" &&
          value > 0 &&
          value <= data.length)
    )
  )
  native.data = data
  return { ...table, config: native as ChartConfig }
}
