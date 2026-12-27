import { plotData } from "../src/components/traces/assistant/plot.ts"
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import { vizInputSchema } from "@antv/ava/browser"
import { createInstance } from "i18next"
import { JSDOM } from "jsdom"
import React, { createElement, type ComponentProps } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import * as costAnalysis from "../src/components/traces/assistant/costAnalysis.ts"
import { answerCost } from "../src/components/traces/assistant/costQuestions.ts"
import type { AggregateReply } from "../src/components/traces/assistant/aggregateTypes.ts"
import { nativeUiHarness, uiElements } from "./nativeUiHarness.ts"

const { WindowChart } = nativeUiHarness({
  "@antv/ava/browser": { vizInputSchema },
}).load<typeof import("../src/components/traces/assistant/WindowChart.tsx")>(
  "components/traces/assistant/WindowChart.tsx"
)
const { CostComparisonChart } = nativeUiHarness({
  "@antv/ava/browser": { vizInputSchema },
}).load<
  typeof import("../src/components/traces/assistant/CostComparisonChart.tsx")
>("components/traces/assistant/CostComparisonChart.tsx")

function render(props: ComponentProps<typeof WindowChart>) {
  return JSDOM.fragment(renderToStaticMarkup(createElement(WindowChart, props)))
}

function renderComparison(props: ComponentProps<typeof CostComparisonChart>) {
  return JSDOM.fragment(
    renderToStaticMarkup(createElement(CostComparisonChart, props))
  )
}

test("grouped AVA bars keep a shared scale and a stable series order across missing values", () => {
  const chart = render({
    title: "P95",
    rows: [
      { label: "A", group: "Previous", value: null },
      { label: "A", group: "Current", value: 0 },
      { label: "B", group: "Current", value: 16 },
      { label: "B", group: "Previous", value: 8 },
    ],
    formatValue: (value) => `${value} ms`,
  })
  assert.equal(chart.querySelector("figcaption")?.textContent, "P95")
  assert.deepEqual(
    Array.from(chart.querySelectorAll("dl"), (d) => d.textContent),
    ["Previouscommon.noData", "Current0 ms", "Previous8 ms", "Current16 ms"]
  )
  assert.deepEqual(
    Array.from(chart.querySelectorAll("rect"), (bar) =>
      bar.getAttribute("width")
    ),
    ["0%", "50%", "100%"]
  )
})

test("untrusted model labels stay plain text and all-zero data stays measurable", () => {
  const label = '<script src="https://invalid.example"></script>'
  const chart = render({
    title: "Calls",
    rows: [
      { label, value: 0 },
      { label: "__proto__", value: 0 },
    ],
  })
  assert.equal(chart.querySelector("dt")?.textContent, label)
  assert.equal(chart.querySelector("script, iframe, img"), null)
  assert.equal(chart.querySelectorAll('rect[width="0%"]').length, 2)
  const missing = render({
    title: "Calls",
    rows: [
      { label, value: null },
      { label: "B", value: NaN },
    ],
  })
  assert.equal(missing.querySelector("figure"), null)
})

test("a waterfall reconciles signed contributions against the independent end count", () => {
  const steps = plotData("waterfall", [100, -30, 20, 10, 100])
  assert.deepEqual(
    steps.map(({ base, end }) => [base, end]),
    [
      [0, 100],
      [100, 70],
      [70, 90],
      [90, 100],
      [0, 100],
    ]
  )
  assert.deepEqual(plotData("waterfall", [100, -10, 99]), [])
  assert.deepEqual(plotData("column", [1, NaN]), [])
})

