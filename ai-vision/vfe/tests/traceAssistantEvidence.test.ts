import assert from "node:assert/strict"
import test from "node:test"
import type {
  LangfuseObservation,
  LangfuseTrace,
} from "../src/agents/types/langfuse.ts"
import { projectSpanMessages } from "../src/components/traces-otel/spanMessageProjection.ts"
import { getLegacyTraceDetailUsageSummary } from "../src/components/traces-otel/traceUsage.ts"
import { analyze } from "../src/components/traces/assistant/analysis.ts"
import {
  langfuseSpans,
  langfuseTraces,
  nativeSpans,
  nativeTraces,
  observationAttributes,
} from "../src/components/traces/assistant/evidence.ts"
import { nativeUiHarness } from "./nativeUiHarness.ts"

const signals = nativeUiHarness({
  "./evidence": { nativeSpans, langfuseSpans, observationAttributes },
  "@/components/traces-otel/spanMessageProjection": { projectSpanMessages },
}).load<typeof import("../src/components/traces/assistant/signals.ts")>(
  "components/traces/assistant/signals.ts"
)

test("trace rows keep page order, zero, and unknown totals without promoting subtotals", () => {
  const rows = nativeTraces([
    {
      trace_id: "second",
      status_code: 2,
      usage: { total: null },
      "attributes.gen_ai.usage.total_tokens": 999,
      "attributes.gen_ai.request.model": "first-request-only",
      "attributes.gen_ai.input.messages": "private",
      reportedUsage: {
        total: { reportedCalls: 1, value: 42 },
        input: { reportedCalls: 1, value: 42 },
        output: { reportedCalls: 0, value: null },
      },
    },
    {
      trace_id: "first",
      status_code: 0,
      start_time_unix_nano: "1790000000000000000",
      end_time_unix_nano: "1790000000000000099",
      usage: { total: 0 },
    },
  ])
  assert.deepEqual(rows[0], {
    id: "second",
    name: "",
    parentId: null,
    status: "error",
    durationMs: null,
    tokens: null,
    model: null,
    startMs: null,
  })
  assert.equal(rows[1].id, "first")
  assert.equal(rows[1].tokens, 0)
  assert.equal(rows[1].durationMs, 0.000099)
  assert.equal(rows[1].status, "unknown")
})

test("native calls sort by time, retain source identities and exclude raw payloads", () => {
  const common = { name: "chat custom", trace_id: "trace" }
  const spans = [
    {
      ...common,
      span_id: "missing",
      attributes: { "gen_ai.usage.input_tokens": 42 },
    },
    {
      ...common,
      span_id: "child",
      parent_span_id: "root",
      start_time_unix_nano: "1790000000001000000",
      duration_nano: "250000",
      status: { code: "OK", message: "private" },
      attributes: {
        "gen_ai.response.model": "served",
        "gen_ai.request.model": "requested",
        "gen_ai.input.messages": "private",
        "gen_ai.usage.total_tokens": 99,
        "aivision.normalization.sources": {
          "gen_ai.usage.total_tokens": "llm.token_count.total",
        },
        "llm.token_count.total": 0,
        "langfuse.observation.level": "ERROR",
      },
    },
    {
      ...common,
      span_id: "root",
      parent_span_id: "0000000000000000",
      status_code: 1,
      start_time_unix_nano: "1790000000000000000",
    },
  ]
  const before = structuredClone(spans)
  const [root, child, missing] = nativeSpans(spans)
  assert.deepEqual(spans, before)
  assert.equal(root.parentId, null)
  assert.equal(root.status, "ok")
  assert.deepEqual(child, {
    id: "child",
    name: "chat custom",
    callType: "unknown",
    parentId: "root",
    status: "error",
    durationMs: 0.25,
    tokens: 0,
    model: "served",
    startMs: 1790000000001,
  })
  assert.equal(missing.startMs, null)
  assert.equal(missing.tokens, null)
})

