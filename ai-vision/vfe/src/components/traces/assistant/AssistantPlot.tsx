import { memo, useEffect, useRef, useState } from "react"
import { ArrowUpRight, ChevronLeft, ChevronRight } from "lucide-react"
import { useTranslation } from "react-i18next"
import { plotData, type ChartKind, type Datum } from "./plot"

type Props = {
  title: string
  kind: ChartKind
  rows: Datum[]
  initial?: number
}

// Keep the canvas mounted as the user moves across points or types a
// follow-up. Changing only a label or the display currency needs no redraw.
const Marks = memo(
  function Marks({
    kind,
    data,
  }: {
    kind: ChartKind
    data: ReturnType<typeof plotData>
  }) {
    const ref = useRef<HTMLDivElement>(null)
    const [failed, setFailed] = useState(false)
    const { t } = useTranslation()
    useEffect(() => {
      const element = ref.current
      if (!element) return
      let removed = false
      let dispose: (() => void) | undefined
      async function mount(host: HTMLDivElement) {
        const { renderPlot } = await import("./renderPlot")
        if (removed) return
        const plot = renderPlot(host, kind, data)
        dispose = plot.destroy
        await plot.ready
      }
      void mount(element).catch(() => {
        if (!removed) setFailed(true)
      })
      return () => {
        removed = true
        dispose?.()
      }
    }, [data, kind])

    return (
      <div ref={ref} className="absolute inset-0 overflow-hidden">
        {failed && (
          <p className="absolute inset-0 grid place-items-center bg-background text-muted-foreground">
            {t("traceAssistant.plots.unavailable")}
          </p>
        )}
      </div>
    )
  },
  (before, after) =>
    before.kind === after.kind &&
    before.data.length === after.data.length &&
    before.data.every(
      (point, i) =>
        point.end === after.data[i].end && point.base === after.data[i].base
    )
)

// G2 paints only the marks. A persistent, focusable readout also works
// with a keyboard or touch, and preserves exact currency strings.
export function AssistantPlot({ title, kind, rows, initial = 0 }: Props) {
  const { t } = useTranslation()
  const [cursor, setCursor] = useState(initial)
  const last = rows.length - 1
  const index = Math.min(cursor, last)
  const point = rows[index]
  const data = plotData(
    kind,
    rows.map((row) => row.value)
  )
  const maximum = Math.max(...data.map((d) => d.end)) || 1
  const height = (value: number) => (value / maximum) * 100 + "%"
  if (!point || !data.length) return null
  const line = kind === "line"
  const position = (i: number) => ((i + 0.5) * 100) / rows.length + "%"
  const readout = point.label + " · " + point.display
  return (
    <figure
      data-testid={"ava-plot-" + kind}
      className="min-w-0 space-y-2 rounded-lg border px-3 py-2 text-xs [overflow-wrap:anywhere]"
    >
      <figcaption className="flex items-center justify-between gap-2 font-medium">
        {title}
        <span className="flex shrink-0 items-center text-muted-foreground">
          <button
            type="button"
            className="rounded p-1 hover:bg-muted disabled:opacity-30"
            aria-label={t("traceAssistant.plots.previous")}
            disabled={!index}
            onClick={() => setCursor(index - 1)}
          >
            <ChevronLeft className="size-4" />
          </button>
          <span className="tabular-nums">
            {index + 1} / {rows.length}
          </span>
          <button
            type="button"
            className="rounded p-1 hover:bg-muted disabled:opacity-30"
            aria-label={t("traceAssistant.plots.next")}
            disabled={index === last}
            onClick={() => setCursor(index + 1)}
          >
            <ChevronRight className="size-4" />
          </button>
        </span>
      </figcaption>
      <div
        role="slider"
        tabIndex={0}
        aria-label={title}
        aria-valuemin={1}
        aria-valuemax={rows.length}
        aria-valuenow={index + 1}
        aria-valuetext={readout}
        className="cursor-crosshair touch-pan-y rounded-sm pt-5 focus-visible:outline-2 focus-visible:outline-chart-1"
        onKeyDown={(e) => {
          const next: Record<string, number> = {
            ArrowLeft: index - 1,
            ArrowDown: index - 1,
            ArrowRight: index + 1,
            ArrowUp: index + 1,
            Home: 0,
            End: last,
          }
          if (Object.hasOwn(next, e.key)) {
            e.preventDefault()
            setCursor(Math.max(0, Math.min(last, next[e.key])))
          }
        }}
        onPointerMove={select}
        onPointerDown={select}
      >
        <div className="pointer-events-none relative h-28 border-y border-dashed border-border">
          <div className="absolute top-1/2 w-full border-t border-dashed border-border" />
          <Marks kind={kind} data={data} />
          {data.map(({ i, base, end }) => {
            const label = line ? String(rows[i].value) : rows[i].display
            const fits = label.length <= Math.floor(38 / rows.length)
            if (!fits && kind !== "waterfall") return null
            return (
              <div key={i}>
                {kind === "waterfall" && i < last && (
                  <div
                    className="absolute border-t border-dashed border-muted-foreground/60"
                    style={{
                      left: ((i + 0.82) * 100) / rows.length + "%",
                      width: 36 / rows.length + "%",
                      bottom: height(end),
                    }}
                  />
                )}
                {fits && (
                  <span
                    className="absolute z-10 -translate-x-1/2 bg-background/90 text-[10px] font-medium whitespace-nowrap tabular-nums"
                    style={{
                      bottom: height(Math.max(base, end)),
                      left: position(i),
                    }}
                  >
                    {label}
                  </span>
                )}
              </div>
            )
          })}
          <div
            className="absolute inset-y-0 border-l border-dashed border-foreground/50"
            style={{ left: position(index) }}
          />
        </div>
        <div className="relative mt-1.5 h-4 text-[11px] text-muted-foreground tabular-nums">
          {rows.map((row, i) =>
            line &&
            rows.length > 6 &&
            i % Math.ceil(rows.length / 5) !== 0 ? null : (
              <span
                key={i}
                className="absolute max-w-16 -translate-x-1/2 truncate"
                style={{
                  maxWidth: line ? undefined : 94 / rows.length + "%",
                  left: line
                    ? Math.min(
                        92,
                        Math.max(8, ((i + 0.5) * 100) / rows.length)
                      ) + "%"
                    : position(i),
                }}
              >
                {/^\d+$/.test(row.tick) &&
                row.label.length <= Math.floor(38 / rows.length)
                  ? row.label
                  : row.tick}
              </span>
            )
          )}
        </div>
      </div>
      <div className="flex items-baseline justify-between gap-2">
        {point.inspect ? (
          <button
            type="button"
            data-testid="inspect-plot-point"
            onClick={point.inspect}
            className="flex min-w-0 items-center gap-1 text-left font-medium underline underline-offset-2"
          >
            <bdi className="min-w-0">{point.label}</bdi>
            <ArrowUpRight className="size-3.5 shrink-0" />
          </button>
        ) : (
          <bdi className="min-w-0 text-muted-foreground">{point.label}</bdi>
        )}
        <strong className="text-right tabular-nums">{point.display}</strong>
      </div>
    </figure>
  )
  function select(e: React.PointerEvent<HTMLDivElement>) {
    const rect = e.currentTarget.getBoundingClientRect()
    const offset = (e.clientX - rect.left) / rect.width
    setCursor(Math.min(last, Math.max(0, Math.floor(offset * rows.length))))
  }
}
