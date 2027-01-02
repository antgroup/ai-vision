/**
 * Pure multi-trace MCP service dependency aggregation and baseline diff model
 * for Architecture Insights. Span service/tool identity comes only from
 * `buildCompareSideModel` in `./traceCompareData`.
 *
 * Honest degradation: only selected traces are aggregated; failed traces stay
 * unavailable (`null`), never zero; a failed baseline pauses comparison until
 * the user picks a loaded one; differences report observed counts only, never
 * retries or task success. Ties break with locale-independent ordinal order.
 */
import type { NativeTraceDetailResponse } from "@/components/traces-otel/types"
import type { MemorySemanticsByServer } from "@/labs/memory/memoryDisplay"
import {
  buildCompareSideModel,
  type CompareEnhancedCall,
  type CompareSideModel,
} from "./traceCompareData"

export const MIN_INSIGHTS_TRACES = 3
export const MAX_INSIGHTS_TRACES = 5

export function compareOrdinal(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0
}

export function shortTraceId(traceId: string): string {
  return traceId.length > 16
    ? `${traceId.slice(0, 8)}…${traceId.slice(-6)}`
    : traceId
}

/** Trimmed, non-empty, first-occurrence-ordered trace IDs. */
function uniqueIds(rawIds: Iterable<string>): string[] {
  return [...new Set([...rawIds].map((id) => id.trim()).filter(Boolean))]
}

export interface InsightsSelection {
  traceIds: string[]
  baselineTraceId: string
  isValid: boolean
}

export function parseInsightsSelection(
  searchParams: URLSearchParams
): InsightsSelection {
  const traceIds = uniqueIds(searchParams.getAll("trace"))
  const requested = searchParams.get("baseline")?.trim() ?? ""
  return {
    traceIds,
    baselineTraceId: traceIds.includes(requested)
      ? requested
      : (traceIds[0] ?? ""),
    isValid:
      traceIds.length >= MIN_INSIGHTS_TRACES &&
      traceIds.length <= MAX_INSIGHTS_TRACES,
  }
}

export type TraceInsightsSpanRef = Pick<
  CompareEnhancedCall,
  "spanId" | "status" | "durationMs" | "offsetMs" | "argsSummary"
> & { traceId: string }

export type TraceInsightsCellChange =
  | "baseline"
  | "unchanged"
  | "extra_calls"
  | "fewer_calls"
  | "missing"
  | "added_service"
  | "added_tool"
  | "absent"
  | "unavailable"

export interface TraceInsightsTraceCell {
  traceId: string
  loaded: boolean
  count: number | null
  delta: number | null
  change: TraceInsightsCellChange
  spans: TraceInsightsSpanRef[]
}

export type TraceInsightsRowChange =
  | "added_service"
  | "added_tool"
  | "extra_calls"
  | "missing"
  | "fewer_calls"
  | "mixed"
  | "unchanged"

export interface TraceInsightsToolRow {
  key: string
  serviceId: string | null
  path: string
  serviceInBaseline: boolean
  baselineCalls: number
  totalCalls: number
  tracesWithCalls: number
  extraCallsTotal: number
  extraCallTraceIds: string[]
  fewerCallTraceIds: string[]
  missingTraceIds: string[]
  addedTraceIds: string[]
  change: TraceInsightsRowChange
  cells: Record<string, TraceInsightsTraceCell>
  spans: TraceInsightsSpanRef[]
}

export interface TraceInsightsTraceSummary {
  traceId: string
  status: "loaded" | "failed"
  isBaseline: boolean
  task: string | null
  wallMs: number | null
  dependencyCallCount: number | null
  serviceCount: number | null
}

export interface TraceInsightsCoverage {
  loaded: number
  total: number
  isPartial: boolean
  loadedTraceIds: string[]
  failedTraceIds: string[]
}

export interface TraceInsightsTotals {
  totalCalls: number
  serviceCount: number
  newServiceCount: number
  extraCallToolCount: number
  missingToolCount: number
}

export type TraceInsightsModel = {
  coverage: TraceInsightsCoverage
  baselineTraceId: string
  traces: TraceInsightsTraceSummary[]
} & (
  | { status: "all_failed" }
  | { status: "baseline_missing"; availableBaselineIds: string[] }
  | {
      status: "ready"
      orderedTraceIds: string[]
      rows: TraceInsightsToolRow[]
      totals: TraceInsightsTotals
    }
)

interface ProjectedCall {
  key: string
  serviceId: string | null
  path: string
  span: TraceInsightsSpanRef
}

interface LoadedTrace {
  side: CompareSideModel
  calls: ProjectedCall[]
}

