export const TRACE_FILE_TYPES = [
  "image",
  "audio",
  "video",
  "pdf",
  "markdown",
  "html",
  "powerpoint",
] as const

export const TRACE_ACTIVITY_TYPES = [
  "conversation",
  "mcp",
  "skill",
  "memory",
] as const

export const TRACE_CONTENT_TYPES = [
  ...TRACE_FILE_TYPES,
  ...TRACE_ACTIVITY_TYPES,
] as const

export type TraceContentType = (typeof TRACE_CONTENT_TYPES)[number]
export type TraceContentMode = "all" | "any"
export type TraceContentDirection = "any" | "input" | "output"

export interface TraceContentFilter {
  types: TraceContentType[]
  mode: TraceContentMode
  direction: TraceContentDirection
}

export interface TraceContentQuery {
  content_types?: string
  content_mode?: TraceContentMode
  content_direction?: TraceContentDirection
}

export const TRACE_CONTENT_PARAMS = [
  "content_types",
  "content_mode",
  "content_direction",
] as const

export function parseTraceContentFilter(
  params: URLSearchParams
): TraceContentFilter | undefined {
  const selected = new Set(params.get("content_types")?.split(","))
  const types = TRACE_CONTENT_TYPES.filter((type) => selected.has(type))
  const value = params.get("content_direction")
  const direction = value === "input" || value === "output" ? value : "any"
  if (!types.length && direction === "any") return undefined
  return {
    types,
    mode: params.get("content_mode") === "any" ? "any" : "all",
    direction,
  }
}

export function traceContentQuery(
  filter: TraceContentFilter | undefined
): TraceContentQuery {
  if (!filter || (!filter.types.length && filter.direction === "any")) {
    return {}
  }
  return {
    ...(filter.types.length ? { content_types: filter.types.join(",") } : {}),
    ...(filter.mode === "any" ? { content_mode: filter.mode } : {}),
    ...(filter.direction !== "any"
      ? { content_direction: filter.direction }
      : {}),
  }
}
