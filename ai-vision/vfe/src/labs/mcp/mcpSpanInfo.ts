export interface McpSpanInfo {
  serverId: string | null
  toolName: string | null
  /** Tool description when the plugin reported one; the span card prefers the synced tools/list snapshot. */
  description: string | null
}

const MCP_RAW_NAME = /^mcp__(.+?)__(.+)$/

/**
 * Recognizes MCP tool spans from attributes the plugins emit; returns null for
 * non-MCP spans. Explicit server/namespace metadata takes precedence over the
 * raw `mcp__<server>__<tool>` and normalized `server.tool` fallbacks.
 */
export function resolveMcpSpanInfo(
  attrs: Record<string, unknown>
): McpSpanInfo | null {
  const text = (key: string) => {
    const value = attrs[key]
    return typeof value === "string" && value.trim() ? value.trim() : null
  }
  const outcome = text("pilot.tool.outcome")
  if (outcome === "blocked" || outcome === "cancelled") return null
  const rawName = text("agentic.tool.raw_name")
  const toolName = text("gen_ai.tool.name")
  const normalized = text("agentic.tool.name")
  const namespace = text("gen_ai.tool.namespace")
  const serverId =
    text("mcp.server_id") ??
    text("mcp.server.name") ??
    text("gen_ai.mcp.server.name")
  const explicitTool = text("mcp.tool_name")
  const isMcp =
    text("agentic.tool.type")?.toLowerCase() === "mcp" ||
    text("gen_ai.span.kind")?.toUpperCase() === "MCP" ||
    rawName?.startsWith("mcp__") === true ||
    toolName?.startsWith("mcp__") === true ||
    namespace?.startsWith("mcp__") === true ||
    Boolean(serverId && (explicitTool || toolName || normalized))
  if (!isMcp) return null
  const description = text("gen_ai.tool.description")
  for (const qualified of [rawName, toolName]) {
    const parsed = qualified ? MCP_RAW_NAME.exec(qualified) : null
    if (parsed) {
      return {
        serverId: parsed[1],
        toolName: parsed[2],
        description,
      }
    }
  }
  if (serverId) {
    const dot = normalized?.indexOf(".") ?? -1
    const server = serverId.replace(/^mcp__/, "")
    const tool = explicitTool ?? toolName ?? (dot > 0 ? normalized!.slice(dot + 1) : null)
    if (server && tool) {
      return { serverId: server, toolName: tool, description }
    }
  }
  if (namespace?.startsWith("mcp__")) {
    const tool = toolName ?? rawName ?? explicitTool
    if (namespace.slice(5) && tool) {
      return {
        serverId: namespace.slice(5),
        toolName: tool,
        description,
      }
    }
  }
  if (normalized) {
    const dot = normalized.indexOf(".")
    if (dot > 0 && dot < normalized.length - 1) {
      return {
        serverId: normalized.slice(0, dot),
        toolName: normalized.slice(dot + 1),
        description,
      }
    }
  }
  return { serverId: null, toolName: null, description }
}
