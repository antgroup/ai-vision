import type {
  LangfuseObservation,
  LangfuseSessionTrace,
  LangfuseTrace,
} from "@/agents/types/langfuse"
import { langfuseContentAttributes } from "../../traces-lf/shared/langfuseContentAttributes.ts"
import {
  nanoDurationMs,
  parseTimestampMs,
  parseTimestampNs,
  chronological,
} from "../../traces-otel/format.ts"
import { resolveToolSpanOutcome } from "../../traces-otel/spanContent.ts"
import { spanIO } from "../../traces-otel/spanIO.ts"
import {
  extractReportedSpanUsage,
  measurementNumber,
} from "../../traces-otel/spanUsage.ts"
import {
  getSessionTurnTokens,
  getTraceListUsageSummary,
  normalizeParentSpanId,
  resolveNativeDecisionModel,
  resolveNativeSdkModel,
} from "../../traces-otel/traceUsage.ts"
import type { NativeTraceListItem, OTelSpan } from "../../traces-otel/types"
import { reportedTotal } from "../../traces-otel/usage.ts"
import { getModelSpanPresentation } from "../shared/modelSpanPresentation.ts"
import { resolveReportedInputKind } from "../shared/traceUserInput.ts"
import { resolveMcpSpanInfo } from "../../../labs/mcp/mcpSpanInfo.ts"

/** Local drill-down keys plus measured fields only. Never copy IO or metadata. */
export type EvidenceRow = {
  id: string
  name: string
  parentId: string | null
  parentMissing?: boolean
  status: "ok" | "error" | "unknown"
  callType?: "tool" | "model" | "other" | "unknown"
  durationMs: number | null
  tokens: number | null
  model: string | null
  startMs: number | null
  // Local only. Epoch milliseconds can round distinct starts to the same value.
  startNs?: string
  endNs?: string
  service?: string
  tool?: string
  mcp?: string
  skill?: string | null
  failedSkillRead?: boolean
  media?: ("image" | "audio" | "video" | "document")[]
}

function startMs(timestamp?: string): number | null {
  return timestamp ? measurementNumber(parseTimestampMs(timestamp)) : null
}

function status(
  code?: number | string,
  attributes?: OTelSpan["attributes"],
  output?: unknown
) {
  return resolveToolSpanOutcome(
    { status: { code: String(code ?? ""), message: "" }, attributes },
    output
  )
}

// Preserve reported operation kinds without guessing from a span's display name.
function callType(
  attrs: Record<string, unknown>,
  kind: string | undefined
): NonNullable<EvidenceRow["callType"]> {
  if (kind === "TOOL" || kind === "MCP") return "tool"
  if (kind === "GENERATION" || kind === "LLM" || kind === "EMBEDDING")
    return "model"
  if (
    kind &&
    ["AGENT", "CHAIN", "EVENT", "RETRIEVER", "WORKFLOW", "TASK"].includes(kind)
  )
    return "other"
  if (
    resolveMcpSpanInfo(attrs) ||
    Object.hasOwn(attrs, "gen_ai.tool.call.result") ||
    Object.hasOwn(attrs, "code.tool.exit_code")
  )
    return "tool"
  return "unknown"
}

function serviceName(resource: unknown, attrs: Record<string, unknown>) {
  const nested =
    resource && typeof resource === "object" && "attributes" in resource
      ? resource.attributes
      : resource
  const value =
    nested && typeof nested === "object" && "service.name" in nested
      ? nested["service.name"]
      : attrs["service.name"]
  return typeof value === "string" ? value.trim() : undefined
}

function callEvidence(
  code: number | string | undefined,
  attrs: Record<string, unknown>,
  masked: boolean,
  span: { start: bigint | null; end?: string | null; resource?: unknown },
  kind = resolveReportedInputKind(attrs)
) {
  const type = callType(attrs, kind)
  // Match the detail card's IO selection. The resolver only uses explicit
  // structured outcomes. Never interpret a model's generated JSON as a result.
  const result =
    type === "tool" && !masked ? spanIO(attrs, "output")?.value : undefined
  const evidence = { callType: type, status: status(code, attrs, result) }
  if (type !== "tool" || masked) return evidence
  const service = serviceName(span.resource, attrs)
  const end = span.end ? parseTimestampNs(span.end) : null
  const mcp = resolveMcpSpanInfo(attrs)
  const tool =
    mcp?.serverId && mcp.toolName
      ? `${mcp.serverId}.${mcp.toolName}`
      : [attrs["gen_ai.tool.name"], attrs["agentic.tool.name"]].find(
          (name): name is string => typeof name === "string" && !!name.trim()
        )
  return {
    ...evidence,
    ...(span.start !== null ? { startNs: span.start.toString() } : {}),
    ...(end !== null ? { endNs: end.toString() } : {}),
    ...(service ? { service } : {}),
    ...(tool ? { tool } : {}),
    ...(mcp?.serverId ? { mcp: mcp.serverId } : {}),
  }
}

export function nativeTraces(
  items: NativeTraceListItem[],
  session = false
): EvidenceRow[] {
  return items.map((item) => ({
    id: item.trace_id,
    name: item.name ?? "",
    parentId: null,
    status: status(item.status_code),
    durationMs: nanoDurationMs(
      item.start_time_unix_nano,
      item.end_time_unix_nano
    ),
    tokens: session
      ? getSessionTurnTokens(item)
      : getTraceListUsageSummary(item).totalTokens,
    // A trace can span several models. A single request label does not own the total.
    model: null,
    startMs: startMs(item.start_time_unix_nano),
  }))
}

