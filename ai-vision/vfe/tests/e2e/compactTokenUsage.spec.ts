import { expect, test, type Locator, type Page } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

const from = "2026-10-16T00:00:00.000Z"
const to = "2026-10-16T01:00:00.000Z"
const endpoint = "**/api/v1/spaces/space-a/signoz"
const fullUsage = {
  total: 123_542,
  input: 122_781,
  output: 761,
  cacheReadInput: 100_000,
  cacheWriteInput: 0,
  observationCount: 5,
}
const coverage = (reported: number, tokens: number) => ({
  billableCalls: 5,
  knownUsageCalls: reported,
  knownTokens: tokens,
  knownCostCalls: 0,
})
const reportedUsage = (value: number, reportedCalls: number) => ({
  total: { value, reportedCalls },
})
const fullEvidence = {
  usage: fullUsage,
  coverage: coverage(5, fullUsage.total),
  reportedUsage: reportedUsage(fullUsage.total, 5),
}

const traceRows = [
  { name: "Fully reported usage", trace_id: trace.traceId, ...fullEvidence },
  {
    name: "Partial usage fixture",
    trace_id: "partial-trace",
    usage: { ...fullUsage, total: null, unknownReason: "usage_missing" },
    coverage: coverage(3, 12_345),
    reportedUsage: reportedUsage(12_345, 3),
  },
  {
    name: "Nested usage fixture",
    trace_id: "nested-trace",
    usage: {
      ...fullUsage,
      total: null,
      unknownReason: "ambiguous_nested_generations",
    },
    coverage: coverage(5, 41_234),
    reportedUsage: reportedUsage(41_234, 5),
  },
]
const sessionUsage = { ...fullUsage, total: 10_425_903, input: 10_425_142 }
const sessions = [
  {
    session_id: "full-session",
    total_tokens: sessionUsage.total,
    usage: sessionUsage,
    coverage: coverage(5, sessionUsage.total),
  },
  {
    session_id: "partial-session",
    total_tokens: 999,
    usage: { ...sessionUsage, total: null, unknownReason: "usage_missing" },
    coverage: coverage(3, 1_585_627),
  },
  {
    session_id: "unknown-session",
    total_tokens: 999,
    usage: { total: null, observationCount: 5 },
    coverage: coverage(0, 0),
  },
  { session_id: "legacy-session", total_tokens: 999_950, input_tokens: 0 },
]

async function setup(page: Page, language: string, theme: string) {
  await prepare(page, language)
  await page.addInitScript(
    (theme) => localStorage.setItem("theme", theme),
    theme
  )
  await mcpPage(page, { navigate: false })
  const list = (data: unknown[]) => ({
    code: 0,
    data: {
      data,
      meta: {
        page: 1,
        limit: 20,
        totalItems: data.length,
        totalPages: 1,
        complete: true,
        sessionSemantics: "canonical-trace-v1",
      },
    },
  })
  await page.route(`${endpoint}/traces/list`, (route) =>
    route.fulfill({
      json: list(
        traceRows.map((row) => ({
          start_time_unix_nano: from,
          end_time_unix_nano: to,
          span_count: 5,
          ...row,
        }))
      ),
    })
  )
  await page.route(
    (url) =>
      url.pathname ===
      `/api/v1/spaces/space-a/signoz/trace/${trace.traceId}/detail`,
    (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            ...trace,
            semantics: { ...trace.semantics, ...fullEvidence },
          },
        },
      })
  )
  await page.route(`${endpoint}/sessions/list`, (route) =>
    route.fulfill({
      json: list(
        sessions.map((session) => ({
          ...session,
          created_at: from,
          last_activity: to,
          trace_count: 5,
          scenes: [],
        }))
      ),
    })
  )
  await page.route(`${endpoint}/*/io`, (route) =>
    route.fulfill({ json: { code: 0, data: { data: [] } } })
  )
  return new URLSearchParams({
    spaceId: "space-a",
    agent: "Codex",
    agent_uuid: "agent",
    from,
    to,
  })
}