test("native runs use precise tool intervals, resolved outcomes and unmasked service identity", async () => {
  const root = {
    trace_id: "trace",
    span_id: "root",
    name: "wrapper",
    attributes: { "gen_ai.span.kind": "TOOL", "gen_ai.tool.name": "wrapper" },
    start_time_unix_nano: "1792161372021374000",
    duration_nano: 1000,
  }
  const call = (n: number) => ({
    ...root,
    span_id: "tool-" + n,
    parent_span_id: "root",
    start_time_unix_nano: String(1792161372021374000n + BigInt(n)),
    duration_nano: 1,
    resource: { "service.name": "lookup", private: "private" },
    attributes: {
      "gen_ai.operation.name": "execute_tool",
      "gen_ai.tool.name": "search",
      "code.tool.exit_code": n === 3 ? 0 : 1,
      "service.name": "fallback",
    },
    status_code: 1,
  })
  const spans = [call(3), call(2), root, call(1)]
  const rows = signals.nativeSpans(spans)
  assert.deepEqual(
    rows.map((row) => row.id),
    ["root", "tool-1", "tool-2", "tool-3"]
  )
  assert.equal(rows[1].startMs, rows[2].startMs)
  assert.equal(rows[1].service, "lookup")
  assert.doesNotMatch(JSON.stringify(rows), /private/)
  const runs = async (items: typeof rows) =>
    (await analyze(items, new AbortController().signal)).toolFailureRuns
  // The enclosing tool has its own interval and does not shift the child positions.
  assert.deepEqual(await runs(rows), [
    { first: 1, refs: [2, 3], successRef: 4 },
  ])
  const overlapping = nativeSpans([
    root,
    { ...call(1), duration_nano: 2 },
    call(2),
  ])
  assert.deepEqual(await runs(overlapping), [])
  const fallback = nativeSpans([root, { ...call(1), resource: {} }, call(2)])
  assert.equal(fallback[1].service, "fallback")
  assert.deepEqual(await runs(fallback), [])
  const masked = signals.nativeSpans(spans, true)
  assert.doesNotMatch(JSON.stringify(masked), /lookup|fallback|search/)
  assert.deepEqual(await runs(masked), [])
})

test("Langfuse tool runs respect resource attributes, unresolved parents and masking", async () => {
  const observation = (n: number): LangfuseObservation => ({
    id: n ? "tool-" + n : "root",
    name: "search",
    type: n ? "TOOL" : "SPAN",
    parentObservationId: n ? "root" : null,
    startTime: "2026-01-01T00:00:0" + n + "Z",
    endTime: null,
    latency: 0.5,
    level: n && n < 3 ? "ERROR" : "DEFAULT",
    statusCode: n === 3 ? "OK" : null,
    metadata: { resourceAttributes: { "service.name": "catalog" } },
    input: null,
    output: null,
    usage: null,
    totalCost: null,
    model: null,
  })
  const calls = [observation(0), observation(1), observation(2), observation(3)]
  const runs = async (items: LangfuseObservation[], masked = false) =>
    (
      await analyze(
        signals.langfuseSpans(items, masked),
        new AbortController().signal
      )
    ).toolFailureRuns
  assert.deepEqual(await runs(calls), [
    { first: 1, refs: [2, 3], successRef: 4 },
  ])
  assert.deepEqual(await runs(calls, true), [])
  assert.equal(langfuseSpans(calls, true)[1].service, undefined)
  // The reported latency rounds to zero even though the end crosses call 2.
  const overlap = {
    ...calls[1],
    latency: 0,
    endTime: "2026-01-01T00:00:02.000000001Z",
  }
  assert.deepEqual(await runs([calls[0], overlap, calls[2]]), [])
  calls[2].parentMissing = true
  assert.deepEqual(await runs(calls), [])
  calls[2].parentMissing = false
  calls[2].metadata = { attributes: { "service.name": "other" } }
  assert.deepEqual(await runs(calls), [])
})

