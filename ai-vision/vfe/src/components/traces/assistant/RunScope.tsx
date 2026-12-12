import type { ReactNode } from "react"
import { useUser } from "@/contexts/UserContext"
import { useSpace } from "@/contexts/SpaceContext"
import type { TraceSource } from "@/agents/traces/sourceSelection"
import { QuestionRuns, useQuestionRuns } from "./runs"

function Journal({
  children,
  savedPath,
  owner,
}: {
  children: ReactNode
  savedPath?: string
  owner?: string
}) {
  const store = useQuestionRuns()
  return (
    <QuestionRuns.Provider value={{ ...store, savedPath, owner }}>
      {children}
    </QuestionRuns.Provider>
  )
}

export function RunScope({
  children,
  agentUuid,
  source,
}: {
  children: ReactNode
  agentUuid?: string | null
  source: TraceSource | null
}) {
  const { user } = useUser()
  const { currentSpace } = useSpace()
  const owner = user?.user_uuid
  const savedPath =
    owner &&
    currentSpace?.permissions.includes("telemetry.trace.read") &&
    agentUuid &&
    source
      ? `/spaces/${encodeURIComponent(currentSpace.id)}/trace-assistant/agents/${encodeURIComponent(agentUuid)}/${source}/runs`
      : undefined
  return (
    <Journal
      owner={owner}
      savedPath={savedPath}
      key={JSON.stringify([
        owner,
        currentSpace?.id,
        currentSpace?.permissions,
        savedPath,
      ])}
    >
      {children}
    </Journal>
  )
}