test("CostComparisonChart renders paired non-negative bars on a shared scale with signed deltas and safe labels", () => {
  const xss = '<script src="https://invalid.example"></script>'
  const chart = renderComparison({
    title: "Model spend · Absolute movement",
    baselineLabel: "Previous",
    currentLabel: "Current",
    unit: "USD",
    rows: [
      {
        label: "Model C",
        baselineValue: 100,
        currentValue: 40,
        baselineDisplay: "USD 100.00",
        currentDisplay: "USD 40.00",
        deltaSign: "−",
        deltaDisplay: "−USD 60.00",
        growthDisplay: "−60.00%",
      },
      {
        label: xss,
        baselineValue: 0,
        currentValue: 50,
        baselineDisplay: "USD 0.00",
        currentDisplay: "USD 50.00",
        deltaSign: "+",
        deltaDisplay: "+USD 50.00",
        growthDisplay: null,
        zeroBaseline: true,
      },
    ],
    note: "Excluded from growth rate (zero previous baseline): Model D.",
  })
  assert.equal(
    chart.querySelector("figcaption")?.textContent,
    "Model spend · Absolute movement"
  )
  assert.equal(chart.querySelector("script, iframe, img"), null)
  assert.deepEqual(
    Array.from(
      chart.querySelectorAll('[data-testid="cost-comparison-delta"]'),
      (el) => el.textContent
    ),
    ["−USD 60.00", "+USD 50.00"]
  )
  assert.equal(
    chart.querySelector('[data-testid="cost-comparison-growth"]')?.textContent,
    "(−60.00%)"
  )
  assert.ok(
    chart.querySelector('[data-testid="cost-comparison-zero-baseline"]')
  )
  assert.deepEqual(
    Array.from(chart.querySelectorAll("rect"), (bar) =>
      bar.getAttribute("width")
    ),
    ["100%", "40%", "0%", "50%"]
  )
  assert.equal(
    chart.querySelector('[data-testid="cost-comparison-note"]')?.textContent,
    "Excluded from growth rate (zero previous baseline): Model D."
  )
  assert.ok(chart.textContent?.includes(xss))

  const invalid = renderComparison({
    title: "Invalid",
    baselineLabel: "Previous",
    currentLabel: "Current",
    unit: "USD",
    rows: [
      {
        label: "Neg",
        baselineValue: -1,
        currentValue: 10,
        baselineDisplay: "−USD 1.00",
        currentDisplay: "USD 10.00",
        deltaSign: "+",
        deltaDisplay: "+USD 11.00",
        growthDisplay: null,
      },
    ],
  })
  assert.equal(invalid.querySelector("figure"), null)
})

test("CostComparisonChart gives every bar an identical full-width track independent of amount label length", () => {
  const chart = renderComparison({
    title: "Model spend · Growth rate",
    baselineLabel: "Previous",
    currentLabel: "Current",
    unit: "USD",
    rows: [
      {
        label: "micro-model",
        baselineValue: 0.00001,
        currentValue: 0.0000100123,
        baselineDisplay: "USD 0.00001",
        currentDisplay: "USD 0.0000100123",
        deltaSign: "+",
        deltaDisplay: "+USD 0.0000000123",
        growthDisplay: "+0.12%",
      },
    ],
  })
  const tracks = Array.from(chart.querySelectorAll("svg"))
  assert.equal(tracks.length, 2)
  for (const track of tracks) {
    assert.ok(track.getAttribute("class")?.includes("w-full"))
    assert.equal(
      track.closest('[class*="grid-cols"]'),
      null,
      "SVG bar tracks must not share a variable-width grid row with amount labels"
    )
    assert.equal(track.previousElementSibling?.tagName.toLowerCase(), "dl")
  }
  assert.deepEqual(
    Array.from(chart.querySelectorAll("dl"), (dl) => dl.textContent),
    ["PreviousUSD 0.00001", "CurrentUSD 0.0000100123"]
  )
  const [previousWidth, currentWidth] = Array.from(
    chart.querySelectorAll("rect"),
    (bar) => Number.parseFloat(bar.getAttribute("width") ?? "NaN")
  )
  assert.ok(
    currentWidth > previousWidth,
    `expected current bar (${currentWidth}%) > previous bar (${previousWidth}%)`
  )
  assert.equal(currentWidth, 100)

  const mixed = renderComparison({
    title: "Model spend · Growth rate",
    baselineLabel: "Previous",
    currentLabel: "Current",
    unit: "USD",
    rows: [
      {
        label: "small-model",
        baselineValue: 2,
        currentValue: 1001.23,
        baselineDisplay: "USD 2.00",
        currentDisplay: "USD 1,001.23",
        deltaSign: "+",
        deltaDisplay: "+USD 999.23",
        growthDisplay: "+49961.50%",
      },
      {
        label: "large-model",
        baselineValue: 1000,
        currentValue: 1001.23,
        baselineDisplay: "USD 1,000.00",
        currentDisplay: "USD 1,001.23",
        deltaSign: "+",
        deltaDisplay: "+USD 1.23",
        growthDisplay: "+0.12%",
      },
    ],
  })
  const mixedWidths = Array.from(mixed.querySelectorAll("rect"), (bar) =>
    Number.parseFloat(bar.getAttribute("width") ?? "NaN")
  )
  assert.equal(mixed.querySelectorAll("svg").length, 4)
  assert.ok(mixedWidths[0] < mixedWidths[2])
  assert.ok(mixedWidths[2] < mixedWidths[3])
  assert.equal(mixedWidths[1], mixedWidths[3])
  assert.equal(mixedWidths[1], 100)
})