test("native model groups retain the same calls, tokens and errors as the ranking across SDKs", async () => {
  const items = [
    {
      "openinference.span.kind": "LLM",
      "llm.model_name": "oi-model",
      "gen_ai.usage.total_tokens": 235,
    },
    {
      "langfuse.observation.type": "GENERATION",
      "langfuse.observation.model.name": " lf-model ",
      "llm.model_name": "secondary",
      "gen_ai.usage.total_tokens": 70,
    },
    {
      "gen_ai.operation.name": "chat",
      "gen_ai.response.model": "served",
      "gen_ai.request.model": "requested",
      "llm.model_name": "other",
      "gen_ai.usage.total_tokens": 10,
    },
  ].map((attributes, i) => ({
    trace_id: "trace",
    span_id: String(i + 1),
    name: "model",
    status_code: i ? 1 : 2,
    attributes,
  }))
  const rows = nativeSpans(items)
  const stats = await analyze(rows, new AbortController().signal)
  assert.deepEqual(stats.byType.model.tokens, [1, 2, 3])
  assert.deepEqual(
    stats.groups.map((group) => [group.label, group.tokenSum, group.errorRefs]),
    [
      ["oi-model", 235, [1]],
      ["lf-model", 70, []],
      ["served", 10, []],
    ]
  )
  assert.deepEqual(
    nativeSpans(items, true).map((row) => row.model),
    [null, null, "served"]
  )
})

test("SDK model names cannot promote untyped spans or replace a reported request model", () => {
  const sdk = { "llm.model_name": "sdk" }
  const rows = nativeSpans(
    [
      sdk,
      { ...sdk, "gen_ai.operation.name": "execute_tool" },
      {
        ...sdk,
        "gen_ai.operation.name": "chat",
        "gen_ai.response.model": "unknown",
        "gen_ai.request.model": "requested",
      },
      {
        ...sdk,
        "gen_ai.operation.name": "embedding",
        "gen_ai.response.model": "unknown",
        "langfuse.observation.model.name": "unknown",
      },
    ].map((attributes, i) => ({
      name: "chat",
      trace_id: "trace",
      span_id: String(i + 1),
      attributes,
    }))
  )
  assert.deepEqual(
    rows.map((row) => [row.callType, row.model]),
    [
      ["unknown", null],
      ["tool", null],
      ["model", "requested"],
      ["model", "sdk"],
    ]
  )
})

test("model-backed decisions contribute named calls and errors without promoting policy decisions or rollups", async () => {
  const decision = {
    "agentic.decision.type": "model_routing",
    "agentic.decision.model": "router-a",
    "gen_ai.span.kind": "DECISION",
    "gen_ai.usage.total_tokens": 235,
  }
  const items = [
    decision,
    {
      "agentic.decision.type": "tool_approval",
      "llm.model_name": "judge",
      "gen_ai.usage.input_tokens": 0,
    },
    { ...decision, "agentic.decision.type": "policy" },
    { ...decision, "agentic.decision.model": " " },
    { ...decision, "gen_ai.usage.total_tokens": undefined },
    { ...decision, "gen_ai.operation.name": "invoke_agent" },
    { ...decision, "gen_ai.operation.name": "execute_tool" },
  ].map((attributes, i) => ({
    trace_id: "trace",
    span_id: String(i + 1),
    name: "decision",
    status_code: i ? 1 : 2,
    attributes,
  }))
  const rows = signals.nativeSpans(items)
  const stats = await analyze(rows, new AbortController().signal)
  assert.deepEqual(
    rows.filter((r) => r.callType === "model").map((r) => [r.model, r.tokens]),
    [
      ["router-a", 235],
      ["judge", null],
    ]
  )
  assert.equal(stats.byType.model.total, 2)
  assert.deepEqual(stats.byType.model.errors, [1])
  assert.equal(stats.byType.tool.total, 1)
  assert.deepEqual(
    stats.groups
      .filter((g) => g.kind === "model")
      .map((g) => [g.label, g.tokenSum]),
    [
      ["router-a", 235],
      ["judge", null],
    ]
  )
  const summary = getLegacyTraceDetailUsageSummary(items)
  assert.equal(summary.modelCalls, 2)
  assert.equal(summary.knownSubtotal, 235)
})

