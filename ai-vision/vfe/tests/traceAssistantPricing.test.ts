import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import { createInstance } from "i18next"
import * as presentation from "../src/features/model-pricing/presentation.ts"
import * as timeFilter from "../src/lib/timeFilter.ts"
import { nativeUiHarness, uiElements, uiText } from "./nativeUiHarness.ts"

const spaceId = "review +/space"
const from = Date.parse("2026-10-16T00:00:00Z")
const range = { from, to: from + 3_600_000 }
const member = ["model_pricing.read"]
const manager = [...member, "model_pricing.manage"]
const timeRange = nativeUiHarness({ "@/lib/timeFilter": timeFilter }).load(
  "features/model-pricing/timeRange.ts"
)

async function setup(permissions: string[], locale = "en-US") {
  const i18n = createInstance()
  const translation = JSON.parse(
    readFileSync(
      new URL(`../src/i18n/locales/${locale}.json`, import.meta.url),
      "utf8"
    )
  )
  await i18n.init({ lng: locale, resources: { [locale]: { translation } } })
  const { CostGuidance } = nativeUiHarness({
    "react-i18next": { useTranslation: () => ({ t: i18n.t.bind(i18n) }) },
    "@/contexts/SpaceContext": {
      useSpace: () => ({ currentSpace: { id: spaceId, permissions } }),
    },
    "@/features/model-pricing/presentation": presentation,
    "@/features/model-pricing/timeRange": timeRange,
  }).load<typeof import("../src/components/traces/assistant/CostGuidance.tsx")>(
    "components/traces/assistant/CostGuidance.tsx"
  )
  return { CostGuidance, translation }
}

test("pricing links and actions are scoped to the current Space and explicit read permission", async () => {
  const viewer = await setup(["telemetry.trace.read"])
  assert.equal(viewer.CostGuidance({ spaceId, missingPricing: true }), null)
  const admin = await setup(manager)
  assert.equal(admin.CostGuidance({ spaceId: "other", range }), null)
})

test("a missing rate opens only the authorized time window and refreshes on demand", async () => {
  const { CostGuidance } = await setup(manager)
  let refreshes = 0
  const tree = CostGuidance({
    spaceId,
    range,
    unknownReasons: { "missing_prices:private-tariff": 2 },
    onRefresh: () => refreshes++,
  })
  assert.doesNotMatch(uiText(tree), /private-tariff/)
  const link = uiElements(tree, "a")[0].props
  assert.equal(link.target, "_blank")
  assert.match(String(link.rel), /noreferrer/)
  const url = new URL(String(link.href), "https://example.invalid")
  assert.equal(url.pathname, "/model-pricing")
  assert.deepEqual(Object.fromEntries(url.searchParams), {
    spaceId,
    from: new Date(from).toISOString(),
    to: new Date(range.to).toISOString(),
  })
  assert.equal(refreshes, 0)
  const refresh = uiElements(tree, "button")[0].props.onClick as () => void
  refresh()
  assert.equal(refreshes, 1)
})

test("pricing guidance uses real control names, respects read-only access and distinguishes telemetry gaps", async () => {
  for (const locale of ["en-US", "zh-CN", "ja-JP"]) {
    const { CostGuidance, translation } = await setup(manager, locale)
    const { assistantPricing: guide, modelPricing: pricing } = translation
    const props = { spaceId, range, unknownReasons: { price_not_effective: 3 } }
    const text = uiText(CostGuidance(props))
    assert.ok(text.includes(pricing.inventory.find))
    const reader = await setup(member, locale)
    const help = uiText(reader.CostGuidance(props))
    assert.ok(help.includes(guide.askAdmin))
    assert.ok(!help.includes(pricing.inventory.find))

    const incomplete = CostGuidance({
      spaceId,
      unknownReasons: { usage_missing: 1 },
    })
    assert.ok(uiText(incomplete).includes(guide.telemetry))
    assert.ok(!uiText(incomplete).includes(guide.rules))
    const invalid = uiText(
      CostGuidance({
        spaceId,
        unknownReasons: {
          "tariff_condition_missing:private-rule": 1,
          invalid_metered_usage: 1,
          invalid_reported_cost: 1,
        },
      })
    )
    assert.ok(
      invalid.includes(pricing.cost.popup.reasons.tariff_condition_missing)
    )
    assert.ok(
      invalid.includes(pricing.cost.popup.reasons.invalid_metered_usage)
    )
    assert.ok(
      invalid.includes(pricing.cost.popup.reasons.invalid_reported_cost)
    )
    assert.ok(!invalid.includes(guide.rules))
    assert.doesNotMatch(invalid, /private-rule/)
    const complete = CostGuidance({ spaceId, range })
    assert.equal(uiElements(complete, "p").length, 0)
    assert.equal(uiElements(complete, "a").length, 1)
  }
})

test("oversized or invalid windows point at rules without substituting a shorter interval", async () => {
  const { CostGuidance, translation } = await setup(manager)
  for (const to of [from + 32 * 86_400_000, from, Infinity]) {
    const tree = CostGuidance({
      spaceId,
      range: { from, to },
      missingPricing: true,
    })
    const link = uiElements(tree, "a")[0].props
    assert.ok(uiText(tree).includes(translation.modelPricing.rule.create))
    const url = new URL(String(link.href), "https://example.invalid")
    assert.deepEqual(Object.fromEntries(url.searchParams), {
      spaceId,
      tab: "rules",
    })
  }
})
