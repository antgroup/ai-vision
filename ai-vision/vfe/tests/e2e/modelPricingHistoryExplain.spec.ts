import { expect, test, type Page } from "@playwright/test"
import type {
  ModelPricingExplain,
  PricingRule,
  PricingRuleGroupHistory,
  PricingTariff,
} from "../../src/features/model-pricing/types"
import type {
  NativeTraceDetailResponse,
  OTelSpan,
} from "../../src/components/traces-otel/types"
import { mcpPage, prepare, publicTrace, uiText } from "./traceLabs.fixtures"
import { localVersionObservation } from "./version.fixtures"

// Controlled API fixtures in Asia/Shanghai (UTC+8) to verify exact boundary
// lookup, interval display, conditional tariffs, Trace call explanation, and
// permission/share-link guards deterministically.
test.use({ timezoneId: "Asia/Shanghai" })

const NOV_START_UTC = "2026-10-31T16:00:00+00:00"
const DEC_START_UTC = "2026-11-30T16:00:00+00:00"

const conditionalTariff: PricingTariff = {
  currency: "CNY",
  usdPerCurrencyUnit: "0.14",
  discount: "0.85",
  rates: {
    input: { price: "1.2345", per: "1000000" },
    output: { price: "4.5", per: "1000000" },
  },
  overrides: [
    {
      when: {
        aboveInputTokens: 200000,
        dimensions: { tier: "batch" },
        window: {
          timezone: "Asia/Shanghai",
          weekdays: [0, 1],
          startMinute: 0,
          endMinute: 480,
        },
      },
      rates: {
        input: { price: "0.9876", per: "1000000" },
      },
    },
  ],
}

const savedRules: PricingRule[] = [
  {
    uuid: "rule-dec",
    version: "rule-dec",
    provider: "supplier-a",
    model: "atlas-v1",
    kind: "manual",
    effectiveFrom: DEC_START_UTC,
    rates: { input: "1.234", output: "0" },
    active: true,
    createdAt: "2026-10-20T00:00:00+00:00",
  },
  {
    uuid: "rule-nov",
    version: "rule-nov",
    provider: "supplier-a",
    model: "atlas-v1",
    kind: "manual",
    effectiveFrom: NOV_START_UTC,
    rates: { input: "1.231", output: "0" },
    active: true,
    createdAt: "2026-10-19T00:00:00+00:00",
  },
  {
    uuid: "rule-ref-shadowed",
    version: "rule-ref-shadowed",
    provider: "supplier-a",
    model: "atlas-v1",
    kind: "reference",
    effectiveFrom: NOV_START_UTC,
    rates: { input: "2.500", output: "10" },
    catalogProvider: "openai",
    catalogModel: "gpt-4.1",
    catalogSnapshot: "snap-2026-10",
    active: true,
    createdAt: "2026-10-18T00:00:00+00:00",
  },
  {
    uuid: "rule-tariff",
    version: "rule-tariff",
    provider: "supplier-b",
    model: "tiered-v2",
    kind: "manual",
    effectiveFrom: NOV_START_UTC,
    rates: {},
    tariff: conditionalTariff,
    active: true,
    createdAt: "2026-10-21T00:00:00+00:00",
  },
]

function explainAtlasAt(
  atParam: string,
  billingMode: "pay_as_you_go" | "subscription" | null
): ModelPricingExplain {
  const ms = Date.parse(atParam)
  const novMs = Date.parse(NOV_START_UTC)
  const decMs = Date.parse(DEC_START_UTC)
  const atUtc = new Date(ms).toISOString().replace(".000Z", "+00:00")

  const decEntry = {
    id: "space_rule:rule-dec",
    uuid: "rule-dec",
    version: "rule-dec",
    origin: "space_rule" as const,
    kind: "manual" as const,
    pricingSource: "manual",
    valuationBasis: "effective_price" as const,
    priority: 400,
    currency: "USD",
    unitTokens: 1_000_000,
    rates: { input: "1.234", output: "0" },
    tariff: null,
    estimateListPrice: false,
    effectiveFrom: DEC_START_UTC,
    createdAt: "2026-10-20T00:00:00+00:00",
    catalogProvider: null,
    catalogModel: null,
    catalogSnapshot: null,
    unsupportedReason: null,
    invalid: false,
    invalidReason: null,
  }
  const novEntry = {
    ...decEntry,
    id: "space_rule:rule-nov",
    uuid: "rule-nov",
    version: "rule-nov",
    rates: { input: "1.231", output: "0" },
    effectiveFrom: NOV_START_UTC,
    createdAt: "2026-10-19T00:00:00+00:00",
  }
  const refEntry = {
    ...novEntry,
    id: "space_rule:rule-ref-shadowed",
    uuid: "rule-ref-shadowed",
    version: "rule-ref-shadowed",
    kind: "reference" as const,
    pricingSource: "reference",
    priority: 100,
    rates: { input: "2.500", output: "10" },
    catalogProvider: "openai",
    catalogModel: "gpt-4.1",
    catalogSnapshot: "snap-2026-10",
  }

  if (billingMode === "subscription") {
    return {
      provider: "supplier-a",
      model: "atlas-v1",
      requestedProvider: "supplier-a",
      requestedModel: "atlas-v1",
      requestedResponseModel: null,
      at: atUtc,
      requestedAt: atParam,
      billingMode: "subscription",
      valuationContext: "current_configuration",
      hasInvalidPriceConfiguration: false,
      resolution: {
        status: "subscription",
        reason: "subscription_billing",
        explanationCode: "explicit_subscription_mode",
        why: {
          code: "explicit_subscription_mode",
          summary: "Evaluated in explicit subscription mode.",
          winningPriority: null,
          winningEffectiveFrom: null,
          bypassedUnsupportedCatalog: null,
          shadowedCount: 2,
          competingCount: 0,
        },
        billingMode: "subscription",
        pricingSource: "subscription",
        valuationBasis: "subscription",
        effectiveFrom: null,
        version: null,
        uuid: null,
        currency: "USD",
        unitTokens: null,
        rates: null,
        tariff: null,
        catalogProvider: null,
        catalogModel: null,
        catalogSnapshot: null,
        matchedRule: null,
        competingRules: [],
        listPriceEquivalent: {
          available: true,
          reason: null,
          pricingSource: "official_catalog",
          valuationBasis: "official_base_catalog",
          provider: "supplier-a",
          model: "atlas-v1",
          currency: "USD",
          unitTokens: 1_000_000,
          rates: { input: "1.500", output: "6.000" },
          catalogProvider: "supplier-a",
          catalogModel: "atlas-v1",
          catalogSnapshot: "snap-2026-10",
          version: "catalog-atlas-v1",
          omittedConditions: null,
          publisherTariff: null,
        },
      },
      savedVersions: [
        {
          ...decEntry,
          status: ms >= decMs ? "shadowed" : "scheduled",
          isSelected: false,
          isCompeting: false,
          overriddenBy: null,
          overrideReason: ms >= decMs ? "bypassed_by_subscription_mode" : null,
        },
        {
          ...novEntry,
          status: ms >= novMs ? "shadowed" : "scheduled",
          isSelected: false,
          isCompeting: false,
          overriddenBy: null,
          overrideReason: ms >= novMs ? "bypassed_by_subscription_mode" : null,
        },
      ],
      intervals: [
        {
          start: null,
          end: null,
          containsSelectedAt: true,
          status: "subscription",
          reason: "subscription_billing",
          explanationCode: "explicit_subscription_mode",
          transitionReason: "explicit_subscription_mode",
          pricingSource: "subscription",
          valuationBasis: "subscription",
          effectiveFrom: null,
          version: null,
          uuid: null,
          currency: "USD",
          unitTokens: null,
          rates: null,
          tariff: null,
          catalogProvider: null,
          catalogModel: null,
          catalogSnapshot: null,
          matchedRule: null,
          competingRules: [],
        },
      ],
      warnings: [],
    }
  }

  const inBefore = ms < novMs
  const inNov = ms >= novMs && ms < decMs
  const inDec = ms >= decMs

  const intervals: ModelPricingExplain["intervals"] = [
    {
      start: null,
      end: NOV_START_UTC,
      containsSelectedAt: inBefore,
      status: "unknown",
      reason: "price_not_effective",
      explanationCode: "no_rule_effective_yet",
      transitionReason: "no_rule_effective_yet",
      pricingSource: null,
      valuationBasis: null,
      effectiveFrom: null,
      version: null,
      uuid: null,
      currency: null,
      unitTokens: null,
      rates: null,
      tariff: null,
      catalogProvider: null,
      catalogModel: null,
      catalogSnapshot: null,
      matchedRule: null,
      competingRules: [],
    },
    {
      start: NOV_START_UTC,
      end: DEC_START_UTC,
      containsSelectedAt: inNov,
      status: "matched",
      reason: null,
      explanationCode: "highest_priority_tier",
      transitionReason: "higher_priority_tier",
      pricingSource: "manual",
      valuationBasis: "effective_price",
      effectiveFrom: NOV_START_UTC,
      version: "rule-nov",
      uuid: "rule-nov",
      currency: "USD",
      unitTokens: 1_000_000,
      rates: { input: "1.231", output: "0" },
      tariff: null,
      catalogProvider: null,
      catalogModel: null,
      catalogSnapshot: null,
      matchedRule: novEntry,
      competingRules: [],
    },
    {
      start: DEC_START_UTC,
      end: null,
      containsSelectedAt: inDec,
      status: "matched",
      reason: null,
      explanationCode: "latest_effective_from",
      transitionReason: "newer_effective_from",
      pricingSource: "manual",
      valuationBasis: "effective_price",
      effectiveFrom: DEC_START_UTC,
      version: "rule-dec",
      uuid: "rule-dec",
      currency: "USD",
      unitTokens: 1_000_000,
      rates: { input: "1.234", output: "0" },
      tariff: null,
      catalogProvider: null,
      catalogModel: null,
      catalogSnapshot: null,
      matchedRule: decEntry,
      competingRules: [],
    },
  ]

  const novSummaryRef = {
    id: novEntry.id,
    uuid: novEntry.uuid,
    version: novEntry.version,
    kind: novEntry.kind,
    pricingSource: novEntry.pricingSource,
    priority: novEntry.priority,
    effectiveFrom: novEntry.effectiveFrom,
  }
  const decSummaryRef = {
    id: decEntry.id,
    uuid: decEntry.uuid,
    version: decEntry.version,
    kind: decEntry.kind,
    pricingSource: decEntry.pricingSource,
    priority: decEntry.priority,
    effectiveFrom: decEntry.effectiveFrom,
  }

  return {
    provider: "supplier-a",
    model: "atlas-v1",
    requestedProvider: "supplier-a",
    requestedModel: "atlas-v1",
    requestedResponseModel: null,
    at: atUtc,
    requestedAt: atParam,
    billingMode,
    valuationContext: "current_configuration",
    hasInvalidPriceConfiguration: false,
    resolution: inBefore
      ? {
          status: "unknown",
          reason: "price_not_effective",
          explanationCode: "no_rule_effective_yet",
          why: {
            code: "no_rule_effective_yet",
            summary: "No rule effective at or before the selected time.",
            winningPriority: null,
            winningEffectiveFrom: null,
            bypassedUnsupportedCatalog: null,
            shadowedCount: 0,
            competingCount: 0,
          },
          billingMode,
          pricingSource: null,
          valuationBasis: null,
          effectiveFrom: null,
          version: null,
          uuid: null,
          currency: null,
          unitTokens: null,
          rates: null,
          tariff: null,
          catalogProvider: null,
          catalogModel: null,
          catalogSnapshot: null,
          matchedRule: null,
          competingRules: [],
          listPriceEquivalent: null,
        }
      : inNov
        ? {
            status: "matched",
            reason: null,
            explanationCode: "highest_priority_tier",
            why: {
              code: "highest_priority_tier",
              summary: "Manual rule wins over reference rule.",
              winningPriority: 400,
              winningEffectiveFrom: NOV_START_UTC,
              bypassedUnsupportedCatalog: null,
              shadowedCount: 1,
              competingCount: 0,
            },
            billingMode,
            pricingSource: "manual",
            valuationBasis: "effective_price",
            effectiveFrom: NOV_START_UTC,
            version: "rule-nov",
            uuid: "rule-nov",
            currency: "USD",
            unitTokens: 1_000_000,
            rates: { input: "1.231", output: "0" },
            tariff: null,
            catalogProvider: null,
            catalogModel: null,
            catalogSnapshot: null,
            matchedRule: novEntry,
            competingRules: [],
            listPriceEquivalent: null,
          }
        : {
            status: "matched",
            reason: null,
            explanationCode: "latest_effective_from",
            why: {
              code: "latest_effective_from",
              summary: "Dec 1 manual rule supersedes Nov 1 manual rule.",
              winningPriority: 400,
              winningEffectiveFrom: DEC_START_UTC,
              bypassedUnsupportedCatalog: null,
              shadowedCount: 2,
              competingCount: 0,
            },
            billingMode,
            pricingSource: "manual",
            valuationBasis: "effective_price",
            effectiveFrom: DEC_START_UTC,
            version: "rule-dec",
            uuid: "rule-dec",
            currency: "USD",
            unitTokens: 1_000_000,
            rates: { input: "1.234", output: "0" },
            tariff: null,
            catalogProvider: null,
            catalogModel: null,
            catalogSnapshot: null,
            matchedRule: decEntry,
            competingRules: [],
            listPriceEquivalent: null,
          },
    savedVersions: [
      {
        ...decEntry,
        status: inDec ? "current" : "scheduled",
        isSelected: inDec,
        isCompeting: false,
        overriddenBy: null,
        overrideReason: null,
      },
      {
        ...novEntry,
        status: inNov ? "current" : inDec ? "past" : "scheduled",
        isSelected: inNov,
        isCompeting: false,
        overriddenBy: inDec ? decSummaryRef : null,
        overrideReason: inDec ? "newer_effective_from" : null,
      },
      {
        ...refEntry,
        status: inBefore ? "scheduled" : "shadowed",
        isSelected: false,
        isCompeting: false,
        overriddenBy: inNov ? novSummaryRef : inDec ? decSummaryRef : null,
        overrideReason: inBefore ? null : "higher_priority_tier",
      },
    ],
    intervals,
    warnings: [],
  }
}

