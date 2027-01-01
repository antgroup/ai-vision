import assert from "node:assert/strict"
import test from "node:test"
import { createInstance } from "i18next"
import translation from "../src/i18n/locales/en-US.json" with { type: "json" }
import {
  analyze,
  modelRows,
  type Scope,
} from "../src/components/traces/assistant/analysis.ts"
import { detectConsecutiveToolFailures as detect } from "../src/components/traces/assistant/consecutiveFailures.ts"
import {
  langfuseSpans,
  nativeSpans,
  type EvidenceRow,
} from "../src/components/traces/assistant/evidence.ts"
import {
  archivedMeasures,
  insightFor,
  insightQuestion,
  leads,
} from "../src/components/traces/assistant/insights.ts"
import { answerLocally } from "../src/components/traces/assistant/local.ts"

const t = await createInstance().init({
  lng: "en",
  resources: { en: { translation } },
})
const question = "Which tools failed consecutively?"

function calls(...overrides: Partial<EvidenceRow>[]): EvidenceRow[] {
  return overrides.map((row, i) => ({
    id: "private-id-" + i,
    name: "A",
    service: "private-api",
    parentId: "p",
    status: "error",
    callType: "tool",
    startMs: 100 * (i + 1),
    durationMs: 50,
    tokens: null,
    model: null,
    ...row,
  }))
}

async function local(rows: EvidenceRow[]) {
  const stats = await analyze(rows, new AbortController().signal)
  const ask = (prompt = question, scope: Scope = "spans") =>
    answerLocally({ question: prompt, scope, stats, rows, t })
  return { stats, ask, featured: leads(stats, "spans", t).featured }
}

const example = calls({}, {}, { status: "ok" }, { name: "B" }, {})

test("only the first two failures are consecutive, while all three count toward the tool total", async () => {
  const { stats, ask, featured } = await local(example)
  const { runs, tools } = detect(example)
  assert.equal(tools, 1)
  assert.deepEqual(runs, [
    {
      label: "A",
      service: "private-api",
      mcp: null,
      refs: [1, 2],
      start: 1,
      end: 2,
      success: { ref: 3, position: 3 },
      toolErrors: 3,
      toolKnown: 4,
    },
  ])
  assert.equal(stats.groups.find((g) => g.label === "A")?.errors, 3)
  assert.equal(featured[0].id, "consecutive")
  assert.equal(featured[0].label, "A")
  const answer = ask()
  assert.deepEqual(answer.consecutiveFailures, { runs, tools })
  assert.deepEqual(answer.refs, [1, 2, 3])
  assert.match(answer.text, /loaded calls/i)
  const [line] = archivedMeasures(answer, example.length, t)
  assert.match(line, /\[1\] \[2\].*\[3\]/)
  for (const text of [line, answer.text, insightQuestion("consecutive", t)])
    assert.doesNotMatch(text, /\bA\b|private-/)
})

test("tool positions are local to the parent while citations keep their original span refs", () => {
  const root = {
    ...example[0],
    id: "p",
    parentId: null,
    callType: "other" as const,
  }
  const [run] = detect([root, ...example]).runs
  assert.deepEqual(run.refs, [2, 3])
  assert.deepEqual([run.start, run.end], [1, 2])
  assert.deepEqual(run.success, { ref: 4, position: 3 })
})

test("a different tool interrupts failures regardless of status and leaves the existing totals lead", async () => {
  for (const status of ["error", "ok", "unknown"] as const)
    assert.deepEqual(detect(calls({}, { name: "B", status }, {})).runs, [])
  const [run] = detect(calls({}, {}, { name: "B", status: "ok" })).runs
  assert.equal(run.success, null)
  const { ask, featured, stats } = await local(calls({}, { name: "B" }, {}))
  assert.equal(stats.groups.find((g) => g.label === "A")?.errors, 2)
  assert.deepEqual(
    featured.map((item) => item.id),
    ["tool-errors"]
  )
  const answer = ask()
  assert.equal(answer.supported, true)
  assert.deepEqual(answer.refs, [])
  assert.equal(answer.text, t("traceAssistant.insights.consecutiveNone"))
})

test("different parents and MCP servers cannot be joined, and absent parents give insufficient evidence", async () => {
  assert.deepEqual(detect(calls({}, { parentId: "other" })).runs, [])
  assert.deepEqual(
    detect(calls({}, { name: "B", parentMissing: true }, {})).runs,
    []
  )
  assert.deepEqual(detect(calls({ mcp: "docs" }, { mcp: "crm" })).runs, [])
  for (const row of [{ parentId: null }, { parentMissing: true }]) {
    const rows = calls(row, row)
    const { runs, eligible } = detect(rows)
    assert.deepEqual(runs, [])
    assert.equal(eligible, 0)
    const { ask } = await local(rows)
    const answer = ask()
    assert.equal(answer.supported, false)
    assert.equal(
      answer.text,
      t("traceAssistant.insights.consecutiveInsufficient")
    )
  }
})

