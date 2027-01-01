import assert from "node:assert/strict"
import { test } from "node:test"
import {
  PILOT_CAPTURE_PREVIEW_TASK,
  pilotCapturePreviewConfig,
  pilotCapturePreviewFields,
  pilotSetupWizardPath,
} from "../src/pages/onboarding/pilotCapturePreview.ts"
import { pilotConfiguration } from "../src/pages/onboarding/pilotSetup.ts"

test("capture preview renders the production generator output with placeholders only", () => {
  const deploymentUrl = "https://example.invalid"
  const projectUuid = "00000000-0000-4000-8000-000000000000"
  const projectKey = "<PROJECT_KEY>"
  const credential = btoa(`${projectUuid}:${projectKey}`)
  for (const captureMessageContent of [false, true]) {
    const preview = pilotCapturePreviewConfig("codex", captureMessageContent)
    const raw = pilotConfiguration({
      agentId: "codex",
      deploymentUrl,
      projectUuid,
      projectKey,
      captureMessageContent,
      supplementalHttp: false,
    })
    assert.ok(raw)
    const expected = JSON.parse(raw)
    expected.otlpTrace.endpoint = "<AI_VISION_ORIGIN>/api/public/otel/v1/traces"
    expected.otlpTrace.headers["X-AIVision-Pilot-codex"] =
      "Basic <BASE64_AGENT_UUID_AND_PROJECT_KEY>"
    assert.deepEqual(JSON.parse(preview.fullJson), expected)
    for (const json of [
      preview.fullJson,
      preview.clientJson,
      preview.otlpJson,
    ]) {
      for (const value of [
        "example.invalid",
        projectUuid,
        projectKey,
        credential,
        "sk-aiv-",
      ])
        assert.ok(!json.includes(value), value)
    }
  }
})

test("client and OTLP previews flip together", () => {
  for (const captureMessageContent of [false, true]) {
    const preview = pilotCapturePreviewConfig("codex", captureMessageContent)
    const full = JSON.parse(preview.fullJson)
    assert.deepEqual(JSON.parse(preview.clientJson), {
      agents: { codex: { enabled: true, captureMessageContent } },
    })
    assert.deepEqual(JSON.parse(preview.otlpJson), {
      otlpTrace: full.otlpTrace,
    })
    assert.equal(full.otlpTrace.captureMessageContent, captureMessageContent)
    assert.equal(full.http.enabled, false)
    assert.equal(preview.captureMessageContent, captureMessageContent)
  }
})

test("capture off keeps only tool name, duration and status", () => {
  const fields = pilotCapturePreviewFields(false)
  assert.deepEqual(
    fields.recorded.map(({ key, source }) => [key, source]),
    [
      ["toolName", "gen_ai.tool.name"],
      ["duration", "span.duration"],
      ["status", "span.status"],
    ]
  )
  assert.deepEqual(fields.omitted, [
    { key: "question", source: "gen_ai.input.messages" },
    { key: "answer", source: "gen_ai.output.messages" },
    { key: "toolArguments", source: "gen_ai.tool.call.arguments" },
    { key: "toolResult", source: "gen_ai.tool.call.result" },
  ])
  const json = JSON.stringify(fields)
  for (const { value } of PILOT_CAPTURE_PREVIEW_TASK.content)
    assert.ok(!json.includes(JSON.stringify(value)), value)
})

test("capture on reveals the same task's content", () => {
  const off = pilotCapturePreviewFields(false)
  const on = pilotCapturePreviewFields(true)
  assert.equal(on.recorded.length, 7)
  assert.deepEqual(on.recorded, [
    ...off.recorded,
    ...PILOT_CAPTURE_PREVIEW_TASK.content,
  ])
  assert.deepEqual(on.omitted, [])
})

test("the synthetic fixture contains no credentials or hosts", () => {
  assert.doesNotMatch(
    JSON.stringify(PILOT_CAPTURE_PREVIEW_TASK),
    /sk-|Bearer |Basic |https?:\/\/|@/
  )
})

test("setup wizard path encodes the space and never carries capture state", () => {
  const url = new URL(pilotSetupWizardPath("Codex", "space a/b"), "http://x")
  assert.equal(url.pathname, "/access")
  assert.deepEqual(
    [...url.searchParams],
    [
      ["tab", "market"],
      ["spaceId", "space a/b"],
      ["setup", "Codex"],
    ]
  )
})
