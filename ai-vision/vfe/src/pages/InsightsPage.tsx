import { useTranslation } from "react-i18next"
import { useAgent } from "@/contexts/AgentContext"
import { useSpace } from "@/contexts/SpaceContext"
import { useUser } from "@/contexts/UserContext"
import { TopicAnalysis } from "@/features/insights/TopicAnalysis"

export function InsightsPage() {
  const { t } = useTranslation()
  const { currentSpace } = useSpace()
  const { currentAgent, loading } = useAgent()
  const { user } = useUser()
  if (!user || !currentSpace || !currentAgent?.uuid) {
    return (
      <p role="status" className="p-8 text-sm text-muted-foreground">
        {t(loading ? "common.loading" : "insights.noAgent")}
      </p>
    )
  }
  const scope = {
    user: user.user_uuid,
    space: currentSpace.id,
    agent: currentAgent.uuid,
    product: currentAgent.agent_product,
  }
  return (
    <TopicAnalysis
      key={[scope.user, scope.space, scope.agent].join("/")}
      scope={scope}
    />
  )
}
