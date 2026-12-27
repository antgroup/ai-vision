import { expect, type Locator } from "@playwright/test"
import { uiText } from "./e2e/traceLabs.fixtures"
import type { Span } from "./e2e-platform/platform.fixture"

type RecordValue = Record<string, unknown>

async function expandPreview(section: Locator) {
  // Expand containers before looking for truncated values inside them.
  const collapsed = section.locator(
    'button[aria-expanded="false"]:not([aria-haspopup])'
  )
  while (await collapsed.count()) {
    const id = await collapsed.first().getAttribute("aria-controls")
    await collapsed.first().click()
    if (id)
      await expect(
        section.locator(`button[aria-controls="${id}"]`)
      ).toHaveAttribute("aria-expanded", "true")
  }
  const preview = section.getByRole("button", {
    name: /^(?:Show all \(|展开全部)/,
  })
  if (await preview.count()) await preview.click()
  const longStrings = section.getByRole("button", { name: /^\.\.\.expand \(/ })
  while (await longStrings.count()) await longStrings.first().click()
  const longMetadata = section.locator("span.line-clamp-2.cursor-pointer")
  while (await longMetadata.count()) await longMetadata.first().click()
}

async function assertJsonRendered(content: Locator, value: unknown) {
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value)
    if (!entries.length) {
      await expect(content).toContainText(Array.isArray(value) ? "[" : "{")
      await expect(content).toContainText(Array.isArray(value) ? "]" : "}")
    }
    for (const [key, child] of entries) {
      await expect(content).toContainText(`${JSON.stringify(key)}:`)
      await assertJsonRendered(content, child)
    }
  } else {
    const literal = content
      .getByText(JSON.stringify(value), { exact: true })
      .first()
    if (typeof value === "string" && !(await literal.isVisible())) {
      // The detail response can replace the preview after the mode switch.
      // Inspect the current JSON tree, including any newly truncated values.
      const more = content
        .getByRole("button", { name: /^Show \d+ more characters?$/ })
        .first()
      await expect
        .poll(
          async () => {
            if (await more.isVisible()) await more.click()
            return literal.isVisible()
          },
          { message: "Full JSON string is visible after expansion" }
        )
        .toBe(true)
    }
    await expect(literal).toBeVisible()
  }
}

function chatMessages(value: unknown): RecordValue[] | undefined {
  if (!Array.isArray(value) || !value.length) return undefined
  return value.every(
    (item) =>
      item &&
      typeof item === "object" &&
      (typeof item.role === "string" ||
        ["human", "ai", "system", "tool"].includes(item.type))
  )
    ? (value as RecordValue[])
    : undefined
}

async function assertFormattedRendered(content: Locator, value: unknown) {
  const messages = chatMessages(value)
  if (messages) {
    for (const message of messages) {
      // Chat presentation omits transport keys and displays message content.
      const text = message.content
      if (typeof text === "string" && text.length)
        await expect(content).toContainText(text)
      else if (text !== undefined && text !== null && text !== "")
        await assertFormattedRendered(content, text)
    }
    return
  }
  if (value !== null && typeof value === "object") {
    const record = value as RecordValue
    if (!Array.isArray(value) && chatMessages(record.messages)) {
      await assertFormattedRendered(content, record.messages)
      const rest = Object.fromEntries(
        Object.entries(record).filter(([key]) => key !== "messages")
      )
      if (Object.keys(rest).length) await assertFormattedRendered(content, rest)
      return
    }
    const entries = Object.entries(value)
    if (!entries.length) await expect(content).toContainText("empty object")
    for (const [key, child] of entries) {
      const rows = content.getByRole("row").filter({
        has: content.page().getByRole("cell").getByText(key, { exact: true }),
      })
      if (child !== null && typeof child === "object") {
        await expect(rows.first()).toBeVisible()
        await assertFormattedRendered(content, child)
      } else {
        const text = typeof child === "string" ? child : JSON.stringify(child)
        const row = rows.first()
        await expect(row).toBeVisible()
        // Long values have a separate expansion button in the same cell.
        const cell = row.getByRole("cell").nth(1)
        const literal = cell.locator("[id]").first()
        await expect((await literal.count()) ? literal : cell).toHaveText(text)
      }
    }
  } else {
    await expect(content).toHaveText(
      typeof value === "string" ? value : JSON.stringify(value)
    )
  }
}

