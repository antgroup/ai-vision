import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import { createInstance } from "i18next"
import { convertUsdAmount } from "../src/features/model-pricing/currency.ts"
import type { NativeTraceMetricsResponse } from "../src/components/traces-otel/api.ts"
import {
  analyzeCosts,
  type CostAnalysis,
} from "../src/components/traces/assistant/costAnalysis.ts"
import { answerCost } from "../src/components/traces/assistant/costQuestions.ts"
import type { AggregateReply } from "../src/components/traces/assistant/aggregateTypes.ts"

const range = { from: "1792108800000", to: "1792112400000" }
function usage(amount: string, calls: number, unknown = 0) {
  const costCoverage = {
    billableCalls: calls,
    knownCostCalls: calls - unknown,
    reportedCalls: calls - unknown,
    unknownCalls: unknown,
    unknownReasons: unknown ? { "missing_prices:private-rule": unknown } : {},
    manualCalls: 0,
    aliasCalls: 0,
    catalogCalls: 0,
    referenceCalls: 0,
    additive: true,
    currency: "USD",
    knownSubtotal: amount,
    referenceSubtotal: null,
  }
  return { costCoverage, cost: { total: unknown ? null : amount } }
}

function windowCosts(missing = false) {
  return analyzeCosts(
    {
      kind: "window",
      range,
      metrics: {
        agent_product: "Codex",
        async load(params) {
          const now = params.from === Number(range.from)
          const unknown = now && missing ? 2 : 0
          const data = {
            traceCount: 3,
            errorCount: 0,
            latencyMs: { count: 0, p95: null },
            meta: {
              ...params,
              filters: [],
              complete: true,
              timeBoundary: "fromInclusiveToExclusive",
            },
            coverage: { billableCalls: 7, knownUsageCalls: 7, knownTokens: 70 },
            usage: usage(
              now ? (unknown ? "50" : "52.88") : "51.44",
              7,
              unknown
            ),
            groups: [
              ...["14", "11", "10", "8", "7"].map((amount, i) => ({
                dimension: "model",
                value: "base-" + i,
                callCount: 1,
                usage: usage(amount, 1),
              })),
              {
                dimension: "model",
                value: "review-pro",
                callCount: 2,
                usage: usage(
                  now ? (unknown ? "0" : "2.88") : "1.44",
                  2,
                  unknown
                ),
              },
            ],
          } as NativeTraceMetricsResponse
          return { data }
        },
      },
    },
    new AbortController().signal,
    () => {}
  )
}

async function conversation(result: CostAnalysis, locale = "zh-CN") {
  const i18n = createInstance()
  const translation = JSON.parse(
    readFileSync(
      new URL("../src/i18n/locales/" + locale + ".json", import.meta.url),
      "utf8"
    )
  )
  await i18n.init({
    lng: locale,
    resources: { [locale]: { translation } },
    interpolation: { escapeValue: false },
  })
  const ask = (question: string, previous?: AggregateReply) =>
    answerCost(result, question, previous, i18n.t.bind(i18n), locale)
  return {
    ask,
    t: i18n.t.bind(i18n),
    prompt: translation.traceAssistant.costQA,
  }
}

test("changes compare full totals and a follow-up can address a growth driver outside the displayed top five", async () => {
  const result = await windowCosts()
  const { ask } = await conversation(result)
  assert.equal(result.totalRows, 6)
  assert.ok(!result.ranked.some((m) => m.label === "review-pro"))
  const total = ask("本期总费用是多少？")
  assert.equal(total.topic, "total")
  assert.match(total.text, /52\.88/)
  assert.deepEqual(
    total.chart?.rows.map((r) => r.value),
    [51.44, 52.88]
  )
  const delta = ask("比上个时段增加了多少？", total)
  assert.match(delta.text, /\+USD 1\.44/)
  const driver = ask("哪个模型贡献了最多增量？", delta)
  assert.equal(driver.model, "review-pro")
  assert.deepEqual(
    driver.chart?.rows.map((r) => r.value),
    [1.44, 2.88]
  )
  const prior = ask("它上个时段花了多少？", driver)
  assert.equal(prior.period, "previous")
  assert.match(prior.text, /review-pro.*USD 1\.44/)
  const saved = ask("如果本期减少它 20% 的用量，预计能节省多少？", prior)
  assert.match(saved.text, /review-pro.*USD 2\.88.*USD 0\.576/)
  assert.deepEqual(
    saved.chart?.rows.map((r) => r.value),
    [2.88, 2.304]
  )
})

