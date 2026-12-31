import { parseTimestampNs } from "../../components/traces-otel/format.ts"
import type {
  PricingExplainRuleEntry,
  PricingExplainVersionStatus,
  PricingOverrideReason,
  PricingRule,
  PricingRuleGroupHistory,
  PricingRuleKind,
  PricingRuleSummaryRef,
} from "./types.ts"

export function versionStatusBadgeClass(
  status: PricingExplainVersionStatus
): string {
  switch (status) {
    case "current":
      return "border-emerald-500/30 bg-emerald-500/15 text-emerald-800 dark:text-emerald-300"
    case "scheduled":
      return "border-blue-500/30 bg-blue-500/15 text-blue-800 dark:text-blue-300"
    case "shadowed":
      return "border-amber-500/30 bg-amber-500/15 text-amber-900 dark:text-amber-300"
    case "fallback":
      return "border-border bg-muted/40 text-muted-foreground"
    case "past":
    default:
      return "border-transparent bg-secondary text-secondary-foreground"
  }
}

const RULE_PRIORITY: Record<PricingRuleKind, number> = {
  subscription: 500,
  manual: 400,
  alias: 300,
  reference: 100,
}

export type GroupedRuleStatus = PricingExplainVersionStatus

export interface GroupedPricingRuleVersion {
  rule: PricingRule
  status: GroupedRuleStatus
  effectiveInterval: { start: string | null; end: string | null } | null
  effectiveIntervals: Array<{ start: string | null; end: string | null }>
  overriddenBy: PricingRuleSummaryRef | null
  overrideReason: PricingOverrideReason | null
  unitTokens: number | null
}

export interface PricingRuleGroup {
  key: string
  provider: string
  model: string
  rules: PricingRule[]
  versions: GroupedPricingRuleVersion[]
  serverHistory: PricingRuleGroupHistory | null
  externalWinner: PricingExplainRuleEntry | null
  hasInvalidPriceConfiguration: boolean
}

function compareRuleVersionsDesc(
  left: PricingRule,
  right: PricingRule
): number {
  const leftPriority = RULE_PRIORITY[left.kind]
  const rightPriority = RULE_PRIORITY[right.kind]
  if (leftPriority !== rightPriority) return rightPriority - leftPriority
  const leftNs = parseTimestampNs(left.effectiveFrom)
  const rightNs = parseTimestampNs(right.effectiveFrom)
  if (leftNs !== rightNs) {
    if (leftNs === null) return 1
    if (rightNs === null) return -1
    return leftNs > rightNs ? -1 : 1
  }
  const leftCreated = parseTimestampNs(left.createdAt)
  const rightCreated = parseTimestampNs(right.createdAt)
  if (leftCreated !== rightCreated) {
    if (leftCreated === null) return 1
    if (rightCreated === null) return -1
    return leftCreated > rightCreated ? -1 : 1
  }
  return left.uuid.localeCompare(right.uuid)
}

function annotateGroupVersionsFromServer(
  rules: readonly PricingRule[],
  history: PricingRuleGroupHistory
): GroupedPricingRuleVersion[] {
  const byUuid = new Map(
    history.savedVersions
      .filter((entry) => Boolean(entry.uuid))
      .map((entry) => [entry.uuid!, entry])
  )
  return rules.map((rule) => {
    const serverEntry = byUuid.get(rule.uuid)
    const matchedIntervals = history.intervals
      .filter(
        (interval) =>
          interval.uuid === rule.uuid ||
          interval.matchedRule?.uuid === rule.uuid
      )
      .map((interval) => ({ start: interval.start, end: interval.end }))
    return {
      rule,
      status: serverEntry?.status ?? "shadowed",
      effectiveInterval: matchedIntervals[0] ?? null,
      effectiveIntervals: matchedIntervals,
      overriddenBy: serverEntry?.overriddenBy ?? null,
      overrideReason: serverEntry?.overrideReason ?? null,
      unitTokens: serverEntry?.unitTokens ?? null,
    }
  })
}

