import assert from "node:assert/strict"
import test from "node:test"
import {
  answerLocally,
  topics,
} from "../src/components/traces/assistant/local.ts"
import {
  analyze,
  localTopic,
  modelRows,
} from "../src/components/traces/assistant/analysis.ts"
import {
  nativeSpans,
  type EvidenceRow,
} from "../src/components/traces/assistant/evidence.ts"

const empty: EvidenceRow = {
  id: "raw",
  name: "run",
  status: "unknown",
  startMs: null,
  durationMs: null,
  tokens: null,
  model: null,
  parentId: null,
}
const run = (rows: EvidenceRow[]) => analyze(rows, new AbortController().signal)

test("AVA preserves zero, ignores missing measurements and uses nearest rank", async () => {
  const unknown = await run([empty])
  assert.equal(unknown.summary.duration_p95_ms, null)
  assert.equal(unknown.meanMs, null)
  assert.deepEqual(unknown.latency, [])
  const analysis = await run([
    empty,
    ...Array.from({ length: 20 }, (_, i) => ({
      ...empty,
      durationMs: i,
      tokens: i === 0 ? 0 : null,
      status: i === 1 ? ("error" as const) : ("unknown" as const),
    })),
  ])
  assert.deepEqual(analysis.summary, {
    duration_count: 20,
    duration_p95_ms: 18,
    tokens_count: 1,
    media_count: 0,
    skill_count: 0,
    status_count: 1,
    error_count: 1,
  })
  assert.equal(analysis.meanMs, 9.5)
  assert.deepEqual(analysis.latency, [21, 20, 19, 18, 17])
  assert.deepEqual(analysis.errors, [3])
  assert.deepEqual(analysis.tokens, [2])
})

test("large traces retain sparse, stable source references without leaking IDs", async () => {
  const data = Array.from({ length: 500 }, (_, i) => ({
    ...empty,
    name: "a".repeat(200),
    id: `raw-${i}`,
    durationMs: i,
    parentId: i ? "raw-0" : null,
    startMs: i,
  }))
  data[324].status = "error"
  const stats = await run(data)
  const rows = modelRows(data, stats)
  assert.equal(rows.length, 100)
  assert.equal(rows.at(-1)?.ref, 500)
  assert.equal(rows.find((r) => r.ref === 325)?.parent_ref, 1)
  assert.equal(rows[0].name.length, 120)
  assert.doesNotMatch(JSON.stringify(rows), /raw-/)
  assert.equal(stats.summary.duration_count, 500)
  assert.deepEqual(stats.sequence, [1, 2, 3, 4, 5])
})

test("AVA follows the precise call order across epoch and RFC3339 timestamps", async () => {
  const call = (id: string, start?: string) => ({
    trace_id: "trace",
    span_id: id,
    name: id,
    start_time_unix_nano: start,
  })
  const rows = nativeSpans([
    call("invalid", "not-a-time"),
    call("late", "2026-10-16T14:36:12.021429Z"),
    call("second", "1792161372021374002"),
    call("first", "1792161372021374001"),
    call("same", "2026-10-16T22:36:12.021374001+08:00"),
  ])
  const stats = await run(rows)
  assert.equal(stats.timed, 4)
  assert.deepEqual(stats.sequence, [1, 2, 3, 4])
  assert.deepEqual(
    stats.sequence.map((ref) => rows[ref - 1].id),
    ["first", "same", "second", "late"]
  )
})

test("local questions cover supported topics and refuse unknown requests", () => {
  assert.equal(localTopic("哪些调用最耗时？", "spans"), "latency")
  assert.equal(localTopic("Which steps failed?", "spans"), "errors")
  assert.equal(localTopic("トークンの使用量", "traces"), "tokens")
  assert.equal(localTopic("调用顺序", "spans"), "sequence")
  assert.equal(localTopic("what caused this?", "traces"), null)
})