function projectCall(
  traceId: string,
  call: CompareEnhancedCall
): ProjectedCall | null {
  if (!call.mcpIdentity) return null
  if (call.group !== "mcp" && call.group !== "memory") return null
  const serviceId = call.mcpIdentity.serverId
  const toolName =
    call.mcpIdentity.toolName ?? (serviceId ? null : call.tool || null)
  const path =
    serviceId && toolName
      ? `${serviceId}.${toolName}`
      : (serviceId ?? toolName ?? call.tool)
  const { spanId, status, durationMs, offsetMs, argsSummary } = call
  return {
    key: JSON.stringify([serviceId ?? "", toolName ?? path]),
    serviceId,
    path,
    span: { traceId, spanId, status, durationMs, offsetMs, argsSummary },
  }
}

function namedServices(items: { serviceId: string | null }[]): Set<string> {
  return new Set(items.flatMap(({ serviceId }) => serviceId ?? []))
}

function compareSpans(
  left: TraceInsightsSpanRef,
  right: TraceInsightsSpanRef
): number {
  const leftOffset = left.offsetMs ?? Infinity
  const rightOffset = right.offsetMs ?? Infinity
  if (leftOffset !== rightOffset) return leftOffset - rightOffset
  return compareOrdinal(left.spanId, right.spanId)
}

/** `count` is null for an unloaded trace. */
function classifyCell(
  count: number | null,
  baselineCalls: number,
  isBaseline: boolean,
  serviceIsNew: boolean
): TraceInsightsCellChange {
  if (count === null) return "unavailable"
  if (isBaseline) return "baseline"
  if (baselineCalls > 0) {
    if (count === 0) return "missing"
    if (count > baselineCalls) return "extra_calls"
    return count < baselineCalls ? "fewer_calls" : "unchanged"
  }
  if (count === 0) return "absent"
  return serviceIsNew ? "added_service" : "added_tool"
}

type RowDiff = Pick<
  TraceInsightsToolRow,
  | "baselineCalls"
  | "extraCallTraceIds"
  | "missingTraceIds"
  | "fewerCallTraceIds"
>

function classifyRow(
  diff: RowDiff,
  serviceIsNew: boolean
): TraceInsightsRowChange {
  if (diff.baselineCalls === 0) {
    return serviceIsNew ? "added_service" : "added_tool"
  }
  const kinds = (
    [
      ["extra_calls", diff.extraCallTraceIds],
      ["missing", diff.missingTraceIds],
      ["fewer_calls", diff.fewerCallTraceIds],
    ] as const
  ).filter(([, traceIds]) => traceIds.length > 0)
  if (kinds.length > 1) return "mixed"
  return kinds[0]?.[0] ?? "unchanged"
}

interface CallGroup {
  call: ProjectedCall
  spansByTrace: Map<string, TraceInsightsSpanRef[]>
}

function groupCalls(loaded: Map<string, LoadedTrace>): CallGroup[] {
  const groups = new Map<string, CallGroup>()
  for (const [traceId, { calls }] of loaded) {
    for (const call of calls) {
      const group = groups.get(call.key) ?? { call, spansByTrace: new Map() }
      groups.set(call.key, group)
      const spans = group.spansByTrace.get(traceId) ?? []
      group.spansByTrace.set(traceId, [...spans, call.span])
    }
  }
  return [...groups.values()]
}

interface RowContext {
  baseline: string
  orderedTraceIds: string[]
  loaded: Map<string, LoadedTrace>
  baselineServices: Set<string>
}