function explainConditionalTariff(atParam: string): ModelPricingExplain {
  const atUtc = new Date(Date.parse(atParam))
    .toISOString()
    .replace(".000Z", "+00:00")
  const tariffEntry = {
    id: "space_rule:rule-tariff",
    uuid: "rule-tariff",
    version: "rule-tariff",
    origin: "space_rule" as const,
    kind: "manual" as const,
    pricingSource: "manual",
    valuationBasis: "effective_price" as const,
    priority: 400,
    currency: "CNY",
    unitTokens: null,
    rates: {},
    tariff: conditionalTariff,
    estimateListPrice: false,
    effectiveFrom: NOV_START_UTC,
    createdAt: "2026-10-21T00:00:00+00:00",
    catalogProvider: null,
    catalogModel: null,
    catalogSnapshot: null,
    unsupportedReason: null,
    invalid: false,
    invalidReason: null,
  }
  return {
    provider: "supplier-b",
    model: "tiered-v2",
    requestedProvider: "supplier-b",
    requestedModel: "tiered-v2",
    requestedResponseModel: null,
    at: atUtc,
    requestedAt: atParam,
    billingMode: null,
    valuationContext: "current_configuration",
    hasInvalidPriceConfiguration: false,
    resolution: {
      status: "matched",
      reason: null,
      explanationCode: "only_effective_rule",
      why: {
        code: "only_effective_rule",
        summary: "Only effective tariff rule.",
        winningPriority: 400,
        winningEffectiveFrom: NOV_START_UTC,
        bypassedUnsupportedCatalog: null,
        shadowedCount: 0,
        competingCount: 0,
      },
      billingMode: null,
      pricingSource: "manual",
      valuationBasis: "effective_price",
      effectiveFrom: NOV_START_UTC,
      version: "rule-tariff",
      uuid: "rule-tariff",
      currency: "CNY",
      unitTokens: null,
      rates: null,
      tariff: conditionalTariff,
      catalogProvider: null,
      catalogModel: null,
      catalogSnapshot: null,
      matchedRule: tariffEntry,
      competingRules: [],
      listPriceEquivalent: null,
    },
    savedVersions: [
      {
        ...tariffEntry,
        status: "current",
        isSelected: true,
        isCompeting: false,
        overriddenBy: null,
        overrideReason: null,
      },
    ],
    intervals: [
      {
        start: NOV_START_UTC,
        end: null,
        containsSelectedAt: true,
        status: "matched",
        reason: null,
        explanationCode: "only_effective_rule",
        transitionReason: "only_effective_rule",
        pricingSource: "manual",
        valuationBasis: "effective_price",
        effectiveFrom: NOV_START_UTC,
        version: "rule-tariff",
        uuid: "rule-tariff",
        currency: "CNY",
        unitTokens: null,
        rates: null,
        tariff: conditionalTariff,
        catalogProvider: null,
        catalogModel: null,
        catalogSnapshot: null,
        matchedRule: tariffEntry,
        competingRules: [],
      },
    ],
    warnings: [],
  }
}

async function setupRulesPage(page: Page, language = "en-US", theme = "light") {
  await prepare(page, language)
  await page.addInitScript(
    (selectedTheme) => localStorage.setItem("theme", selectedTheme),
    theme
  )
  await page.addInitScript(() =>
    localStorage.setItem("modelPricing.displayCurrency", "USD")
  )
  const explainRequests: URL[] = []
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url())
    const path = url.pathname
    const ok = (data: unknown) =>
      route.fulfill({ json: { code: 0, message: "success", data } })
    if (path === "/api/v1/version") return ok(localVersionObservation)
    if (path === "/api/v1/auth/me" || path === "/api/v1/user/me")
      return ok({
        user_uuid: "reviewer",
        name: "Reviewer",
        email: "review@example.invalid",
      })
    if (path === "/api/v1/spaces")
      return ok({
        items: [
          {
            space_id: "space-a",
            name: "Pricing review",
            type: 2,
            scope: 1,
            description: null,
            creator_name: "Reviewer",
            owner_uuid: "reviewer",
            is_owner: true,
            can_manage_admins: true,
            can_transfer_ownership: true,
            member_count: 1,
            agent_count: 1,
            status: 1,
            gmt_create: "2026-10-26T00:00:00Z",
            role: 1,
            permissions: ["model_pricing.read", "model_pricing.manage"],
            collaboration_enabled: true,
          },
        ],
      })
    if (path === "/api/v2/spaces/space-a/agents")
      return ok({ agents: [], agent_types: [] })
    if (path === "/api/v1/spaces/space-a/model-pricing/exchange-rates")
      return ok({
        baseCurrency: "USD",
        supportedCurrencies: ["USD", "CNY", "JPY"],
        rates: { USD: "1", CNY: "7.2", JPY: "150" },
        snapshotId: "fx-fixture",
        rateDate: "2026-10-23",
        fetchedAt: "2026-10-26T00:00:00Z",
        sourceName: "ECB",
        sourceUrl: "https://www.ecb.europa.eu/",
        status: "ready",
        lastError: null,
        scope: "global",
        canManage: true,
      })
    if (path === "/api/v1/spaces/space-a/model-pricing")
      return ok({
        catalog: {
          snapshotId: "snap-2026-10",
          fetchedAt: "2026-10-26T00:00:00Z",
          modelCount: 10,
          status: "ready",
          lastError: null,
          scope: "global",
          warnings: [],
        },
        rules: savedRules,
        canManage: true,
      })
    if (path === "/api/v1/spaces/space-a/model-pricing/explain") {
      explainRequests.push(url)
      const provider = url.searchParams.get("provider") ?? ""
      const model = url.searchParams.get("model") ?? ""
      const at = url.searchParams.get("at") ?? "2026-12-01T00:00:00+08:00"
      const billingMode =
        (url.searchParams.get("billingMode") as
          | "pay_as_you_go"
          | "subscription"
          | null) || null
      if (provider === "supplier-b" && model === "tiered-v2") {
        return ok(explainConditionalTariff(at))
      }
      if (provider === "supplier-c" && model === "tie-model") {
        const atUtc = new Date(Date.parse(at))
          .toISOString()
          .replace(".000Z", "+00:00")
        const tieA = {
          id: "legacy:tie-a",
          uuid: null,
          version: "tie-a",
          origin: "legacy" as const,
          kind: "legacy" as const,
          pricingSource: "manual",
          valuationBasis: "effective_price" as const,
          priority: 350,
          currency: "USD",
          unitTokens: 1_000_000,
          rates: { input: "1.11", output: "2.22" },
          tariff: null,
          estimateListPrice: false,
          effectiveFrom: NOV_START_UTC,
          createdAt: null,
          catalogProvider: null,
          catalogModel: null,
          catalogSnapshot: null,
          unsupportedReason: null,
          invalid: false,
          invalidReason: null,
        }
        const tieB = {
          ...tieA,
          id: "legacy:tie-b",
          version: "tie-b",
          rates: { input: "1.99", output: "3.33" },
        }
        return ok({
          provider: "supplier-c",
          model: "tie-model",
          requestedProvider: "supplier-c",
          requestedModel: "tie-model",
          requestedResponseModel: null,
          at: atUtc,
          requestedAt: at,
          billingMode,
          valuationContext: "current_configuration",
          hasInvalidPriceConfiguration: false,
          resolution: {
            status: "ambiguous",
            reason: "ambiguous_price_configuration",
            explanationCode: "ambiguous_priority_and_effective_time",
            why: {
              code: "ambiguous_priority_and_effective_time",
              summary: "Two rules tie at the same priority and effectiveFrom.",
              winningPriority: 350,
              winningEffectiveFrom: NOV_START_UTC,
              bypassedUnsupportedCatalog: null,
              shadowedCount: 0,
              competingCount: 2,
            },
            billingMode,
            pricingSource: null,
            valuationBasis: null,
            effectiveFrom: null,
            version: null,
            uuid: null,
            currency: null,
            unitTokens: null,
            rates: null,
            tariff: null,
            catalogProvider: null,
            catalogModel: null,
            catalogSnapshot: null,
            matchedRule: null,
            competingRules: [tieA, tieB],
            listPriceEquivalent: null,
          },
          savedVersions: [
            {
              ...tieA,
              status: "shadowed",
              isSelected: false,
              isCompeting: true,
              overriddenBy: null,
              overrideReason: "ambiguous_tie",
            },
            {
              ...tieB,
              status: "shadowed",
              isSelected: false,
              isCompeting: true,
              overriddenBy: null,
              overrideReason: "ambiguous_tie",
            },
          ],
          intervals: [
            {
              start: NOV_START_UTC,
              end: null,
              containsSelectedAt: true,
              status: "ambiguous",
              reason: "ambiguous_price_configuration",
              explanationCode: "ambiguous_priority_and_effective_time",
              transitionReason: "ambiguous_tie",
              pricingSource: null,
              valuationBasis: null,
              effectiveFrom: null,
              version: null,
              uuid: null,
              currency: null,
              unitTokens: null,
              rates: null,
              tariff: null,
              catalogProvider: null,
              catalogModel: null,
              catalogSnapshot: null,
              matchedRule: null,
              competingRules: [tieA, tieB],
            },
          ],
          warnings: [],
        } satisfies ModelPricingExplain)
      }
      return ok(explainAtlasAt(at, billingMode))
    }
    return ok({})
  })
  await page.goto("/model-pricing?spaceId=space-a&tab=rules")
  await expect(page.locator("#pricing-panel-rules")).toBeVisible()
  return { explainRequests }
}

