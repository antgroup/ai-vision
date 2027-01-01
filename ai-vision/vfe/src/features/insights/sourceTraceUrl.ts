import { buildAgentScopedUrl } from "@/agents/lib/agentDashboardRoute"
import { computeTraceDetailTimeWindow } from "@/agents/traces/sofaTraceTime"
import type { Scope, Trace } from "./api"

export function sourceTraceUrl(scope: Scope, row: Trace, spanId?: string) {
  const { from, to } = computeTraceDetailTimeWindow(row.start_ms, row.end_ms)
  return buildAgentScopedUrl(
    "/trace",
    scope.product,
    new URLSearchParams({
      traceId: row.trace_id,
      source_system: "native",
      trace_from: from,
      trace_to: to,
      ...(spanId ? { focus_span: spanId } : {}),
    }).toString(),
    scope.agent,
    scope.space
  )
}
