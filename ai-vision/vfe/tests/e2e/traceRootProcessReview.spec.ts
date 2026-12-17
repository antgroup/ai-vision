import { expect, test } from "@playwright/test"
import { prepare, publicTrace, trace, uiText } from "./traceLabs.fixtures"

const label = (key: string) => uiText("en-US", key)
const input = [
  {
    role: "user",
    content: {
      request: "source audit",
      zero: 0,
      disabled: false,
      absent: null,
      literal: '{"untouched":false}',
    },
  },
]
const output = [
  { role: "assistant", content: "first response" },
  {
    role: "assistant",
    content: { result: "final response", values: [0, false, null, ""] },
  },
]
const rawInput = JSON.stringify(input, null, 4) + "\n"
const rawOutput = "\n" + JSON.stringify(output, null, 3)
const root = {
  ...trace.spans[0],
  name: "Source audit root",
  attributes: {
    "gen_ai.operation.name": "chat",
    "gen_ai.input.messages": rawInput,
    "gen_ai.output.messages": rawOutput,
  },
}
const libraryAnswer = "The library closes at 5 pm on Saturday."
function replyHistoryTrace(
  position: number,
  {
    includeInput = true,
    prependReasoning = false,
  }: { includeInput?: boolean; prependReasoning?: boolean } = {}
) {
  const messages = [
    ...(prependReasoning ? [{ type: "reasoning", summary: [] }] : []),
    ...Array.from({ length: position - 1 }, (_, index) => ({
      role: "assistant",
      content: `Earlier reply ${index + 1}`,
    })),
    {
      role: "assistant",
      content: libraryAnswer,
      finish_reason: "stop",
    },
    { role: "tool", content: "Internal note - ticket 42" },
  ]
  return {
    ...trace,
    spans: [
      { ...trace.spans[0], attributes: { "gen_ai.span.kind": "AGENT" } },
      {
        ...root,
        span_id: "primary-agent",
        parent_span_id: "root",
        name: "Primary agent",
        attributes: {
          "gen_ai.span.kind": "AGENT",
          "gen_ai.operation.name": "invoke_agent",
          ...(includeInput
            ? {
                "gen_ai.input.messages": JSON.stringify([
                  {
                    role: "user",
                    content: "What time does the library close?",
                  },
                ]),
              }
            : {}),
          "gen_ai.output.messages": JSON.stringify(messages),
        },
      },
    ],
    semantics: {
      ...trace.semantics!,
      output: libraryAnswer,
      ioSources: {
        output: {
          spanId: "primary-agent",
          rule: "primary_agent_output_final_assistant",
        },
      },
    },
  }
}

function primaryAgentOutputTrace(outputMessages: unknown[], answer: string) {
  return {
    ...trace,
    spans: [
      { ...trace.spans[0], attributes: { "gen_ai.span.kind": "AGENT" } },
      {
        ...root,
        span_id: "primary-agent",
        parent_span_id: "root",
        name: "Primary agent",
        attributes: {
          "gen_ai.span.kind": "AGENT",
          "gen_ai.operation.name": "invoke_agent",
          "gen_ai.input.messages": JSON.stringify([
            { role: "user", content: "What is the answer?" },
          ]),
          "gen_ai.output.messages": JSON.stringify(outputMessages),
        },
      },
    ],
    semantics: {
      ...trace.semantics!,
      output: answer,
      ioSources: {
        output: {
          spanId: "primary-agent",
          rule: "primary_agent_output_final_assistant",
        },
      },
    },
  }
}

