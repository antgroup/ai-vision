import type { NativeTraceDetailResponse } from "../../components/traces-otel/types"
import { resolveMcpSpanInfo } from "../../labs/mcp/mcpSpanInfo.ts"

interface ToolPath {
  serverId: string
  toolName: string
  spanIds: string[]
}

interface TraceDependencies {
  traceId: string
  services: Set<string>
  paths: Map<string, ToolPath>
}

/** Keep only identities and source locators. A failed read is never an empty run. */
export function collectTraceDependencies(
  traceId: string,
  detail: NativeTraceDetailResponse
): TraceDependencies {
  if (
    detail?.traceId !== traceId ||
    detail.view ||
    !Array.isArray(detail.spans) ||
    !detail.spans.length ||
    detail.meta?.complete === false ||
    (detail.meta?.expectedSpanCount !== undefined &&
      detail.meta.expectedSpanCount !== detail.spans.length)
  ) {
    throw new Error("Incomplete trace detail")
  }

  const services = new Set<string>()
  const paths = new Map<string, ToolPath>()
  const seen = new Set<string>()
  for (const span of detail.spans) {
    if (
      span.trace_id !== traceId ||
      typeof span.span_id !== "string" ||
      !span.span_id.trim() ||
      seen.has(span.span_id) ||
      span.contentUnavailableReason
    ) {
      throw new Error("Invalid trace span")
    }
    seen.add(span.span_id)
    const attrs = span.attributes
    if (!attrs) continue
    // Discovery and resource requests can name a server without invoking a tool.
    // Older tool instrumentation reports only the qualified name.
    const operation = attrs["mcp.request_type"]
    const requestType = typeof operation === "string" ? operation.trim() : ""
    if (requestType && requestType !== "tools/call") continue
    const info = resolveMcpSpanInfo(attrs)
    if (!info && requestType !== "tools/call") continue
    if (!info?.serverId || !info.toolName) {
      const outcome = attrs["pilot.tool.outcome"]
      if (outcome === "blocked" || outcome === "cancelled") continue
      throw new Error("Incomplete MCP tool call")
    }
    const { serverId, toolName } = info
    services.add(serverId)
    // Either identifier may contain dots. The display path is not a key.
    const key = JSON.stringify([serverId, toolName])
    const path = paths.get(key)
    if (path) path.spanIds.push(span.span_id)
    else paths.set(key, { serverId, toolName, spanIds: [span.span_id] })
  }
  return { traceId, services, paths }
}

function difference(
  baseline: TraceDependencies,
  current: TraceDependencies,
  serverId: string,
  before: number,
  after: number
) {
  if (before === after) return null
  if (!before)
    return baseline.services.has(serverId) ? "addedTool" : "addedService"
  if (!after)
    return current.services.has(serverId) ? "missingTool" : "missingService"
  return after - before
}

/** Preserve selection order, including unavailable columns and repeated span IDs across traces. */
export function compareTraceDependencies(
  selectedIds: readonly string[],
  results: readonly (TraceDependencies | undefined)[],
  baselineId: string
) {
  const traces = selectedIds.map((id) =>
    results.find((trace) => trace?.traceId === id)
  )
  const loaded = traces.filter((trace) => trace !== undefined)
  const baseline = loaded.find((trace) => trace.traceId === baselineId)
  if (!baseline) {
    return {
      loaded: loaded.length,
      issue: loaded.length ? "paused" : "noneLoaded",
      rows: [],
    }
  }
  if (loaded.length < 2) {
    return { loaded: loaded.length, issue: "insufficient", rows: [] }
  }

  const paths = new Map<string, ToolPath>()
  for (const trace of loaded) {
    for (const [key, path] of trace.paths) paths.set(key, path)
  }
  const rows = Array.from(paths, ([key, { serverId, toolName }]) => {
    const before = baseline.paths.get(key)?.spanIds.length ?? 0
    let calls = 0
    let traceCount = 0
    const cells = traces.map((trace) => {
      if (!trace) return null
      const spanIds = trace.paths.get(key)?.spanIds ?? []
      calls += spanIds.length
      if (spanIds.length) traceCount++
      return {
        spanIds,
        change: difference(baseline, trace, serverId, before, spanIds.length),
      }
    })
    return { key, serverId, toolName, calls, traceCount, cells }
  })

  return {
    loaded: loaded.length,
    issue: null,
    rows: rows.sort((a, b) => b.calls - a.calls),
  }
}
