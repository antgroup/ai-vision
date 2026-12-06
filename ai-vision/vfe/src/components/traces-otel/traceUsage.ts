import type { TFunction } from "i18next"
import { getModelSpanPresentation } from "../traces/shared/modelSpanPresentation.ts"
import {
  extractReportedSpanUsage,
  formatTokenCount,
  measurementNumber,
  type ReportedSpanUsage,
} from "./spanUsage.ts"
import type {
  NativeSessionListItem,
  NativeTraceListItem,
  NativeTraceUsageEvidence,
  OTelSpan,
} from "./types"

export type TraceUsageSummary = ReportedSpanUsage & {
  hasUsage: boolean
  knownSubtotal: number | null
  reportedCalls?: number
  modelCalls?: number
  unknownReason?: string | null
}

/** Read server evidence without summing spans or deriving a coverage denominator. */
export function getCanonicalTraceUsageSummary(
  evidence?: NativeTraceUsageEvidence
): TraceUsageSummary | null {
  const canonical = evidence?.usage
  if (!canonical) return null
  return canonicalUsageSummary(
    canonical,
    evidence.coverage?.billableCalls,
    evidence.reportedUsage?.total
  )
}

function canonicalUsageSummary(
  canonical: NonNullable<NativeTraceUsageEvidence["usage"]>,
  modelCalls: number | undefined,
  reported?: NonNullable<NativeTraceUsageEvidence["reportedUsage"]>["total"]
): TraceUsageSummary {
  const usage = {
    inputTokens: measurementNumber(canonical.input),
    outputTokens: measurementNumber(canonical.output),
    totalTokens: measurementNumber(canonical.total),
    cacheReadTokens: measurementNumber(canonical.cacheReadInput),
    cacheCreationTokens: measurementNumber(canonical.cacheWriteInput),
  }
  return {
    ...usage,
    hasUsage:
      (modelCalls ?? canonical.observationCount) !== 0 ||
      Object.values(usage).some((value) => value !== null),
    knownSubtotal:
      usage.totalTokens === null && reported && reported.reportedCalls > 0
        ? measurementNumber(reported.value)
        : null,
    reportedCalls: reported?.reportedCalls,
    modelCalls,
    unknownReason: canonical.unknownReason,
  }
}

const LEGACY_OPERATIONS: Record<string, string> = {
  chat: "GENERATION",
  text_completion: "GENERATION",
  embeddings: "EMBEDDING",
  embedding: "EMBEDDING",
  embed: "EMBEDDING",
  create_embedding: "EMBEDDING",
  execute_tool: "TOOL",
  invoke_agent: "AGENT",
  retrieval: "RETRIEVER",
}

const MODEL_OBSERVATION_KINDS = new Set(["GENERATION", "EMBEDDING"])
const NATIVE_DECISION_TYPES = new Set(["model_routing", "tool_approval"])
const DECISION_MODEL_KEYS = [
  "gen_ai.request.model",
  "gen_ai.response.model",
  "langfuse.observation.model.name",
  "llm.model_name",
  "agentic.decision.model",
]

function attrText(value: unknown): string {
  return typeof value === "string" ? value.trim() : ""
}

