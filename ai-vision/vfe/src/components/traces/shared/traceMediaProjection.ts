import { hasPrivacyMarker } from "@/labs/privacy/privacyMarkers"
import { traceRecordedTextPart } from "./traceCodeTextParts"
import {
  tracePreviewFileName,
  traceRecordedFileName,
} from "./tracePreviewFileName"

export type TraceMediaPart =
  | { kind: "text"; text: string }
  | {
      kind: "media"
      mime: string
      source: string
      sha256?: string
      fileName?: string
    }
  | { kind: "unknown"; value: unknown }
  | {
      kind: "invalid"
      reason:
        | "filtered"
        | "invalid"
        | "budget"
        | "unsupported"
        | "externalReference"
    }

const supported =
  /^(image\/[a-z0-9.+-]+|audio\/[a-z0-9.+-]+|video\/[a-z0-9.+-]+|application\/(pdf|json)|text\/(plain|markdown|html))$/i
const powerpointMime = "application/vnd.ms-powerpoint"
const powerpointOpenXmlMime =
  "application/vnd.openxmlformats-officedocument.presentationml.presentation"
const artifactFields = ["artifacts", "attachments", "files"] as const
const artifactEnvelopeFields = [
  "content",
  "messages",
  "parts",
  "input",
  "output",
  "result",
  "message",
  "args",
] as const
const maxArtifactNodes = 20_000
const maxArtifactDepth = 64
const artifactTypes = new Set([
  "aivision_attachment",
  "attachment",
  "artifact",
  "document",
  "file",
  "input_file",
  "output_file",
])
const fileMimes = new Map([
  ["pdf", "application/pdf"],
  ["html", "text/html"],
  ["htm", "text/html"],
  ["md", "text/markdown"],
  ["markdown", "text/markdown"],
  ["ppt", powerpointMime],
  ["pptx", powerpointOpenXmlMime],
])
const maxInline = 4 * 1024 * 1024
// Avoid nested repetition: V8 can exhaust its call stack on large Base64 input.
const validBase64 = (value: string) =>
  value.length % 4 === 0 &&
  /^[A-Za-z0-9+/]*={0,2}$/.test(value) &&
  !/=/.test(value.slice(0, -2))
const obj = (v: unknown): v is Record<string, unknown> =>
  !!v && typeof v === "object" && !Array.isArray(v)
const declaredName = (record: Record<string, unknown>) =>
  record.filename ?? record.file_name ?? record.fileName

