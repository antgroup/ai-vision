import { createContext, useContext, useState } from "react"
import { rateTrace } from "./api"

// Keep navigation and feedback local to the assistant that owns this chat.
export function usePanelState(spaceId: string) {
  const [inspection, setInspection] = useState<{ traceId?: string } | null>(
    null
  )
  const [ratings, setRatings] = useState<Record<string, boolean | null>>({})
  return {
    inspection,
    open: (traceId?: string) => setInspection({ traceId }),
    close: () => setInspection(null),
    ratings,
    async rate(traceId: string, helpful: boolean | null) {
      const updated = await rateTrace(spaceId, traceId, helpful)
      setRatings((previous) => ({ ...previous, [traceId]: updated.helpful }))
      return updated
    },
  }
}

export const ExecutionPanel = createContext<ReturnType<
  typeof usePanelState
> | null>(null)
export const useExecutionPanel = () => useContext(ExecutionPanel)
