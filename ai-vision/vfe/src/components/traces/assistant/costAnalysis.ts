import { z } from "zod"
import type { CostCoverage } from "@/features/model-pricing/types"
import type { NativeTraceMetricsResponse } from "@/components/traces-otel/api"
import type { CostRankMode, GrowthDirection } from "./aggregateTypes.ts"
import { loadWindowPair, type WindowMetrics } from "./windowAnalysis.ts"

export type { CostRankMode, GrowthDirection }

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
export function scaledCosts(a: string, b: string) {
  const parts = [a, b].map((v) => v.split("."))
  const scale = Math.max(...parts.map((p) => p[1]?.length ?? 0))
  const [left, right] = parts.map(([whole, frac = ""]) =>
    BigInt(whole + frac.padEnd(scale, "0"))
  )
  return { left, right, scale }
}

export function costDelta(before: Measurement, now: Measurement) {
  const a = before.total,
    b = now.total
  if (
    a === null ||
    b === null ||
    before.coverage.currency !== now.coverage.currency
  )
    return null
  const { left, right, scale } = scaledCosts(a, b)
  const diff = right - left
  const text = (diff < 0n ? -diff : diff).toString().padStart(scale + 1, "0")
  return {
    sign: diff === 0n ? "" : diff < 0n ? "−" : "+",
    amount: scale ? text.slice(0, -scale) + "." + text.slice(-scale) : text,
  }
}

export function formatGrowthPercent(
  beforeAmount: string,
  afterAmount: string
): string | null {
  const { left, right } = scaledCosts(beforeAmount, afterAmount)
  if (left === 0n) return null
  const diff = right - left
  const sign = diff === 0n ? "" : diff < 0n ? "−" : "+"
  const absDiff = diff < 0n ? -diff : diff
  const hundredths = (absDiff * 10000n + left / 2n) / left
  return (
    sign +
    (hundredths / 100n).toString() +
    "." +
    (hundredths % 100n).toString().padStart(2, "0") +
    "%"
  )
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
  const groups = new Map<
    string | null,
    { calls: number; known: number; price: Measurement | null }
  >()
  // Combine missing names for the call counts only. Their individual
  // subtotals are never added on the client.
  for (const { value, callCount, usage } of data.groups) {
    const label = value?.trim() ? value : null
    const price = measure(
      { coverage: usage.costCoverage, total: usage.cost?.total },
      callCount
    )
    const previous = groups.get(label)
    groups.set(label, {
      calls: (previous?.calls ?? 0) + callCount,
      known: (previous?.known ?? 0) + price.coverage.knownCostCalls,
      price: previous ? null : price,
    })
  }
  return {
    ...measured,
    from: data.meta.from,
    to: data.meta.to,
    count: data.traceCount,
    models: Array.from(groups, ([label, g]) => ({ label, ...g })),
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
    : [
        {
          ...measure(source.kind === "window" ? {} : source.evidence),
          models: [],
        },
      ]
  const models = periods.flatMap((p) => p.models)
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
    // Keep every group available for follow-ups and cross-window attribution.
    // Only the summary limits the result to five models.
    let next = periods.length
    const analyzed = periods.map((period, i) => {
      const unpriced = period.models.some((g) => g.calls > g.known)
      const ranked = period.models
        .map((model) => ({
          ...model,
          missing: rates[next++].missing,
        }))
        .sort((a, b) => {
          if (unpriced) return b.missing - a.missing || b.calls - a.calls
          if (a.price && b.price) {
            const direction = costDelta(a.price, b.price)?.sign
            if (direction) return direction === "+" ? 1 : -1
          }
          return b.calls - a.calls
        })
      return { ...period, percent: rates[i].percent, models: ranked, unpriced }
    })
    const current = analyzed[analyzed.length - 1]
    return {
      kind: source.kind,
      currentTraceCount: pair?.current.count,
      totalRows: pair
        ? pair.previous.count + pair.current.count
        : periods[0].coverage.billableCalls,
      periods: analyzed,
      range: pair
        ? { from: pair.previous.from, to: pair.current.to }
        : undefined,
      // A price delta is meaningful only when both windows have complete totals.
      delta: pair ? costDelta(pair.previous, pair.current) : null,
      ranked: current.models.slice(0, 5),
      unpriced: current.unpriced,
    }
  } finally {
    await ava.dispose()
  }
}
export type CostAnalysis = Awaited<ReturnType<typeof analyzeCosts>>

export type CostEvidenceCheck =
  | { status: "ready"; currency: string }
  | { status: "empty" }
  | { status: "overlap" }
  | { status: "currency_mismatch"; currencies: string[] }
  | { status: "incomplete"; incompletePeriods: CostAnalysis["periods"] }

export type ModelSpendRow = {
  label: string | null
  beforeAmount: string
  afterAmount: string
  deltaSign: "" | "+" | "−"
  deltaAmount: string
  growthPercent: string | null
  zeroBaseline: boolean
  beforeCalls: number
  afterCalls: number
}

