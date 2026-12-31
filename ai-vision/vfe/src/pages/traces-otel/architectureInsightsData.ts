/**
 * Pure derivation of multi-trace MCP service & tool dependency insights
 * across 3-5 manually selected traces against a chosen baseline.
 *
 * Recognition reuses `resolveMcpSpanInfo` and `resolveDecisionSpanInfos`
 * (decision spans take precedence, matching `traceCompareData.ts`).
 *
 * Honest-reporting rules:
 * - Only traces in `selectedTraceIds` are included; unselected traces are excluded.
 * - Repeated calls to an existing baseline tool are distinguished from newly
 *   introduced services/tools without inferring retries or task success.
 * - Partial load failures report exact `loaded/total` coverage.
 * - A missing or failed baseline pauses comparison and exposes loaded traces
 *   so the user can pick a new baseline.
 */
import { resolveDecisionSpanInfos } from "@/components/labs/decision/decisionDisplay"
import { parseTimestampMs } from "@/components/traces-otel/format"
import { resolveToolSpanOutcome } from "@/components/traces-otel/spanContent"
import type {
  NativeTraceDetailResponse,
  OTelSpan,
} from "@/components/traces-otel/types"
import { mcpCallDurationMs, resolveMcpSpanInfo } from "@/labs/mcp/mcpDisplay"

export const ARCHITECTURE_INSIGHTS_MIN_TRACES = 3
export const ARCHITECTURE_INSIGHTS_MAX_TRACES = 5

export function isValidInsightsSelectionCount(count: number): boolean {
  return (
    count >= ARCHITECTURE_INSIGHTS_MIN_TRACES &&
    count <= ARCHITECTURE_INSIGHTS_MAX_TRACES
  )
}

export type ArchitectureInsightsTraceStatus = "loaded" | "error" | "loading"

export interface ArchitectureInsightsTraceInput {
  traceId: string
  label?: string | null
  status: ArchitectureInsightsTraceStatus
  detail?: NativeTraceDetailResponse | null
  errorMessage?: string | null
}

export function dependencyKey(service: string, tool: string): string {
  return JSON.stringify([service, tool])
}

export interface ArchitectureInsightsCallRef {
  traceId: string
  spanId: string
  /** Unambiguous tuple identity key for `(service, tool)`. */
  key: string
  service: string
  tool: string
  /** Canonical `<service>.<tool>` display path. */
  path: string
  spanName: string
  offsetMs: number | null
  durationMs: number | null
  status: "error" | "ok" | "unknown"
}

export type ArchitectureInsightsChangeKind =
  | "baseline"
  | "matched"
  | "absent"
  | "added_service"
  | "added_tool"
  | "repeated_call"
  | "missing_dependency"
  | "fewer_calls"

export type ArchitectureInsightsDiffKind = Exclude<
  ArchitectureInsightsChangeKind,
  "baseline" | "matched" | "absent"
>

export interface ArchitectureInsightsTraceCell {
  traceId: string
  count: number
  delta: number
  changeKind: ArchitectureInsightsChangeKind
  spans: ArchitectureInsightsCallRef[]
}

export interface ArchitectureInsightsPathRow {
  /** Unambiguous tuple identity key for `(service, tool)`. */
  key: string
  service: string
  tool: string
  path: string
  /** True when another distinct `(service, tool)` pair shares the same dotted `path`. */
  hasPathCollision: boolean
  totalCalls: number
  baselineCalls: number
  tracePresenceCount: number
  baselineStatus: "in_baseline" | "added_service" | "added_tool"
  addedInTraceIds: string[]
  repeatedInTraceIds: string[]
  missingInTraceIds: string[]
  fewerInTraceIds: string[]
  perTrace: ArchitectureInsightsTraceCell[]
}

export interface ArchitectureInsightsServiceRow {
  service: string
  totalCalls: number
  baselineCalls: number
  inBaseline: boolean
  addedInTraceIds: string[]
  missingInTraceIds: string[]
  tools: ArchitectureInsightsPathRow[]
}

