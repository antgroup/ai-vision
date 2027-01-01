import assert from "node:assert/strict"
import test from "node:test"
import { createRequire } from "node:module"
import {
  formatHalfOpenInterval,
  formatIsoWithLocalOffset,
  formatTimestampWithOffset,
  formatUtcOffsetAt,
  isInstantInHalfOpenInterval,
  preservePricingInstant,
  resolveLocalDateTimeInput,
  toExactUtcIso,
  toLocalDateTimeInputValue,
} from "../src/features/model-pricing/timeFormat.ts"
import {
  classifySpanCost,
  extractSpanBillingIdentity,
} from "../src/features/model-pricing/spanBilling.ts"
import { groupPricingRules } from "../src/features/model-pricing/ruleGrouping.ts"
import type {
  CostCoverage,
  PricingRule,
  PricingRuleGroupHistory,
  PricingTariff,
} from "../src/features/model-pricing/types.ts"
import type { OTelSpan } from "../src/components/traces-otel/types.ts"
import { nativeUiHarness, uiElements } from "./nativeUiHarness.ts"

const require = createRequire(import.meta.url)
const { QueryClient } =
  require("@tanstack/react-query") as typeof import("@tanstack/react-query")

function withTimezone<T>(tz: string, callback: () => T): T {
  const previous = process.env.TZ
  process.env.TZ = tz
  try {
    return callback()
  } finally {
    if (previous === undefined) delete process.env.TZ
    else process.env.TZ = previous
  }
}

test("UTC+8 local timestamp resolution preserves exact Nov/Dec boundaries and offset label", () => {
  withTimezone("Asia/Shanghai", () => {
    const oct = resolveLocalDateTimeInput("2026-10-31T23:59")
    const nov = resolveLocalDateTimeInput("2026-11-30T23:59")
    const dec = resolveLocalDateTimeInput("2026-12-01T00:00")

    assert.ok(oct && nov && dec)
    assert.equal(oct.offset, "UTC+8")
    assert.equal(oct.iso, "2026-10-31T23:59:00+08:00")
    assert.equal(oct.utcIso, "2026-10-31T15:59:00.000Z")

    assert.equal(nov.offset, "UTC+8")
    assert.equal(nov.iso, "2026-11-30T23:59:00+08:00")
    assert.equal(nov.utcIso, "2026-11-30T15:59:00.000Z")

    assert.equal(dec.offset, "UTC+8")
    assert.equal(dec.iso, "2026-12-01T00:00:00+08:00")
    assert.equal(dec.utcIso, "2026-11-30T16:00:00.000Z")

    assert.match(
      formatTimestampWithOffset("2026-11-30T16:00:00Z", "en-US"),
      /UTC\+8$/
    )
    assert.equal(
      toLocalDateTimeInputValue("2026-11-30T16:00:00Z"),
      "2026-12-01T00:00"
    )
  })
})

test("offset formatting tracks DST shifts at the selected instant and rejects skipped spring-forward times", () => {
  withTimezone("America/New_York", () => {
    const summer = resolveLocalDateTimeInput("2026-07-15T12:00")
    const winter = resolveLocalDateTimeInput("2026-12-15T12:00")
    assert.ok(summer && winter)
    assert.equal(summer.offset, "UTC-4")
    assert.equal(summer.iso, "2026-07-15T12:00:00-04:00")
    assert.equal(winter.offset, "UTC-5")
    assert.equal(winter.iso, "2026-12-15T12:00:00-05:00")

    // 2026-03-08 02:30 does not exist in America/New_York (spring forward).
    assert.equal(resolveLocalDateTimeInput("2026-03-08T02:30"), null)
  })

  withTimezone("Asia/Kolkata", () => {
    const instant = new Date("2026-11-30T16:00:00Z")
    assert.equal(formatUtcOffsetAt(instant), "UTC+5:30")
    assert.equal(formatIsoWithLocalOffset(instant), "2026-11-30T21:30:00+05:30")
  })

  withTimezone("UTC", () => {
    const instant = new Date("2026-11-30T16:00:00Z")
    assert.equal(formatUtcOffsetAt(instant), "UTC")
    assert.equal(formatIsoWithLocalOffset(instant), "2026-11-30T16:00:00Z")
  })
})

