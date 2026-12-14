import assert from "node:assert/strict"
import test from "node:test"
import type {
  LangfuseObservation,
  LangfuseTrace,
} from "../src/agents/types/langfuse.ts"
import { projectSpanMessages } from "../src/components/traces-otel/spanMessageProjection.ts"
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

test("media evidence follows original IO, deduplicates history per call and never includes attachments", () => {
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
