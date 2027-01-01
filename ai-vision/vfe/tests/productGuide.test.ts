import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import { createInstance } from "i18next"
import {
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
    investigationSeen: true,
    mcpConfigSeen: true,
  }
  try {
    for (const step of [
      "investigateB",
      "investigateA",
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

test("the investigation question finds only failed tools locally in every language", async () => {
  const call = (
    callType: EvidenceRow["callType"],
    status: EvidenceRow["status"]
  ): EvidenceRow => ({
    id: "span",
    name: "retrieve_policy",
    callType,
    status,
    startMs: null,
    durationMs: null,
    tokens: null,
    model: null,
    parentId: null,
  })
  for (const language of ["en-US", "zh-CN", "ja-JP"]) {
    const translation = JSON.parse(
      readFileSync(
        new URL(`../src/i18n/locales/${language}.json`, import.meta.url),
        "utf8"
      )
    )
    const i18n = createInstance()
    await i18n.init({
      lng: language,
      resources: { [language]: { translation } },
    })
    const ask = async (rows: EvidenceRow[]) =>
      answerLocally({
        question: i18n.t("productGuide.investigationQuestion"),
        scope: "spans",
        rows,
        stats: await analyze(rows, new AbortController().signal),
        t: i18n.t,
      })
    const model = call("model", "error")
    const failed = call("tool", "error")
    const retried = call("tool", "ok")
    const answer = await ask([model, failed, retried])
    assert.deepEqual(answer.refs, [2], language)
    assert.deepEqual(answer.selection, {
      filters: { type: "tool", outcome: "error" },
      total: 1,
    })
    // The answer follows the recorded status, not the tool or its position.
    assert.deepEqual((await ask([model, retried, failed])).refs, [3], language)
    assert.deepEqual((await ask([model, retried])).refs, [], language)
  }
})
