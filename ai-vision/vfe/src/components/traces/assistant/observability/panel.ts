import { createContext, useContext, useState } from "react"

// Keep navigation local to the assistant that owns this chat.
export function usePanelState() {
  const [inspection, setInspection] = useState<{ traceId?: string } | null>(
    null
  )
  return {
    inspection,
    open: (traceId?: string) => setInspection({ traceId }),
    close: () => setInspection(null),
  }
}

export const ExecutionPanel = createContext<ReturnType<
  typeof usePanelState
> | null>(null)
export const useExecutionPanel = () => useContext(ExecutionPanel)