for (const nestedContent of [{ status: "completed" }, "partial"] as const) {
  test(`execution process preserves an outer tool failure with nested ${typeof nestedContent === "string" ? nestedContent : "object"} content`, async ({
    page,
  }) => {
    await prepare(page)
    const lookupBase = { ...trace.spans[0] }
    delete lookupBase.status
    const output = {
      status: "error",
      error: "timeout",
      data: { role: "tool", content: nestedContent },
    }
    const unexpected = await publicTrace(page, {
      ...trace,
      spans: [
        {
          ...trace.spans[0],
          attributes: { "openinference.span.kind": "AGENT" },
        },
        {
          ...lookupBase,
          span_id: "lookup",
          parent_span_id: "root",
          name: "lookup",
          attributes: {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "lookup",
            "output.value": output,
          },
        },
      ],
      semantics: undefined,
    })
    await page
      .getByRole("button", { name: label("traceProcess.tab"), exact: true })
      .click()
    const process = page.locator("[data-trace-process]")
    const entry = process.locator('[data-process-kind="tool"]')
    await expect(entry).toHaveCount(1)
    await expect(entry.locator('[data-process-outcome="error"]')).toContainText(
      label("traceProcess.reportedFailure")
    )
    const nextFailure = process.locator('[data-process-next="error"]')
    await expect(nextFailure).toContainText("Next failure (1)")
    await nextFailure.click()
    await expect(entry).toHaveAttribute("data-process-focused", "true")
    await expect(entry).toBeFocused()
    await entry.locator('[data-process-payload="result"] > summary').click()
    await expect(
      entry.locator('[data-process-payload="result"]')
    ).toContainText("timeout")
    expect(unexpected).toEqual([])
  })
}

test("root model output fallback opens the requested IO and Original copy keeps exact envelopes", async ({
  page,
}) => {
  await prepare(page)
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"])
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [root],
    semantics: { ...trace.semantics!, input, output },
  })
  await page.locator("[data-overview-output-source]").click()
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "root")
  await expect(
    panel.locator('[data-conversation-io="output"] [data-message-disclosure]')
  ).toHaveAttribute("aria-expanded", "true")
  await expect(
    panel.locator('[data-conversation-io="input"] [data-message-disclosure]')
  ).toHaveAttribute("aria-expanded", "false")
  await page
    .getByRole("button", { name: label("traceView.raw"), exact: true })
    .click()
  for (const [direction, expected] of [
    ["input", rawInput],
    ["output", rawOutput],
  ]) {
    await panel
      .getByTestId(`trace-io-${direction}`)
      .getByRole("button", { name: label("common.copy"), exact: true })
      .first()
      .click()
    await expect
      .poll(() => page.evaluate(() => navigator.clipboard.readText()))
      .toBe(expected)
  }
  expect(unexpected).toEqual([])
})

test("a canonical output with a matching process step opens the source span", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 530 })
  await prepare(page)
  const answer = "Recorded final response"
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [
      trace.spans[0],
      {
        ...root,
        span_id: "answer",
        parent_span_id: "root",
        attributes: {
          "gen_ai.operation.name": "chat",
          "input.value": "Summarize these results.\n\n".repeat(12),
          "output.value": answer,
        },
      },
    ],
    semantics: {
      ...trace.semantics!,
      output: answer,
      ioSources: { output: { spanId: "answer", rule: "recorded" } },
    },
  })
  const source = page.locator("[data-overview-output-source]")
  await source.focus()
  await page.keyboard.press("Enter")
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "answer")
  await expect(
    panel.getByTestId("trace-io-output").getByRole("heading")
  ).toBeFocused()
  await expect(panel.getByText(answer, { exact: true })).toBeInViewport({
    ratio: 1,
  })
  await page.getByRole("button", { name: "Back to trace" }).press("Enter")
  await expect(source).toBeFocused()
  expect(unexpected).toEqual([])
})

test("Hermes Relay output navigation reveals the matching recorded message", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 1280, height: 530 })
  await prepare(page)
  const answer = "The final Relay response"
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [
      trace.spans[0],
      {
        ...root,
        span_id: "relay",
        parent_span_id: "root",
        attributes: {
          "openinference.span.kind": "LLM",
          "hermes.relay.schema_version": "hermes.relay.runtime.v1",
          "llm.output_messages.0.message.role": "assistant",
          "llm.output_messages.0.message.content": "Earlier response",
          "llm.output_messages.1.message.role": "assistant",
          "llm.output_messages.1.message.content": answer,
        },
      },
    ],
    semantics: {
      ...trace.semantics!,
      output: answer,
      ioSources: { output: { spanId: "relay", rule: "recorded" } },
    },
  })
  await page.locator("[data-overview-output-source]").click()
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "relay")
  const field = panel.locator(
    '[data-focused-io="llm.output_messages.1.message.content"]'
  )
  await expect(field.getByText(answer, { exact: true })).toBeInViewport()
  await expect(panel.getByTestId("span-missing-content")).not.toContainText(
    label("traceLabels.inputOutputNotRecorded")
  )
  await page.screenshot({ path: testInfo.outputPath("relay-output.png") })
  expect(unexpected).toEqual([])
})