function buildRow(
  { call, spansByTrace }: CallGroup,
  { baseline, orderedTraceIds, loaded, baselineServices }: RowContext
): TraceInsightsToolRow {
  const baselineCalls = spansByTrace.get(baseline)?.length ?? 0
  const serviceInBaseline =
    call.serviceId !== null && baselineServices.has(call.serviceId)
  const serviceIsNew = call.serviceId !== null && !serviceInBaseline
  const cellList = orderedTraceIds.map((traceId): TraceInsightsTraceCell => {
    const spans = [...(spansByTrace.get(traceId) ?? [])].sort(compareSpans)
    const count = loaded.has(traceId) ? spans.length : null
    const isBaseline = traceId === baseline
    return {
      traceId,
      loaded: count !== null,
      count,
      delta: count === null ? null : count - baselineCalls,
      change: classifyCell(count, baselineCalls, isBaseline, serviceIsNew),
      spans,
    }
  })
  const loadedCells = cellList.filter((cell) => cell.loaded)
  const idsWith = (...changes: TraceInsightsCellChange[]) =>
    loadedCells
      .filter((cell) => changes.includes(cell.change))
      .map((cell) => cell.traceId)
  const extraCells = loadedCells.filter((c) => c.change === "extra_calls")
  const diff: RowDiff = {
    baselineCalls,
    extraCallTraceIds: idsWith("extra_calls"),
    missingTraceIds: idsWith("missing"),
    fewerCallTraceIds: idsWith("fewer_calls"),
  }
  return {
    ...diff,
    key: call.key,
    serviceId: call.serviceId,
    path: call.path,
    serviceInBaseline,
    totalCalls: loadedCells.reduce((sum, cell) => sum + (cell.count ?? 0), 0),
    tracesWithCalls: loadedCells.filter((cell) => cell.spans.length > 0).length,
    extraCallsTotal: extraCells.reduce((sum, c) => sum + (c.delta ?? 0), 0),
    addedTraceIds: idsWith("added_service", "added_tool"),
    change: classifyRow(diff, serviceIsNew),
    cells: Object.fromEntries(cellList.map((cell) => [cell.traceId, cell])),
    spans: loadedCells.flatMap((cell) => cell.spans),
  }
}

function summarizeTrace(
  traceId: string,
  isBaseline: boolean,
  trace: LoadedTrace | undefined
): TraceInsightsTraceSummary {
  return {
    traceId,
    status: trace ? "loaded" : "failed",
    isBaseline,
    task: trace?.side.task ?? null,
    wallMs: trace?.side.wallMs ?? null,
    dependencyCallCount: trace?.calls.length ?? null,
    serviceCount: trace ? namedServices(trace.calls).size : null,
  }
}

function buildReadyRows(context: RowContext) {
  const rows = groupCalls(context.loaded).map((group) =>
    buildRow(group, context)
  )
  rows.sort(
    (left, right) =>
      right.totalCalls - left.totalCalls ||
      compareOrdinal(left.path, right.path) ||
      compareOrdinal(left.key, right.key)
  )
  const services = [...namedServices(rows)]
  const totals: TraceInsightsTotals = {
    totalCalls: rows.reduce((sum, row) => sum + row.totalCalls, 0),
    serviceCount: services.length,
    newServiceCount: services.filter((id) => !context.baselineServices.has(id))
      .length,
    extraCallToolCount: rows.filter((row) => row.extraCallTraceIds.length)
      .length,
    missingToolCount: rows.filter((row) => row.missingTraceIds.length).length,
  }
  return { rows, totals }
}

export interface BuildTraceInsightsInput {
  selectedTraceIds: readonly string[]
  baselineTraceId: string
  detailsByTraceId: ReadonlyMap<string, NativeTraceDetailResponse>
  declared?: MemorySemanticsByServer
}

export function buildTraceInsightsModel({
  selectedTraceIds,
  baselineTraceId,
  detailsByTraceId,
  declared = {},
}: BuildTraceInsightsInput): TraceInsightsModel {
  const traceIds = uniqueIds(selectedTraceIds)
  const baseline = traceIds.includes(baselineTraceId)
    ? baselineTraceId
    : (traceIds[0] ?? "")
  const loaded = new Map<string, LoadedTrace>()
  for (const traceId of traceIds) {
    const detail = detailsByTraceId.get(traceId)
    if (!detail) continue
    const side = buildCompareSideModel(detail, declared)
    const calls = side.calls.flatMap((call) => projectCall(traceId, call) ?? [])
    loaded.set(traceId, { side, calls })
  }
  const loadedTraceIds = [...loaded.keys()]
  const base = {
    baselineTraceId: baseline,
    coverage: {
      loaded: loadedTraceIds.length,
      total: traceIds.length,
      isPartial: loadedTraceIds.length < traceIds.length,
      loadedTraceIds,
      failedTraceIds: traceIds.filter((id) => !loaded.has(id)),
    },
    traces: traceIds.map((id) =>
      summarizeTrace(id, id === baseline, loaded.get(id))
    ),
  }
  if (loaded.size === 0) return { ...base, status: "all_failed" }
  const baselineTrace = loaded.get(baseline)
  if (!baselineTrace) {
    return {
      ...base,
      status: "baseline_missing",
      availableBaselineIds: loadedTraceIds,
    }
  }
  const orderedTraceIds = [
    baseline,
    ...traceIds.filter((id) => id !== baseline),
  ]
  const baselineServices = namedServices(baselineTrace.calls)
  const { rows, totals } = buildReadyRows({
    baseline,
    orderedTraceIds,
    loaded,
    baselineServices,
  })
  return { ...base, status: "ready", orderedTraceIds, rows, totals }
}
