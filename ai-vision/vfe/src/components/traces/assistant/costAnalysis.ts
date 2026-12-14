import { z } from "zod"
import type { CostCoverage } from "@/features/model-pricing/types"
import type { NativeTraceMetricsResponse } from "@/components/traces-otel/api"
import { loadWindowPair, type WindowMetrics } from "./windowAnalysis.ts"

// Only use server-issued amounts. No browser token pricing, addition of
// nested spans, or use of a subscription equivalent as a monetary total.
export type CostEvidence = {
  coverage?: CostCoverage | null
  total?: string | null
}
export type CostSource =
  | {
      kind: "window"
      range: { from: string; to: string }
      metrics: WindowMetrics
    }
  | { kind: "trace" | "session"; evidence: CostEvidence }
const count = z.number().int().nonnegative()
const decimal = z
  .string()
  .max(256)
  .regex(/^\d+(?:\.\d+)?$/)
const schema = z
  .object({
    billableCalls: count,
    knownCostCalls: count,
    unknownCalls: count,
    reportedCalls: count,
    manualCalls: count,
    aliasCalls: count,
    catalogCalls: count,
    referenceCalls: count,
    subscriptionCalls: count.optional(),
    knownSubtotal: decimal.nullable(),
    referenceSubtotal: decimal.nullable(),
    listPriceEquivalentSubtotal: decimal.nullable().optional(),
    currency: z.string().min(1),
    unknownReasons: z.record(z.string(), count),
    additive: z.boolean(),
  })
  .passthrough()

function measure({ coverage: raw, total }: CostEvidence, calls?: number) {
  const coverage: CostCoverage = schema.parse(raw)
  const {
    billableCalls,
    knownCostCalls,
    unknownCalls,
    subscriptionCalls = 0,
    additive,
  } = coverage
  if (
    (calls !== undefined && calls !== billableCalls) ||
    knownCostCalls + unknownCalls !== billableCalls ||
    subscriptionCalls > unknownCalls
  )
    throw new Error("Inconsistent cost coverage")
  const complete = additive && billableCalls > 0 && !unknownCalls
  return {
    coverage,
    total: complete ? decimal.nullable().parse(total ?? null) : null,
  }
}
type Measurement = ReturnType<typeof measure>

// Scale decimal strings as integers for comparisons only. Even a tiny
// non-zero cost may be lost when two amounts round to the same float.
export function costDelta(before: Measurement, now: Measurement) {
  const a = before.total,
    b = now.total
  if (
    a === null ||
    b === null ||
    before.coverage.currency !== "USD" ||
    now.coverage.currency !== "USD"
  )
    return null
  const parts = [a, b].map((v) => v.split("."))
  const scale = Math.max(...parts.map((p) => p[1]?.length ?? 0))
  const [left, right] = parts.map(([whole, frac = ""]) =>
    BigInt(whole + frac.padEnd(scale, "0"))
  )
  const diff = right - left
  const text = (diff < 0n ? -diff : diff).toString().padStart(scale + 1, "0")
  return {
    sign: diff === 0n ? "" : diff < 0n ? "−" : "+",
    amount: scale ? text.slice(0, -scale) + "." + text.slice(-scale) : text,
  }
}

function readCosts(data: NativeTraceMetricsResponse) {
  if (data.costsIncluded === false) throw new Error("Pricing evidence missing")
  const measured = measure(
    {
      coverage: data.costCoverage ?? data.usage?.costCoverage,
      total: data.usage?.cost?.total,
    },
    data.coverage.billableCalls
  )
  return {
    ...measured,
    from: data.meta.from,
    to: data.meta.to,
    count: data.traceCount,
    // Combine missing names for the call counts only. Their individual
    // subtotals are never added on the client.
    groups: data.groups.map((g) => ({
      label: g.value?.trim() ? g.value : null,
      ...measure(
        { coverage: g.usage.costCoverage, total: g.usage.cost?.total },
        g.callCount
      ),
    })),
  }
}

const QUERY = `
const result = data.map(r=>({
  id:r.id, percent:r.calls ? 100*r.known/r.calls : null,
  missing:r.calls-r.known
}));`
const rate = z.object({
  id: count,
  percent: z.number().min(0).max(100).nullable(),
  missing: count,
})
export async function analyzeCosts(
  source: CostSource,
  signal: AbortSignal,
  onFetched: (count: number) => void
) {
  signal.throwIfAborted()
  const pair =
    source.kind === "window"
      ? await loadWindowPair(
          source.range,
          source.metrics,
          signal,
          true,
          readCosts
        )
      : null
  if (pair) onFetched(pair.current.count)
  const periods = pair
    ? [pair.previous, pair.current]
    : [measure(source.kind === "window" ? {} : source.evidence)]
  const groups = new Map<
    string | null,
    { calls: number; known: number; price: Measurement | null }
  >()
  for (const g of pair?.current.groups ?? []) {
    const previous = groups.get(g.label)
    groups.set(g.label, {
      calls: (previous?.calls ?? 0) + g.coverage.billableCalls,
      known: (previous?.known ?? 0) + g.coverage.knownCostCalls,
      price: previous ? null : g,
    })
  }
  const models = Array.from(groups, ([label, g]) => ({ label, ...g }))
  const data = [
    ...periods.map(({ coverage: c }) => ({
      calls: c.billableCalls,
      known: c.knownCostCalls,
    })),
    ...models.map(({ calls, known }) => ({ calls, known })),
  ].map((row, id) => ({ ...row, id }))
  signal.throwIfAborted()
  const { AVA } = await import("@antv/ava/browser")
  signal.throwIfAborted()
  const ava = new AVA({
    llm: { model: "local" },
    engine: { type: "javascript" },
  })
  try {
    await ava.source({ type: "json", options: { data } })
    const response = await ava.query(
      QUERY,
      { maxRows: data.length, maxResultBytes: 4096 + data.length * 256 },
      signal
    )
    signal.throwIfAborted()
    const rates = z.array(rate).parse(response.data)
    if (
      response.truncated ||
      rates.length !== data.length ||
      rates.some((r, i) => r.id !== i)
    )
      throw new Error("Incomplete cost analysis")
    const unpriced = models.some((g) => g.calls > g.known)
    const ranked = models
      .map((model, i) => ({
        ...model,
        missing: rates[periods.length + i].missing,
      }))
      .sort((a, b) => {
        if (unpriced) return b.missing - a.missing || b.calls - a.calls
        if (a.price && b.price) {
          const direction = costDelta(a.price, b.price)?.sign
          if (direction) return direction === "+" ? 1 : -1
        }
        return b.calls - a.calls
      })
      .slice(0, 5)
    return {
      periods: periods.map((item, i) => ({
        ...item,
        percent: rates[i].percent,
      })),
      range: pair
        ? { from: pair.previous.from, to: pair.current.to }
        : undefined,
      // A price delta is meaningful only when both windows have complete totals.
      delta: pair ? costDelta(pair.previous, pair.current) : null,
      ranked,
      unpriced,
    }
  } finally {
    await ava.dispose()
  }
}
export type CostAnalysis = Awaited<ReturnType<typeof analyzeCosts>>