test("Hermes Relay output source resolves structured output_text content", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 530 })
  await prepare(page)
  const answer = "Structured Relay answer"
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [
      trace.spans[0],
      {
        ...root,
        span_id: "relay",
        parent_span_id: "root",
        attributes: {
          "openinference.span.kind": "LLM",
          "hermes.relay.schema_version": "hermes.relay.runtime.v1",
          "llm.output_messages.0.message.role": "assistant",
          "llm.output_messages.0.message.content": [
            { type: "output_text", text: answer },
          ],
        },
      },
    ],
    semantics: {
      ...trace.semantics!,
      output: answer,
      ioSources: { output: { spanId: "relay", rule: "recorded" } },
    },
  })
  await page.locator("[data-overview-output-source]").click()
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "relay")
  const field = panel.locator(
    '[data-focused-io="llm.output_messages.0.message.content"]'
  )
  await expect(field.getByText(answer, { exact: true })).toBeInViewport()
  await expect(panel.getByTestId("span-missing-content")).not.toContainText(
    label("traceLabels.inputOutputNotRecorded")
  )
  expect(unexpected).toEqual([])
})

test("Hermes Relay output source focuses the final identical assistant reply", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 530 })
  await prepare(page)
  const answer = "Repeated Relay answer"
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [
      trace.spans[0],
      {
        ...root,
        span_id: "relay",
        parent_span_id: "root",
        attributes: {
          "openinference.span.kind": "LLM",
          "hermes.relay.schema_version": "hermes.relay.runtime.v1",
          "llm.output_messages.0.message.role": "assistant",
          "llm.output_messages.0.message.content": answer,
          "llm.output_messages.1.message.role": "assistant",
          "llm.output_messages.1.message.content": answer,
        },
      },
    ],
    semantics: {
      ...trace.semantics!,
      output: answer,
      ioSources: { output: { spanId: "relay", rule: "recorded" } },
    },
  })
  await page.locator("[data-overview-output-source]").click()
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "relay")
  await expect(
    panel.locator('[data-focused-io="llm.output_messages.0.message.content"]')
  ).toHaveCount(0)
  const field = panel.locator(
    '[data-focused-io="llm.output_messages.1.message.content"]'
  )
  await expect(field.getByText(answer, { exact: true })).toBeInViewport()
  expect(unexpected).toEqual([])
})

test("Hermes Relay output source ignores an ineligible tool request with matching text", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 530 })
  await prepare(page)
  const answer = "Same text"
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [
      trace.spans[0],
      {
        ...root,
        span_id: "relay",
        parent_span_id: "root",
        attributes: {
          "openinference.span.kind": "LLM",
          "hermes.relay.schema_version": "hermes.relay.runtime.v1",
          "llm.output_messages.0.message.role": "assistant",
          "llm.output_messages.0.message.content": answer,
          "llm.output_messages.1.message.role": "Assistant",
          "llm.output_messages.1.message.content": answer,
          "llm.output_messages.1.message.tool_calls.0.tool_call.id":
            "lookup-call",
          "llm.output_messages.1.message.tool_calls.0.tool_call.function.name":
            "lookup",
          "llm.output_messages.1.message.tool_calls.0.tool_call.function.arguments":
            "{}",
        },
      },
    ],
    semantics: {
      ...trace.semantics!,
      output: answer,
      ioSources: {
        output: { spanId: "relay", rule: "hermes_turn_final_assistant" },
      },
    },
  })
  await page.locator("[data-overview-output-source]").click()
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "relay")
  await expect(
    panel.locator('[data-focused-io="llm.output_messages.1.message.content"]')
  ).toHaveCount(0)
  const field = panel.locator(
    '[data-focused-io="llm.output_messages.0.message.content"]'
  )
  await expect(field.getByText(answer, { exact: true })).toBeInViewport()
  expect(unexpected).toEqual([])
})

