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
      "tool-consecutive",
      locale
    )
  }
})

test("consecutive tool failure answers retain totals, distinguish adjacent from interrupted runs and keep archives label-free", async () => {
  const mk = (
    id: string,
    tool: string,
    status: EvidenceRow["status"],
    startMs: number
  ): EvidenceRow => ({
    id,
    name: tool,
    tool,
    service: "private-svc",
    model: null,
    parentId: "root",
    startMs,
    durationMs: 10,
    tokens: null,
    callType: "tool",
    status,
  })
  const adjacentRows = [
    mk("span-1", "secret-tool-a", "error", 0),
    mk("span-2", "secret-tool-a", "error", 10),
    mk("span-3", "secret-tool-a", "ok", 20),
    mk("span-4", "secret-tool-b", "error", 30),
    mk("span-5", "secret-tool-a", "error", 40),
  ]
  const adjacentStats = await run(adjacentRows)
  const adjacentFeatured = leads(adjacentStats, "spans", t).featured
  assert.equal(adjacentFeatured[0].id, "tool-consecutive")
  assert.equal(adjacentFeatured[0].label, "secret-tool-a")
  assert.doesNotMatch(JSON.stringify(adjacentFeatured), /span-1|private-svc/)

  for (const question of [
    "Check consecutive tool failures",
    "Which tools failed consecutively?",
    "检查工具连续失败",
    "哪些工具连续失败了？",
    "ツールの連続失敗を確認",
    "連続して失敗したツールは？",
  ]) {
    const answer = answerLocally({
      question,
      scope: "spans",
      stats: adjacentStats,
      rows: adjacentRows,
      t,
    })
    assert.equal(answer.supported, true, question)
    assert.deepEqual(answer.refs, [1, 2], question)
    assert.equal(answer.breakdown?.groups.length, 1, question)
    assert.equal(answer.breakdown?.groups[0].errors, 3, question)
    assert.deepEqual(answer.breakdown?.groups[0].consecutiveFailures?.runs, [
      {
        count: 2,
        firstRef: 1,
        lastRef: 2,
        refs: [1, 2],
        immediateSuccessRef: 3,
      },
    ])
    const archived = archivedMeasures(answer, adjacentRows.length, t).join(" ")
    assert.match(archived, /\[1\]–\[2\]/)
    assert.match(archived, /"ref":3/)
    assert.doesNotMatch(archived, /secret-tool|private-svc|span-/)
  }

  // Direct tool-failure lookup keeps breakdown undefined while attaching consecutive runs.
  const directToolFailure = answerLocally({
    question: "Which tools failed?",
    scope: "spans",
    stats: adjacentStats,
    rows: adjacentRows,
    t,
  })
  assert.equal(directToolFailure.breakdown, undefined)
  assert.equal(directToolFailure.consecutiveFailures?.length, 1)
  assert.equal(directToolFailure.consecutiveFailures?.[0].errors, 3)
  assert.doesNotMatch(
    archivedMeasures(directToolFailure, adjacentRows.length, t).join(" "),
    /secret-tool|private-svc|span-/
  )

  // Interrupted sequence keeps totals (2 failures for A) with zero consecutive runs.
  const interruptedRows = [
    mk("i-1", "secret-tool-a", "error", 0),
    mk("i-2", "secret-tool-b", "error", 10),
    mk("i-3", "secret-tool-a", "error", 20),
  ]
  const interruptedStats = await run(interruptedRows)
  assert.equal(
    leads(interruptedStats, "spans", t).featured[0].id,
    "tool-errors"
  )
  const interruptedAnswer = answerLocally({
    question: "Check consecutive tool failures",
    scope: "spans",
    stats: interruptedStats,
    rows: interruptedRows,
    t,
  })
  assert.equal(interruptedAnswer.supported, true)
  assert.deepEqual(interruptedAnswer.refs, [])
  assert.match(interruptedAnswer.text, /noConsecutive/)
  assert.equal(interruptedAnswer.breakdown?.groups[0].errors, 2)
  assert.equal(
    interruptedAnswer.breakdown?.groups[0].consecutiveFailures,
    undefined
  )
})