test("Price rules groups saved versions, evaluates Nov/Dec UTC+8 boundaries, shows intervals and conditional tariff conditions", async ({
  page,
}, testInfo) => {
  await page.clock.setFixedTime(new Date("2026-11-15T04:00:00Z"))
  const { explainRequests } = await setupRulesPage(page, "en-US", "light")

  const groups = page.locator("[data-pricing-rule-group]")
  await expect(groups).toHaveCount(2)
  const atlasGroup = groups.filter({ hasText: "supplier-a / atlas-v1" })
  await expect(atlasGroup).toContainText("3 versions")
  await expect(atlasGroup).toContainText("1.231")
  await expect(atlasGroup).toContainText("1.234")
  await expect(atlasGroup).toContainText("UTC+8")
  // Grouped list directly shows status badges and half-open [start, end) intervals
  await expect(
    atlasGroup.locator('tr[data-rule-version-status="current"]')
  ).toContainText("1.231")
  await expect(
    atlasGroup.locator('tr[data-rule-version-status="current"]')
  ).toContainText("[11/1/2026, 00:00:00 UTC+8, 12/1/2026, 00:00:00 UTC+8)")
  await expect(
    atlasGroup.locator('tr[data-rule-version-status="scheduled"]')
  ).toContainText("[12/1/2026, 00:00:00 UTC+8, +∞)")
  await expect(
    atlasGroup.locator('tr[data-rule-version-status="shadowed"]')
  ).toContainText(
    uiText("en-US", "modelPricing.explain.overrideReasons.higher_priority_tier")
  )

  // Open History & explain inline inside supplier-a / atlas-v1
  await atlasGroup.locator("[data-pricing-group-explain]").click()
  const panel = atlasGroup.getByTestId("pricing-explain-panel")
  await expect(panel).toBeVisible()
  await expect(panel.locator("[data-pricing-explain-offset]")).toHaveText(
    "UTC+8"
  )

  const submit = panel.getByRole("button", {
    name: uiText("en-US", "modelPricing.explain.submit"),
  })
  const atInput = panel.locator("#pricing-explain-at")

  // 1) Oct 31, 2026 23:59 UTC+8 -> price_not_effective
  await atInput.fill("2026-10-31T23:59")
  await submit.click()
  await expect(
    panel.locator('[data-pricing-resolution-status="unknown"]')
  ).toBeVisible()
  await expect(
    panel.locator('[data-pricing-resolution-reason="price_not_effective"]')
  ).toContainText(uiText("en-US", "modelPricing.reasons.price_not_effective"))
  expect(explainRequests.at(-1)?.searchParams.get("at")).toBe(
    "2026-10-31T23:59:00+08:00"
  )

  // 2) Nov 30, 2026 23:59 UTC+8 -> Nov rule (1.231), Dec rule Scheduled, Reference Shadowed
  await atInput.fill("2026-11-30T23:59")
  await submit.click()
  const resolution = panel.locator("[data-pricing-explain-resolution]")
  await expect(
    resolution.locator('[data-pricing-resolution-status="matched"]')
  ).toBeVisible()
  await expect(resolution).toContainText("Input: 1.231")
  await expect(resolution).toContainText("Output: 0")
  await expect(
    panel.locator('[data-pricing-interval][data-selected-interval="true"]')
  ).toContainText("1.231")
  const firstInterval = panel.locator("[data-pricing-interval]").first()
  await expect(firstInterval).toContainText(
    uiText(
      "en-US",
      "modelPricing.explain.intervalTransitions.no_rule_effective_yet"
    )
  )
  await expect(firstInterval).not.toContainText(
    "at or before the selected time"
  )
  await expect(firstInterval).not.toContainText(
    uiText("en-US", "modelPricing.reasons.price_not_effective")
  )
  const versions = panel.locator("[data-pricing-explain-versions]")
  await expect(
    versions.locator(
      '[data-pricing-saved-version][data-version-status="current"]'
    )
  ).toContainText("1.231")
  await expect(
    versions.locator(
      '[data-pricing-saved-version][data-version-status="scheduled"]'
    )
  ).toContainText("1.234")
  await expect(
    versions.locator(
      '[data-pricing-saved-version][data-version-status="shadowed"]'
    )
  ).toContainText(
    uiText("en-US", "modelPricing.explain.overrideReasons.higher_priority_tier")
  )
  await page.screenshot({
    path: testInfo.outputPath("rules-explain-nov30-utc8.png"),
    fullPage: true,
    animations: "disabled",
  })
  await panel
    .locator("[data-pricing-explain-intervals]")
    .scrollIntoViewIfNeeded()
  await page.screenshot({
    path: testInfo.outputPath("rules-explain-intervals-versions.png"),
    fullPage: true,
    animations: "disabled",
  })

  // 3) Dec 1, 2026 00:00 UTC+8 -> Dec rule (1.234), Nov rule Past with override reason
  await atInput.fill("2026-12-01T00:00")
  await submit.click()
  await expect(resolution).toContainText("Input: 1.234")
  await expect(
    panel.locator('[data-pricing-interval][data-selected-interval="true"]')
  ).toContainText("1.234")
  await expect(
    versions.locator('[data-pricing-saved-version][data-version-status="past"]')
  ).toContainText(
    uiText("en-US", "modelPricing.explain.overrideReasons.newer_effective_from")
  )
  expect(explainRequests.at(-1)?.searchParams.get("at")).toBe(
    "2026-12-01T00:00:00+08:00"
  )

  // 4) Explicit subscription billingMode -> subscription_billing + official listPriceEquivalent preview
  await panel
    .locator("#pricing-explain-billing-mode")
    .selectOption("subscription")
  await submit.click()
  await expect(
    resolution.locator('[data-pricing-resolution-status="subscription"]')
  ).toBeVisible()
  await expect(
    panel.locator("[data-pricing-explain-equivalent]")
  ).toContainText("1.500")

  // 5) Conditional tariff group -> opens inline inside the lower group card and shows base rates + conditional overrides & units
  const tariffGroup = groups.filter({ hasText: "supplier-b / tiered-v2" })
  await tariffGroup.locator("[data-pricing-group-explain]").click()
  const tariffPanel = tariffGroup.getByTestId("pricing-explain-panel")
  await expect(tariffPanel).toBeVisible()
  await expect(tariffPanel).toContainText("CNY")
  await expect(tariffPanel).toContainText("1.2345 / 1000000")
  await expect(tariffPanel).toContainText("0.9876 / 1000000")
  await expect(tariffPanel).toContainText("tier=batch")
  await expect(tariffPanel).toContainText("200,000")
  await expect(tariffPanel).toContainText("00:00–08:00 (Asia/Shanghai)")
  await page.screenshot({
    path: testInfo.outputPath("rules-explain-conditional-tariff.png"),
    fullPage: true,
    animations: "disabled",
  })

  // 6) Ambiguous tie -> displays ambiguous status + competing rules
  await tariffPanel.locator("#pricing-explain-provider").fill("supplier-c")
  await tariffPanel.locator("#pricing-explain-model").fill("tie-model")
  await tariffPanel.locator("#pricing-explain-at").fill("2026-11-15T12:00")
  await tariffPanel
    .getByRole("button", {
      name: uiText("en-US", "modelPricing.explain.submit"),
    })
    .click()
  await expect(
    tariffPanel.locator('[data-pricing-resolution-status="ambiguous"]')
  ).toBeVisible()
  const competing = tariffPanel.locator("[data-pricing-explain-competing]")
  await expect(competing).toContainText("Input: 1.11")
  await expect(competing).toContainText("Input: 1.99")
})

