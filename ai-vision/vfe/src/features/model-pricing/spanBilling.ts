import type { OTelSpan } from "../../components/traces-otel/types.ts"
import { knownPricingIdentity } from "./presentation.ts"
import { toExactUtcIso } from "./timeFormat.ts"

const CANONICAL_MODEL_FIELDS = [
  "gen_ai.request.model",
  "gen_ai.response.model",
  "langfuse.observation.model.name",
  "llm.model_name",
] as const

const CANONICAL_PROVIDER_FIELDS = [
  "gen_ai.provider.name",
  "gen_ai.system",
] as const

export type SpanBillingMode = "pay_as_you_go" | "subscription"

export interface SpanBillingIdentity {
  provider: string | null
  model: string | null
  responseModel: string | null
  rawProvider: string | null
  rawModel: string | null
  observedAt: string | null
  billingMode: SpanBillingMode | null
}

export type SpanCostKind =
  | "non_additive"
  | "reported"
  | "subscription"
  | "partial"
  | "estimated"
  | "unknown"

export interface SpanCostClassification {
  kind: SpanCostKind
  total: string | null
  knownSubtotal: string | null
  currency: string
  nativeCurrency: string | null
  nativeTotal: string | null
  source: string | null
  pricingSource: string | null
  valuationBasis: string | null
  pricingVersion: string | null
  pricingEffectiveFrom: string | null
  catalogProvider: string | null
  catalogModel: string | null
  catalogSnapshot: string | null
  reason: string | null
  ownershipReason: string | null
  reportedCost: NonNullable<
    NonNullable<OTelSpan["usage"]>["cost"]
  >["reportedCost"]
  listPriceEquivalent: NonNullable<
    NonNullable<OTelSpan["usage"]>["cost"]
  >["listPriceEquivalent"]
  isExplicitZeroReported: boolean
}

function firstNonNull(
  attrs: Record<string, unknown>,
  keys: readonly string[]
): unknown {
  for (const key of keys) {
    if (attrs[key] !== null && attrs[key] !== undefined) return attrs[key]
  }
  return null
}

function asStringOrNull(value: unknown): string | null {
  return typeof value === "string" ? value : null
}

/**
 * Extract the canonical billing identity and observation time matching
 * backend observations.py + usage.py attribute precedence (request model ahead
 * of response model, never display-layer response-first shortcuts).
 */
export function extractSpanBillingIdentity(
  span: Pick<OTelSpan, "attributes" | "start_time_unix_nano">
): SpanBillingIdentity {
  const attrs = span.attributes ?? {}
  let rawModelValue = firstNonNull(attrs, CANONICAL_MODEL_FIELDS)
  const decisionType = attrs["agentic.decision.type"]
  const nativeDecision =
    decisionType === "model_routing" || decisionType === "tool_approval"
  if (
    nativeDecision &&
    !(typeof rawModelValue === "string" && rawModelValue.trim())
  ) {
    for (const key of [...CANONICAL_MODEL_FIELDS, "agentic.decision.model"]) {
      const candidate = attrs[key]
      if (typeof candidate === "string" && candidate.trim()) {
        rawModelValue = candidate
        break
      }
    }
  }
  if (!rawModelValue) {
    rawModelValue =
      attrs["gen_ai.request.model"] ||
      attrs["langfuse.observation.model.name"] ||
      null
  }
  let rawProviderValue = firstNonNull(attrs, CANONICAL_PROVIDER_FIELDS)
  if (!rawProviderValue) {
    rawProviderValue = attrs["gen_ai.provider.name"] || null
  }

  const rawProvider = asStringOrNull(rawProviderValue)
  const rawModel = asStringOrNull(rawModelValue)
  const responseModel = knownPricingIdentity(
    asStringOrNull(attrs["gen_ai.response.model"])
  )
  const rawMode = attrs["aivision.billing.mode"]
  const billingMode: SpanBillingMode | null =
    rawMode === "pay_as_you_go" || rawMode === "subscription" ? rawMode : null

  return {
    provider: knownPricingIdentity(rawProvider),
    model: knownPricingIdentity(rawModel),
    responseModel,
    rawProvider,
    rawModel,
    observedAt: toExactUtcIso(span.start_time_unix_nano),
    billingMode,
  }
}

/**
 * Classify a span's server-projected cost evidence while keeping reported 0,
 * subscription equivalents, partial known subtotals, and non-additive coverage
 * strictly distinct.
 */
export function classifySpanCost(
  span: Pick<OTelSpan, "usage" | "costCoverage">
): SpanCostClassification | null {
  const coverage = span.costCoverage
  const cost = span.usage?.cost
  if (!coverage && !cost) return null
  if (
    coverage &&
    coverage.billableCalls === 0 &&
    (cost?.total === null || cost?.total === undefined)
  ) {
    return null
  }

  const additive = coverage ? coverage.additive : true
  const currency = cost?.currency || coverage?.currency || "USD"
  const total = cost?.total ?? null
  const knownSubtotal =
    cost?.knownSubtotal ?? (additive ? (coverage?.knownSubtotal ?? null) : null)
  const reason =
    cost?.reason ??
    (coverage
      ? (Object.entries(coverage.unknownReasons).find(
          ([, count]) => count > 0
        )?.[0] ?? null)
      : null)

  let kind: SpanCostKind
  if (!additive) {
    kind = "non_additive"
  } else if (cost?.source === "reported" && total !== null) {
    kind = "reported"
  } else if (
    cost?.billingMode === "subscription" ||
    (coverage &&
      (coverage.subscriptionCalls ?? 0) > 0 &&
      coverage.knownCostCalls === 0 &&
      total === null)
  ) {
    kind = "subscription"
  } else if (total !== null) {
    kind = "estimated"
  } else if (knownSubtotal !== null) {
    kind = "partial"
  } else {
    kind = "unknown"
  }

  return {
    kind,
    total: additive ? total : null,
    knownSubtotal: additive ? knownSubtotal : null,
    currency,
    nativeCurrency: cost?.nativeCurrency ?? null,
    nativeTotal: cost?.nativeTotal ?? null,
    source: cost?.source ?? null,
    pricingSource: cost?.pricingSource ?? null,
    valuationBasis: cost?.valuationBasis ?? null,
    pricingVersion: cost?.pricingVersion ?? null,
    pricingEffectiveFrom: cost?.pricingEffectiveFrom ?? null,
    catalogProvider: cost?.catalogProvider ?? null,
    catalogModel: cost?.catalogModel ?? null,
    catalogSnapshot: cost?.catalogSnapshot ?? null,
    reason,
    ownershipReason: coverage?.ownershipReason ?? null,
    reportedCost: cost?.reportedCost ?? null,
    listPriceEquivalent: cost?.listPriceEquivalent ?? null,
    isExplicitZeroReported:
      kind === "reported" && total !== null && /^0(?:\.0+)?$/.test(total),
  }
}
