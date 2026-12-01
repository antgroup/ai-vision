import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from "@/components/ui/breadcrumb"
import { useAgent, type Agent } from "@/contexts/AgentContext"
import {
  resolveAgentDisplayName,
  resolveAgentInstanceDisplayName,
} from "@/agents/lib/agent-display"
import { isImageIcon } from "@/agents/lib/agentProducts"
import { cn } from "@/lib/utils"

type PageBreadcrumbProps = {
  pageTitle: string
  compact?: boolean
} & (
  | { agent: Agent | null; agentProduct?: never }
  | { agent?: never; agentProduct: string }
)

export function PageBreadcrumb({
  pageTitle,
  agent,
  agentProduct,
  compact = false,
}: PageBreadcrumbProps) {
  const { agentTypes } = useAgent()

  const product =
    agent?.agent_product || agent?.agent_name || agentProduct || ""
  const agentIcon =
    agentTypes.find((agentType) => agentType.agent_product === product)?.icon ??
    null
  const agentLabel = agent
    ? resolveAgentInstanceDisplayName(agent, agentTypes)
    : resolveAgentDisplayName(product, agentTypes)

  return (
    <Breadcrumb>
      <BreadcrumbList
        className={cn("min-h-8 text-base", compact && "flex-nowrap")}
      >
        <BreadcrumbItem>
          <BreadcrumbPage className="font-semibold">{pageTitle}</BreadcrumbPage>
        </BreadcrumbItem>
        <BreadcrumbSeparator
          className={compact ? "max-sm:hidden" : undefined}
        />
        <BreadcrumbItem
          className={compact ? "min-w-0 max-sm:hidden" : undefined}
        >
          <BreadcrumbPage
            className={cn(
              "flex items-center gap-1.5 font-normal text-muted-foreground",
              compact && "min-w-0"
            )}
          >
            {isImageIcon(agentIcon) ? (
              <img
                src={agentIcon!}
                alt={agentLabel}
                className="size-4 shrink-0 rounded object-contain"
              />
            ) : agentIcon ? (
              // Catalog icons may be emoji glyphs (seeded catalogs), which an
              // <img> would render as a broken-image placeholder.
              <span className="text-sm leading-none">{agentIcon}</span>
            ) : null}
            {compact ? (
              <span className="truncate" title={agentLabel}>
                {agentLabel}
              </span>
            ) : (
              agentLabel
            )}
          </BreadcrumbPage>
        </BreadcrumbItem>
      </BreadcrumbList>
    </Breadcrumb>
  )
}
