import assert from "node:assert/strict"
import test from "node:test"
import {
  analyzeCosts,
  comparisonTitleKey,
  costDelta,
  formatGrowthPercent,
  inspectCostEvidence,
  noChangeMatchKey,
  rankModelSpend,
  type CostEvidence,
} from "../src/components/traces/assistant/costAnalysis.ts"
import type { NativeTraceMetricsResponse } from "../src/components/traces-otel/api.ts"
import type { CostCoverage } from "../src/features/model-pricing/types.ts"

const coverage: CostCoverage = {
  billableCalls: 2,
  knownCostCalls: 2,
  reportedCalls: 2,
  manualCalls: 0,
  aliasCalls: 0,
  catalogCalls: 0,
  referenceCalls: 0,
  unknownCalls: 0,
  knownSubtotal: "0",
  referenceSubtotal: null,
  unknownReasons: {},
  currency: "USD",
  additive: true,
}
async function read(
  evidence: CostEvidence,
  kind: "session" | "trace" = "trace"
) {
  const result = await analyzeCosts(
    { kind, evidence },
    new AbortController().signal,
    () => assert.fail("Details must not fetch window metrics")
  )
  return result.periods[0]
}

test("AVA uses the canonical session or trace coverage and preserves a reported zero", async () => {
  const before = await read({ coverage, total: "0" }, "session")
  assert.equal(before.total, "0")
  assert.equal(before.percent, 100)
  const after = await read({
    coverage: {
      ...coverage,
      knownCostCalls: 1,
      reportedCalls: 1,
      knownSubtotal: "0.000000001",
      unknownCalls: 1,
      unknownReasons: { usage_missing: 1 },
    },
    total: null,
  })
  assert.equal(after.percent, 50)
  assert.equal(after.coverage.knownSubtotal, "0.000000001")
  assert.equal(costDelta(before, after), null)
})

test("period differences never pass through floating point or mix currencies", () => {
  const previous = { coverage, total: "9007199254740993.000000000000000001" }
  const current = { coverage, total: "9007199254740993.0" }
  assert.deepEqual(costDelta(previous, current), {
    amount: "0.000000000000000001",
    sign: "−",
  })
  assert.deepEqual(
    costDelta({ coverage, total: "0.008856" }, { coverage, total: "0.009854" }),
    { amount: "0.000998", sign: "+" }
  )
  assert.equal(
    costDelta(previous, {
      ...current,
      coverage: { ...coverage, currency: "JPY" },
    }),
    null
  )
  assert.deepEqual(
    costDelta(
      { coverage: { ...coverage, currency: "JPY" }, total: "1200" },
      { coverage: { ...coverage, currency: "JPY" }, total: "1500" }
    ),
    { amount: "300", sign: "+" }
  )
  assert.equal(formatGrowthPercent("2", "6"), "+200.00%")
  assert.equal(formatGrowthPercent("80", "100"), "+25.00%")
  assert.equal(formatGrowthPercent("100", "40"), "−60.00%")
  assert.equal(formatGrowthPercent("0", "50"), null)
})

test("overlapping generations and subscription equivalents cannot produce a monetary delta", async () => {
  const nested = await read({
    coverage: { ...coverage, additive: false },
    total: "2",
  })
  const sub = await read({
    coverage: {
      ...coverage,
      unknownCalls: 2,
      knownCostCalls: 0,
      reportedCalls: 0,
      subscriptionCalls: 2,
      listPriceEquivalentCalls: 2,
      listPriceEquivalentSubtotal: "5.00",
      knownSubtotal: null,
      unknownReasons: { subscription_billing: 2 },
    },
  })
  assert.equal(nested.total, null)
  assert.equal(sub.total, null)
  assert.equal(sub.coverage.listPriceEquivalentSubtotal, "5.00")
  assert.equal(costDelta(sub, nested), null)
  await assert.rejects(read({ coverage: { ...coverage, knownCostCalls: 3 } }))
  await assert.rejects(read({ coverage, total: "Infinity" }))
})

