import { expect, test, type Locator, type Page } from "@playwright/test"
import type { OTelSpan } from "../../src/components/traces-otel/types"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

// Synthetic traces and API responses. No MCP server is called.
const at = (ms: number) => new Date(Date.UTC(2026, 9, 16) + ms).toISOString()
const idOf = (name: string) => name.toLowerCase().repeat(32)

const TOOLS: Record<string, string[]> = {
  A: ["mcp__docs__search", "mcp__docs__search"],
  B: ["mcp__docs__search", "mcp__crm__search"],
  C: ["mcp__docs__search"],
  D: ["mcp__docs__search", "mcp__billing__refund"],
}
const NAMES = Object.keys(TOOLS)

function detail(name: string) {
  const id = idOf(name)
  const offset = NAMES.indexOf(name) * 60_000
  const spans: OTelSpan[] = [
    {
      trace_id: id,
      span_id: `${name}-root`,
      name: `Answer ticket ${name}`,
      start_time_unix_nano: at(offset),
      end_time_unix_nano: at(offset + 5000),
      attributes: { "gen_ai.span.kind": "AGENT" },
    },
    // Discovery is MCP traffic without a tool call.
    {
      trace_id: id,
      span_id: `${name}-list`,
      parent_span_id: `${name}-root`,
      name: "tools/list",
      start_time_unix_nano: at(offset + 100),
      end_time_unix_nano: at(offset + 200),
      attributes: {
        "gen_ai.span.kind": "MCP",
        "mcp.server_id": "docs",
        "mcp.request_type": "tools/list",
      },
    },
    ...TOOLS[name].map((rawName, index) => ({
      trace_id: id,
      span_id: `${name}-call-${index + 1}`,
      parent_span_id: `${name}-root`,
      name: rawName,
      start_time_unix_nano: at(offset + 1000 * (index + 1)),
      end_time_unix_nano: at(offset + 1000 * (index + 1) + 500),
      attributes: {
        "gen_ai.span.kind": "TOOL",
        "agentic.tool.type": "mcp",
        "agentic.tool.raw_name": rawName,
        "agentic.tool.call.arguments": '{"query":"refund policy"}',
      },
      status: { code: "OK", message: "" },
    })),
  ]
  return {
    traceId: id,
    spans,
    meta: { complete: true, expectedSpanCount: spans.length },
    semantics: {
      rootObservationId: `${name}-root`,
      rootSelectionReason: "fixture",
      missingParentIds: [],
      input: "Find the refund policy",
      output: "Refunds take five days",
      outputState: "available",
    },
  }
}

const list = {
  data: NAMES.map((name, index) => ({
    trace_id: idOf(name),
    name: `Answer ticket ${name}`,
    start_time_unix_nano: at(index * 60_000),
    end_time_unix_nano: at(index * 60_000 + 5000),
    span_count: TOOLS[name].length + 2,
    ioPreview: {
      input: "Find the refund policy",
      output: "Refunds take five days",
      inputTruncated: false,
      outputTruncated: false,
      rootObservationId: `${name}-root`,
      complete: true,
      version: "native-trace-preview-v2",
      inputSource: null,
      outputSource: null,
    },
  })),
  meta: { page: 1, limit: 20, totalItems: 4, totalPages: 1 },
}

const FROM = "2026-10-16T00:00:00.000Z"
const TO = "2026-10-16T01:00:00.000Z"