test("CostComparisonChart handles equal values, all-zero rows, invalid mixed rows, and XSS payloads safely", () => {
  const equal = renderComparison({
    title: "Model spend · Flat",
    baselineLabel: "Previous",
    currentLabel: "Current",
    unit: "USD",
    rows: [
      {
        label: "steady",
        baselineValue: 42.5,
        currentValue: 42.5,
        baselineDisplay: "USD 42.50",
        currentDisplay: "USD 42.50",
        deltaSign: "",
        deltaDisplay: "USD 0.00",
        growthDisplay: "0.00%",
      },
    ],
  })
  assert.deepEqual(
    Array.from(equal.querySelectorAll("rect"), (bar) =>
      bar.getAttribute("width")
    ),
    ["100%", "100%"]
  )

  const allZero = renderComparison({
    title: "Model spend · Zero",
    baselineLabel: "Previous",
    currentLabel: "Current",
    unit: "USD",
    rows: [
      {
        label: "zero",
        baselineValue: 0,
        currentValue: 0,
        baselineDisplay: "USD 0.00",
        currentDisplay: "USD 0.00",
        deltaSign: "",
        deltaDisplay: "USD 0.00",
        growthDisplay: null,
        zeroBaseline: true,
      },
    ],
  })
  assert.deepEqual(
    Array.from(allZero.querySelectorAll("rect"), (bar) =>
      bar.getAttribute("width")
    ),
    ["0%", "0%"]
  )
  assert.ok(
    allZero.querySelector('[data-testid="cost-comparison-zero-baseline"]')
  )
  assert.equal(
    allZero.querySelector('[data-testid="cost-comparison-growth"]'),
    null
  )

  const mixedInvalid = renderComparison({
    title: "Mixed invalid",
    baselineLabel: "Previous",
    currentLabel: "Current",
    unit: "USD",
    rows: [
      {
        label: "ok",
        baselineValue: 10,
        currentValue: 20,
        baselineDisplay: "USD 10.00",
        currentDisplay: "USD 20.00",
        deltaSign: "+",
        deltaDisplay: "+USD 10.00",
        growthDisplay: "+100.00%",
      },
      {
        label: "bad",
        baselineValue: 10,
        currentValue: -5,
        baselineDisplay: "USD 10.00",
        currentDisplay: "−USD 5.00",
        deltaSign: "−",
        deltaDisplay: "−USD 15.00",
        growthDisplay: null,
      },
    ],
  })
  assert.equal(mixedInvalid.querySelector("figure"), null)

  const empty = renderComparison({
    title: "Empty",
    baselineLabel: "Previous",
    currentLabel: "Current",
    unit: "USD",
    rows: [],
  })
  assert.equal(empty.querySelector("figure"), null)

  const payload = "<img src=x onerror=alert(1)><script>alert(2)</script>"
  const safe = renderComparison({
    title: payload,
    baselineLabel: payload,
    currentLabel: "Current",
    unit: "USD",
    rows: [
      {
        label: payload,
        baselineValue: 1,
        currentValue: 2,
        baselineDisplay: payload,
        currentDisplay: "USD 2.00",
        deltaSign: "+",
        deltaDisplay: "+USD 1.00",
        growthDisplay: "+100.00%",
      },
    ],
    note: payload,
  })
  assert.equal(safe.querySelector("script, iframe, img"), null)
  assert.equal(safe.querySelector("figcaption")?.textContent, payload)
  assert.equal(safe.querySelector("li bdi")?.textContent, `1. ${payload}`)
})

