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

/** Aggregate legacy measurements field by field, preserving missing values and provenance. */
export function getLegacyTraceDetailUsageSummary(
  spans: OTelSpan[]
): TraceUsageSummary {
  // Model calls with no measurements still belong in the denominator. Retain
  // measured legacy spans without model metadata, but ignore empty wrappers.
  const reported = spans
    .map((span) => ({ span, usage: extractReportedSpanUsage(span.attributes) }))
    .filter(
      ({ span, usage }) =>
        getModelSpanPresentation(span).operation !== null ||
        Object.values(usage).some((value) => value !== null)
    )
    .map(({ usage }) => usage)
  const count = (key: keyof ReportedSpanUsage) =>
    reported.length > 0 && reported.every((usage) => usage[key] !== null)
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
