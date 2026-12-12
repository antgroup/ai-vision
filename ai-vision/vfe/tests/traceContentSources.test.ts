import assert from "node:assert/strict"
import test from "node:test"
import { nativeUiHarness } from "./nativeUiHarness.ts"
import type { OTelSpan } from "../src/components/traces-otel/types.ts"
import type { traceContentSources as classify } from "../src/components/traces-otel/traceContent.ts"
import type * as ContentIndex from "../src/components/traces-otel/traceContentIndexData.ts"

const harness = nativeUiHarness()
const { traceContentSources } = harness.load<{
  traceContentSources: typeof classify
}>("components/traces-otel/traceContent.ts")
const { buildTraceContentIndex, outlineContentMatches } = harness.load<
  typeof ContentIndex
>("components/traces-otel/traceContentIndexData.ts")

const span = (id: string, attributes: Record<string, unknown>): OTelSpan => ({
  trace_id: "fixture",
  span_id: id,
  parent_span_id: "",
  name: "An ordinary operation",
  kind: "SPAN_KIND_INTERNAL",
  start_time_unix_nano: "1792740000000000000",
  end_time_unix_nano: "1792740002000000000",
  attributes,
})

test("recorded Trace-level messages remain conversation sources independently of observation IO", () => {
  const input = [{ role: "user", content: "An actual Trace message" }]
  const sources = traceContentSources([
    span("native-array", {
      "langfuse.trace.input": input,
      "langfuse.observation.input": "unrelated observation input",
    }),
    span("native-json", {
      "langfuse.trace.input": JSON.stringify(input),
      "langfuse.observation.input": "unrelated observation input",
    }),
    span("primary-chat", {
      "gen_ai.output.messages": [{ role: "assistant", content: "Reply" }],
      "langfuse.trace.input": input,
    }),
    span("external-operation", {
      "langfuse.observation.type": "GENERATION",
      "gen_ai.operation.name": "execute_tool",
      "langfuse.observation.output": "ok",
    }),
  ])
  assert.deepEqual(sources, [
    {
      topic: "conversation",
      spanId: "native-array",
      direction: "input",
      attributeKey: "langfuse.trace.input",
    },
    {
      topic: "conversation",
      spanId: "native-json",
      direction: "input",
      attributeKey: "langfuse.trace.input",
    },
    { topic: "conversation", spanId: "primary-chat" },
  ])
})

test("locates all visible file topics at their owning input or output span", () => {
  assert.deepEqual(
    traceContentSources([
      span("input", {
        "gen_ai.input.messages": JSON.stringify([
          {
            role: "user",
            parts: [
              { type: "image_url", image_url: "https://example.test/photo" },
              { type: "video_url", video_url: "https://example.test/video" },
            ],
          },
        ]),
      }),
      span("output", {
        "langfuse.observation.output": {
          content: [{ type: "base64", media_type: "audio/wav", data: "AAAA" }],
          artifacts: [
            { name: "report.pdf", path: "/generated/report.pdf" },
            { name: "report.pdf", path: "/generated/report.pdf" },
            { name: "notes.md", mimeType: "application/octet-stream" },
            {
              name: "report.html",
              mimeType: "text/html",
              path: "/generated/report.html",
            },
            { name: "deck.pptx", mimeType: "application/octet-stream" },
          ],
        },
      }),
    ]),
    [
      {
        topic: "image",
        spanId: "input",
        direction: "input",
        attributeKey: "gen_ai.input.messages",
      },
      {
        topic: "video",
        spanId: "input",
        direction: "input",
        attributeKey: "gen_ai.input.messages",
      },
      { topic: "conversation", spanId: "input" },
      {
        topic: "pdf",
        spanId: "output",
        direction: "output",
        attributeKey: "langfuse.observation.output",
      },
      {
        topic: "markdown",
        spanId: "output",
        direction: "output",
        attributeKey: "langfuse.observation.output",
      },
      {
        topic: "html",
        spanId: "output",
        direction: "output",
        attributeKey: "langfuse.observation.output",
      },
      {
        topic: "powerpoint",
        spanId: "output",
        direction: "output",
        attributeKey: "langfuse.observation.output",
      },
      {
        topic: "audio",
        spanId: "output",
        direction: "output",
        attributeKey: "langfuse.observation.output",
      },
    ]
  )
})

