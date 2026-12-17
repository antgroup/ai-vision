import type { LangfuseObservation } from "@/agents/types/langfuse"
import {
  messageContent,
  messageRole,
} from "@/components/traces-otel/spanContent"
import { spanIO } from "@/components/traces-otel/spanIO"
import { projectSpanMessages } from "@/components/traces-otel/spanMessageProjection"
import type { OTelSpan } from "@/components/traces-otel/types"
import {
  traceArtifactFields,
  traceMediaKind,
  traceMediaParts,
} from "@/components/traces/shared/traceMediaProjection"
import {
  resolveCountedSkillSpans,
  resolveSkillReadEvidence,
  resolveSkillSpanInfo,
} from "@/labs/skill/skillDisplay"
import * as evidence from "./evidence"

type Media = NonNullable<evidence.EvidenceRow["media"]>[number]

// Presence per call, including repeated history. Never infer media from
// span names, prose, or arbitrary objects nested in a tool payload.
function mediaTypes(attrs: Record<string, unknown>) {
  const types = new Set<Media>()
  function collect(value: unknown, fromArtifactField = false) {
    if (typeof value === "string" && !/^data:/i.test(value)) return
    for (const part of traceMediaParts(value, { fromArtifactField }) ?? []) {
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
    const messages = projectSpanMessages(attrs, field)
    if (!messages.length) collect(spanIO(attrs, field)?.value)
    for (const { value: message } of messages) {
      const role = messageRole(message)
      if (role === "user" || role === "assistant" || role === "tool") {
        collect(messageContent(message, { includeToolCalls: false }))
        // Only declared sibling files, never examples nested in message text.
        for (const key of traceArtifactFields) {
          if (Object.hasOwn(message, key)) collect(message[key], true)
        }
      }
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
  const { counted, linkedNames, failedReads } = resolveCountedSkillSpans(spans)
  // A failed entry read contributes a tool error, never a Skill load.
  for (const span of failedReads) {
    const row = byId.get(span.span_id)
    if (row?.callType === "tool") {
      row.status = "error"
      row.failedSkillRead = true
    }
  }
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
    // A failed Skill read may not count as usage. Resolve its own call
    // outcome independently of grouping and retain only the status.
    if (
      row.callType !== "model" &&
      (row.skill ||
        (Object.hasOwn(span.attributes, "agentic.skill.output") &&
          resolveSkillSpanInfo(span.attributes))) &&
      resolveSkillReadEvidence(span).call === "error"
    )
      row.status = "error"
    const media = mediaTypes(span.attributes)
    if (media.length) row.media = media
  }
  return rows
}

export function nativeSpans(items: OTelSpan[], masked = false) {
  const rows = evidence.nativeSpans(items, masked)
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
  const attrs = evidence.observationAttributes(item)
  attrs["langfuse.observation.input"] = item.input
  attrs["langfuse.observation.output"] = item.output
  if (item.type?.toUpperCase() === "TOOL") {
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
  const rows = evidence.langfuseSpans(items, masked)
  return masked ? rows : withSignals(rows, items.map(observationSpan))
}