test("half-open interval formatting and membership preserve [start, end) semantics without nanosecond rounding", () => {
  assert.equal(
    toExactUtcIso("2026-11-30T15:59:59.999999999Z"),
    "2026-11-30T15:59:59.999999999Z"
  )
  const novStart = "2026-10-31T16:00:00Z"
  const decStart = "2026-11-30T16:00:00Z"
  assert.equal(
    isInstantInHalfOpenInterval(
      "2026-10-31T15:59:59.999999999Z",
      novStart,
      decStart
    ),
    false
  )
  assert.equal(isInstantInHalfOpenInterval(novStart, novStart, decStart), true)
  assert.equal(
    isInstantInHalfOpenInterval(
      "2026-11-30T15:59:59.999999999Z",
      novStart,
      decStart
    ),
    true
  )
  assert.equal(isInstantInHalfOpenInterval(decStart, novStart, decStart), false)
  assert.equal(isInstantInHalfOpenInterval(decStart, decStart, null), true)
  assert.equal(
    isInstantInHalfOpenInterval("2026-10-31T15:59:00Z", null, novStart),
    true
  )

  withTimezone("Asia/Shanghai", () => {
    const bounds = { openStart: "−∞", openEnd: "+∞" }
    const before = formatHalfOpenInterval(null, novStart, "en-US", bounds)
    const middle = formatHalfOpenInterval(novStart, decStart, "en-US", bounds)
    const after = formatHalfOpenInterval(decStart, null, "en-US", bounds)
    assert.match(before, /^\(−∞, .*UTC\+8\)$/)
    assert.match(middle, /^\[.*UTC\+8, .*UTC\+8\)$/)
    assert.match(after, /^\[.*UTC\+8, \+∞\)$/)
  })
})

test("canonical span billing identity matches observations.py request-ahead-of-response precedence", () => {
  const standard = extractSpanBillingIdentity({
    start_time_unix_nano: "2026-11-30T15:59:59.999999999Z",
    attributes: {
      "gen_ai.provider.name": "supplier-a",
      "gen_ai.system": "fallback-provider",
      "gen_ai.request.model": "atlas-v1",
      "gen_ai.response.model": "atlas-v1-2026-11",
      "aivision.billing.mode": "pay_as_you_go",
    },
  })
  assert.deepEqual(standard, {
    provider: "supplier-a",
    model: "atlas-v1",
    responseModel: "atlas-v1-2026-11",
    rawProvider: "supplier-a",
    rawModel: "atlas-v1",
    observedAt: "2026-11-30T15:59:59.999999999Z",
    billingMode: "pay_as_you_go",
  })

  // Placeholder "unknown" on request model must not silently substitute response model.
  const unknownRequest = extractSpanBillingIdentity({
    start_time_unix_nano: "1796054400000000000",
    attributes: {
      "gen_ai.system": "openai",
      "gen_ai.request.model": "unknown",
      "gen_ai.response.model": "gpt-4.1",
    },
  })
  assert.equal(unknownRequest.provider, "openai")
  assert.equal(unknownRequest.model, null)
  assert.equal(unknownRequest.rawModel, "unknown")
  assert.equal(unknownRequest.responseModel, "gpt-4.1")
  assert.equal(unknownRequest.observedAt, "2026-11-30T16:00:00Z")

  // Native decision fallback applies only when standard model fields are absent/blank.
  const decision = extractSpanBillingIdentity({
    start_time_unix_nano: "2026-12-01T00:00:00Z",
    attributes: {
      "agentic.decision.type": "model_routing",
      "agentic.decision.model": "router-v2",
      "gen_ai.provider.name": "internal",
    },
  })
  assert.equal(decision.model, "router-v2")
})

const baseCoverage: CostCoverage = {
  billableCalls: 1,
  knownCostCalls: 1,
  reportedCalls: 0,
  manualCalls: 0,
  aliasCalls: 0,
  catalogCalls: 0,
  referenceCalls: 0,
  unknownCalls: 0,
  knownSubtotal: null,
  referenceSubtotal: null,
  currency: "USD",
  unknownReasons: {},
  additive: true,
}

test("span cost classification keeps reported 0, subscription equivalents, partial subtotals, and non-additive coverage distinct", () => {
  const reportedZero = classifySpanCost({
    usage: {
      cost: { total: "0", source: "reported", pricingSource: "reported" },
    },
    costCoverage: { ...baseCoverage, reportedCalls: 1, knownSubtotal: "0" },
  })
  assert.equal(reportedZero?.kind, "reported")
  assert.equal(reportedZero?.isExplicitZeroReported, true)
  assert.equal(reportedZero?.total, "0")

  const subscription = classifySpanCost({
    usage: {
      cost: {
        total: null,
        billingMode: "subscription",
        pricingSource: "subscription",
        valuationBasis: "subscription",
        reason: "subscription_billing",
        reportedCost: { total: "0.02", currency: "USD" },
        listPriceEquivalent: {
          total: "0.0045",
          currency: "USD",
          pricingSource: "official_catalog",
        },
      },
    },
    costCoverage: {
      ...baseCoverage,
      knownCostCalls: 0,
      unknownCalls: 1,
      subscriptionCalls: 1,
      listPriceEquivalentCalls: 1,
      listPriceEquivalentSubtotal: "0.0045",
      unknownReasons: { subscription_billing: 1 },
    },
  })
  assert.equal(subscription?.kind, "subscription")
  assert.equal(subscription?.total, null)
  assert.equal(subscription?.listPriceEquivalent?.total, "0.0045")
  assert.equal(subscription?.reportedCost?.total, "0.02")

  const partial = classifySpanCost({
    usage: {
      cost: {
        total: null,
        knownSubtotal: "0.0012",
        source: "estimated",
        pricingSource: "manual",
        valuationBasis: "effective_price",
        reason: "price_bucket_missing",
      },
    },
    costCoverage: {
      ...baseCoverage,
      knownCostCalls: 0,
      unknownCalls: 1,
      knownSubtotal: "0.0012",
      unknownReasons: { price_bucket_missing: 1 },
    },
  })
  assert.equal(partial?.kind, "partial")
  assert.equal(partial?.total, null)
  assert.equal(partial?.knownSubtotal, "0.0012")
  assert.equal(partial?.reason, "price_bucket_missing")

  const nonAdditive = classifySpanCost({
    usage: {
      cost: { total: "0.50", source: "estimated", pricingSource: "manual" },
    },
    costCoverage: {
      ...baseCoverage,
      additive: false,
      knownSubtotal: "0.50",
      ownershipReason: "outline_pricing_evidence_clipped",
    },
  })
  assert.equal(nonAdditive?.kind, "non_additive")
  assert.equal(nonAdditive?.total, null)
  assert.equal(nonAdditive?.knownSubtotal, null)
  assert.equal(nonAdditive?.ownershipReason, "outline_pricing_evidence_clipped")
})

