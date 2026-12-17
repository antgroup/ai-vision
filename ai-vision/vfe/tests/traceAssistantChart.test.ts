import { buildAnalysisTable } from "../src/components/traces/assistant/visualization/analysisTable.ts"
import { resolveAnswerChart } from "../src/components/traces/assistant/visualization/chartRecommendation.ts"
import { buildFixedChartConfig } from "../src/components/traces/assistant/visualization/charts/fixedChartConfig.ts"
import assert from "node:assert/strict"
import test from "node:test"
import { vizInputSchema } from "@antv/ava/browser"
import { JSDOM } from "jsdom"
import { createElement, type ComponentProps } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { nativeUiHarness } from "./nativeUiHarness.ts"

const { ComparisonBarChart } = nativeUiHarness({
  "@antv/ava/browser": { vizInputSchema },
  "./ChartFrame": {
    ChartFrame: ({
      title,
      children,
      config,
    }: {
      title: string
      children: import("react").ReactNode
      config: unknown
    }) =>
      createElement(
        "figure",
        { "data-config": JSON.stringify(config) },
        createElement("figcaption", null, title),
        children
      ),
  },
}).load<
  typeof import("../src/components/traces/assistant/visualization/charts/ComparisonBarChart.tsx")
>("components/traces/assistant/visualization/charts/ComparisonBarChart.tsx")

function render(props: ComponentProps<typeof ComparisonBarChart>) {
  return JSDOM.fragment(
    renderToStaticMarkup(createElement(ComparisonBarChart, props))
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
  const { data, group } = JSON.parse(
    chart.querySelector("figure")!.dataset.config!
  )
  assert.equal(group, true)
  assert.deepEqual(data, [
    { category: "1", group: "Current", value: 0 },
    { category: "2", group: "Previous", value: 8 },
    { category: "2", group: "Current", value: 16 },
  ])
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
  assert.deepEqual(
    Array.from(chart.querySelectorAll("dd"), (node) => node.textContent),
    ["0", "0"]
  )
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
  const rows = (values: number[]) =>
    values.map((value, i) => ({
      tick: String(i),
      value,
      label: "private",
      display: String(value),
    }))
  const bridge = buildFixedChartConfig(
    "waterfall",
    rows([100, -30, 20, 10, 100])
  )
  assert.deepEqual(bridge?.data, [
    { category: "0", value: 100 },
    { category: "1", value: -30 },
    { category: "2", value: 20 },
    { category: "3", value: 10 },
    { category: "4", isTotal: true },
  ])
  assert.equal(buildFixedChartConfig("waterfall", rows([100, -10, 99])), null)
  assert.equal(buildFixedChartConfig("column", rows([1, NaN])), null)
})

type SampleRow = Parameters<typeof buildAnalysisTable>[1][number]
function row(ref: number, fields: Partial<SampleRow> = {}): SampleRow {
  return {
    ref,
    name: "private",
    parent_ref: null,
    status: "ok",
    tokens: null,
    duration_ms: null,
    start_ms: null,
    model: null,
    ...fields,
  }
}

test("daily token totals cover uncited rows, skip missing values and sort UTC buckets", () => {
  const sample = Array.from({ length: 16 }, (_, i) =>
    row(i + 1, { start_ms: i < 8 ? 86400000 : 0, tokens: i })
  )
  sample.push(row(20, { tokens: 50 }), row(21, { start_ms: 172800000 }))
  const plan = { dimension: "day", metric: "tokens" }
  assert.deepEqual(buildAnalysisTable(plan, sample, "traces"), {
    ...plan,
    covered: 16,
    data: [
      { key: "1970-01-01", value: 92 },
      { key: "1970-01-02", value: 28 },
    ],
  })
  assert.equal(buildAnalysisTable(plan, sample, "spans"), undefined)
  const records = buildAnalysisTable(
    { dimension: "record", metric: "tokens" },
    sample,
    "traces"
  )!
  assert.equal(records.covered, 17)
  assert.deepEqual(records.data.at(-1), { key: "r20", value: 50 })
})

