import type { ChartConfig, ChartDatum, FixedChartKind } from "../types"
import { ChartFrame } from "./ChartFrame"
import { buildFixedChartConfig } from "./fixedChartConfig"

type Props = { title: string; rows: ChartDatum[]; showLabels?: boolean } & (
  | { kind: FixedChartKind; config?: never }
  | { config: ChartConfig; kind?: never }
)

export function AssistantChart({
  title,
  kind,
  config: projected,
  rows,
  showLabels,
}: Props) {
  const config = kind ? buildFixedChartConfig(kind, rows) : projected
  if (!config) return null
  return (
    <ChartFrame
      title={title}
      config={config}
      testId={
        config.type === "scatter" ? "ava-scatter" : "ava-plot-" + config.type
      }
    >
      <ul
        className={
          showLabels ? "max-h-40 space-y-1 overflow-y-auto" : "sr-only"
        }
      >
        {rows.map(({ tick, label, display }, i) => (
          <li key={i}>
            {showLabels && tick + ". "}
            <bdi>{label}</bdi> · <span className="tabular-nums">{display}</span>
          </li>
        ))}
      </ul>
    </ChartFrame>
  )
}