test("groupPricingRules groups by exact (provider, model) and computes version statuses and half-open intervals", () => {
  const mk = (
    uuid: string,
    provider: string,
    model: string,
    effectiveFrom: string,
    kind: PricingRule["kind"] = "manual"
  ): PricingRule => ({
    uuid,
    version: uuid,
    provider,
    model,
    kind,
    effectiveFrom,
    rates: { input: "1", output: "2" },
    active: true,
    createdAt: "2026-10-01T00:00:00Z",
  })
  const rules = [
    mk("r-nov", "supplier-a", "atlas-v1", "2026-11-01T00:00:00+08:00"),
    mk(
      "r-ref",
      "supplier-a",
      "atlas-v1",
      "2026-11-01T00:00:00+08:00",
      "reference"
    ),
    mk("r-other", "supplier-b", "atlas-v1", "2026-10-01T00:00:00Z"),
    mk("r-dec", "supplier-a", "atlas-v1", "2026-12-01T00:00:00+08:00"),
  ]
  const novMid = groupPricingRules(rules, new Date("2026-11-15T00:00:00Z"))
  assert.equal(novMid.length, 2)
  assert.equal(novMid[0].provider, "supplier-a")
  assert.deepEqual(
    novMid[0].rules.map((r) => r.uuid),
    ["r-dec", "r-nov", "r-ref"]
  )
  assert.deepEqual(
    novMid[0].versions.map((v) => ({
      uuid: v.rule.uuid,
      status: v.status,
      interval: v.effectiveInterval,
      overrideReason: v.overrideReason,
    })),
    [
      {
        uuid: "r-dec",
        status: "scheduled",
        interval: { start: "2026-12-01T00:00:00+08:00", end: null },
        overrideReason: null,
      },
      {
        uuid: "r-nov",
        status: "current",
        interval: {
          start: "2026-11-01T00:00:00+08:00",
          end: "2026-12-01T00:00:00+08:00",
        },
        overrideReason: null,
      },
      {
        uuid: "r-ref",
        status: "shadowed",
        interval: null,
        overrideReason: "higher_priority_tier",
      },
    ]
  )

  const decMid = groupPricingRules(rules, new Date("2026-12-15T00:00:00Z"))
  assert.deepEqual(
    decMid[0].versions.map((v) => [v.rule.uuid, v.status, v.overrideReason]),
    [
      ["r-dec", "current", null],
      ["r-nov", "past", "newer_effective_from"],
      ["r-ref", "shadowed", "higher_priority_tier"],
    ]
  )
})

test("explainModelPricing encodes query params and pricingQueryInvalidation clears explain cache per Space", async () => {
  const requests: string[] = []
  const api = nativeUiHarness({
    "@/lib/api": {
      api: {
        get: async (path: string) => {
          requests.push(path)
          return {
            code: 0,
            data: { valuationContext: "current_configuration" },
          }
        },
      },
      throwOnApiError: (response: unknown) => response,
    },
  }).load<{
    explainModelPricing: (
      spaceId: string,
      params: {
        provider: string
        model: string
        at?: string
        billingMode?: "pay_as_you_go" | "subscription"
        responseModel?: string
      }
    ) => Promise<unknown>
  }>("features/model-pricing/api.ts")

  await api.explainModelPricing("space A", {
    provider: "supplier-a",
    model: "atlas-v1",
    at: "2026-11-30T23:59:00+08:00",
    billingMode: "pay_as_you_go",
    responseModel: "atlas-v1-2026-11",
  })
  const url = new URL(requests[0], "https://example.invalid")
  assert.equal(url.pathname, "/spaces/space%20A/model-pricing/explain")
  assert.equal(url.searchParams.get("provider"), "supplier-a")
  assert.equal(url.searchParams.get("model"), "atlas-v1")
  assert.equal(url.searchParams.get("at"), "2026-11-30T23:59:00+08:00")
  assert.equal(url.searchParams.get("billingMode"), "pay_as_you_go")
  assert.equal(url.searchParams.get("responseModel"), "atlas-v1-2026-11")

  const client = new QueryClient({
    defaultOptions: { queries: { staleTime: 30_000, retry: false } },
  })
  const { invalidateModelPricingQueries } = nativeUiHarness().load<{
    invalidateModelPricingQueries: (
      client: InstanceType<typeof QueryClient>,
      spaceId: string
    ) => Promise<void>
  }>("features/model-pricing/pricingQueryInvalidation.ts")
  try {
    const keyA = [
      "model-pricing-explain",
      "space-a",
      { provider: "supplier-a" },
    ]
    const keyB = [
      "model-pricing-explain",
      "space-b",
      { provider: "supplier-a" },
    ]
    client.setQueryData(keyA, { at: "2026-11-30T15:59:00Z" })
    client.setQueryData(keyB, { at: "2026-11-30T15:59:00Z" })
    await invalidateModelPricingQueries(client, "space-a")
    assert.equal(client.getQueryState(keyA)?.isInvalidated, true)
    assert.equal(client.getQueryState(keyB)?.isInvalidated, false)
  } finally {
    client.clear()
  }
})

