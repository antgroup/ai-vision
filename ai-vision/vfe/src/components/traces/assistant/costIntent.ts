import { parseCostIntent, type SpendIntent } from "./costParser.ts"

export type { SpendIntent }

// Keep pricing questions, usage scenarios, and any pending excerpt consent on
// the local Cost path using the single authoritative billing parser.
export function costIntent(question: string): SpendIntent {
  return parseCostIntent(question, { allowModelTokens: true }).billingRoute
}

export function asksCost(question: string): boolean {
  return parseCostIntent(question, { allowModelTokens: true }).routesToCost
}