test("direct output source renders populated parts when assistant content is empty", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 530 })
  await prepare(page)
  const answer = "Answer from recorded parts"
  const unexpected = await publicTrace(
    page,
    primaryAgentOutputTrace(
      [
        {
          role: "assistant",
          content: "",
          parts: [{ type: "output_text", text: answer }],
        },
      ],
      answer
    )
  )
  await page.locator("[data-overview-output-source]").click()
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "primary-agent")
  const reply = panel.locator('.trace-output [data-content-message-index="0"]')
  await expect(reply).toContainText(answer)
  await expect(reply).not.toContainText(label("spanContent.emptyValue"))
  await expect(reply.locator("[data-message-disclosure]")).toBeFocused()
  expect(unexpected).toEqual([])
})

test("direct output source matches assistant role casing before a trailing tool note", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 530 })
  await prepare(page)
  const answer = "The assistant reply"
  const unexpected = await publicTrace(
    page,
    primaryAgentOutputTrace(
      [
        { role: "Assistant", content: answer, finish_reason: "stop" },
        { role: "Tool", content: "Internal note - ticket 42" },
      ],
      answer
    )
  )
  await page.locator("[data-overview-output-source]").click()
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "primary-agent")
  const outputSection = panel.locator(".trace-output")
  const latest = panel.locator(
    '.trace-output > [data-content-message-index="1"]'
  )
  const history = outputSection.locator("[data-content-history]")
  const reply = history.locator('[data-content-message-index="0"]')
  await expect(latest).toContainText("Internal note - ticket 42")
  await expect(latest.locator("[data-message-disclosure]")).toHaveAttribute(
    "aria-expanded",
    "true"
  )
  await expect(history).toHaveJSProperty("open", true)
  await expect(reply).toContainText(answer)
  await expect(reply).toBeFocused()
  await expect(reply).toBeInViewport({ ratio: 1 })
  expect(unexpected).toEqual([])
})

test("direct output source ignores ineligible reasoning records with matching text", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 530 })
  await prepare(page)
  const answer = "Answer"
  const unexpected = await publicTrace(
    page,
    primaryAgentOutputTrace(
      [
        { role: "assistant", content: answer },
        { type: "reasoning", role: "assistant", content: answer },
      ],
      answer
    )
  )
  const source = page.locator("[data-overview-output-source]")
  await source.focus()
  await page.keyboard.press("Enter")
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "primary-agent")
  const outputSection = panel.locator(".trace-output")
  const latest = outputSection.locator('[data-content-message-index="1"]')
  const history = outputSection.locator("[data-content-history]")
  const reply = history.locator('[data-content-message-index="0"]')
  await expect(latest).toContainText(answer)
  await expect(latest.locator("[data-message-disclosure]")).toHaveAttribute(
    "aria-expanded",
    "true"
  )
  await expect(latest.locator("[data-message-disclosure]")).not.toBeFocused()
  await expect(history).toHaveJSProperty("open", true)
  await expect(reply).toContainText(answer)
  await expect(reply).toBeFocused()
  await expect(reply).toBeInViewport({ ratio: 1 })
  expect(unexpected).toEqual([])
})

