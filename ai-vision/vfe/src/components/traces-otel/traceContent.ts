import type { TraceContentType } from "@/agents/traces/traceContentFilter"
import { traceMediaParts } from "@/components/traces/shared/traceMediaProjection"
import { resolveReportedInputKind } from "@/components/traces/shared/traceUserInput"
import { resolveMcpSpanInfo } from "@/labs/mcp/mcpSpanInfo"
import { resolvePowerContextSpan } from "@/labs/memory/powerContextSpans"
import { hasPrivacyMarker } from "@/labs/privacy/privacyMarkers"
import { resolveSkillSpanInfo } from "@/labs/skill/skillDisplay"
import { spanIO } from "./spanIO"
import type { OTelSpan } from "./types"

export type TraceContentTopic = TraceContentType
export type TraceContentSource = {
  topic: TraceContentTopic
  spanId: string
  direction?: "input" | "output"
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
const mimeFields = [
  "mimeType",
  "mime_type",
  "media_type",
  "mimetype",
  "mime",
  "contentType",
  "content_type",
] as const
const referenceFields = [
  "id",
  "file_id",
  "url",
  "imageUrl",
  "audioUrl",
  "videoUrl",
  "fileUrl",
  "file_url",
  "download_url",
  "downloadUrl",
  "path",
  "data",
  "file_data",
  "blob",
] as const
const recordedNameFields = [
  "fileName",
  "filename",
  "file_name",
  "name",
  "path",
] as const
const recordedUrlFields = [
  "url",
  "file_url",
  "fileUrl",
  "download_url",
  "downloadUrl",
] as const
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
    const item = stringValue(value[key])
    if (item) return item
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

function inlineFileTopic(value: string): FileTopic | undefined {
  const header = inlineMime.exec(value)
  if (!header) return undefined
  const size = value.length - header[0].length
  if (size <= 0 || size > jsonSizeLimit || size % 4 !== 0) return undefined
  return /^[A-Za-z0-9+/]*={0,2}$/.test(value.slice(header[0].length))
    ? mimeTopic(header[1])
    : undefined
}

function isHidden(value: string): boolean {
  return hasPrivacyMarker(value) || /\[(?:FILTERED|MASKED)(?:_|])/i.test(value)
}

function attachmentTopic(
  value: Record<string, unknown>,
  fromArtifactField: boolean
): FileTopic | undefined {
  const type = stringValue(value.type)
  if (type === "aivision_media_error") return undefined
  if (
    type === "aivision_attachment" &&
    !attachmentId.test(stringValue(value.id) ?? "")
  )
    return undefined
  const mime = firstString(value, mimeFields)
  const name = firstString(value, recordedNameFields)
  const ref = firstString(value, referenceFields)
  const url = firstString(value, recordedUrlFields)
  if ([name, ref, mime, url].some((item) => item && isHidden(item)))
    return undefined
  // A named entry in an attachment collection is a recorded descriptor. A
  // suffix in an ordinary message or an arbitrary object field is not.
  const attachment = fromArtifactField || attachmentTypes.has(type ?? "")
  if (!attachment || (!name && !ref)) return undefined
  const reportedMime = mime?.split(";", 1)[0].trim().toLowerCase()
  if (
    reportedMime &&
    reportedMime !== "application/octet-stream" &&
    reportedMime !== "binary/octet-stream"
  ) {
    return mimeTopic(reportedMime)
  }
  const ext = /\.([a-z0-9]+)$/i.exec(
    (name ?? url ?? ref ?? "").split(/[?#]/, 1)[0]
  )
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
        const topic = inlineFileTopic(trimmed)
        if (topic) topics.add(topic)
      }
      return
    }
    if (!record(part) || part.type === "aivision_media_error") return
    const attached = attachmentTopic(part, artifact)
    if (attached) topics.add(attached)
    const reportedMime = firstString(part, mimeFields)
    const usesAttachmentMetadata =
      artifact || attachmentTypes.has(String(part.type))
    if (!usesAttachmentMetadata || !reportedMime) {
      for (const media of traceMediaParts(part) ?? []) {
        if (media.kind !== "media") continue
        const topic = mimeTopic(media.mime)
        if (topic) topics.add(topic)
      }
    }
    const type = part.type
    if ((type === "markdown" || type === "html") && !attached) {
      const body = firstString(part, ["text", "content", "data"])
      const declared = reportedMime?.split(";", 1)[0].trim().toLowerCase()
      const topic =
        !declared ||
        declared === "application/octet-stream" ||
        declared === "binary/octet-stream"
          ? type
          : mimeTopic(declared)
      if (topic && body && !isHidden(body)) topics.add(topic)
    }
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

/** Identify source spans from the same owned IO and instrumentation used by the drawer. */
export function traceContentSources(
  spans: readonly OTelSpan[]
): TraceContentSource[] {
  const sources: TraceContentSource[] = []
  for (const span of spans) {
    const attrs = span.attributes ?? {}
    let hasConversation = false
    for (const direction of ["input", "output"] as const) {
      const value = spanIO(attrs, direction)?.value
      const traceValue = attrs[`langfuse.trace.${direction}`]
      const topics = fileTopics(value)
      if (traceValue !== value) {
        for (const topic of fileTopics(traceValue)) topics.add(topic)
      }
      for (const topic of topics) {
        sources.push({ topic, spanId: span.span_id, direction })
      }
      hasConversation ||= includesConversationMessage(value ?? traceValue)
    }

    const add = (topic: TraceContentTopic) =>
      sources.push({ topic, spanId: span.span_id })
    const kind = resolveReportedInputKind(attrs)
    const operation = attrs["gen_ai.operation.name"]
    if (
      ["LLM", "GENERATION", "CHAT", "MESSAGE"].includes(kind ?? "") ||
      operation === "text_completion" ||
      hasConversation
    )
      add("conversation")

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