test("structured tool failures override OK locally, without interpreting model content or masked IO", () => {
  const call = { trace_id: "trace", name: "lookup", status_code: 1 }
  const failed = { status: "error", error: "private" }
  const [tool, sdk, model, prose, untyped] = signals.nativeSpans([
    {
      ...call,
      span_id: "tool",
      attributes: {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.call.result": JSON.stringify(failed),
      },
    },
    {
      ...call,
      span_id: "sdk",
      attributes: { "openinference.span.kind": "TOOL", "output.value": failed },
    },
    {
      ...call,
      span_id: "model",
      attributes: { "gen_ai.operation.name": "chat", "output.value": failed },
    },
    {
      ...call,
      span_id: "prose",
      attributes: { "gen_ai.tool.call.result": "An error occurred" },
    },
    {
      ...call,
      span_id: "untyped",
      name: "failed tool",
      attributes: { "output.value": failed },
    },
  ])
  const rows = [tool, sdk, model, prose, untyped]
  assert.deepEqual(
    rows.map((r) => [r.callType, r.status]),
    [
      ["tool", "error"],
      ["tool", "error"],
      ["model", "ok"],
      ["tool", "ok"],
      ["unknown", "ok"],
    ]
  )
  assert.doesNotMatch(JSON.stringify(rows), /private|occurred/)
  const [masked] = signals.nativeSpans(
    [
      {
        ...call,
        span_id: "masked",
        attributes: {
          "gen_ai.span.kind": "TOOL",
          get "gen_ai.tool.call.result"() {
            throw new Error("masked result read")
          },
        },
      },
    ],
    true
  )
  assert.equal(masked.status, "ok")
})

test("Langfuse list does not infer success or turn missing latency and usage into zeros", () => {
  const trace = {
    id: "trace",
    name: null,
    timestamp: "invalid",
    latency: -1,
    input: "private",
    metadata: { secret: "private" },
  } as LangfuseTrace
  const [unknown, measured] = langfuseTraces([
    trace,
    { ...trace, id: "measured", latency: 0.25, usageDetails: { total: 0 } },
  ])
  assert.equal(unknown.durationMs, null)
  assert.equal(unknown.tokens, null)
  assert.equal(unknown.status, "unknown")
  assert.equal(unknown.startMs, null)
  assert.equal(measured.durationMs, 250)
  assert.equal(measured.tokens, 0)
  assert.ok(!JSON.stringify(unknown).includes("private"))
})

test("session summaries keep measured zero and can omit name, latency and IO", () => {
  const [first, second] = langfuseTraces([
    { id: "a", timestamp: "2026-03-01T09:00:00Z", totalTokens: 0 },
    { id: "b", timestamp: "2026-03-01T09:01:30Z", inputTokens: 8 },
  ])
  assert.equal(first.name, "")
  assert.equal(first.tokens, 0)
  assert.equal(first.durationMs, null)
  assert.equal(second.tokens, null)
  assert.equal(second.startMs! - first.startMs!, 90_000)
})