function pricingTraceFixture(): NativeTraceDetailResponse {
  const root: OTelSpan = {
    trace_id: "pricing-trace",
    span_id: "root",
    name: "Pricing workflow",
    start_time_unix_nano: "2026-11-30T15:58:00Z",
    end_time_unix_nano: "2026-11-30T16:02:00Z",
    attributes: { "langfuse.observation.type": "AGENT" },
    status: { code: "OK", message: "" },
  }
  const estimatedRule: OTelSpan = {
    trace_id: "pricing-trace",
    span_id: "span-estimated-rule",
    parent_span_id: "root",
    name: "chat atlas-v1",
    start_time_unix_nano: "2026-11-30T15:59:00Z",
    end_time_unix_nano: "2026-11-30T15:59:01Z",
    attributes: {
      "gen_ai.operation.name": "chat",
      "gen_ai.provider.name": "supplier-a",
      "gen_ai.request.model": "atlas-v1",
      "gen_ai.response.model": "atlas-v1-2026-11",
      "gen_ai.usage.input_tokens": 1000,
      "gen_ai.usage.output_tokens": 0,
    },
    usage: {
      total: 1000,
      cost: {
        total: "0.001231",
        source: "estimated",
        currency: "USD",
        pricingSource: "manual",
        valuationBasis: "effective_price",
        pricingVersion: "rule-nov",
        pricingEffectiveFrom: NOV_START_UTC,
      },
    },
    costCoverage: {
      billableCalls: 1,
      knownCostCalls: 1,
      reportedCalls: 0,
      manualCalls: 1,
      aliasCalls: 0,
      catalogCalls: 0,
      referenceCalls: 0,
      unknownCalls: 0,
      knownSubtotal: "0.001231",
      referenceSubtotal: null,
      currency: "USD",
      unknownReasons: {},
      additive: true,
    },
    status: { code: "OK", message: "" },
  }
  const estimatedCatalog: OTelSpan = {
    trace_id: "pricing-trace",
    span_id: "span-catalog",
    parent_span_id: "root",
    name: "chat gpt-4.1",
    start_time_unix_nano: "2026-11-30T16:00:00Z",
    end_time_unix_nano: "2026-11-30T16:00:01Z",
    attributes: {
      "gen_ai.operation.name": "chat",
      "gen_ai.provider.name": "openai",
      "gen_ai.request.model": "gpt-4.1",
    },
    usage: {
      total: 500,
      cost: {
        total: "0.002",
        source: "estimated",
        currency: "USD",
        pricingSource: "catalog",
        valuationBasis: "current_catalog",
        catalogProvider: "openai",
        catalogModel: "gpt-4.1",
        catalogSnapshot: "snap-2026-10",
      },
    },
    costCoverage: {
      billableCalls: 1,
      knownCostCalls: 1,
      reportedCalls: 0,
      manualCalls: 0,
      aliasCalls: 0,
      catalogCalls: 1,
      referenceCalls: 0,
      unknownCalls: 0,
      knownSubtotal: "0.002",
      referenceSubtotal: null,
      currency: "USD",
      unknownReasons: {},
      additive: true,
    },
    status: { code: "OK", message: "" },
  }
  const reportedZero: OTelSpan = {
    trace_id: "pricing-trace",
    span_id: "span-reported-zero",
    parent_span_id: "root",
    name: "chat free-tier",
    start_time_unix_nano: "2026-11-30T16:00:10Z",
    end_time_unix_nano: "2026-11-30T16:00:11Z",
    attributes: {
      "gen_ai.operation.name": "chat",
      "gen_ai.provider.name": "supplier-a",
      "gen_ai.request.model": "atlas-v1",
      "gen_ai.usage.total_cost": 0,
    },
    usage: {
      total: 500,
      cost: {
        total: "0",
        source: "reported",
        pricingSource: "reported",
        currency: "USD",
      },
    },
    costCoverage: {
      billableCalls: 1,
      knownCostCalls: 1,
      reportedCalls: 1,
      manualCalls: 0,
      aliasCalls: 0,
      catalogCalls: 0,
      referenceCalls: 0,
      unknownCalls: 0,
      knownSubtotal: "0",
      referenceSubtotal: null,
      currency: "USD",
      unknownReasons: {},
      additive: true,
    },
    status: { code: "OK", message: "" },
  }
  const subscriptionSpan: OTelSpan = {
    trace_id: "pricing-trace",
    span_id: "span-subscription",
    parent_span_id: "root",
    name: "chat sub-call",
    start_time_unix_nano: "2026-11-30T16:00:20Z",
    end_time_unix_nano: "2026-11-30T16:00:21Z",
    attributes: {
      "gen_ai.operation.name": "chat",
      "gen_ai.provider.name": "supplier-a",
      "gen_ai.request.model": "atlas-v1",
      "gen_ai.response.model": "atlas-v1-2026-11",
      "aivision.billing.mode": "subscription",
    },
    usage: {
      total: 800,
      cost: {
        total: null,
        billingMode: "subscription",
        pricingSource: "subscription",
        valuationBasis: "subscription",
        reason: "subscription_billing",
        reportedCost: { total: "0.01", currency: "USD" },
        listPriceEquivalent: {
          total: "0.0045",
          currency: "USD",
          pricingSource: "official_catalog",
        },
      },
    },
    costCoverage: {
      billableCalls: 1,
      knownCostCalls: 0,
      reportedCalls: 0,
      manualCalls: 0,
      aliasCalls: 0,
      catalogCalls: 0,
      referenceCalls: 0,
      subscriptionCalls: 1,
      listPriceEquivalentCalls: 1,
      unknownCalls: 1,
      knownSubtotal: null,
      referenceSubtotal: null,
      listPriceEquivalentSubtotal: "0.0045",
      listPriceEquivalentSources: { official_catalog: 1 },
      currency: "USD",
      unknownReasons: { subscription_billing: 1 },
      additive: true,
    },
    status: { code: "OK", message: "" },
  }
  const partialSpan: OTelSpan = {
    trace_id: "pricing-trace",
    span_id: "span-partial",
    parent_span_id: "root",
    name: "chat partial-call",
    start_time_unix_nano: "2026-11-30T16:00:30Z",
    end_time_unix_nano: "2026-11-30T16:00:31Z",
    attributes: {
      "gen_ai.operation.name": "chat",
      "gen_ai.provider.name": "supplier-a",
      "gen_ai.request.model": "atlas-v1",
    },
    usage: {
      total: 400,
      cost: {
        total: null,
        knownSubtotal: "0.0005",
        source: "estimated",
        pricingSource: "manual",
        valuationBasis: "effective_price",
        pricingVersion: "rule-dec",
        pricingEffectiveFrom: DEC_START_UTC,
        reason: "price_bucket_missing",
      },
    },
    costCoverage: {
      billableCalls: 1,
      knownCostCalls: 0,
      reportedCalls: 0,
      manualCalls: 0,
      aliasCalls: 0,
      catalogCalls: 0,
      referenceCalls: 0,
      unknownCalls: 1,
      knownSubtotal: "0.0005",
      referenceSubtotal: null,
      currency: "USD",
      unknownReasons: { price_bucket_missing: 1 },
      additive: true,
    },
    status: { code: "OK", message: "" },
  }
  const nonAdditiveSpan: OTelSpan = {
    trace_id: "pricing-trace",
    span_id: "span-non-additive",
    parent_span_id: "root",
    name: "chat overlap-call",
    start_time_unix_nano: "2026-11-30T16:00:40Z",
    end_time_unix_nano: "2026-11-30T16:00:41Z",
    attributes: {
      "gen_ai.operation.name": "chat",
      "gen_ai.provider.name": "supplier-a",
      "gen_ai.request.model": "atlas-v1",
    },
    usage: {
      total: 300,
      cost: {
        total: "0.09",
        source: "estimated",
        pricingSource: "manual",
        valuationBasis: "effective_price",
      },
    },
    costCoverage: {
      billableCalls: 1,
      knownCostCalls: 1,
      reportedCalls: 0,
      manualCalls: 1,
      aliasCalls: 0,
      catalogCalls: 0,
      referenceCalls: 0,
      unknownCalls: 0,
      knownSubtotal: null,
      referenceSubtotal: null,
      currency: "USD",
      unknownReasons: {},
      additive: false,
    },
    status: { code: "OK", message: "" },
  }

  return {
    traceId: "pricing-trace",
    spans: [
      root,
      estimatedRule,
      estimatedCatalog,
      reportedZero,
      subscriptionSpan,
      partialSpan,
      nonAdditiveSpan,
    ],
    semantics: {
      rootObservationId: "root",
      rootSelectionReason: "trace_root:explicit",
      missingParentIds: [],
      input: "Pricing check",
      output: "Done",
      outputState: "available",
    },
  }
}

async function openAuthenticatedTrace(
  page: Page,
  options: { permissions: string[]; language?: string }
) {
  const language = options.language ?? "en-US"
  await prepare(page, language)
  await page.addInitScript(() =>
    localStorage.setItem("modelPricing.displayCurrency", "USD")
  )
  const detail = pricingTraceFixture()
  const pricingRequests: string[] = []
  const explainRequests: URL[] = []

  await mcpPage(page, {
    traceDetail: true,
    spacePermissions: options.permissions,
    navigate: false,
  })
  await page.route(
    "**/api/v1/spaces/space-a/model-pricing/**",
    async (route) => {
      const url = new URL(route.request().url())
      pricingRequests.push(url.pathname)
      if (url.pathname.endsWith("/exchange-rates")) {
        return route.fulfill({
          json: {
            code: 0,
            data: {
              baseCurrency: "USD",
              supportedCurrencies: ["USD", "CNY", "JPY"],
              rates: { USD: "1", CNY: "7.2", JPY: "150" },
              snapshotId: "fx-fixture",
              rateDate: "2026-10-23",
              fetchedAt: "2026-10-26T00:00:00Z",
              sourceName: "ECB",
              sourceUrl: "https://www.ecb.europa.eu/",
              status: "ready",
              lastError: null,
              scope: "global",
              canManage: false,
            },
          },
        })
      }
      if (url.pathname.endsWith("/explain")) {
        explainRequests.push(url)
        const at = url.searchParams.get("at") ?? "2026-11-30T15:59:00Z"
        const billingMode =
          (url.searchParams.get("billingMode") as
            | "pay_as_you_go"
            | "subscription"
            | null) || null
        return route.fulfill({
          json: {
            code: 0,
            message: "success",
            data: explainAtlasAt(at, billingMode),
          },
        })
      }
      return route.fulfill({ json: { code: 0, data: {} } })
    }
  )
  await page.route(
    /\/api\/v1\/spaces\/space-a\/signoz\/traces\/list(?:\?.*)?$/,
    (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            data: [],
            meta: { page: 1, limit: 20, totalItems: 0, totalPages: 0 },
          },
        },
      })
  )
  await page.route(
    /\/api\/v1\/spaces\/space-a\/signoz\/trace\/pricing-trace\/detail(?:\?.*)?$/,
    (route) => route.fulfill({ json: { code: 0, data: detail } })
  )
  await page.route(
    /\/api\/v1\/spaces\/space-a\/signoz\/trace\/pricing-trace\/span\/[^/]+\/detail(?:\?.*)?$/,
    (route) => {
      const path = new URL(route.request().url()).pathname
      const spanId = path.split("/span/")[1]?.split("/")[0]
      const found = detail.spans.find((s) => s.span_id === spanId)
      return route.fulfill({ json: { code: 0, data: found } })
    }
  )

  await page.goto(
    `/trace?spaceId=space-a&agent=Codex&traceId=${detail.traceId}&from=2026-11-30T15%3A00%3A00Z&to=2026-11-30T17%3A00%3A00Z`
  )
  await expect(
    page.locator(
      '[data-testid="native-chain-span"][data-span-id="span-estimated-rule"]'
    )
  ).toBeVisible()
  return { pricingRequests, explainRequests }
}

test("Trace call explanation distinguishes estimated rules, current catalog, reported 0, subscription equivalents, partial subtotals, and non-additive coverage", async ({
  page,
}, testInfo) => {
  const { explainRequests } = await openAuthenticatedTrace(page, {
    permissions: ["telemetry.trace.read", "model_pricing.read"],
  })

  const clickSpan = (id: string) =>
    page
      .locator(`[data-testid="native-chain-span"][data-span-id="${id}"]`)
      .click()

  // 1) Estimated effective_price rule: uses canonical request model (atlas-v1) & opens separate Space lookup
  await clickSpan("span-estimated-rule")
  const spanPanel = page.getByTestId("native-span-detail")
  const explainBox = spanPanel.getByTestId("span-pricing-explanation")
  await expect(explainBox).toBeVisible()
  await expect(explainBox).toContainText("supplier-a")
  await expect(explainBox).toContainText("atlas-v1")
  await expect(explainBox).toContainText("rule-nov")
  await expect(explainBox).toContainText("UTC+8")
  expect(explainRequests).toHaveLength(0)

  await explainBox.getByTestId("span-explain-pricing-button").click()
  const dialog = page.getByRole("dialog", {
    name: uiText("en-US", "modelPricing.traceExplain.dialogTitle"),
  })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByTestId("span-explain-config-notice")).toContainText(
    uiText("en-US", "modelPricing.traceExplain.separateLookupTitle")
  )
  await expect(dialog).toContainText("Input: 1.231")
  expect(explainRequests.at(-1)?.searchParams.get("provider")).toBe(
    "supplier-a"
  )
  expect(explainRequests.at(-1)?.searchParams.get("model")).toBe("atlas-v1")
  expect(explainRequests.at(-1)?.searchParams.get("responseModel")).toBe(
    "atlas-v1-2026-11"
  )
  await page.screenshot({
    path: testInfo.outputPath("trace-call-explain-dialog.png"),
    animations: "disabled",
  })

  // Editing provider/model inside dialog must NOT leak original span's responseModel
  await dialog.locator("#pricing-explain-provider").fill("supplier-b")
  await dialog.locator("#pricing-explain-model").fill("tiered-v2")
  await dialog
    .getByRole("button", {
      name: uiText("en-US", "modelPricing.explain.submit"),
    })
    .click()
  await expect
    .poll(() => explainRequests.at(-1)?.searchParams.get("model"))
    .toBe("tiered-v2")
  expect(explainRequests.at(-1)?.searchParams.get("responseModel")).toBeNull()

  await page.keyboard.press("Escape")
  await expect(dialog).toHaveCount(0)

  // 2) Current catalog estimate
  await clickSpan("span-catalog")
  await expect(explainBox).toContainText(
    uiText("en-US", "modelPricing.traceExplain.badges.estimatedCatalog")
  )
  await expect(explainBox).toContainText(
    uiText("en-US", "modelPricing.traceExplain.currentCatalogBasisNote")
  )
  await expect(explainBox).toContainText("snap-2026-10")

  // 3) Authoritative reported 0 charge
  await clickSpan("span-reported-zero")
  await expect(explainBox).toContainText(
    uiText("en-US", "modelPricing.traceExplain.badges.reportedZero")
  )
  await expect(explainBox).toContainText(
    uiText("en-US", "modelPricing.traceExplain.reportedZeroNote")
  )
  await page.screenshot({
    path: testInfo.outputPath("trace-call-reported-zero.png"),
    animations: "disabled",
  })
  await explainBox.getByTestId("span-explain-pricing-button").click()
  const reportedDialog = page.getByRole("dialog", {
    name: uiText("en-US", "modelPricing.traceExplain.dialogTitle"),
  })
  await expect(
    reportedDialog.getByTestId("span-explain-config-notice")
  ).toContainText("USD 0.00")

  // Non-whole-minute timestamp (:10 seconds) must submit cleanly without HTML5 stepMismatch
  const reportedAtInput = reportedDialog.locator("#pricing-explain-at")
  await expect(reportedAtInput).toHaveAttribute("step", "1")
  await expect(reportedAtInput).toHaveValue("2026-12-01T00:00:10")
  const beforeManualSubmit = explainRequests.length
  await reportedDialog
    .locator("#pricing-explain-billing-mode")
    .selectOption("subscription")
  await reportedDialog
    .getByRole("button", {
      name: uiText("en-US", "modelPricing.explain.submit"),
    })
    .click()
  await expect
    .poll(() => explainRequests.length)
    .toBeGreaterThan(beforeManualSubmit)
  expect(explainRequests.at(-1)?.searchParams.get("billingMode")).toBe(
    "subscription"
  )
  await expect(
    reportedDialog.locator('[data-pricing-resolution-status="subscription"]')
  ).toBeVisible()
  await page.keyboard.press("Escape")

  // 4) Subscription equivalent & unattributed reported cost stay strictly distinct
  await clickSpan("span-subscription")
  await expect(explainBox).toContainText(
    uiText("en-US", "modelPricing.cost.subscriptionActualUnknown")
  )
  await expect(
    explainBox.getByTestId("span-subscription-equivalent")
  ).toContainText("USD 0.0045")
  await expect(explainBox).toContainText("USD 0.01")

  // 5) Partial subtotal stays distinct from complete total
  await clickSpan("span-partial")
  await expect(explainBox).toContainText(
    uiText("en-US", "modelPricing.traceExplain.badges.partial")
  )
  await expect(explainBox).toContainText("USD 0.0005")
  await expect(explainBox).toContainText(
    uiText("en-US", "modelPricing.reasons.price_bucket_missing")
  )

  // 6) Non-additive coverage hides additive amount
  await clickSpan("span-non-additive")
  await expect(explainBox).toContainText(
    uiText("en-US", "modelPricing.traceExplain.badges.nonAdditive")
  )
  await expect(explainBox).not.toContainText("0.09")
})

