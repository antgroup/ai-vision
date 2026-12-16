import assert from "node:assert/strict"
import test from "node:test"
import {
  analyzeCosts,
  costDelta,
  type CostEvidence,
} from "../src/components/traces/assistant/costAnalysis.ts"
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