test("SpanDetailPanel hides SpanPricingExplanation when lacking model_pricing.read or on signed share links", () => {
  const span: OTelSpan = {
    trace_id: "trace-1",
    span_id: "span-1",
    name: "chat atlas-v1",
    start_time_unix_nano: "2026-11-30T16:00:00Z",
    end_time_unix_nano: "2026-11-30T16:00:01Z",
    attributes: {
      "gen_ai.provider.name": "supplier-a",
      "gen_ai.request.model": "atlas-v1",
    },
    usage: {
      cost: {
        total: "0.001234",
        source: "estimated",
        pricingSource: "manual",
        valuationBasis: "effective_price",
      },
    },
    costCoverage: {
      ...baseCoverage,
      manualCalls: 1,
      knownSubtotal: "0.001234",
    },
  }

  const renderPanel = (options: {
    labsApi: boolean
    readableSpaceId?: string
  }) => {
    const { SpanDetailPanel } = nativeUiHarness({
      "./PricingCurrency": {
        usePricingCurrency: () => ({
          currency: "USD",
          setting: "auto",
          status: "empty",
          canManage: false,
          readableSpaceId: options.readableSpaceId,
          pending: false,
          error: false,
          setCurrency: () => {},
          sync: async () => {},
          format: (amount: string | null | undefined) => ({
            amount: amount ?? null,
            currency: "USD",
            converted: false,
          }),
        }),
      },
      "@/features/model-pricing/SpanPricingExplanation": {
        SpanPricingExplanation: "SpanPricingExplanation",
      },
      "@/components/labs/decision/DecisionSpanCard": {
        DecisionSpanCard: () => null,
      },
      "@/labs/mcp/McpSpanCard": { McpSpanCard: () => null },
    }).load<{
      SpanDetailPanel: (props: Record<string, unknown>) => unknown
    }>("components/traces-otel/SpanDetailPanel.tsx")

    return SpanDetailPanel({
      spaceId: "space-a",
      traceId: "trace-1",
      spanId: "span-1",
      spanData: span,
      labsApi: options.labsApi,
      sourceSystem: "signoz",
    })
  }

  // Signed/public share link (labsApi=false): zero additional rule details.
  const shareTree = renderPanel({
    labsApi: false,
    readableSpaceId: "space-a",
  })
  assert.equal(uiElements(shareTree, "SpanPricingExplanation").length, 0)

  // Missing model_pricing.read (readableSpaceId undefined): zero additional rule details.
  const restrictedTree = renderPanel({
    labsApi: true,
    readableSpaceId: undefined,
  })
  assert.equal(uiElements(restrictedTree, "SpanPricingExplanation").length, 0)

  // Different Space permission: zero additional rule details.
  const otherSpaceTree = renderPanel({
    labsApi: true,
    readableSpaceId: "space-b",
  })
  assert.equal(uiElements(otherSpaceTree, "SpanPricingExplanation").length, 0)

  // Authorized viewer with labsApi=true and matching spaceId: renders explanation.
  const allowedTree = renderPanel({
    labsApi: true,
    readableSpaceId: "space-a",
  })
  assert.equal(uiElements(allowedTree, "SpanPricingExplanation").length, 1)
})