export type ModelSpendRanking =
  | {
      status: "ready"
      mode: CostRankMode
      growthDirection?: GrowthDirection
      currency: string
      rows: ModelSpendRow[]
      zeroBaselineModels: ModelSpendRow[]
      /** Comparable models before direction filtering (non-zero baseline count for growth mode). */
      eligibleCount: number
    }
  | Exclude<CostEvidenceCheck, { status: "ready" }>

export function comparisonTitleKey(
  mode: Exclude<CostRankMode, "current">,
  growthDirection?: GrowthDirection
):
  | "increase"
  | "decrease"
  | "movement"
  | "growth"
  | "growthDecrease"
  | "growthAbsolute" {
  if (mode === "growth") {
    if (growthDirection === "decrease") return "growthDecrease"
    if (growthDirection === "absolute") return "growthAbsolute"
  }
  return mode
}

export function noChangeMatchKey(
  mode: Exclude<CostRankMode, "current">,
  growthDirection: GrowthDirection | undefined,
  eligibleCount: number
):
  | "increase"
  | "decrease"
  | "movement"
  | "growth"
  | "growthIncrease"
  | "growthDecrease"
  | "growthAbsolute" {
  if (mode === "growth") {
    if (eligibleCount === 0) return "growth"
    if (growthDirection === "decrease") return "growthDecrease"
    if (growthDirection === "absolute") return "growthAbsolute"
    return "growthIncrease"
  }
  return mode
}

export function inspectCostEvidence(
  periods: CostAnalysis["periods"],
  includeModels = true
): CostEvidenceCheck {
  if (periods.every((p) => !p.coverage.billableCalls)) {
    return { status: "empty" }
  }
  if (
    periods.some(
      (p) =>
        !p.coverage.additive ||
        (includeModels &&
          p.models.some((m) => m.price && !m.price.coverage.additive))
    )
  ) {
    return { status: "overlap" }
  }
  const currencies = new Set<string>()
  for (const period of periods) {
    if (period.coverage.billableCalls > 0) {
      currencies.add(period.coverage.currency)
    }
    if (includeModels) {
      for (const model of period.models) {
        if (model.calls > 0 && model.price) {
          currencies.add(model.price.coverage.currency)
        }
      }
    }
  }
  if (currencies.size > 1) {
    return { status: "currency_mismatch", currencies: [...currencies].sort() }
  }
  const incompletePeriods = periods.filter(
    (p) =>
      p.coverage.billableCalls > 0 &&
      (p.total === null ||
        p.coverage.unknownCalls > 0 ||
        (includeModels &&
          p.models.some(
            (m) =>
              !m.price ||
              m.price.total === null ||
              m.price.coverage.unknownCalls > 0
          )))
  )
  if (incompletePeriods.length > 0) {
    return { status: "incomplete", incompletePeriods }
  }
  return { status: "ready", currency: [...currencies][0] ?? "USD" }
}

function compareAmountsDesc(a: string, b: string) {
  const { left, right } = scaledCosts(a, b)
  return left === right ? 0 : left > right ? -1 : 1
}

function compareLabelsAsc(a: string | null, b: string | null) {
  return (a ?? "").localeCompare(b ?? "")
}

