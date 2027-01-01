import type { NativeTraceDetailResponse } from "@/components/traces-otel/types"
import { chronological } from "../../components/traces-otel/format.ts"
import { resolveMcpSpanInfo } from "../../labs/mcp/mcpSpanInfo.ts"
import { hasPrivacyMarker } from "../../labs/privacy/privacyMarkers.ts"

export const MIN_INSIGHT_TRACES = 3
export const MAX_INSIGHT_TRACES = 5

export interface DependencyCall {
  service: string
  tool: string
  spanId: string
  startedAt?: string
}

export interface TraceDependencies {
  /** Identified MCP tool calls in start order. */
  calls: DependencyCall[]
  /** Observed MCP calls whose service or tool is missing or masked. */
  unidentified: number
}

export type DependencyChange =
  | "addedService"
  | "addedTool"
  | "missingService"
  | "missingTool"
  | "moreCalls"
  | "fewerCalls"

export interface DependencyRow {
  key: string
  service: string
  tool: string
  /** Calls across the loaded traces. */
  total: number
  /** Loaded traces that call this tool at least once. */
  traceCount: number
  calls: Map<string, DependencyCall[]>
  /** Differences from the baseline. Empty while comparison is paused. */
  changes: Map<string, { kind: DependencyChange; calls: number }>
}

/** Discovery requests such as tools/list are MCP traffic, not tool calls. */
function isToolCall(attrs: Record<string, unknown>): boolean {
  const method = [attrs["mcp.request_type"], attrs["mcp.method.name"]].find(
    (value): value is string => typeof value === "string" && !!value.trim()
  )
  return !method || method.trim().toLowerCase() === "tools/call"
}

/** Different masked names look alike, so a mask is never an identity. */
function readableName(name: string | null): name is string {
  return !!name && !hasPrivacyMarker(name) && !/^\*+$/.test(name)
}

/**
 * Keeps only what a comparison needs from a full trace. Throws when the
 * response cannot prove which calls are absent, so that a partial read never
 * shows up as a missing dependency.
 */
export function readTraceDependencies(
  traceId: string,
  detail: NativeTraceDetailResponse | null | undefined
): TraceDependencies {
  if (
    detail?.traceId !== traceId ||
    detail.view ||
    detail.meta?.complete === false ||
    !detail.spans?.length ||
    detail.spans.some((span) => span.contentUnavailableReason)
  )
    throw new Error("Trace detail is unavailable or incomplete")

  const calls: DependencyCall[] = []
  let unidentified = 0
  for (const { item: span } of chronological(
    detail.spans,
    (span) => span.start_time_unix_nano
  )) {
    const attrs = span.attributes
    if (!attrs || !isToolCall(attrs)) continue
    const info = resolveMcpSpanInfo(attrs)
    if (!info) continue
    if (!readableName(info.serverId) || !readableName(info.toolName)) {
      unidentified++
      continue
    }
    calls.push({
      service: info.serverId,
      tool: info.toolName,
      spanId: span.span_id,
      startedAt: span.start_time_unix_nano,
    })
  }
  return { calls, unidentified }
}

function dependencyChange(
  count: number,
  baselineCount: number,
  traceHasService: boolean,
  baselineHasService: boolean
): DependencyChange | null {
  if (count === baselineCount) return null
  if (!baselineCount) return baselineHasService ? "addedTool" : "addedService"
  if (!count) return traceHasService ? "missingTool" : "missingService"
  return count > baselineCount ? "moreCalls" : "fewerCalls"
}

/** Rows keep the same order for every baseline. */
export function compareTraceDependencies(
  loaded: ReadonlyMap<string, TraceDependencies>,
  baselineId: string
): { comparing: boolean; rows: DependencyRow[] } {
  const rows = new Map<string, DependencyRow>()
  const services = new Map<string, Set<string>>()
  for (const [traceId, { calls }] of loaded) {
    services.set(traceId, new Set(calls.map((call) => call.service)))
    for (const call of calls) {
      // Both names may contain dots, so a joined label is not an identity.
      const key = JSON.stringify([call.service, call.tool])
      let row = rows.get(key)
      if (!row) {
        row = {
          key,
          service: call.service,
          tool: call.tool,
          total: 0,
          traceCount: 0,
          calls: new Map(),
          changes: new Map(),
        }
        rows.set(key, row)
      }
      const traceCalls = row.calls.get(traceId)
      if (traceCalls) traceCalls.push(call)
      else {
        row.calls.set(traceId, [call])
        row.traceCount++
      }
      row.total++
    }
  }

  const baselineServices = services.get(baselineId)
  const comparing = !!baselineServices && loaded.size > 1
  if (comparing) {
    for (const row of rows.values()) {
      const baselineCount = row.calls.get(baselineId)?.length ?? 0
      for (const [traceId, traceServices] of services) {
        const count = row.calls.get(traceId)?.length ?? 0
        const kind = dependencyChange(
          count,
          baselineCount,
          traceServices.has(row.service),
          baselineServices.has(row.service)
        )
        if (kind)
          row.changes.set(traceId, {
            kind,
            calls: Math.abs(count - baselineCount),
          })
      }
    }
  }
  return {
    comparing,
    rows: [...rows.values()].sort(
      (a, b) =>
        a.service.localeCompare(b.service) || a.tool.localeCompare(b.tool)
    ),
  }
}