test("SpanPricingExplanation prefixes converted non-USD currency amounts with ≈ while keeping USD exact", () => {
  const { renderToStaticMarkup } = require("react-dom/server") as {
    renderToStaticMarkup: (element: unknown) => string
  }
  const { createElement } = require("react") as typeof import("react")
  const span: OTelSpan = {
    trace_id: "trace-1",
    span_id: "span-1",
    name: "chat atlas-v1",
    start_time_unix_nano: "2026-11-30T16:00:00Z",
    end_time_unix_nano: "2026-11-30T16:00:01Z",
    attributes: {
      "gen_ai.provider.name": "supplier-a",
      "gen_ai.request.model": "atlas-v1",
    },
    usage: {
      cost: {
        total: "0.01",
        source: "estimated",
        currency: "USD",
        pricingSource: "manual",
        valuationBasis: "effective_price",
      },
    },
    costCoverage: { ...baseCoverage, manualCalls: 1, knownSubtotal: "0.01" },
  }

  const renderFor = (converted: boolean) => {
    const { SpanPricingExplanation } = nativeUiHarness({
      "react-i18next": {
        useTranslation: () => ({
          t: (key: string, values: Record<string, unknown> = {}) =>
            `${key} ${Object.values(values).join(" ")}`.trim(),
          i18n: { language: "en-US" },
        }),
      },
      "./PricingCurrency": {
        usePricingCurrency: () => ({
          currency: converted ? "CNY" : "USD",
          setting: "auto",
          status: "ready",
          canManage: false,
          readableSpaceId: "space-a",
          pending: false,
          error: false,
          setCurrency: () => {},
          sync: async () => {},
          format: () =>
            converted
              ? { amount: "0.07", currency: "CNY", converted: true }
              : { amount: "0.01", currency: "USD", converted: false },
        }),
      },
      "./PricingExplainView": { PricingExplainDialog: () => null },
    }).load<{
      SpanPricingExplanation: (props: {
        spaceId: string
        span: OTelSpan
      }) => unknown
    }>("features/model-pricing/SpanPricingExplanation.tsx")
    return renderToStaticMarkup(
      createElement(SpanPricingExplanation, { spaceId: "space-a", span })
    )
  }

  assert.match(renderFor(true), /≈ CNY 0\.07/)
  const usdHtml = renderFor(false)
  assert.match(usdHtml, /USD 0\.01/)
  assert.doesNotMatch(usdHtml, /≈ USD/)
})

test("preservePricingInstant keeps exact seconds and DST repeated-hour offsets without reparsing", () => {
  withTimezone("Asia/Shanghai", () => {
    const midMinute = preservePricingInstant(new Date("2026-11-30T16:00:45Z"))
    assert.deepEqual(midMinute, {
      iso: "2026-12-01T00:00:45+08:00",
      offset: "UTC+8",
      input: "2026-12-01T00:00:45",
    })
  })

  withTimezone("America/New_York", () => {
    // 2026-11-01 01:30:10 occurs twice in America/New_York: first EDT (UTC-4), then EST (UTC-5).
    const first = preservePricingInstant(new Date("2026-11-01T05:30:10Z"))
    const second = preservePricingInstant(new Date("2026-11-01T06:30:10Z"))
    assert.deepEqual(first, {
      iso: "2026-11-01T01:30:10-04:00",
      offset: "UTC-4",
      input: "2026-11-01T01:30:10",
    })
    assert.deepEqual(second, {
      iso: "2026-11-01T01:30:10-05:00",
      offset: "UTC-5",
      input: "2026-11-01T01:30:10",
    })

    const explicitSecond = preservePricingInstant("2026-11-01T01:30:10-05:00")
    assert.deepEqual(explicitSecond, {
      iso: "2026-11-01T01:30:10-05:00",
      offset: "UTC-5",
      input: "2026-11-01T01:30:10",
    })

    const utcSecond = preservePricingInstant("2026-11-01T06:30:10Z")
    assert.deepEqual(utcSecond, {
      iso: "2026-11-01T06:30:10Z",
      offset: "UTC-5",
      input: "2026-11-01T01:30:10",
    })

    const nanoSecond = preservePricingInstant("1793514610000000000")
    assert.deepEqual(nanoSecond, {
      iso: "2026-11-01T06:30:10Z",
      offset: "UTC-5",
      input: "2026-11-01T01:30:10",
    })
  })
})

test("RateSummary pairs exact decimal rates with explicit unitTokens (1K, 1M, custom)", () => {
  const { renderToStaticMarkup } = require("react-dom/server") as {
    renderToStaticMarkup: (element: unknown) => string
  }
  const { createElement } = require("react") as typeof import("react")
  const { RateSummary } = nativeUiHarness({
    "react-i18next": {
      useTranslation: () => ({
        t: (key: string, values: Record<string, unknown> = {}) =>
          `${key} ${Object.entries(values)
            .map(([k, v]) => `${k}=${v}`)
            .join(" ")}`.trim(),
        i18n: { language: "en-US" },
      }),
    },
    "./PricingCurrency": {
      usePricingCurrency: () => ({
        currency: "USD",
        setting: "auto",
        status: "ready",
        canManage: false,
        readableSpaceId: "space-a",
        pending: false,
        error: false,
        setCurrency: () => {},
        sync: async () => {},
        format: (amount: string | null | undefined) => ({
          amount: amount ?? null,
          currency: "USD",
          converted: false,
        }),
      }),
    },
  }).load<{
    RateSummary: (props: {
      rates: { input?: string | null; output?: string | null }
      unitTokens?: number | null
      preserveUsd?: boolean
    }) => unknown
  }>("features/model-pricing/PricingRuleForm.tsx")

  const per1kHtml = renderToStaticMarkup(
    createElement(RateSummary, {
      rates: { input: "1.231", output: "2.462" },
      unitTokens: 1000,
      preserveUsd: true,
    })
  )
  assert.match(per1kHtml, /modelPricing\.rates\.displayTitlePer1K/)
  assert.match(per1kHtml, /1\.231/)
  assert.match(per1kHtml, /2\.462/)

  const per1mHtml = renderToStaticMarkup(
    createElement(RateSummary, {
      rates: { input: "1.231" },
      unitTokens: 1_000_000,
      preserveUsd: true,
    })
  )
  assert.match(per1mHtml, /modelPricing\.rates\.displayTitle\b/)
  assert.match(per1mHtml, /1\.231/)

  const customUnitHtml = renderToStaticMarkup(
    createElement(RateSummary, {
      rates: { input: "1.231" },
      unitTokens: 10_000,
      preserveUsd: true,
    })
  )
  assert.match(customUnitHtml, /modelPricing\.rates\.displayTitlePerTokens/)
  assert.match(customUnitHtml, /unitTokens=10,000/)
  assert.match(customUnitHtml, /1\.231/)
})