export interface ArchitectureInsightsChange {
  id: string
  /** Unambiguous tuple identity key for `(service, tool)`. */
  key: string
  kind: ArchitectureInsightsDiffKind
  traceId: string
  service: string
  tool: string
  path: string
  hasPathCollision: boolean
  baselineCount: number
  traceCount: number
  delta: number
  /**
   * Spans behind this change: for `missing_dependency`, points to the
   * baseline trace's spans for this path; for all other kinds, points to
   * this trace's spans.
   */
  sourceSpans: ArchitectureInsightsCallRef[]
}

export interface ArchitectureInsightsTraceSummary {
  traceId: string
  label: string | null
  status: ArchitectureInsightsTraceStatus
  isBaseline: boolean
  totalMcpCalls: number
  uniqueServices: string[]
  errorMessage: string | null
}

export type ArchitectureInsightsComparisonState =
  | "loading"
  | "paused_missing_baseline"
  | "insufficient_peers"
  | "ready"

export type ArchitectureInsightsBaselineIssue =
  | "not_selected"
  | "not_in_selection"
  | "failed_to_load"
  | null

export interface ArchitectureInsightsModel {
  selectedTraceIds: string[]
  baselineTraceId: string | null
  comparisonState: ArchitectureInsightsComparisonState
  baselineIssue: ArchitectureInsightsBaselineIssue
  availableBaselineIds: string[]
  coverage: {
    loaded: number
    total: number
  }
  failedTraceIds: string[]
  loadingTraceIds: string[]
  traces: ArchitectureInsightsTraceSummary[]
  paths: ArchitectureInsightsPathRow[]
  services: ArchitectureInsightsServiceRow[]
  changes: ArchitectureInsightsChange[]
}

function spanStartMs(span: OTelSpan): number | null {
  return span.start_time_unix_nano
    ? parseTimestampMs(span.start_time_unix_nano)
    : null
}

function traceOriginMs(spans: OTelSpan[]): number | null {
  let min: number | null = null
  for (const span of spans) {
    const start = spanStartMs(span)
    if (start !== null && (min === null || start < min)) min = start
  }
  return min
}

function splitDotName(name: string): { service: string; tool: string } | null {
  const trimmed = name.trim()
  const dot = trimmed.indexOf(".")
  if (dot > 0 && dot < trimmed.length - 1) {
    return {
      service: trimmed.slice(0, dot),
      tool: trimmed.slice(dot + 1),
    }
  }
  return null
}

/** Extract MCP service/tool call references from a single loaded trace. */
export function extractTraceMcpCalls(
  detail: NativeTraceDetailResponse
): ArchitectureInsightsCallRef[] {
  const originMs = traceOriginMs(detail.spans)
  const calls: ArchitectureInsightsCallRef[] = []

  for (const span of detail.spans) {
    const attrs = span.attributes
    if (!attrs) continue
    // Preserve traceCompareData priority: decision spans are not MCP calls.
    if (resolveDecisionSpanInfos(attrs).length > 0) continue

    const mcp = resolveMcpSpanInfo(attrs)
    if (!mcp) continue

    const fallback = splitDotName(span.name)
    const service = mcp.serverId ?? fallback?.service ?? "unknown"
    const tool = mcp.toolName ?? fallback?.tool ?? span.name
    const path = `${service}.${tool}`

    const start = spanStartMs(span)
    calls.push({
      traceId: detail.traceId,
      spanId: span.span_id,
      key: dependencyKey(service, tool),
      service,
      tool,
      path,
      spanName: span.name,
      offsetMs: start !== null && originMs !== null ? start - originMs : null,
      durationMs: mcpCallDurationMs(span),
      status: resolveToolSpanOutcome(
        span,
        attrs["gen_ai.tool.call.result"] ?? attrs["langfuse.observation.output"]
      ),
    })
  }

  calls.sort((a, b) => {
    const offsetDiff = (a.offsetMs ?? Infinity) - (b.offsetMs ?? Infinity)
    if (offsetDiff !== 0) return offsetDiff
    return a.spanId.localeCompare(b.spanId)
  })

  return calls
}