test("direct output source navigation focuses the preview assistant reply", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 530 })
  await prepare(page)
  const answer = "The library closes at 5 pm on Saturday."
  const output = [
    {
      role: "assistant",
      content: answer,
      finish_reason: "stop",
    },
    { role: "tool", content: "Internal note - ticket 42" },
  ]
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [
      { ...trace.spans[0], attributes: { "gen_ai.span.kind": "AGENT" } },
      {
        ...root,
        span_id: "primary-agent",
        parent_span_id: "root",
        name: "Primary agent",
        attributes: {
          "gen_ai.span.kind": "AGENT",
          "gen_ai.operation.name": "invoke_agent",
          "gen_ai.input.messages": JSON.stringify([
            { role: "user", content: "What time does the library close?" },
          ]),
          "gen_ai.output.messages": JSON.stringify(output),
        },
      },
    ],
    semantics: {
      ...trace.semantics!,
      output: answer,
      ioSources: {
        output: {
          spanId: "primary-agent",
          rule: "primary_agent_output_final_assistant",
        },
      },
    },
  })
  await expect(page.locator("[data-trace-overview-output]")).toContainText(
    answer
  )
  const search = page.getByPlaceholder("Search span name, ID, or scene...")
  const activeFilter = page.getByRole("button", {
    name: label("nativeSpanFilters.removeCondition").replace(
      "{{label}}",
      label("nativeSpanFilters.errors")
    ),
    exact: true,
  })
  await search.fill("Primary agent")
  await page
    .getByRole("button", {
      name: label("nativeSpanFilters.errors"),
      exact: true,
    })
    .click()
  await expect(search).toHaveValue("Primary agent")
  await expect(activeFilter).toBeVisible()
  const source = page.locator("[data-overview-output-source]")
  await source.focus()
  await page.keyboard.press("Enter")
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "primary-agent")
  await expect(search).toHaveValue("Primary agent")
  await expect(activeFilter).toBeVisible()
  await expect(page.getByTestId("filtered-selection-notice")).toBeVisible()
  const outputSection = panel.locator(".trace-output")
  const latest = outputSection.locator('[data-content-message-index="1"]')
  const history = outputSection.locator("[data-content-history]")
  const reply = history.locator('[data-content-message-index="0"]')
  await expect(latest).toContainText("Internal note - ticket 42")
  await expect(latest.locator("[data-message-disclosure]")).toHaveAttribute(
    "aria-expanded",
    "true"
  )
  await expect(history).toHaveJSProperty("open", true)
  await expect(reply).toBeFocused()
  await expect(reply).toContainText(answer)
  await expect(reply).toBeInViewport({ ratio: 1 })
  await page.getByRole("button", { name: "Back to trace" }).press("Enter")
  await expect(source).toBeFocused()
  await expect(search).toHaveValue("Primary agent")
  await expect(activeFilter).toBeVisible()
  await source.click()
  await expect(panel).toHaveAttribute("data-span-id", "primary-agent")
  await expect(search).toHaveValue("Primary agent")
  await expect(activeFilter).toBeVisible()
  await expect(history).toHaveJSProperty("open", true)
  await expect(reply).toBeFocused()
  await expect(reply).toBeInViewport({ ratio: 1 })
  await page.getByRole("button", { name: "Back to trace" }).click()
  await expect(source).toBeFocused()
  await expect(search).toHaveValue("Primary agent")
  await expect(activeFilter).toBeVisible()
  expect(unexpected).toEqual([])
})

for (const position of [5, 9, 101]) {
  for (const trigger of ["click", "keyboard"] as const) {
    test(`direct output source via ${trigger} shows reply #${position} with five history cards`, async ({
      page,
    }) => {
      await page.setViewportSize({ width: 1280, height: 530 })
      await prepare(page)
      const unexpected = await publicTrace(page, replyHistoryTrace(position))
      const source = page.locator("[data-overview-output-source]")
      if (trigger === "keyboard") {
        await source.focus()
        await page.keyboard.press("Enter")
      } else {
        await source.click()
      }
      const panel = page.getByTestId("native-span-detail")
      await expect(panel).toHaveAttribute("data-span-id", "primary-agent")
      await page.evaluate(
        () =>
          new Promise<void>((resolve) => {
            requestAnimationFrame(() => {
              requestAnimationFrame(() => resolve())
            })
          })
      )
      const history = panel.locator(".trace-output [data-content-history]")
      const cards = history.locator("[data-content-message-index]")
      await expect(history).toHaveJSProperty("open", true)
      await expect(cards).toHaveCount(5)
      const reply = history.locator(
        `[data-content-message-index="${position - 1}"]`
      )
      await expect(reply).toContainText(libraryAnswer)
      await expect(reply.locator("[data-message-number]")).toHaveText(
        `#${position}`
      )
      await expect(reply).toBeFocused()
      await expect(reply).toBeInViewport({ ratio: 1 })
      const latest = panel.locator(
        `.trace-output > [data-content-message-index="${position}"]`
      )
      await expect(latest).toContainText("Internal note - ticket 42")
      await expect(latest.locator("[data-message-number]")).toHaveText(
        `#${position + 1}`
      )
      if (position > 5) {
        const controls = history.locator("[data-trace-record-controls]")
        await expect(controls).toContainText(`Showing 5 of ${position}`)
        await controls.getByRole("button", { name: /Load \d+ earlier/ }).click()
        await expect(cards).toHaveCount(position === 9 ? 9 : 10)
      }
      expect(unexpected).toEqual([])
    })
  }
}