test("TariffSummary renders incomplete legacy tariffs safely without throwing", () => {
  const { renderToStaticMarkup } = require("react-dom/server") as {
    renderToStaticMarkup: (element: unknown) => string
  }
  const { createElement } = require("react") as typeof import("react")
  const { TariffSummary } = nativeUiHarness({
    "react-i18next": {
      useTranslation: () => ({
        t: (key: string) => key,
        i18n: { language: "en-US" },
      }),
    },
  }).load<{
    TariffSummary: (props: {
      tariff: PricingTariff
      expanded?: boolean
    }) => unknown
  }>("features/model-pricing/PricingRuleImport.tsx")

  const missingOverridesAndPer = {
    currency: "USD",
    rates: { input: { price: "1.2" } },
  } as unknown as PricingTariff
  const invalidHtml = renderToStaticMarkup(
    createElement(TariffSummary, {
      tariff: missingOverridesAndPer,
      expanded: true,
    })
  )
  assert.match(
    invalidHtml,
    /modelPricing\.reasons\.invalid_price_configuration/
  )

  const missingOverridesOnly = {
    currency: "CNY",
    rates: { input: { price: "1.2345", per: "1000000" } },
  } as unknown as PricingTariff
  const safeHtml = renderToStaticMarkup(
    createElement(TariffSummary, {
      tariff: missingOverridesOnly,
      expanded: true,
    })
  )
  assert.match(safeHtml, /1\.2345 \/ 1000000/)
})

