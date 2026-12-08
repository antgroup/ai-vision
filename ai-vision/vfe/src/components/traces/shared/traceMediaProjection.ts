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
export const traceArtifactFields = [
  "artifacts",
  "attachments",
  "files",
] as const
export const traceArtifactEnvelopeFields = [
  "content",
  "messages",
  "parts",
  "input",
  "output",
  "result",
  "message",
  "args",
] as const
const traceMessageTextRoles = new Set([
  "user",
  "assistant",
  "human",
  "ai",
  "system",
  "developer",
])
const maxArtifactNodes = 20_000
const maxArtifactDepth = 64
const maxArtifactJsonChars = 4 * 1024 * 1024
const artifactTypes = new Set([
  "aivision_attachment",
  "attachment",
  "artifact",
  "document",
  "file",
  "input_file",
  "output_file",
])
const documentMimes = new Map([
  ["pdf", "application/pdf"],
  ["powerpoint", powerpointOpenXmlMime],
])
const recordedMediaTypes = new Set([
  ...artifactTypes,
  ...documentMimes.keys(),
  "image",
  "image_url",
  "input_image",
  "audio",
  "audio_url",
  "input_audio",
  "video",
  "video_url",
  "input_video",
  "base64",
  "media",
])
const fileMimes = new Map([
  ["png", "image/png"],
  ["jpg", "image/jpeg"],
  ["jpeg", "image/jpeg"],
  ["gif", "image/gif"],
  ["webp", "image/webp"],
  ["avif", "image/avif"],
  ["bmp", "image/bmp"],
  ["svg", "image/svg+xml"],
  ["tiff", "image/tiff"],
  ["heic", "image/heic"],
  ["wav", "audio/wav"],
  ["mp3", "audio/mpeg"],
  ["ogg", "audio/ogg"],
  ["oga", "audio/ogg"],
  ["opus", "audio/ogg"],
  ["flac", "audio/flac"],
  ["m4a", "audio/mp4"],
  ["aac", "audio/aac"],
  ["mp4", "video/mp4"],
  ["webm", "video/webm"],
  ["mov", "video/quicktime"],
  ["m4v", "video/mp4"],
  ["mpeg", "video/mpeg"],
  ["avi", "video/x-msvideo"],
  ["ogv", "video/ogg"],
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

const fileNameFields = ["filename", "file_name", "fileName"] as const
const genericMimeFields = ["mimeType", "mime_type", "media_type"] as const
const fileMimeFields = [
  ...genericMimeFields,
  "mimetype",
  "mime",
  "contentType",
  "content_type",
] as const
const fileSourceFields = [
  "fileUrl",
  "file_url",
  "download_url",
  "downloadUrl",
  "file_data",
  "blob",
] as const
const genericSourceFields = [
  "url",
  "imageUrl",
  "audioUrl",
  "videoUrl",
  "fileUrl",
  "data",
  "file_url",
  "download_url",
  "downloadUrl",
  "file_data",
  "blob",
] as const

function firstString(
  block: Record<string, unknown>,
  fields: readonly string[]
) {
  for (const field of fields) {
    const value = block[field]
    if (typeof value === "string" && value.trim()) return value
  }
}

function genericMediaEvidence(block: Record<string, unknown>) {
  const source = firstString(block, genericSourceFields)
  if (!source) return
  const namedFile =
    firstString(block, fileNameFields) || firstString(block, fileSourceFields)
  const mime = firstString(
    block,
    namedFile ? fileMimeFields : genericMimeFields
  )
  if (mime) return { source, mime }
}

export function normalizeTraceMediaMime(value: unknown): string | undefined {
  if (typeof value !== "string") return
  const format = value.split(";", 1)[0].trim().toLowerCase()
  return format === "text/x-markdown" ? "text/markdown" : format
}

export function isTraceTextMessageRole(value: unknown): boolean {
  return typeof value === "string" && traceMessageTextRoles.has(value.trim())
}

export function traceFileMime(nameOrUrl: string): string | undefined {
  const extension = /\.([a-z0-9]+)$/i.exec(nameOrUrl.split(/[?#]/, 1)[0])
  return extension ? fileMimes.get(extension[1].toLowerCase()) : undefined
}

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
    if (!field) continue
    const format = normalizeTraceMediaMime(firstString(field, fileMimeFields))
    if (
      format &&
      !["application/octet-stream", "binary/octet-stream"].includes(format)
    )
      return format
  }
  const documentMime =
    typeof block.type === "string" ? documentMimes.get(block.type) : undefined
  if (documentMime) return documentMime
  // Match content classification: an arbitrary metadata URL is not a file.
  if (
    fromArtifactField ||
    (typeof block.type === "string" && artifactTypes.has(block.type))
  ) {
    return traceFileMime(name ?? "")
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
      const mime = normalizeTraceMediaMime(data?.[1])
      if (!data || !mime || !supported.test(mime))
        return { kind: "text", text: block }
      found = true
      if (block.length > maxInline || !validBase64(data[2]))
        return {
          kind: "invalid",
          reason: block.length > maxInline ? "budget" : "invalid",
        }
      return { kind: "media", mime, source: block }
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
    const genericMedia = genericMediaEvidence(block)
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
    } else if (genericMedia) {
      source = genericMedia.source
      mime = genericMedia.mime
    } else if (
      ["image", "audio", "video", "document", "file", "text"].includes(type) &&
      obj(block.source)
    ) {
      descriptor = block.source
      source = block.source.data ?? block.source.url
      mime = block.source.media_type
    }
    mime = normalizeTraceMediaMime(mime)
    const recordedFile =
      fromArtifactField || artifactTypes.has(type) || documentMimes.has(type)
    const recordedName =
      declaredName(block) ??
      (descriptor && declaredName(descriptor)) ??
      (recordedFile ? block.name : undefined)
    const fileName = traceRecordedFileName(recordedName)
    const name = fileName ? { fileName } : {}
    const downloadUrl =
      block.download_url ??
      block.downloadUrl ??
      descriptor?.download_url ??
      descriptor?.downloadUrl ??
      (recordedFile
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
    if (data) mime = normalizeTraceMediaMime(data[1])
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
    const remote = /^https?:\/\//i.test(source)
    if (remote && !isRemoteFileUrl(source)) {
      found = true
      return { kind: "invalid", reason: "invalid" }
    }
    if (!data && !remote) {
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

/** Project supplemental file evidence without changing the recorded payload. */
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
  let remainingJsonChars = maxArtifactJsonChars
  function add(part: TraceMediaPart | undefined, fromArtifactField: boolean) {
    if (part?.kind === "media") {
      const identity = mediaIdentity(part)
      if (!seen.has(identity)) {
        seen.add(identity)
        parts.push(part)
      }
    } else if (fromArtifactField && part?.kind === "invalid") parts.push(part)
  }
  function visit(
    current: unknown,
    depth: number,
    fromArtifactField = false,
    quotedText = false
  ) {
    if (remaining <= 0 || depth > maxArtifactDepth) return
    remaining--
    if (Array.isArray(current)) {
      for (const item of current) {
        if (remaining <= 0) break
        visit(item, depth + 1, fromArtifactField, quotedText)
      }
      return
    }
    if (typeof current === "string") {
      if (fromArtifactField) add(traceMediaParts(current)?.[0], true)
      // Decode structured transport envelopes, never literal message text.
      if (quotedText || current.length > remainingJsonChars) return
      const first = current.trimStart()[0]
      if (first !== "{" && first !== "[") return
      remainingJsonChars -= current.length
      let decoded: unknown
      try {
        decoded = JSON.parse(current) as unknown
      } catch {
        // An incomplete envelope does not establish a recorded file source.
        return
      }
      visit(decoded, depth + 1, fromArtifactField)
      return
    }
    if (!obj(current)) return
    const type = typeof current.type === "string" ? current.type : ""
    if (
      fromArtifactField ||
      (depth > 0 &&
        (recordedMediaTypes.has(type) || genericMediaEvidence(current)))
    )
      add(
        traceMediaParts(current, { fromArtifactField })?.[0],
        fromArtifactField
      )
    if (
      ["text", "input_text", "output_text", "aivision_media_error"].includes(
        type
      )
    )
      return
    for (const field of traceArtifactFields) {
      if (Object.hasOwn(current, field)) visit(current[field], depth + 1, true)
    }
    const messageText = isTraceTextMessageRole(current.role)
    for (const field of traceArtifactEnvelopeFields) {
      if (Object.hasOwn(current, field))
        visit(
          current[field],
          depth + 1,
          false,
          messageText && (field === "content" || field === "parts")
        )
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
