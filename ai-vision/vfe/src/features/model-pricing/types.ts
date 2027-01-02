export interface CostCoverage {
  billableCalls: number
  knownCostCalls: number
  reportedCalls: number
  manualCalls: number
  aliasCalls: number
  catalogCalls: number
  referenceCalls: number
  partialCostSources?: Partial<
    Record<"manual" | "alias" | "catalog" | "reference", number>
  >
  subscriptionCalls?: number
  listPriceEquivalentCalls?: number
  unknownCalls: number
  knownSubtotal: string | null
  referenceSubtotal: string | null
  listPriceEquivalentSubtotal?: string | null
  listPriceEquivalentUnknownReasons?: Record<string, number>
  listPriceEquivalentSources?: Record<string, number>
  currency: string
  unknownReasons: Record<string, number>
  additive: boolean
  ownershipReason?: string
}

export interface PricingRates {
  input: string | null
  output: string | null
  cacheReadInput: string | null
  cacheWriteInput: string | null
  reasoning: string | null
}
export type PricingSyncSource = "auto" | "api" | "repository"
export type PricingCatalogSource =
  | "api"
  | "repository"
  | "local_repository"
  | "file"
  | "bundled"
export interface CatalogStatus {
  snapshotId: string | null
  fetchedAt: string | null
  modelCount: number
  status: "ready" | "empty" | "error"
  lastError: string | null
  scope: "global"
  warnings: string[]
  sourceType?: PricingCatalogSource
  sourceUrl?: string | null
  sourceRevision?: string | null
}
export interface PricingCandidate {
  provider: string
  model: string
  catalogSnapshot?: string | null
  canonicalModelId: string
  name: string
  rates: PricingRates
  supported: boolean
  unsupportedReasons: string[]
  reasons: string[]
  score: number
}
export type PricingRuleKind = "manual" | "alias" | "reference" | "subscription"
export interface PricingTariff {
  currency: string
  usdPerCurrencyUnit: string
  discount: string
  rates: Record<string, { price: string; per: string }>
  overrides: Array<{
    when: Record<string, unknown>
    rates: Record<string, { price: string; per: string }>
  }>
}
export interface PricingRuleInput {
  provider: string
  model: string
  kind: PricingRuleKind
  effectiveFrom: string
  rates?: PricingRates
  tariff?: PricingTariff
  estimateListPrice?: boolean
  catalogProvider?: string | null
  catalogModel?: string | null
  catalogSnapshot?: string | null
}
export interface PricingRule extends Omit<PricingRuleInput, "rates"> {
  uuid: string
  rates: Partial<PricingRates>
  version: string
  active: boolean
  createdAt: string
}
export interface PricingSummary {
  catalog: CatalogStatus
  rules: PricingRule[]
  canManage: boolean
  historyAt?: string
  ruleHistory?: PricingRuleGroupHistory[]
}
export interface PricingInventory {
  from: number
  to: number
  complete: true
  provider: "signoz"
  models: {
    provider: string | null
    model: string | null
    calls: number
    costCoverage: CostCoverage
  }[]
  costCoverage: CostCoverage
  scope: { agentProduct: string | null; agentUuid: string | null }
  warnings: string[]
}

export type PricingExplainOrigin = "space_rule" | "legacy" | "catalog"
export type PricingExplainRuleKind =
  | "subscription"
  | "manual"
  | "legacy"
  | "alias"
  | "catalog"
  | "reference"
export type PricingExplainStatus =
  | "matched"
  | "subscription"
  | "ambiguous"
  | "unknown"
export type PricingExplainVersionStatus =
  | "current"
  | "past"
  | "scheduled"
  | "shadowed"
  | "fallback"
export type PricingExplainValuationBasis =
  | "effective_price"
  | "current_catalog"
  | "subscription"