async function expectDetails(
  page: Page,
  trigger: Locator,
  language: string,
  usage: typeof fullUsage
) {
  const tooltip = page.locator('[data-slot="tooltip-content"]').filter({
    hasText: uiText(language, "nativeSpanUsage.reportedCalls_other")
      .replace("{{reported}}", "5")
      .replace("{{total}}", "5"),
  })
  await expect(tooltip).toBeVisible()
  await expect(trigger).toHaveAttribute("aria-describedby", /.+/)
  for (const [label, value] of [
    ["total", usage.total],
    ["input", usage.input],
    ["output", usage.output],
    ["cacheRead", usage.cacheReadInput],
    ["cacheCreation", usage.cacheWriteInput],
  ] as const) {
    const detail = tooltip
      .locator("dl")
      .first()
      .getByText(uiText(language, `nativeSpanUsage.${label}`), { exact: true })
    await expect(detail.locator("+ dd")).toHaveText(
      value.toLocaleString(language)
    )
  }
  const bounds = (await tooltip.boundingBox())!
  const anchor = (await trigger.boundingBox())!
  const viewport = page.viewportSize()!
  expect(bounds.x).toBeGreaterThanOrEqual(0)
  expect(bounds.y).toBeGreaterThanOrEqual(0)
  expect(bounds.x + bounds.width).toBeLessThanOrEqual(viewport.width)
  expect(bounds.y + bounds.height).toBeLessThanOrEqual(viewport.height)
  expect(
    bounds.y + bounds.height <= anchor.y + 1 ||
      anchor.y + anchor.height <= bounds.y + 1
  ).toBe(true)
  return tooltip
}

