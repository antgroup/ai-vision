import type {
  LangfuseObservation,
  LangfuseSessionTrace,
  LangfuseTrace,
} from "@/agents/types/langfuse"
import {
  nanoDurationMs,
  parseTimestampMs,
  chronological,
} from "../../traces-otel/format.ts"
import { resolveToolSpanOutcome } from "../../traces-otel/spanContent.ts"
import {
  extractReportedSpanUsage,
  measurementNumber,
} from "../../traces-otel/spanUsage.ts"
import {
  getSessionTurnTokens,
  getTraceListUsageSummary,
} from "../../traces-otel/traceUsage.ts"
import type { NativeTraceListItem, OTelSpan } from "../../traces-otel/types"
import { reportedTotal } from "../../traces-otel/usage.ts"
import { getModelSpanPresentation } from "../shared/modelSpanPresentation.ts"

/** Local drill-down keys plus measured fields only. Never copy IO or metadata. */
export type EvidenceRow = {
  id: string
  name: string
  parentId: string | null
  status: "ok" | "error" | "unknown"
  durationMs: number | null
  tokens: number | null
  model: string | null
  startMs: number | null
  skill?: string | null
  media?: ("image" | "audio" | "video" | "document")[]
}

function startMs(timestamp?: string): number | null {
  return timestamp ? measurementNumber(parseTimestampMs(timestamp)) : null
}

// Only explicit status, level and exit codes count. Do not inspect result bodies.
function status(code?: number | string, attributes?: OTelSpan["attributes"]) {
  return resolveToolSpanOutcome(
    { status: { code: String(code ?? ""), message: "" }, attributes },
    undefined
  )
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

export function nativeSpans(spans: OTelSpan[]): EvidenceRow[] {
  return chronological(spans, (span) => span.start_time_unix_nano).map(
    ({ item: span, ns }) => {
      const nanos = measurementNumber(span.duration_nano)
      return {
        id: span.span_id,
        name: span.name ?? "",
        parentId:
          span.parent_span_id && !/^0+$/.test(span.parent_span_id)
            ? span.parent_span_id
            : null,
        status: status(span.status?.code ?? span.status_code, span.attributes),
        durationMs:
          nanoDurationMs(span.start_time_unix_nano, span.end_time_unix_nano) ??
          (nanos === null ? null : nanos / 1_000_000),
        tokens: measurementNumber(
          extractReportedSpanUsage(span.attributes).totalTokens
        ),
        model: getModelSpanPresentation(span).model,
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

export function langfuseSpans(items: LangfuseObservation[]): EvidenceRow[] {
  return chronological(items, (item) => item.startTime).map(({ item, ns }) => ({
    id: item.id,
    name: item.name ?? "",
    parentId: item.parentObservationId,
    status: status(item.statusCode ?? undefined, {
      "langfuse.observation.level": item.level?.toUpperCase(),
    }),
    durationMs:
      latencyMs(item.latency) ??
      nanoDurationMs(item.startTime, item.endTime ?? undefined),
    tokens: observationTokens(item),
    model: getModelSpanPresentation(item).model,
    startMs: ns === null ? null : Number(ns) / 1_000_000,
  }))
}