test("Langfuse calls retain submillisecond order, parent IDs and explicit totals", () => {
  const item: LangfuseObservation = {
    id: "parent",
    parentObservationId: null,
    name: null,
    type: "GENERATION",
    startTime: "2026-01-01T00:00:00Z",
    endTime: "2026-01-01T00:00:00.500Z",
    model: "model",
    input: "private",
    output: "private",
    metadata: {},
    level: "DEFAULT",
    latency: null,
    usage: { unit: "TOKENS", total: 0 },
    totalCost: null,
  }
  const parent = { ...item, usageDetails: {} }
  const child = {
    ...item,
    id: "child",
    parentObservationId: item.id,
    startTime: "2026-01-01T00:00:00.000000001Z",
    level: "ERROR",
    usageDetails: { total: 0 },
    latency: 0,
  }
  const [first, second] = langfuseSpans([child, parent])
  assert.deepEqual([first.id, second.id], ["parent", "child"])
  assert.equal(first.status, "unknown")
  assert.equal(first.tokens, null)
  assert.equal(first.durationMs, 500)
  assert.equal(second.parentId, first.id)
  assert.equal(second.status, "error")
  assert.equal(second.durationMs, 0)
  assert.equal(second.tokens, 0)
  assert.ok(!JSON.stringify(second).includes("private"))
})

const load = {
  "gen_ai.operation.name": "execute_tool",
  "gen_ai.tool.name": "load_skill",
  "gen_ai.skill.name": "code-review",
}

test("a Skill's structured failure overrides OK without leaking output or interpreting unrelated JSON", () => {
  const span = {
    name: "load_skill",
    trace_id: "trace",
    status: { code: "OK", message: "" },
  }
  const failure = {
    "agentic.skill.output": '{"isError":true,"message":"private"}',
  }
  const items = [
    { ...span, span_id: "load", attributes: { ...load, ...failure } },
    { ...span, span_id: "untyped", attributes: failure },
    {
      ...span,
      span_id: "model",
      attributes: { "gen_ai.operation.name": "chat", ...failure },
    },
    {
      ...span,
      span_id: "reported",
      attributes: {
        ...load,
        ...failure,
        "gen_ai.tool.call.result": { isError: false },
      },
    },
  ]
  const rows = signals.nativeSpans(items)
  assert.equal(rows[0].skill, "code-review")
  assert.deepEqual(
    rows.map((row) => row.status),
    ["error", "ok", "ok", "ok"]
  )
  assert.doesNotMatch(JSON.stringify(rows), /isError|private/)
  const [masked] = signals.nativeSpans(
    [
      {
        ...span,
        span_id: "masked",
        attributes: {
          ...load,
          get "agentic.skill.output"() {
            throw new Error("masked Skill output read")
          },
        },
      },
    ],
    true
  )
  assert.equal(masked.status, "ok")
  assert.equal(masked.skill, undefined)
})

test("failed SKILL.md reads are failed tool calls without counting as Skill loads", async () => {
  const path = "/private/skills/code-review/SKILL.md"
  const items = [
    {
      "gen_ai.tool.name": "exec_command",
      "gen_ai.tool.call.arguments": JSON.stringify({ cmd: `cat ${path}` }),
      "gen_ai.tool.call.result": "Exit code: 1\nOutput:\nprivate",
    },
    {
      "gen_ai.tool.name": "read_file",
      "gen_ai.tool.call.arguments": JSON.stringify({ path }),
      "output.value": {
        type: "tool",
        data: { status: "error", content: "private" },
      },
    },
  ].map((attrs, i) => ({
    name: attrs["gen_ai.tool.name"],
    trace_id: "trace",
    span_id: String(i + 1),
    status: { code: "OK", message: "" },
    attributes: { ...attrs, "gen_ai.span.kind": "TOOL" },
  }))
  const rows = signals.nativeSpans(items)
  const stats = await analyze(rows, new AbortController().signal)
  assert.deepEqual(stats.byType.tool.errors, [1, 2])
  assert.equal(stats.byType.tool.total, 2)
  assert.equal(stats.summary.skill_count, 0)
  assert.doesNotMatch(JSON.stringify(rows), /private|code-review|SKILL.md/)
  assert.ok(
    signals.nativeSpans(items, true).every((row) => row.status === "ok")
  )
  const [success] = signals.nativeSpans([
    {
      ...items[0],
      attributes: {
        ...items[0].attributes,
        "gen_ai.tool.call.result":
          "Exit code: 0\nOutput:\nExit code: 1\nOutput:\nprivate",
      },
    },
  ])
  assert.equal(success.status, "ok")
  assert.equal(success.skill, "code-review")
})