function groupUsage(
  amount: string,
  calls: number,
  options?: { currency?: string; additive?: boolean; unknown?: number }
) {
  const unknown = options?.unknown ?? 0
  const additive = options?.additive ?? true
  const currency = options?.currency ?? "USD"
  const costCoverage: CostCoverage = {
    ...coverage,
    billableCalls: calls,
    knownCostCalls: calls - unknown,
    reportedCalls: calls - unknown,
    unknownCalls: unknown,
    unknownReasons: unknown ? { price_not_configured: unknown } : {},
    currency,
    additive,
    knownSubtotal: additive ? amount : null,
  }
  return {
    costCoverage,
    cost: { total: additive && !unknown ? amount : null },
  }
}

async function analyzeMockupWindow(options?: {
  currency?: string
  previousCurrency?: string
  previousAdditive?: boolean
  previousUnknown?: number
}) {
  const range = { from: "1792108800000", to: "1792112400000" }
  const cur = options?.currency ?? "USD"
  const prevCur = options?.previousCurrency ?? cur
  const prevAdditive = options?.previousAdditive ?? true
  const prevUnknown = options?.previousUnknown ?? 0
  const previousGroups = [
    { value: "model-a", amount: "2", calls: 2 },
    { value: "model-b", amount: "80", calls: 8 },
    { value: "model-c", amount: "100", calls: 10 },
    { value: "model-e", amount: "10", calls: 1 },
    { value: "model-f", amount: "50", calls: 5 },
    { value: "model-g", amount: "0.000002", calls: 1 },
  ]
  const currentGroups = [
    { value: "model-a", amount: "6", calls: 6 },
    { value: "model-b", amount: "100", calls: 10 },
    { value: "model-c", amount: "40", calls: 4 },
    { value: "model-d", amount: "50", calls: 5 }, // zero baseline (absent in previous)
    { value: "model-e", amount: "20", calls: 2 },
    { value: "model-f", amount: "50", calls: 5 },
    { value: "model-g", amount: "0.000008", calls: 4 }, // +300% tiny decimal growth
  ]
  return analyzeCosts(
    {
      kind: "window",
      range,
      metrics: {
        agent_product: "Codex",
        async load(params) {
          const isCurrent = params.from === Number(range.from)
          const rows = isCurrent ? currentGroups : previousGroups
          const currency = isCurrent ? cur : prevCur
          const additive = isCurrent ? true : prevAdditive
          const unknown = isCurrent ? 0 : prevUnknown
          const totalCalls = rows.reduce((s, r) => s + r.calls, 0)
          const data = {
            traceCount: rows.length,
            errorCount: 0,
            latencyMs: { count: 0, p95: null },
            meta: {
              ...params,
              filters: [],
              complete: true,
              timeBoundary: "fromInclusiveToExclusive",
            },
            coverage: {
              billableCalls: totalCalls,
              knownUsageCalls: totalCalls,
              knownTokens: 100,
            },
            usage: groupUsage(
              isCurrent ? "266.000008" : "242.000002",
              totalCalls,
              {
                currency,
                additive,
                unknown,
              }
            ),
            groups: rows.map((row, idx) => ({
              dimension: "model",
              value: row.value,
              callCount: row.calls,
              usage: groupUsage(row.amount, row.calls, {
                currency,
                additive,
                unknown: idx === 0 ? unknown : 0,
              }),
            })),
          } as NativeTraceMetricsResponse
          return { data }
        },
      },
    },
    new AbortController().signal,
    () => {}
  )
}

