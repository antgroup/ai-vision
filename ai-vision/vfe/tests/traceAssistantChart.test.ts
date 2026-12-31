import {
  analyze,
  modelRows,
} from "../src/components/traces/assistant/analysis.ts"
import { nativeSpans } from "../src/components/traces/assistant/evidence.ts"
import {
  buildAnalysisTable,
  buildModelCharts,
} from "../src/components/traces/assistant/visualization/analysisTable.ts"
import { measuredConfig } from "../src/components/traces/assistant/visualization/measuredConfig.ts"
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

test("uncited token and latency questions use complete pairs even without a server plan", () => {
  const sample = [
    row(1, { tokens: 400, duration_ms: 3000 }),
    row(2, { tokens: 800, duration_ms: 1000 }),
    row(3, { tokens: 0 }),
  ]
  for (const question of [
    "How does token usage relate to latency?",
    "How does latency vary with tokens?",
    "Token 使用量和耗时有什么关系？",
    "トークン数とレイテンシの関係は？",
  ]) {
    const { analysis, citationChart } = buildModelCharts(
      question,
      sample,
      "traces",
      []
    )
    assert.equal(analysis?.metric, "tokensDuration")
    assert.equal(analysis.covered, 2)
    assert.equal(citationChart, undefined)
  }
})

test("reordered scatter points, altered coordinates and swapped axes use the same measured pairs", () => {
  const table = buildAnalysisTable(
    { dimension: "record", metric: "tokensDuration" },
    [
      row(1, { tokens: 400, duration_ms: 3000 }),
      row(2, { tokens: 800, duration_ms: 1000 }),
    ],
    "traces"
  )!
  for (const y of [1000, 9000]) {
    const { config } = vizInputSchema.parse({
      chartType: "scatter",
      config: {
        data: [
          { x: 800, y, key: "r2" },
          { x: 400, y: 3000, key: "r1" },
        ],
      },
    })
    assert.ok(typeof config !== "string")
    assert.deepEqual(measuredConfig(config, table), {
      type: "scatter",
      data: [
        { key: "r1", x: 400, y: 3000 },
        { key: "r2", x: 800, y: 1000 },
      ],
    })
  }
  assert.deepEqual(
    measuredConfig(
      {
        type: "dual-axes",
        categories: ["r1", "r2"],
        series: [
          { type: "column", axisYTitle: "tokens", data: [3000, 1000] },
          { type: "line", axisYTitle: "durationMs", data: [400, 800] },
        ],
      },
      table
    ),
    {
      type: "dual-axes",
      categories: ["r1", "r2"],
      series: [
        { type: "column", axisYTitle: "tokens", data: [400, 800] },
        { type: "line", axisYTitle: "durationMs", data: [3000, 1000] },
      ],
    }
  )
})