test("groupPricingRules applies server-resolved ruleHistory for catalog and legacy precedence", () => {
  const novStart = "2026-10-31T16:00:00+00:00"
  const rules: PricingRule[] = [
    {
      uuid: "ref-shadowed-by-catalog",
      version: "ref-shadowed-by-catalog",
      provider: "openai",
      model: "gpt-4.1",
      kind: "reference",
      effectiveFrom: novStart,
      rates: { input: "2.5", output: "10" },
      catalogProvider: "openai",
      catalogModel: "gpt-4.1",
      active: true,
      createdAt: "2026-10-01T00:00:00Z",
    },
    {
      uuid: "ref-beats-unsupported-catalog",
      version: "ref-beats-unsupported-catalog",
      provider: "anthropic",
      model: "claude-special",
      kind: "reference",
      effectiveFrom: novStart,
      rates: { input: "2.5", output: "10" },
      catalogProvider: "anthropic",
      catalogModel: "claude-3-7",
      active: true,
      createdAt: "2026-10-01T00:00:00Z",
    },
    {
      uuid: "alias-shadowed-by-legacy",
      version: "alias-shadowed-by-legacy",
      provider: "supplier-legacy",
      model: "legacy-1k",
      kind: "alias",
      effectiveFrom: novStart,
      rates: { input: "1.231", output: "2.462" },
      catalogProvider: "openai",
      catalogModel: "gpt-4.1",
      active: true,
      createdAt: "2026-10-01T00:00:00Z",
    },
  ]

  const catalogWinner = {
    id: "catalog:snap:openai/gpt-4.1",
    uuid: null,
    version: "snap:openai/gpt-4.1",
    origin: "catalog" as const,
    kind: "catalog" as const,
    pricingSource: "catalog",
    valuationBasis: "current_catalog" as const,
    priority: 200,
    currency: "USD",
    unitTokens: 1_000_000,
    rates: { input: "2.0", output: "8.0" },
    tariff: null,
    estimateListPrice: false,
    effectiveFrom: null,
    createdAt: null,
    catalogProvider: "openai",
    catalogModel: "gpt-4.1",
    catalogSnapshot: "snap-1",
    unsupportedReason: null,
    invalid: false,
    invalidReason: null,
  }
  const legacyWinner = {
    id: "legacy:supplier-legacy/legacy-1k:1",
    uuid: null,
    version: "legacy-v1",
    origin: "legacy" as const,
    kind: "legacy" as const,
    pricingSource: "manual",
    valuationBasis: "effective_price" as const,
    priority: 350,
    currency: "USD",
    unitTokens: 1000,
    rates: { input: "1.231", output: "2.462" },
    tariff: null,
    estimateListPrice: false,
    effectiveFrom: novStart,
    createdAt: null,
    catalogProvider: null,
    catalogModel: null,
    catalogSnapshot: null,
    unsupportedReason: null,
    invalid: false,
    invalidReason: null,
  }
  const refActive = {
    id: "space_rule:ref-beats-unsupported-catalog",
    uuid: "ref-beats-unsupported-catalog",
    version: "ref-beats-unsupported-catalog",
    origin: "space_rule" as const,
    kind: "reference" as const,
    pricingSource: "reference",
    valuationBasis: "effective_price" as const,
    priority: 100,
    currency: "USD",
    unitTokens: 1_000_000,
    rates: { input: "2.5", output: "10" },
    tariff: null,
    estimateListPrice: false,
    effectiveFrom: novStart,
    createdAt: "2026-10-01T00:00:00Z",
    catalogProvider: "anthropic",
    catalogModel: "claude-3-7",
    catalogSnapshot: "snap-1",
    unsupportedReason: null,
    invalid: false,
    invalidReason: null,
  }

  const ruleHistory: PricingRuleGroupHistory[] = [
    {
      requestedProvider: "openai",
      requestedModel: "gpt-4.1",
      at: "2026-11-15T00:00:00+00:00",
      valuationContext: "current_configuration",
      hasInvalidPriceConfiguration: false,
      resolution: {
        status: "matched",
        reason: null,
        explanationCode: "highest_priority_tier",
        why: {
          code: "highest_priority_tier",
          summary: "Supported catalog outranks reference estimate.",
          winningPriority: 200,
          winningEffectiveFrom: null,
          bypassedUnsupportedCatalog: null,
          shadowedCount: 1,
          competingCount: 0,
        },
        billingMode: null,
        pricingSource: "catalog",
        valuationBasis: "current_catalog",
        effectiveFrom: null,
        version: catalogWinner.version,
        uuid: null,
        currency: "USD",
        unitTokens: 1_000_000,
        rates: catalogWinner.rates,
        tariff: null,
        catalogProvider: "openai",
        catalogModel: "gpt-4.1",
        catalogSnapshot: "snap-1",
        matchedRule: catalogWinner,
        competingRules: [],
        listPriceEquivalent: null,
      },
      savedVersions: [
        {
          ...catalogWinner,
          status: "fallback",
          isSelected: true,
          isCompeting: false,
          overriddenBy: null,
          overrideReason: null,
        },
        {
          ...refActive,
          id: "space_rule:ref-shadowed-by-catalog",
          uuid: "ref-shadowed-by-catalog",
          version: "ref-shadowed-by-catalog",
          status: "shadowed",
          isSelected: false,
          isCompeting: false,
          overriddenBy: {
            id: catalogWinner.id,
            uuid: null,
            version: catalogWinner.version,
            kind: "catalog",
            pricingSource: "catalog",
            priority: 200,
            effectiveFrom: null,
          },
          overrideReason: "higher_priority_tier",
        },
      ],
      intervals: [
        {
          start: null,
          end: null,
          containsSelectedAt: true,
          status: "matched",
          reason: null,
          explanationCode: "highest_priority_tier",
          transitionReason: "highest_priority_tier",
          pricingSource: "catalog",
          valuationBasis: "current_catalog",
          effectiveFrom: null,
          version: catalogWinner.version,
          uuid: null,
          currency: "USD",
          unitTokens: 1_000_000,
          rates: catalogWinner.rates,
          tariff: null,
          catalogProvider: "openai",
          catalogModel: "gpt-4.1",
          catalogSnapshot: "snap-1",
          matchedRule: catalogWinner,
          competingRules: [],
        },
      ],
    },
    {
      requestedProvider: "anthropic",
      requestedModel: "claude-special",
      at: "2026-11-15T00:00:00+00:00",
      valuationContext: "current_configuration",
      hasInvalidPriceConfiguration: false,
      resolution: {
        status: "matched",
        reason: null,
        explanationCode: "reference_overrides_unsupported_catalog",
        why: {
          code: "reference_overrides_unsupported_catalog",
          summary: "Reference estimate replaces unsupported catalog entry.",
          winningPriority: 100,
          winningEffectiveFrom: novStart,
          bypassedUnsupportedCatalog: null,
          shadowedCount: 1,
          competingCount: 0,
        },
        billingMode: null,
        pricingSource: "reference",
        valuationBasis: "effective_price",
        effectiveFrom: novStart,
        version: refActive.version,
        uuid: refActive.uuid,
        currency: "USD",
        unitTokens: 1_000_000,
        rates: refActive.rates,
        tariff: null,
        catalogProvider: "anthropic",
        catalogModel: "claude-3-7",
        catalogSnapshot: "snap-1",
        matchedRule: refActive,
        competingRules: [],
        listPriceEquivalent: null,
      },
      savedVersions: [
        {
          ...refActive,
          status: "current",
          isSelected: true,
          isCompeting: false,
          overriddenBy: null,
          overrideReason: null,
        },
      ],
      intervals: [
        {
          start: novStart,
          end: null,
          containsSelectedAt: true,
          status: "matched",
          reason: null,
          explanationCode: "reference_overrides_unsupported_catalog",
          transitionReason: "reference_overrides_unsupported_catalog",
          pricingSource: "reference",
          valuationBasis: "effective_price",
          effectiveFrom: novStart,
          version: refActive.version,
          uuid: refActive.uuid,
          currency: "USD",
          unitTokens: 1_000_000,
          rates: refActive.rates,
          tariff: null,
          catalogProvider: "anthropic",
          catalogModel: "claude-3-7",
          catalogSnapshot: "snap-1",
          matchedRule: refActive,
          competingRules: [],
        },
      ],
    },
    {
      requestedProvider: "supplier-legacy",
      requestedModel: "legacy-1k",
      at: "2026-11-15T00:00:00+00:00",
      valuationContext: "current_configuration",
      hasInvalidPriceConfiguration: true,
      resolution: {
        status: "matched",
        reason: null,
        explanationCode: "highest_priority_tier",
        why: {
          code: "highest_priority_tier",
          summary: "Legacy price outranks Space alias.",
          winningPriority: 350,
          winningEffectiveFrom: novStart,
          bypassedUnsupportedCatalog: null,
          shadowedCount: 1,
          competingCount: 0,
        },
        billingMode: null,
        pricingSource: "manual",
        valuationBasis: "effective_price",
        effectiveFrom: novStart,
        version: legacyWinner.version,
        uuid: null,
        currency: "USD",
        unitTokens: 1000,
        rates: legacyWinner.rates,
        tariff: null,
        catalogProvider: null,
        catalogModel: null,
        catalogSnapshot: null,
        matchedRule: legacyWinner,
        competingRules: [],
        listPriceEquivalent: null,
      },
      savedVersions: [
        {
          ...legacyWinner,
          status: "current",
          isSelected: true,
          isCompeting: false,
          overriddenBy: null,
          overrideReason: null,
        },
        {
          id: "space_rule:alias-shadowed-by-legacy",
          uuid: "alias-shadowed-by-legacy",
          version: "alias-shadowed-by-legacy",
          origin: "space_rule",
          kind: "alias",
          pricingSource: "alias",
          valuationBasis: "effective_price",
          priority: 300,
          currency: "USD",
          unitTokens: 1_000_000,
          rates: { input: "1.231", output: "2.462" },
          tariff: null,
          estimateListPrice: false,
          effectiveFrom: novStart,
          createdAt: "2026-10-01T00:00:00Z",
          catalogProvider: "openai",
          catalogModel: "gpt-4.1",
          catalogSnapshot: "snap-1",
          unsupportedReason: null,
          invalid: false,
          invalidReason: null,
          status: "shadowed",
          isSelected: false,
          isCompeting: false,
          overriddenBy: {
            id: legacyWinner.id,
            uuid: null,
            version: legacyWinner.version,
            kind: "legacy",
            pricingSource: "manual",
            priority: 350,
            effectiveFrom: novStart,
          },
          overrideReason: "higher_priority_tier",
        },
      ],
      intervals: [
        {
          start: novStart,
          end: null,
          containsSelectedAt: true,
          status: "matched",
          reason: null,
          explanationCode: "highest_priority_tier",
          transitionReason: "highest_priority_tier",
          pricingSource: "manual",
          valuationBasis: "effective_price",
          effectiveFrom: novStart,
          version: legacyWinner.version,
          uuid: null,
          currency: "USD",
          unitTokens: 1000,
          rates: legacyWinner.rates,
          tariff: null,
          catalogProvider: null,
          catalogModel: null,
          catalogSnapshot: null,
          matchedRule: legacyWinner,
          competingRules: [],
        },
      ],
    },
  ]

  const grouped = groupPricingRules(rules, { ruleHistory })
  assert.equal(grouped.length, 3)

  const [catalogGroup, refFallbackGroup, legacyGroup] = grouped
  assert.equal(catalogGroup.externalWinner?.origin, "catalog")
  assert.equal(catalogGroup.externalWinner?.rates?.input, "2.0")
  assert.equal(catalogGroup.versions[0].status, "shadowed")
  assert.equal(catalogGroup.versions[0].overrideReason, "higher_priority_tier")
  assert.equal(catalogGroup.versions[0].overriddenBy?.kind, "catalog")
  assert.deepEqual(catalogGroup.versions[0].effectiveIntervals, [])

  assert.equal(refFallbackGroup.externalWinner, null)
  assert.equal(refFallbackGroup.versions[0].status, "current")
  assert.deepEqual(refFallbackGroup.versions[0].effectiveIntervals, [
    { start: novStart, end: null },
  ])

  assert.equal(legacyGroup.externalWinner?.origin, "legacy")
  assert.equal(legacyGroup.externalWinner?.kind, "legacy")
  assert.equal(legacyGroup.externalWinner?.unitTokens, 1000)
  assert.equal(legacyGroup.hasInvalidPriceConfiguration, true)
  assert.equal(legacyGroup.versions[0].status, "shadowed")
  assert.equal(legacyGroup.versions[0].overriddenBy?.kind, "legacy")
  assert.equal(legacyGroup.versions[0].unitTokens, 1_000_000)
})
