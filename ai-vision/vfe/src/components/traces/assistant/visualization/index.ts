export { useChartRecommendation } from "./useChartRecommendation"
export { buildAnalysisTable } from "./analysisTable"
export type {
  AnalysisTable,
  AnswerVisualization,
  ChartDatum,
  FixedChartKind,
} from "./types"
export { AnswerChart } from "./charts/AnswerChart"

// Fixed aggregate views share the renderer without requesting a recommendation.
export { AssistantChart } from "./charts/AssistantChart"
export { ComparisonBarChart } from "./charts/ComparisonBarChart"
