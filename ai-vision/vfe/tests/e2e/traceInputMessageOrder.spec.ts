import { expect, test } from "@playwright/test"
import { prepare, publicTrace, trace } from "./traceLabs.fixtures"

test("reverses the full model input history before limiting visible messages", async ({
  page,
}, info) => {
  await prepare(page)
  const historyMessages = Array.from({ length: 19 }, (_, index) => ({
    role: index % 2 === 0 ? "system" : "assistant",
    content: `Recorded context ${index + 1}`,
  }))
  const messages = [
    ...historyMessages,
    { role: "user", content: "Review the rollout plan." },
  ]
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: trace.spans.map((span) =>
      span.span_id === "model"
        ? {
            ...span,
            attributes: {
              ...span.attributes,
              "gen_ai.input.messages": messages,
              "gen_ai.output.messages": [
                { role: "assistant", content: "Rollout checks passed." },
              ],
            },
          }
        : span
    ),
  })

  await page
    .locator('[data-testid="native-chain-span"][data-span-id="model"]')
    .click()
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "model")
  const input = panel.locator('[data-conversation-io="input"]')
  await input.locator("[data-message-disclosure]").click()
  const history = input.locator("[data-content-history]")
  await history.getByText("Other input messages (19)", { exact: true }).click()
  const numbers = history.locator("[data-message-number]")

  await expect(numbers).toHaveText(["#1", "#2", "#3", "#4", "#5"])
  await history.screenshot({ path: info.outputPath("oldest-first.png") })
  const newestFirst = history.getByRole("button", { name: "Show newest first" })
  await expect(newestFirst).toBeVisible()
  await newestFirst.focus()
  await newestFirst.press("Enter")
  await expect(numbers).toHaveText(["#19", "#18", "#17", "#16", "#15"])
  const oldestFirst = history.getByRole("button", { name: "Show oldest first" })
  await expect(oldestFirst).toBeFocused()
  await expect(
    history.locator('[data-content-message-index="18"]')
  ).toContainText("Recorded context 19")
  await expect(input.locator("[data-message-header]").first()).toContainText(
    "#20"
  )
  await expect(input).toContainText("Review the rollout plan.")
  await expect(panel.locator('[data-conversation-io="output"]')).toContainText(
    "Rollout checks passed."
  )
  await history.screenshot({ path: info.outputPath("newest-first.png") })

  // Collapsing the primary input should not forget the selected order.
  const inputDisclosure = input.locator("[data-message-disclosure]")
  await inputDisclosure.click()
  await expect(history).toHaveCount(0)
  await inputDisclosure.click()
  await history.getByText("Other input messages (19)", { exact: true }).click()
  await expect(oldestFirst).toBeVisible()
  await expect(numbers).toHaveText(["#19", "#18", "#17", "#16", "#15"])

  await history
    .getByRole("button", { name: "Load 5 more", exact: true })
    .click()
  await expect(numbers).toHaveText(
    Array.from({ length: 10 }, (_, index) => `#${19 - index}`)
  )
  await oldestFirst.click()
  await expect(numbers).toHaveText(
    Array.from({ length: 10 }, (_, index) => `#${index + 1}`)
  )
  await newestFirst.click()
  await page
    .locator('[data-testid="native-chain-span"][data-span-id="root"]')
    .click()
  await page
    .locator('[data-testid="native-chain-span"][data-span-id="model"]')
    .click()
  await inputDisclosure.click()
  await history.getByText("Other input messages (19)", { exact: true }).click()
  await expect(newestFirst).toBeVisible()
  await expect(numbers).toHaveText(["#1", "#2", "#3", "#4", "#5"])
  expect(unexpected).toEqual([])
})
