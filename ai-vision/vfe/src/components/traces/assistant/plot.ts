import { vizInputSchema } from "@antv/ava/browser"

export type ChartKind = "waterfall" | "line" | "column"
export type Datum = {
  label: string
  value: number
  display: string
  tick: string
  inspect?: () => void
}

// Keep untrusted tool and model names in React text nodes. The renderer
// receives only positions and numbers, never HTML or a remote chart spec.
export function plotData(kind: ChartKind, values: number[]) {
  if (values.length < 2 || !values.every(Number.isFinite)) return []
  const spec = vizInputSchema.safeParse({
    chartType: kind,
    config: {
      data: values.map((value, i) => {
        const category = String(i)
        if (kind === "line") return { time: category, value }
        if (kind === "waterfall" && i === values.length - 1)
          return { category, isTotal: true }
        return { category, value }
      }),
    },
  })
  if (!spec.success) return []
  const data = spec.data
  if (data.chartType === "line" || data.chartType === "column")
    return data.config.data.map(({ value }, i) => ({ i, base: 0, end: value }))
  if (data.chartType !== "waterfall") return []
  let running = 0
  const steps = data.config.data.map(({ value, isTotal }, i) => {
    const base = isTotal ? 0 : running
    if (!isTotal) running += value ?? 0
    return { i, base, end: running }
  })
  // Input has a separate, authoritative end count. Never chart a bridge
  // whose signed contributions cannot reconstruct that count.
  return running === values.at(-1) && steps.every((s) => s.end >= 0)
    ? steps
    : []
}
export type PlotData = ReturnType<typeof plotData>
