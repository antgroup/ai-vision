import { createContext, useContext } from "react"
export type DemoExercise = {
  traceB: string
  traceA: string
  resume: () => void
  project: () => void
}
export type GuideControls = {
  investigation?: DemoExercise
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
/** Public trace links intentionally have no authenticated application walkthrough. */
export function useProductGuide() {
  return useContext(ProductGuideContext)
}