function span(index: number, service?: string) {
  return {
    trace_id: "trace",
    span_id: "span-" + index,
    parent_span_id: "root",
    name: "execute",
    status_code: 2,
    start_time_unix_nano: "179000000002137400" + index,
    duration_nano: 0,
    resource: { "service.name": service },
    attributes: { "gen_ai.span.kind": "TOOL", "gen_ai.tool.name": "fetch" },
  }
}

test("native tools keep exact nanosecond ordering and distinguish reported services from absent ones", () => {
  const rows = nativeSpans([span(2), span(1)])
  assert.equal(rows[0].startMs, rows[1].startMs)
  assert.equal(detect(rows).runs[0].label, "fetch")
  for (const service of ["svc-b", undefined]) {
    const spans = [span(1, "svc-a"), span(2, service)]
    assert.deepEqual(detect(nativeSpans(spans)).runs, [])
    const masked = nativeSpans(spans, true)
    assert.ok(masked.every((row) => !("service" in row) && !("tool" in row)))
    assert.deepEqual(detect(masked).runs, [])
  }
  const untimed = { ...span(3), start_time_unix_nano: undefined }
  assert.deepEqual(
    detect(nativeSpans([untimed, span(2), span(1)])).runs[0].refs,
    [1, 2]
  )
  const overlapping = nativeSpans([{ ...span(1), duration_nano: 2 }, span(2)])
  assert.deepEqual(detect(overlapping).runs, [])
  for (const resource of [
    { resource: { attributes: { "service.name": "svc-b" } } },
    { resource_attributes: { "service.name": "svc-b" } },
    { "resource.attributes.service.name": "svc-b" },
  ]) {
    const rows = nativeSpans([
      span(1, "svc-a"),
      { ...span(2, "svc-a"), ...resource },
    ])
    assert.equal(rows[1].service, "svc-b")
    assert.deepEqual(detect(rows).runs, [])
  }
})

function observation(second: number, metadata: unknown = {}) {
  return {
    id: "call-" + second,
    name: "search",
    type: "TOOL",
    parentObservationId: "root",
    startTime: `2026-01-01T00:00:0${second}Z`,
    endTime: null,
    latency: 0.1,
    level: "ERROR",
    metadata,
    model: null,
    input: null,
    output: null,
    totalCost: null,
    usage: null,
  }
}

test("Langfuse service and MCP boundaries split runs without changing tool groups", async () => {
  const metadata = (service: string, server: string) => ({
    resourceAttributes: { "service.name": service },
    attributes: { "mcp.server_id": server },
  })
  const first = observation(1, metadata("api", "docs"))
  for (const other of [metadata("web", "docs"), metadata("api", "crm")]) {
    const rows = langfuseSpans([first, observation(2, other)])
    const { stats } = await local(rows)
    assert.deepEqual(stats.consecutiveToolFailures.runs, [])
    assert.deepEqual(
      stats.groups.map((g) => [g.label, g.errors]),
      [["search", 2]]
    )
    assert.doesNotMatch(
      JSON.stringify(modelRows(rows, stats)),
      /api|web|docs|crm/
    )
  }
  const pair = [first, observation(2, first.metadata)]
  const success = {
    ...observation(3, first.metadata),
    level: "DEFAULT",
    statusCode: "OK",
  }
  const [run] = detect(langfuseSpans([...pair, success])).runs
  assert.equal(run.service, "api")
  assert.equal(run.mcp, "docs")
  assert.deepEqual(run.success, { ref: 3, position: 3 })
  assert.deepEqual(detect(langfuseSpans(pair, true)).runs, [])
})

test("an end and latency place an untimed interruption without renumbering the original evidence", () => {
  const rows = langfuseSpans([
    observation(1),
    {
      ...observation(2),
      name: "other",
      startTime: "",
      endTime: "2026-01-01T00:00:02.100Z",
    },
    observation(3),
    observation(4),
  ])
  assert.equal(rows[3].id, "call-2")
  const [run] = detect(rows).runs
  assert.deepEqual(run.refs, [2, 3])
  assert.deepEqual([run.start, run.end], [3, 4])
})

test("unknown or blocked outcomes interrupt failures and cannot be skipped to find a later success", () => {
  const unknown = { status: "unknown" } as const
  assert.deepEqual(detect(calls({}, unknown, {})).runs, [])
  const [run] = detect(calls({}, {}, unknown, { status: "ok" })).runs
  assert.deepEqual(run.refs, [1, 2])
  assert.equal(run.success, null)
  assert.equal(run.toolKnown, 3)
  const blocked = {
    ...span(2),
    status_code: 1,
    attributes: { ...span(2).attributes, "pilot.tool.outcome": "blocked" },
  }
  const rows = nativeSpans([span(1), blocked, span(3)])
  assert.equal(rows[1].status, "unknown")
  assert.deepEqual(detect(rows).runs, [])
})

