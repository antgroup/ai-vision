import assert from "node:assert/strict"
import test from "node:test"
import { deriveMappedSessionId } from "../src/features/telemetry-import/sessionMapping.ts"
import { nativeUiHarness } from "./nativeUiHarness.ts"

const sourceNamespace = {
  source_type: "langfuse",
  canonical_source_origin: "https://history.example",
  source_project_id: "project-a",
  target_agent_uuid: "agent-a",
}

// Generated with apps.core.telemetry_import.id_mapping.TelemetryIdMapper.map_session_id.
const pythonVectors = [
  [
    "Session-A",
    "965487100bddb11810ebd3dec04a0ba4fb8136e233765079a4ce5e38922f4d28",
  ],
  [
    "session-a",
    "4be37a359475d26a9c260c2d3e3ed40724fcbe9087b375baae2bd562424571fc",
  ],
  [
    "會話-セッション-🙂",
    "95adeb69c148846d44c88cfc88147af3245c1af549548b1b307e96eddc50ada0",
  ],
  [
    "  Session-A\t ",
    "c3c706daebb9e6d92634b0a17567b32c7706943ab44a513b9b5fa1bd3d036bac",
  ],
  ["   ", "7d420e3fa56efabbc220c03c3c22d44dc8127103bcaeca5596cb246a29857ac5"],
  [
    "A\r\nB",
    "672ef8f87dea8e2d389808aa4f665d326432246399489fa4efd75320669a6a2a",
  ],
]

test("browser Session mapping matches the Python UTF-8 framing and exact source strings", async () => {
  for (const [input, hex] of pythonVectors) {
    assert.equal(
      await deriveMappedSessionId(sourceNamespace, input),
      `imp1-${hex}`,
      JSON.stringify(input)
    )
  }
  await assert.rejects(
    deriveMappedSessionId(sourceNamespace, ""),
    /Empty source Session ID/
  )
  await assert.rejects(
    deriveMappedSessionId(sourceNamespace, "\uD800"),
    /Invalid UTF-8 field/
  )
})

test("Session mapping on HTTP without SubtleCrypto matches the same Python vectors", async (t) => {
  t.mock.getter(globalThis.crypto, "subtle", () => undefined)
  for (const [input, hex] of pythonVectors) {
    assert.equal(
      await deriveMappedSessionId(sourceNamespace, input),
      `imp1-${hex}`
    )
  }
})

const harness = nativeUiHarness({ "@/lib/schemas/space": {} })
const { buildImportedTraceHref } = harness.load<
  typeof import("../src/features/telemetry-import/traceLinks")
>("features/telemetry-import/traceLinks.ts")
const { resolveTraceDetailTimeWindow } = harness.load<
  typeof import("../src/agents/traces/sofaTraceTime")
>("agents/traces/sofaTraceTime.ts")
const { getScopedNativeTraceAgentUuid } = harness.load<
  typeof import("../src/agents/lib/agentDashboardRoute")
>("agents/lib/agentDashboardRoute.ts")
const job = {
  space_uuid: "space / a",
  target_agent_uuid: "agent-a",
  target_agent_product: "CodeFuse CLI",
  window_from: "2026-11-10T00:00:00.000Z",
  window_to: "2026-11-11T00:00:00.000Z",
}
const mappedTraceId = "7f112233445566778899aabbccddeeff11"
const ranges = {
  "cross-window Trace": [
    "2026-11-09T23:59:59.990Z",
    "2026-11-11T00:00:00.001Z",
  ],
  "zero-duration Span with one millisecond of outward rounding": [
    "2026-11-10T23:59:59.999Z",
    "2026-11-11T00:00:00.000Z",
  ],
  "Trace ending beyond the stage edge": [
    "2026-11-10T23:59:59.999Z",
    "2026-11-11T00:01:30.001Z",
  ],
}

for (const [label, [from, to]] of Object.entries(ranges)) {
  test(`${label} links to observed bounds under the exact job scope`, () => {
    const url = new URL(
      buildImportedTraceHref(
        {
          mapped_trace_id: mappedTraceId,
          navigation_from_ms: Date.parse(from),
          navigation_to_ms: Date.parse(to),
        },
        job,
        "different-agent"
      )!,
      "https://vision.example"
    )
    assert.equal(url.pathname, "/trace")
    assert.equal(url.searchParams.get("spaceId"), job.space_uuid)
    assert.equal(url.searchParams.get("agent"), "CodeFuse CLI")
    assert.equal(url.searchParams.get("agent_uuid"), job.target_agent_uuid)
    assert.equal(
      getScopedNativeTraceAgentUuid(url.pathname, url.search),
      job.target_agent_uuid
    )
    assert.equal(url.searchParams.get("source_system"), "native")
    assert.equal(url.searchParams.get("traceId"), mappedTraceId)
    assert.equal(url.searchParams.get("trace_from"), from)
    assert.equal(url.searchParams.get("trace_to"), to)
    assert.equal(url.searchParams.has("from"), false)
    assert.equal(url.searchParams.has("to"), false)
    assert.deepEqual(
      resolveTraceDetailTimeWindow(url.searchParams, mappedTraceId, {
        from: "2026-12-01T08:00:00.000Z",
        to: "2026-12-02T08:00:00.000Z",
      }),
      { from, to, source: "explicit" }
    )
  })
}

test("native and legacy detail links pin the target Agent only for native traces", () => {
  const params = new URLSearchParams({
    agent_uuid: job.target_agent_uuid,
    traceId: mappedTraceId,
    trace_from: job.window_from,
    trace_to: job.window_to,
  })
  for (const source of ["native", "signoz", "langfuse", "unknown"]) {
    params.set("source_system", source)
    assert.equal(
      getScopedNativeTraceAgentUuid("/trace", params.toString()),
      source === "native" || source === "signoz" ? job.target_agent_uuid : null,
      source
    )
  }
})

test("native Trace links reject missing, inverted, equal and unrepresentable bounds", () => {
  for (const [from, to] of [
    [undefined, 2],
    [null, 2],
    [3, 2],
    [2, 2],
    [2, 9e15],
    [NaN, 2],
  ]) {
    assert.equal(
      buildImportedTraceHref(
        {
          mapped_trace_id: mappedTraceId,
          navigation_from_ms: from as number,
          navigation_to_ms: to as number,
        },
        job
      ),
      null
    )
  }
  const item = {
    mapped_trace_id: mappedTraceId,
    navigation_from_ms: 0,
    navigation_to_ms: 1,
  }
  const historical = { ...job, target_agent_product: undefined }
  assert.equal(buildImportedTraceHref(item, historical), null)
  assert.equal(
    new URL(
      buildImportedTraceHref(item, historical, "native")!,
      "https://vision.example"
    ).searchParams.get("agent"),
    "native"
  )
})