for (const language of ["en-US", "zh-CN", "ja-JP"]) {
  for (const [theme, width] of [
    ["light", 1440],
    ["dark", 390],
  ] as const) {
    test(`${language} ${theme} ${width} shows compact Trace and Session usage with exact details`, async ({
      page,
    }, info) => {
      await page.setViewportSize({ width, height: 900 })
      await page.emulateMedia({ reducedMotion: "reduce" })
      const query = await setup(page, language, theme)
      const label = uiText(language, "nativeSpanUsage.breakdown")
      const partial = uiText(language, "nativeSpanUsage.partialCoverage")
        .replace("{{reported}}", "3")
        .replace("{{total}}", "5")
      const subtotal = uiText(language, "metrics.framework.knownSubtotalLabel")
      const overlap = uiText(language, "nativeSpanUsage.overlapCompact")
      const reported = uiText(language, "nativeSpanUsage.reportedCalls_other")
        .replace("{{reported}}", "5")
        .replace("{{total}}", "5")
      const row = (name: string) =>
        page.getByRole("row").filter({ hasText: name })
      const screenshot = (name: string) =>
        page.screenshot({
          path: info.outputPath(`${name}.png`),
          animations: "disabled",
        })

      await page.goto(`/trace?${query}`)
      await expect(page.locator("html")).toHaveClass(
        theme === "dark" ? /\bdark\b/ : /\blight\b/
      )
      const full = row("Fully reported usage")
      const traceName = full.getByText("Fully reported usage", { exact: true })
      const trigger = full.getByRole("button", { name: label, exact: true })
      await expect(full).toContainText("123.5K")
      await expect(full).not.toContainText("123,542")
      await expect(full).not.toContainText(reported)
      await expect(row("Partial usage fixture")).toContainText("12.3K")
      await expect(row("Partial usage fixture")).toContainText(partial)
      await expect(row("Partial usage fixture")).toContainText(subtotal)
      await expect(row("Nested usage fixture")).toContainText(overlap)
      if (language === "en-US" && width === 1440)
        await screenshot("trace-list-inline")
      await trigger.hover()
      const traceTooltip = await expectDetails(
        page,
        trigger,
        language,
        fullUsage
      )
      await screenshot("trace-list")
      await trigger.click()
      const dialog = page.getByRole("dialog", {
        name: uiText(language, "traceLabels.traceDetail"),
        exact: true,
      })
      await expect(dialog).toHaveCount(0)
      await expect(traceTooltip).toBeVisible()
      if (width === 1440) {
        const nameBounds = await traceName.boundingBox()
        if (!nameBounds) throw new Error("Trace name is not visible")
        await page.mouse.move(
          nameBounds.x + nameBounds.width / 2,
          nameBounds.y + nameBounds.height / 2,
          { steps: 20 }
        )
        await expect(trigger).toBeFocused()
        await expect(traceTooltip).toBeVisible()
      }
      await trigger.click()
      await expect(traceTooltip).toBeHidden()
      await trigger.click()
      await expect(traceTooltip).toBeVisible()
      await page.keyboard.press("Escape")
      await expect(traceTooltip).toBeHidden()

      if (width === 390) {
        const partialRow = row("Partial usage fixture")
        await partialRow
          .getByRole("button", { name: label, exact: true })
          .focus()
        const partialTooltip = page.locator('[data-slot="tooltip-content"]')
        await expect(partialTooltip).toBeVisible()
        await expect(partialRow).toContainText(partial)
        await expect(partialTooltip).toContainText("12,345")
        await expect(partialTooltip).toBeInViewport({ ratio: 1 })
        await screenshot("partial-trace-narrow")
        await page.keyboard.press("Escape")
        await expect(partialTooltip).toBeHidden()
      }

      await trigger.click()
      await expect(traceTooltip).toBeVisible()
      await traceName.click()
      await expect(traceTooltip).toBeHidden()
      const details = dialog.getByRole("button", { name: label, exact: true })
      const header = details.locator("..").locator("..")
      await expect(header).toContainText("123.5K")
      await expect(header).not.toContainText(reported)
      if (language === "en-US" && width === 1440)
        await screenshot("trace-detail-inline")
      await details.focus()
      const headerTooltip = await expectDetails(
        page,
        details,
        language,
        fullUsage
      )
      await screenshot("trace-detail")
      await page.keyboard.press("Escape")
      await expect(headerTooltip).toBeHidden()
      await expect(dialog).toBeVisible()

      query.set("view", "session")
      await page.goto(`/trace?${query}`)
      const session = row("full-session")
      await expect(session).toContainText("10.4M")
      await expect(session).not.toContainText(reported)
      await expect(row("partial-session")).toContainText("1.6M")
      await expect(row("partial-session")).toContainText(partial)
      await expect(row("unknown-session")).toContainText(
        uiText(language, "traceLabels.unknown")
      )
      await expect(row("unknown-session")).not.toContainText("999")
      await expect(row("legacy-session")).toContainText("1M")
      const sessionTrigger = session.getByRole("button", {
        name: label,
        exact: true,
      })
      if (language === "en-US" && width === 1440)
        await screenshot("session-list-inline")
      await sessionTrigger.hover()
      await expectDetails(page, sessionTrigger, language, sessionUsage)
      await screenshot("session-list")
      await sessionTrigger.click()
      await expect(page.locator("#native-session-detail-sheet")).toHaveCount(0)
    })
  }
}