test("missing, tied and overlapping starts cannot extend a run or establish the next success", () => {
  for (const rows of [
    calls({ startMs: null }, {}),
    calls({}, { startMs: null }),
    calls({}, { startMs: 100 }),
    calls({ durationMs: 400 }, {}),
    calls({ name: "B", durationMs: 400 }, {}, {}),
    calls({}, {}, { name: "B", startMs: 210 }),
  ])
    assert.deepEqual(detect(rows).runs, [])
  for (const startMs of [300, 310]) {
    const [run] = detect(
      calls({}, {}, { status: "ok" }, { name: "B", startMs })
    ).runs
    assert.deepEqual(run.refs, [1, 2])
    assert.equal(run.success, null)
  }
})

test("ambiguous order or unknown outcomes do not establish that failures were isolated", async () => {
  for (const rows of [
    calls({}, { startMs: 100 }),
    calls({ status: "unknown" }, { status: "unknown" }),
  ]) {
    const { ask } = await local(rows)
    const answer = ask()
    assert.equal(answer.supported, false)
    assert.equal(
      answer.text,
      t("traceAssistant.insights.consecutiveInsufficient")
    )
    assert.deepEqual(answer.refs, [])
  }
})

test("abutting calls and increasing starts without end times are ordered", () => {
  for (const durationMs of [100, null]) {
    const rows = calls({ durationMs }, { durationMs }, { status: "ok" })
    assert.deepEqual(detect(rows).runs[0].success, { ref: 3, position: 3 })
  }
})

test("unidentified siblings split runs while model calls and other parents do not change positions", async () => {
  for (const callType of ["unknown", "other", undefined] as const)
    assert.deepEqual(detect(calls({}, { callType }, {})).runs, [])
  for (const tool of ["", "unknown", "redacted"]) {
    assert.deepEqual(detect(calls({}, { tool }, {})).runs, [])
    assert.deepEqual(detect(calls({ tool }, { tool })).runs, [])
  }
  const rows = calls({}, { callType: "model" }, { parentId: "q" }, {})
  const { ask } = await local(rows)
  const answer = ask()
  assert.ok(answer.consecutiveFailures)
  const [run] = answer.consecutiveFailures.runs
  assert.deepEqual(run.refs, [1, 4])
  assert.equal(run.end, 2)
  assert.match(archivedMeasures(answer, rows.length, t)[0], /\[1\] \[4\]/)
})

test("longer runs rank first and keep the immediate success with its own run", () => {
  const { runs } = detect(calls({}, {}, { status: "ok" }, {}, {}, {}))
  assert.deepEqual(
    runs.map((run) => run.refs),
    [
      [4, 5, 6],
      [1, 2],
    ]
  )
  assert.equal(runs[0].success, null)
  assert.deepEqual(runs[1].success, { ref: 3, position: 3 })
})

test("many long runs retain every local ref but bound history and saved answers", async () => {
  const rows = calls(
    ...Array.from({ length: 41 * 9 }, (_, i) =>
      i % 9 === 8 ? { status: "ok" as const } : {}
    )
  )
  const { ask } = await local(rows)
  const answer = ask()
  assert.ok(answer.consecutiveFailures)
  const { runs } = answer.consecutiveFailures
  assert.equal(runs.length, 41)
  assert.deepEqual(runs[0].refs, [1, 2, 3, 4, 5, 6, 7, 8])
  assert.deepEqual(runs[0].success, { ref: 9, position: 9 })
  const lines = archivedMeasures(answer, rows.length, t)
  assert.equal(lines.length, 5)
  assert.deepEqual(
    answer.refs,
    Array.from(lines.join(" ").matchAll(/\[(\d+)\]/g), (m) => Number(m[1]))
  )
  assert.match(lines[0], /\[5\].*….*\[9\]/)
  assert.doesNotMatch(lines[0], /\[6\]/)
  assert.ok([answer.text, ...lines].join("\n").length < 4000)
})

test("consecutive questions stay scoped to spans and distinguish evidence from causes or specific calls", async () => {
  const { ask } = await local(example)
  for (const scope of ["traces", "session"] as const) {
    const answer = ask(question, scope)
    assert.equal(answer.supported, false)
    assert.equal(answer.text, t("traceAssistant.callScope"))
  }
  const why = ask("Why did tools fail consecutively?")
  assert.equal(why.supported, false)
  assert.ok(why.text.includes(t("traceAssistant.causeLimit")))
  assert.deepEqual(why.refs, [1, 2, 3])
  assert.equal(insightFor("Did tool [2] fail consecutively?"), undefined)
  assert.equal(ask("The root succeeded. Which tools failed?").topic, "errors")
  assert.equal(insightFor("Which tools failed repeatedly?"), "tool-errors")
  for (const prompt of [
    "Which tools did not fail consecutively?",
    "Which tools failed three times in a row?",
    "哪些工具连续失败了 3 次？",
    "3回連続して失敗したツールは？",
  ]) {
    const answer = ask(prompt)
    assert.equal(answer.supported, false, prompt)
    assert.deepEqual(answer.refs, [])
  }
  for (const prompt of [
    question,
    "哪些工具连续失败？",
    "連続して失敗したツールは？",
  ])
    assert.equal(insightFor(prompt), "consecutive")
})