for (const trigger of ["click", "keyboard"] as const) {
  test(`direct output source via ${trigger} reveals reply #101 without user input`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 530 })
    await prepare(page)
    const unexpected = await publicTrace(
      page,
      replyHistoryTrace(101, { includeInput: false })
    )
    const source = page.locator("[data-overview-output-source]")
    if (trigger === "keyboard") {
      await source.focus()
      await page.keyboard.press("Enter")
    } else {
      await source.click()
    }
    const panel = page.getByTestId("native-span-detail")
    await expect(panel).toHaveAttribute("data-span-id", "primary-agent")
    await expect(panel.locator('[data-conversation-io="input"]')).toHaveCount(0)
    const output = panel.locator(".trace-output")
    const history = output.locator("[data-content-history]")
    const cards = history.locator("[data-content-message-index]")
    await expect(history).toHaveJSProperty("open", true)
    await expect(cards).toHaveCount(5)
    const reply = history.locator('[data-content-message-index="100"]')
    await expect(reply).toContainText(libraryAnswer)
    await expect(reply.locator("[data-message-number]")).toHaveText("#101")
    await expect(reply).toBeFocused()
    await expect(reply).toBeInViewport({ ratio: 1 })
    const latest = output.locator('[data-content-message-index="101"]')
    await expect(latest).toContainText("Internal note - ticket 42")
    await expect(latest.locator("[data-message-number]")).toHaveText("#102")
    const controls = history.locator("[data-trace-record-controls]")
    await expect(controls).toContainText("Showing 5 of 101")
    await controls.getByRole("button", { name: /Load \d+ earlier/ }).click()
    await expect(cards).toHaveCount(10)
    await page.getByRole("button", { name: "Back to trace" }).click()
    await expect(source).toBeFocused()
    expect(unexpected).toEqual([])
  })
}

test("direct output source keeps mixed output positions when reaching reply #102", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 530 })
  await prepare(page)
  const unexpected = await publicTrace(
    page,
    replyHistoryTrace(101, { prependReasoning: true })
  )
  await page.locator("[data-overview-output-source]").click()
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "primary-agent")
  const output = panel.locator(".trace-output")
  const history = output.locator("[data-content-history]")
  const cards = history.locator("[data-content-message-index]")
  await expect(history).toHaveJSProperty("open", true)
  await expect(cards).toHaveCount(5)
  const reply = history.locator('[data-content-message-index="101"]')
  await expect(reply).toContainText(libraryAnswer)
  await expect(reply.locator("[data-message-number]")).toHaveText("#102")
  await expect(reply).toBeFocused()
  await expect(reply).toBeInViewport({ ratio: 1 })
  const latest = output.locator('[data-content-message-index="102"]')
  await expect(latest).toContainText("Internal note - ticket 42")
  await expect(latest.locator("[data-message-number]")).toHaveText("#103")
  await expect(history.locator("[data-trace-record-controls]")).toContainText(
    "Showing 5 of 102"
  )
  expect(unexpected).toEqual([])
})