function annotateGroupVersionsLocally(
  rules: readonly PricingRule[],
  now: Date
): GroupedPricingRuleVersion[] {
  const nowNs = BigInt(now.getTime()) * 1_000_000n
  const parsed = rules.map((rule) => ({
    rule,
    priority: RULE_PRIORITY[rule.kind],
    effNs: parseTimestampNs(rule.effectiveFrom),
  }))

  let winner: (typeof parsed)[number] | null = null
  for (const item of parsed) {
    if (item.effNs === null || item.effNs > nowNs) continue
    if (
      !winner ||
      item.priority > winner.priority ||
      (item.priority === winner.priority && item.effNs > winner.effNs!)
    ) {
      winner = item
    }
  }

  return parsed.map((item) => {
    let effectiveInterval: { start: string; end: string | null } | null = null
    if (item.effNs !== null) {
      const blockedAtStart = parsed.some(
        (other) =>
          other.rule.uuid !== item.rule.uuid &&
          other.effNs !== null &&
          other.priority > item.priority &&
          other.effNs <= item.effNs!
      )
      if (!blockedAtStart) {
        let nextEndNs: bigint | null = null
        let nextEndIso: string | null = null
        for (const other of parsed) {
          if (
            other.rule.uuid === item.rule.uuid ||
            other.effNs === null ||
            other.priority < item.priority ||
            other.effNs <= item.effNs!
          ) {
            continue
          }
          if (nextEndNs === null || other.effNs < nextEndNs) {
            nextEndNs = other.effNs
            nextEndIso = other.rule.effectiveFrom
          }
        }
        effectiveInterval = {
          start: item.rule.effectiveFrom,
          end: nextEndIso,
        }
      }
    }

    let status: GroupedRuleStatus
    let overrideReason: PricingOverrideReason | null = null
    if (item.effNs !== null && item.effNs > nowNs) {
      status = "scheduled"
    } else if (
      winner &&
      item.priority === winner.priority &&
      item.effNs === winner.effNs
    ) {
      status = "current"
    } else if (winner && item.priority < winner.priority) {
      status = "shadowed"
      overrideReason =
        winner.rule.kind === "subscription"
          ? "subscription_marker_active"
          : "higher_priority_tier"
    } else {
      status = "past"
      overrideReason = "newer_effective_from"
    }

    return {
      rule: item.rule,
      status,
      effectiveInterval,
      effectiveIntervals: effectiveInterval ? [effectiveInterval] : [],
      overriddenBy: null,
      overrideReason,
      unitTokens: null,
    }
  })
}

export interface GroupPricingRulesOptions {
  ruleHistory?: readonly PricingRuleGroupHistory[]
  now?: Date
}

/**
 * Group active Space pricing rules by canonical exact (provider, model).
 * Uses server-resolved single-batch `ruleHistory` when provided so catalog and
 * legacy precedence always matches `/model-pricing/explain` and `normalize_usage`.
 */
export function groupPricingRules(
  rules: readonly PricingRule[],
  options: GroupPricingRulesOptions | Date = {}
): PricingRuleGroup[] {
  const { ruleHistory, now = new Date() } =
    options instanceof Date ? { ruleHistory: undefined, now: options } : options
  const historyByKey = new Map<string, PricingRuleGroupHistory>()
  if (ruleHistory) {
    for (const entry of ruleHistory) {
      historyByKey.set(
        JSON.stringify([entry.requestedProvider, entry.requestedModel]),
        entry
      )
    }
  }
  const groups = new Map<
    string,
    { key: string; provider: string; model: string; rules: PricingRule[] }
  >()
  for (const rule of rules) {
    const key = JSON.stringify([rule.provider, rule.model])
    let group = groups.get(key)
    if (!group) {
      group = {
        key,
        provider: rule.provider,
        model: rule.model,
        rules: [],
      }
      groups.set(key, group)
    }
    group.rules.push(rule)
  }
  return [...groups.values()].map((group) => {
    group.rules.sort(compareRuleVersionsDesc)
    const serverHistory = historyByKey.get(group.key) ?? null
    const matched = serverHistory?.resolution.matchedRule ?? null
    const externalWinner =
      serverHistory?.resolution.status === "matched" &&
      matched &&
      matched.origin !== "space_rule"
        ? matched
        : null
    return {
      ...group,
      versions: serverHistory
        ? annotateGroupVersionsFromServer(group.rules, serverHistory)
        : annotateGroupVersionsLocally(group.rules, now),
      serverHistory,
      externalWinner,
      hasInvalidPriceConfiguration:
        serverHistory?.hasInvalidPriceConfiguration ?? false,
    }
  })
}