export function nativeSpans(spans: OTelSpan[], masked = false): EvidenceRow[] {
  return chronological(spans, (span) => span.start_time_unix_nano).map(
    ({ item: span, ns }) => {
      const nanos = measurementNumber(span.duration_nano)
      const attrs = span.attributes ?? {}
      const usage = extractReportedSpanUsage(attrs)
      // Use the same total for decision classification and reporting.
      // Older spans may omit it. An explicit null stays unknown.
      const { total = usage.totalTokens } = span.usage ?? {}
      usage.totalTokens = measurementNumber(total)
      const kind = resolveReportedInputKind(attrs) ?? "SPAN"
      const decisionModel = resolveNativeDecisionModel(attrs, usage, kind)
      const call = callEvidence(
        span.status?.code ?? span.status_code,
        attrs,
        masked,
        { start: ns, end: span.end_time_unix_nano, resource: span.resource },
        decisionModel ? "GENERATION" : kind
      )
      const { model } = getModelSpanPresentation({
        attributes: attrs,
        model: decisionModel,
      })
      return {
        id: span.span_id,
        name: span.name ?? "",
        parentId: normalizeParentSpanId(span.parent_span_id),
        ...call,
        durationMs:
          nanoDurationMs(span.start_time_unix_nano, span.end_time_unix_nano) ??
          (nanos === null ? null : nanos / 1_000_000),
        tokens: usage.totalTokens,
        model:
          model ??
          (!masked && call.callType === "model"
            ? resolveNativeSdkModel(attrs)
            : null),
        startMs: ns === null ? null : Number(ns) / 1_000_000,
      }
    }
  )
}

function latencyMs(value: number | null) {
  const seconds = measurementNumber(value)
  return seconds === null ? null : measurementNumber(seconds * 1000)
}

/** Use list records before legacy usage hydration fills missing counts with 0. */
export function langfuseTraces(
  items: (LangfuseTrace | LangfuseSessionTrace)[]
): EvidenceRow[] {
  return items.map((item) => ({
    id: item.id,
    name: item.name ?? "",
    parentId: null,
    status: "unknown",
    durationMs: latencyMs(item.latency ?? null),
    tokens: reportedTotal(item),
    model: null,
    startMs: startMs(item.timestamp),
  }))
}

// The v1 compatibility response fills mandatory legacy fields with zero.
// When present, usageDetails retains the difference between zero and missing.
function observationTokens({
  usage,
  usageDetails,
}: LangfuseObservation & { usageDetails?: Record<string, number> | null }) {
  if (usage?.unit && usage.unit.toUpperCase() !== "TOKENS") return null
  return measurementNumber(usageDetails ? usageDetails.total : usage?.total)
}

// A generic observation can carry a more specific operation in its SDK
// metadata. Typed model observations do not own any embedded tool calls.
export function observationAttributes(
  item: LangfuseObservation,
  masked = false
) {
  const type = item.type?.toUpperCase()
  const attrs: Record<string, unknown> = {
    "langfuse.observation.level": item.level?.toUpperCase(),
  }
  if (type !== "SPAN") attrs["langfuse.observation.type"] = type
  if (masked || (type !== "TOOL" && type !== "SPAN")) return attrs
  const metadata = langfuseContentAttributes(item)
  const service = serviceName(
    metadata.resourceAttributes ??
      metadata.resource_attributes ??
      metadata.resource,
    metadata
  )
  if (service) attrs["service.name"] = service
  for (const [key, value] of Object.entries(metadata)) {
    if (
      key === "openinference.span.kind" ||
      key === "aivision.normalization.sources" ||
      key === "mcp.server_id" ||
      key === "mcp.server.name" ||
      key === "gen_ai.mcp.server.name" ||
      key === "mcp.tool_name" ||
      /^(?:agentic\.|gen_ai\.(?:tool\.|skill\.|operation\.name|span\.kind)|code\.tool\.exit_code)/.test(
        key
      )
    )
      attrs[key] = value
  }
  // A typed Langfuse tool can carry its MCP identifier in the operation name.
  if (type === "TOOL") attrs["gen_ai.tool.name"] ??= item.name
  attrs["langfuse.observation.output"] = item.output
  return attrs
}

export function langfuseSpans(
  items: LangfuseObservation[],
  masked = false
): EvidenceRow[] {
  return chronological(items, (item) => item.startTime).map(({ item, ns }) => ({
    id: item.id,
    name: item.name ?? "",
    parentId: item.parentObservationId,
    ...(item.parentMissing === true ? { parentMissing: true } : {}),
    ...callEvidence(
      item.statusCode ?? undefined,
      observationAttributes(item, masked),
      masked,
      { start: ns, end: item.endTime }
    ),
    durationMs:
      latencyMs(item.latency) ??
      nanoDurationMs(item.startTime, item.endTime ?? undefined),
    tokens: observationTokens(item),
    model: getModelSpanPresentation(item).model,
    startMs: ns === null ? null : Number(ns) / 1_000_000,
  }))
}
