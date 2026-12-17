import type { Answer } from "../answers"
import type { EvidenceRow } from "../evidence"
import { validateChartRecommendation } from "./chartProjection.ts"
import type {
  AnalysisTable,
  AnswerVisualization,
  ChartRecommendation,
} from "./types"

type ModelRecommender = (
  connection: string,
  question: string,
  analysis: AnalysisTable
) => Promise<ChartRecommendation | null>

// Route each completed answer once, using the connection that produced it.
export function resolveAnswerChart(
  answer: Answer,
  rows: EvidenceRow[],
  withModel: ModelRecommender
): AnswerVisualization {
  const { connection, analysis, question, supported } = answer

  // Model answers use the validated analysis table. Never substitute citations
  // or infer a chart from keywords if the table is missing.
  if (connection || answer.model) {
    return {
      source: "model",
      chart:
        connection && supported === true && analysis
          ? withModel(connection, question, analysis)
          : undefined,
    }
  }

  // Local answers already have a measured ranking. Keep the original order
  // and skip missing measurements without discarding real zeros.
  const { topic, refs } = answer
  const metric = topic === "tokens" ? "tokens" : "durationMs"
  const ranked = topic === "tokens" || topic === "latency"
  const result: AnswerVisualization = { source: "rules" }
  if (!ranked || supported === false) return result
  const data = refs.flatMap((ref) => {
    const value = rows[ref - 1]?.[metric]
    if (value === null || value === undefined) return []
    return [{ key: "r" + ref, value }]
  })
  if (data.length < 2 || !data.some((point) => point.value > 0)) return result
  result.chart = {
    kind: "column",
    dimension: "record",
    metric,
    data,
    covered: data.length,
  }
  return result
}

// AVA selects and configures the chart. Only verified data reaches the view.
export async function recommendChartWithAVA(
  spaceId: string,
  connection: string,
  query: string,
  analysis: AnalysisTable,
  signal: AbortSignal
) {
  const [{ AVA }, { createSpaceModel }] = await Promise.all([
    import("@antv/ava/browser"),
    import("./spaceModel"),
  ])
  signal.throwIfAborted()
  const ava = new AVA({
    engine: { type: "javascript" },
    llm: {
      model: createSpaceModel(spaceId, connection, signal),
      maxRetries: 0,
    },
  })
  try {
    const spec = await ava.recommend({ query, data: analysis.data }, signal)
    return validateChartRecommendation(spec, analysis)
  } finally {
    await ava.dispose()
  }
}