test("legacy preview output follows the leaf that supplied it", async ({
  page,
}) => {
  await prepare(page)
  const leaf = {
    ...root,
    span_id: "leaf",
    parent_span_id: "root",
    name: "Recorded leaf output",
  }
  const unexpected = await publicTrace(page, {
    ...trace,
    semantics: undefined,
    spans: [
      { ...root, attributes: { "openinference.span.kind": "AGENT" } },
      leaf,
    ],
  })
  await page.locator("[data-overview-output-source]").click()
  await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
    "data-span-id",
    "leaf"
  )
  await expect(
    page.locator('[data-conversation-io="output"] [data-message-disclosure]')
  ).toHaveAttribute("aria-expanded", "true")
  expect(unexpected).toEqual([])
})

test("legacy structured output opens the same indexed tree at a leaf without input", async ({
  page,
}) => {
  await prepare(page)
  const output = [{ result: { passed: false } }, { result: { passed: true } }]
  const unexpected = await publicTrace(page, {
    ...trace,
    semantics: undefined,
    spans: [
      { ...root, attributes: { "openinference.span.kind": "AGENT" } },
      {
        ...root,
        span_id: "legacy-leaf",
        parent_span_id: "root",
        attributes: {
          "gen_ai.operation.name": "chat",
          "gen_ai.output.messages": JSON.stringify(output),
        },
      },
    ],
  })
  const preview = page.locator("[data-trace-overview-output]")
  await expect(preview.locator('[data-json-path="$[0]"]')).toBeVisible()
  await preview.locator("[data-overview-output-source]").click()
  const source = page.getByTestId("native-span-detail")
  await expect(source).toHaveAttribute("data-span-id", "legacy-leaf")
  await expect(source.locator("[data-content-toolbar]")).toHaveCount(1)
  for (const index of [0, 1]) {
    await expect(source.locator(`[data-json-path="$[${index}]"]`)).toBeVisible()
  }
  await source.locator('[data-json-path="$[0].result"] > button').click()
  await expect(
    source.locator('[data-json-path="$[0].result.passed"] [data-json-value]')
  ).toHaveText("false")
  expect(unexpected).toEqual([])
})

test("legacy ambiguous outputs do not promote a nested model draft", async ({
  page,
}) => {
  await prepare(page)
  const primaryAgent = {
    ...root,
    span_id: "primary-agent",
    parent_span_id: "root",
    name: "Primary agent",
    attributes: {
      "gen_ai.span.kind": "AGENT",
      "gen_ai.output.messages": JSON.stringify([
        { role: "assistant", content: "Final answer" },
      ]),
    },
  }
  const nestedModel = {
    ...root,
    span_id: "nested-model",
    parent_span_id: "primary-agent",
    name: "Intermediate model",
    attributes: {
      "gen_ai.span.kind": "LLM",
      "gen_ai.output.messages": JSON.stringify([
        { role: "assistant", content: "Intermediate draft" },
      ]),
    },
  }
  const unexpected = await publicTrace(page, {
    ...trace,
    semantics: undefined,
    spans: [{ ...root, attributes: {} }, primaryAgent, nestedModel],
  })
  const overview = page.locator("[data-trace-overview-output]")
  await expect(overview).toContainText(label("traceProcess.unreportedContent"))
  await expect(overview).not.toContainText("Final answer")
  await expect(overview).not.toContainText("Intermediate draft")
  await expect(overview.locator("[data-overview-output-source]")).toHaveCount(0)
  expect(unexpected).toEqual([])
})

