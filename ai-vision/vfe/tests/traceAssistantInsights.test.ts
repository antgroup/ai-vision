import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import {
  analyze,
  modelRows,
} from "../src/components/traces/assistant/analysis.ts"
import type { LangfuseObservation } from "../src/agents/types/langfuse.ts"
import type { OTelSpan } from "../src/components/traces-otel/types.ts"
import {
  nativeSpans,
  langfuseSpans,
} from "../src/components/traces/assistant/evidence.ts"
import { toolFailureRuns } from "../src/components/traces/assistant/toolRuns.ts"
import type { EvidenceRow } from "../src/components/traces/assistant/evidence.ts"
import {
  archivedMeasures,
  insightFor,
  insightQuestion,
  leads,
  type Insight,
} from "../src/components/traces/assistant/insights.ts"
import { answerLocally } from "../src/components/traces/assistant/local.ts"

const t = (key: string, values?: Record<string, unknown>) =>
  key + JSON.stringify(values ?? {})
const rows: EvidenceRow[] = Array.from({ length: 24 }, (_, i) => ({
  id: "private-id-" + i,
  name: i < 20 ? "first" : "second",
  model: null,
  parentId: null,
  startMs: i,
  durationMs: i < 18 ? 100 : 2100,
  tokens: i === 20 ? 0 : null,
  callType: "tool",
  status: i >= 22 ? "unknown" : i < 4 || i >= 20 ? "error" : "ok",
}))
const run = (items: EvidenceRow[]) =>
  analyze(items, new AbortController().signal)

test("failure rates rank known statuses, preserve the failing references and omit raw labels in archived results", async () => {
  const stats = await run(rows)
  const ask = (question: string) =>
    answerLocally({ question, scope: "spans", stats, rows, t })
  const counts = ask("Compare failures by tool")
  assert.equal(counts.breakdown?.groups[0].label, "first")
  const rates = ask("按工具比较失败率")
  assert.equal(rates.breakdown?.groups[0].label, "second")
  assert.deepEqual(rates.refs, [21, 22, 1, 2, 3])
  assert.doesNotMatch(
    archivedMeasures(rates, rows.length, t).join(" "),
    /private-id|first|second/
  )
  assert.equal(ask("Why did each tool fail?").supported, false)
  assert.equal(ask("Compare reported tokens by model").supported, false)
  assert.equal(ask("按时间顺序列出工具调用").topic, "sequence")
  assert.equal(ask("按耗时列出工具调用").topic, "latency")
  assert.deepEqual(ask("How long did tool [23] take?").refs, [23])
  assert.equal(ask("Which tool failed?").breakdown, undefined)
  assert.deepEqual(ask("Check data coverage").coverage, {
    duration: 24,
    status: 22,
    tokens: 1,
  })
})

test("grouped error synonyms surface a rare failure outside the five busiest tools", async () => {
  const tools: EvidenceRow[] = Array.from({ length: 11 }, (_, i) => ({
    ...rows[0],
    id: String(i),
    name: i === 10 ? "rare" : "frequent-" + (i % 5),
    status: i === 10 ? "error" : "ok",
  }))
  const stats = await run(tools)
  for (const question of [
    "各工具报错几次？",
    "按工具统计异常次数",
    "按工具统计出错次数",
    "根调用正常，按工具统计报错次数",
    "Exceptions by tool",
    "ツール別の例外数",
  ]) {
    const answer = answerLocally({
      question,
      scope: "spans",
      stats,
      rows: tools,
      t,
    })
    assert.equal(answer.breakdown?.sort, "errors", question)
    assert.equal(answer.breakdown.groups[0].label, "rare")
    assert.deepEqual(answer.refs, [11])
  }
})

