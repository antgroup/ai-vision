import { setAgentProductInSearch } from "@/agents/lib/agentDashboardRoute"
import { buildCompareTraceHref } from "./useCompareTraceHref"

export const INSIGHTS_MIN_TRACES = 3
export const INSIGHTS_MAX_TRACES = 5

export function uniqueTraceIds(ids: string[]): string[] {
  return [...new Set(ids.map((id) => id.trim()).filter(Boolean))]
}

export function parseInsightsParams(params: URLSearchParams) {
  return {
    traceIds: uniqueTraceIds(params.getAll("trace")),
    baselineTraceId: params.get("baseline")?.trim() || null,
  }
}

export function withBaseline(params: URLSearchParams, traceId: string) {
  const next = new URLSearchParams(params)
  next.set("baseline", traceId)
  return next
}

/** Mirrors the pair-compare entry in NativeTracePage. */
export function buildInsightsHref({
  traceIds,
  searchParams,
  spaceId,
  from,
  to,
  agentProduct,
  agentUuid,
}: {
  traceIds: string[]
  searchParams: URLSearchParams
  spaceId: string
  from: string | null | undefined
  to: string | null | undefined
  agentProduct: string
  agentUuid?: string | null
}): {
  to: string
  state: { fromTraceList: true; implicitSpaceReturnSearch?: string }
} {
  const params = new URLSearchParams()
  for (const traceId of traceIds) params.append("trace", traceId)
  params.set("source_system", "signoz")
  // Personal Spaces omit spaceId from the canonical URL.
  if (searchParams.has("spaceId")) params.set("spaceId", spaceId)
  const implicitSpaceReturn = params.has("spaceId")
    ? null
    : new URLSearchParams(searchParams)
  implicitSpaceReturn?.set("spaceId", spaceId)
  if (from) params.set("from", from)
  if (to) params.set("to", to)
  return {
    to: `/trace/insights?${setAgentProductInSearch(
      params.toString(),
      agentProduct,
      { agentUuid }
    )}`,
    state: implicitSpaceReturn
      ? {
          fromTraceList: true,
          implicitSpaceReturnSearch: implicitSpaceReturn.toString(),
        }
      : { fromTraceList: true },
  }
}

export function buildInsightsSourceTraceHref(
  searchParams: URLSearchParams,
  from: string,
  to: string,
  traceId: string,
  spanId?: string
) {
  const params = new URLSearchParams(searchParams)
  params.delete("trace")
  params.delete("baseline")
  return buildCompareTraceHref(params, from, to, traceId, spanId)
}
