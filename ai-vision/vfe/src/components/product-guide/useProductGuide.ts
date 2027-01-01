import { createContext, useContext } from "react"
export type GuideControls = {
  active: boolean
  canBrowse: boolean
  canStartDemo: boolean
  isDemoAgent: boolean
  start: () => void
  restart: () => void
  browse: () => void
  openDemo: () => void
  openRuleEvidence: (ruleUuid: string, traceId: string, spanId: string) => void
  registerGuidedDiagnosisRun: (
    requestId: string,
    diagnoserUuid: string,
    traceIds: readonly string[]
  ) => void
  recordDiagnosisQualityUrl: (
    traceIds: readonly string[],
    url: string,
    requestId: string
  ) => void
  resumable: boolean
}
export const ProductGuideContext = createContext<GuideControls | null>(null)
// The trace drawer only needs the exercise identity, not spotlight geometry updates.
export const TraceExerciseContext = createContext<string | undefined>(undefined)
/** Public trace links intentionally have no authenticated application walkthrough. */
export function useProductGuide() {
  return useContext(ProductGuideContext)
}