test("without model_pricing.read, Trace call hides rule details and makes ZERO /model-pricing/* requests", async ({
  page,
}) => {
  const { pricingRequests } = await openAuthenticatedTrace(page, {
    permissions: ["telemetry.trace.read"],
  })

  for (const spanId of [
    "span-estimated-rule",
    "span-reported-zero",
    "span-subscription",
  ]) {
    await page
      .locator(`[data-testid="native-chain-span"][data-span-id="${spanId}"]`)
      .click()
    const panel = page.getByTestId("native-span-detail")
    await expect(panel.locator("[data-cost-summary]")).toBeVisible()
    await expect(panel.getByTestId("span-pricing-explanation")).toHaveCount(0)
  }
  expect(pricingRequests).toEqual([])
})

test("on a signed share link (labsApi=false), Trace call keeps CostSummary only and makes ZERO /model-pricing/* requests", async ({
  page,
}) => {
  await prepare(page, "en-US")
  const unexpected = await publicTrace(page, pricingTraceFixture())
  for (const spanId of [
    "span-estimated-rule",
    "span-reported-zero",
    "span-subscription",
  ]) {
    await page
      .locator(`[data-testid="native-chain-span"][data-span-id="${spanId}"]`)
      .click()
    const panel = page.getByTestId("native-span-detail")
    await expect(panel.locator("[data-cost-summary]")).toBeVisible()
    await expect(panel.getByTestId("span-pricing-explanation")).toHaveCount(0)
  }
  expect(unexpected.filter((p) => p.includes("/model-pricing"))).toEqual([])
  expect(unexpected).toEqual([])
})

for (const [language, theme] of [
  ["en-US", "light"],
  ["zh-CN", "dark"],
  ["ja-JP", "light"],
] as const) {
  test(`${language} ${theme} 390px mobile: grouped rules and explain panel have zero horizontal overflow`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await setupRulesPage(page, language, theme)
    await page
      .locator("[data-pricing-rule-group]")
      .first()
      .locator("[data-pricing-group-explain]")
      .click()
    const panel = page.getByTestId("pricing-explain-panel")
    await expect(
      panel.locator("[data-pricing-explain-resolution]")
    ).toBeVisible()
    await expect(
      panel.locator("[data-pricing-explain-intervals]")
    ).toBeVisible()
    await expect(panel.locator("[data-pricing-explain-versions]")).toBeVisible()
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth
      )
    ).toBe(true)
    await page.screenshot({
      path: testInfo.outputPath(
        `rules-explain-mobile-${language}-${theme}.png`
      ),
      fullPage: true,
      animations: "disabled",
    })
  })
}