async function openList(page: Page, language = "en-US") {
  await prepare(page, language)
  const fixture = await mcpPage(page, {
    navigate: false,
    traceDetail: true,
    multipleScopes: true,
  })
  const failing = new Set<string>()
  const reads: string[] = []
  let gate: Promise<void> | undefined
  await page.route("**/signoz/traces/list", (route) =>
    route.fulfill({ json: { code: 0, data: list } })
  )
  await page.route("**/signoz/trace/*/detail*", async (route) => {
    const url = new URL(route.request().url())
    const name = NAMES.find((name) => url.pathname.includes(idOf(name)))!
    if (!url.searchParams.has("allow_outline")) reads.push(name)
    await gate
    if (failing.has(name))
      return route.fulfill({
        json: { code: 3035, message: "Incomplete trace detail; retry" },
      })
    return route.fulfill({ json: { code: 0, data: detail(name) } })
  })
  await page.goto(
    "/trace?" +
      new URLSearchParams({
        spaceId: "space-a",
        agent: "Codex",
        agent_uuid: "agent",
        from: FROM,
        to: TO,
      })
  )
  const text = (key: string, values: Record<string, string | number> = {}) =>
    Object.entries(values).reduce(
      (label, [name, value]) => label.replace(`{{${name}}}`, String(value)),
      uiText(language, key)
    )
  const button = (scope: Page | Locator, key: string, values = {}) =>
    scope.getByRole("button", { name: text(key, values), exact: true })
  const checkbox = (name: string) =>
    page.getByRole("checkbox", {
      name: text("diagnose.quick.selectTrace", { id: idOf(name) }),
      exact: true,
    })
  const dialog = page.getByRole("dialog", {
    name: text("architectureInsights.title"),
    exact: true,
  })
  return {
    fixture,
    failing,
    reads,
    text,
    button,
    checkbox,
    dialog,
    row: (service: string, tool: string) =>
      dialog.getByRole("row").filter({
        has: page.getByRole("rowheader", { name: `${service} ${tool}` }),
      }),
    baseline: (name: string) =>
      dialog.getByRole("radio", { name: `${name} Answer ticket ${name}` }),
    hold: () => {
      const { promise, resolve } = Promise.withResolvers<void>()
      gate = promise
      return resolve
    },
    async compare(...names: string[]) {
      for (const name of names) await checkbox(name).check()
      await button(page, "architectureInsights.title").click()
      await expect(dialog).toBeVisible()
    },
  }
}

test("compares three selected traces, switches the baseline and returns from a source call", async ({
  page,
}) => {
  const ui = await openList(page)
  await ui.checkbox("A").check()
  await ui.checkbox("B").check()
  const action = ui.button(page, "architectureInsights.title")
  await expect(action).toBeDisabled()
  await ui.compare("C")

  // Columns: dependency, total, traces using it, A, B, C. C is the baseline.
  const docs = ui.row("docs", "search")
  const crm = ui.row("crm", "search")
  await expect(ui.dialog).toContainText("3/3 traces loaded")
  await expect(ui.baseline("C")).toBeChecked()
  await expect(docs.getByRole("cell")).toHaveText([
    "4",
    "3 of 3",
    "21 more call",
    "1",
    "1",
  ])
  await expect(crm.getByRole("cell")).toHaveText([
    "1",
    "1 of 3",
    "0",
    "1Added service",
    "0",
  ])
  await expect(ui.dialog).not.toContainText("billing")
  expect(ui.reads.sort()).toEqual(["A", "B", "C"])

  await ui.baseline("B").check()
  await expect(crm.getByRole("cell")).toHaveText([
    "1",
    "1 of 3",
    "0Missing service",
    "1",
    "0Missing service",
  ])
  // A missing dependency leads to the baseline call it refers to.
  await crm.getByRole("button", { name: /^Trace A/ }).click()
  await expect(ui.dialog.getByText("No calls to this tool")).toBeVisible()
  await expect(
    ui.dialog.getByRole("button", { name: /B-call-2/ })
  ).toBeVisible()

  await docs.getByRole("button", { name: /^Trace A/ }).click()
  const call = ui.dialog.getByRole("button", { name: /A-call-2/ })
  const content = page.locator('[data-slot="dialog-content"]')
  const overlay = page.locator('[data-slot="dialog-overlay"]')
  // Return once the dialog is gone, then while it is still fading out.
  for (const returnsEarly of [false, true]) {
    if (returnsEarly)
      await page.addStyleTag({
        content:
          '[data-slot="dialog-content"][data-state="closed"] { animation-duration: 30s !important }',
      })
    await call.click()
    await expect(ui.dialog).toBeHidden()
    await expect(page).toHaveURL(
      new RegExp(`traceId=${idOf("A")}.*focus_span=A-call-2`)
    )
    await expect(
      page.getByRole("heading", { name: "mcp__docs__search" })
    ).toBeVisible()
    await expect(content).toHaveCount(returnsEarly ? 1 : 0)
    await expect(overlay).toHaveCount(0)
    await page.keyboard.press("Escape")
    await expect(ui.dialog).toBeVisible()
    await expect(page.locator('[data-slot="sheet-content"]')).toHaveCount(0)
    await expect(call).toBeFocused()
  }
  await expect(ui.baseline("B")).toBeChecked()
  expect(ui.reads.sort()).toEqual(["A", "B", "C"])

  await ui.button(ui.dialog, "common.close").click()
  await expect(action).toBeFocused()
  for (const name of ["A", "B", "C"])
    await expect(ui.checkbox(name)).toBeChecked()
  await expect(ui.checkbox("D")).not.toBeChecked()

  await ui.checkbox("C").uncheck()
  await ui.button(page, "traceCompare.compare").click()
  await expect(page).toHaveURL(
    new RegExp(`/trace/compare\\?a=${idOf("A")}&b=${idOf("B")}`)
  )
  expect(ui.fixture.unexpected).toEqual([])
})

