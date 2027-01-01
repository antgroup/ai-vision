import assert from "node:assert/strict"
import test from "node:test"
import {
  avaExerciseSteps,
  guideRoute,
  guideStorageKey,
  readGuideProgress,
  saveGuideProgress,
  stripDemoTraceQueryParams,
} from "../src/components/product-guide/state.ts"
import { analyze } from "../src/components/traces/assistant/analysis.ts"
import type { EvidenceRow } from "../src/components/traces/assistant/evidence.ts"
import { answerLocally } from "../src/components/traces/assistant/local.ts"

test("guide progress is isolated by viewer, space and Agent including delimiter-like IDs", () => {
  const keys = [
    ["a:b", "c", "d"],
    ["a", "b:c", "d"],
    ["other", "c", "d"],
    ["a:b", "other", "d"],
    ["a:b", "c", "other"],
  ].map((ids) => guideStorageKey(ids[0], ids[1], ids[2]))
  assert.equal(new Set(keys).size, 5)
})
test("cross-page routes preserve the selected Agent instance and time but drop trace/task IDs", () => {
  const url = new URL(
    guideRoute(
      "/trace",
      "?agent=langfuse&agent_uuid=uuid&spaceId=space&range=7d&from=x&to=y&traceId=private&task=old&spanId=span"
    ),
    "http://localhost"
  )
  assert.equal(url.searchParams.get("agent_uuid"), "uuid")
  assert.equal(url.searchParams.get("spaceId"), "space")
  assert.equal(url.searchParams.get("from"), "x")
  assert.equal(url.searchParams.has("traceId"), false)
  assert.equal(url.searchParams.has("task"), false)
  assert.equal(url.searchParams.has("spanId"), false)
})
test("invalid or unavailable storage cannot claim completion or break the guide", () => {
  const values = new Map<string, string>()
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => values.get(key),
      setItem: (key: string, value: string) => values.set(key, value),
    },
  })
  try {
    values.set("guide", '{"step":"invalid","status":"completed"}')
    assert.equal(readGuideProgress("guide"), null)
    values.set("guide", "invalid JSON")
    assert.equal(readGuideProgress("guide"), null)
    saveGuideProgress("guide", { step: "call", status: "paused" })
    assert.deepEqual(readGuideProgress("guide"), {
      step: "call",
      status: "paused",
    })
    Object.defineProperty(globalThis, "localStorage", {
      configurable: true,
      get() {
        throw new Error("Storage disabled")
      },
    })
    assert.equal(readGuideProgress("guide"), null)
    assert.doesNotThrow(() =>
      saveGuideProgress("guide", { step: "call", status: "paused" })
    )
  } finally {
    Reflect.deleteProperty(globalThis, "localStorage")
  }
})

