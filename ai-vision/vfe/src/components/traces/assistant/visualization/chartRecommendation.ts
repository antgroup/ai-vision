import { recordChart } from "./analysisTable.ts"
import { measuredConfig } from "./measuredConfig.ts"
import type { Answer } from "../answers"
import type { EvidenceRow } from "../evidence"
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

  if (connection || answer.model) {
    if (supported !== true) return { source: "model" }
    const fallback = answer.citationChart
    if (!connection || !analysis) return { source: "rules", chart: fallback }
    return {
      source: "model",
      chart: withModel(connection, question, analysis).then(
        (chart) => chart ?? fallback ?? null
      ),
    }
  }

  return localAnswerChart(answer, rows)
}

// Filtering and expanding local results only change the visible ranking.
export function localAnswerChart(
  answer: Answer,
  rows: EvidenceRow[],
  refs = answer.refs
): AnswerVisualization {
  const order = answer.selection?.filters.order
  const metric = order ?? (answer.topic === "tokens" ? "tokens" : "durationMs")
  const ranked =
    order || answer.topic === "tokens" || answer.topic === "latency"
  const result: AnswerVisualization = { source: "rules" }
  if (!ranked || answer.supported === false) return result
  const data = refs.flatMap((ref) => {
    const value = rows[ref - 1]?.[metric]
    if (value === null || value === undefined) return []
    return [{ key: "r" + ref, value }]
  })
  result.chart = recordChart(metric, data)
  return result
}

// AVA validates its own chart schema. Keep presentation under the app theme.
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
    if (!spec || typeof spec.config === "string") return null
    const config = measuredConfig(spec.config, analysis)
    return config ? { ...analysis, config } : null
  } finally {
    await ava.dispose()
  }
}