test("canonical output with unproven span provenance remains fully readable and copyable in the overview", async ({
  page,
}) => {
  await prepare(page)
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"])
  const canonical = {
    result: "trace-level canonical result",
    source: { nested: { zero: 0, disabled: false, absent: null } },
  }
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [
      root,
      {
        ...root,
        span_id: "trace-output-record",
        parent_span_id: "root",
        attributes: { "langfuse.trace.output": JSON.stringify(canonical) },
      },
    ],
    semantics: { ...trace.semantics!, input, output: canonical },
  })
  const overview = page.locator("[data-trace-overview-output]")
  await expect(overview.locator("[data-overview-output-source]")).toHaveCount(0)
  await expect(overview.locator("[data-json-outline]")).toBeVisible()
  await overview
    .getByRole("button", { name: label("traceLabels.expandAll"), exact: true })
    .click()
  await expect(overview).toContainText("false")
  await expect(overview).toContainText("null")
  await expect(overview.locator("[data-content-tree]")).toHaveCSS(
    "max-height",
    "none"
  )
  await overview
    .getByRole("button", {
      name: label("spanContent.copyContent"),
      exact: true,
    })
    .click()
  await expect
    .poll(() => page.evaluate(() => navigator.clipboard.readText()))
    .toBe(JSON.stringify(canonical, null, 2))
  await expect(page.getByTestId("native-span-detail")).toHaveCount(0)
  expect(unexpected).toEqual([])
})

test("root detail shortcuts restore focus to the destination tab after the process was already visited", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 1000 })
  await prepare(page)
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [root],
    semantics: { ...trace.semantics!, input, output },
  })
  const processTab = page.getByRole("button", {
    name: label("traceProcess.tab"),
    exact: true,
  })
  const previewTab = page.getByRole("button", {
    name: label("traceLabels.preview"),
    exact: true,
  })
  await processTab.click()
  for (const [shortcut, destination] of [
    ["traceProcess.viewOverview", previewTab],
    ["traceProcess.viewProcess", processTab],
  ] as const) {
    await page
      .locator('[data-testid="native-chain-span"][data-span-id="root"]')
      .click()
    const button = page
      .locator("[data-root-detail-navigation]")
      .getByRole("button", { name: label(shortcut), exact: true })
    await button.focus()
    await page.keyboard.press("Enter")
    await expect(destination).toBeFocused()
  }
  expect(unexpected).toEqual([])
})

for (const owner of ["root", "leaf"] as const) {
  test(`legacy ${owner} output navigation uses the original SDK payload over derived messages`, async ({
    page,
  }) => {
    await prepare(page)
    await page.context().grantPermissions(["clipboard-read", "clipboard-write"])
    const original = {
      answer: "original SDK response",
      extra: { values: [false, 0, null] },
    }
    const originalEnvelope = "\n" + JSON.stringify(original, null, 4)
    const source = {
      ...root,
      span_id: owner,
      parent_span_id: owner === "leaf" ? "root" : undefined,
      attributes: {
        "gen_ai.output.messages": JSON.stringify([
          { role: "assistant", content: "derived representation" },
        ]),
        "langfuse.observation.output": originalEnvelope,
        "aivision.normalization.sources": {
          "gen_ai.output.messages": "langfuse.observation.output",
        },
      },
    }
    const unexpected = await publicTrace(page, {
      ...trace,
      semantics: undefined,
      spans:
        owner === "root" ? [source] : [{ ...root, attributes: {} }, source],
    })
    const overview = page.locator("[data-trace-overview-output]")
    await expect(overview).toContainText("original SDK response")
    await expect(overview).not.toContainText("derived representation")
    await overview.locator("[data-overview-output-source]").click()
    await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
      "data-span-id",
      owner
    )
    await page
      .getByRole("button", { name: label("traceView.raw"), exact: true })
      .click()
    await page
      .getByTestId("trace-io-output")
      .getByRole("button", { name: label("common.copy"), exact: true })
      .first()
      .click()
    await expect
      .poll(() => page.evaluate(() => navigator.clipboard.readText()))
      .toBe(originalEnvelope)
    expect(unexpected).toEqual([])
  })
}

test("canonical null remains distinct from missing output in the overview and copy", async ({
  page,
}) => {
  await prepare(page)
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"])
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [{ ...root, attributes: {} }],
    semantics: { ...trace.semantics!, output: null, outputState: "empty" },
  })
  const overview = page.locator("[data-trace-overview-output]")
  await expect(overview).toContainText("null")
  await overview
    .getByRole("button", {
      name: label("spanContent.copyContent"),
      exact: true,
    })
    .click()
  await expect
    .poll(() => page.evaluate(() => navigator.clipboard.readText()))
    .toBe("null")
  expect(unexpected).toEqual([])
})