export type PricingExplainCode =
  | "highest_priority_tier"
  | "latest_effective_from"
  | "only_effective_rule"
  | "catalog_fallback"
  | "reference_overrides_unsupported_catalog"
  | "subscription_marker_active"
  | "explicit_subscription_mode"
  | "ambiguous_priority_and_effective_time"
  | "no_rule_effective_yet"
  | "no_price_configured"
  | "unsupported_rule"
  | "invalid_price_configuration"
  | "missing_required_rates"
  | "unknown_provider"
  | "unknown_model"

export type PricingOverrideReason =
  | "higher_priority_tier"
  | "newer_effective_from"
  | "subscription_marker_active"
  | "reference_overrides_unsupported_catalog"
  | "bypassed_by_pay_as_you_go_mode"
  | "bypassed_by_subscription_mode"
  | "ambiguous_tie"

export interface PricingRuleSummaryRef {
  id: string
  uuid: string | null
  version: string | null
  kind: PricingExplainRuleKind
  pricingSource: string
  priority: number | null
  effectiveFrom: string | null
}

export interface PricingExplainRuleEntry {
  id: string
  uuid: string | null
  version: string | null
  origin: PricingExplainOrigin
  kind: PricingExplainRuleKind
  pricingSource: string
  valuationBasis: PricingExplainValuationBasis
  priority: number | null
  currency: string
  unitTokens: number | null
  rates: Partial<PricingRates>
  tariff: PricingTariff | null
  estimateListPrice: boolean
  effectiveFrom: string | null
  createdAt: string | null
  catalogProvider: string | null
  catalogModel: string | null
  catalogSnapshot: string | null
  unsupportedReason: string | null
  invalid: boolean
  invalidReason: string | null
}

export interface PricingExplainSavedVersion extends PricingExplainRuleEntry {
  status: PricingExplainVersionStatus
  isSelected: boolean
  isCompeting: boolean
  overriddenBy: PricingRuleSummaryRef | null
  overrideReason: PricingOverrideReason | null
}

export interface PricingExplainListPriceEquivalent {
  available: boolean
  reason: string | null
  pricingSource: string | null
  valuationBasis: string | null
  provider: string | null
  model: string | null
  currency: string
  unitTokens: number | null
  rates: Partial<PricingRates>
  catalogProvider: string | null
  catalogModel: string | null
  catalogSnapshot: string | null
  version: string | null
  omittedConditions: string | null
  publisherTariff: Record<string, unknown> | null
}

export interface PricingExplainResolution {
  status: PricingExplainStatus
  reason: string | null
  explanationCode: PricingExplainCode
  why: {
    code: PricingExplainCode
    summary: string
    winningPriority: number | null
    winningEffectiveFrom: string | null
    bypassedUnsupportedCatalog: PricingRuleSummaryRef | null
    shadowedCount: number
    competingCount: number
  }
  billingMode: "pay_as_you_go" | "subscription" | null
  pricingSource: string | null
  valuationBasis: PricingExplainValuationBasis | null
  effectiveFrom: string | null
  version: string | null
  uuid: string | null
  currency: string | null
  unitTokens: number | null
  rates: Partial<PricingRates> | null
  tariff: PricingTariff | null
  catalogProvider: string | null
  catalogModel: string | null
  catalogSnapshot: string | null
  matchedRule: PricingExplainRuleEntry | null
  competingRules: PricingExplainRuleEntry[]
  listPriceEquivalent: PricingExplainListPriceEquivalent | null
}

export interface PricingExplainInterval {
  start: string | null
  end: string | null
  containsSelectedAt: boolean
  status: PricingExplainStatus
  reason: string | null
  explanationCode: PricingExplainCode
  transitionReason: PricingOverrideReason | PricingExplainCode | null
  pricingSource: string | null
  valuationBasis: PricingExplainValuationBasis | null
  effectiveFrom: string | null
  version: string | null
  uuid: string | null
  currency: string | null
  unitTokens: number | null
  rates: Partial<PricingRates> | null
  tariff: PricingTariff | null
  catalogProvider: string | null
  catalogModel: string | null
  catalogSnapshot: string | null
  matchedRule: PricingExplainRuleEntry | null
  competingRules: PricingExplainRuleEntry[]
}