test("error rate synonyms rank by known outcomes before limiting the chart", async () => {
  const tools: EvidenceRow[] = Array.from({ length: 60 }, (_, i) => ({
    ...rows[0],
    id: String(i),
    name: i < 50 ? "frequent-" + Math.floor(i / 10) : "rare",
    status: i > 50 ? "unknown" : i % 10 < 2 ? "error" : "ok",
  }))
  const stats = await run(tools)
  const ask = (question: string) =>
    answerLocally({ question, scope: "spans", stats, rows: tools, t })
  for (const question of [
    "按工具比较报错率",
    "工具的异常率是多少？",
    "Compare exception rates by tool",
    "Which tool has the highest error rate?",
    "ツール別のエラー率",
    "ツール別の例外率",
  ]) {
    const answer = ask(question)
    assert.equal(answer.breakdown?.sort, "rate", question)
    assert.equal(answer.breakdown.groups.length, 5)
    assert.equal(answer.breakdown.groups[0].label, "rare")
    assert.equal(answer.refs[0], 51)
  }
  assert.equal(
    ask("Exceptions by tool").breakdown?.groups[0].label,
    "frequent-0"
  )
})

test("only a supported tail and repeated failures are promoted, scoped to the current snapshot", async () => {
  const stats = await run(rows)
  const featured = leads(stats, "spans", t).featured
  assert.deepEqual(
    featured.map((x) => x.id),
    ["tool-errors", "tool-latency"]
  )
  assert.equal(featured[0].label, "first")
  assert.doesNotMatch(JSON.stringify(featured), /private-id/)
  assert.doesNotMatch(insightQuestion(featured[0].id, t), /first/)
  const single = await run(rows.slice(0, 1))
  assert.equal(leads(single, "spans", t).featured.length, 0)
  const session = await run(
    rows.map((r, i) => ({ ...r, callType: undefined, tokens: i * 10 }))
  )
  assert.equal(leads(session, "session", t).featured[0].id, "peak")
  assert.deepEqual(leads(session, "session", t).dimensions, [])
  const page = answerLocally({
    scope: "traces",
    question: "Compare failures by tool",
    stats: session,
    rows,
    t,
  })
  assert.equal(page.supported, false)
  assert.equal(page.breakdown, undefined)
})

test("localized starters still resolve on reuse without persisting sample-specific counts", () => {
  for (const locale of ["zh-CN", "en-US", "ja-JP"]) {
    const strings = JSON.parse(
      readFileSync(
        new URL("../src/i18n/locales/" + locale + ".json", import.meta.url),
        "utf8"
      )
    )
    const translate = (key: string, values?: Record<string, unknown>) =>
      key
        .split(".")
        .reduce((a, k) => a[k], strings)
        .replace(/{{(\w+)}}/g, (_: string, k: string) => values?.[k])
    for (const kind of ["tool", "model", "skill", "mcp", "media"]) {
      for (const sort of ["count", "errors", "rate", "latency", "tokens"]) {
        const id = (kind + "-" + sort) as Insight
        const prompt = insightQuestion(id, translate)
        assert.equal(insightFor(prompt), id, prompt)
      }
    }
    assert.equal(insightFor(insightQuestion("coverage", translate)), "coverage")
  }
})

function calls(...labels: string[]): OTelSpan[] {
  const stamp = (n: number) => String(1792108800000000000n + BigInt(n))
  return [
    {
      trace_id: "trace",
      span_id: "root",
      name: "root",
      start_time_unix_nano: stamp(0),
      end_time_unix_nano: stamp(10000),
    },
    ...labels.map((label, index) => ({
      trace_id: "trace",
      parent_span_id: "root",
      span_id: "private-" + index,
      name: label[0],
      resource: { "service.name": "private-service" },
      start_time_unix_nano: stamp(2 * index + 1),
      end_time_unix_nano: stamp(2 * index + 2),
      attributes: { "gen_ai.span.kind": "TOOL", "gen_ai.tool.name": label[0] },
      status: { code: label.slice(1) || "ERROR", message: "" },
    })),
  ]
}