test("rankModelSpend re-ranks all models across all 5 modes using exact BigInt arithmetic", async () => {
  const result = await analyzeMockupWindow()
  // model-a ($6) and model-g ($0.000008) sit outside current top 5 by spend
  assert.ok(!result.ranked.some((m) => m.label === "model-g"))

  const current = rankModelSpend(result, "current")
  assert.equal(current.status, "ready")
  assert.deepEqual(
    current.rows.slice(0, 5).map((r) => r.label),
    ["model-b", "model-d", "model-f", "model-c", "model-e"]
  )

  const increase = rankModelSpend(result, "increase")
  assert.equal(increase.status, "ready")
  assert.deepEqual(
    increase.rows.map((r) => [
      r.label,
      r.deltaSign + r.deltaAmount,
      r.growthPercent,
    ]),
    [
      ["model-d", "+50", null],
      ["model-b", "+20", "+25.00%"],
      ["model-e", "+10", "+100.00%"],
      ["model-a", "+4", "+200.00%"],
      ["model-g", "+0.000006", "+300.00%"],
    ]
  )

  const decrease = rankModelSpend(result, "decrease")
  assert.equal(decrease.status, "ready")
  assert.deepEqual(
    decrease.rows.map((r) => [
      r.label,
      r.deltaSign + r.deltaAmount,
      r.growthPercent,
    ]),
    [["model-c", "−60", "−60.00%"]]
  )

  // Absolute movement ranks −60 above +50/+20/+10 while preserving the minus sign
  const movement = rankModelSpend(result, "movement")
  assert.equal(movement.status, "ready")
  assert.deepEqual(
    movement.rows
      .slice(0, 5)
      .map((r) => [r.label, r.deltaSign + r.deltaAmount]),
    [
      ["model-c", "−60"],
      ["model-d", "+50"],
      ["model-b", "+20"],
      ["model-e", "+10"],
      ["model-a", "+4"],
    ]
  )

  // Growth rate ranks tiny 0.000002 -> 0.000008 (+300%) and 2 -> 6 (+200%)
  // above 80 -> 100 (+25%), while excluding zero-baseline model-d explicitly
  const growth = rankModelSpend(result, "growth")
  assert.equal(growth.status, "ready")
  assert.deepEqual(
    growth.rows.map((r) => [r.label, r.growthPercent]),
    [
      ["model-g", "+300.00%"],
      ["model-a", "+200.00%"],
      ["model-e", "+100.00%"],
      ["model-b", "+25.00%"],
      ["model-f", "0.00%"],
      ["model-c", "−60.00%"],
    ]
  )
  assert.deepEqual(
    growth.zeroBaselineModels.map((r) => [
      r.label,
      r.deltaSign + r.deltaAmount,
    ]),
    [["model-d", "+50"]]
  )
})

test("ranking guardrails enforce overlap in previous period, mixed currencies, single native currency, and incomplete prior pricing", async () => {
  const prevOverlap = await analyzeMockupWindow({ previousAdditive: false })
  assert.deepEqual(inspectCostEvidence(prevOverlap.periods), {
    status: "overlap",
  })
  assert.deepEqual(rankModelSpend(prevOverlap, "movement"), {
    status: "overlap",
  })

  const mixedCurrency = await analyzeMockupWindow({
    currency: "JPY",
    previousCurrency: "USD",
  })
  assert.deepEqual(rankModelSpend(mixedCurrency, "growth"), {
    status: "currency_mismatch",
    currencies: ["JPY", "USD"],
  })

  const pureJpy = await analyzeMockupWindow({ currency: "JPY" })
  const jpyRank = rankModelSpend(pureJpy, "movement")
  assert.equal(jpyRank.status, "ready")
  assert.equal(jpyRank.currency, "JPY")
  assert.equal(jpyRank.rows[0].label, "model-c")

  const prevIncomplete = await analyzeMockupWindow({ previousUnknown: 1 })
  const incRank = rankModelSpend(prevIncomplete, "increase")
  assert.equal(incRank.status, "incomplete")
})

async function analyzeCustomWindow(
  previousGroups: { value: string; amount: string; calls: number }[],
  currentGroups: { value: string; amount: string; calls: number }[]
) {
  const range = { from: "1792108800000", to: "1792112400000" }
  const sum = (rows: { amount: string }[]) =>
    rows.reduce((acc, row) => acc + Number(row.amount), 0).toString()
  return analyzeCosts(
    {
      kind: "window",
      range,
      metrics: {
        agent_product: "Codex",
        async load(params) {
          const isCurrent = params.from === Number(range.from)
          const rows = isCurrent ? currentGroups : previousGroups
          const totalCalls = rows.reduce((s, r) => s + r.calls, 0)
          return {
            data: {
              traceCount: rows.length,
              errorCount: 0,
              latencyMs: { count: 0, p95: null },
              meta: {
                ...params,
                filters: [],
                complete: true,
                timeBoundary: "fromInclusiveToExclusive",
              },
              coverage: {
                billableCalls: totalCalls,
                knownUsageCalls: totalCalls,
                knownTokens: totalCalls * 10,
              },
              usage: groupUsage(sum(rows), totalCalls),
              groups: rows.map((row) => ({
                dimension: "model",
                value: row.value,
                callCount: row.calls,
                usage: groupUsage(row.amount, row.calls),
              })),
            } as NativeTraceMetricsResponse,
          }
        },
      },
    },
    new AbortController().signal,
    () => {}
  )
}

