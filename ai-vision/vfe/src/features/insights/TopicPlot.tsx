import { useEffect, useEffectEvent, useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import type { G2Spec } from "@antv/g2"
import { Runtime } from "@antv/g2/esm/api/runtime"
import { corelib } from "@antv/g2/esm/lib/core"

import { useTheme } from "@/components/layout/theme-provider"
import type { groupTraces } from "./metrics"

type Series = ReturnType<typeof groupTraces>["series"]
interface Item {
  key: string
  name: string
  color: string
  count: number
}
interface Props {
  items: Item[]
  series?: Series
  active?: string
  onSelect: (key: string) => void
}

interface Datum {
  id: string
  bucket?: string
  count: number
}
type PlotEvent = { data: { data: Datum }; canvasX: number }

const library = corelib()

// Keep free-form category names in React text nodes. Only generated series
// keys, timestamps and counts enter the chart or its event payloads.
function specFor(
  items: Item[],
  series: Series | undefined,
  active: string | undefined,
  dark: boolean,
  width: number
): G2Spec {
  const color = {
    domain: items.map((item) => item.key),
    range: items.map((item) => item.color),
  }
  const shared = {
    type: "interval" as const,
    transform: [{ type: "stackY" as const }],
    animate: false as const,
    legend: false as const,
    tooltip: false as const,
    interaction: { tooltip: false as const },
    padding: 0,
    margin: series ? 4 : 1,
  }
  const fillOpacity = (d: Datum) => (!active || d.id === active ? 1 : 0.18)
  if (!series)
    return {
      ...shared,
      data: items.map(({ key, count }) => ({ id: key, count })),
      coordinate: { type: "theta", innerRadius: 0.73, outerRadius: 0.96 },
      encode: { y: "count", color: "id" },
      scale: { color },
      axis: false,
      style: {
        cursor: "pointer",
        fillOpacity,
        stroke: dark ? "#101114" : "#ffffff",
        lineWidth: items.length > 1 ? 2 : 0,
      },
    }

  const data = series.flatMap(({ key, counts }) =>
    items.flatMap(({ key: id }) =>
      counts[id] ? [{ id, bucket: key, count: counts[id] }] : []
    )
  )
  const labels = new Map(series.map(({ key, label }) => [key, label]))
  const maximum = Math.max(
    ...series.map(({ counts }) =>
      Object.values(counts).reduce((sum, value) => sum + value, 0)
    )
  )
  const stride = Math.max(
    1,
    Math.ceil(series.length / Math.max(1, Math.floor((width - 36) / 51)))
  )
  const axis = {
    title: false as const,
    tick: false,
    line: false,
    labelFontSize: 12,
    labelOpacity: 1,
    labelFillOpacity: 1,
    labelFill: dark ? "#a6aab4" : "#656d7e",
    labelAutoRotate: false,
  }
  return {
    ...shared,
    data,
    paddingLeft: 34,
    paddingBottom: 26,
    paddingTop: 9,
    paddingRight: 10,
    encode: { x: "bucket", y: "count", color: "id" },
    scale: {
      color,
      x: {
        type: "band",
        domain: [...labels.keys()],
        paddingInner: 0.3,
        paddingOuter: 0.2,
      },
      y: { domainMin: 0, nice: true, tickCount: Math.min(maximum + 1, 5) },
    },
    style: { cursor: "pointer", fillOpacity, maxWidth: 46 },
    axis: {
      x: {
        ...axis,
        grid: false,
        labelSpacing: 9,
        labelFilter: (_: unknown, index: number) => index % stride === 0,
        labelFormatter: (key: string) => labels.get(key) ?? "",
      },
      y: {
        ...axis,
        grid: true,
        gridLineDash: [3, 3],
        gridStrokeOpacity: 1,
        gridStroke: dark ? "#373940" : "#e1e5eb",
        labelFormatter: (v: number) => (Number.isInteger(+v) ? String(v) : ""),
      },
    },
  }
}

export default function TopicPlot({ items, series, active, onSelect }: Props) {
  const { t } = useTranslation()
  const { resolvedTheme } = useTheme()
  const host = useRef<HTMLDivElement>(null)
  const instance = useRef<Runtime | null>(null)
  const [hover, setHover] = useState<{ datum: Datum; left: boolean }>()
  const [failed, setFailed] = useState(false)
  const pick = useEffectEvent(onSelect)
  useEffect(() => {
    const container = host.current!
    const chart = new Runtime({ container, lib: library })
    instance.current = chart
    chart.on("element:click", (e: PlotEvent) => {
      setHover(undefined)
      pick(e.data.data.id)
    })
    chart.on("element:pointerover", (e: PlotEvent) => {
      setHover({
        datum: e.data.data,
        left: e.canvasX > container.clientWidth / 2,
      })
    })
    chart.on("element:pointerout", () => setHover(undefined))
    return () => {
      instance.current = null
      chart.destroy()
    }
  }, [])

  // Keep the canvas and its handlers alive across filters and resizes.
  useEffect(() => {
    const container = host.current!
    const chart = instance.current!
    let closed = false
    const resize = new ResizeObserver(() => {
      const width = container.clientWidth
      const height = container.clientHeight
      if (!width || !height || closed) return
      chart.options({
        ...specFor(items, series, active, resolvedTheme === "dark", width),
        width,
        height,
      })
      chart.render().then(
        () => {
          if (!closed) setFailed(false)
        },
        () => {
          if (!closed) setFailed(true)
        }
      )
    })
    resize.observe(container)
    return () => {
      closed = true
      resize.disconnect()
    }
  }, [items, series, active, resolvedTheme])

  const item = hover && items.find((row) => row.key === hover.datum.id)
  const bucket = hover && series?.find((row) => row.key === hover.datum.bucket)
  return (
    <div
      className="relative h-full w-full"
      onPointerLeave={() => setHover(undefined)}
    >
      <div ref={host} className="absolute inset-0" aria-hidden />
      {failed && (
        <span
          role="status"
          className="absolute inset-0 z-10 grid place-items-center bg-background text-xs text-muted-foreground"
        >
          {t("insights.plotError")}
        </span>
      )}
      {hover && item && (
        <div
          role="tooltip"
          className="pointer-events-none absolute top-1 z-10 max-w-full rounded-md border bg-popover px-3 py-2 text-xs text-popover-foreground shadow-sm"
          style={hover.left ? { left: 0 } : { right: 0 }}
        >
          {bucket && <div className="mb-1 font-medium">{bucket.label}</div>}
          <div className="flex max-w-60 items-center gap-2">
            <span
              className="size-2 shrink-0 rounded-sm"
              style={{ backgroundColor: item.color }}
            />
            <span className="wrap-anywhere">{item.name}</span>
            <strong className="ml-auto tabular-nums">
              {hover.datum.count}
            </strong>
          </div>
        </div>
      )}
    </div>
  )
}