// Re-rank across every returned model group before any UI or chat limits the
// view to five rows. Exact BigInt scaling avoids float rounding on tiny values
// and cross-multiplication compares growth rates without division loss.
export function rankModelSpend(
  result: CostAnalysis,
  mode: CostRankMode,
  options?: { periodIndex?: number; growthDirection?: GrowthDirection }
): ModelSpendRanking {
  if (mode === "current") {
    const selected =
      result.periods[options?.periodIndex ?? result.periods.length - 1]
    if (!selected) return { status: "empty" }
    const check = inspectCostEvidence([selected], true)
    if (check.status !== "ready") return check
    const rows: ModelSpendRow[] = selected.models
      .map((model) => {
        const amount = model.price!.total!
        return {
          label: model.label,
          beforeAmount: amount,
          afterAmount: amount,
          deltaSign: "" as const,
          deltaAmount: "0",
          growthPercent: null,
          zeroBaseline: false,
          beforeCalls: model.calls,
          afterCalls: model.calls,
        }
      })
      .sort(
        (a, b) =>
          compareAmountsDesc(a.afterAmount, b.afterAmount) ||
          b.afterCalls - a.afterCalls ||
          compareLabelsAsc(a.label, b.label)
      )
    return {
      status: "ready",
      mode,
      currency: check.currency,
      rows,
      zeroBaselineModels: [],
      eligibleCount: rows.length,
    }
  }

  if (result.periods.length < 2) return { status: "empty" }
  const [before, after] = result.periods
  const check = inspectCostEvidence([before, after], true)
  if (check.status !== "ready") return check

  const beforeMap = new Map(before.models.map((m) => [m.label, m]))
  const afterMap = new Map(after.models.map((m) => [m.label, m]))
  type Entry = {
    row: ModelSpendRow
    left: bigint
    right: bigint
    diff: bigint
    absDiff: bigint
  }
  const entries: Entry[] = []
  for (const label of new Set([...beforeMap.keys(), ...afterMap.keys()])) {
    const old = beforeMap.get(label)
    const now = afterMap.get(label)
    const beforeAmount = old?.price?.total ?? "0"
    const afterAmount = now?.price?.total ?? "0"
    const { left, right, scale } = scaledCosts(beforeAmount, afterAmount)
    const diff = right - left
    const absDiff = diff < 0n ? -diff : diff
    const deltaSign: "" | "+" | "−" = diff === 0n ? "" : diff < 0n ? "−" : "+"
    const digits = absDiff.toString().padStart(scale + 1, "0")
    const deltaAmount = scale
      ? digits.slice(0, -scale) + "." + digits.slice(-scale)
      : digits
    entries.push({
      row: {
        label,
        beforeAmount,
        afterAmount,
        deltaSign,
        deltaAmount,
        growthPercent: formatGrowthPercent(beforeAmount, afterAmount),
        zeroBaseline: left === 0n,
        beforeCalls: old?.calls ?? 0,
        afterCalls: now?.calls ?? 0,
      },
      left,
      right,
      diff,
      absDiff,
    })
  }

  const tieBreak = (a: Entry, b: Entry) =>
    compareAmountsDesc(a.row.deltaAmount, b.row.deltaAmount) ||
    compareAmountsDesc(a.row.afterAmount, b.row.afterAmount) ||
    b.row.afterCalls - a.row.afterCalls ||
    compareLabelsAsc(a.row.label, b.row.label)

  const compareSignedGrowthDesc = (a: Entry, b: Entry) => {
    const lhs = a.diff * b.left
    const rhs = b.diff * a.left
    return lhs === rhs ? 0 : lhs > rhs ? -1 : 1
  }
  const compareAbsGrowthDesc = (a: Entry, b: Entry) => {
    const lhs = a.absDiff * b.left
    const rhs = b.absDiff * a.left
    return lhs === rhs ? 0 : lhs > rhs ? -1 : 1
  }

  if (mode === "increase") {
    const rows = entries
      .filter((e) => e.diff > 0n)
      .sort(tieBreak)
      .map((e) => e.row)
    return {
      status: "ready",
      mode,
      currency: check.currency,
      rows,
      zeroBaselineModels: [],
      eligibleCount: entries.length,
    }
  }
  if (mode === "decrease") {
    const rows = entries
      .filter((e) => e.diff < 0n)
      .sort(tieBreak)
      .map((e) => e.row)
    return {
      status: "ready",
      mode,
      currency: check.currency,
      rows,
      zeroBaselineModels: [],
      eligibleCount: entries.length,
    }
  }
  if (mode === "movement") {
    const rows = entries
      .filter((e) => e.diff !== 0n)
      .sort(tieBreak)
      .map((e) => e.row)
    return {
      status: "ready",
      mode,
      currency: check.currency,
      rows,
      zeroBaselineModels: [],
      eligibleCount: entries.length,
    }
  }

  const direction = options?.growthDirection ?? "signed"
  const zeroEntries = entries
    .filter((e) => e.left === 0n)
    .sort(
      (a, b) =>
        compareAmountsDesc(a.row.afterAmount, b.row.afterAmount) ||
        b.row.afterCalls - a.row.afterCalls ||
        compareLabelsAsc(a.row.label, b.row.label)
    )
  const positiveZeroEntries = zeroEntries.filter((e) => e.right > 0n)
  const zeroBaselineModels = (
    positiveZeroEntries.length > 0 ? positiveZeroEntries : zeroEntries
  ).map((e) => e.row)

  const eligible = entries.filter((e) => e.left > 0n)
  let selected: Entry[]
  if (direction === "increase") {
    selected = eligible
      .filter((e) => e.diff > 0n)
      .sort((a, b) => compareSignedGrowthDesc(a, b) || tieBreak(a, b))
  } else if (direction === "decrease") {
    selected = eligible
      .filter((e) => e.diff < 0n)
      .sort((a, b) => compareAbsGrowthDesc(a, b) || tieBreak(a, b))
  } else if (direction === "absolute") {
    selected = eligible
      .filter((e) => e.diff !== 0n)
      .sort((a, b) => compareAbsGrowthDesc(a, b) || tieBreak(a, b))
  } else {
    selected = eligible.sort(
      (a, b) => compareSignedGrowthDesc(a, b) || tieBreak(a, b)
    )
  }

  return {
    status: "ready",
    mode,
    growthDirection: direction,
    currency: check.currency,
    rows: selected.map((e) => e.row),
    zeroBaselineModels,
    eligibleCount: eligible.length,
  }
}
