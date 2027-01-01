/**
 * Pure derivation of Architecture Insights: MCP service and tool calls
 * observed in 3–5 user-selected traces, compared against one baseline.
 * Per-trace recognition reuses the pair compare's `buildCompareSide`, so
 * decision, PowerContext SDK/HTTP and blocked or cancelled tool spans never
 * count. Counts describe observed calls only; nothing infers retries or task
 * outcomes. Unloaded traces stay unknown (null) and never imply a missing
 * dependency.
 */
import type { NativeTraceDetailResponse } from "@/components/traces-otel/types"
import type { MemorySemanticsByServer } from "@/labs/memory/memoryDisplay"
import { buildCompareSide } from "./traceCompareData"
import {
  INSIGHTS_MAX_TRACES,
  INSIGHTS_MIN_TRACES,
  uniqueTraceIds,
} from "./traceInsightsNavigation"

export type InsightsTraceInput =
  | { traceId: string; status: "loading" }
  | { traceId: string; status: "error"; incomplete?: boolean }
  | { traceId: string; status: "loaded"; detail: NativeTraceDetailResponse }

export interface InsightsCall {
  traceId: string
  spanId: string
  serviceId: string | null
  toolName: string
  toolKey: string
  category: "mcp" | "memory"
  status: "ok" | "error" | "unknown"
  offsetMs: number | null
  durationMs: number | null
  argsSummary: string
}

export type CellKind =
  | "baseline"
  | "unavailable"
  | "matched"
  | "count_increased"
  | "count_decreased"
  | "added_service"
  | "added_tool"
  | "missing_service"
  | "missing_tool"
  | "absent"
  | "paused"

export interface InsightsCell {
  traceId: string
  count: number | null
  delta: number | null
  kind: CellKind
  calls: InsightsCall[]
}

export interface InsightsToolRow {
  toolKey: string
  serviceId: string | null
  toolName: string
  displayPath: string
  category: "mcp" | "memory"
  totalCalls: number
  tracesUsing: number
  cells: InsightsCell[]
}

export interface InsightsServiceGroup {
  serviceId: string | null
  totalCalls: number
  tracesUsing: number
  addedVsBaseline: boolean
  tools: InsightsToolRow[]
}

export type InsightsPhase =
  | "invalid_selection"
  | "loading"
  | "all_failed"
  | "baseline_missing"
  | "ready_partial"
  | "ready_complete"

export interface InsightsTraceSummary {
  traceId: string
  slotLabel: string
  status: "loading" | "error" | "loaded"
  incomplete: boolean
  totalMcpCalls: number | null
}

export interface TraceInsightsModel {
  phase: InsightsPhase
  baselineMissingReason:
    | "not_specified"
    | "not_in_selection"
    | "load_failed"
    | null
  selectedTraceIds: string[]
  baselineTraceId: string | null
  coverage: { loaded: number; loading: number; total: number }
  traces: InsightsTraceSummary[]
  services: InsightsServiceGroup[]
  summary: {
    totalCalls: number
    services: number
    tools: number
    addedServices: number
    addedTools: number
    missingDependencies: number
    countChanges: number
  }
}

function traceCalls(
  traceId: string,
  side: ReturnType<typeof buildCompareSide>
): InsightsCall[] {
  return side.calls.flatMap((call) => {
    if (!call.mcp || (call.group !== "mcp" && call.group !== "memory"))
      return []
    const serviceId = call.mcp.serverId
    const toolName = call.mcp.toolName ?? call.tool
    return [
      {
        traceId,
        spanId: call.spanId,
        serviceId,
        toolName,
        toolKey: JSON.stringify([serviceId, toolName]),
        category: call.group,
        status: call.status,
        offsetMs: call.offsetMs,
        durationMs: call.durationMs,
        argsSummary: call.argsSummary,
      },
    ]
  })
}

