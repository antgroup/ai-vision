import { resolveMcpSpanInfo } from "../../labs/mcp/mcpSpanInfo.ts"
import type { OTelSpan } from "../../components/traces-otel/types"

export const MIN_INSIGHTS_TRACES = 3
export const MAX_INSIGHTS_TRACES = 5

export type DependencyDiffKind =
  | "baseline"
  | "unchanged"
  | "extra-call"
  | "fewer-call"
  | "added-service"
  | "added-tool"
  | "missing-dependency"

export interface TraceDependencyCall {
  spanId: string
  service: string
  tool: string
  dependencyId: string
  dependencyKey: string
  name: string
  status: "ok" | "error" | "unknown"
}

export interface TraceDependencySummary {
  traceId: string
  state: "loaded" | "error"
  calls: TraceDependencyCall[]
  serviceCounts: Map<string, number>
  dependencyCounts: Map<string, number>
  spansByDependency: Map<string, TraceDependencyCall[]>
}

export interface DependencyCell {
  traceId: string
  count: number
  delta: number | null
  kind: DependencyDiffKind
  spans: TraceDependencyCall[]
}

export interface DependencyRow {
  dependencyId: string
  dependencyKey: string
  service: string
  tool: string
  totalCalls: number
  baselineCount: number | null
  cells: DependencyCell[]
}

export interface TraceInsightsComparison {
  status: "ready" | "baseline-missing" | "invalid-selection"
  selectedTraceIds: string[]
  loadedTraceIds: string[]
  failedTraceIds: string[]
  baselineTraceId: string | null
  coverage: { loaded: number; total: number }
  rows: DependencyRow[]
}

/** Deduplicate and clamp manual trace selection to 3–5 IDs, preserving order. */
export function parseInsightsSelection(
  rawTraces: string | null,
  rawBaseline: string | null
): { traceIds: string[]; baselineId: string | null } {
  const seen = new Set<string>()
  const traceIds: string[] = []
  for (const part of (rawTraces ?? "").split(",")) {
    const id = part.trim()
    if (!id || seen.has(id)) continue
    seen.add(id)
    traceIds.push(id)
    if (traceIds.length >= MAX_INSIGHTS_TRACES) break
  }
  const candidate = rawBaseline?.trim() || null
  const baselineId = candidate && seen.has(candidate) ? candidate : null
  return { traceIds, baselineId }
}

function normalizeStatus(span: OTelSpan): TraceDependencyCall["status"] {
  const code = String(span.status?.code ?? span.status_code ?? "").toUpperCase()
  if (code === "ERROR" || code === "2") return "error"
  if (code === "OK" || code === "1") return "ok"
  return "unknown"
}

/**
 * Extract MCP service and tool dependency calls for a single trace using the
 * same resolveMcpSpanInfo identity helper used by pairwise trace comparison.
 */
export function buildTraceDependencySummary(
  traceId: string,
  spans: OTelSpan[]
): TraceDependencySummary {
  const calls: TraceDependencyCall[] = []
  // Telemetry identifiers are ordinary strings, even for names such as
  // "constructor" or "__proto__". Maps keep them separate from inherited keys.
  const serviceCounts = new Map<string, number>()
  const dependencyCounts = new Map<string, number>()
  const spansByDependency = new Map<string, TraceDependencyCall[]>()
  for (const span of spans) {
    const attrs = span.attributes
    if (!attrs) continue
    const mcp = resolveMcpSpanInfo(attrs)
    if (!mcp) continue
    const service = (mcp.serverId || "unknown").trim()
    const tool = (mcp.toolName || span.name || "unknown").trim()
    // The dotted label is only for display: (a.b, c) and (a, b.c) are
    // different dependencies and must keep separate counts and source spans.
    const dependencyId = JSON.stringify([service, tool])
    const dependencyKey = `${service}.${tool}`
    const call: TraceDependencyCall = {
      spanId: span.span_id,
      service,
      tool,
      dependencyId,
      dependencyKey,
      name: span.name || dependencyKey,
      status: normalizeStatus(span),
    }
    calls.push(call)
    serviceCounts.set(service, (serviceCounts.get(service) ?? 0) + 1)
    dependencyCounts.set(
      dependencyId,
      (dependencyCounts.get(dependencyId) ?? 0) + 1
    )
    const dependencySpans = spansByDependency.get(dependencyId)
    if (dependencySpans) dependencySpans.push(call)
    else spansByDependency.set(dependencyId, [call])
  }
  return {
    traceId,
    state: "loaded",
    calls,
    serviceCounts,
    dependencyCounts,
    spansByDependency,
  }
}