function attrObject(rawValue: unknown): Record<string, unknown> {
  let value = rawValue
  if (typeof value === "string") {
    try {
      value = JSON.parse(value)
    } catch {
      return {}
    }
  }
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function legacyOperationKind(value: unknown): string | null {
  const key = attrText(value).toLowerCase()
  return key && Object.hasOwn(LEGACY_OPERATIONS, key)
    ? LEGACY_OPERATIONS[key]
    : null
}

function normalizeParentSpanId(value: unknown): string | null {
  const parent = attrText(value)
  return parent && !/^0+$/.test(parent) ? parent : null
}

function isLegacyModelCallSpan(
  span: OTelSpan,
  usage: ReportedSpanUsage
): boolean {
  const attrs = span.attributes ?? {}
  const sources = attrObject(attrs["aivision.normalization.sources"])
  const hasExplicitOperation = !Object.hasOwn(sources, "gen_ai.operation.name")
  const explicitOperationKind = hasExplicitOperation
    ? legacyOperationKind(attrs["gen_ai.operation.name"])
    : null
  const rawKind =
    attrText(attrs["langfuse.observation.type"]) ||
    attrText(attrs["gen_ai.span.kind"]) ||
    attrText(attrs["openinference.span.kind"])
  let kind =
    explicitOperationKind ??
    (rawKind
      ? rawKind.toUpperCase()
      : (legacyOperationKind(attrs["gen_ai.operation.name"]) ?? "SPAN"))
  if (kind === "LLM") kind = "GENERATION"
  else if (kind === "CHAT") kind = "AGENT"

  if (MODEL_OBSERVATION_KINDS.has(kind)) return true

  // Match backend observations.py: decision spans only count when they are
  // explicit model-backed native decisions; policy decisions and unattributed
  // rollups must not fall through to the generic legacy usage check.
  const decisionType = attrText(attrs["agentic.decision.type"])
  if (decisionType || kind === "DECISION") {
    return (
      (kind === "SPAN" || kind === "DECISION") &&
      NATIVE_DECISION_TYPES.has(decisionType) &&
      (usage.inputTokens !== null ||
        usage.outputTokens !== null ||
        usage.totalTokens !== null) &&
      DECISION_MODEL_KEYS.some((key) => attrText(attrs[key]) !== "")
    )
  }

  // Identified non-model wrappers (invoke_agent, execute_tool, AGENT, TOOL,
  // RETRIEVER, CHAIN, etc.) must not count as model calls even if they repeat
  // descendant token usage.
  if (kind !== "SPAN") return false

  return (
    getModelSpanPresentation(span).operation !== null ||
    Object.values(usage).some((value) => value !== null)
  )
}

/** Aggregate legacy measurements field by field, preserving missing values and provenance. */
export function getLegacyTraceDetailUsageSummary(
  spans: OTelSpan[]
): TraceUsageSummary {
  const uniqueSpans: OTelSpan[] = []
  const spanIndexByKey = new Map<string, number>()
  const spanKey = (span: OTelSpan) =>
    span.span_id ? `${span.trace_id ?? ""}\0${span.span_id}` : ""

  for (const span of spans) {
    const key = spanKey(span)
    if (key) {
      const existing = spanIndexByKey.get(key)
      if (existing !== undefined) {
        uniqueSpans[existing] = span
        continue
      }
      spanIndexByKey.set(key, uniqueSpans.length)
    }
    uniqueSpans.push(span)
  }

  const parentKeyByKey = new Map<string, string | null>()
  for (const span of uniqueSpans) {
    const key = spanKey(span)
    if (!key) continue
    const parentId = normalizeParentSpanId(span.parent_span_id)
    parentKeyByKey.set(
      key,
      parentId ? `${span.trace_id ?? ""}\0${parentId}` : null
    )
  }

  // Model calls with no measurements still belong in the denominator. Retain
  // measured legacy spans without explicit non-model metadata, but exclude
  // identified non-model wrappers and empty spans.
  const eligible = uniqueSpans
    .map((span) => ({ span, usage: extractReportedSpanUsage(span.attributes) }))
    .filter(({ span, usage }) => isLegacyModelCallSpan(span, usage))

  const eligibleKeys = new Set(
    eligible.map(({ span }) => spanKey(span)).filter(Boolean)
  )
  let hasNestedCalls = false
  for (const { span } of eligible) {
    const key = spanKey(span)
    if (!key) continue
    const visited = new Set<string>([key])
    let parentKey = parentKeyByKey.get(key) ?? null
    while (parentKey && !visited.has(parentKey)) {
      if (eligibleKeys.has(parentKey)) {
        hasNestedCalls = true
        break
      }
      visited.add(parentKey)
      parentKey = parentKeyByKey.get(parentKey) ?? null
    }
    if (hasNestedCalls) break
  }

  const reported = eligible.map(({ usage }) => usage)
  const count = (key: keyof ReportedSpanUsage) =>
    !hasNestedCalls &&
    reported.length > 0 &&
    reported.every((usage) => usage[key] !== null)
      ? reported.reduce((total, usage) => total + usage[key]!, 0)
      : null
  const totalTokens = count("totalTokens")
  const totals = reported.flatMap((usage) =>
    usage.totalTokens === null ? [] : [usage.totalTokens]
  )
  return {
    ...legacyUsageSummary({
      totalTokens,
      inputTokens: count("inputTokens"),
      outputTokens: count("outputTokens"),
      cacheReadTokens: count("cacheReadTokens"),
      cacheCreationTokens: count("cacheCreationTokens"),
    }),
    hasUsage: reported.length > 0,
    knownSubtotal:
      totalTokens === null && totals.length > 0
        ? totals.reduce((total, value) => total + value, 0)
        : null,
    reportedCalls: totals.length,
    modelCalls: reported.length,
    unknownReason: hasNestedCalls ? "ambiguous_nested_generations" : null,
  }
}

export function getTraceListUsageSummary(
  trace: NativeTraceListItem
): TraceUsageSummary {
  const canonical = getCanonicalTraceUsageSummary(trace)
  if (canonical) return canonical

  return legacyUsageSummary({
    totalTokens: measurementNumber(
      trace["attributes.gen_ai.usage.total_tokens"]
    ),
    inputTokens: measurementNumber(
      trace["attributes.gen_ai.usage.input_tokens"]
    ),
    outputTokens: measurementNumber(
      trace["attributes.gen_ai.usage.output_tokens"]
    ),
    cacheReadTokens: null,
    cacheCreationTokens: null,
  })
}

export function getSessionListUsageSummary(
  session: NativeSessionListItem
): TraceUsageSummary {
  const { usage, coverage } = session
  if (usage) {
    return canonicalUsageSummary(
      usage,
      coverage?.billableCalls,
      coverage
        ? {
            value: coverage.knownTokens,
            reportedCalls: coverage.knownUsageCalls,
          }
        : undefined
    )
  }

  return legacyUsageSummary({
    totalTokens: measurementNumber(session.total_tokens),
    inputTokens: measurementNumber(session.input_tokens),
    outputTokens: measurementNumber(session.output_tokens),
    cacheReadTokens: null,
    cacheCreationTokens: null,
  })
}

function legacyUsageSummary(usage: ReportedSpanUsage): TraceUsageSummary {
  return {
    ...usage,
    hasUsage: Object.values(usage).some((value) => value !== null),
    knownSubtotal: null,
  }
}

function reportingCounts({ modelCalls, reportedCalls }: TraceUsageSummary) {
  return modelCalls !== undefined &&
    modelCalls > 0 &&
    reportedCalls !== undefined
    ? { count: modelCalls, reported: reportedCalls, total: modelCalls }
    : null
}

export function traceUsageNotes(usage: TraceUsageSummary, t: TFunction) {
  const reporting = reportingCounts(usage)
  const notes = reporting ? [t("nativeSpanUsage.reportedCalls", reporting)] : []
  if (usage.unknownReason === "ambiguous_nested_generations")
    notes.push(t("nativeSpanUsage.overlappingReportedUsage"))
  return notes
}

/** Compact usage for list rows and headers. Reporting is independent of completeness. */
export function compactTraceUsage(usage: TraceUsageSummary, t: TFunction) {
  const count = usage.totalTokens ?? usage.knownSubtotal
  const amount =
    count === null
      ? t("traceLabels.unknown")
      : t("nativeSpanUsage.count", { count, tokens: formatTokenCount(count) })
  const reporting = reportingCounts(usage)
  const indicators: string[] = []
  if (usage.totalTokens === null && usage.knownSubtotal !== null)
    indicators.push(t("metrics.framework.knownSubtotalLabel"))
  if (reporting && reporting.reported < reporting.total)
    indicators.push(t("nativeSpanUsage.partialCoverage", reporting))
  if (usage.unknownReason === "ambiguous_nested_generations")
    indicators.push(t("nativeSpanUsage.overlapCompact"))
  return { amount, indicators }
}

/** Expanded text for the onboarding verification report. */
export function traceUsageText(usage: TraceUsageSummary, t: TFunction): string {
  const value =
    usage.totalTokens !== null
      ? t("traceLabels.tokenCountValue", { count: usage.totalTokens })
      : usage.knownSubtotal !== null
        ? t("metrics.framework.knownSubtotal", {
            count: usage.knownSubtotal,
            tokens: usage.knownSubtotal.toLocaleString(),
          })
        : t("metrics.framework.totalUnknown")
  return [value, ...traceUsageNotes(usage, t)].join(" · ")
}
