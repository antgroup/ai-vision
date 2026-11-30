import { setAgentProductInSearch } from "@/agents/lib/agentDashboardRoute"

export interface ExecutionScope {
  spaceId: string
  agentUuid: string
  agentProduct: string
}

function scopedSearch(scope: ExecutionScope, params: Record<string, string>) {
  const search = new URLSearchParams({ ...params, spaceId: scope.spaceId })
  return setAgentProductInSearch(search.toString(), scope.agentProduct, {
    agentUuid: scope.agentUuid,
  })
}

export function qualityResultsUrl(
  scope: ExecutionScope,
  job: string,
  task: string,
  detail?: string
) {
  return `/badcase?${scopedSearch(scope, { view: "overview", job, task, ...(detail && { detail }) })}`
}

export function originalTraceUrl(
  scope: ExecutionScope,
  task: string,
  traceId: string
) {
  return `/trace?${scopedSearch(scope, { diagnosis_task: task, traceId, source_system: "signoz" })}`
}