export async function expandDetailSection(scope: Locator, title: string) {
  const section = scope.locator(
    `[data-testid="trace-detail-section"][data-section-title="${title}"]`
  )
  await expect(section).toBeVisible()
  const toggle = section.locator("button[aria-expanded][aria-controls]").first()
  if ((await toggle.getAttribute("aria-expanded")) === "false")
    await toggle.click()
  await expect(toggle).toHaveAttribute("aria-expanded", "true")
  const id = await toggle.getAttribute("aria-controls")
  await expect(section.locator(`[id="${id}"]`)).toBeVisible()
  return section
}

async function assertCopied(button: Locator, expected: string) {
  const page = button.page()
  // Input and output can be identical. A stale clipboard must not pass.
  await page.evaluate(() => navigator.clipboard.writeText("SDK copy sentinel"))
  await button.click()
  await expect
    .poll(() => page.evaluate(() => navigator.clipboard.readText()))
    .toBe(expected)
}

async function assertEnhancedIO(
  scope: Locator,
  field: "input" | "output",
  value: unknown
) {
  const page = scope.page()
  if ((await scope.getAttribute("data-testid")) !== "native-span-detail") {
    const overview = scope.locator("[data-trace-overview-output]")
    if (field === "output" && (await overview.count())) {
      await expect(overview).toBeVisible()
      await expect(
        overview.getByRole("heading", {
          name: uiText("en-US", "nativeSpanUsage.output"),
          exact: true,
        })
      ).toBeVisible()
      if (value === null) {
        await expect(overview).toContainText(
          new RegExp(
            `null|${uiText("en-US", "traceProcess.unreportedContent")}`
          )
        )
        return
      }
      // The overview intentionally shows an excerpt. Check a visible source
      // field or short text, then copy and compare the complete value.
      const first =
        typeof value === "object" && !Array.isArray(value)
          ? Object.entries(value)[0]
          : undefined
      if (first) await expect(overview).toContainText(first[0])
      const sample = first ? first[1] : value
      if (
        sample === null ||
        typeof sample === "number" ||
        typeof sample === "boolean" ||
        (typeof sample === "string" &&
          sample.trim().length > 0 &&
          sample.length <= 220 &&
          !sample.includes("```"))
      ) {
        await expect(overview).toContainText(String(sample))
      }
      await assertCopied(
        overview.getByRole("button", {
          name: uiText("en-US", "spanContent.copyContent"),
          exact: true,
        }),
        typeof value === "string" ? value : JSON.stringify(value, null, 2)
      )
      return
    }
    if (field === "input")
      await expandDetailSection(
        scope,
        uiText("en-US", "traceLabels.originalInput")
      )
    const section = scope.getByTestId(`trace-io-${field}`)
    await expect(section).toBeVisible()
    await expandPreview(section)
    if (value === null) await expect(section).toContainText("Unknown")
    else
      await assertFormattedRendered(
        section.getByTestId("trace-io-content"),
        value
      )
    return
  }
  const enhancement = scope.getByTestId("span-content-enhancement")
  await expect(enhancement).toBeVisible()
  const conversation =
    (await enhancement.getAttribute("data-content-kind")) === "conversation"
  const section = conversation
    ? enhancement.locator(`section[data-conversation-io="${field}"]`)
    : enhancement.locator("section").filter({
        has: page.getByRole("heading", {
          name: uiText(
            "en-US",
            field === "input" ? "spanContent.arguments" : "spanContent.result"
          ),
          exact: true,
        }),
      })
  await expect(section).toBeVisible()
  if (conversation) {
    const disclosure = section.locator("[data-message-disclosure]")
    await expect(disclosure).toBeVisible()
    if ((await disclosure.getAttribute("aria-expanded")) === "false")
      await disclosure.click()
    await expect(disclosure).toHaveAttribute("aria-expanded", "true")
  }
  const excerpt = section.locator("[data-content-excerpt]")
  await expect(excerpt).toHaveCount(1)
  const semantic =
    conversation &&
    value &&
    typeof value === "object" &&
    !Array.isArray(value) &&
    "role" in value &&
    "content" in value
      ? (value as RecordValue).content
      : value
  const text =
    typeof semantic === "string" ? semantic : JSON.stringify(semantic, null, 2)
  const json = excerpt.getByRole("button", { name: "JSON", exact: true })
  if (await json.count()) {
    await json.click()
    await expect(json).toHaveAttribute("aria-pressed", "true")
  }
  const body = excerpt.locator("[data-content-body]")
  await expect(body).toHaveText(
    text === "" ? uiText("en-US", "spanContent.emptyValue") : text
  )
  // JSON can be shorter than the previous Tree. Use the rendered dimensions,
  // rather than a transient expand button left over from that presentation.
  if (
    await body.evaluate(
      (element) => element.scrollHeight > element.clientHeight + 1
    )
  ) {
    await excerpt
      .getByRole("button", {
        name: uiText("en-US", "spanContent.expandText"),
        exact: true,
      })
      .click()
  }
  await expect
    .poll(() =>
      body.evaluate(
        (element) => element.scrollHeight <= element.clientHeight + 1
      )
    )
    .toBe(true)
  await assertCopied(
    excerpt.getByRole("button", {
      name: uiText("en-US", "spanContent.copyContent"),
      exact: true,
    }),
    text
  )
}