export interface PricingRuleGroupHistory {
  provider: string | null
  model: string | null
  requestedProvider: string
  requestedModel: string
  at: string
  valuationContext: "current_configuration"
  hasInvalidPriceConfiguration: boolean
  resolution: PricingExplainResolution
  savedVersions: PricingExplainSavedVersion[]
  intervals: PricingExplainInterval[]
}

export interface ModelPricingExplain {
  provider: string | null
  model: string | null
  requestedProvider: string
  requestedModel: string
  requestedResponseModel: string | null
  at: string
  requestedAt: string | null
  billingMode: "pay_as_you_go" | "subscription" | null
  valuationContext: "current_configuration"
  hasInvalidPriceConfiguration: boolean
  resolution: PricingExplainResolution
  savedVersions: PricingExplainSavedVersion[]
  intervals: PricingExplainInterval[]
  warnings: string[]
}

export interface PricingRuleDeletePreviewPaired {
  billableCalls: number
  pairedCalls: number
  unpairedBeforeOnlyCalls: number
  unpairedAfterOnlyCalls: number
  unpairedBothCalls: number
  currency: string
  additive: boolean
  ownershipReason: string | null
  beforeSubtotal: string | null
  afterSubtotal: string | null
  delta: string | null
}

export interface PricingRuleDeletePreviewFallbackTarget {
  pricingSource: string
  version: string | null
  effectiveFrom: string | null
  calls: number
}

export interface PricingRuleDeletePreviewImpact {
  billableCalls: number
  affectedCalls: number
  unaffectedCalls: number
  fallbackCalls: number
  newlyUnpricedCalls: number
  newlyPricedCalls: number
  otherChangedCalls: number
  firstAffectedAt: string | null
  lastAffectedAt: string | null
  fallbackTargets: PricingRuleDeletePreviewFallbackTarget[]
  newlyUnpricedReasons: Record<string, number>
  before: CostCoverage
  after: CostCoverage
  paired: PricingRuleDeletePreviewPaired
}

export interface PricingRuleDeletePreviewAgentImpact {
  agentUuid: string
  name: string
  agentProduct: string | null
  billableCalls: number
  affectedCalls: number
  fallbackCalls: number
  newlyUnpricedCalls: number
  newlyPricedCalls: number
  otherChangedCalls: number
  firstAffectedAt: string | null
  lastAffectedAt: string | null
  pairedCalls: number
  pairedDelta: string | null
  additive: boolean
  ownershipReason: string | null
}

export interface PricingRuleDeletePreviewUnsupportedSource {
  sourceSystem: string
  agentCount: number
  agents: { uuid: string; name: string; agentProduct: string }[]
  spaceBinding: boolean
}

export interface PricingRuleDeletePreview {
  rule: PricingRule
  window: { from: number; to: number; maxDays: number }
  scope: {
    deletionScope: "space"
    agentUuid: string | null
    agentName: string | null
    agentProduct: string | null
  }
  availableAgents: {
    uuid: string
    name: string
    agentProduct: string
    sourceSystem: string | null
    supported: boolean
  }[]
  coverage: {
    telemetryEvaluated: boolean
    complete: boolean
    provider: "signoz" | null
    partialReasons: string[]
    unsupportedSources: PricingRuleDeletePreviewUnsupportedSource[]
  }
  pricingConfigVersion: string
  previewToken: string
  impact: PricingRuleDeletePreviewImpact | null
  overall: {
    before: CostCoverage
    after: CostCoverage
    paired: PricingRuleDeletePreviewPaired
  } | null
  agents: PricingRuleDeletePreviewAgentImpact[]
  warnings: string[]
}