test("paused demo retains the exact comparison pair and evidence across reload", () => {
  const values = new Map<string, string>()
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => values.get(key),
      setItem: (key: string, value: string) => values.set(key, value),
    },
  })
  const demo = {
    traceId: "a".repeat(32),
    comparisonTraceId: "b".repeat(32),
    ruleUuid: "tool-success",
    evidenceSpanId: "c".repeat(16),
    mcpConfigSeen: true,
  }
  try {
    for (const step of [
      "mcpImport",
      "compare",
      "compareCalls",
      "compareEvidence",
    ] as const) {
      saveGuideProgress("demo", { step, status: "paused", demo })
      assert.deepEqual(readGuideProgress("demo"), {
        step,
        status: "paused",
        demo,
      })
    }
    for (const invalid of [
      { ...demo, comparisonTraceId: demo.traceId },
      { ...demo, comparisonTraceId: "not-a-trace" },
      { ...demo, evidenceSpanId: "bad-span" },
    ]) {
      values.set(
        "demo",
        JSON.stringify({
          step: "compareEvidence",
          status: "completed",
          demo: invalid,
        })
      )
      assert.equal(readGuideProgress("demo"), null)
    }
    const legacyDemo = {
      traceId: demo.traceId,
      ruleUuid: demo.ruleUuid,
      evidenceSpanId: demo.evidenceSpanId,
      mcpConfigSeen: demo.mcpConfigSeen,
    }
    saveGuideProgress("demo", {
      step: "evidence",
      status: "paused",
      demo: legacyDemo,
    })
    assert.deepEqual(readGuideProgress("demo")?.demo, legacyDemo)

    const enrichedDemo = {
      ...demo,
      subagentTraceId: "d".repeat(32),
      subagentSpanId: "e".repeat(16),
      skillTraceId: "c".repeat(32),
      skillSpanId: "b".repeat(16),
      unknownUsageTraceId: "f".repeat(32),
      unknownUsageSpanId: "1".repeat(16),
      costScene: "demo-0123456789ab",
      qualityUrl: "/badcase?view=overview&job=job-a&task=task-a",
    }
    for (const step of [
      ...avaExerciseSteps,
      "qualityBoard",
      "assistantTotals",
      "assistantDrivers",
      "assistantGrowth",
      "assistantSavings",
      "assistantDone",
      "subagentBranch",
      "subagentApproval",
      "subagentPreviews",
      "skillShortfall",
      "unknownUsage",
    ] as const) {
      saveGuideProgress("demo", { step, status: "paused", demo: enrichedDemo })
      assert.deepEqual(readGuideProgress("demo"), {
        step,
        status: "paused",
        demo: enrichedDemo,
      })
    }
    for (const invalid of [
      { ...enrichedDemo, subagentTraceId: "bad-trace" },
      { ...enrichedDemo, subagentSpanId: "bad-span" },
      { ...enrichedDemo, skillTraceId: "bad-trace" },
      { ...enrichedDemo, skillSpanId: "bad-span" },
      { ...enrichedDemo, unknownUsageTraceId: "bad-trace" },
      { ...enrichedDemo, unknownUsageSpanId: "bad-span" },
      { ...enrichedDemo, costScene: "   " },
      { ...enrichedDemo, qualityUrl: "https://example.invalid/badcase" },
    ]) {
      values.set(
        "demo",
        JSON.stringify({
          step: "qualityBoard",
          status: "paused",
          demo: invalid,
        })
      )
      assert.equal(readGuideProgress("demo"), null)
    }
  } finally {
    Reflect.deleteProperty(globalThis, "localStorage")
  }
})

test("cross-page routes drop demo scene and assistant query flags", () => {
  const url = new URL(
    guideRoute(
      "/dashboard",
      "?spaceId=space&agent=langfuse&agent_uuid=uuid&range=24h&scene=demo-0123456789ab&demo_cost_scene=demo-0123456789ab&demo_assistant=cost&demo_scene=assistant-1"
    ),
    "http://localhost"
  )
  assert.equal(url.searchParams.get("spaceId"), "space")
  assert.equal(url.searchParams.get("agent_uuid"), "uuid")
  assert.equal(url.searchParams.get("range"), "24h")
  assert.equal(url.searchParams.has("scene"), false)
  assert.equal(url.searchParams.has("demo_cost_scene"), false)
  assert.equal(url.searchParams.has("demo_assistant"), false)
  assert.equal(url.searchParams.has("demo_scene"), false)
})

test("stripDemoTraceQueryParams removes demo-owned scene and flags while preserving user filters", () => {
  const demoOwned = new URLSearchParams(
    "spaceId=space&agent=langfuse&agent_uuid=other&range=24h&scene=demo-0123456789ab&demo_cost_scene=demo-0123456789ab&demo_assistant=cost&demo_scene=assistant-1&env=prod"
  )
  stripDemoTraceQueryParams(demoOwned)
  assert.equal(demoOwned.has("scene"), false)
  assert.equal(demoOwned.has("demo_cost_scene"), false)
  assert.equal(demoOwned.has("demo_assistant"), false)
  assert.equal(demoOwned.has("demo_scene"), false)
  assert.equal(demoOwned.get("env"), "prod")

  const userScene = new URLSearchParams(
    "spaceId=space&agent=langfuse&agent_uuid=other&range=24h&scene=checkout&demo_cost_scene=demo-0123456789ab&demo_assistant=cost"
  )
  stripDemoTraceQueryParams(userScene)
  assert.equal(userScene.get("scene"), "checkout")
  assert.equal(userScene.has("demo_cost_scene"), false)
  assert.equal(userScene.has("demo_assistant"), false)
})