test("ignores prose, non-owning raw copies, redacted references and conflicting extensions", () => {
  assert.deepEqual(
    traceContentSources([
      span("raw", {
        "gen_ai.output.messages":
          "Compare https://example.test/report.html and report.pdf",
        "langfuse.observation.output": { artifacts: [{ name: "source.pptx" }] },
      }),
      span("filtered", {
        "output.value": [
          { type: "aivision_media_error", reason: "filtered" },
          { type: "file", name: "report.pdf", url: "[REDACTED]" },
          { type: "file", name: "report.pdf", mimeType: "text/plain" },
          { type: "html", text: "Plain text", mimeType: "text/plain" },
        ],
      }),
    ]),
    []
  )
})

test("locates attachments at the end of a long transcript", () => {
  const attachment = { type: "file", filename: "report.pdf" }
  for (const length of [167, 1100, 2000]) {
    const messages = Array.from({ length }, () => ({
      role: "user",
      content: "A short message",
    }))
    for (const content of [
      [attachment, ...messages],
      [...messages, attachment],
    ]) {
      assert.deepEqual(
        traceContentSources([
          span("long", { "gen_ai.input.messages": content }),
        ]),
        [
          {
            topic: "pdf",
            spanId: "long",
            direction: "input",
            attributeKey: "gen_ai.input.messages",
          },
          { topic: "conversation", spanId: "long" },
        ]
      )
    }
  }
})

test("checks both recorded output sources and counts a repeated topic once", () => {
  const output = JSON.stringify({
    artifacts: [{ type: "file", name: "report.html" }],
  })
  assert.deepEqual(
    traceContentSources([
      span("trace-output", {
        "langfuse.observation.output": "ok",
        "langfuse.trace.output": output,
      }),
      span("both-outputs", {
        "langfuse.observation.output": output,
        "langfuse.trace.output": output,
      }),
    ]),
    [
      {
        topic: "html",
        spanId: "trace-output",
        direction: "output",
        attributeKey: "langfuse.trace.output",
      },
      {
        topic: "html",
        spanId: "both-outputs",
        direction: "output",
        attributeKey: "langfuse.observation.output",
      },
    ]
  )
})

test("uses the download URL for the media format when the file ID is opaque", () => {
  assert.deepEqual(
    traceContentSources([
      span("download", {
        "langfuse.observation.output": {
          artifacts: [
            { id: "f1", download_url: "https://example.test/report.pdf?t=1" },
            { id: "f2", download_url: "[REDACTED]" },
          ],
        },
      }),
    ]),
    [
      {
        topic: "pdf",
        spanId: "download",
        direction: "output",
        attributeKey: "langfuse.observation.output",
      },
    ]
  )
})

test("prefers actionable nested media even when the same field includes other direct media", () => {
  const source = traceContentSources([
    span("both-outputs", {
      "langfuse.observation.output": {
        artifacts: [{ name: "report.pdf" }],
      },
      "langfuse.trace.output": [
        { type: "image_url", image_url: "https://example.test/graph.png" },
        {
          result: {
            artifacts: [{ download_url: "https://example.test/report.pdf" }],
          },
        },
      ],
    }),
  ])
  assert.deepEqual(
    source.find(({ topic }) => topic === "pdf"),
    {
      topic: "pdf",
      spanId: "both-outputs",
      direction: "output",
      attributeKey: "langfuse.trace.output",
    }
  )
})

test("indexes typed file references and valid SDK audio beside HTTP metadata", () => {
  assert.deepEqual(
    traceContentSources([
      span("slides", {
        "output.value": {
          type: "powerpoint",
          mime_type: "application/vnd.ms-powerpoint",
          url: "https://example.test/report.ppt",
        },
      }),
      span("download", {
        "output.value": {
          filename: "report.pptx",
          contentType:
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
          download_url: "https://example.test/private?signature=fixture",
        },
      }),
      span("audio", {
        "output.value": {
          type: "input_audio",
          input_audio: { format: "wav", data: "AAAA" },
        },
      }),
      span("invalid", {
        "output.value": [
          {
            type: "input_audio",
            input_audio: { format: "wav", data: "broken!" },
          },
          {
            type: "input_audio",
            input_audio: { format: "wrong", data: "AAAA" },
          },
          { type: "base64", media_type: "audio/wav", data: "broken!" },
          {
            type: "http_response",
            contentType: "text/html",
            path: "/health",
            status: 200,
          },
          { type: "file", path: "src/main.py", size: 112 },
        ],
      }),
    ]),
    [
      {
        topic: "powerpoint",
        spanId: "slides",
        direction: "output",
        attributeKey: "output.value",
      },
      {
        topic: "powerpoint",
        spanId: "download",
        direction: "output",
        attributeKey: "output.value",
      },
      {
        topic: "audio",
        spanId: "audio",
        direction: "output",
        attributeKey: "output.value",
      },
    ]
  )
})