/** Original Tree/JSON presentation and copy must retain the independent source value. */
export async function assertRenderedIO(
  scope: Locator,
  source: Span,
  fields: ("input" | "output")[] = ["input", "output"]
) {
  // Switching between Enhanced and Original reloads the real Trace detail.
  // Inspect both fields in each view before requesting another representation.
  const page = scope.page()
  const modes = page.getByTestId("trace-content-modes")
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"])
  await modes
    .getByRole("button", {
      name: uiText("en-US", "traceView.enhanced"),
      exact: true,
    })
    .click()
  for (const field of fields) {
    if (source[`${field}Present`])
      await assertEnhancedIO(scope, field, source[field])
  }
  await modes
    .getByRole("button", {
      name: uiText("en-US", "traceView.raw"),
      exact: true,
    })
    .click()
  for (const mode of [uiText("en-US", "traceView.tree"), "JSON"]) {
    const toggle = modes.getByRole("button", { name: mode, exact: true })
    await toggle.click()
    await expect(toggle).toHaveAttribute("aria-pressed", "true")
    for (const field of fields) {
      const value = source[field]
      const present = source[`${field}Present`]
      const originalValue = source[`${field}Wire`]
      const section = scope.getByTestId(`trace-io-${field}`)
      if (!present) {
        expect(value, "Absent IO must retain a null projection").toBeNull()
        await expect(section).toHaveCount(0)
        continue
      }
      await expect(section).toBeVisible()
      const content = section.getByTestId("trace-io-content")
      await expect(content).toBeVisible()
      // Original formats render structured values in the JSON tree, including
      // object/array strings. Copy still returns the received string verbatim.
      const renderedValue =
        typeof originalValue === "string" &&
        value !== null &&
        typeof value === "object"
          ? value
          : originalValue
      await expandPreview(section)
      if (mode !== "JSON" && typeof renderedValue === "string")
        await expect(content).toHaveText(renderedValue)
      else await assertJsonRendered(content, renderedValue)
      const copy =
        typeof originalValue === "string"
          ? originalValue
          : JSON.stringify(originalValue, null, 2)
      await assertCopied(
        section.getByTitle("Copy", { exact: true }).first(),
        copy
      )
    }
  }
}