for (const sample of [
  {
    name: "input only",
    attrs: { "gen_ai.usage.input_tokens": 12 },
    total: "Unknown",
    input: "12",
    output: "Unknown",
  },
  {
    name: "reported zero with derived buckets",
    attrs: {
      "gen_ai.usage.total_tokens": 0,
      "gen_ai.usage.input_tokens": 4,
      "gen_ai.usage.output_tokens": 6,
      "aivision.normalization.sources": JSON.stringify({
        "gen_ai.usage.input_tokens": "langfuse.exclusive_input_plus_cache",
        "gen_ai.usage.output_tokens":
          "langfuse.exclusive_output_plus_reasoning",
      }),
    },
    total: "0",
    input: "Unknown",
    output: "Unknown",
  },
]) {
  test(`legacy Trace exact breakdown: ${sample.name}`, async ({ page }) => {
    const query = await setup(page, "en-US", "light")
    await page.route(`${endpoint}/trace/${trace.traceId}/detail?*`, (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            ...trace,
            semantics: undefined,
            spans: [
              {
                ...trace.spans[0],
                attributes: {
                  ...sample.attrs,
                  "gen_ai.operation.name": "chat",
                  "gen_ai.request.model": "fixture-model",
                },
              },
            ],
          },
        },
      })
    )
    await page.goto(`/trace?${query}`)
    await page.getByText("Fully reported usage", { exact: true }).click()
    const dialog = page.getByRole("dialog", {
      name: uiText("en-US", "traceLabels.traceDetail"),
      exact: true,
    })
    await dialog
      .getByRole("button", {
        name: uiText("en-US", "nativeSpanUsage.breakdown"),
        exact: true,
      })
      .focus()
    const tooltip = page.locator('[data-slot="tooltip-content"]')
    await expect(tooltip).toBeVisible()
    for (const field of ["total", "input", "output"] as const) {
      const label = tooltip
        .locator("dl")
        .first()
        .getByText(uiText("en-US", `nativeSpanUsage.${field}`), { exact: true })
      await expect(label.locator("+ dd")).toHaveText(sample[field])
    }
  })
}

for (const fullyReported of [false, true]) {
  test(`legacy sibling calls preserve coverage: ${fullyReported ? "complete" : "mixed"}`, async ({
    page,
  }, testInfo) => {
    const query = await setup(page, "en-US", "light")
    await page.route(`${endpoint}/trace/${trace.traceId}/detail?*`, (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            ...trace,
            semantics: undefined,
            spans: [
              {
                ...trace.spans[0],
                attributes: { "gen_ai.operation.name": "invoke_agent" },
              },
              ...[
                {
                  "gen_ai.usage.input_tokens": 6,
                  "gen_ai.usage.output_tokens": 4,
                  "gen_ai.usage.total_tokens": 10,
                },
                {
                  "gen_ai.usage.input_tokens": 12,
                  ...(fullyReported
                    ? {
                        "gen_ai.usage.output_tokens": 8,
                        "gen_ai.usage.total_tokens": 20,
                      }
                    : {}),
                },
              ].map((attributes, index) => ({
                ...trace.spans[0],
                span_id: `legacy-call-${index}`,
                parent_span_id: trace.spans[0].span_id,
                attributes: {
                  ...attributes,
                  "gen_ai.operation.name": "chat",
                  "gen_ai.request.model": "fixture-model",
                },
              })),
            ],
          },
        },
      })
    )
    await page.goto(`/trace?${query}`)
    await page.getByText("Fully reported usage", { exact: true }).click()
    const dialog = page.getByRole("dialog", {
      name: uiText("en-US", "traceLabels.traceDetail"),
      exact: true,
    })
    const details = dialog.getByRole("button", {
      name: uiText("en-US", "nativeSpanUsage.breakdown"),
      exact: true,
    })
    const header = details.locator("..").locator("..")
    await expect(header).toContainText(
      fullyReported ? "30 tokens" : "10 tokens"
    )
    if (fullyReported) {
      await expect(header).not.toContainText("Known subtotal")
      await expect(header).not.toContainText("1/2 reported")
    } else {
      await expect(header).toContainText("Known subtotal")
      await expect(header).toContainText("1/2 reported")
    }
    await header
      .getByRole("button", {
        name: uiText("en-US", "nativeSpanUsage.breakdown"),
        exact: true,
      })
      .focus()
    const tooltip = page.locator('[data-slot="tooltip-content"]')
    await expect(tooltip).toBeVisible()
    for (const [field, value] of Object.entries({
      total: fullyReported ? "30" : "Unknown",
      input: "18",
      output: fullyReported ? "12" : "Unknown",
    })) {
      const label = tooltip
        .locator("dl")
        .first()
        .getByText(uiText("en-US", `nativeSpanUsage.${field}`), { exact: true })
      await expect(label.locator("+ dd")).toHaveText(value)
    }
    await expect(tooltip).toContainText(
      fullyReported
        ? "2 / 2 calls reported total tokens"
        : "1 / 2 calls reported total tokens"
    )
    if (!fullyReported)
      await expect(tooltip).toContainText(
        "Known subtotal: 10 tokens; complete total unknown"
      )
    await page.screenshot({
      path: testInfo.outputPath(
        `legacy-${fullyReported ? "complete" : "mixed"}.png`
      ),
    })
  })
}