test("AVA local tool-failure exercise queries cite only failed tool calls across all locales and reflect fixture changes", async () => {
  const t = (key: string, values?: Record<string, unknown>) =>
    values ? `${key}:${JSON.stringify(values)}` : key
  const traceBRows: EvidenceRow[] = [
    {
      id: "1111111111111111",
      name: "Policy lookup",
      parentId: null,
      status: "ok",
      callType: "other",
      durationMs: 5200,
      tokens: null,
      model: null,
      startMs: 0,
    },
    {
      id: "2222222222222222",
      name: "ChatOpenAI",
      parentId: "1111111111111111",
      status: "ok",
      callType: "model",
      durationMs: 900,
      tokens: 1120,
      model: "gpt-4o-mini",
      startMs: 0,
    },
    {
      id: "3333333333333333",
      name: "retrieve_policy",
      parentId: "1111111111111111",
      status: "error",
      callType: "tool",
      durationMs: 3200,
      tokens: null,
      model: null,
      startMs: 1000,
      tool: "storage_policy.retrieve_policy",
      mcp: "storage_policy",
    },
    {
      id: "3444444444444444",
      name: "retrieve_policy",
      parentId: "1111111111111111",
      status: "ok",
      callType: "tool",
      durationMs: 600,
      tokens: null,
      model: null,
      startMs: 4300,
      tool: "storage_policy.retrieve_policy",
      mcp: "storage_policy",
    },
  ]
  const traceARows: EvidenceRow[] = [
    {
      id: "4444444444444444",
      name: "Policy lookup (healthy)",
      parentId: null,
      status: "ok",
      callType: "other",
      durationMs: 1400,
      tokens: null,
      model: null,
      startMs: 0,
    },
    {
      id: "6666666666666666",
      name: "retrieve_policy",
      parentId: "4444444444444444",
      status: "ok",
      callType: "tool",
      durationMs: 500,
      tokens: null,
      model: null,
      startMs: 750,
      tool: "storage_policy.retrieve_policy",
      mcp: "storage_policy",
    },
  ]
  const signal = new AbortController().signal
  const statsB = await analyze(traceBRows, signal)
  const statsA = await analyze(traceARows, signal)
  for (const question of [
    "Which tools failed?",
    "哪些工具失败了？",
    "失敗したツールはどれですか？",
  ]) {
    const answerB = answerLocally({
      question,
      scope: "spans",
      rows: traceBRows,
      stats: statsB,
      t,
    })
    assert.equal(answerB.topic, "errors")
    assert.equal(answerB.model, undefined)
    assert.deepEqual(answerB.refs, [3])
    assert.deepEqual(answerB.selection, {
      filters: { type: "tool", outcome: "error" },
      total: 1,
    })

    const answerA = answerLocally({
      question,
      scope: "spans",
      rows: traceARows,
      stats: statsA,
      t,
    })
    assert.equal(answerA.topic, "errors")
    assert.equal(answerA.model, undefined)
    assert.deepEqual(answerA.refs, [])
    assert.deepEqual(answerA.selection, {
      filters: { type: "tool", outcome: "error" },
      total: 0,
    })
  }

  const changedTraceARows: EvidenceRow[] = [
    ...traceARows.slice(0, 1),
    {
      ...traceARows[1],
      id: "7777777777777777",
      name: "billing_lookup",
      status: "error",
      tool: "billing_lookup",
    },
  ]
  const changedStatsA = await analyze(changedTraceARows, signal)
  const changedAnswerA = answerLocally({
    question: "Which tools failed?",
    scope: "spans",
    rows: changedTraceARows,
    stats: changedStatsA,
    t,
  })
  assert.deepEqual(changedAnswerA.refs, [2])
  assert.equal(changedAnswerA.selection?.total, 1)
})
