import assert from "node:assert/strict"
import test from "node:test"
import { nativeUiHarness, uiElements, uiText } from "./nativeUiHarness.ts"
import type { TaskUsageSummary } from "../src/components/diagnose/types.ts"

const { TaskUsageSummaryView } = nativeUiHarness().load<
  typeof import("../src/components/diagnose/TaskUsageSummaryView.tsx")
>("components/diagnose/TaskUsageSummaryView.tsx")

function summary(overrides: Partial<TaskUsageSummary> = {}): TaskUsageSummary {
  return {
    schema_version: 1,
    attempt: 1,
    final: true,
    attempted_requests: 3,
    response_confirmed_attempts: 3,
    request_error_attempts: 0,
    usage_known_attempts: {
      input_tokens: 3,
      output_tokens: 3,
      total_tokens: 3,
    },
    known_token_totals: { input_tokens: 0, output_tokens: 0, total_tokens: 0 },
    input_tokens: 0,
    output_tokens: 0,
    total_tokens: 0,
    ...overrides,
  }
}

function field(tree: unknown, name: string): string {
  const [node] = uiElements(tree, "dd").filter(
    (element) => element.props["data-task-usage-field"] === name
  )
  return uiText(node)
}

test("known zero usage renders as 0", () => {
  const tree = TaskUsageSummaryView({ summary: summary() })
  assert.equal(field(tree, "input_tokens"), "0")
  assert.equal(field(tree, "total_tokens"), "0")
  assert.doesNotMatch(uiText(tree), /unknownValue/)
})

test("missing usage renders as unknown with the known subtotal", () => {
  const tree = TaskUsageSummaryView({
    summary: summary({
      attempted_requests: 3,
      request_error_attempts: 1,
      usage_known_attempts: {
        input_tokens: 2,
        output_tokens: 3,
        total_tokens: 0,
      },
      known_token_totals: {
        input_tokens: 40,
        output_tokens: 0,
        total_tokens: 0,
      },
      input_tokens: null,
      total_tokens: null,
      final: false,
    }),
  })
  assert.match(
    field(tree, "input_tokens"),
    /diagnose\.job\.task\.usage\.unknownValue/
  )
  assert.match(field(tree, "input_tokens"), /40/)
  assert.match(field(tree, "input_tokens"), /2\/3/)
  assert.equal(field(tree, "output_tokens"), "0")
  // No call reported a total: unknown without a misleading 0 subtotal.
  assert.equal(
    field(tree, "total_tokens"),
    "diagnose.job.task.usage.unknownValue"
  )
  assert.match(uiText(tree), /diagnose\.job\.task\.usage\.notFinal/)
})

test("no model calls and no persisted usage are neutral, never zero", () => {
  const empty = summary({
    attempted_requests: 0,
    response_confirmed_attempts: 0,
    input_tokens: null,
    output_tokens: null,
    total_tokens: null,
  })
  assert.equal(
    uiText(TaskUsageSummaryView({ summary: empty })),
    "diagnose.job.task.usage.noCalls"
  )
  assert.equal(
    uiText(TaskUsageSummaryView({ summary: { ...empty, final: false } })),
    "diagnose.job.task.usage.unknown"
  )
  assert.equal(
    uiText(TaskUsageSummaryView({ summary: null })),
    "diagnose.job.task.usage.unknown"
  )
})