test("Skill evidence merges linked reads, excludes unconfirmed reads, related files and unsafe labels", () => {
  const span = { name: "load_skill", trace_id: "trace" }
  const reader = {
    "gen_ai.span.kind": "TOOL",
    "gen_ai.tool.name": "read_file",
    "gen_ai.tool.call.arguments":
      '{"path":"/private/skills/code-review/SKILL.md"}',
  }
  const items = [
    {
      ...span,
      span_id: "load",
      attributes: load,
      links: [{ trace_id: "trace", span_id: "owner-read" }],
    },
    { ...span, span_id: "owner-read", status_code: 1, attributes: reader },
    {
      ...span,
      span_id: "subcall",
      parent_span_id: "load",
      attributes: {
        ...reader,
        "gen_ai.tool.call.arguments": '{"path":"/skills/.system/qa/SKILL.md"}',
        "code.tool.exit_code": 0,
      },
    },
    { ...span, span_id: "failed", status_code: 2, attributes: reader },
    { ...span, span_id: "unconfirmed", attributes: reader },
    {
      ...span,
      span_id: "writer",
      status_code: 1,
      attributes: { ...reader, "gen_ai.tool.name": "write_file" },
    },
    {
      ...span,
      span_id: "related",
      status_code: 1,
      attributes: {
        ...reader,
        "gen_ai.skill.name": "code-review",
        "gen_ai.tool.call.arguments":
          '{"path":"/skills/code-review/notes.txt"}',
      },
    },
    {
      ...span,
      span_id: "invalid",
      attributes: {
        ...load,
        "gen_ai.skill.name": "https://private.invalid/archive",
      },
    },
    { ...span, span_id: "name-only" },
  ]
  const before = structuredClone(items)
  const rows = signals.nativeSpans(items)
  assert.deepEqual(
    rows.filter((row) => row.skill).map(({ id, skill }) => [id, skill]),
    [
      ["load", "code-review"],
      ["subcall", "qa"],
    ]
  )
  assert.deepEqual(items, before)
  assert.ok(!JSON.stringify(rows).includes("private"))
})

const image = {
  type: "image_url",
  image_url: { url: "https://private.invalid/a?key=secret" },
}
const audio = {
  type: "input_audio",
  input_audio: { format: "wav", data: "AAAA" },
}
const document = { type: "file", mime_type: "application/pdf", data: "AAAA" }

test("Nemo Relay envelopes and flattened OpenInference messages expose only recorded media kinds", () => {
  const span = { name: "chat", trace_id: "trace" }
  const relay = {
    "nemo_relay.scope_type": "llm",
    "openinference.span.kind": "LLM",
    "input.value": JSON.stringify({
      headers: { authorization: "private" },
      content: {
        messages: [
          {
            role: "user",
            content: [
              {
                type: "image_url",
                image_url: { url: "data:image/png;base64,iVBORw0KGgo=" },
              },
            ],
          },
        ],
      },
    }),
  }
  const items = [
    { ...span, span_id: "relay", attributes: relay },
    {
      ...span,
      span_id: "other",
      attributes: { ...relay, "nemo_relay.scope_type": "function" },
    },
    {
      ...span,
      span_id: "oi",
      attributes: {
        "openinference.span.kind": "LLM",
        "llm.input_messages.0.message.role": "user",
        "llm.input_messages.0.message.content": [image, audio],
        "llm.input_messages.1.message.role": "system",
        "llm.input_messages.1.message.content": [document],
      },
    },
  ]
  const rows = signals.nativeSpans(items)
  assert.deepEqual(
    rows.map((row) => row.media),
    [["image"], undefined, ["image", "audio"]]
  )
  assert.doesNotMatch(JSON.stringify(rows), /private|iVBOR|secret|AAAA/)
  assert.ok(signals.nativeSpans(items, true).every((row) => !row.media))
})