async function englishTranslator() {
  const instance = createInstance()
  await instance.init({
    lng: "en-US",
    resources: {
      "en-US": {
        translation: JSON.parse(
          readFileSync(
            new URL("../src/i18n/locales/en-US.json", import.meta.url),
            "utf8"
          )
        ),
      },
    },
  })
  return (key: string, options?: Record<string, unknown>) =>
    String(instance.t(key, options))
}

function makeCostAnalysis(
  previousModels: { label: string; amount: string; calls: number }[],
  currentModels: { label: string; amount: string; calls: number }[]
): costAnalysis.CostAnalysis {
  const buildPeriod = (
    models: { label: string; amount: string; calls: number }[],
    from: number,
    to: number
  ) => {
    const totalCalls = models.reduce((sum, m) => sum + m.calls, 0)
    const totalAmount = models
      .reduce((sum, m) => sum + Number(m.amount), 0)
      .toString()
    const makeCoverage = (calls: number, subtotal: string) => ({
      billableCalls: calls,
      knownCostCalls: calls,
      unknownCalls: 0,
      reportedCalls: calls,
      manualCalls: 0,
      aliasCalls: 0,
      catalogCalls: 0,
      referenceCalls: 0,
      subscriptionCalls: 0,
      listPriceEquivalentCalls: 0,
      knownSubtotal: subtotal,
      referenceSubtotal: null,
      listPriceEquivalentSubtotal: null,
      currency: "USD",
      unknownReasons: {},
      additive: true,
    })
    return {
      coverage: makeCoverage(totalCalls, totalAmount),
      total: totalCalls > 0 ? totalAmount : null,
      from,
      to,
      count: models.length,
      percent: totalCalls > 0 ? 100 : null,
      unpriced: false,
      models: models.map((m) => ({
        label: m.label,
        calls: m.calls,
        known: m.calls,
        missing: 0,
        price: {
          coverage: makeCoverage(m.calls, m.amount),
          total: m.amount,
        },
      })),
    }
  }
  const from = 1792105200000
  const boundary = 1792108800000
  const to = 1792112400000
  const prev = buildPeriod(previousModels, from, boundary)
  const curr = buildPeriod(currentModels, boundary, to)
  return {
    kind: "window",
    currentTraceCount: curr.count,
    totalRows: prev.count + curr.count,
    periods: [prev, curr],
    range: { from, to },
    delta: costAnalysis.costDelta(prev, curr),
    ranked: curr.models.slice(0, 5),
    unpriced: false,
  }
}

