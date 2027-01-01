import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import { analyze } from "../src/components/traces/assistant/analysis.ts"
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
    assert.equal(
      insightFor(insightQuestion("tool-consecutive", translate)),
      "tool-consecutive"
    )
  }
})

test("consecutive tool failures stay attached to tool breakdowns and archive without leaking names", async () => {
  const sequence: EvidenceRow[] = [
    {
      ...rows[0],
      id: "span-a1",
      name: "secret.search",
      tool: "secret.search",
      service: "private-svc",
      parentId: "root",
      status: "error",
      startMs: 100,
      durationMs: 50,
    },
    {
      ...rows[0],
      id: "span-a2",
      name: "secret.search",
      tool: "secret.search",
      service: "private-svc",
      parentId: "root",
      status: "error",
      startMs: 200,
      durationMs: 50,
    },
    {
      ...rows[0],
      id: "span-a3",
      name: "secret.search",
      tool: "secret.search",
      service: "private-svc",
      parentId: "root",
      status: "ok",
      startMs: 300,
      durationMs: 50,
    },
    {
      ...rows[0],
      id: "span-b1",
      name: "other.tool",
      tool: "other.tool",
      service: "private-svc",
      parentId: "root",
      status: "error",
      startMs: 400,
      durationMs: 50,
    },
    {
      ...rows[0],
      id: "span-a4",
      name: "secret.search",
      tool: "secret.search",
      service: "private-svc",
      parentId: "root",
      status: "error",
      startMs: 500,
      durationMs: 50,
    },
  ]
  const stats = await run(sequence)
  const ask = (question: string) =>
    answerLocally({ question, scope: "spans", stats, rows: sequence, t })
  const byTool = ask("Compare failures by tool")
  assert.equal(byTool.breakdown?.groups[0].errors, 3)
  assert.equal(byTool.consecutiveFailures?.length, 1)
  assert.deepEqual(byTool.consecutiveFailures?.[0].refs, [1, 2])
  assert.equal(byTool.consecutiveFailures?.[0].immediateSuccessRef, 3)
  const consecutiveOnly = ask("Which tools failed consecutively?")
  assert.equal(consecutiveOnly.supported, true)
  assert.deepEqual(consecutiveOnly.refs, [1, 2, 3])
  assert.doesNotMatch(
    archivedMeasures(consecutiveOnly, sequence.length, t).join(" "),
    /secret\.search|other\.tool|private-svc|span-a/
  )
  const traceScope = answerLocally({
    question: "Which tools failed consecutively?",
    scope: "traces",
    stats,
    rows: sequence,
    t,
  })
  assert.equal(traceScope.supported, false)
})