test("declared message attachments count once alongside plain text and exclude unrelated content", () => {
  const file = { name: "private.pdf", url: "https://private.invalid/download" }
  const messages = [
    { role: "user", content: "read this", attachments: [file, file] },
    { role: "system", content: "example", attachments: [image] },
    { role: "tool", content: { example: { attachments: [audio] } } },
  ]
  const items = [
    {
      trace_id: "trace",
      span_id: "chat",
      name: "chat",
      attributes: { "gen_ai.input.messages": messages },
    },
  ]
  const [row] = signals.nativeSpans(items)
  assert.deepEqual(row.media, ["document"])
  assert.doesNotMatch(JSON.stringify(row), /private|AAAA|secret/)
  assert.equal(signals.nativeSpans(items, true)[0].media, undefined)
})

test("media evidence follows original IO, deduplicates history per call and never includes attachment payloads", () => {
  const history = Array.from({ length: 200 }, () => ({
    role: "user",
    content: [image, { type: "text", text: "private" }],
  }))
  const attrs = {
    "gen_ai.input.messages": [document],
    "aivision.normalization.sources": {
      "gen_ai.input.messages": "input.value",
    },
    "input.value": JSON.stringify({
      messages: [...history, { role: "user", parts: [audio, image] }],
    }),
    "gen_ai.output.messages": [
      {
        role: "assistant",
        content: [
          { type: "video_url", video_url: "https://private.invalid/movie" },
          document,
        ],
        tool_calls: [{ type: "function", arguments: "private" }],
      },
    ],
  }
  const items = [
    { span_id: "parent", name: "agent", trace_id: "t" },
    {
      span_id: "chat",
      name: "chat",
      trace_id: "t",
      parent_span_id: "parent",
      attributes: attrs,
    },
  ]
  const [parent, child] = signals.nativeSpans(items)
  assert.equal(parent.media, undefined)
  assert.deepEqual(child.media, ["image", "audio", "video", "document"])
  assert.doesNotMatch(JSON.stringify(child), /private|secret|AAAA/)
  assert.deepEqual(signals.nativeSpans(items, true), nativeSpans(items))
})

test("does not promote URLs in text, system examples, rejected media or nested tool payloads", () => {
  const [row] = signals.nativeSpans([
    {
      span_id: "chat",
      name: "analyze image",
      trace_id: "trace",
      attributes: {
        "gen_ai.input.messages": [
          { role: "system", content: [image] },
          { role: "user", content: "https://private.invalid/file.pdf" },
          { role: "assistant", content: JSON.stringify([audio]) },
          {
            role: "user",
            content: [
              { type: "input_image", image_url: "[REDACTED]" },
              { type: "file", mimeType: "image/png", data: "" },
              { type: "audio_url", audio_url: "@@@langfuseMedia:private@@@" },
              { type: "image_url", image_url: "data:image/png;base64,!" },
              { type: "aivision_media_error", reason: "budget" },
            ],
          },
        ],
        "gen_ai.tool.call.result": {
          example: { messages: [{ role: "user", content: [document] }] },
        },
      },
    },
  ])
  assert.equal(row.media, undefined)
})

