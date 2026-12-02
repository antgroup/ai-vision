import assert from "node:assert/strict"
import test from "node:test"
import { nativeUiHarness } from "./nativeUiHarness.ts"
import type { OTelSpan } from "../src/components/traces-otel/types.ts"
import type { traceContentSources as classify } from "../src/components/traces-otel/traceContent.ts"

const { traceContentSources } = nativeUiHarness().load<{
  traceContentSources: typeof classify
}>("components/traces-otel/traceContent.ts")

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
      { topic: "image", spanId: "input", direction: "input" },
      { topic: "video", spanId: "input", direction: "input" },
      { topic: "conversation", spanId: "input" },
      { topic: "pdf", spanId: "output", direction: "output" },
      { topic: "markdown", spanId: "output", direction: "output" },
      { topic: "html", spanId: "output", direction: "output" },
      { topic: "powerpoint", spanId: "output", direction: "output" },
      { topic: "audio", spanId: "output", direction: "output" },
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