test("Price rules consumes single-batch ruleHistory for catalog/legacy precedence, unitTokens, consistent legacy labeling, and incomplete legacy tariffs", async ({
  page,
}, testInfo) => {
  await page.clock.setFixedTime(new Date("2026-11-15T04:00:00Z"))
  await prepare(page, "en-US")
  await page.addInitScript(() => localStorage.setItem("theme", "light"))
  await page.addInitScript(() =>
    localStorage.setItem("modelPricing.displayCurrency", "USD")
  )

  const pageErrors: Error[] = []
  page.on("pageerror", (error) => pageErrors.push(error))

  const historyAt = "2026-11-15T04:00:00+00:00"
  const batchRules: PricingRule[] = [
    {
      uuid: "rule-ref-gpt41",
      version: "rule-ref-gpt41",
      provider: "openai",
      model: "gpt-4.1",
      kind: "reference",
      effectiveFrom: NOV_START_UTC,
      rates: { input: "2.5", output: "10" },
      catalogProvider: "openai",
      catalogModel: "gpt-4.1",
      active: true,
      createdAt: "2026-10-18T00:00:00+00:00",
    },
    {
      uuid: "rule-ref-claude",
      version: "rule-ref-claude",
      provider: "anthropic",
      model: "claude-special",
      kind: "reference",
      effectiveFrom: NOV_START_UTC,
      rates: { input: "2.5", output: "10" },
      catalogProvider: "anthropic",
      catalogModel: "claude-3-7",
      active: true,
      createdAt: "2026-10-18T00:00:00+00:00",
    },
    {
      uuid: "rule-alias-legacy",
      version: "rule-alias-legacy",
      provider: "supplier-legacy",
      model: "legacy-1k",
      kind: "alias",
      effectiveFrom: NOV_START_UTC,
      rates: { input: "1.231", output: "2.462" },
      catalogProvider: "openai",
      catalogModel: "gpt-4.1",
      active: true,
      createdAt: "2026-10-18T00:00:00+00:00",
    },
    {
      uuid: "rule-broken-ref",
      version: "rule-broken-ref",
      provider: "supplier-broken",
      model: "bad-legacy",
      kind: "reference",
      effectiveFrom: NOV_START_UTC,
      rates: { input: "3.0", output: "6.0" },
      active: true,
      createdAt: "2026-10-18T00:00:00+00:00",
    },
  ]

  const catalogGpt41 = {
    id: "catalog:snap-2026-10:openai/gpt-4.1",
    uuid: null,
    version: "snap-2026-10:openai/gpt-4.1",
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
    catalogSnapshot: "snap-2026-10",
    unsupportedReason: null,
    invalid: false,
    invalidReason: null,
  }
  const refClaude = {
    id: "space_rule:rule-ref-claude",
    uuid: "rule-ref-claude",
    version: "rule-ref-claude",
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
    effectiveFrom: NOV_START_UTC,
    createdAt: "2026-10-18T00:00:00+00:00",
    catalogProvider: "anthropic",
    catalogModel: "claude-3-7",
    catalogSnapshot: "snap-2026-10",
    unsupportedReason: null,
    invalid: false,
    invalidReason: null,
  }
  const legacy1kEntry = {
    id: "legacy:supplier-legacy/legacy-1k:1",
    uuid: null,
    version: "legacy-1k-v1",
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
    effectiveFrom: NOV_START_UTC,
    createdAt: null,
    catalogProvider: null,
    catalogModel: null,
    catalogSnapshot: null,
    unsupportedReason: null,
    invalid: false,
    invalidReason: null,
  }
  const aliasLegacyEntry = {
    id: "space_rule:rule-alias-legacy",
    uuid: "rule-alias-legacy",
    version: "rule-alias-legacy",
    origin: "space_rule" as const,
    kind: "alias" as const,
    pricingSource: "alias",
    valuationBasis: "effective_price" as const,
    priority: 300,
    currency: "USD",
    unitTokens: 1_000_000,
    rates: { input: "1.231", output: "2.462" },
    tariff: null,
    estimateListPrice: false,
    effectiveFrom: NOV_START_UTC,
    createdAt: "2026-10-18T00:00:00+00:00",
    catalogProvider: "openai",
    catalogModel: "gpt-4.1",
    catalogSnapshot: "snap-2026-10",
    unsupportedReason: null,
    invalid: false,
    invalidReason: null,
  }
  const brokenLegacyEntry = {
    id: "legacy:supplier-broken/bad-legacy:1",
    uuid: null,
    version: "bad-legacy-v1",
    origin: "legacy" as const,
    kind: "legacy" as const,
    pricingSource: "manual",
    valuationBasis: "effective_price" as const,
    priority: 350,
    currency: "USD",
    unitTokens: null,
    rates: {},
    tariff: null,
    estimateListPrice: false,
    effectiveFrom: NOV_START_UTC,
    createdAt: null,
    catalogProvider: null,
    catalogModel: null,
    catalogSnapshot: null,
    unsupportedReason: null,
    invalid: true,
    invalidReason: "invalid_price_configuration",
  }

  const legacyGroupHistory: PricingRuleGroupHistory = {
    requestedProvider: "supplier-legacy",
    requestedModel: "legacy-1k",
    at: historyAt,
    valuationContext: "current_configuration",
    hasInvalidPriceConfiguration: false,
    resolution: {
      status: "matched",
      reason: null,
      explanationCode: "highest_priority_tier",
      why: {
        code: "highest_priority_tier",
        summary: "Legacy price outranks Space alias.",
        winningPriority: 350,
        winningEffectiveFrom: NOV_START_UTC,
        bypassedUnsupportedCatalog: null,
        shadowedCount: 1,
        competingCount: 0,
      },
      billingMode: null,
      pricingSource: "manual",
      valuationBasis: "effective_price",
      effectiveFrom: NOV_START_UTC,
      version: legacy1kEntry.version,
      uuid: null,
      currency: "USD",
      unitTokens: 1000,
      rates: legacy1kEntry.rates,
      tariff: null,
      catalogProvider: null,
      catalogModel: null,
      catalogSnapshot: null,
      matchedRule: legacy1kEntry,
      competingRules: [],
      listPriceEquivalent: null,
    },
    savedVersions: [
      {
        ...legacy1kEntry,
        status: "current",
        isSelected: true,
        isCompeting: false,
        overriddenBy: null,
        overrideReason: null,
      },
      {
        ...aliasLegacyEntry,
        status: "shadowed",
        isSelected: false,
        isCompeting: false,
        overriddenBy: {
          id: legacy1kEntry.id,
          uuid: null,
          version: legacy1kEntry.version,
          kind: "legacy",
          pricingSource: "manual",
          priority: 350,
          effectiveFrom: NOV_START_UTC,
        },
        overrideReason: "higher_priority_tier",
      },
    ],
    intervals: [
      {
        start: NOV_START_UTC,
        end: null,
        containsSelectedAt: true,
        status: "matched",
        reason: null,
        explanationCode: "highest_priority_tier",
        transitionReason: "highest_priority_tier",
        pricingSource: "manual",
        valuationBasis: "effective_price",
        effectiveFrom: NOV_START_UTC,
        version: legacy1kEntry.version,
        uuid: null,
        currency: "USD",
        unitTokens: 1000,
        rates: legacy1kEntry.rates,
        tariff: null,
        catalogProvider: null,
        catalogModel: null,
        catalogSnapshot: null,
        matchedRule: legacy1kEntry,
        competingRules: [],
      },
    ],
  }

  const ruleHistory: PricingRuleGroupHistory[] = [
    {
      requestedProvider: "openai",
      requestedModel: "gpt-4.1",
      at: historyAt,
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
        version: catalogGpt41.version,
        uuid: null,
        currency: "USD",
        unitTokens: 1_000_000,
        rates: catalogGpt41.rates,
        tariff: null,
        catalogProvider: "openai",
        catalogModel: "gpt-4.1",
        catalogSnapshot: "snap-2026-10",
        matchedRule: catalogGpt41,
        competingRules: [],
        listPriceEquivalent: null,
      },
      savedVersions: [
        {
          ...catalogGpt41,
          status: "fallback",
          isSelected: true,
          isCompeting: false,
          overriddenBy: null,
          overrideReason: null,
        },
        {
          ...refClaude,
          id: "space_rule:rule-ref-gpt41",
          uuid: "rule-ref-gpt41",
          version: "rule-ref-gpt41",
          catalogProvider: "openai",
          catalogModel: "gpt-4.1",
          status: "shadowed",
          isSelected: false,
          isCompeting: false,
          overriddenBy: {
            id: catalogGpt41.id,
            uuid: null,
            version: catalogGpt41.version,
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
          version: catalogGpt41.version,
          uuid: null,
          currency: "USD",
          unitTokens: 1_000_000,
          rates: catalogGpt41.rates,
          tariff: null,
          catalogProvider: "openai",
          catalogModel: "gpt-4.1",
          catalogSnapshot: "snap-2026-10",
          matchedRule: catalogGpt41,
          competingRules: [],
        },
      ],
    },
    {
      requestedProvider: "anthropic",
      requestedModel: "claude-special",
      at: historyAt,
      valuationContext: "current_configuration",
      hasInvalidPriceConfiguration: false,
      resolution: {
        status: "matched",
        reason: null,
        explanationCode: "reference_overrides_unsupported_catalog",
        why: {
          code: "reference_overrides_unsupported_catalog",
          summary: "Reference estimate overrides unsupported catalog.",
          winningPriority: 100,
          winningEffectiveFrom: NOV_START_UTC,
          bypassedUnsupportedCatalog: null,
          shadowedCount: 1,
          competingCount: 0,
        },
        billingMode: null,
        pricingSource: "reference",
        valuationBasis: "effective_price",
        effectiveFrom: NOV_START_UTC,
        version: refClaude.version,
        uuid: refClaude.uuid,
        currency: "USD",
        unitTokens: 1_000_000,
        rates: refClaude.rates,
        tariff: null,
        catalogProvider: "anthropic",
        catalogModel: "claude-3-7",
        catalogSnapshot: "snap-2026-10",
        matchedRule: refClaude,
        competingRules: [],
        listPriceEquivalent: null,
      },
      savedVersions: [
        {
          ...refClaude,
          status: "current",
          isSelected: true,
          isCompeting: false,
          overriddenBy: null,
          overrideReason: null,
        },
      ],
      intervals: [
        {
          start: NOV_START_UTC,
          end: null,
          containsSelectedAt: true,
          status: "matched",
          reason: null,
          explanationCode: "reference_overrides_unsupported_catalog",
          transitionReason: "reference_overrides_unsupported_catalog",
          pricingSource: "reference",
          valuationBasis: "effective_price",
          effectiveFrom: NOV_START_UTC,
          version: refClaude.version,
          uuid: refClaude.uuid,
          currency: "USD",
          unitTokens: 1_000_000,
          rates: refClaude.rates,
          tariff: null,
          catalogProvider: "anthropic",
          catalogModel: "claude-3-7",
          catalogSnapshot: "snap-2026-10",
          matchedRule: refClaude,
          competingRules: [],
        },
      ],
    },
    legacyGroupHistory,
    {
      requestedProvider: "supplier-broken",
      requestedModel: "bad-legacy",
      at: historyAt,
      valuationContext: "current_configuration",
      hasInvalidPriceConfiguration: true,
      resolution: {
        status: "unknown",
        reason: "invalid_price_configuration",
        explanationCode: "invalid_price_configuration",
        why: {
          code: "invalid_price_configuration",
          summary: "Saved legacy tariff configuration is incomplete.",
          winningPriority: null,
          winningEffectiveFrom: null,
          bypassedUnsupportedCatalog: null,
          shadowedCount: 0,
          competingCount: 0,
        },
        billingMode: null,
        pricingSource: null,
        valuationBasis: null,
        effectiveFrom: null,
        version: null,
        uuid: null,
        currency: null,
        unitTokens: null,
        rates: null,
        tariff: null,
        catalogProvider: null,
        catalogModel: null,
        catalogSnapshot: null,
        matchedRule: null,
        competingRules: [],
        listPriceEquivalent: null,
      },
      savedVersions: [
        {
          ...brokenLegacyEntry,
          status: "shadowed",
          isSelected: false,
          isCompeting: false,
          overriddenBy: null,
          overrideReason: null,
        },
      ],
      intervals: [
        {
          start: NOV_START_UTC,
          end: null,
          containsSelectedAt: true,
          status: "unknown",
          reason: "invalid_price_configuration",
          explanationCode: "invalid_price_configuration",
          transitionReason: "invalid_price_configuration",
          pricingSource: null,
          valuationBasis: null,
          effectiveFrom: null,
          version: null,
          uuid: null,
          currency: null,
          unitTokens: null,
          rates: null,
          tariff: null,
          catalogProvider: null,
          catalogModel: null,
          catalogSnapshot: null,
          matchedRule: null,
          competingRules: [],
        },
      ],
    },
  ]

  const explainRequests: URL[] = []
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url())
    const path = url.pathname
    const ok = (data: unknown) =>
      route.fulfill({ json: { code: 0, message: "success", data } })
    if (path === "/api/v1/version") return ok(localVersionObservation)
    if (path === "/api/v1/auth/me" || path === "/api/v1/user/me")
      return ok({
        user_uuid: "reviewer",
        name: "Reviewer",
        email: "review@example.invalid",
      })
    if (path === "/api/v1/spaces")
      return ok({
        items: [
          {
            space_id: "space-a",
            name: "Pricing review",
            type: 2,
            scope: 1,
            description: null,
            creator_name: "Reviewer",
            owner_uuid: "reviewer",
            is_owner: true,
            can_manage_admins: true,
            can_transfer_ownership: true,
            member_count: 1,
            agent_count: 1,
            status: 1,
            gmt_create: "2026-10-26T00:00:00Z",
            role: 1,
            permissions: ["model_pricing.read", "model_pricing.manage"],
            collaboration_enabled: true,
          },
        ],
      })
    if (path === "/api/v2/spaces/space-a/agents")
      return ok({ agents: [], agent_types: [] })
    if (path === "/api/v1/spaces/space-a/model-pricing/exchange-rates")
      return ok({
        baseCurrency: "USD",
        supportedCurrencies: ["USD", "CNY", "JPY"],
        rates: { USD: "1", CNY: "7.2", JPY: "150" },
        snapshotId: "fx-fixture",
        rateDate: "2026-10-23",
        fetchedAt: "2026-10-26T00:00:00Z",
        sourceName: "ECB",
        sourceUrl: "https://www.ecb.europa.eu/",
        status: "ready",
        lastError: null,
        scope: "global",
        canManage: true,
      })
    if (path === "/api/v1/spaces/space-a/model-pricing")
      return ok({
        catalog: {
          snapshotId: "snap-2026-10",
          fetchedAt: "2026-10-26T00:00:00Z",
          modelCount: 10,
          status: "ready",
          lastError: null,
          scope: "global",
          warnings: [],
        },
        rules: batchRules,
        canManage: true,
        historyAt,
        ruleHistory,
      })
    if (path === "/api/v1/spaces/space-a/model-pricing/explain") {
      explainRequests.push(url)
      const provider = url.searchParams.get("provider") ?? ""
      const model = url.searchParams.get("model") ?? ""
      const at = url.searchParams.get("at") ?? historyAt
      const found = ruleHistory.find(
        (h) => h.requestedProvider === provider && h.requestedModel === model
      )
      return ok({
        provider,
        model,
        requestedProvider: provider,
        requestedModel: model,
        requestedResponseModel: null,
        at: historyAt,
        requestedAt: at,
        billingMode: null,
        valuationContext: "current_configuration",
        hasInvalidPriceConfiguration:
          found?.hasInvalidPriceConfiguration ?? false,
        resolution: found!.resolution,
        savedVersions: found!.savedVersions,
        intervals: found!.intervals,
        warnings: [],
      } satisfies ModelPricingExplain)
    }
    return ok({})
  })

  await page.goto("/model-pricing?spaceId=space-a&tab=rules")
  await expect(page.locator("#pricing-panel-rules")).toBeVisible()

  // Zero /model-pricing/explain requests on initial grouped list load (single-batch ruleHistory)
  expect(explainRequests).toHaveLength(0)

  const groups = page.locator("[data-pricing-rule-group]")
  await expect(groups).toHaveCount(4)

  // 1) Supported catalog (2.0) outranks saved reference (2.5)
  const catalogLabel = uiText("en-US", "modelPricing.explain.sources.catalog")
  const legacyLabel = uiText("en-US", "modelPricing.explain.sources.legacy")
  const manualLabel = uiText("en-US", "modelPricing.explain.sources.manual")
  const per1KLabel = uiText(
    "en-US",
    "modelPricing.rates.displayTitlePer1K"
  ).replace("{{currency}}", "USD")
  const per1MLabel = uiText("en-US", "modelPricing.rates.displayTitle").replace(
    "{{currency}}",
    "USD"
  )

  const gptGroup = page.locator(
    '[data-pricing-rule-group][data-provider="openai"][data-model="gpt-4.1"]'
  )
  const gptWinner = gptGroup.locator('[data-pricing-external-winner="catalog"]')
  await expect(gptWinner).toContainText(catalogLabel)
  await expect(gptWinner).toContainText(per1MLabel)
  await expect(gptWinner).toContainText("Input: 2.0")
  await expect(
    gptGroup.locator('tr[data-rule-version-status="shadowed"]')
  ).toContainText(catalogLabel)

  // 2) Unsupported catalog bypassed by saved reference (2.5)
  const claudeGroup = groups.filter({ hasText: "anthropic / claude-special" })
  await expect(
    claudeGroup.locator("[data-pricing-external-winner]")
  ).toHaveCount(0)
  await expect(
    claudeGroup.locator('tr[data-rule-version-status="current"]')
  ).toContainText("Input: 2.5")

  // 3) Legacy price (1.231 per 1,000 tokens) outranks Space alias (1.231 per 1M tokens)
  const legacyGroup = groups.filter({ hasText: "supplier-legacy / legacy-1k" })
  const legacyWinner = legacyGroup.locator(
    '[data-pricing-external-winner="legacy"]'
  )
  await expect(legacyWinner).toContainText(legacyLabel)
  await expect(legacyWinner).toContainText(per1KLabel)
  await expect(legacyWinner).toContainText("Input: 1.231")
  const aliasRow = legacyGroup.locator(
    'tr[data-rule-version-status="shadowed"]'
  )
  await expect(aliasRow).toContainText(per1MLabel)
  await expect(aliasRow).toContainText("Input: 1.231")
  await expect(aliasRow).toContainText(legacyLabel)

  // 4) Incomplete legacy entry surfaces invalid_price_configuration warning without crashing
  const brokenGroup = groups.filter({
    hasText: "supplier-broken / bad-legacy",
  })
  await expect(
    brokenGroup.locator("[data-pricing-group-invalid]")
  ).toContainText(
    uiText("en-US", "modelPricing.reasons.invalid_price_configuration")
  )

  // Open History & explain on legacy-1k: consistent "Legacy configuration" & exact unitTokens across all sections
  await legacyGroup.locator("[data-pricing-group-explain]").click()
  const legacyPanel = legacyGroup.getByTestId("pricing-explain-panel")
  await expect(
    legacyPanel.locator("[data-pricing-explain-resolution]")
  ).toContainText(legacyLabel)
  await expect(
    legacyPanel.locator("[data-pricing-explain-resolution]")
  ).toContainText(per1KLabel)
  await expect(
    legacyPanel.locator("[data-pricing-explain-resolution]")
  ).not.toContainText(manualLabel)
  await expect(
    legacyPanel.locator("[data-pricing-explain-intervals]")
  ).toContainText(legacyLabel)
  await expect(
    legacyPanel.locator("[data-pricing-explain-intervals]")
  ).toContainText(per1KLabel)
  await expect(
    legacyPanel.locator("[data-pricing-explain-intervals]")
  ).not.toContainText(manualLabel)
  await expect(
    legacyPanel.locator(
      '[data-pricing-saved-version][data-version-status="current"]'
    )
  ).toContainText(per1KLabel)
  await expect(
    legacyPanel.locator(
      '[data-pricing-saved-version][data-version-status="shadowed"]'
    )
  ).toContainText(per1MLabel)

  await page.screenshot({
    path: testInfo.outputPath("rules-batch-history-precedence.png"),
    fullPage: true,
    animations: "disabled",
  })

  // Open History & explain on supplier-broken / bad-legacy: invalid entry renders cleanly with zero page errors
  await brokenGroup.locator("[data-pricing-group-explain]").click()
  const brokenPanel = brokenGroup.getByTestId("pricing-explain-panel")
  await expect(
    brokenPanel.locator(
      '[data-pricing-resolution-reason="invalid_price_configuration"]'
    )
  ).toBeVisible()
  expect(pageErrors).toEqual([])
})

