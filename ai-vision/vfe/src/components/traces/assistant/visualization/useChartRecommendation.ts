import { useEffect, useRef } from "react"
import type { Answer } from "../answers"
import type { EvidenceRow } from "../evidence"
import {
  resolveAnswerChart,
  recommendChartWithAVA,
} from "./chartRecommendation"

// Begin work once, on receipt of an answer. Rendering and theme changes only
// consume its result. Closing the conversation cancels unfinished model work.
export function useChartRecommendation(
  spaceId: string,
  activeConnection?: string
) {
  const controller = useRef<AbortController | null>(null)
  function cancel() {
    controller.current?.abort()
    controller.current = null
  }
  useEffect(() => cancel, [spaceId, activeConnection])

  function recommendForAnswer(answer: Answer, rows: EvidenceRow[]) {
    return resolveAnswerChart(
      answer,
      rows,
      async (connection, question, analysis) => {
        if (connection !== activeConnection) return null
        controller.current ??= new AbortController()
        const { signal } = controller.current
        try {
          const chart = await recommendChartWithAVA(
            spaceId,
            connection,
            question,
            analysis,
            signal
          )
          return signal.aborted ? null : chart
        } catch {
          // The text and evidence links stay available when AVA cannot chart the table.
          return null
        }
      }
    )
  }
  return { recommendForAnswer, cancel }
}