test("distributions retain measured duplicates and zero, incompatible axes are omitted", () => {
  const table = buildAnalysisTable(
    { dimension: "record", metric: "durationMs" },
    [8, 0, null, 8].map((duration_ms, i) => row(i + 1, { duration_ms })),
    "spans"
  )!
  assert.deepEqual(
    measuredConfig({ type: "histogram", data: [9, 9], binNumber: 2 }, table),
    { type: "histogram", data: [0, 8, 8], binNumber: 2 }
  )
  assert.equal(measuredConfig({ type: "scatter", data: [] }, table), null)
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

test("local and cited model rankings preserve measured zeros without extra requests", async () => {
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
  const sample = [row(1, { tokens: 0 }), row(2, { tokens: 12 })]
  const model = { ...answer, topic: null, connection: "space-model" }
  const charts = buildModelCharts(
    answer.question,
    sample,
    "traces",
    answer.refs
  )
  assert.deepEqual(
    resolveAnswerChart({ ...model, ...charts }, rows, forbidden).chart,
    local.chart
  )
  const analysis = buildAnalysisTable(
    { dimension: "record", metric: "tokens" },
    sample,
    "traces"
  )!
  assert.equal(
    resolveAnswerChart(
      { ...model, ...charts, analysis, supported: false },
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

test("Django answers use the submitted tool sample and fall back to measured citations", async () => {
  const question = "Compare tool latency in a chart"
  const sample = [
    row(1, { call_type: "tool", duration_ms: 2000 }),
    row(2, { call_type: "tool", duration_ms: 100 }),
    row(3, { call_type: "model", duration_ms: 500 }),
    row(4, { call_type: "tool" }),
    row(8, { call_type: "tool", duration_ms: 0 }),
  ]
  const refs = [2, 3, 4, 1]
  const model = {
    question,
    refs,
    topic: null,
    connection: "space-model",
    text: "[2] 100 ms, [1] 2 s",
    supported: true,
    ...buildModelCharts(question, sample, "spans", refs),
  }
  let calls = 0
  const result = resolveAnswerChart(model, [], async (_, query, table) => {
    calls++
    assert.equal(query, question)
    assert.deepEqual(table.data, [
      { key: "r1", value: 2000 },
      { key: "r2", value: 100 },
      { key: "r8", value: 0 },
    ])
    return null
  })
  assert.deepEqual((await result.chart)?.data, [
    { key: "r2", value: 100 },
    { key: "r1", value: 2000 },
  ])
  assert.equal(calls, 1)
  assert.equal(
    buildModelCharts(question, sample, "spans", refs, { data: [] }).analysis,
    undefined
  )
})

test("a named comparison keeps sparse references and an ambiguous subset falls back to citations", () => {
  const sample = [1, 3, 4].map((ref) =>
    row(ref, {
      call_type: "tool",
      name: "execute_tool",
      duration_ms: ref * 100,
    })
  )
  const evidence = [
    "cache.lookup",
    "",
    "github.search",
    "github.search.more",
  ].map((tool) => ({ name: "execute_tool", tool }))
  const compare = (question: string, plan?: unknown) =>
    buildModelCharts(question, sample, "spans", [3, 1], plan, evidence)
  const requested =
    "Compare the latency of cache.lookup and github.search tools only"
  for (const plan of [
    undefined,
    { dimension: "record", metric: "durationMs" },
  ]) {
    assert.deepEqual(compare(requested, plan).analysis?.data, [
      { key: "r1", value: 100 },
      { key: "r3", value: 300 },
    ])
    const ambiguous = compare(
      "Compare the latency of cache.lookup and unknown.tool only",
      plan
    )
    assert.equal(ambiguous.analysis, undefined)
    assert.deepEqual(ambiguous.citationChart?.data, [
      { key: "r3", value: 300 },
      { key: "r1", value: 100 },
    ])
  }
})

test("plain tool names use complete local labels and keep every matching call", () => {
  const evidence = ["Read", "ReadFile", "Bash", "Read", "bar"].map((tool) => ({
    name: "execute_tool",
    tool,
  }))
  const sample = evidence.map(({ name }, i) =>
    row(i + 1, { name, call_type: "tool", duration_ms: 100 * i })
  )
  const compare = (names: string) =>
    buildModelCharts(
      `Compare the latency of ${names} only. Show a bar chart.`,
      sample,
      "spans",
      [1, 3],
      { dimension: "record", metric: "durationMs" },
      evidence
    )
  for (const names of ["Read and Bash", 'Read and "Bash"', '"Read" vs Bash']) {
    assert.deepEqual(compare(names).analysis?.data, [
      { key: "r1", value: 0 },
      { key: "r3", value: 200 },
      { key: "r4", value: 300 },
    ])
  }
  for (const names of ["Read and BashExtra", "ReadExtra and BashExtra"]) {
    const unknown = compare(names)
    assert.equal(unknown.analysis, undefined)
    assert.deepEqual(unknown.citationChart?.data, [
      { key: "r1", value: 0 },
      { key: "r3", value: 200 },
    ])
  }
})

test("tool exclusions apply to recommendations, explicit plans and citation fallbacks", () => {
  const sample = ["Read", "Bash", "Write", "Write", "ReadFile"].map((name, i) =>
    row(i + 1, { name, call_type: "tool", duration_ms: i * 100 })
  )
  const pair = [
    { key: "r1", value: 0 },
    { key: "r2", value: 100 },
  ]
  for (const plan of [
    undefined,
    { dimension: "record", metric: "durationMs" },
  ]) {
    const compare = (selection: string) =>
      buildModelCharts(
        `Compare the latency of ${selection}. Show a horizontal bar chart.`,
        sample,
        "spans",
        [4, 2, 3, 1],
        plan
      )
    for (const selection of [
      'Read and Bash only. Exclude "Write"',
      'Read and Bash only. Exclude: "Write"',
      "Read and Bash only. Exclude the Write tool",
      "Read with Bash",
      "Read with Bash only",
      "Read against Bash",
      "Read compared to Bash",
      '"Read" compared with Bash',
      'all tools except Write and "ReadFile"',
      "all tools excluding Write, ReadFile",
    ]) {
      const result = compare(selection)
      assert.deepEqual(result.analysis?.data, pair, selection)
      assert.deepEqual(
        result.citationChart?.data,
        [...pair].reverse(),
        selection
      )
    }
    for (const query of [
      'Read with Missing only. Exclude "Write"',
      "Unknown and Missing tools. Exclude Write",
      'Read against Missing. Exclude "Write"',
    ]) {
      const uncertain = compare(query)
      assert.equal(uncertain.analysis, undefined)
      assert.deepEqual(uncertain.citationChart?.data, [...pair].reverse())
    }
    assert.equal(compare("all tools").analysis?.covered, 5)
  }
})

test("unresolved comparisons never default to the entire tool sample", () => {
  const sample = ["Read", "Bash", "Write"].map((name, i) =>
    row(i + 1, {
      name,
      call_type: "tool",
      duration_ms: [2000, 100, 9000][i],
      tokens: 10,
    })
  )
  for (const question of [
    "Compare the latency of Read alongside Bash.",
    "Compare the latency of Read against Missing.",
    "Compare the latency of Unknown compared to Missing.",
    "Compare the latency of Unknown against Missing.",
    'Compare the latency of "Unknown" against "Missing".',
    "Compare the latency of cache.lookup compared to github.search.",
    "Compare the latency of Read compared to BashExtra.",
    "Unknown compared to Missing latency",
  ]) {
    for (const plan of [
      undefined,
      { dimension: "record", metric: "durationMs" },
    ]) {
      const charts = buildModelCharts(question, sample, "spans", [1, 2], plan)
      assert.equal(charts.analysis, undefined, question)
    }
  }
  const pair = buildModelCharts(
    "Read against Bash latency",
    sample,
    "spans",
    []
  )
  assert.equal(pair.analysis?.covered, 2)
  const metrics = buildModelCharts(
    "Compare tokens against latency",
    sample,
    "spans",
    []
  )
  assert.equal(metrics.analysis?.metric, "tokensDuration")
  assert.equal(metrics.analysis?.covered, 3)
})

test("excluding a tool from a mixed comparison preserves the other span types", () => {
  const sample = [
    row(1, { call_type: "tool", name: "Read", duration_ms: 20 }),
    row(2, { call_type: "tool", name: "Write", duration_ms: 9000 }),
    row(3, { call_type: "model", duration_ms: 30 }),
    row(4, { call_type: "other", duration_ms: 40 }),
  ]
  for (const [scope, keys] of [
    ["all tools and models", ["r1", "r3"]],
    ["all spans", ["r1", "r3", "r4"]],
  ] as const) {
    const result = buildModelCharts(
      `Compare the latency of ${scope}. Exclude "Write".`,
      sample,
      "spans",
      [1, 2, 3, 4]
    )
    assert.deepEqual(
      result.analysis?.data.map((point) => point.key),
      keys
    )
    assert.deepEqual(
      result.citationChart?.data.map((point) => point.key),
      keys
    )
  }
})

test("a missing parent in the loaded trace does not turn a token reporter into a root", async () => {
  const span = (span_id: string, parent_span_id?: string, tokens?: number) => ({
    trace_id: "trace",
    span_id,
    parent_span_id,
    name: "call",
    attributes:
      tokens === undefined ? {} : { "gen_ai.usage.total_tokens": tokens },
  })
  const root = span("root", undefined, 100)
  const wrapper = span("wrapper", "root")
  const child = span("child", "wrapper", 100)
  const question = "Compare tokens"
  for (const { calls, independent } of [
    { calls: [root, wrapper, child], independent: false },
    { calls: [root, child], independent: false },
    {
      calls: [span("wrapper"), span("sibling", "wrapper", 100), child],
      independent: true,
    },
  ]) {
    const rows = nativeSpans(calls)
    const stats = await analyze(rows, new AbortController().signal)
    const sample = modelRows(rows, stats, question, [], "spans")
    assert.doesNotMatch(JSON.stringify(sample), /wrapper/)
    for (const plan of [undefined, { dimension: "record", metric: "tokens" }]) {
      const { analysis } = buildModelCharts(
        question,
        sample,
        "spans",
        [],
        plan,
        rows
      )
      assert.ok(analysis)
      for (const type of ["pie", "treemap"] as const) {
        const chart = measuredConfig({ type, data: [] }, analysis)
        assert.equal(chart?.type, independent ? type : "column")
      }
    }
  }
})

test("nested or incomplete token reports use measured columns instead of shares", () => {
  const plan = { dimension: "record", metric: "tokens" }
  for (const type of ["pie", "treemap"] as const) {
    const config = { type, data: [] }
    for (const parent_ref of [1, 2, 99]) {
      const sample = [
        row(1, { tokens: 120 }),
        row(2, { parent_ref: 1 }),
        row(5, { parent_ref, tokens: 80 }),
        row(6, { tokens: 0 }),
      ]
      const table = buildAnalysisTable(plan, sample, "spans")!
      assert.equal(table.covered, 3)
      assert.deepEqual(measuredConfig(config, table), {
        type: "column",
        label: true,
        data: [
          { category: "r1", value: 120 },
          { category: "r5", value: 80 },
          { category: "r6", value: 0 },
        ],
      })
    }
    const siblings = [
      row(1),
      row(2, { parent_ref: 1, tokens: 80 }),
      row(3, { parent_ref: 1, tokens: 40 }),
    ]
    for (const scope of ["spans", "traces"] as const) {
      const table = buildAnalysisTable(plan, siblings, scope)!
      assert.equal(measuredConfig(config, table)?.type, type)
    }
  }
})