test("mid-minute price change preserves exact seconds on initial mount and Now button", async ({
  page,
}) => {
  await page.clock.setFixedTime(new Date("2026-11-30T16:00:45Z"))
  await prepare(page, "en-US")
  await page.addInitScript(() =>
    localStorage.setItem("modelPricing.displayCurrency", "USD")
  )
  const midSwitchUtc = "2026-11-30T16:00:30+00:00"
  const explainRequests: URL[] = []

  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url())
    const path = url.pathname
    const ok = (data: unknown) =>
      route.fulfill({ json: { code: 0, message: "success", data } })
    if (path === "/api/v1/version") return ok(localVersionObservation)
    if (path === "/api/v1/auth/me" || path === "/api/v1/user/me")
      return ok({
        user_uuid: "reviewer",
        name: "Reviewer",
        email: "review@example.invalid",
      })
    if (path === "/api/v1/spaces")
      return ok({
        items: [
          {
            space_id: "space-a",
            name: "Pricing review",
            type: 2,
            scope: 1,
            description: null,
            creator_name: "Reviewer",
            owner_uuid: "reviewer",
            is_owner: true,
            can_manage_admins: true,
            can_transfer_ownership: true,
            member_count: 1,
            agent_count: 1,
            status: 1,
            gmt_create: "2026-10-26T00:00:00Z",
            role: 1,
            permissions: ["model_pricing.read", "model_pricing.manage"],
            collaboration_enabled: true,
          },
        ],
      })
    if (path === "/api/v2/spaces/space-a/agents")
      return ok({ agents: [], agent_types: [] })
    if (path === "/api/v1/spaces/space-a/model-pricing/exchange-rates")
      return ok({
        baseCurrency: "USD",
        supportedCurrencies: ["USD", "CNY", "JPY"],
        rates: { USD: "1", CNY: "7.2", JPY: "150" },
        snapshotId: "fx-fixture",
        rateDate: "2026-10-23",
        fetchedAt: "2026-10-26T00:00:00Z",
        sourceName: "ECB",
        sourceUrl: "https://www.ecb.europa.eu/",
        status: "ready",
        lastError: null,
        scope: "global",
        canManage: true,
      })
    if (path === "/api/v1/spaces/space-a/model-pricing")
      return ok({
        catalog: {
          snapshotId: "snap-2026-10",
          fetchedAt: "2026-10-26T00:00:00Z",
          modelCount: 10,
          status: "ready",
          lastError: null,
          scope: "global",
          warnings: [],
        },
        rules: [
          {
            uuid: "rule-sec-after",
            version: "rule-sec-after",
            provider: "supplier-sec",
            model: "mid-min-v1",
            kind: "manual",
            effectiveFrom: midSwitchUtc,
            rates: { input: "3.9", output: "0" },
            active: true,
            createdAt: "2026-10-20T00:00:00+00:00",
          },
          {
            uuid: "rule-sec-before",
            version: "rule-sec-before",
            provider: "supplier-sec",
            model: "mid-min-v1",
            kind: "manual",
            effectiveFrom: DEC_START_UTC,
            rates: { input: "1.9", output: "0" },
            active: true,
            createdAt: "2026-10-19T00:00:00+00:00",
          },
        ],
        canManage: true,
      })
    if (path === "/api/v1/spaces/space-a/model-pricing/explain") {
      explainRequests.push(url)
      const at = url.searchParams.get("at") ?? ""
      const ms = Date.parse(at)
      const after = ms >= Date.parse(midSwitchUtc)
      const inputRate = after ? "3.9" : "1.9"
      const effectiveFrom = after ? midSwitchUtc : DEC_START_UTC
      const version = after ? "rule-sec-after" : "rule-sec-before"
      const matchedRule = {
        id: `space_rule:${version}`,
        uuid: version,
        version,
        origin: "space_rule" as const,
        kind: "manual" as const,
        pricingSource: "manual",
        valuationBasis: "effective_price" as const,
        priority: 400,
        currency: "USD",
        unitTokens: 1_000_000,
        rates: { input: inputRate, output: "0" },
        tariff: null,
        estimateListPrice: false,
        effectiveFrom,
        createdAt: "2026-10-20T00:00:00+00:00",
        catalogProvider: null,
        catalogModel: null,
        catalogSnapshot: null,
        unsupportedReason: null,
        invalid: false,
        invalidReason: null,
      }
      return ok({
        provider: "supplier-sec",
        model: "mid-min-v1",
        requestedProvider: "supplier-sec",
        requestedModel: "mid-min-v1",
        requestedResponseModel: null,
        at: new Date(ms).toISOString().replace(".000Z", "+00:00"),
        requestedAt: at,
        billingMode: null,
        valuationContext: "current_configuration",
        hasInvalidPriceConfiguration: false,
        resolution: {
          status: "matched",
          reason: null,
          explanationCode: "latest_effective_version",
          why: {
            code: "latest_effective_version",
            summary: "Latest effective manual version.",
            winningPriority: 400,
            winningEffectiveFrom: effectiveFrom,
            bypassedUnsupportedCatalog: null,
            shadowedCount: 0,
            competingCount: 0,
          },
          billingMode: null,
          pricingSource: "manual",
          valuationBasis: "effective_price",
          effectiveFrom,
          version,
          uuid: version,
          currency: "USD",
          unitTokens: 1_000_000,
          rates: matchedRule.rates,
          tariff: null,
          catalogProvider: null,
          catalogModel: null,
          catalogSnapshot: null,
          matchedRule,
          competingRules: [],
          listPriceEquivalent: null,
        },
        savedVersions: [
          {
            ...matchedRule,
            status: "current",
            isSelected: true,
            isCompeting: false,
            overriddenBy: null,
            overrideReason: null,
          },
        ],
        intervals: [],
        warnings: [],
      } satisfies ModelPricingExplain)
    }
    return ok({})
  })

  await page.goto("/model-pricing?spaceId=space-a&tab=rules")
  await page.locator("[data-pricing-group-explain]").first().click()
  const panel = page.getByTestId("pricing-explain-panel")
  const resolution = panel.locator("[data-pricing-explain-resolution]")

  // Initial mount at 00:00:45+08:00 preserves :45 seconds and resolves to 3.9
  await expect(resolution).toContainText("Input: 3.9")
  expect(explainRequests.at(-1)?.searchParams.get("at")).toBe(
    "2026-12-01T00:00:45+08:00"
  )

  // Manually edit to 00:00:15 -> resolves to 1.9
  await panel.locator("#pricing-explain-at").fill("2026-12-01T00:00:15")
  await panel
    .getByRole("button", {
      name: uiText("en-US", "modelPricing.explain.submit"),
    })
    .click()
  await expect(resolution).toContainText("Input: 1.9")
  expect(explainRequests.at(-1)?.searchParams.get("at")).toBe(
    "2026-12-01T00:00:15+08:00"
  )

  // Advance clock to 00:00:50+08:00; clicking Now captures exact :50 seconds (never truncated to :00) -> 3.9
  await page.clock.setFixedTime(new Date("2026-11-30T16:00:50Z"))
  await panel
    .getByRole("button", { name: uiText("en-US", "modelPricing.explain.now") })
    .click()
  await expect(panel.locator("#pricing-explain-at")).toHaveValue(
    "2026-12-01T00:00:50"
  )
  await panel
    .getByRole("button", {
      name: uiText("en-US", "modelPricing.explain.submit"),
    })
    .click()
  await expect(resolution).toContainText("Input: 3.9")
  expect(explainRequests.at(-1)?.searchParams.get("at")).toBe(
    "2026-12-01T00:00:50+08:00"
  )
})

