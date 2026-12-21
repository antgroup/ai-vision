import { setAgentProductInSearch } from "@/agents/lib/agentDashboardRoute"
import { buildTraceDetailHref } from "@/agents/traces/sofaTraceTime"
import type { ImportJobSummary, VerifiedTrace } from "./types"

export function importedTraceTimeRange(
  item: Pick<VerifiedTrace, "navigation_from_ms" | "navigation_to_ms">
) {
  const { navigation_from_ms: from, navigation_to_ms: to } = item
  if (!Number.isSafeInteger(from) || !Number.isSafeInteger(to) || from >= to)
    return null
  const start = new Date(from)
  const end = new Date(to)
  if (!Number.isFinite(start.valueOf()) || !Number.isFinite(end.valueOf()))
    return null
  return { from: start.toISOString(), to: end.toISOString() }
}

export function buildImportedTraceHref(
  item: Pick<
    VerifiedTrace,
    "mapped_trace_id" | "navigation_from_ms" | "navigation_to_ms"
  >,
  job: Pick<
    ImportJobSummary,
    "space_uuid" | "target_agent_uuid" | "target_agent_product"
  >,
  fallbackProduct?: string
) {
  const product = job.target_agent_product || fallbackProduct
  const range = importedTraceTimeRange(item)
  if (
    !range ||
    !item.mapped_trace_id ||
    !job.space_uuid ||
    !job.target_agent_uuid ||
    !product
  )
    return null

  const search = new URLSearchParams({
    spaceId: job.space_uuid,
    source_system: "signoz",
  })
  const scoped = setAgentProductInSearch(search.toString(), product, {
    agentUuid: job.target_agent_uuid,
  })
  return buildTraceDetailHref(
    new URLSearchParams(scoped),
    item.mapped_trace_id,
    range
  )
}
