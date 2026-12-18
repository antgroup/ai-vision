import type { ChartConfig, ChartDatum, FixedChartKind } from "../types"
import { ChartFrame } from "./ChartFrame"
import { buildFixedChartConfig } from "./fixedChartConfig"

type Props = {
  title: string
  rows: ChartDatum[]
  showLabels?: boolean
  detailsLabel?: string
} & (
  | { kind: FixedChartKind; config?: never }
  | { config: ChartConfig; kind?: never }
)

export function AssistantChart({
  title,
  kind,
  config: projected,
  rows,
  showLabels,
  detailsLabel,
}: Props) {
  const config = kind ? buildFixedChartConfig(kind, rows) : projected
  if (!config) return null
  const values = (
    <ul
      tabIndex={detailsLabel ? 0 : undefined}
      aria-label={detailsLabel}
      className={
        showLabels || detailsLabel
          ? "max-h-40 space-y-1 overflow-y-auto rounded-sm focus-visible:outline-2 focus-visible:outline-ring"
          : "sr-only"
      }
    >
      {rows.map(({ tick, label, display }, i) => (
        <li key={i}>
          {showLabels && tick + ". "}
          <bdi>{label}</bdi> · <span className="tabular-nums">{display}</span>
        </li>
      ))}
    </ul>
  )
  return (
    <ChartFrame
      title={title}
      config={config}
      testId={
        config.type === "scatter" ? "ava-scatter" : "ava-plot-" + config.type
      }
    >
      {detailsLabel ? (
        <details className="space-y-2">
          <summary className="cursor-pointer rounded-sm font-medium focus-visible:outline-2 focus-visible:outline-ring">
            {detailsLabel}
          </summary>
          {values}
        </details>
      ) : (
        values
      )}
    </ChartFrame>
  )
}
