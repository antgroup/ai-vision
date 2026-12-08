import type { TraceContentType } from "@/agents/traces/traceContentFilter"
import { mediaOutputValue } from "@/components/traces/shared/traceMediaOutput"
import {
  traceArtifactMediaParts,
  traceMediaParts,
} from "@/components/traces/shared/traceMediaProjection"
import { resolveReportedInputKind } from "@/components/traces/shared/traceUserInput"
import { resolveMcpSpanInfo } from "@/labs/mcp/mcpSpanInfo"
import { resolvePowerContextSpan } from "@/labs/memory/powerContextSpans"
import { resolveSkillSpanInfo } from "@/labs/skill/skillDisplay"
import { spanIO, spanIOAttribute } from "./spanIO"
import type { OTelSpan } from "./types"

export type TraceContentTopic = TraceContentType
export type TraceContentSource = {
  topic: TraceContentTopic
  spanId: string
  direction?: "input" | "output"
  attributeKey?: string
}

type FileTopic = Exclude<
  TraceContentTopic,
  "conversation" | "mcp" | "skill" | "memory"
>

const exactMimes = new Map<string, FileTopic>([
  ["application/pdf", "pdf"],
  ["text/markdown", "markdown"],
  ["text/x-markdown", "markdown"],
  ["text/html", "html"],
  ["application/vnd.ms-powerpoint", "powerpoint"],
  [
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "powerpoint",
  ],
])

const extensionTypes = new Map<string, FileTopic>([
  ...[
    "png",
    "jpg",
    "jpeg",
    "gif",
    "webp",
    "avif",
    "bmp",
    "svg",
    "tiff",
    "heic",
  ].map((ext) => [ext, "image"] as const),
  ...["wav", "mp3", "ogg", "opus", "flac", "m4a", "aac", "oga"].map(
    (ext) => [ext, "audio"] as const
  ),
  ...["mp4", "webm", "mov", "m4v", "mpeg", "avi", "ogv"].map(
    (ext) => [ext, "video"] as const
  ),
  ["pdf", "pdf"],
  ["md", "markdown"],
  ["markdown", "markdown"],
  ["html", "html"],
  ["htm", "html"],
  ["ppt", "powerpoint"],
  ["pptx", "powerpoint"],
])

const attachmentTypes = new Set([
  "aivision_attachment",
  "attachment",
  "artifact",
  "file",
  "input_file",
  "output_file",
  "document",
])
const mediaTypes = new Map<string, FileTopic>([
  ["image", "image"],
  ["image_url", "image"],
  ["input_image", "image"],
  ["audio", "audio"],
  ["audio_url", "audio"],
  ["input_audio", "audio"],
  ["video", "video"],
  ["video_url", "video"],
  ["input_video", "video"],
  ["pdf", "pdf"],
  ["markdown", "markdown"],
  ["html", "html"],
  ["powerpoint", "powerpoint"],
])
const chatRoles = new Set(["user", "assistant", "human", "ai"])
const messageTextRoles = new Set([...chatRoles, "system", "developer"])
const artifactFields = ["artifacts", "attachments", "files"] as const
const contentFields = [
  "content",
  "messages",
  "parts",
  "input",
  "output",
  "result",
  "message",
  "args",
] as const
const genericMimeFields = ["mimeType", "mime_type", "media_type"] as const
const mimeFields = [
  ...genericMimeFields,
  "mimetype",
  "mime",
  "contentType",
  "content_type",
] as const
const descriptorFields = [
  "source",
  "file",
  "resource",
  "image_url",
  "audio_url",
  "video_url",
  "input_audio",
  "input_file",
] as const
const filePointerFields = [
  "file_url",
  "fileUrl",
  "download_url",
  "downloadUrl",
  "file_data",
  "blob",
  "file_id",
] as const
const genericPayloadFields = [
  "url",
  "imageUrl",
  "audioUrl",
  "videoUrl",
  "data",
  ...filePointerFields,
] as const
const inlinePayloadFields = new Set(["data", "file_data", "blob"])
const recordedUrlFields = [
  "url",
  "file_url",
  "fileUrl",
  "download_url",
  "downloadUrl",
] as const
const referenceFields = [
  ...recordedUrlFields,
  "imageUrl",
  "audioUrl",
  "videoUrl",
  "file_id",
  "path",
  ...inlinePayloadFields,
  ...descriptorFields,
] as const
const fileNameFields = ["fileName", "filename", "file_name"] as const
const recordedNameFields = [...fileNameFields, "name", "path"] as const
const attachmentId =
  /^(?:[0-9a-f]{64}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i
const jsonSizeLimit = 4 * 1024 * 1024
const mediaWalkNodeLimit = 20_000
const mediaWalkDepthLimit = 64
const inlineMime = /^data:([^;,]{1,200});base64,/i

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
}