test("suggestions resolve in all three languages and the model context survives a period change", async () => {
  const result = await windowCosts(),
    partial = await windowCosts(true)
  for (const locale of ["en-US", "ja-JP", "zh-CN"]) {
    const { ask, prompt } = await conversation(result, locale)
    for (const topic of ["total", "change", "drivers", "rank", "coverage"]) {
      const q = prompt["ask" + topic[0].toUpperCase() + topic.slice(1)]
      const reply = ask(q)
      assert.equal(reply.topic, topic, q)
      assert.ok(reply.supported, q)
      assert.ok(reply.chart, q)
    }
    const driver = ask(prompt.askDrivers)
    const prior = ask(prompt.askPrevious, driver)
    assert.equal(prior.model, "review-pro", prompt.askPrevious)
    assert.equal(prior.period, "previous")
    assert.match(ask(prompt.askSavings, prior).text, /0\.288/)
    assert.equal(ask(prompt.askOverallSavings).topic, "savings")
    const gaps = (await conversation(partial, locale)).ask(prompt.askGaps)
    assert.equal(gaps.model, "review-pro", prompt.askGaps)
    assert.doesNotMatch(gaps.text, /private-rule/)
    assert.ok(gaps.supported)
  }
})

test("unpriced calls cannot become zero, a spend ranking, a savings claim or a comparable total", async () => {
  const { ask } = await conversation(await windowCosts(true))
  for (const q of [
    "总费用比上期变化了多少？",
    "哪个模型花费最多？",
    "用量减少 20% 能省多少？",
    "review-pro 费用？",
  ]) {
    const reply = ask(q)
    assert.equal(reply.supported, false, q)
    assert.doesNotMatch(reply.text, /USD 0\.00/)
    assert.ok(reply.chart?.rows.every((r) => r.display.includes("%")) ?? true)
  }
  const gaps = ask("哪些模型还没计价？")
  const overall = ask("本期总费用是多少？", gaps)
  const comparison = ask("比上个时段多花了多少？", overall)
  assert.equal(comparison.model, undefined)
  assert.match(comparison.text, /5\/7.*50\.00/)
  assert.match(ask("上个时段呢？", overall).text, /51\.44/)
  assert.match(ask("review-pro 上个时段的费用？").text, /1\.44/)
  assert.match(ask("base-0 花费多少？").text, /14\.00/)
  assert.equal(ask("最贵模型用量减少 20% 能省多少？").supported, false)
})

test("ambiguous inputs, dates outside the queried windows and invalid scenarios fail closed", async () => {
  const { ask } = await conversation(await windowCosts())
  for (const q of [
    "review-pro 和 base-1 花了多少？",
    "review-pro-plus 总费用？",
    "昨天费用是多少？",
    "当前页费用是多少？",
    "如果用量减少到 10% 能省多少？",
    "按小时看费用趋势",
    "用量减少 110% 能省多少？",
    "如果减少 10% 或 30% 能省多少？",
    "如果减少 -20% 呢？",
  ]) {
    const reply = ask(q)
    assert.equal(reply.supported, false, q)
    assert.equal(reply.chart, undefined)
  }
})

test("a scenario on the highest-cost model uses its measured spend and the selected display currency", async () => {
  const result = await windowCosts()
  const { ask, t } = await conversation(result, "en-US")
  const scenario = ask("最贵模型用量减少 20% 能省多少？")
  assert.equal(scenario.model, "base-0")
  assert.deepEqual(
    scenario.chart?.rows.map((r) => r.value),
    [14, 11.2]
  )
  const converted = answerCost(
    result,
    "How did total spend change?",
    undefined,
    t,
    "en-US",
    (amount) => convertUsdAmount(amount, "CNY", { CNY: "7" })
  )
  assert.match(converted.text, /CNY 10\.08/)
  assert.equal(converted.chart?.rows[0].display, "CNY 360.08")
})

test("trace and session answers cannot borrow a window or a model breakdown", async () => {
  const { costCoverage } = usage("0", 2)
  for (const kind of ["session", "trace"] as const) {
    const { ask } = await conversation(
      await analyzeCosts(
        { kind, evidence: { coverage: costCoverage, total: "0" } },
        new AbortController().signal,
        () => assert.fail()
      )
    )
    assert.match(ask("总费用是多少？").text, /USD 0\.00/)
    assert.equal(ask("上个时段呢？").supported, false)
    assert.equal(ask("哪个模型最贵？").supported, false)
  }
})
