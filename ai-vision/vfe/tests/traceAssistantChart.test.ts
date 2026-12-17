import { validateChartRecommendation } from "../src/components/traces/assistant/visualization/chartProjection.ts"
import { type AnalysisTable } from "../src/components/traces/assistant/visualization/types.ts"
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
      overlapping: true,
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

test("scatter accepts reordered pairs but rejects reassigned durations and repeated points", () => {
  const source = buildAnalysisTable(
    { dimension: "record", metric: "tokensDuration" },
    [
      row(3, { tokens: 0, duration_ms: 120 }),
      row(1, { tokens: 12, duration_ms: 65 }),
    ],
    "traces"
  )!
  const scatter = (data: { x: number; y: number }[]) =>
    validateChartRecommendation(
      vizInputSchema.parse({ chartType: "scatter", config: { data } }),
      source
    )
  const a = { x: 0, y: 120 },
    b = { x: 12, y: 65 }
  assert.deepEqual(scatter([b, a])?.config, { type: "scatter", data: [b, a] })
  assert.equal(
    scatter([
      { x: 12, y: 120 },
      { x: 0, y: 65 },
    ]),
    null
  )
  assert.equal(scatter([a, a]), null)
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

test("distributions preserve the raw bag including zero and repeated observations", () => {
  const values = [19, 4, 0, 4]
  const source: AnalysisTable = {
    dimension: "record",
    metric: "durationMs",
    covered: 4,
    data: values.map((value, i) => ({ key: "r" + (i + 1), value })),
  }
  assert.deepEqual(
    validateChartRecommendation(
      vizInputSchema.parse({
        chartType: "histogram",
        config: { data: values, binNumber: 3 },
      }),
      source
    )?.config,
    { type: "histogram", data: [0, 4, 4, 19], binNumber: 3 }
  )
  assert.deepEqual(
    source.data.map((p) => p.value),
    values
  )
  for (const chartType of ["histogram", "boxplot", "violin"]) {
    const validate = (points: number[], split = false) =>
      validateChartRecommendation(
        vizInputSchema.parse({
          chartType,
          config: {
            data:
              chartType === "histogram"
                ? points
                : points.map((value, i) => ({
                    value,
                    category: split ? String(i) : "all",
                  })),
          },
        }),
        source
      )
    assert.equal(validate([...values].reverse())?.config.type, chartType)
    assert.equal(validate([0, 4, 19]), null)
    assert.equal(validate([0, 4, 19, 19]), null)
    if (chartType !== "histogram") assert.equal(validate(values, true), null)
  }
})

test("AVA retains native rows and order but excludes untrusted presentation fields", () => {
  const data = [
    { key: "2026-12-10 09:00", value: 4 },
    { key: "2026-12-11 09:00", value: 8 },
  ]
  const source = buildAnalysisTable(
    { dimension: "hour", metric: "tokens" },
    [
      row(1, { start_ms: Date.parse("2026-12-10T09:01Z"), tokens: 1 }),
      row(2, { start_ms: Date.parse("2026-12-10T09:59Z"), tokens: 3 }),
      row(3, { start_ms: Date.parse("2026-12-11T09:30Z"), tokens: 8 }),
    ],
    "traces"
  )!
  assert.deepEqual(source.data, data)
  const categories = data.map(({ key, value }) => ({ category: key, value }))
  const times = data.map(({ key, value }) => ({ time: key, value }))
  const configs = {
    line: times,
    area: times,
    column: categories,
    bar: categories,
    heatmap: data.map((p) => ({
      row: p.key.slice(0, 10),
      column: "09:00",
      value: p.value,
    })),
    treemap: data.map((p) => ({ name: p.key, value: p.value })),
    pie: categories,
    "word-cloud": data.map((p) => ({ text: p.key, value: p.value })),
    table: data,
  }
  for (const [chartType, marks] of Object.entries(configs)) {
    const validate = (points: unknown[]) =>
      validateChartRecommendation(
        vizInputSchema.parse({
          chartType,
          config: {
            data: points,
            title: "invented",
            style: { backgroundColor: "red" },
          },
        }),
        source
      )
    assert.deepEqual(validate([...marks].reverse()), {
      ...source,
      config: { type: chartType, data: [...marks].reverse() },
    })
    assert.equal(validate(marks.slice(1)), null)
    assert.equal(validate([marks[0], marks[0]]), null)
    assert.equal(validate([{ ...marks[0], value: 8 }, marks[1]]), null)
    assert.equal(validate([{ ...marks[0], extra: 10 }, marks[1]]), null)
  }
  const pie = vizInputSchema.parse({
    chartType: "pie",
    config: { data: configs.pie },
  })
  assert.equal(
    validateChartRecommendation(pie, { ...source, metric: "avgMs" }),
    null
  )
  const zeros = data.map((p) => ({ ...p, value: 0 }))
  assert.equal(
    validateChartRecommendation(
      vizInputSchema.parse({
        chartType: "pie",
        config: { data: zeros.map((p) => ({ category: p.key, value: 0 })) },
      }),
      { ...source, data: zeros }
    ),
    null
  )
  const spans = buildAnalysisTable(
    { dimension: "record", metric: "tokens" },
    [row(1, { tokens: 2 }), row(2, { tokens: 8 })],
    "spans"
  )!
  const shares = vizInputSchema.parse({
    chartType: "pie",
    config: {
      data: spans.data.map(({ key, value }) => ({ category: key, value })),
    },
  })
  assert.equal(validateChartRecommendation(shares, spans), null)
})

test("dual axes keep both metrics attached to each record and reject fabricated relations", () => {
  const source: AnalysisTable = {
    dimension: "record",
    metric: "tokensDuration",
    covered: 2,
    data: [
      { key: "r1", tokens: 3, durationMs: 90 },
      { key: "r2", tokens: 1, durationMs: 40 },
    ],
  }
  const axes = (values: number[]) =>
    validateChartRecommendation(
      vizInputSchema.parse({
        chartType: "dual-axes",
        config: {
          categories: ["r2", "r1"],
          series: [
            { type: "line", data: values },
            { type: "column", data: [1, 3] },
          ],
        },
      }),
      source
    )
  assert.equal(axes([40, 90])?.config.type, "dual-axes")
  assert.equal(axes([90, 40]), null)
  assert.equal(
    validateChartRecommendation(
      vizInputSchema.parse({
        chartType: "sankey",
        config: { data: [{ source: "r1", target: "r2", value: 3 }] },
      }),
      source
    ),
    null
  )
})