function stringValue(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined
}

function firstString(
  value: Record<string, unknown>,
  fields: readonly string[]
): string | undefined {
  for (const key of fields) {
    const item = value[key]
    if (typeof item === "string" && item) return item
  }
  return undefined
}

function mimeTopic(mime: string): FileTopic | undefined {
  const format = mime.split(";", 1)[0].trim().toLowerCase()
  if (/^image\/[a-z0-9.+-]+$/.test(format)) return "image"
  if (/^audio\/[a-z0-9.+-]+$/.test(format)) return "audio"
  if (/^video\/[a-z0-9.+-]+$/.test(format)) return "video"
  return exactMimes.get(format)
}

function validBase64(value: string, start = 0): boolean {
  const size = value.length - start
  return (
    size > 0 &&
    size <= jsonSizeLimit &&
    size % 4 === 0 &&
    /^[A-Za-z0-9+/]*={0,2}$/.test(value.slice(start))
  )
}

function dataMime(value: string): string | undefined {
  const header = inlineMime.exec(value)
  return header && validBase64(value, header[0].length) ? header[1] : undefined
}

function isHidden(value: string): boolean {
  return /\[(?:REDACTED|FILTERED|MASKED)[^\]]*\]/i.test(value.slice(0, 128))
}

/** Keep descriptor recognition aligned with the backend's trace list. */
function fileTopic(
  value: Record<string, unknown>,
  fromArtifactField: boolean
): FileTopic | undefined {
  const type = typeof value.type === "string" ? value.type : ""
  const textSource = type === "text" && record(value.source)
  if (
    type === "aivision_media_error" ||
    type === "input_text" ||
    type === "output_text" ||
    (type === "text" &&
      (!textSource ||
        typeof value.text === "string" ||
        typeof value.content === "string"))
  )
    return undefined

  const attachment = fromArtifactField || attachmentTypes.has(type)
  const explicit =
    attachment ||
    mediaTypes.has(type) ||
    type === "base64" ||
    type === "media" ||
    textSource
  const sources = [value]
  let mime: string | undefined
  if (explicit) {
    for (const key of descriptorFields) {
      const descriptor = value[key]
      if (record(descriptor)) sources.push(descriptor)
    }
    mime = sources.map((item) => firstString(item, mimeFields)).find(Boolean)
  } else {
    if (!genericPayloadFields.some((field) => field in value)) return undefined
    const namedFile =
      firstString(value, fileNameFields) ||
      firstString(value, filePointerFields)
    mime = firstString(value, namedFile ? mimeFields : genericMimeFields)
    if (!mime) return undefined
  }

  const name = sources
    .map((item) => firstString(item, recordedNameFields))
    .find(Boolean)
  if ([name, mime].some((item) => item && isHidden(item))) return undefined

  if (type === "aivision_attachment") {
    if (!attachmentId.test(firstString(value, ["id"]) ?? "")) return undefined
  } else {
    const pointers: [string, string][] = []
    for (const item of sources) {
      for (const field of explicit ? referenceFields : genericPayloadFields) {
        const source = item[field]
        if (typeof source === "string" && source.trim())
          pointers.push([field, source])
      }
    }
    if (attachment && typeof value.id === "string" && value.id.trim())
      pointers.push(["id", value.id])
    if (type === "html" || type === "markdown") {
      const body = firstString(value, ["text", "content"])
      if (body) pointers.push(["text", body])
    }
    if (type === "input_audio") {
      const audio = value.input_audio
      if (!record(audio) || typeof audio.data !== "string") return undefined
      if (
        !/^data:/i.test(audio.data) &&
        audio.format !== "mp3" &&
        audio.format !== "wav"
      )
        return undefined
      pointers.splice(0, pointers.length, ["data", audio.data])
    }

    let inlineType: string | undefined
    let hasSource = false
    for (const [field, source] of pointers) {
      if (source.startsWith("@@@langfuseMedia:") || isHidden(source))
        return undefined
      const isUrl = /^https?:\/\//i.test(source)
      if (/^data:/i.test(source)) {
        const declared = dataMime(source)
        if (!declared) return undefined
        inlineType ??= declared
        hasSource = true
      } else if (type === "image_url" || type === "input_image") {
        hasSource ||= isUrl
      } else if (
        type === "audio_url" ||
        type === "video_url" ||
        (inlinePayloadFields.has(field) &&
          type !== "html" &&
          type !== "markdown")
      ) {
        hasSource ||= isUrl || validBase64(source)
      } else {
        hasSource = true
      }
    }
    if (!hasSource && !(attachment && name)) return undefined
    mime = inlineType ?? mime
  }

  const reportedMime = mime?.split(";", 1)[0].trim().toLowerCase()
  if (
    reportedMime &&
    reportedMime !== "application/octet-stream" &&
    reportedMime !== "binary/octet-stream"
  ) {
    return mimeTopic(reportedMime)
  }
  const typed = mediaTypes.get(type)
  if (typed || !attachment) return typed
  const url = sources
    .map((item) => firstString(item, recordedUrlFields))
    .find(Boolean)
  const ext = /\.([a-z0-9]+)$/i.exec((name ?? url ?? "").split(/[?#]/, 1)[0])
  return extensionTypes.get(ext?.[1].toLowerCase() ?? "")
}

function fileTopics(value: unknown): Set<FileTopic> {
  const topics = new Set<FileTopic>()
  let remaining = mediaWalkNodeLimit
  function visit(
    part: unknown,
    depth: number,
    artifact = false,
    messageText = false
  ) {
    if (
      depth > mediaWalkDepthLimit ||
      remaining <= 0 ||
      topics.size === 7 ||
      part === null ||
      (typeof part !== "object" && typeof part !== "string")
    )
      return
    remaining--
    if (Array.isArray(part)) {
      for (const item of part) {
        if (remaining <= 0) break
        visit(item, depth + 1, artifact, messageText)
      }
      return
    }
    if (typeof part === "string") {
      const trimmed = part.trimStart()
      if (
        !messageText &&
        trimmed.length <= jsonSizeLimit &&
        /^[{[]/.test(trimmed)
      ) {
        try {
          visit(JSON.parse(trimmed) as unknown, depth + 1, artifact)
        } catch {
          // An incomplete or plain-text JSON-looking value is not an artifact.
        }
      } else {
        const mime = dataMime(trimmed)
        const topic = mime && mimeTopic(mime)
        if (topic) topics.add(topic)
      }
      return
    }
    if (!record(part) || part.type === "aivision_media_error") return
    const topic = fileTopic(part, artifact)
    if (topic) topics.add(topic)
    const type = part.type
    if (type === "text" || type === "input_text" || type === "output_text")
      return
    const message = messageTextRoles.has(stringValue(part.role) ?? "")
    for (const key of artifactFields) visit(part[key], depth + 1, true)
    for (const key of contentFields) {
      visit(
        part[key],
        depth + 1,
        false,
        message && (key === "content" || key === "parts")
      )
    }
    if (part.lc === 1 && part.type === "constructor" && record(part.kwargs)) {
      visit(part.kwargs.content, depth + 1, false, true)
    }
    if (typeof part.__nv_pydantic__ === "string" && record(part.data)) {
      visit(part.data.content, depth + 1, false, true)
    }
  }
  visit(value, 0)
  return topics
}

function includesConversationMessage(value: unknown, depth = 0): boolean {
  if (depth > 8) return false
  if (Array.isArray(value)) {
    return value.some((item) => includesConversationMessage(item, depth + 1))
  }
  if (!record(value)) return false
  return (
    (chatRoles.has(stringValue(value.role) ?? "") &&
      (typeof value.content === "string" ||
        record(value.content) ||
        Array.isArray(value.content) ||
        Array.isArray(value.parts))) ||
    includesConversationMessage(value.messages, depth + 1)
  )
}

function actionableFileTopics(value: unknown): Set<FileTopic> {
  const direct = traceMediaParts(mediaOutputValue(value) ?? value) ?? []
  const parts = [...direct, ...traceArtifactMediaParts(value, direct)]
  const topics = new Set<FileTopic>()
  for (const part of parts) {
    const topic = part.kind === "media" ? mimeTopic(part.mime) : undefined
    if (topic) topics.add(topic)
  }
  return topics
}

/** Identify source spans from the same owned IO and instrumentation used by the drawer. */
export function traceContentSources(
  spans: readonly OTelSpan[]
): TraceContentSource[] {
  const sources: TraceContentSource[] = []
  for (const span of spans) {
    const attrs = span.attributes ?? {}
    let hasPrimaryConversation = false
    let alternateConversation:
      | Pick<TraceContentSource, "direction" | "attributeKey">
      | undefined
    for (const direction of ["input", "output"] as const) {
      const primary = spanIO(attrs, direction)
      const traceKey = `langfuse.trace.${direction}`
      const traceValue = attrs[traceKey]
      const topics = new Map<FileTopic, string>()
      if (primary) {
        for (const topic of fileTopics(primary.value)) {
          topics.set(topic, primary.attributeKey)
        }
      }
      if (
        traceValue !== primary?.value &&
        (!primary || traceValue !== attrs[primary.attributeKey])
      ) {
        let alternateActions: Set<FileTopic> | undefined
        let primaryActions: Set<FileTopic> | undefined
        for (const topic of fileTopics(traceValue)) {
          // A filename can classify an attachment without supplying a file action.
          if (
            !topics.has(topic) ||
            ((alternateActions ??= actionableFileTopics(
              spanIOAttribute(attrs, traceKey)?.value
            )).has(topic) &&
              !(primaryActions ??= actionableFileTopics(primary?.value)).has(
                topic
              ))
          ) {
            topics.set(topic, traceKey)
          }
        }
      }
      for (const [topic, attributeKey] of topics) {
        sources.push({ topic, spanId: span.span_id, direction, attributeKey })
      }
      if (includesConversationMessage(primary?.value)) {
        hasPrimaryConversation = true
      } else if (
        !alternateConversation &&
        !hasPrimaryConversation &&
        includesConversationMessage(spanIOAttribute(attrs, traceKey)?.value)
      ) {
        alternateConversation = { direction, attributeKey: traceKey }
      }
    }

    const add = (topic: TraceContentTopic) =>
      sources.push({ topic, spanId: span.span_id })
    const kind = resolveReportedInputKind(attrs)
    const operation = attrs["gen_ai.operation.name"]
    if (
      ["LLM", "GENERATION", "CHAT", "MESSAGE"].includes(kind ?? "") ||
      operation === "text_completion" ||
      hasPrimaryConversation ||
      alternateConversation
    )
      sources.push({
        topic: "conversation",
        spanId: span.span_id,
        ...(!hasPrimaryConversation && alternateConversation),
      })

    const mcp = resolveMcpSpanInfo(attrs)
    if (mcp || kind === "MCP") add("mcp")
    if (
      resolveSkillSpanInfo(attrs) ||
      kind === "SKILL" ||
      operation === "skill" ||
      operation === "invoke_skill"
    )
      add("skill")
    const context = resolvePowerContextSpan(span)
    if (
      kind === "MEMORY" ||
      (context &&
        context.layer !== "stage" &&
        context.operation !== "resolve_scope_binding") ||
      (mcp &&
        stringValue(attrs["agentic.tool.category"])?.toLowerCase() === "memory")
    ) {
      add("memory")
    }
  }
  return sources
}
