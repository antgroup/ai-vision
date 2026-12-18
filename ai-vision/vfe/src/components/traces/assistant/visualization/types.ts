import type { GPTVisConfig } from "@antv/gpt-vis"
import type { AnalysisTable } from "./analysisTable"

export type { AnalysisTable }

type Series = Exclude<AnalysisTable, { metric: "tokensDuration" }>
export type ChartRecommendation = AnalysisTable & { config: ChartConfig }
export type LocalChart = Series & { kind: "column" }

export type AnswerVisualization =
  | { source: "rules"; chart?: LocalChart }
  | {
      source: "model"
      chart?: Promise<ChartRecommendation | LocalChart | null>
    }

export type ChartConfig = Exclude<GPTVisConfig, string>
// Fixed aggregate views have their own chart builder, independent of AVA.
export type FixedChartKind = "column" | "line" | "waterfall"
export type ChartDatum = {
  label: string
  value: number
  display: string
  tick: string
}