test("a missing baseline pauses comparison until another one is chosen", async ({
  page,
}) => {
  const ui = await openList(page)
  ui.failing.add("C")
  await ui.compare("A", "B", "C")
  const docs = ui.row("docs", "search")
  await expect(ui.dialog).toContainText("2/3 traces loaded")
  await expect(ui.dialog.getByRole("alert")).toContainText(
    "Choose another baseline"
  )
  await expect(docs.getByRole("cell")).toHaveText([
    "3",
    "2 of 2",
    "2",
    "1",
    "—Not loaded",
  ])

  await ui.baseline("A").check()
  await expect(ui.dialog.getByRole("alert")).toHaveCount(0)
  await expect(docs.getByRole("cell").nth(3)).toHaveText("11 fewer call")

  expect(ui.reads.sort()).toEqual(["A", "B", "C"])

  ui.failing.clear()
  await ui
    .button(ui.dialog, "architectureInsights.retry", { trace: "C" })
    .click()
  await expect(ui.dialog).toContainText("3/3 traces loaded")
  await expect(ui.baseline("A")).toBeChecked()
  await expect(docs.getByRole("cell").last()).toHaveText("11 fewer call")
  expect(ui.reads.sort()).toEqual(["A", "B", "C", "C"])
})

test("switching the project discards the comparison and its late responses", async ({
  page,
}) => {
  const ui = await openList(page)
  const release = ui.hold()
  await ui.compare("A", "B", "C")
  await expect(ui.dialog).toContainText("0/3 traces loaded")
  await page.evaluate((search) => {
    history.pushState(null, "", `/trace?${search}`)
    dispatchEvent(new PopStateEvent("popstate"))
  }, "spaceId=space-a&agent=ClaudeCode&agent_uuid=claude")
  await expect(ui.dialog).toHaveCount(0)
  release()
  await expect(ui.checkbox("A")).toBeVisible()
  await expect(ui.checkbox("A")).not.toBeChecked()
  await expect(ui.dialog).toHaveCount(0)
})

test("one loaded trace is not reported as having no differences", async ({
  page,
}) => {
  const ui = await openList(page)
  ui.failing.add("A").add("B")
  await ui.compare("A", "B", "C")
  await expect(ui.dialog).toContainText("1/3 traces loaded")
  await expect(ui.dialog.getByRole("alert")).toContainText("nothing to compare")
  await expect(ui.dialog).not.toContainText("same MCP calls as the baseline")
})