test("keep tool error totals, cite every member and only its immediate successful sibling", async () => {
  const spans = calls("A", "A", "AOK", "B", "A").reverse()
  const data = nativeSpans(spans)
  const snapshot = await run(data)
  assert.equal(data[1].startMs, data[2].startMs) // safe order requires integer nanoseconds
  const group = snapshot.groups.find((g) => g.label === "A")!
  assert.equal(group.errors, 3)
  assert.deepEqual(group.errorRefs, [2, 3, 6])
  assert.deepEqual(group.runs, [{ failures: [2, 3], nextSuccess: 4 }])
  assert.doesNotMatch(JSON.stringify(data), /private-service/)
  assert.doesNotMatch(
    JSON.stringify(modelRows(data, snapshot, "Which tools failed?")),
    /toolSequence|private-/
  )
  for (const question of [
    "Which tools failed consecutively?",
    "哪些工具连续失败？",
    "連続して失敗したツールは？",
  ]) {
    const answer = answerLocally({
      question,
      scope: "spans",
      rows: data,
      stats: snapshot,
      t,
    })
    assert.deepEqual(answer.breakdown?.groups, [group], question)
    assert.deepEqual(answer.refs, [2, 3, 6])
    assert.doesNotMatch(
      archivedMeasures(answer, data.length, t).join(" "),
      /private-|nextSuccess/
    )
  }
  const long = nativeSpans(
    calls("A", "A", "A", "A", "A", "A", "AOK", "A", "A", "BOK")
  )
  assert.deepEqual(toolFailureRuns(long).get("A"), [
    { failures: [2, 3, 4, 5, 6, 7], nextSuccess: 8 },
    { failures: [9, 10] },
  ])
})

test("same-name calls require ordered siblings, a known service and explicit outcomes", () => {
  const [root, a, b, success] = calls("A", "A", "AOK")
  function detect(...items: OTelSpan[]) {
    return toolFailureRuns(nativeSpans([root, ...items])).size
  }
  assert.equal(toolFailureRuns(nativeSpans(calls("A", "B", "A"))).size, 0)
  assert.equal(toolFailureRuns(nativeSpans(calls("A", "AUNSET", "A"))).size, 0)
  assert.equal(toolFailureRuns(nativeSpans([root, a, b], true)).size, 0)
  assert.equal(detect({ ...a, resource: {} }, { ...b, resource: {} }), 0)
  assert.equal(detect(a, { ...b, parent_span_id: "other" }), 0)
  assert.equal(detect(a, { ...b, resource: { "service.name": "other" } }), 0)
  assert.equal(detect(a, { ...b, span_id: a.span_id }), 0)
  assert.equal(
    detect(a, { ...b, start_time_unix_nano: a.start_time_unix_nano }),
    0
  )
  assert.equal(detect({ ...a, end_time_unix_nano: b.end_time_unix_nano }, b), 0)
  assert.equal(detect(a, b, { ...success, start_time_unix_nano: undefined }), 0)
  assert.equal(detect({ ...a, end_time_unix_nano: undefined }, b), 0)
  assert.equal(
    detect({ ...a, end_time_unix_nano: undefined, duration_nano: 1 }, b),
    1
  )
  assert.equal(
    detect({ ...a, end_time_unix_nano: b.start_time_unix_nano }, b),
    1
  )
  assert.equal(
    detect(a, b, { ...success, start_time_unix_nano: b.start_time_unix_nano }),
    0
  )
  const nested = calls("B", "A", "A", "A")
  nested[1].end_time_unix_nano = nested[4].end_time_unix_nano
  assert.equal(toolFailureRuns(nativeSpans(nested)).size, 0)
})

test("Langfuse tools use service metadata locally and stop at unresolved parents", () => {
  const records = ["root", "a", "b", "c"].map(
    (id, i) =>
      ({
        id,
        traceId: "trace",
        parentObservationId: i ? "root" : null,
        type: i ? "TOOL" : "SPAN",
        metadata: { "attributes.service.name": "private-service" },
        name: "search",
        level: i === 1 || i === 2 ? "ERROR" : "DEFAULT",
        statusCode: i === 3 ? "OK" : undefined,
        startTime: new Date(1700000000000 + 20 * i).toISOString(),
        endTime: new Date(1700000000010 + 20 * i).toISOString(),
      }) as LangfuseObservation
  )
  const data = langfuseSpans(records)
  assert.deepEqual(toolFailureRuns(data).get("search"), [
    { failures: [2, 3], nextSuccess: 4 },
  ])
  assert.doesNotMatch(JSON.stringify(data), /private-service/)
  records[2].parentMissing = true
  assert.equal(toolFailureRuns(langfuseSpans(records)).size, 0)
})
