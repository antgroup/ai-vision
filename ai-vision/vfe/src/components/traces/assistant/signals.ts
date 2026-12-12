import type { LangfuseObservation } from "@/agents/types/langfuse"
import {
  messageContent,
  messageRole,
} from "@/components/traces-otel/spanContent"
import { spanIO } from "@/components/traces-otel/spanIO"
import { recordedMessageSequence } from "@/components/traces-otel/spanMessageProjection"
import type { OTelSpan } from "@/components/traces-otel/types"
import {
  traceMediaKind,
  traceMediaParts,
} from "@/components/traces/shared/traceMediaProjection"
import {
  resolveCountedSkillSpans,
  resolveSkillSpanInfo,
} from "@/labs/skill/skillDisplay"
import * as evidence from "./evidence"

type Media = NonNullable<evidence.EvidenceRow["media"]>[number]

// Presence per call, including repeated history. Never infer media from names,
// extensions, prose, or arbitrary objects nested in a tool payload.
function mediaTypes(attrs: Record<string, unknown>) {
  const types = new Set<Media>()
  function collect(value: unknown) {
    if (typeof value === "string" && !/^data:/i.test(value)) return
    for (const part of traceMediaParts(value) ?? []) {
      if (part.kind !== "media" || /;base64,$/i.test(part.source)) continue
      const kind = traceMediaKind(part.mime.toLowerCase())
      types.add(
        kind === "image" || kind === "audio" || kind === "video"
          ? kind
          : "document"
      )
    }
  }
  for (const field of ["input", "output"] as const) {
    const io = spanIO(attrs, field)
    if (!io) continue
    const messages = recordedMessageSequence(io.value)
    if (!messages.length) collect(io.value)
    for (const message of messages) {
      const role = messageRole(message)
      if (role === "user" || role === "assistant" || role === "tool")
        collect(messageContent(message, { includeToolCalls: false }))
      if (types.size === 4) break
    }
    if (types.size === 4) break
  }
  return [...types]
}

function withSignals(rows: evidence.EvidenceRow[], spans: OTelSpan[]) {
  const byId = new Map(rows.map((row) => [row.id, row]))
  // Resolve over the loaded trace once so linked loads and successful reads
  // share the same owner as the trace's Skill summary.
  const { counted, linkedNames } = resolveCountedSkillSpans(spans)
  for (const span of counted) {
    const row = byId.get(span.span_id)
    const name =
      linkedNames.get(span) ?? resolveSkillSpanInfo(span.attributes ?? {})?.name
    if (
      row &&
      name &&
      /^[\p{L}\p{N}][\p{L}\p{N}_.-]{0,119}$/u.test(name) &&
      !/^(?:unknown|undefined|null|filtered|redacted)$/i.test(name)
    )
      row.skill = name
  }
  for (const span of spans) {
    const row = byId.get(span.span_id)
    if (!row || !span.attributes) continue
    const media = mediaTypes(span.attributes)
    if (media.length) row.media = media
  }
  return rows
}

export function nativeSpans(items: OTelSpan[], masked = false) {
  const rows = evidence.nativeSpans(items)
  if (masked) return rows
  const spans = items.map((item) =>
    item.status || item.status_code === undefined
      ? item
      : { ...item, status: { code: String(item.status_code), message: "" } }
  )
  return withSignals(rows, spans)
}

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
}

// Only tool observations and explicitly instrumented generic spans own
// Skill calls. Model messages mentioning a tool carry no execution evidence.
function observationSpan(item: LangfuseObservation): OTelSpan {
  const attrs: Record<string, unknown> = {
    "langfuse.observation.input": item.input,
    "langfuse.observation.output": item.output,
    "langfuse.observation.level": item.level?.toUpperCase(),
  }
  const type = item.type?.toUpperCase()
  if (type === "TOOL" || type === "SPAN") {
    const metadata = record(item.metadata) ? item.metadata : {}
    const nested = record(metadata.attributes) ? metadata.attributes : {}
    for (const [key, value] of Object.entries({ ...metadata, ...nested })) {
      if (
        /^(?:agentic\.|gen_ai\.(?:tool\.|skill\.|operation\.name|span\.kind)|code\.tool\.exit_code)/.test(
          key
        )
      )
        attrs[key] = value
    }
    if (type === "TOOL") {
      attrs["gen_ai.span.kind"] ??= "TOOL"
      attrs["gen_ai.operation.name"] ??= "execute_tool"
      attrs["gen_ai.tool.name"] ??= item.name
      // Only a known reader's input is an argument fallback. Preserve the
      // shared reader's classification without serializing entire histories.
      const tool = attrs["gen_ai.tool.name"]
      if (
        typeof tool === "string" &&
        /^(?:read|read_?file|bash|shell_command|exec_command|exec)$/i.test(tool)
      ) {
        if (record(item.input)) {
          const { path, file_path, filePath, cmd, command } = item.input
          const file = [path, file_path, filePath].find(
            (v) => typeof v === "string"
          )
          const script = command ?? cmd
          if (typeof script === "string")
            attrs["gen_ai.tool.call.arguments"] ??= JSON.stringify({
              command: script,
            })
          else if (file)
            attrs["gen_ai.tool.call.arguments"] ??= JSON.stringify({
              path: file,
            })
        } else if (typeof item.input === "string")
          attrs["gen_ai.tool.call.arguments"] ??= item.input
      }
    }
  }
  return {
    trace_id: item.traceId ?? "",
    span_id: item.id,
    name: item.name ?? "",
    start_time_unix_nano: item.startTime,
    end_time_unix_nano: item.endTime ?? undefined,
    status: { code: item.statusCode ?? "", message: "" },
    attributes: attrs,
  }
}

export function langfuseSpans(items: LangfuseObservation[], masked = false) {
  const rows = evidence.langfuseSpans(items)
  return masked ? rows : withSignals(rows, items.map(observationSpan))
}