test("rankModelSpend exposes eligibleCount and direction keys so empty directional results stay distinct from all-zero baselines", async () => {
  // All 5 comparable models are flat or up, only model-d has zero baseline
  const noDecreases = await analyzeCustomWindow(
    [
      { value: "model-a", amount: "2", calls: 2 },
      { value: "model-b", amount: "80", calls: 8 },
      { value: "model-c", amount: "20", calls: 2 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "10", calls: 1 },
    ],
    [
      { value: "model-a", amount: "6", calls: 6 },
      { value: "model-b", amount: "100", calls: 10 },
      { value: "model-c", amount: "40", calls: 4 },
      { value: "model-d", amount: "50", calls: 5 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "10", calls: 1 },
    ]
  )
  const decRank = rankModelSpend(noDecreases, "growth", {
    growthDirection: "decrease",
  })
  assert.equal(decRank.status, "ready")
  assert.equal(decRank.growthDirection, "decrease")
  assert.equal(decRank.eligibleCount, 5)
  assert.deepEqual(decRank.rows, [])
  assert.deepEqual(
    decRank.zeroBaselineModels.map((m) => m.label),
    ["model-d"]
  )
  assert.equal(
    noChangeMatchKey("growth", decRank.growthDirection, decRank.eligibleCount),
    "growthDecrease"
  )

  // Inverse: all 5 comparable models decreased, only model-d has zero baseline
  const noIncreases = await analyzeCustomWindow(
    [
      { value: "model-a", amount: "6", calls: 6 },
      { value: "model-b", amount: "100", calls: 10 },
      { value: "model-c", amount: "100", calls: 10 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "20", calls: 2 },
    ],
    [
      { value: "model-a", amount: "2", calls: 2 },
      { value: "model-b", amount: "80", calls: 8 },
      { value: "model-c", amount: "40", calls: 4 },
      { value: "model-d", amount: "50", calls: 5 },
      { value: "model-s", amount: "50", calls: 5 },
      { value: "model-e", amount: "10", calls: 1 },
    ]
  )
  const incRank = rankModelSpend(noIncreases, "growth", {
    growthDirection: "increase",
  })
  assert.equal(incRank.status, "ready")
  assert.equal(incRank.growthDirection, "increase")
  assert.equal(incRank.eligibleCount, 5)
  assert.deepEqual(incRank.rows, [])
  assert.deepEqual(
    incRank.zeroBaselineModels.map((m) => m.label),
    ["model-d"]
  )
  assert.equal(
    noChangeMatchKey("growth", incRank.growthDirection, incRank.eligibleCount),
    "growthIncrease"
  )

  // Genuinely all zero baselines (empty previous period)
  const allZero = await analyzeCustomWindow(
    [],
    [
      { value: "model-d", amount: "50", calls: 5 },
      { value: "model-a", amount: "6", calls: 6 },
    ]
  )
  const zeroRank = rankModelSpend(allZero, "growth", {
    growthDirection: "decrease",
  })
  assert.equal(zeroRank.status, "ready")
  assert.equal(zeroRank.eligibleCount, 0)
  assert.deepEqual(zeroRank.rows, [])
  assert.equal(zeroRank.zeroBaselineModels.length, 2)
  assert.equal(
    noChangeMatchKey(
      "growth",
      zeroRank.growthDirection,
      zeroRank.eligibleCount
    ),
    "growth"
  )

  assert.equal(comparisonTitleKey("growth", "signed"), "growth")
  assert.equal(comparisonTitleKey("growth", "increase"), "growth")
  assert.equal(comparisonTitleKey("growth", "decrease"), "growthDecrease")
  assert.equal(comparisonTitleKey("growth", "absolute"), "growthAbsolute")
  assert.equal(comparisonTitleKey("movement"), "movement")
})