test("only measured pairs and matching calls contribute, without exposing model labels", () => {
  const model = { model: "private", call_type: "model" as const }
  const sample = [
    row(1, { ...model, tokens: 0, duration_ms: 10 }),
    row(2, { ...model, tokens: 12, duration_ms: 20 }),
    row(5, { model: "other", duration_ms: 100, call_type: "model" }),
    row(6, { model: "other", tokens: 24, duration_ms: 400, call_type: "tool" }),
    row(7, { ...model, tokens: 10, duration_ms: 500, status: "error" }),
  ]
  const filters = { call_type: "model", status: "ok" }
  const pairs = { dimension: "record", metric: "tokensDuration" }
  assert.deepEqual(
    buildAnalysisTable({ ...pairs, ...filters }, sample, "spans"),
    {
      ...pairs,
      covered: 2,
      data: [
        { key: "r1", tokens: 0, durationMs: 10 },
        { key: "r2", tokens: 12, durationMs: 20 },
      ],
    }
  )
  const average = { dimension: "model", metric: "avgMs" }
  assert.deepEqual(
    buildAnalysisTable({ ...average, ...filters }, sample, "spans"),
    {
      ...average,
      covered: 3,
      data: [
        { key: "m1", value: 15 },
        { key: "m5", value: 100 },
      ],
    }
  )
  assert.equal(
    buildAnalysisTable({ ...pairs, ...filters }, sample, "traces"),
    undefined
  )
})

test("known statuses and measured durations determine coverage separately", () => {
  const sample = Array.from({ length: 20 }, (_, i) =>
    row(i + 1, { model: "a", duration_ms: 20 - i })
  )
  sample.push(
    row(21, { model: "b", status: "error", duration_ms: 0 }),
    row(22, { model: "b", status: "unknown" })
  )
  for (const [metric, values] of [
    ["errors", [0, 1]],
    ["p95Ms", [19, 0]],
    ["count", [20, 2]],
  ] as const) {
    const plan = { dimension: "model", metric }
    assert.deepEqual(buildAnalysisTable(plan, sample, "session"), {
      ...plan,
      covered: metric === "count" ? 22 : 21,
      data: [
        { key: "m1", value: values[0] },
        { key: "m21", value: values[1] },
      ],
    })
  }
})

test("invalid plans, model-supplied points and insufficient data never produce a table", () => {
  const sample = [row(3, { tokens: 1 }), row(7, { tokens: 2 })]
  const plan = { dimension: "record", metric: "tokens" }
  for (const invalid of [
    { ...plan, data: [{ key: "r3", value: 999 }] },
    { ...plan, covered: 2 },
    { ...plan, status: "other" },
    { ...plan, metric: "count" },
    { ...plan, dimension: "status" },
    { ...plan, metric: "durationMs" },
    { ...plan, dimension: "day", metric: "tokensDuration" },
  ])
    assert.equal(buildAnalysisTable(invalid, sample, "traces"), undefined)
})

test("only local answers can chart a ranking, even with identical questions and references", async () => {
  const rows = [0, 12].map((tokens, i) => ({
    id: String(i),
    name: "private",
    durationMs: 10,
    tokens,
    status: "ok" as const,
    parentId: null,
    model: null,
    startMs: null,
  }))
  const answer = {
    topic: "tokens" as const,
    question: "Token usage",
    refs: [2, 1],
    text: "private",
    supported: true,
  }
  const forbidden = () => assert.fail("Unexpected model call")
  const local = resolveAnswerChart(answer, rows, forbidden)
  assert.deepEqual((await local.chart)?.data, [
    { key: "r2", value: 12 },
    { key: "r1", value: 0 },
  ])
  const model = { ...answer, connection: "space-model" }
  assert.equal(resolveAnswerChart(model, rows, forbidden).chart, undefined)
  const analysis = buildAnalysisTable(
    { dimension: "record", metric: "tokens" },
    [row(1, { tokens: 0 }), row(2, { tokens: 12 })],
    "traces"
  )!
  assert.equal(
    resolveAnswerChart(
      { ...model, analysis, supported: false },
      rows,
      forbidden
    ).chart,
    undefined
  )

  const result = resolveAnswerChart(
    { ...model, analysis, refs: [] },
    rows,
    async (connection, query, table) => {
      assert.equal(connection, model.connection)
      assert.equal(query, answer.question)
      assert.deepEqual(table, analysis)
      return null
    }
  )
  assert.equal(await result.chart, null)
})