const CHANGE_KIND_ORDER: Record<ArchitectureInsightsDiffKind, number> = {
  added_service: 0,
  added_tool: 1,
  missing_dependency: 2,
  repeated_call: 3,
  fewer_calls: 4,
}

export function buildArchitectureInsightsModel(params: {
  selectedTraceIds: readonly string[]
  traces: readonly ArchitectureInsightsTraceInput[]
  baselineTraceId: string | null
}): ArchitectureInsightsModel {
  // Deduplicate selected trace IDs while preserving user selection order.
  const selectedTraceIds: string[] = []
  const selectedSet = new Set<string>()
  for (const id of params.selectedTraceIds) {
    if (!id || selectedSet.has(id)) continue
    selectedSet.add(id)
    selectedTraceIds.push(id)
  }

  // Strictly index only traces that belong to selectedTraceIds (exclude unselected).
  const inputById = new Map<string, ArchitectureInsightsTraceInput>()
  for (const item of params.traces) {
    if (selectedSet.has(item.traceId) && !inputById.has(item.traceId)) {
      inputById.set(item.traceId, item)
    }
  }

  const callsByTrace = new Map<string, ArchitectureInsightsCallRef[]>()
  const loadedTraceIds: string[] = []
  const failedTraceIds: string[] = []
  const loadingTraceIds: string[] = []
  const traceSummaries: ArchitectureInsightsTraceSummary[] = []

  for (const traceId of selectedTraceIds) {
    const input = inputById.get(traceId)
    if (!input) {
      failedTraceIds.push(traceId)
      traceSummaries.push({
        traceId,
        label: null,
        status: "error",
        isBaseline: traceId === params.baselineTraceId,
        totalMcpCalls: 0,
        uniqueServices: [],
        errorMessage: null,
      })
      continue
    }

    if (input.status === "loading") {
      loadingTraceIds.push(traceId)
      traceSummaries.push({
        traceId,
        label: input.label ?? null,
        status: "loading",
        isBaseline: traceId === params.baselineTraceId,
        totalMcpCalls: 0,
        uniqueServices: [],
        errorMessage: null,
      })
      continue
    }

    if (input.status === "error" || !input.detail) {
      failedTraceIds.push(traceId)
      traceSummaries.push({
        traceId,
        label: input.label ?? null,
        status: "error",
        isBaseline: traceId === params.baselineTraceId,
        totalMcpCalls: 0,
        uniqueServices: [],
        errorMessage: input.errorMessage ?? null,
      })
      continue
    }

    const calls = extractTraceMcpCalls(input.detail)
    callsByTrace.set(traceId, calls)
    loadedTraceIds.push(traceId)
    traceSummaries.push({
      traceId,
      label: input.label ?? null,
      status: "loaded",
      isBaseline: traceId === params.baselineTraceId,
      totalMcpCalls: calls.length,
      uniqueServices: [...new Set(calls.map((c) => c.service))].sort(),
      errorMessage: null,
    })
  }

  const coverage = {
    loaded: loadedTraceIds.length,
    total: selectedTraceIds.length,
  }

  const baselineTraceId = params.baselineTraceId
  const baselineInput = baselineTraceId ? inputById.get(baselineTraceId) : null

  let comparisonState: ArchitectureInsightsComparisonState = "ready"
  let baselineIssue: ArchitectureInsightsBaselineIssue = null

  if (!baselineTraceId) {
    comparisonState = "paused_missing_baseline"
    baselineIssue = "not_selected"
  } else if (!selectedSet.has(baselineTraceId)) {
    comparisonState = "paused_missing_baseline"
    baselineIssue = "not_in_selection"
  } else if (baselineInput?.status === "loading") {
    comparisonState = "loading"
  } else if (!callsByTrace.has(baselineTraceId)) {
    comparisonState = "paused_missing_baseline"
    baselineIssue = "failed_to_load"
  } else if (loadedTraceIds.length < 2) {
    comparisonState =
      loadingTraceIds.length > 0 ? "loading" : "insufficient_peers"
  }

  if (comparisonState !== "ready" || !baselineTraceId) {
    return {
      selectedTraceIds,
      baselineTraceId,
      comparisonState,
      baselineIssue,
      availableBaselineIds: loadedTraceIds,
      coverage,
      failedTraceIds,
      loadingTraceIds,
      traces: traceSummaries,
      paths: [],
      services: [],
      changes: [],
    }
  }

  const baselineCalls = callsByTrace.get(baselineTraceId) ?? []
  const baselineServices = new Set(baselineCalls.map((c) => c.service))

  // Index calls by traceId -> tuple key -> call refs so dotted service/tool names never collide.
  const callsByTraceAndKey = new Map<
    string,
    Map<string, ArchitectureInsightsCallRef[]>
  >()
  const keyMeta = new Map<
    string,
    { service: string; tool: string; path: string }
  >()

  for (const traceId of loadedTraceIds) {
    const byKey = new Map<string, ArchitectureInsightsCallRef[]>()
    const traceCalls = callsByTrace.get(traceId) ?? []
    for (const call of traceCalls) {
      if (!keyMeta.has(call.key)) {
        keyMeta.set(call.key, {
          service: call.service,
          tool: call.tool,
          path: call.path,
        })
      }
      const list = byKey.get(call.key)
      if (list) list.push(call)
      else byKey.set(call.key, [call])
    }
    callsByTraceAndKey.set(traceId, byKey)
  }

  // Detect distinct (service, tool) tuples that share the same dotted display string.
  const dottedPathCounts = new Map<string, number>()
  for (const meta of keyMeta.values()) {
    dottedPathCounts.set(meta.path, (dottedPathCounts.get(meta.path) ?? 0) + 1)
  }

  const baselineByKey = callsByTraceAndKey.get(baselineTraceId) ?? new Map()
  const paths: ArchitectureInsightsPathRow[] = []
  const changes: ArchitectureInsightsChange[] = []

  for (const [key, meta] of keyMeta.entries()) {
    const baseSpans = baselineByKey.get(key) ?? []
    const baselineCount = baseSpans.length
    const hasPathCollision = (dottedPathCounts.get(meta.path) ?? 0) > 1
    const baselineStatus: ArchitectureInsightsPathRow["baselineStatus"] =
      baselineCount > 0
        ? "in_baseline"
        : baselineServices.has(meta.service)
          ? "added_tool"
          : "added_service"

    let totalCalls = 0
    let tracePresenceCount = 0
    const addedInTraceIds: string[] = []
    const repeatedInTraceIds: string[] = []
    const missingInTraceIds: string[] = []
    const fewerInTraceIds: string[] = []
    const perTrace: ArchitectureInsightsTraceCell[] = []

    for (const traceId of loadedTraceIds) {
      const spans = callsByTraceAndKey.get(traceId)?.get(key) ?? []
      const count = spans.length
      totalCalls += count
      if (count > 0) tracePresenceCount += 1

      const delta = count - baselineCount
      let changeKind: ArchitectureInsightsChangeKind

      if (traceId === baselineTraceId) {
        changeKind = "baseline"
      } else if (baselineCount === 0 && count > 0) {
        changeKind = baselineServices.has(meta.service)
          ? "added_tool"
          : "added_service"
        addedInTraceIds.push(traceId)
      } else if (baselineCount > 0 && count === 0) {
        changeKind = "missing_dependency"
        missingInTraceIds.push(traceId)
      } else if (baselineCount > 0 && count > baselineCount) {
        changeKind = "repeated_call"
        repeatedInTraceIds.push(traceId)
      } else if (baselineCount > 0 && count < baselineCount) {
        changeKind = "fewer_calls"
        fewerInTraceIds.push(traceId)
      } else if (baselineCount > 0 && count === baselineCount) {
        changeKind = "matched"
      } else {
        changeKind = "absent"
      }

      perTrace.push({
        traceId,
        count,
        delta,
        changeKind,
        spans,
      })

      if (
        changeKind !== "baseline" &&
        changeKind !== "matched" &&
        changeKind !== "absent"
      ) {
        changes.push({
          id: `${traceId}:${key}:${changeKind}`,
          key,
          kind: changeKind,
          traceId,
          service: meta.service,
          tool: meta.tool,
          path: meta.path,
          hasPathCollision,
          baselineCount,
          traceCount: count,
          delta,
          sourceSpans: changeKind === "missing_dependency" ? baseSpans : spans,
        })
      }
    }

    paths.push({
      key,
      service: meta.service,
      tool: meta.tool,
      path: meta.path,
      hasPathCollision,
      totalCalls,
      baselineCalls: baselineCount,
      tracePresenceCount,
      baselineStatus,
      addedInTraceIds,
      repeatedInTraceIds,
      missingInTraceIds,
      fewerInTraceIds,
      perTrace,
    })
  }

  paths.sort((a, b) => {
    if (b.totalCalls !== a.totalCalls) return b.totalCalls - a.totalCalls
    if (b.baselineCalls !== a.baselineCalls)
      return b.baselineCalls - a.baselineCalls
    const serviceDiff = a.service.localeCompare(b.service)
    if (serviceDiff !== 0) return serviceDiff
    return a.tool.localeCompare(b.tool)
  })

  changes.sort((a, b) => {
    const kindDiff = CHANGE_KIND_ORDER[a.kind] - CHANGE_KIND_ORDER[b.kind]
    if (kindDiff !== 0) return kindDiff
    const serviceDiff = a.service.localeCompare(b.service)
    if (serviceDiff !== 0) return serviceDiff
    const toolDiff = a.tool.localeCompare(b.tool)
    if (toolDiff !== 0) return toolDiff
    return a.traceId.localeCompare(b.traceId)
  })

  // Group paths by service for service-level summary.
  const serviceMap = new Map<string, ArchitectureInsightsPathRow[]>()
  for (const row of paths) {
    const list = serviceMap.get(row.service)
    if (list) list.push(row)
    else serviceMap.set(row.service, [row])
  }

  const services: ArchitectureInsightsServiceRow[] = [
    ...serviceMap.entries(),
  ].map(([service, tools]) => {
    const totalCalls = tools.reduce((sum, item) => sum + item.totalCalls, 0)
    const baselineCount = tools.reduce(
      (sum, item) => sum + item.baselineCalls,
      0
    )
    const inBaseline = baselineServices.has(service)
    const addedInTraceIds = inBaseline
      ? []
      : loadedTraceIds.filter((traceId) =>
          tools.some(
            (toolRow) =>
              (toolRow.perTrace.find((c) => c.traceId === traceId)?.count ??
                0) > 0
          )
        )
    const missingInTraceIds = inBaseline
      ? loadedTraceIds.filter(
          (traceId) =>
            traceId !== baselineTraceId &&
            tools.every(
              (toolRow) =>
                (toolRow.perTrace.find((c) => c.traceId === traceId)?.count ??
                  0) === 0
            )
        )
      : []

    return {
      service,
      totalCalls,
      baselineCalls: baselineCount,
      inBaseline,
      addedInTraceIds,
      missingInTraceIds,
      tools,
    }
  })

  services.sort((a, b) => {
    if (b.totalCalls !== a.totalCalls) return b.totalCalls - a.totalCalls
    return a.service.localeCompare(b.service)
  })

  return {
    selectedTraceIds,
    baselineTraceId,
    comparisonState,
    baselineIssue,
    availableBaselineIds: loadedTraceIds,
    coverage,
    failedTraceIds,
    loadingTraceIds,
    traces: traceSummaries,
    paths,
    services,
    changes,
  }
}
