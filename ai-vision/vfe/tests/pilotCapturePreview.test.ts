import assert from "node:assert/strict"
import test from "node:test"
import {
  buildPilotCapturePreviewConfig,
  PILOT_CAPTURE_PREVIEW_CLIENT,
  pilotSetupWizardUrl,
  projectSimulatedTask,
  SIMULATED_PILOT_TASK,
} from "../src/components/product-guide/pilotCaptureFixture.ts"

test("capture off by default exposes tool metadata only and omits content fields", () => {
  const off = projectSimulatedTask(false)
  assert.equal(off.simulated, true)
  assert.equal(off.captureMessageContent, false)
  assert.equal(off.clientName, PILOT_CAPTURE_PREVIEW_CLIENT.displayName)
  assert.equal(off.toolName, SIMULATED_PILOT_TASK.toolName)
  assert.equal(off.durationMs, SIMULATED_PILOT_TASK.durationMs)
  assert.equal(off.status, "ok")
  assert.equal(off.question, null)
  assert.equal(off.answer, null)
  assert.equal(off.toolArguments, null)
  assert.equal(off.toolResult, null)
})

test("enabling capture reveals example question, answer, tool arguments, and tool result", () => {
  const on = projectSimulatedTask(true)
  assert.equal(on.simulated, true)
  assert.equal(on.captureMessageContent, true)
  assert.equal(on.toolName, SIMULATED_PILOT_TASK.toolName)
  assert.equal(on.durationMs, SIMULATED_PILOT_TASK.durationMs)
  assert.equal(on.status, "ok")
  assert.equal(on.question, SIMULATED_PILOT_TASK.question)
  assert.equal(on.answer, SIMULATED_PILOT_TASK.answer)
  assert.equal(on.toolArguments, SIMULATED_PILOT_TASK.toolArguments)
  assert.equal(on.toolResult, SIMULATED_PILOT_TASK.toolResult)
})

test("production configuration generator uses placeholder credentials and updates client + OTLP together", () => {
  const off = buildPilotCapturePreviewConfig(false)
  const on = buildPilotCapturePreviewConfig(true)

  for (const [state, config] of [
    [false, off],
    [true, on],
  ] as const) {
    assert.equal(config.captureMessageContent, state)
    assert.equal(config.parsed.agents.codex.enabled, true)
    assert.equal(config.parsed.agents.codex.captureMessageContent, state)
    assert.equal(config.parsed.otlpTrace.captureMessageContent, state)
    assert.equal(
      config.parsed.otlpTrace.endpoint,
      "<AI_VISION_ORIGIN>/api/public/otel/v1/traces"
    )
    assert.equal(
      config.parsed.otlpTrace.headers["X-AIVision-Pilot-codex"],
      "Basic <BASE64_AGENT_UUID_AND_PROJECT_KEY>"
    )
    assert.doesNotMatch(config.fullConfig, /example\.invalid/)
    assert.doesNotMatch(config.fullConfig, /<PROJECT_KEY>/)

    const clientSnippet = JSON.parse(config.clientConfig)
    const otlpSnippet = JSON.parse(config.otlpConfig)
    assert.equal(clientSnippet.agents.codex.captureMessageContent, state)
    assert.equal(otlpSnippet.otlpTrace.captureMessageContent, state)
  }
})

test("pilotSetupWizardUrl links directly to the client setup wizard while preserving spaceId", () => {
  assert.equal(
    pilotSetupWizardUrl("?spaceId=space-9&traceId=abc&demo_scene=1"),
    "/access?spaceId=space-9&tab=market&pilot=Codex"
  )
  assert.equal(
    pilotSetupWizardUrl("", "space-fallback"),
    "/access?spaceId=space-fallback&tab=market&pilot=Codex"
  )
  assert.equal(pilotSetupWizardUrl(""), "/access?tab=market&pilot=Codex")
})