function renderCostInsights(
  data: costAnalysis.CostAnalysis,
  turns: { id: number; question: string; reply: AggregateReply }[],
  t: (key: string, options?: Record<string, unknown>) => string
) {
  let stateValue = {
    mode: "current" as costAnalysis.CostRankMode,
    turnId: -1,
  }
  const setManual = (next: {
    mode: costAnalysis.CostRankMode
    turnId: number
  }) => {
    stateValue = next
  }
  const reactBoundary = {
    ...React,
    useState: () => [stateValue, setManual],
    useMemo: (cb: () => unknown) => cb(),
    useCallback: (cb: unknown) => cb,
    useEffect: () => {},
    useLayoutEffect: () => {},
    useRef: () => ({ current: null }),
    useId: () => "cost-insights-test",
  }
  const i18nBoundary = {
    useTranslation: () => ({ t, i18n: { language: "en-US" } }),
  }
  const chartHarness = nativeUiHarness({
    "@antv/ava/browser": { vizInputSchema },
    "react-i18next": i18nBoundary,
  })
  const { CostComparisonChart: RealComparisonChart } = chartHarness.load<
    typeof import("../src/components/traces/assistant/CostComparisonChart.tsx")
  >("components/traces/assistant/CostComparisonChart.tsx")
  const { WindowChart: RealWindowChart } = chartHarness.load<
    typeof import("../src/components/traces/assistant/WindowChart.tsx")
  >("components/traces/assistant/WindowChart.tsx")

  const { default: CostInsights } = nativeUiHarness({
    react: { ...reactBoundary, default: reactBoundary },
    "react-i18next": i18nBoundary,
    "@/features/model-pricing/CostSummary": { CostSummary: () => null },
    "./CostGuidance": { CostGuidance: () => null },
    "./AggregateChat": {
      AggregateChat: ({
        children,
      }: {
        children: (select: (topic: string) => void) => unknown
      }) => children(() => {}),
    },
    "./useAggregateSession": {
      useAggregateSession: () => ({
        session: { data, turns },
        failure: null,
        retry: () => {},
      }),
    },
    "./costQuestions": { answerCost },
    "./AssistantPlot": { AssistantPlot: () => null },
    "./CostComparisonChart": { CostComparisonChart: RealComparisonChart },
    "./WindowChart": { WindowChart: RealWindowChart },
    "./AggregateStatus": { AggregateStatus: () => null },
    "./costAnalysis": costAnalysis,
  }).load<typeof import("../src/components/traces/assistant/CostInsights.tsx")>(
    "components/traces/assistant/CostInsights.tsx"
  )

  const props = {
    source: {
      kind: "window",
      range: { from: "1792108800000", to: "1792112400000" },
      metrics: {
        agent_product: "Codex",
        load: async () => {
          throw new Error("unexpected network load")
        },
      },
    },
    spaceId: "space-a",
    draft: "",
    setDraft: () => {},
    onReset: () => {},
    startQuestion: () => undefined,
    session: { data, turns },
    setSession: () => {},
  } as unknown as ComponentProps<typeof CostInsights>

  const renderOnce = () => {
    const markup = renderToStaticMarkup(createElement(CostInsights, props))
    return JSDOM.fragment(markup)
  }

  const selectManualMode = (mode: costAnalysis.CostRankMode) => {
    const chatNode = CostInsights(props) as {
      props: { children: (select: (topic: string) => void) => unknown }
    }
    const resultsElement = chatNode.props.children(() => {}) as {
      type: (p: Record<string, unknown>) => unknown
      props: Record<string, unknown>
    }
    const renderedResults = resultsElement.type(resultsElement.props)
    const selectNode = uiElements(renderedResults, "select").find(
      (node) => node.props["data-testid"] === "cost-rank-mode"
    )
    assert.ok(selectNode, "expected cost-rank-mode select element")
    const onChange = selectNode.props.onChange as (event: {
      target: { value: string }
    }) => void
    onChange({ target: { value: mode } })
    return renderOnce()
  }

  return {
    render: renderOnce,
    selectManualMode,
  }
}

