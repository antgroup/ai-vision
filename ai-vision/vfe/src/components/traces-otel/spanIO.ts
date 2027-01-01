export interface SpanIOValue {
  value: unknown
  attributeKey: string
}

function parseJsonValue(value: unknown): unknown {
  if (typeof value !== "string") return value
  try {
    return JSON.parse(value)
  } catch {
    return value
  }
}

export function spanIOAttribute(
  attrs: Record<string, unknown>,
  attributeKey: string,
  { preserveValue = false }: { preserveValue?: boolean } = {}
): SpanIOValue | undefined {
  if (!Object.hasOwn(attrs, attributeKey) || attrs[attributeKey] === undefined)
    return undefined
  const value = attrs[attributeKey]
  return { value: preserveValue ? value : parseJsonValue(value), attributeKey }
}

/** The detail panel and process projection share the same original IO ownership. */
export function spanIO(
  attrs: Record<string, unknown>,
  field: "input" | "output",
  { preserveValue = false }: { preserveValue?: boolean } = {}
): SpanIOValue | undefined {
  const standard = `gen_ai.${field}.messages`
  const sources = parseJsonValue(attrs["aivision.normalization.sources"])
  const derived =
    sources !== null &&
    typeof sources === "object" &&
    !Array.isArray(sources) &&
    Object.hasOwn(sources, standard)
  // Explicit OTel wins; normalized messages defer to the original SDK payload.
  // Decode the selected transport envelope once without parsing nested content.
  if (!derived) {
    const explicit = spanIOAttribute(attrs, standard, { preserveValue })
    if (explicit) return explicit
  }
  const toolKey = `gen_ai.tool.call.${field === "input" ? "arguments" : "result"}`
  const key = [
    `langfuse.observation.${field}`,
    `${field}.value`,
    standard,
    toolKey,
    ...(field === "input" && attrs["mcp.method.name"] === "tools/call" ? ["mcp.parameters"] : []),
    `gen_ai.memory.${field}.messages`,
    `aivision.request.${field}`,
  ].find(
    (candidate) =>
      attrs[candidate] !== undefined &&
      (preserveValue ||
        attrs[candidate] !== null ||
        (candidate === toolKey && Object.hasOwn(attrs, toolKey)))
  )
  return key === undefined
    ? undefined
    : spanIOAttribute(attrs, key, { preserveValue })
}