test("distinguishes message JSON text from a serialized provider envelope", () => {
  const artifact = { artifacts: [{ name: "report.html" }] }
  const example = JSON.stringify(artifact)
  assert.deepEqual(
    traceContentSources([
      span("example", {
        "gen_ai.input.messages": [
          { role: "user", content: example },
          { role: "assistant", content: [example] },
        ],
      }),
      span("recording", {
        "langfuse.observation.output": JSON.stringify({ result: example }),
      }),
      span("structured", {
        "gen_ai.input.messages": [
          { role: "user", content: [{ type: "file", name: "report.html" }] },
        ],
      }),
    ]),
    [
      { topic: "conversation", spanId: "example" },
      {
        topic: "html",
        spanId: "recording",
        direction: "output",
        attributeKey: "langfuse.observation.output",
      },
      {
        topic: "html",
        spanId: "structured",
        direction: "input",
        attributeKey: "gen_ai.input.messages",
      },
      { topic: "conversation", spanId: "structured" },
    ]
  )
})

test("uses reported operation evidence independently from whether a span has an attachment", () => {
  assert.deepEqual(
    traceContentSources([
      span("chat", { "gen_ai.operation.name": "chat" }),
      span("mcp", { "agentic.tool.type": "mcp" }),
      span("skill", { "agentic.tool.type": "skill" }),
      span("memory", {
        "aivision.otlp.scope.name": "powercontext.client",
        "powercontext.operation.name": "prepare_context",
        "powercontext.operation.unit": "dependency",
      }),
      { ...span("name-only", {}), name: "MCP Skill Memory chat" },
    ]),
    [
      { topic: "conversation", spanId: "chat" },
      { topic: "mcp", spanId: "mcp" },
      { topic: "skill", spanId: "skill" },
      { topic: "memory", spanId: "memory" },
    ]
  )
})

test("direction only filters file matches, even when a Conversation targets a recorded input field", () => {
  const conversation = {
    topic: "conversation",
    spanId: "chat",
    direction: "input",
    attributeKey: "langfuse.trace.input",
  } as const
  const output = { mode: "all", direction: "output" } as const
  const selected = buildTraceContentIndex([conversation], {
    ...output,
    types: ["conversation"],
  })
  assert.equal(selected.listMatches.has("conversation"), true)
  assert.equal(selected.sources.get("conversation")?.get("chat"), conversation)
  assert.equal(
    buildTraceContentIndex([conversation], {
      ...output,
      types: [],
    }).listMatches.has("conversation"),
    false
  )
})

test("outline hints validate exact span identity, nanoseconds, revision and permission without counting them", () => {
  const report = { ...span("report", {}), source_row_revision: "47" }
  const spans = new Map([[report.span_id, report]])
  const hint = {
    topic: "pdf",
    spanId: report.span_id,
    spanStartNs: report.start_time_unix_nano!,
    direction: "output",
  } as const
  const valid = outlineContentMatches([hint], spans, "fixture", true)
  assert.deepEqual(valid, [hint])
  const filter = {
    types: ["pdf" as const],
    mode: "all",
    direction: "output",
  } as const
  assert.equal(
    buildTraceContentIndex(
      [],
      { ...filter, types: [...filter.types] },
      valid
    ).groups.get("pdf"),
    0
  )
  assert.equal(
    outlineContentMatches([hint], spans, "another-trace", true).length,
    0
  )
  assert.equal(outlineContentMatches([hint], spans, "fixture", false).length, 0)
  assert.equal(
    outlineContentMatches(
      [{ ...hint, spanStartNs: "1792740000000000001" }],
      spans,
      "fixture",
      true
    ).length,
    0
  )
  assert.equal(
    outlineContentMatches(
      [{ ...hint, sourceRevision: "46" }],
      spans,
      "fixture",
      true
    ).length,
    0
  )
  assert.equal(
    outlineContentMatches(
      [{ ...hint, sourceRevision: "47" }],
      spans,
      "fixture",
      true
    ).length,
    1
  )
})