test("CostInsights syncs overview rankDirection and title with chat answers across >5 models and resets on manual dropdown selection", async () => {
  const t = await englishTranslator()
  // 6 comparable models + 1 zero-baseline model: under default signed growth,
  // model-c (−60%) ranks #6 and is outside the top 5!
  const data = makeCostAnalysis(
    [
      { label: "model-a", amount: "2", calls: 2 },
      { label: "model-f", amount: "10", calls: 2 },
      { label: "model-b", amount: "80", calls: 8 },
      { label: "model-s", amount: "60", calls: 6 },
      { label: "model-e", amount: "10", calls: 1 },
      { label: "model-c", amount: "100", calls: 10 },
    ],
    [
      { label: "model-a", amount: "6", calls: 6 },
      { label: "model-f", amount: "18", calls: 4 },
      { label: "model-b", amount: "100", calls: 10 },
      { label: "model-s", amount: "60", calls: 6 },
      { label: "model-e", amount: "10", calls: 1 },
      { label: "model-c", amount: "40", calls: 4 },
      { label: "model-d", amount: "50", calls: 5 },
    ]
  )

  const decQuestion = "Which model had the largest percentage decrease in cost?"
  const decReply = answerCost(data, decQuestion, undefined, t, "en-US")
  assert.equal(decReply.rankMode, "growth")
  assert.equal(decReply.rankDirection, "decrease")
  assert.equal(decReply.comparison?.rows[0]?.label, "model-c")

  const decHarness = renderCostInsights(
    data,
    [{ id: 1, question: decQuestion, reply: decReply }],
    t
  )
  const decOverview = decHarness.render()
  assert.equal(
    (
      decOverview.querySelector(
        '[data-testid="cost-rank-mode"] option[selected]'
      ) as HTMLOptionElement | null
    )?.value,
    "growth"
  )
  assert.equal(
    decOverview.querySelector(
      '[data-testid="cost-comparison-chart"] figcaption'
    )?.textContent,
    decReply.comparison?.title
  )
  const decOverviewModels = Array.from(
    decOverview.querySelectorAll('[data-testid="cost-comparison-row"] bdi'),
    (el) => el.textContent
  ).filter((text) => /^\d+\./.test(text ?? ""))
  assert.deepEqual(
    decOverviewModels,
    decReply.comparison?.rows.map((r, i) => `${i + 1}. ${r.label}`)
  )
  assert.equal(
    decOverview.querySelector('[data-testid="cost-comparison-growth"]')
      ?.textContent,
    "(−60.00%)"
  )
  assert.ok(
    decOverview
      .querySelector('[data-testid="cost-comparison-note"]')
      ?.textContent?.includes("model-d")
  )

  // Manual dropdown override resets direction to default signed growth rate.
  const manualMovement = decHarness.selectManualMode("movement")
  assert.equal(
    manualMovement.querySelector(
      '[data-testid="cost-comparison-chart"] figcaption'
    )?.textContent,
    t("traceAssistant.costQA.comparisonTitle.movement")
  )
  const manualGrowth = decHarness.selectManualMode("growth")
  assert.equal(
    manualGrowth.querySelector(
      '[data-testid="cost-comparison-chart"] figcaption'
    )?.textContent,
    t("traceAssistant.costQA.comparisonTitle.growth")
  )
  const manualModels = Array.from(
    manualGrowth.querySelectorAll(
      '[data-testid="cost-comparison-row"] > div:first-child bdi'
    ),
    (el) => el.textContent
  )
  assert.equal(manualModels[0], "1. model-a")
  assert.ok(!manualModels.some((m) => m?.includes("model-c")))

  // Absolute percentage change direction also aligns title and ordering.
  const absQuestion = "Which model had the largest percentage change in cost?"
  const absReply = answerCost(data, absQuestion, undefined, t, "en-US")
  assert.equal(absReply.rankMode, "growth")
  assert.equal(absReply.rankDirection, "absolute")
  const absOverview = renderCostInsights(
    data,
    [{ id: 2, question: absQuestion, reply: absReply }],
    t
  ).render()
  assert.equal(
    absOverview.querySelector(
      '[data-testid="cost-comparison-chart"] figcaption'
    )?.textContent,
    absReply.comparison?.title
  )
  assert.deepEqual(
    Array.from(
      absOverview.querySelectorAll(
        '[data-testid="cost-comparison-row"] > div:first-child bdi'
      ),
      (el) => el.textContent
    ),
    absReply.comparison?.rows.map((r, i) => `${i + 1}. ${r.label}`)
  )
})

