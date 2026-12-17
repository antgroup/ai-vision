function parseAttributeRecord(value: unknown): Record<string, unknown> {
  let parsed = value
  if (typeof value === "string" && value.length <= 4 * 1024 * 1024) {
    const text = value.trimStart()
    if (!text.startsWith("{")) return {}
    try {
      parsed = JSON.parse(text)
    } catch {
      return {}
    }
  }
  return parsed && typeof parsed === "object" && !Array.isArray(parsed)
    ? (parsed as Record<string, unknown>)
    : {}
}

/** Direct attributes take precedence over nested and flattened metadata. */
export function langfuseContentAttributes(record: { metadata?: unknown }) {
  const metadata = parseAttributeRecord(record.metadata)
  return {
    ...metadata,
    ...Object.fromEntries(
      Object.entries(metadata)
        .filter(([key]) => key.startsWith("attributes."))
        .map(([key, value]) => [key.slice("attributes.".length), value])
    ),
    ...parseAttributeRecord(metadata.attributes),
    ...parseAttributeRecord("attributes" in record && record.attributes),
  }
}
