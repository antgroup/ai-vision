import type { NativeTraceDetailResponse } from "@/components/traces-otel/types"
import { getNativeSpanScene } from "@/components/traces-otel/spanSearch"
import { resolveMcpSpanInfo } from "@/labs/mcp/mcpSpanInfo"

type Path = { server: string; tool: string }
type Dependencies = {
  scenes: Set<string>
  services: Set<string>
  paths: Map<string, Path & { calls: string[] }>
}

export type InsightScope = {
  spaceId: string
  agentUuid: string
  scene?: string
}

const MCP_DISCOVERY_METHODS = new Set([
  "initialize",
  "ping",
  "tools/list",
  "resources/list",
  "resources/templates/list",
  "prompts/list",
])

function isMcpDiscoverySpan(
  span: NativeTraceDetailResponse["spans"][number]
): boolean {
  const attrs = span.attributes ?? {}
  const candidate =
    (typeof attrs["mcp.method.name"] === "string" && attrs["mcp.method.name"]) ||
    (typeof attrs["mcp.method"] === "string" && attrs["mcp.method"]) ||
    (typeof attrs["rpc.method"] === "string" && attrs["rpc.method"]) ||
    (typeof attrs["gen_ai.operation.name"] === "string" &&
      attrs["gen_ai.operation.name"]) ||
    span.name ||
    ""
  const method = candidate.trim().toLowerCase()
  return (
    MCP_DISCOVERY_METHODS.has(method) ||
    method.startsWith("notifications/") ||
    /\b(?:tools|resources|prompts)\/list\b/.test(method)
  )
}

// Retain identifiers only. An incomplete trace cannot establish an absence.
export function projectDependencies(
  scope: InsightScope,
  traceId: string,
  detail: NativeTraceDetailResponse
): Dependencies | null {
  if (
    detail?.traceId !== traceId ||
    detail.view ||
    !Array.isArray(detail.spans) ||
    !detail.spans.length ||
    detail.meta?.complete === false ||
    (detail.meta?.expectedSpanCount !== undefined &&
      detail.meta.expectedSpanCount !== detail.spans.length)
  )
    return null

  const spans = new Set<string>()
  const scenes = new Set<string>()
  const services = new Set<string>()
  const paths: Dependencies["paths"] = new Map()
  for (const span of detail.spans) {
    const agent = span.resource?.["aivision.agent.id"]
    const space = span.resource?.["aivision.space.id"]
    if (
      span.trace_id !== traceId ||
      !span.span_id?.trim() ||
      spans.has(span.span_id) ||
      (agent !== undefined && agent !== scope.agentUuid) ||
      (space !== undefined && space !== scope.spaceId)
    )
      return null
    spans.add(span.span_id)
    const scene = getNativeSpanScene(span)
    if (scene) scenes.add(scene)
    const mcp = resolveMcpSpanInfo(span.attributes ?? {})
    if (!mcp) continue
    if (isMcpDiscoverySpan(span)) continue
    const server = mcp.serverId?.trim()
    const tool = mcp.toolName?.trim()
    if (!server || !tool) return null
    // Dots are legal in both names. Never split or group by display text.
    const key = JSON.stringify([server, tool])
    services.add(server)
    const current = paths.get(key)
    if (current) current.calls.push(span.span_id)
    else paths.set(key, { server, tool, calls: [span.span_id] })
  }
  if (scope.scene && scenes.size && !scenes.has(scope.scene)) return null
  return { scenes, services, paths }
}

type Change =
  | "newService"
  | "newTool"
  | "missingService"
  | "missingTool"
  | number
type Cell = { calls: string[]; change: Change }
interface Row extends Path {
  key: string
  total: number
  cells: (Cell | null)[]
}

export function compareDependencies(
  ids: string[],
  baseline: string,
  loaded: ReadonlyMap<string, Dependencies | null>
) {
  if (ids.length < 3 || ids.length > 5 || new Set(ids).size !== ids.length)
    throw new Error("Expected three to five distinct traces")
  const sample = ids.map((id) => loaded.get(id))
  const base = sample[ids.indexOf(baseline)]
  const columns = sample.filter((item): item is Dependencies => !!item)
  const coverage = columns.length
  const rows: Row[] = []
  // Manual selections can predate scene tags. Reject conflicting explicit
  // tags, including multi-scene traces with no shared scenario.
  const tagged = columns
    .map((item) => item.scenes)
    .filter((scenes) => scenes.size)
  if (
    tagged.length &&
    ![...tagged[0]].some((scene) => tagged.every((tags) => tags.has(scene)))
  )
    return { coverage, rows, pause: "sceneMismatch" as const }
  if (!base) return { coverage, rows, pause: "chooseBaseline" as const }

  const paths = new Map<string, Path>()
  for (const item of columns) {
    for (const [key, path] of item.paths) paths.set(key, path)
  }
  for (const [key, { server, tool }] of paths) {
    const original = base.paths.get(key)?.calls.length ?? 0
    let total = 0
    const cells = sample.map((item): Cell | null => {
      if (!item) return null
      const calls = item.paths.get(key)?.calls ?? []
      total += calls.length
      if (calls.length && !original)
        return {
          calls,
          change: base.services.has(server) ? "newTool" : "newService",
        }
      if (!calls.length && original)
        return {
          calls,
          change: item.services.has(server) ? "missingTool" : "missingService",
        }
      return { calls, change: calls.length - original }
    })
    rows.push({ key, server, tool, total, cells })
  }
  rows.sort(
    (a, b) =>
      b.total - a.total ||
      a.server.localeCompare(b.server) ||
      a.tool.localeCompare(b.tool)
  )
  return { coverage, rows, pause: null }
}
