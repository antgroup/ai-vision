import type { SourceNamespace } from "./types"

export async function deriveMappedSessionId(
  namespace: SourceNamespace,
  rawSessionId: string
) {
  if (rawSessionId.length === 0) throw new TypeError("Empty source Session ID")

  // Keep the domain and field order in sync with TelemetryIdMapper.map_session_id.
  const fields = [
    "aivision-telemetry-import:v1:session",
    namespace.source_type,
    namespace.canonical_source_origin,
    namespace.source_project_id,
    namespace.target_agent_uuid,
    rawSessionId,
  ]
  const encoder = new TextEncoder()
  const bytes = fields.map((field) => {
    // TextEncoder substitutes lone surrogates; Python's strict UTF-8 rejects them.
    if (typeof field !== "string" || /\p{Surrogate}/u.test(field))
      throw new TypeError("Invalid UTF-8 field")
    return encoder.encode(field)
  })
  const frame = new Uint8Array(
    bytes.reduce((length, field) => length + 4 + field.byteLength, 0)
  )
  const lengths = new DataView(frame.buffer)
  let offset = 0
  for (const field of bytes) {
    lengths.setUint32(offset, field.byteLength, false)
    frame.set(field, offset + 4)
    offset += 4 + field.byteLength
  }

  // Plain HTTP origins lack SubtleCrypto. Keep the raw ID local in both cases.
  const subtle = globalThis.crypto?.subtle
  const digest = subtle
    ? new Uint8Array(await subtle.digest("SHA-256", frame))
    : (await import("@noble/hashes/sha2.js")).sha256(frame)
  const hex = Array.from(digest, (byte) =>
    byte.toString(16).padStart(2, "0")
  ).join("")
  return `imp1-${hex}`
}
