export type TraceSource = "signoz" | "langfuse"

// Provider keys stay internal. Accept old bookmarks as well as the public name.
export function traceSourceFromLink(source: string | null) {
  return source === "native" ? "signoz" : source
}

export function setTraceLinkSource(
  params: URLSearchParams,
  source = params.get("source_system")
) {
  if (source)
    params.set("source_system", source === "signoz" ? "native" : source)
}

export function resolveTraceSource(
  config:
    | { traceSources?: string[]; defaultSource?: string | null }
    | undefined,
  contextKey: string,
  override: { contextKey: string; source: TraceSource } | null = null,
  requestedSource: string | null = null
): TraceSource | null {
  const sources = config?.traceSources ?? []
  if (requestedSource !== null) {
    // An unavailable explicit source must fail closed.
    const source = traceSourceFromLink(requestedSource)
    return (source === "signoz" || source === "langfuse") &&
      sources.includes(source)
      ? source
      : null
  }
  if (
    override?.contextKey === contextKey &&
    sources.includes(override.source)
  ) {
    return override.source
  }
  const preferred = config?.defaultSource
  if (
    (preferred === "signoz" || preferred === "langfuse") &&
    sources.includes(preferred)
  ) {
    return preferred
  }
  if (sources.includes("signoz")) return "signoz"
  if (sources.includes("langfuse")) return "langfuse"
  return null
}