test("CostInsights overview distinguishes empty directional growth results from all-zero baselines", async () => {
  const t = await englishTranslator()
  // All 5 comparable models flat or up, only model-d has zero baseline.
  const noDecreaseData = makeCostAnalysis(
    [
      { label: "model-a", amount: "2", calls: 2 },
      { label: "model-b", amount: "80", calls: 8 },
      { label: "model-c", amount: "20", calls: 2 },
      { label: "model-s", amount: "60", calls: 6 },
      { label: "model-e", amount: "10", calls: 1 },
    ],
    [
      { label: "model-a", amount: "6", calls: 6 },
      { label: "model-b", amount: "100", calls: 10 },
      { label: "model-c", amount: "40", calls: 4 },
      { label: "model-s", amount: "60", calls: 6 },
      { label: "model-e", amount: "10", calls: 1 },
      { label: "model-d", amount: "50", calls: 5 },
    ]
  )
  const decQuestion = "Which model had the largest percentage decrease in cost?"
  const decReply = answerCost(
    noDecreaseData,
    decQuestion,
    undefined,
    t,
    "en-US"
  )
  const decOverview = renderCostInsights(
    noDecreaseData,
    [{ id: 1, question: decQuestion, reply: decReply }],
    t
  ).render()
  const decEmpty = decOverview.querySelector('[data-testid="cost-rank-empty"]')
  assert.ok(decEmpty)
  assert.ok(
    decEmpty.textContent?.includes(
      t("traceAssistant.cost.noChangeMatch.growthDecrease")
    )
  )
  assert.ok(
    !decEmpty.textContent?.includes(
      t("traceAssistant.cost.noChangeMatch.growth")
    )
  )
  assert.ok(decEmpty.textContent?.includes("model-d"))

  // Inverse direction: all comparable models decreased, plus zero-baseline model-d.
  const noIncreaseData = makeCostAnalysis(
    [
      { label: "model-a", amount: "20", calls: 2 },
      { label: "model-c", amount: "100", calls: 10 },
    ],
    [
      { label: "model-a", amount: "10", calls: 1 },
      { label: "model-c", amount: "40", calls: 4 },
      { label: "model-d", amount: "50", calls: 5 },
    ]
  )
  const incQuestion = "Which model had the highest spend growth percentage?"
  const incReply = answerCost(
    noIncreaseData,
    incQuestion,
    undefined,
    t,
    "en-US"
  )
  const incOverview = renderCostInsights(
    noIncreaseData,
    [{ id: 1, question: incQuestion, reply: incReply }],
    t
  ).render()
  const incEmpty = incOverview.querySelector('[data-testid="cost-rank-empty"]')
  assert.ok(incEmpty)
  assert.ok(
    incEmpty.textContent?.includes(
      t("traceAssistant.cost.noChangeMatch.growthIncrease")
    )
  )
  assert.ok(
    !incEmpty.textContent?.includes(
      t("traceAssistant.cost.noChangeMatch.growth")
    )
  )
  assert.ok(incEmpty.textContent?.includes("model-d"))

  // Genuinely all-zero baselines (eligibleCount === 0): uses all-zero wording.
  const allZeroBaselineData = makeCostAnalysis(
    [],
    [{ label: "model-d", amount: "50", calls: 5 }]
  )
  const zeroReply = answerCost(
    allZeroBaselineData,
    decQuestion,
    undefined,
    t,
    "en-US"
  )
  const zeroOverview = renderCostInsights(
    allZeroBaselineData,
    [{ id: 1, question: decQuestion, reply: zeroReply }],
    t
  ).render()
  const zeroEmpty = zeroOverview.querySelector(
    '[data-testid="cost-rank-empty"]'
  )
  assert.ok(zeroEmpty)
  assert.ok(
    zeroEmpty.textContent?.includes(
      t("traceAssistant.cost.noChangeMatch.growth")
    )
  )
  assert.ok(zeroEmpty.textContent?.includes("model-d"))
})