function isRemoteFileUrl(value: string): boolean {
  if (!/^https?:\/\//i.test(value) || /[\p{Cc}\p{Cf}\\]/u.test(value))
    return false
  try {
    const url = new URL(value)
    return !url.username && !url.password
  } catch {
    return false
  }
}

function isFiltered(value: unknown): boolean {
  return (
    typeof value === "string" &&
    (hasPrivacyMarker(value) || value.includes("[FILTERED_"))
  )
}

function recordedFileMime(
  block: Record<string, unknown>,
  descriptor: Record<string, unknown> | undefined,
  name: string | undefined,
  fromArtifactField: boolean
): string | undefined {
  for (const field of [block, descriptor]) {
    const mime = [
      field?.mimeType,
      field?.mime_type,
      field?.media_type,
      field?.mimetype,
      field?.mime,
      field?.contentType,
      field?.content_type,
    ].find((value) => typeof value === "string")
    if (typeof mime === "string") {
      const format = mime.split(";", 1)[0].trim().toLowerCase()
      if (
        format &&
        !["application/octet-stream", "binary/octet-stream"].includes(format)
      )
        return format
    }
  }
  if (block.type === "powerpoint") return powerpointOpenXmlMime
  if (block.type === "pdf") return "application/pdf"
  // Match content classification: an arbitrary metadata URL is not a file.
  if (
    fromArtifactField ||
    (typeof block.type === "string" && artifactTypes.has(block.type))
  ) {
    const extension = /\.([^.]+)$/.exec(name ?? "")?.[1].toLowerCase()
    if (extension) return fileMimes.get(extension)
  }
}

/** Only explicit SDK blocks and typed data are interpreted. Unknown blocks stay visible. */
export function traceMediaParts(
  value: unknown,
  { fromArtifactField = false }: { fromArtifactField?: boolean } = {}
): TraceMediaPart[] | null {
  const blocks = Array.isArray(value) ? value : [value]
  let found = false
  const parts = blocks.map((block): TraceMediaPart => {
    if (typeof block === "string") {
      const data = /^data:([^;,]+);base64,([\s\S]*)$/i.exec(block)
      if (!data || !supported.test(data[1]))
        return { kind: "text", text: block }
      found = true
      if (block.length > maxInline || !validBase64(data[2]))
        return {
          kind: "invalid",
          reason: block.length > maxInline ? "budget" : "invalid",
        }
      return { kind: "media", mime: data[1], source: block }
    }
    if (!obj(block)) return { kind: "unknown", value: block }
    const text = traceRecordedTextPart(block)
    if (text !== null) return { kind: "text", text }
    const type = typeof block.type === "string" ? block.type : ""
    if (type === "aivision_media_error") {
      found = true
      return {
        kind: "invalid",
        reason:
          block.reason === "budget"
            ? "budget"
            : block.reason === "filtered"
              ? "filtered"
              : "invalid",
      }
    }
    let source: unknown
    let mime: unknown
    let descriptor: Record<string, unknown> | undefined
    if (
      type === "aivision_attachment" &&
      typeof block.id === "string" &&
      /^(?:[0-9a-f]{64}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/i.test(
        block.id
      )
    ) {
      source = `aivision-attachment:${block.id}`
      if (
        typeof block.spaceId === "string" &&
        typeof block.agentId === "string"
      ) {
        source += `?${new URLSearchParams({ space_id: block.spaceId, agent_uuid: block.agentId })}`
      }
      mime = block.mimeType
    } else if (["image_url", "audio_url", "video_url"].includes(type)) {
      const value = block[type]
      if (obj(value)) descriptor = value
      source = obj(value) ? value.url : value
      mime =
        type === "image_url"
          ? "image/png"
          : type === "audio_url"
            ? "audio/mpeg"
            : "video/mp4"
    } else if (type === "input_image") {
      source = block.image_url
      mime = "image/png"
    } else if (type === "input_audio" && obj(block.input_audio)) {
      descriptor = block.input_audio
      source = block.input_audio.data
      mime =
        block.input_audio.format === "mp3"
          ? "audio/mpeg"
          : block.input_audio.format === "wav"
            ? "audio/wav"
            : undefined
    } else if (type === "base64") {
      source = block.data
      mime = block.media_type ?? block.mime_type
    } else if (
      [block.mimeType, block.mime_type, block.media_type].some(
        (value) => typeof value === "string"
      ) &&
      [
        block.url,
        block.imageUrl,
        block.audioUrl,
        block.videoUrl,
        block.fileUrl,
        block.data,
      ].some((value) => typeof value === "string")
    ) {
      source = [
        block.url,
        block.imageUrl,
        block.audioUrl,
        block.videoUrl,
        block.fileUrl,
        block.data,
      ].find((value) => typeof value === "string")
      mime = [block.mimeType, block.mime_type, block.media_type].find(
        (value) => typeof value === "string"
      )
    } else if (
      ["image", "audio", "video", "document", "file", "text"].includes(type) &&
      obj(block.source)
    ) {
      descriptor = block.source
      source = block.source.data ?? block.source.url
      mime = block.source.media_type
    }
    const recordedName =
      declaredName(block) ??
      (descriptor && declaredName(descriptor)) ??
      (fromArtifactField || artifactTypes.has(type) ? block.name : undefined)
    const fileName = traceRecordedFileName(recordedName)
    const name = fileName ? { fileName } : {}
    const downloadUrl =
      block.download_url ??
      block.downloadUrl ??
      descriptor?.download_url ??
      descriptor?.downloadUrl ??
      (fromArtifactField || artifactTypes.has(type)
        ? (block.file_url ?? block.fileUrl ?? block.url)
        : undefined)
    const sourcePresent = typeof source === "string" && source.trim() !== ""
    const recordedUrl = sourcePresent ? source : downloadUrl
    const recordedMime =
      typeof recordedUrl === "string"
        ? recordedFileMime(
            block,
            descriptor,
            fileName ?? tracePreviewFileName(recordedUrl),
            fromArtifactField
          )
        : undefined
    const powerpoint =
      recordedMime === powerpointMime || recordedMime === powerpointOpenXmlMime
    if (
      typeof recordedUrl === "string" &&
      recordedMime &&
      (powerpoint || supported.test(recordedMime)) &&
      (!sourcePresent || typeof mime !== "string" || !supported.test(mime))
    ) {
      found = true
      if (
        isFiltered(recordedUrl) ||
        isFiltered(recordedName) ||
        isFiltered(recordedMime)
      )
        return { kind: "invalid", reason: "filtered" }
      if (!isRemoteFileUrl(recordedUrl))
        return { kind: "invalid", reason: "invalid" }
      return {
        kind: "media",
        mime: recordedMime,
        source: recordedUrl,
        ...name,
      }
    }
    if (typeof source !== "string") return { kind: "unknown", value: block }
    if (isFiltered(source)) {
      found = true
      return { kind: "invalid", reason: "filtered" }
    }
    if (/^@@@langfuseMedia:.*@@@$/.test(source)) {
      found = true
      return { kind: "invalid", reason: "externalReference" }
    }
    if (source.startsWith("aivision-attachment:")) {
      found = true
      // The native attachment service does not accept the active HTML MIME.
      return typeof mime === "string" &&
        mime.toLowerCase() !== "text/html" &&
        supported.test(mime)
        ? {
            kind: "media",
            mime,
            source,
            ...name,
            ...(typeof block.sha256 === "string" &&
            /^[0-9a-f]{64}$/i.test(block.sha256)
              ? { sha256: block.sha256.toLowerCase() }
              : {}),
          }
        : { kind: "invalid", reason: "unsupported" }
    }
    const data = /^data:([^;,]+);base64,([\s\S]*)$/i.exec(source)
    if (data) mime = data[1]
    if (typeof mime !== "string" || !supported.test(mime)) {
      found = true
      return { kind: "invalid", reason: "unsupported" }
    }
    if (
      ["image_url", "input_image"].includes(type) &&
      !data &&
      !/^https?:\/\//i.test(source)
    ) {
      found = true
      return { kind: "invalid", reason: "invalid" }
    }
    if (!data && !/^https?:\/\//i.test(source)) {
      if (source.length > maxInline || !validBase64(source)) {
        found = true
        return {
          kind: "invalid",
          reason: source.length > maxInline ? "budget" : "invalid",
        }
      }
      source = `data:${mime};base64,${source}`
    }
    if (data && (data[0].length > maxInline || !validBase64(data[2]))) {
      found = true
      return {
        kind: "invalid",
        reason: data[0].length > maxInline ? "budget" : "invalid",
      }
    }
    found = true
    return { kind: "media", mime, source: source as string, ...name }
  })
  return found ? parts : null
}

export function traceArtifactMediaParts(
  value: unknown,
  existingParts: readonly TraceMediaPart[] = []
): TraceMediaPart[] {
  const parts: TraceMediaPart[] = []
  const seen = new Set<string>()
  for (const part of existingParts) {
    if (part.kind === "media") seen.add(mediaIdentity(part))
  }
  let remaining = maxArtifactNodes
  function visit(current: unknown, depth: number, fromArtifactField = false) {
    if (remaining <= 0 || depth > maxArtifactDepth) return
    remaining--
    if (Array.isArray(current)) {
      for (const item of current) {
        if (remaining <= 0) break
        visit(item, depth + 1, fromArtifactField)
      }
      return
    }
    if (fromArtifactField) {
      const part = traceMediaParts(current, { fromArtifactField: true })?.[0]
      if (part?.kind === "media") {
        const identity = mediaIdentity(part)
        if (!seen.has(identity)) {
          seen.add(identity)
          parts.push(part)
        }
      } else if (part?.kind === "invalid") parts.push(part)
    }
    // Follow known structured envelopes only. In particular, don't parse a
    // message's quoted JSON text as a recorded artifact.
    if (
      !obj(current) ||
      current.type === "text" ||
      current.type === "input_text" ||
      current.type === "output_text"
    )
      return
    for (const field of artifactFields) {
      if (Object.hasOwn(current, field)) visit(current[field], depth + 1, true)
    }
    for (const field of artifactEnvelopeFields) {
      if (Object.hasOwn(current, field)) visit(current[field], depth + 1)
    }
  }
  visit(value, 0)
  return parts
}

export function traceMediaKind(mime: string): string {
  if (mime.startsWith("image/")) return "image"
  if (mime.startsWith("audio/")) return "audio"
  if (mime.startsWith("video/")) return "video"
  if (mime.toLowerCase() === "text/html") return "html"
  if (mime === powerpointMime || mime === powerpointOpenXmlMime)
    return "powerpoint"
  return mime === "application/pdf" ? "pdf" : "text"
}

type MediaSummarySource = { id: string; name: string; parts: TraceMediaPart[] }

function mediaIdentity(part: Extract<TraceMediaPart, { kind: "media" }>) {
  return `${part.mime.toLowerCase()}:${part.sha256 ?? part.source}`
}

/** Collapse copies across spans, while keeping every owning source accessible. */
export function collectTraceMedia(sources: MediaSummarySource[]) {
  const entries: Array<{
    part: Extract<TraceMediaPart, { kind: "media" | "invalid" }>
    sources: Array<{ id: string; name: string }>
  }> = []
  const seen = new Map<string, number>()
  for (const source of sources) {
    for (const part of source.parts) {
      if (part.kind !== "media" && part.kind !== "invalid") continue
      // An invalid descriptor has no content identity. Never merge unrelated failures.
      const identity = part.kind === "media" ? mediaIdentity(part) : null
      const index = identity === null ? undefined : seen.get(identity)
      if (index !== undefined) {
        if (!entries[index].sources.some((item) => item.id === source.id))
          entries[index].sources.push({ id: source.id, name: source.name })
      } else {
        if (identity !== null) seen.set(identity, entries.length)
        entries.push({ part, sources: [{ id: source.id, name: source.name }] })
      }
    }
  }
  return entries
}
