import { memo, useEffect, useRef, useState, type ReactNode } from "react"
import type { GPTVis } from "@antv/gpt-vis"
import { useTranslation } from "react-i18next"
import { useTheme } from "@/components/layout/theme-provider"
import type { ChartConfig } from "../types"

// Use GPT-Vis native tooltips. Text alternatives stay outside the canvas.
const ChartCanvas = memo(
  function ChartCanvas({
    config,
    theme,
  }: {
    config: ChartConfig
    theme: "default" | "dark"
  }) {
    const { t, i18n } = useTranslation()
    const locale = i18n.language
    const ref = useRef<HTMLDivElement>(null)
    const [failed, setFailed] = useState(false)
    useEffect(() => {
      const container = ref.current
      if (!container) return
      let disposed = false
      let chart: GPTVis | undefined
      async function render(host: HTMLDivElement) {
        const { GPTVis } = await import("@antv/gpt-vis")
        if (disposed || !host.clientWidth || !host.clientHeight) return
        chart ??= new GPTVis({ container: host, locale, theme })
        chart.render({ ...config })
        setFailed(false)
      }
      // Window resize events miss split-pane changes and a hidden chart
      // becoming visible again when the user leaves question history.
      const observer = new ResizeObserver(() => {
        void render(container).catch(() => {
          if (!disposed) setFailed(true)
        })
      })
      observer.observe(container)
      return () => {
        disposed = true
        observer.disconnect()
        chart?.destroy()
      }
    }, [config, theme, locale])
    return (
      <div className="relative min-w-0">
        <div
          ref={ref}
          data-testid="ava-plot-host"
          className="h-44 w-full"
          aria-hidden="true"
        />
        {failed && (
          <p className="absolute inset-0 grid place-items-center bg-background text-muted-foreground">
            {t("traceAssistant.plots.unavailable")}
          </p>
        )}
      </div>
    )
  },
  (previous, next) =>
    previous.theme === next.theme &&
    JSON.stringify(previous.config) === JSON.stringify(next.config)
)

export function ChartFrame({
  title,
  config,
  children,
  testId,
}: {
  title: string
  config: ChartConfig
  children: ReactNode
  testId: string
}) {
  const { forcedTheme, resolvedTheme } = useTheme()
  const theme = (forcedTheme ?? resolvedTheme) === "dark" ? "dark" : "default"
  return (
    <figure
      data-testid={testId}
      data-chart-theme={theme}
      className="min-w-0 space-y-2 rounded-lg border bg-card px-3 py-2 text-xs font-normal [overflow-wrap:anywhere] text-card-foreground"
    >
      <figcaption>{title}</figcaption>
      <ChartCanvas key={theme} config={config} theme={theme} />
      {children}
    </figure>
  )
}
