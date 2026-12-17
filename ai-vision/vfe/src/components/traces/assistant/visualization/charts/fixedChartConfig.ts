import type { ChartConfig, ChartDatum, FixedChartKind } from "../types"

// GPT-Vis uses ticks as category keys. Preserve repeated hours across days
// and keep raw model and trace names in React text nodes.
export function buildFixedChartConfig(
  kind: FixedChartKind,
  rows: ChartDatum[]
): ChartConfig | null {
  if (rows.length < 2 || rows.some((row) => !Number.isFinite(row.value)))
    return null
  const unique = new Set(rows.map((row) => row.tick)).size === rows.length
  const data = rows.map(({ tick, value }, i) => ({
    category: unique ? tick : i + 1 + " · " + tick,
    value,
  }))
  if (kind === "line")
    return {
      type: kind,
      data: data.map(({ category, value }) => ({ time: category, value })),
    }
  if (kind !== "waterfall") return { type: kind, data, label: data.length <= 8 }

  // The final count is independently measured. GPT-Vis computes its own
  // total, so reject any bridge that would display a different value.
  const changes = data.slice(0, -1)
  let total = 0
  for (const { value } of changes) {
    total += value
    if (total < 0) return null
  }
  const end = data[data.length - 1]
  if (total !== end.value) return null
  return {
    type: kind,
    data: [...changes, { category: end.category, isTotal: true }],
  }
}