for (const scenario of [
  {
    name: "unmeasured text_completion sibling",
    spans: [
      {
        span_id: "root",
        attributes: { "gen_ai.operation.name": "invoke_agent" },
      },
      {
        span_id: "chat-1",
        parent_span_id: "root",
        attributes: {
          "gen_ai.operation.name": "chat",
          "gen_ai.request.model": "fixture-model",
          "gen_ai.usage.input_tokens": 6,
          "gen_ai.usage.output_tokens": 4,
          "gen_ai.usage.total_tokens": 10,
        },
      },
      {
        span_id: "completion-2",
        parent_span_id: "root",
        attributes: { "gen_ai.operation.name": "text_completion" },
      },
    ],
    headerAmount: "10 tokens",
    headerBadges: ["Known subtotal", "1/2 reported"],
    forbiddenHeader: ["Possible overlap"],
    fields: { total: "Unknown", input: "Unknown", output: "Unknown" },
    notes: [
      "Known subtotal: 10 tokens; complete total unknown",
      "1 / 2 calls reported total tokens",
    ],
  },
  {
    name: "unmeasured openinference LLM sibling",
    spans: [
      {
        span_id: "root",
        attributes: { "gen_ai.operation.name": "invoke_agent" },
      },
      {
        span_id: "chat-1",
        parent_span_id: "root",
        attributes: {
          "gen_ai.operation.name": "chat",
          "gen_ai.request.model": "fixture-model",
          "gen_ai.usage.input_tokens": 6,
          "gen_ai.usage.output_tokens": 4,
          "gen_ai.usage.total_tokens": 10,
        },
      },
      {
        span_id: "openinference-2",
        parent_span_id: "root",
        attributes: { "openinference.span.kind": "LLM" },
      },
    ],
    headerAmount: "10 tokens",
    headerBadges: ["Known subtotal", "1/2 reported"],
    forbiddenHeader: ["Possible overlap"],
    fields: { total: "Unknown", input: "Unknown", output: "Unknown" },
    notes: [
      "Known subtotal: 10 tokens; complete total unknown",
      "1 / 2 calls reported total tokens",
    ],
  },
  {
    name: "non-model invoke_agent wrapper repeating child usage",
    spans: [
      {
        span_id: "root",
        attributes: {
          "gen_ai.operation.name": "invoke_agent",
          "gen_ai.usage.input_tokens": 6,
          "gen_ai.usage.output_tokens": 4,
          "gen_ai.usage.total_tokens": 10,
        },
      },
      {
        span_id: "tool-wrapper",
        parent_span_id: "root",
        attributes: {
          "gen_ai.operation.name": "execute_tool",
          "gen_ai.usage.input_tokens": 6,
          "gen_ai.usage.output_tokens": 4,
          "gen_ai.usage.total_tokens": 10,
        },
      },
      {
        span_id: "chat-1",
        parent_span_id: "tool-wrapper",
        attributes: {
          "gen_ai.operation.name": "chat",
          "gen_ai.request.model": "fixture-model",
          "gen_ai.usage.input_tokens": 6,
          "gen_ai.usage.output_tokens": 4,
          "gen_ai.usage.total_tokens": 10,
        },
      },
    ],
    headerAmount: "10 tokens",
    headerBadges: [],
    forbiddenHeader: ["Known subtotal", "Possible overlap", "20 tokens"],
    fields: { total: "10", input: "6", output: "4" },
    notes: ["1 / 1 call reported total tokens"],
  },
  {
    name: "nested chat spans preserve possible overlap",
    spans: [
      {
        span_id: "root",
        attributes: { "gen_ai.operation.name": "invoke_agent" },
      },
      {
        span_id: "parent-chat",
        parent_span_id: "root",
        attributes: {
          "gen_ai.operation.name": "chat",
          "gen_ai.request.model": "fixture-model",
          "gen_ai.usage.input_tokens": 6,
          "gen_ai.usage.output_tokens": 4,
          "gen_ai.usage.total_tokens": 10,
        },
      },
      {
        span_id: "child-chat",
        parent_span_id: "parent-chat",
        attributes: {
          "gen_ai.operation.name": "chat",
          "gen_ai.request.model": "fixture-model",
          "gen_ai.usage.input_tokens": 6,
          "gen_ai.usage.output_tokens": 4,
          "gen_ai.usage.total_tokens": 10,
        },
      },
    ],
    headerAmount: "20 tokens",
    headerBadges: ["Known subtotal", "Possible overlap"],
    forbiddenHeader: ["1/2 reported"],
    fields: { total: "Unknown", input: "Unknown", output: "Unknown" },
    notes: [
      "Known subtotal: 20 tokens; complete total unknown",
      "2 / 2 calls reported total tokens",
      uiText("en-US", "nativeSpanUsage.overlappingReportedUsage"),
    ],
  },
  {
    name: "ordinary span carrying model name and rollup excluded from model calls",
    spans: [
      {
        span_id: "root",
        attributes: { "gen_ai.operation.name": "invoke_agent" },
      },
      {
        span_id: "ordinary-rollup",
        parent_span_id: "root",
        attributes: {
          "gen_ai.request.model": "jev",
          "gen_ai.usage.total_tokens": 390,
        },
      },
      {
        span_id: "response",
        parent_span_id: "root",
        attributes: {
          "gen_ai.span.kind": "LLM",
          "gen_ai.request.model": "Qwen/Qwen2.5-7B-Instruct",
          "gen_ai.usage.input_tokens": 70,
          "gen_ai.usage.output_tokens": 20,
          "gen_ai.usage.total_tokens": 90,
        },
      },
    ],
    headerAmount: "90 tokens",
    headerBadges: [],
    forbiddenHeader: [
      "Known subtotal",
      "Possible overlap",
      "480",
      "1/2 reported",
    ],
    fields: { total: "90", input: "70", output: "20" },
    notes: ["1 / 1 call reported total tokens"],
  },
  {
    name: "heuristic_rule decision rollup excluded from model calls",
    spans: [
      {
        span_id: "root",
        attributes: { "gen_ai.operation.name": "invoke_agent" },
      },
      {
        span_id: "decision",
        parent_span_id: "root",
        attributes: {
          "agentic.decision.type": "heuristic_rule",
          "gen_ai.request.model": "jev",
          "gen_ai.usage.total_tokens": 390,
        },
      },
      {
        span_id: "response",
        parent_span_id: "root",
        attributes: {
          "gen_ai.span.kind": "LLM",
          "gen_ai.request.model": "Qwen/Qwen2.5-7B-Instruct",
          "gen_ai.usage.input_tokens": 70,
          "gen_ai.usage.output_tokens": 20,
          "gen_ai.usage.total_tokens": 90,
        },
      },
    ],
    headerAmount: "90 tokens",
    headerBadges: [],
    forbiddenHeader: [
      "Known subtotal",
      "Possible overlap",
      "480",
      "1/2 reported",
    ],
    fields: { total: "90", input: "70", output: "20" },
    notes: ["1 / 1 call reported total tokens"],
  },
  {
    name: "model_routing without model identifier excluded from model calls",
    spans: [
      {
        span_id: "root",
        attributes: { "gen_ai.operation.name": "invoke_agent" },
      },
      {
        span_id: "decision",
        parent_span_id: "root",
        attributes: {
          "agentic.decision.type": "model_routing",
          "gen_ai.usage.total_tokens": 390,
        },
      },
      {
        span_id: "response",
        parent_span_id: "root",
        attributes: {
          "gen_ai.span.kind": "LLM",
          "gen_ai.request.model": "Qwen/Qwen2.5-7B-Instruct",
          "gen_ai.usage.input_tokens": 70,
          "gen_ai.usage.output_tokens": 20,
          "gen_ai.usage.total_tokens": 90,
        },
      },
    ],
    headerAmount: "90 tokens",
    headerBadges: [],
    forbiddenHeader: [
      "Known subtotal",
      "Possible overlap",
      "480",
      "1/2 reported",
    ],
    fields: { total: "90", input: "70", output: "20" },
    notes: ["1 / 1 call reported total tokens"],
  },
  {
    name: "model-backed model_routing control included in model calls",
    spans: [
      {
        span_id: "root",
        attributes: { "gen_ai.operation.name": "invoke_agent" },
      },
      {
        span_id: "decision",
        parent_span_id: "root",
        attributes: {
          "agentic.decision.type": "model_routing",
          "agentic.decision.model": "jev-latest",
          "gen_ai.request.model": "jev-latest",
          "gen_ai.usage.input_tokens": 356,
          "gen_ai.usage.output_tokens": 34,
        },
      },
      {
        span_id: "response",
        parent_span_id: "root",
        attributes: {
          "gen_ai.span.kind": "LLM",
          "gen_ai.request.model": "Qwen/Qwen2.5-7B-Instruct",
          "gen_ai.usage.input_tokens": 70,
          "gen_ai.usage.output_tokens": 20,
          "gen_ai.usage.total_tokens": 90,
        },
      },
    ],
    headerAmount: "480 tokens",
    headerBadges: [],
    forbiddenHeader: ["Known subtotal", "Possible overlap"],
    fields: { total: "480", input: "426", output: "54" },
    notes: ["2 / 2 calls reported total tokens"],
  },
]) {
  test(`legacy coverage and nesting: ${scenario.name}`, async ({ page }) => {
    const query = await setup(page, "en-US", "light")
    await page.route(`${endpoint}/trace/${trace.traceId}/detail?*`, (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            ...trace,
            semantics: undefined,
            spans: scenario.spans.map((span) => ({
              ...trace.spans[0],
              parent_span_id: undefined,
              ...span,
            })),
          },
        },
      })
    )
    await page.goto(`/trace?${query}`)
    await page.getByText("Fully reported usage", { exact: true }).click()
    const dialog = page.getByRole("dialog", {
      name: uiText("en-US", "traceLabels.traceDetail"),
      exact: true,
    })
    const details = dialog.getByRole("button", {
      name: uiText("en-US", "nativeSpanUsage.breakdown"),
      exact: true,
    })
    const header = details.locator("..").locator("..")
    await expect(header).toContainText(scenario.headerAmount)
    for (const badge of scenario.headerBadges)
      await expect(header).toContainText(badge)
    for (const forbidden of scenario.forbiddenHeader)
      await expect(header).not.toContainText(forbidden)

    await details.focus()
    const tooltip = page.locator('[data-slot="tooltip-content"]')
    await expect(tooltip).toBeVisible()
    for (const [field, value] of Object.entries(scenario.fields)) {
      const label = tooltip
        .locator("dl")
        .first()
        .getByText(uiText("en-US", `nativeSpanUsage.${field}`), { exact: true })
      await expect(label.locator("+ dd")).toHaveText(value)
    }
    for (const note of scenario.notes) await expect(tooltip).toContainText(note)
  })
}
