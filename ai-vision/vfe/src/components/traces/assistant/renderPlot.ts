import { Runtime, corelib } from "@antv/g2"
import type { ChartKind, PlotData } from "./plot"

const lib = corelib()

export function renderPlot(
  container: HTMLDivElement,
  kind: ChartKind,
  data: PlotData,
  onError: () => void
) {
  const chart = new Runtime({ container, lib, autoFit: false })
  const line = kind === "line"
  const maximum = Math.max(...data.map((r) => r.end)) || 1
  const series = data.map(({ i, base, end }) => ({
    x: line ? i : String(i),
    base,
    end,
    color:
      kind === "waterfall" && i > 0 && i < data.length - 1
        ? end > base
          ? "up"
          : "down"
        : "value",
  }))
  const position = { x: "x", y: "end" }
  chart.options({
    type: "view",
    padding: 0,
    margin: 0,
    animate: false,
    data: series,
    axis: false,
    legend: false,
    interaction: { tooltip: false },
    scale: {
      x: line
        ? { type: "linear", domain: [-0.5, series.length - 0.5], nice: false }
        : { type: "band", paddingInner: 0.36, paddingOuter: 0.18 },
      y: { domain: [0, maximum], nice: false },
      color: {
        domain: ["value", "up", "down"],
        range: ["#3983ee", "#18a683", "#e48b32"],
      },
    },
    children: line
      ? [
          {
            animate: false,
            type: "area",
            encode: position,
            style: { fill: "#3983ee", fillOpacity: 0.12 },
          },
          {
            animate: false,
            type: "line",
            encode: position,
            style: { stroke: "#3983ee", lineWidth: 2 },
          },
          ...(series.length <= 36
            ? [
                {
                  animate: false,
                  type: "point" as const,
                  encode: { ...position, size: 3 },
                  style: { fill: "#3983ee", stroke: "#3983ee" },
                },
              ]
            : []),
        ]
      : [
          {
            animate: false,
            type: "interval",
            encode: { ...position, y1: "base", color: "color" },
            style: { radius: 2, maxWidth: 54 },
          },
        ],
  })
  // The plot can load in a hidden tab or resize with a split pane. G2's
  // window auto-fit misses these changes and uses a fallback size when hidden.
  const observer = new ResizeObserver(() => {
    const { clientWidth, clientHeight } = container
    if (!clientWidth || !clientHeight) return
    void chart.changeSize(clientWidth, clientHeight).catch(onError)
  })
  observer.observe(container)
  return () => {
    observer.disconnect()
    chart.destroy()
  }
}
