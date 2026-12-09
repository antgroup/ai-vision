import { expect, test } from "@playwright/test"
import { prepare, publicTrace, trace, uiText } from "./traceLabs.fixtures"

test("Enhanced Input previews and opens the selected LangChain message, not the latest message", async ({
  page,
  context,
}, info) => {
  await prepare(page)
  await context.grantPermissions(["clipboard-read", "clipboard-write"])
  const earlier =
    "[User message sent at: 2026-12-08 16:29:52 +08:00]\nCheck the original draft. " +
    "Keep the original wording. ".repeat(12) +
    "End of the earlier message."
  const latest =
    "[User message sent at: 2026-12-08 16:32:05 +08:00]\nProceed with the revised draft."
  const human = (content: string) => ({
    lc: 1,
    type: "constructor",
    id: ["langchain", "schema", "messages", "HumanMessage"],
    kwargs: { type: "human", content },
  })
  const messages = [
    human(earlier),
    ...Array.from({ length: 13 }, (_, index) => ({
      role: "assistant",
      content: `Context ${index + 1}`,
    })),
    human(latest),
  ]
  const root = trace.spans[0]
  const other = trace.spans[2]
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [
      {
        ...root,
        attributes: { "langfuse.observation.input": JSON.stringify(messages) },
      },
      {
        ...other,
        attributes: {
          ...other.attributes,
          "langfuse.observation.input": JSON.stringify([human(latest)]),
        },
      },
    ],
    semantics: { ...trace.semantics!, input: messages },
  })

  const summary = page.getByTestId("trace-user-input")
  const preview = summary.getByTestId("trace-user-input-content")
  await expect(preview).toContainText("#15")
  await expect(preview).toContainText(latest)
  await summary.screenshot({ path: info.outputPath("latest-message.png") })

  const source = summary.getByRole("combobox", { name: "Input record" })
  await expect(source).toHaveCount(0)
  const changeRecord = summary.locator("[data-user-input-record] > summary")
  await expect(changeRecord).toContainText("Input record")
  await expect(changeRecord).toContainText(root.name)
  const picker = summary.getByRole("combobox", { name: "User message" })
  await expect(summary.getByText("User message", { exact: true })).toBeVisible()
  await expect(picker.locator("option")).toHaveCount(2)
  await expect(picker).toHaveValue("14")
  await picker.selectOption("0")
  await expect(preview).toContainText("#1")
  await expect(preview).toContainText("16:29:52 +08:00")
  await expect(preview).toContainText("Check the original draft.")
  await expect(preview).not.toContainText("End of the earlier message.")
  await expect(preview).not.toContainText("16:32:05")
  await summary.screenshot({ path: info.outputPath("earlier-message.png") })
  await summary
    .getByRole("button", { name: "Copy message", exact: true })
    .click()
  await expect
    .poll(() => page.evaluate(() => navigator.clipboard.readText()))
    .toBe(earlier)

  await changeRecord.focus()
  await changeRecord.press("Enter")
  await expect(source).toBeVisible()
  await expect(source.locator("option:checked")).toHaveText(`1. ${root.name}`)
  await source.selectOption("model")
  await expect(changeRecord).toContainText(other.name)
  await expect(picker).toHaveCount(0)
  await expect(preview).toContainText(latest)
  await source.selectOption("root")
  await expect(picker).toHaveValue("14")
  await picker.selectOption("0")
  await summary
    .getByRole("button", {
      name: uiText("en-US", "traceProcess.viewMessage"),
      exact: true,
    })
    .click()
  // Only the model call enters the process timeline in this fixture. The
  // original root message must still open in full, not jump to the latest turn.
  await expect(preview).toHaveAttribute("data-user-input-full-message", "true")
  await expect(preview).toContainText(earlier)
  await expect(preview).not.toContainText("16:32:05")
  await summary
    .getByRole("button", { name: uiText("en-US", "traceUserInput.showLess") })
    .click()
  await expect(preview).not.toContainText("End of the earlier message.")
  expect(unexpected).toEqual([])
})

test("one labeled message picker handles a long history in a narrow trace pane", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 390, height: 850 })
  await prepare(page)
  const messages = Array.from({ length: 30 }, (_, index) => [
    { role: "assistant", content: `Context before turn ${index + 1}` },
    { role: "user", content: `User request ${index + 1}` },
  ]).flat()
  const root = trace.spans[0]
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [
      {
        ...root,
        attributes: { "langfuse.observation.input": JSON.stringify(messages) },
      },
    ],
    semantics: { ...trace.semantics!, input: messages },
  })
  const summary = page.getByTestId("trace-user-input")
  const picker = summary.getByRole("combobox", { name: "User message" })
  const preview = summary.getByTestId("trace-user-input-content")
  await expect(summary.getByRole("combobox")).toHaveCount(1)
  await expect(picker.locator("option")).toHaveCount(30)
  await expect(picker).toHaveValue("59")
  await expect(preview).toContainText("#60")
  await picker.selectOption("1")
  await expect(preview).toContainText("#2")
  await expect(preview).toContainText("User request 1")
  await expect(
    summary.getByRole("combobox", { name: "Input record" })
  ).toHaveCount(0)
  expect(
    await summary.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)
  ).toBe(true)
  expect(unexpected).toEqual([])
  await summary.screenshot({
    path: info.outputPath("narrow-message-picker.png"),
  })
})