function classify(
  b: number,
  c: number,
  serviceKnown: boolean,
  baselineServiceCalls: number,
  traceServiceCalls: number
): CellKind {
  if (b === 0 && c > 0)
    return serviceKnown && baselineServiceCalls === 0
      ? "added_service"
      : "added_tool"
  if (b > 0 && c === 0)
    return serviceKnown && traceServiceCalls === 0
      ? "missing_service"
      : "missing_tool"
  if (b === 0) return "absent"
  return c === b ? "matched" : c > b ? "count_increased" : "count_decreased"
}

export function buildTraceInsightsModel(input: {
  selectedTraceIds: string[]
  baselineTraceId: string | null
  traces: InsightsTraceInput[]
  declared: MemorySemanticsByServer
}): TraceInsightsModel {
  const selectedTraceIds = uniqueTraceIds(input.selectedTraceIds)
  const baselineTraceId = input.baselineTraceId
  const byId = new Map(input.traces.map((trace) => [trace.traceId, trace]))
  const statuses = selectedTraceIds.map((traceId): InsightsTraceInput => {
    const trace = byId.get(traceId)
    if (!trace) return { traceId, status: "loading" }
    if (trace.status !== "loaded") return trace
    const { traceId: returnedId, spans, meta, view } = trace.detail
    if (
      returnedId !== traceId ||
      !spans?.length ||
      spans.some((span) => span.trace_id !== traceId)
    )
      return { traceId, status: "error" }
    if (
      view ||
      meta?.complete === false ||
      (meta?.expectedSpanCount !== undefined &&
        meta.expectedSpanCount !== spans.length)
    )
      return { traceId, status: "error", incomplete: true }
    return trace
  })
  const coverage = {
    loaded: statuses.filter((trace) => trace.status === "loaded").length,
    loading: statuses.filter((trace) => trace.status === "loading").length,
    total: selectedTraceIds.length,
  }

  const baselineStatus = baselineTraceId
    ? statuses.find((trace) => trace.traceId === baselineTraceId)
    : undefined
  let phase: InsightsPhase
  let baselineMissingReason: TraceInsightsModel["baselineMissingReason"] = null
  if (
    selectedTraceIds.length < INSIGHTS_MIN_TRACES ||
    selectedTraceIds.length > INSIGHTS_MAX_TRACES
  )
    phase = "invalid_selection"
  else if (coverage.loading > 0) phase = "loading"
  else if (coverage.loaded === 0) phase = "all_failed"
  else if (!baselineTraceId) {
    phase = "baseline_missing"
    baselineMissingReason = "not_specified"
  } else if (!baselineStatus) {
    phase = "baseline_missing"
    baselineMissingReason = "not_in_selection"
  } else if (baselineStatus.status === "error") {
    phase = "baseline_missing"
    baselineMissingReason = "load_failed"
  } else
    phase =
      coverage.loaded === coverage.total ? "ready_complete" : "ready_partial"

  const showRows =
    phase === "baseline_missing" ||
    phase === "ready_partial" ||
    phase === "ready_complete"
  const ready = phase === "ready_partial" || phase === "ready_complete"

  const callsByTrace = new Map<string, InsightsCall[]>()
  const traces = statuses.map((trace, index): InsightsTraceSummary => {
    if (trace.status !== "loaded" || !showRows)
      return {
        traceId: trace.traceId,
        slotLabel: `T${index + 1}`,
        status: trace.status,
        incomplete: trace.status === "error" && !!trace.incomplete,
        totalMcpCalls: null,
      }
    const side = buildCompareSide(trace.detail, input.declared)
    const calls = traceCalls(trace.traceId, side)
    callsByTrace.set(trace.traceId, calls)
    return {
      traceId: trace.traceId,
      slotLabel: `T${index + 1}`,
      status: "loaded",
      incomplete: false,
      totalMcpCalls: calls.length,
    }
  })

  const allCalls = [...callsByTrace.values()].flat()
  const serviceCalls = (traceId: string, serviceId: string | null) =>
    callsByTrace.get(traceId)?.filter((call) => call.serviceId === serviceId)
      .length ?? 0
  const rowsByKey = new Map<string, InsightsCall[]>()
  for (const call of allCalls) {
    const list = rowsByKey.get(call.toolKey)
    if (list) list.push(call)
    else rowsByKey.set(call.toolKey, [call])
  }

  const rows: InsightsToolRow[] = [...rowsByKey.entries()].map(
    ([toolKey, calls]) => {
      const { serviceId, toolName } = calls[0]
      const baselineCount = ready
        ? calls.filter((call) => call.traceId === baselineTraceId).length
        : null
      const cells = selectedTraceIds.map((traceId): InsightsCell => {
        if (!callsByTrace.has(traceId))
          return {
            traceId,
            count: null,
            delta: null,
            kind: "unavailable",
            calls: [],
          }
        const own = calls
          .filter((call) => call.traceId === traceId)
          .sort((x, y) => (x.offsetMs ?? Infinity) - (y.offsetMs ?? Infinity))
        const count = own.length
        let kind: CellKind = "paused"
        let delta: number | null = null
        if (baselineCount !== null) {
          if (traceId === baselineTraceId) kind = "baseline"
          else {
            delta = count - baselineCount
            kind = classify(
              baselineCount,
              count,
              serviceId !== null,
              serviceCalls(baselineTraceId!, serviceId),
              serviceCalls(traceId, serviceId)
            )
          }
        }
        return { traceId, count, delta, kind, calls: own }
      })
      return {
        toolKey,
        serviceId,
        toolName,
        displayPath: serviceId ? `${serviceId}.${toolName}` : toolName,
        category: calls.some((call) => call.category === "memory")
          ? "memory"
          : "mcp",
        totalCalls: calls.length,
        tracesUsing: cells.filter((cell) => (cell.count ?? 0) > 0).length,
        cells,
      }
    }
  )
  rows.sort(
    (x, y) =>
      y.totalCalls - x.totalCalls || x.displayPath.localeCompare(y.displayPath)
  )

  const groupsByService = new Map<string | null, InsightsToolRow[]>()
  for (const row of rows) {
    const list = groupsByService.get(row.serviceId)
    if (list) list.push(row)
    else groupsByService.set(row.serviceId, [row])
  }
  const services: InsightsServiceGroup[] = [...groupsByService.entries()].map(
    ([serviceId, tools]) => ({
      serviceId,
      totalCalls: tools.reduce((sum, row) => sum + row.totalCalls, 0),
      tracesUsing: selectedTraceIds.filter(
        (traceId) => serviceCalls(traceId, serviceId) > 0
      ).length,
      addedVsBaseline: tools.some((row) =>
        row.cells.some((cell) => cell.kind === "added_service")
      ),
      tools,
    })
  )
  services.sort(
    (x, y) =>
      y.totalCalls - x.totalCalls ||
      (x.serviceId === null ? 1 : 0) - (y.serviceId === null ? 1 : 0) ||
      (x.serviceId ?? "").localeCompare(y.serviceId ?? "")
  )

  const rowsWith = (kinds: CellKind[]) =>
    rows.filter((row) => row.cells.some((cell) => kinds.includes(cell.kind)))
      .length
  return {
    phase,
    baselineMissingReason,
    selectedTraceIds,
    baselineTraceId,
    coverage,
    traces,
    services,
    summary: {
      totalCalls: allCalls.length,
      services: services.length,
      tools: rows.length,
      addedServices: services.filter((group) => group.addedVsBaseline).length,
      addedTools: rowsWith(["added_tool"]),
      missingDependencies: rowsWith(["missing_service", "missing_tool"]),
      countChanges: rowsWith(["count_increased", "count_decreased"]),
    },
  }
}