test.describe("America/New_York DST fall-back repeated hour", () => {
  test.use({ timezoneId: "America/New_York" })

  const DST_SWITCH_UTC = "2026-11-01T06:00:00+00:00"

  function explainDstAt(atParam: string): ModelPricingExplain {
    const ms = Date.parse(atParam)
    const isEst = ms >= Date.parse(DST_SWITCH_UTC)
    const rate = isEst ? "4" : "2"
    const version = isEst ? "dst-est" : "dst-edt"
    const effectiveFrom = isEst ? DST_SWITCH_UTC : "2026-11-01T04:00:00+00:00"
    const matchedRule = {
      id: `space_rule:${version}`,
      uuid: version,
      version,
      origin: "space_rule" as const,
      kind: "manual" as const,
      pricingSource: "manual",
      valuationBasis: "effective_price" as const,
      priority: 400,
      currency: "USD",
      unitTokens: 1_000_000,
      rates: { input: rate, output: "0" },
      tariff: null,
      estimateListPrice: false,
      effectiveFrom,
      createdAt: "2026-10-20T00:00:00+00:00",
      catalogProvider: null,
      catalogModel: null,
      catalogSnapshot: null,
      unsupportedReason: null,
      invalid: false,
      invalidReason: null,
    }
    return {
      provider: "supplier-dst",
      model: "dst-v1",
      requestedProvider: "supplier-dst",
      requestedModel: "dst-v1",
      requestedResponseModel: null,
      at: new Date(ms).toISOString().replace(".000Z", "+00:00"),
      requestedAt: atParam,
      billingMode: null,
      valuationContext: "current_configuration",
      hasInvalidPriceConfiguration: false,
      resolution: {
        status: "matched",
        reason: null,
        explanationCode: "latest_effective_version",
        why: {
          code: "latest_effective_version",
          summary: "Latest effective manual version.",
          winningPriority: 400,
          winningEffectiveFrom: effectiveFrom,
          bypassedUnsupportedCatalog: null,
          shadowedCount: 0,
          competingCount: 0,
        },
        billingMode: null,
        pricingSource: "manual",
        valuationBasis: "effective_price",
        effectiveFrom,
        version,
        uuid: version,
        currency: "USD",
        unitTokens: 1_000_000,
        rates: matchedRule.rates,
        tariff: null,
        catalogProvider: null,
        catalogModel: null,
        catalogSnapshot: null,
        matchedRule,
        competingRules: [],
        listPriceEquivalent: null,
      },
      savedVersions: [
        {
          ...matchedRule,
          status: "current",
          isSelected: true,
          isCompeting: false,
          overriddenBy: null,
          overrideReason: null,
        },
      ],
      intervals: [],
      warnings: [],
    }
  }

  test("History & explain distinguishes both occurrences of 2026-11-01 01:30:10 via initial mount and Now button", async ({
    page,
  }) => {
    await page.clock.setFixedTime(new Date("2026-11-01T05:30:10Z"))
    await prepare(page, "en-US")
    await page.addInitScript(() =>
      localStorage.setItem("modelPricing.displayCurrency", "USD")
    )
    const explainRequests: URL[] = []

    await page.route("**/api/**", async (route) => {
      const url = new URL(route.request().url())
      const path = url.pathname
      const ok = (data: unknown) =>
        route.fulfill({ json: { code: 0, message: "success", data } })
      if (path === "/api/v1/version") return ok(localVersionObservation)
      if (path === "/api/v1/auth/me" || path === "/api/v1/user/me")
        return ok({
          user_uuid: "reviewer",
          name: "Reviewer",
          email: "review@example.invalid",
        })
      if (path === "/api/v1/spaces")
        return ok({
          items: [
            {
              space_id: "space-a",
              name: "Pricing review",
              type: 2,
              scope: 1,
              description: null,
              creator_name: "Reviewer",
              owner_uuid: "reviewer",
              is_owner: true,
              can_manage_admins: true,
              can_transfer_ownership: true,
              member_count: 1,
              agent_count: 1,
              status: 1,
              gmt_create: "2026-10-26T00:00:00Z",
              role: 1,
              permissions: ["model_pricing.read", "model_pricing.manage"],
              collaboration_enabled: true,
            },
          ],
        })
      if (path === "/api/v2/spaces/space-a/agents")
        return ok({ agents: [], agent_types: [] })
      if (path === "/api/v1/spaces/space-a/model-pricing/exchange-rates")
        return ok({
          baseCurrency: "USD",
          supportedCurrencies: ["USD", "CNY", "JPY"],
          rates: { USD: "1", CNY: "7.2", JPY: "150" },
          snapshotId: "fx-fixture",
          rateDate: "2026-10-23",
          fetchedAt: "2026-10-26T00:00:00Z",
          sourceName: "ECB",
          sourceUrl: "https://www.ecb.europa.eu/",
          status: "ready",
          lastError: null,
          scope: "global",
          canManage: true,
        })
      if (path === "/api/v1/spaces/space-a/model-pricing")
        return ok({
          catalog: {
            snapshotId: "snap-2026-10",
            fetchedAt: "2026-10-26T00:00:00Z",
            modelCount: 10,
            status: "ready",
            lastError: null,
            scope: "global",
            warnings: [],
          },
          rules: [
            {
              uuid: "dst-est",
              version: "dst-est",
              provider: "supplier-dst",
              model: "dst-v1",
              kind: "manual",
              effectiveFrom: DST_SWITCH_UTC,
              rates: { input: "4", output: "0" },
              active: true,
              createdAt: "2026-10-20T00:00:00+00:00",
            },
            {
              uuid: "dst-edt",
              version: "dst-edt",
              provider: "supplier-dst",
              model: "dst-v1",
              kind: "manual",
              effectiveFrom: "2026-11-01T04:00:00+00:00",
              rates: { input: "2", output: "0" },
              active: true,
              createdAt: "2026-10-19T00:00:00+00:00",
            },
          ],
          canManage: true,
        })
      if (path === "/api/v1/spaces/space-a/model-pricing/explain") {
        explainRequests.push(url)
        return ok(explainDstAt(url.searchParams.get("at") ?? ""))
      }
      return ok({})
    })

    await page.goto("/model-pricing?spaceId=space-a&tab=rules")
    await page.locator("[data-pricing-group-explain]").first().click()
    const panel = page.getByTestId("pricing-explain-panel")
    const resolution = panel.locator("[data-pricing-explain-resolution]")

    // Occurrence 1 (EDT, UTC-4): 2026-11-01T01:30:10-04:00 -> Input: 2
    await expect(panel.locator("[data-pricing-explain-offset]")).toHaveText(
      "UTC-4"
    )
    await expect(panel.locator("#pricing-explain-at")).toHaveValue(
      "2026-11-01T01:30:10"
    )
    await expect(resolution).toContainText("Input: 2")
    expect(explainRequests.at(-1)?.searchParams.get("at")).toBe(
      "2026-11-01T01:30:10-04:00"
    )

    // Occurrence 2 (EST, UTC-5): same wall-clock 01:30:10, clicking Now flips offset to UTC-5 -> Input: 4
    await page.clock.setFixedTime(new Date("2026-11-01T06:30:10Z"))
    await panel
      .getByRole("button", {
        name: uiText("en-US", "modelPricing.explain.now"),
      })
      .click()
    await expect(panel.locator("[data-pricing-explain-offset]")).toHaveText(
      "UTC-5"
    )
    await expect(panel.locator("#pricing-explain-at")).toHaveValue(
      "2026-11-01T01:30:10"
    )
    await panel
      .getByRole("button", {
        name: uiText("en-US", "modelPricing.explain.submit"),
      })
      .click()
    await expect(resolution).toContainText("Input: 4")
    expect(explainRequests.at(-1)?.searchParams.get("at")).toBe(
      "2026-11-01T01:30:10-05:00"
    )
  })

  test("Trace call at second DST repeated hour preserves UTC-5 on open and unchanged submit", async ({
    page,
  }) => {
    await prepare(page, "en-US")
    await page.addInitScript(() =>
      localStorage.setItem("modelPricing.displayCurrency", "USD")
    )
    const dstTrace: NativeTraceDetailResponse = {
      traceId: "dst-trace",
      spans: [
        {
          trace_id: "dst-trace",
          span_id: "root",
          name: "DST workflow",
          start_time_unix_nano: "2026-11-01T06:29:00Z",
          end_time_unix_nano: "2026-11-01T06:31:00Z",
          attributes: { "langfuse.observation.type": "AGENT" },
          status: { code: "OK", message: "" },
        },
        {
          trace_id: "dst-trace",
          span_id: "span-est",
          parent_span_id: "root",
          name: "chat dst-v1",
          start_time_unix_nano: "2026-11-01T06:30:10Z",
          end_time_unix_nano: "2026-11-01T06:30:11Z",
          attributes: {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": "supplier-dst",
            "gen_ai.request.model": "dst-v1",
            "gen_ai.usage.input_tokens": 1000,
          },
          usage: {
            total: 1000,
            cost: {
              total: "0.004",
              source: "estimated",
              currency: "USD",
              pricingSource: "manual",
              valuationBasis: "effective_price",
              pricingVersion: "dst-est",
              pricingEffectiveFrom: DST_SWITCH_UTC,
            },
          },
          costCoverage: {
            billableCalls: 1,
            knownCostCalls: 1,
            reportedCalls: 0,
            manualCalls: 1,
            aliasCalls: 0,
            catalogCalls: 0,
            referenceCalls: 0,
            unknownCalls: 0,
            knownSubtotal: "0.004",
            referenceSubtotal: null,
            currency: "USD",
            unknownReasons: {},
            additive: true,
          },
          status: { code: "OK", message: "" },
        },
      ],
      semantics: {
        rootObservationId: "root",
        rootSelectionReason: "trace_root:explicit",
        missingParentIds: [],
        input: "DST check",
        output: "Done",
        outputState: "available",
      },
    }

    const explainRequests: URL[] = []
    await mcpPage(page, {
      traceDetail: true,
      spacePermissions: ["telemetry.trace.read", "model_pricing.read"],
      navigate: false,
    })
    await page.route(
      "**/api/v1/spaces/space-a/model-pricing/**",
      async (route) => {
        const url = new URL(route.request().url())
        if (url.pathname.endsWith("/exchange-rates")) {
          return route.fulfill({
            json: {
              code: 0,
              data: {
                baseCurrency: "USD",
                supportedCurrencies: ["USD", "CNY", "JPY"],
                rates: { USD: "1", CNY: "7.2", JPY: "150" },
                snapshotId: "fx-fixture",
                rateDate: "2026-10-23",
                fetchedAt: "2026-10-26T00:00:00Z",
                sourceName: "ECB",
                sourceUrl: "https://www.ecb.europa.eu/",
                status: "ready",
                lastError: null,
                scope: "global",
                canManage: false,
              },
            },
          })
        }
        if (url.pathname.endsWith("/explain")) {
          explainRequests.push(url)
          return route.fulfill({
            json: {
              code: 0,
              message: "success",
              data: explainDstAt(url.searchParams.get("at") ?? ""),
            },
          })
        }
        return route.fulfill({ json: { code: 0, data: {} } })
      }
    )
    await page.route(
      /\/api\/v1\/spaces\/space-a\/signoz\/traces\/list(?:\?.*)?$/,
      (route) =>
        route.fulfill({
          json: {
            code: 0,
            data: {
              data: [],
              meta: { page: 1, limit: 20, totalItems: 0, totalPages: 0 },
            },
          },
        })
    )
    await page.route(
      /\/api\/v1\/spaces\/space-a\/signoz\/trace\/dst-trace\/detail(?:\?.*)?$/,
      (route) => route.fulfill({ json: { code: 0, data: dstTrace } })
    )
    await page.route(
      /\/api\/v1\/spaces\/space-a\/signoz\/trace\/dst-trace\/span\/[^/]+\/detail(?:\?.*)?$/,
      (route) => {
        const path = new URL(route.request().url()).pathname
        const spanId = path.split("/span/")[1]?.split("/")[0]
        const found = dstTrace.spans.find((s) => s.span_id === spanId)
        return route.fulfill({ json: { code: 0, data: found } })
      }
    )

    await page.goto(
      "/trace?spaceId=space-a&agent=Codex&traceId=dst-trace&from=2026-11-01T05%3A00%3A00Z&to=2026-11-01T08%3A00%3A00Z"
    )
    await page
      .locator('[data-testid="native-chain-span"][data-span-id="span-est"]')
      .click()
    const explainBox = page
      .getByTestId("native-span-detail")
      .getByTestId("span-pricing-explanation")
    await expect(explainBox).toContainText("UTC-5")

    await explainBox.getByTestId("span-explain-pricing-button").click()
    const dialog = page.getByRole("dialog", {
      name: uiText("en-US", "modelPricing.traceExplain.dialogTitle"),
    })
    await expect(dialog.locator("[data-pricing-explain-offset]")).toHaveText(
      "UTC-5"
    )
    await expect(dialog.locator("#pricing-explain-at")).toHaveValue(
      "2026-11-01T01:30:10"
    )
    await expect(dialog).toContainText("Input: 4")
    expect(explainRequests.at(-1)?.searchParams.get("at")).toBe(
      "2026-11-01T06:30:10Z"
    )

    // Re-submit with billingMode changed (without editing timestamp) still keeps UTC-5 & 06:30:10Z
    const before = explainRequests.length
    await dialog
      .locator("#pricing-explain-billing-mode")
      .selectOption("pay_as_you_go")
    await dialog
      .getByRole("button", {
        name: uiText("en-US", "modelPricing.explain.submit"),
      })
      .click()
    await expect.poll(() => explainRequests.length).toBeGreaterThan(before)
    await expect(dialog.locator("[data-pricing-explain-offset]")).toHaveText(
      "UTC-5"
    )
    expect(explainRequests.at(-1)?.searchParams.get("at")).toBe(
      "2026-11-01T06:30:10Z"
    )
  })
})
