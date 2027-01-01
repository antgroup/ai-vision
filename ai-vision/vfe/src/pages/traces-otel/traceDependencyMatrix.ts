import type { NativeTraceDetailResponse } from "@/components/traces-otel/types"
import { resolveMcpSpanInfo } from "../../labs/mcp/mcpSpanInfo.ts"

interface Call {
  service: string
  tool: string
  spanId: string
}

export function dependencyCalls(
  id: string,
  detail: NativeTraceDetailResponse
): Call[] {
  // 大纲、预览与不完整响应都不能证明一个依赖不存在。
  if (
    detail.traceId !== id ||
    detail.view ||
    detail.meta?.complete === false ||
    !detail.spans?.length ||
    (detail.meta?.expectedSpanCount !== undefined &&
      detail.meta.expectedSpanCount !== detail.spans.length)
  )
    throw new Error("Incomplete Trace")
  const seen = new Set<string>()
  const calls: Call[] = []
  for (const span of detail.spans) {
    if (
      span.trace_id !== id ||
      !span.span_id ||
      seen.has(span.span_id) ||
      span.contentUnavailableReason
    )
      throw new Error("Ambiguous span")
    seen.add(span.span_id)
    // 发现服务等请求不调用工具。未上报请求类型的旧版埋点仍按已有属性解析。
    const request = span.attributes?.["mcp.request_type"]
    const method = typeof request === "string" ? request.trim() : ""
    if (method && method !== "tools/call") continue
    const info = resolveMcpSpanInfo(span.attributes ?? {})
    if (!info) continue
    if (!info.serverId || !info.toolName)
      throw new Error("Incomplete MCP identity")
    // 仅保留导航所需的标识，避免在比较缓存中保存参数或调用结果。
    calls.push({
      service: info.serverId,
      tool: info.toolName,
      spanId: span.span_id,
    })
  }
  return calls
}

interface Dependency {
  key: string
  service: string
  tool: string
  total: number
  sources: Map<string, string[]>
}

function difference(current: number, baseline: number, knownService: boolean) {
  if (current === baseline) return null
  if (!current) return "missing"
  if (!baseline) return knownService ? "newTool" : "newService"
  return current > baseline ? "more" : "fewer"
}

export function dependencyMatrix(
  selected: readonly string[],
  results: ReadonlyMap<string, Call[]>,
  baseline: string
) {
  const ids = Array.from(new Set(selected))
  const loaded = ids.filter((id) => results.has(id))
  const hasBaseline = loaded.includes(baseline)
  const comparing = hasBaseline && loaded.length >= 2
  const services = new Set<string>()
  const paths = new Map<string, Dependency>()
  for (const id of loaded) {
    for (const { service, tool, spanId } of results.get(id)!) {
      if (id === baseline) services.add(service)
      // 服务和工具都允许点号，拼接后的显示文本不能作为身份。
      const key = JSON.stringify([service, tool])
      let path = paths.get(key)
      if (!path) {
        path = { key, service, tool, total: 0, sources: new Map() }
        paths.set(key, path)
      }
      const spans = path.sources.get(id) ?? []
      spans.push(spanId)
      path.sources.set(id, spans)
      path.total++
    }
  }
  const rows = Array.from(paths.values(), (path) => {
    const reference = path.sources.get(baseline)?.length ?? 0
    const cells = ids.map((id) => {
      if (!results.has(id)) return { id, spans: null, change: null }
      const spans = path.sources.get(id) ?? []
      const change = comparing
        ? difference(spans.length, reference, services.has(path.service))
        : null
      return { id, spans, change }
    })
    return {
      key: path.key,
      service: path.service,
      tool: path.tool,
      total: path.total,
      cells,
    }
  })
  return { loaded: loaded.length, hasBaseline, comparing, rows }
}