/**
 * Compare service/tool dependencies across 3–5 manually selected traces against
 * one chosen baseline. Unselected traces are never passed or included.
 * Differences never infer retries or task success.
 */
export function compareTraceDependencies(
  selectedInputs: Array<
    TraceDependencySummary | { traceId: string; state: "error" }
  >,
  requestedBaselineId: string | null
): TraceInsightsComparison {
  const deduped: Array<
    TraceDependencySummary | { traceId: string; state: "error" }
  > = []
  const seen = new Set<string>()
  for (const item of selectedInputs) {
    if (!item.traceId || seen.has(item.traceId)) continue
    seen.add(item.traceId)
    deduped.push(item)
    if (deduped.length >= MAX_INSIGHTS_TRACES) break
  }

  const selectedTraceIds = deduped.map((item) => item.traceId)
  const loaded = deduped.filter(
    (item): item is TraceDependencySummary => item.state === "loaded"
  )
  const loadedById = new Map(loaded.map((item) => [item.traceId, item]))
  const failedTraceIds = deduped
    .filter((item) => item.state === "error")
    .map((item) => item.traceId)
  const coverage = { loaded: loaded.length, total: deduped.length }

  if (deduped.length < MIN_INSIGHTS_TRACES) {
    return {
      status: "invalid-selection",
      selectedTraceIds,
      loadedTraceIds: loaded.map((item) => item.traceId),
      failedTraceIds,
      baselineTraceId: null,
      coverage,
      rows: [],
    }
  }

  const baseline =
    requestedBaselineId && loadedById.has(requestedBaselineId)
      ? loadedById.get(requestedBaselineId)!
      : null

  const depMeta = new Map<
    string,
    { service: string; tool: string; dependencyKey: string }
  >()
  for (const trace of loaded) {
    for (const call of trace.calls) {
      if (!depMeta.has(call.dependencyId)) {
        depMeta.set(call.dependencyId, {
          service: call.service,
          tool: call.tool,
          dependencyKey: call.dependencyKey,
        })
      }
    }
  }

  const orderedDeps = Array.from(depMeta.entries()).sort(
    ([aId, a], [bId, b]) =>
      a.dependencyKey.localeCompare(b.dependencyKey) || aId.localeCompare(bId)
  )
  const rows: DependencyRow[] = orderedDeps.map(
    ([dependencyId, { service, tool, dependencyKey }]) => {
      const totalCalls = loaded.reduce(
        (sum, trace) => sum + (trace.dependencyCounts.get(dependencyId) ?? 0),
        0
      )
      const baselineCount = baseline
        ? (baseline.dependencyCounts.get(dependencyId) ?? 0)
        : null
      const baselineServiceCount = baseline
        ? (baseline.serviceCounts.get(service) ?? 0)
        : 0

      const cells: DependencyCell[] = loaded.map((trace) => {
        const count = trace.dependencyCounts.get(dependencyId) ?? 0
        const spans = trace.spansByDependency.get(dependencyId) ?? []
        if (!baseline) {
          return {
            traceId: trace.traceId,
            count,
            delta: null,
            kind: "unchanged",
            spans,
          }
        }
        if (trace.traceId === baseline.traceId) {
          return {
            traceId: trace.traceId,
            count,
            delta: 0,
            kind: "baseline",
            spans,
          }
        }
        const delta = count - (baselineCount ?? 0)
        let kind: DependencyDiffKind = "unchanged"
        if ((baselineCount ?? 0) === 0 && count > 0) {
          kind = baselineServiceCount === 0 ? "added-service" : "added-tool"
        } else if ((baselineCount ?? 0) > 0 && count === 0) {
          kind = "missing-dependency"
        } else if (delta > 0) {
          kind = "extra-call"
        } else if (delta < 0) {
          kind = "fewer-call"
        }
        return { traceId: trace.traceId, count, delta, kind, spans }
      })
      return {
        dependencyId,
        dependencyKey,
        service,
        tool,
        totalCalls,
        baselineCount,
        cells,
      }
    }
  )

  return {
    status: baseline ? "ready" : "baseline-missing",
    selectedTraceIds,
    loadedTraceIds: loaded.map((item) => item.traceId),
    failedTraceIds,
    baselineTraceId: baseline?.traceId ?? null,
    coverage,
    rows,
  }
}