test("session status, latency cohorts and follow-ups do not conflate unknown and zero", async () => {
  const rows: EvidenceRow[] = [
    { ...empty, id: "a", durationMs: 6000, startMs: 0, status: "error" },
    { ...empty, id: "b", durationMs: 92000, startMs: 10 },
    {
      ...empty,
      id: "c",
      durationMs: 1000,
      startMs: 20,
      tokens: 0,
      status: "ok",
    },
    { ...empty, id: "d", startMs: 30, status: "ok" },
    { ...empty, id: "e", durationMs: 3000, startMs: 40, status: "ok" },
  ]
  const stats = await run(rows)
  assert.equal(stats.okMean, 2000)
  assert.equal(stats.errorMean, 6000)
  assert.deepEqual(stats.recovery, [1, 3])
  assert.deepEqual(stats.compare, [1, 5, 3])
  assert.equal(stats.okMeasured, 2)
  assert.equal(stats.errorMeasured, 1)
  const scope = "session" as const
  const t = (key: string, args?: Record<string, unknown>) =>
    key + JSON.stringify(args ?? {})
  const ask = (question: string, previous?: ReturnType<typeof answerLocally>) =>
    answerLocally({ question, rows, scope, stats, previous, t })
  const failure = ask("哪一轮失败了？")
  assert.deepEqual(failure.refs, [1])
  const follow = ask("它耗时多久？", failure)
  assert.deepEqual(follow.refs, [1])
  assert.match(follow.text, /6.00s/)
  assert.equal(ask("它用了多少 Token？", failure).supported, false)
  const zero = ask("第 3 轮用了多少 Token？")
  assert.equal(zero.supported, true)
  assert.match(zero.text, /"tokens":"0"/)
  assert.deepEqual(ask("Which turn recovered after failure?").refs, [1, 3])
  assert.deepEqual(ask("3ターン目の所要時間は？").refs, [3])
  assert.deepEqual(
    ask("How long did it take?", ask("Which were slow?")).refs,
    []
  )
  assert.equal(ask("第 21 轮耗时？").supported, false)
  assert.equal(ask("[3] 的结论正确吗？").supported, false)
  assert.equal(ask("第 2 轮的状态如何？").supported, false)
  assert.equal(ask("比较第 1 轮与 [2] 的耗时").supported, false)
  assert.deepEqual(ask("第 3 轮 [3] 的状态如何？").refs, [3])
})

test("unknown status, missing times and equal starts do not establish recovery", async () => {
  const rows: EvidenceRow[] = [
    { ...empty, id: "p", startMs: 12, status: "error", durationMs: 30 },
    { ...empty, id: "q", startMs: 12, status: "ok" },
    { ...empty, id: "r", durationMs: 1 },
  ]
  const stats = await run(rows)
  assert.deepEqual(stats.recovery, [])
  assert.ok(!topics(rows, "session").includes("compare"))
  const result = answerLocally({
    question: "对比成功和失败的平均耗时",
    scope: "session",
    rows,
    stats,
    t: (k) => k,
  })
  assert.equal(result.supported, false)
  assert.deepEqual(result.refs, [])
})

test("500-call sample retains cited late rows, skills, media and previous anchors", async () => {
  const rows: EvidenceRow[] = Array.from({ length: 500 }, (_, i) => ({
    ...empty,
    id: String(i),
    startMs: i,
  }))
  rows[425].skill = "check"
  rows[426].media = ["document", "video"]
  const stats = await run(rows)
  assert.deepEqual(stats.media, [427])
  assert.deepEqual(stats.skills, [426])
  assert.equal(stats.summary.media_count, 1)
  const sample = modelRows(rows, stats, "[450] and [460]", [439])
  assert.equal(sample.length, 100)
  for (const ref of [426, 427, 439, 450, 460, 500])
    assert.ok(sample.some((r) => r.ref === ref))
  assert.ok(!topics(rows, "spans").includes("latency"))
  assert.equal(localTopic("读取了哪些技能？", "spans"), "skills")
  assert.equal(localTopic("Where was the PDF attached?", "spans"), "media")
  assert.equal(
    localTopic("Compare failed and successful calls", "spans"),
    "compare"
  )
  assert.equal(localTopic("どの呼び出しに画像がありますか？", "spans"), "media")
})

test("sparse session follow-ups keep original neighbors and measured P95", async () => {
  const rows = Array.from({ length: 500 }, (_, i) => ({
    ...empty,
    id: String(i),
    startMs: i * 20,
    durationMs: i + 1,
  }))
  const sample = modelRows(
    rows,
    await run(rows),
    "After turn 275?",
    [350],
    "session"
  )
  assert.equal(sample.length, 100)
  assert.deepEqual(
    sample.filter((r) => r.ref >= 274 && r.ref <= 351).map((r) => r.ref),
    [274, 275, 276, 349, 350, 351]
  )
  assert.ok(sample.some((r) => r.ref === 475 && r.duration_ms === 475))
})

test("type-specific media questions and causal follow-ups stay within the evidence", async () => {
  const rows: EvidenceRow[] = [
    { ...empty, id: "image", media: ["image"] },
    { ...empty, id: "audio", media: ["audio", "document"], status: "error" },
  ]
  const stats = await run(rows)
  const ask = (question: string) =>
    answerLocally({ question, rows, stats, scope: "spans", t: (key) => key })
  assert.deepEqual(ask("哪些调用有音频？").refs, [2])
  assert.deepEqual(ask("which calls contain photos?").refs, [1])
  assert.equal(ask("動画はありますか？").supported, false)
  assert.equal(ask("为什么失败了？").supported, false)
  assert.equal(ask("为什么 [2] 失败了？").supported, false)
  assert.equal(ask("调用 [1] 有 PDF 吗？").supported, false)
  assert.equal(ask("[1] のスキルは？").supported, false)
  assert.deepEqual(ask("Compare the latency of [1] and [2]").refs, [])
})
