import assert from "node:assert/strict"
import test from "node:test"
import {
  assertNativeExport,
  checkTraceListPolls,
  spanIO,
  spanMetadata,
  wireValue,
} from "./platformAssertions.ts"

const path = "/api/v1/spaces/space-a/signoz/traces/list"
const query = { keyword: "trace", from: 1000, to: 2000 }
const preparing = {
  path,
  query,
  status: 503,
  reply: { code: 3039, data: { reason: "preparing", from: 1000, to: 2000 } },
}
const ready = { path, query, status: 200, reply: { code: 0 } }

test("only a later successful read of the same Trace list resolves preparation", () => {
  assert.deepEqual(checkTraceListPolls([preparing, preparing, ready]), {
    errors: [],
    pending: [],
  })
  for (const other of [
    { ...ready, path: path.replace("space-a", "space-b") },
    { ...ready, query: { ...query, keyword: "different" } },
    { ...ready, query: { ...query, to: 3000 } },
  ]) {
    assert.deepEqual(checkTraceListPolls([ready, preparing, other]).pending, [
      path,
    ])
  }
})

test("onboarding resumes its server-frozen window in milliseconds", () => {
  const first = {
    ...preparing,
    query: { keyword: "trace", from: new Date(1000).toISOString() },
  }
  assert.deepEqual(checkTraceListPolls([first, ready]), {
    errors: [],
    pending: [],
  })
})

test("numeric timestamps from distinct windows cannot resolve one another", () => {
  const start = "1797390643847"
  const end = "1797391090328"
  const first = {
    ...preparing,
    query: { from: start, to: end },
    reply: {
      code: 3039,
      data: { reason: "preparing", from: Number(start), to: Number(end) },
    },
  }
  const other = { ...ready, query: { from: start, to: "1797391091328" } }
  assert.deepEqual(checkTraceListPolls([first, other]).pending, [path])
})

test("terminal and malformed list failures survive a later success", () => {
  for (const failure of [
    { ...preparing, status: 409, reply: { code: 3040 } },
    { ...preparing, reply: { code: 3037 } },
    { ...preparing, reply: { code: 3039, data: { reason: "failed" } } },
    {
      ...preparing,
      reply: {
        code: 3039,
        data: { reason: "preparing", from: 1000, to: 3000 },
      },
    },
    { ...preparing, reply: null },
    { ...ready, reply: { code: 3040 } },
  ]) {
    assert.deepEqual(checkTraceListPolls([preparing, failure, ready]).errors, [
      `${failure.status} ${path}`,
    ])
  }
})

for (const value of [
  0,
  false,
  "",
  null,
  "false",
  "0",
  "null",
  '{"x":1}',
  [0, false, ""],
  { value: "false" },
]) {
  test(`SDK IO envelope preserves ${JSON.stringify(value)}`, () => {
    assert.deepEqual(wireValue(JSON.stringify(value)), value)
    assert.deepEqual(
      spanIO({ "langfuse.observation.input": JSON.stringify(value) }, "input"),
      value
    )
  })
}

test("current metadata decodes one envelope and legacy metadata remains a string", () => {
  const attributes = {
    "langfuse.observation.metadata.value": JSON.stringify('{"x":1}'),
  }
  assert.deepEqual(spanMetadata(attributes, "python", "5.0.2"), {
    value: '{"x":1}',
  })
  assert.deepEqual(spanMetadata(attributes, "javascript", "6.0.0"), {
    value: '{"x":1}',
  })
  assert.deepEqual(spanMetadata(attributes, "javascript", "5.14.0"), {
    value: attributes["langfuse.observation.metadata.value"],
  })
})

test("export IO reconciles original SDK payloads before derived chat messages", () => {
  const attributes = {
    "gen_ai.output.messages": '[{"role":"assistant","content":"OK"}]',
    "langfuse.observation.output": JSON.stringify("OK"),
  }
  assert.deepEqual(spanIO(attributes, "output"), [
    { role: "assistant", content: "OK" },
  ])
  assert.equal(
    spanIO(
      {
        ...attributes,
        "aivision.normalization.sources": JSON.stringify({
          "gen_ai.output.messages": "langfuse.observation.output",
        }),
      },
      "output"
    ),
    "OK"
  )
})

const expected = {
  traceId: "trace",
  sdkLanguage: "python",
  sdkVersion: "5.0.2",
  spans: [
    {
      spanId: "span",
      parentSpanId: null,
      name: "root",
      type: "GENERATION",
      input: false,
      output: "",
      inputPresent: true,
      outputPresent: true,
      usage: { input: 0, output: 0, total: 0 },
      expectedError: true,
      metadata: { value: '{"x":1}' },
    },
  ],
}
const exported = {
  representation: "native-span",
  traceId: "trace",
  spans: [
    {
      span_id: "span",
      name: "root",
      parent_span_id: "",
      status: { code: "STATUS_CODE_ERROR" },
      attributes: {
        "langfuse.observation.type": "generation",
        "langfuse.observation.input": "false",
        "langfuse.observation.output": JSON.stringify(""),
        "langfuse.observation.metadata.value": JSON.stringify('{"x":1}'),
        "gen_ai.usage.input_tokens": 0,
        "gen_ai.usage.output_tokens": 0,
        "gen_ai.usage.total_tokens": 0,
      },
    },
  ],
}
test("complete downloaded export reconciles against its source oracle", () =>
  assertNativeExport(exported, expected))
for (const [field, value] of [
  ["langfuse.observation.type", "TOOL"],
  ["langfuse.observation.input", "0"],
  ["langfuse.observation.output", "null"],
  ["langfuse.observation.metadata.value", '{"x":1}'],
  ["gen_ai.usage.total_tokens", null],
] as const) {
  test(`export rejects corruption of ${field}`, () => {
    const corrupted = structuredClone(exported)
    Object.assign(corrupted.spans[0].attributes, { [field]: value })
    assert.throws(() => assertNativeExport(corrupted, expected))
  })
}
test("export rejects a lost error status", () => {
  const corrupted = structuredClone(exported)
  corrupted.spans[0].status.code = "OK"
  assert.throws(() => assertNativeExport(corrupted, expected))
})

test("export distinguishes absent IO from an explicit JSON null envelope", () => {
  const absent = structuredClone(exported)
  delete (absent.spans[0].attributes as Record<string, unknown>)[
    "langfuse.observation.output"
  ]
  const oracle = structuredClone(expected)
  Object.assign(oracle.spans[0], { output: null, outputPresent: false })
  assertNativeExport(absent, oracle)
  absent.spans[0].attributes["langfuse.observation.output"] = "null"
  assert.throws(() => assertNativeExport(absent, oracle))
  oracle.spans[0].outputPresent = true
  assertNativeExport(absent, oracle)
})