test("Langfuse tool evidence respects observation types, source status and masking", () => {
  const item: LangfuseObservation = {
    id: "load",
    type: "TOOL",
    parentObservationId: null,
    name: "load_skill",
    startTime: "2026-01-01T00:00:00Z",
    endTime: null,
    input: { path: "/private/skills/other/SKILL.md" },
    output: { exit_code: 0 },
    metadata: { attributes: load },
    level: "DEFAULT",
    model: null,
    latency: null,
    totalCost: null,
    usage: null,
  }
  const read = { ...item, id: "read", name: "read_file", metadata: {} }
  const script = {
    ...read,
    id: "script",
    name: "bash",
    input: { cmd: "cat /private/skills/check/SKILL.md" },
  }
  const generation = {
    ...item,
    id: "chat",
    type: "GENERATION",
    input: [{ role: "user", content: [image] }],
    output: {
      lc: 1,
      type: "constructor",
      id: ["langchain_core", "messages", "ToolMessage"],
      kwargs: { content: [audio, document] },
    },
  }
  const items = [
    item,
    read,
    { ...read, id: "failed", level: "ERROR" },
    generation,
    script,
    { ...script, id: "quoted", name: "send_message" },
  ]
  const rows = signals.langfuseSpans(items)
  assert.equal(rows[0].callType, "tool")
  assert.equal(rows[3].callType, "model")
  const failed = {
    ...item,
    statusCode: "OK",
    output: { status: "error", message: "private" },
  }
  const results = signals.langfuseSpans([
    failed,
    { ...failed, id: "nested", type: "SPAN" },
    { ...failed, id: "model", type: "GENERATION" },
  ])
  assert.deepEqual(
    results.map((r) => [r.callType, r.status]),
    [
      ["tool", "error"],
      ["tool", "error"],
      ["model", "ok"],
    ]
  )
  assert.doesNotMatch(JSON.stringify(results), /private/)
  const generic = {
    ...failed,
    type: "SPAN",
    output: { isError: true, message: "private" },
  }
  const flat = { "attributes.gen_ai.operation.name": "execute_tool" }
  const nested = { "openinference.span.kind": "TOOL" }
  const sdk = signals.langfuseSpans([
    { ...generic, id: "flat", metadata: flat },
    { ...generic, id: "oi", metadata: { attributes: nested } },
    {
      ...generic,
      id: "serialized",
      metadata: JSON.stringify({ attributes: JSON.stringify(nested) }),
    },
    {
      ...generic,
      id: "override",
      metadata: { ...flat, attributes: { "gen_ai.operation.name": "chat" } },
    },
  ])
  assert.deepEqual(
    sdk.map(({ callType, status }) => [callType, status]),
    [
      ["tool", "error"],
      ["tool", "error"],
      ["tool", "error"],
      ["model", "ok"],
    ]
  )
  assert.doesNotMatch(
    JSON.stringify(sdk),
    /isError|private|attributes|execute_tool/
  )
  assert.deepEqual(
    rows.map((row) => row.skill),
    ["code-review", "other", undefined, undefined, "check", undefined]
  )
  assert.deepEqual(rows[3].media, ["image", "audio", "document"])
  assert.doesNotMatch(JSON.stringify(rows), /private|secret|AAAA/)
  const masked = {
    ...generation,
    get input() {
      throw new Error("masked input read")
    },
    get output() {
      throw new Error("masked output read")
    },
    get metadata() {
      throw new Error("masked metadata read")
    },
  }
  assert.deepEqual(
    signals.langfuseSpans([masked], true),
    langfuseSpans([generation])
  )
  const [hidden] = signals.langfuseSpans(
    [
      {
        ...item,
        statusCode: "OK",
        get output() {
          throw new Error("masked result read")
        },
        get metadata() {
          throw new Error("masked metadata read")
        },
      },
    ],
    true
  )
  assert.equal(hidden.status, "ok")
})

test("session card evidence respects canonical unknown and uses legacy totals only without canonical usage", () => {
  const rows = nativeTraces(
    [
      { trace_id: "canonical", usage: { total: 0 }, total_tokens: 32 },
      { trace_id: "incomplete", usage: { total: null }, total_tokens: 32 },
      { trace_id: "legacy", total_tokens: 32 },
    ],
    true
  )
  assert.deepEqual(
    rows.map((row) => row.tokens),
    [0, null, 32]
  )
})
