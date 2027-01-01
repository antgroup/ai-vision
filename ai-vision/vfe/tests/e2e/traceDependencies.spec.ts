import { expect, test, type Page } from "@playwright/test"
import type { NativeTraceDetailResponse } from "../../src/components/traces-otel/types"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const range = {
  from: "2026-10-16T00:00:00.000Z",
  to: "2026-10-16T01:00:00.000Z",
}
// Synthetic detail fixtures exercise the real trace entry and native drawer.
const callsByTrace = [
  ["docs", "docs"],
  ["docs", "crm"],
  ["docs"],
  ["billing"],
  ["crm"],
  ["other"],
]

function run(services: string[], index: number) {
  const letter = "ABCDEF"[index]
  const traceId = letter.toLowerCase() + "00338bf485189faacde5790b0119000"
  const time = (ms: number) =>
    new Date(
      Date.parse(range.from) + (50 - 5 * index) * 60_000 + ms
    ).toISOString()
  const root = {
    trace_id: traceId,
    span_id: "root",
    name: `Support lookup ${letter}`,
    start_time_unix_nano: time(0),
    end_time_unix_nano: time(500 + services.length * 300),
    resource: { "ant.agent.scene": "support" },
  }
  const calls = services.map((service, i) => ({
    ...root,
    name: service + ".search",
    span_id: `${service}-search-${i + 1}`,
    parent_span_id: "root",
    start_time_unix_nano: time(300 * i + 100),
    end_time_unix_nano: time(300 * i + 350),
    attributes: {
      "gen_ai.span.kind": "TOOL",
      "agentic.tool.raw_name": `mcp__${service}__search`,
    },
  }))
  return {
    row: {
      ...root,
      span_count: calls.length + 1,
      environment: "demo",
      ioPreview: {
        version: "native-trace-preview-v2",
        complete: true,
        input: "Look up the account setup guide",
        output: "Setup guide",
        inputTruncated: false,
        outputTruncated: false,
        inputSource: null,
        outputSource: null,
        rootObservationId: root.span_id,
      },
    },
    detail: {
      traceId,
      spans: [root, ...calls],
      meta: { complete: true, expectedSpanCount: calls.length + 1 },
    },
  }
}
const runs = callsByTrace.map(run)
const [a, b, c, d, e, f] = runs.map(({ detail }) => detail.traceId)

async function openList(
  page: Page,
  language = "en-US",
  theme = "light",
  sample = runs
) {
  await prepare(page, language)
  await page.addInitScript(
    (theme) => localStorage.setItem("theme", theme),
    theme
  )
  const fixture = await mcpPage(page, { navigate: false })
  const requests: URL[] = []
  const failures = new Set<string>()
  const details = new Map<string, NativeTraceDetailResponse>(
    sample.map(({ detail }) => [detail.traceId, detail])
  )
  await page.route("**/signoz/traces/list", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          data: sample.map(({ row }) => row),
          meta: {
            page: 1,
            limit: 20,
            totalItems: sample.length,
            totalPages: 1,
          },
        },
      },
    })
  )
  await page.route("**/signoz/trace/*/detail?*", (route) => {
    const url = new URL(route.request().url())
    requests.push(url)
    const id = url.pathname.split("/").at(-2)!
    const data = details.get(id)
    return route.fulfill({
      json:
        !data || failures.has(id)
          ? { code: 3019, message: "Unavailable" }
          : { code: 0, data },
    })
  })
  const params = new URLSearchParams({
    spaceId: "space-a",
    agent_uuid: "agent",
    source_system: "signoz",
    scene: "support",
    ...range,
  })
  await page.goto("/trace?" + params)
  const checkbox = (id: string) =>
    page.getByRole("checkbox", {
      name: uiText(language, "diagnose.quick.selectTrace").replace(
        "{{id}}",
        id
      ),
    })
  for (const id of [a, b, c]) await checkbox(id).check()
  const title = uiText(language, "traceInsights.title")
  const insights = page.getByRole("button", { name: title, exact: true })
  const dialog = page.getByRole("dialog", { name: title })
  const baseline = (id: string) =>
    dialog.getByRole("radio", { name: new RegExp(id) })
  return {
    ...fixture,
    checkbox,
    failures,
    details,
    requests,
    insights,
    dialog,
    baseline,
  }
}

test("compares only the checked runs and returns from the exact source span", async ({
  page,
}, testInfo) => {
  const { unexpected, checkbox, requests, insights, dialog, baseline } =
    await openList(page)
  const pairwise = page.getByRole("button", { name: "Compare", exact: true })
  await expect(pairwise).toBeDisabled()
  await expect(insights).toBeEnabled()
  await page.mouse.move(0, 0)
  await page.screenshot({
    path: testInfo.outputPath("after.png"),
    animations: "disabled",
  })
  expect(requests).toHaveLength(0)
  await insights.click()
  await expect(dialog.getByText("3/3 traces loaded")).toBeVisible()
  await expect(baseline(c)).toBeChecked()
  expect(requests.map((url) => url.pathname.split("/").at(-2)).sort()).toEqual([
    a,
    b,
    c,
  ])
  for (const url of requests) {
    expect(url.pathname).toContain("/spaces/space-a/signoz/trace/")
    expect(url.searchParams.get("agent_uuid")).toBe("agent")
    expect(url.searchParams.get("agent_product")).toBe("Codex")
    expect(Date.parse(url.searchParams.get("from")!)).toBeGreaterThanOrEqual(
      Date.parse(range.from)
    )
    expect(Date.parse(url.searchParams.get("to")!)).toBeLessThanOrEqual(
      Date.parse(range.to)
    )
  }
  const docs = dialog.getByRole("row", { name: /docs\.search/ })
  const crm = dialog.getByRole("row", { name: /crm\.search/ })
  await expect(docs.getByRole("cell").first()).toHaveText("4")
  await expect(docs.getByRole("cell").nth(1)).toHaveText("3/3")
  await expect(docs.getByRole("cell").nth(2)).toContainText("1 extra call")
  await expect(crm.getByRole("cell").first()).toHaveText("1")
  await expect(crm.getByRole("cell").nth(3)).toContainText("Added service")
  await expect(dialog.getByRole("rowheader")).toHaveCount(2)
  await expect(dialog).not.toContainText(/retry|success|billing/i)
  await docs.getByRole("button").click()
  await expect(dialog.getByRole("link")).toHaveCount(4)
  await expect(dialog.locator("[data-trace-record-controls]")).toHaveCount(0)
  await page.screenshot({
    path: testInfo.outputPath("baseline-c.png"),
    animations: "disabled",
  })

  await baseline(b).check()
  await expect(crm.getByText("Missing service")).toHaveCount(2)
  await expect(crm.getByText("Added service")).toHaveCount(0)
  await expect(baseline(b)).toBeChecked()
  expect(requests).toHaveLength(3)
  await page.screenshot({
    path: testInfo.outputPath("baseline-b.png"),
    animations: "disabled",
  })

  const link = dialog.getByRole("link", { name: "A docs-search-2" })
  await expect(link).toHaveAttribute("href", /focus_span=docs-search-2/)
  // A URL update can precede the end of the sheet's exit animation.
  const hiddenOnFocus = await link.evaluateHandle((source) => {
    const states: boolean[] = []
    source.addEventListener("focus", () => {
      states.push(Boolean(source.closest('[aria-hidden="true"]')))
    })
    return states
  })
  await link.click()
  const drawer = page.getByTestId("native-trace-detail")
  await expect(drawer).toHaveAttribute("data-guide-state", "ready")
  await expect(drawer).toHaveAttribute("data-guide-trace", a)
  await expect(drawer).toHaveAttribute("data-guide-selected", "docs-search-2")
  const source = new URL(page.url()).searchParams
  expect(source.get("traceId")).toBe(a)
  expect(source.get("focus_span")).toBe("docs-search-2")
  const read = requests.find((url) => url.pathname.endsWith(`/${a}/detail`))!
  for (const bound of ["from", "to"]) {
    expect(source.get("trace_" + bound)).toBe(read.searchParams.get(bound))
  }
  await page.screenshot({
    path: testInfo.outputPath("source.png"),
    animations: "disabled",
  })
  await page.keyboard.press("Escape")
  await expect(drawer).toBeHidden()
  await expect(baseline(b)).toBeChecked()
  await expect(link).toBeFocused()
  expect(await hiddenOnFocus.jsonValue()).not.toContain(true)
  await expect(crm.getByText("Missing service")).toHaveCount(2)
  await expect(page).not.toHaveURL(/traceId=|focus_span=/)
  await page.screenshot({
    path: testInfo.outputPath("return.png"),
    animations: "disabled",
  })
  await page.keyboard.press("Escape")
  await expect(dialog).toBeHidden()
  await expect(insights).toBeFocused()
  for (const id of [a, b, c]) await expect(checkbox(id)).toBeChecked()
  await expect(checkbox(d)).not.toBeChecked()

  await checkbox(c).uncheck()
  await expect(insights).toBeDisabled()
  await pairwise.click()
  await expect(page).toHaveURL(/\/trace\/compare\?/)
  const pair = new URL(page.url()).searchParams
  expect([pair.get("a"), pair.get("b")]).toEqual([a, b])
  await expect(
    page.getByRole("link", {
      name: uiText("en-US", "traceCompare.viewTrace"),
      exact: true,
    })
  ).toHaveCount(2)
  await page.screenshot({
    path: testInfo.outputPath("pairwise.png"),
    animations: "disabled",
  })
  expect(unexpected).toEqual([])
})

test("Escape on initial drawer focus restores the source during a pending navigation", async ({
  page,
}) => {
  const { insights, dialog, baseline, unexpected } = await openList(page)
  await insights.click()
  await dialog.getByRole("button", { name: "docs.search" }).click()
  // Dismiss on first focus while React Router can still batch the detail
  // and list transitions. Require the drawer itself to consume Escape.
  const dismissed = await page.evaluateHandle(() => {
    const result = { handled: false }
    function dismiss(event: FocusEvent) {
      const target = event.target
      if (
        !(target instanceof HTMLElement) ||
        !target.closest('[data-testid="native-trace-detail"]')
      )
        return
      document.removeEventListener("focusin", dismiss)
      queueMicrotask(() => {
        result.handled = !target.dispatchEvent(
          new KeyboardEvent("keydown", {
            key: "Escape",
            bubbles: true,
            cancelable: true,
          })
        )
      })
    }
    document.addEventListener("focusin", dismiss)
    return result
  })
  const source = dialog.getByRole("link", { name: "B docs-search-1" })
  await source.click()
  await expect.poll(() => dismissed.jsonValue()).toEqual({ handled: true })
  await expect(source).toBeFocused()
  await expect(page).not.toHaveURL(/traceId=|focus_span=/)
  await expect(baseline(c)).toBeChecked()
  expect(unexpected).toEqual([])
})

test("partial coverage excludes the failed trace and retries only that read", async ({
  page,
}, testInfo) => {
  const { failures, insights, dialog, requests, unexpected } =
    await openList(page)
  failures.add(b)
  await insights.click()
  await expect(dialog.getByText("2/3 traces loaded")).toBeVisible()
  const docs = dialog.getByRole("row", { name: /docs\.search/ })
  await expect(docs.getByRole("cell").first()).toHaveText("3")
  await expect(docs.getByRole("cell").nth(3)).toHaveText("Unavailable")
  await expect(dialog.getByText("crm.search")).toHaveCount(0)
  await page.screenshot({
    path: testInfo.outputPath("partial.png"),
    animations: "disabled",
  })
  failures.clear()
  await dialog.getByRole("button", { name: "Retry" }).click()
  await expect(dialog.getByText("3/3 traces loaded")).toBeVisible()
  await expect(docs.getByRole("cell").first()).toHaveText("4")
  expect(requests).toHaveLength(4)
  expect(requests.at(-1)?.pathname).toContain(b)
  expect(unexpected).toEqual([])
})

test("an unavailable baseline pauses differences until the user picks another trace", async ({
  page,
}, testInfo) => {
  const { failures, insights, dialog, baseline, unexpected } =
    await openList(page)
  failures.add(c)
  await insights.click()
  await expect(dialog.getByText("2/3 traces loaded")).toBeVisible()
  await expect(dialog.getByRole("alert")).toContainText("new baseline")
  await expect(dialog.getByRole("table")).toHaveCount(0)
  await expect(baseline(c)).toBeDisabled()
  await page.screenshot({
    path: testInfo.outputPath("missing-baseline.png"),
    animations: "disabled",
  })
  await baseline(a).check()
  await expect(dialog.getByText("1 fewer call")).toBeVisible()
  await expect(dialog.getByText("Added service")).toBeVisible()
  await expect(dialog.getByRole("alert")).toHaveCount(0)
  failures.clear()
  await dialog.getByRole("button", { name: "Retry" }).click()
  await expect(dialog.getByText("3/3 traces loaded")).toBeVisible()
  await expect(baseline(a)).toBeChecked()
  await expect(dialog.getByText("1 fewer call")).toHaveCount(2)
  expect(unexpected).toEqual([])
})

test("failed reads, runs with no MCP calls and a changed scene have distinct states", async ({
  page,
}) => {
  const { checkbox, failures, details, insights, dialog, unexpected } =
    await openList(page)
  for (const id of [a, b, c]) failures.add(id)
  await insights.click()
  await expect(dialog.getByRole("alert")).toHaveText(
    uiText("en-US", "traceInsights.noneLoaded")
  )
  await expect(dialog.getByText("0/3 traces loaded")).toBeVisible()

  failures.clear()
  for (const [i, id] of [a, b, c].entries()) details.set(id, run([], i).detail)
  await dialog.getByRole("button", { name: "Retry" }).click()
  await expect(dialog.getByText("3/3 traces loaded")).toBeVisible()
  await expect(
    dialog.getByText(uiText("en-US", "traceInsights.empty"))
  ).toBeVisible()
  await page.keyboard.press("Escape")
  await page
    .getByRole("button", { name: uiText("en-US", "traceFilters.clearAll") })
    .click()
  await expect(page).not.toHaveURL(/scene=/)
  await expect(insights).toHaveCount(0)
  await expect(checkbox(a)).not.toBeChecked()
  expect(unexpected).toEqual([])
})

test("a lone baseline needs a peer, and dotted service and tool names stay distinct", async ({
  page,
}, testInfo) => {
  const { failures, details, insights, dialog, unexpected } =
    await openList(page)
  for (const [i, id] of [a, b, c].entries()) {
    const data: NativeTraceDetailResponse = run(["docs"], i).detail
    data.spans[1].attributes = {
      "gen_ai.span.kind": "MCP",
      "agentic.tool.raw_name":
        id === a ? "mcp__docs__v2.search" : "mcp__docs.v2__search",
    }
    details.set(id, data)
  }
  failures.add(a)
  failures.add(b)
  await insights.click()
  await expect(dialog.getByText("1/3 traces loaded")).toBeVisible()
  await expect(dialog.getByRole("alert")).toHaveText(
    uiText("en-US", "traceInsights.insufficient")
  )
  await expect(dialog.getByRole("table")).toHaveCount(0)
  failures.clear()
  await dialog.getByRole("button", { name: "Retry" }).click()
  const existing = dialog.getByRole("row", {
    name: /Server docs\.v2 Tool search/,
  })
  const added = dialog.getByRole("row", { name: /Server docs Tool v2\.search/ })
  await expect(existing.getByRole("cell").first()).toHaveText("2")
  await expect(existing.getByRole("cell").nth(2)).toContainText(
    "Missing service"
  )
  await expect(added.getByRole("cell").first()).toHaveText("1")
  await expect(added.getByRole("cell").nth(2)).toContainText("Added service")
  await page.screenshot({
    path: testInfo.outputPath("dotted.png"),
    animations: "disabled",
  })
  expect(unexpected).toEqual([])
})

test("only 3–5 traces can open insights; other selection actions keep their limits", async ({
  page,
}) => {
  const { checkbox, insights, dialog, requests, unexpected } =
    await openList(page)
  await checkbox(d).check()
  await expect(insights).toBeEnabled()
  await checkbox(e).check()
  await checkbox(f).check()
  await expect(insights).toBeDisabled()
  await expect(
    page.getByRole("button", { name: uiText("en-US", "diagnose.quick.open") })
  ).toBeEnabled()
  await checkbox(f).uncheck()
  await insights.click()
  await expect(dialog.getByText("5/5 traces loaded")).toBeVisible()
  await expect(dialog.getByText("billing.search")).toBeVisible()
  await expect(dialog.getByText("other.search")).toHaveCount(0)
  expect(requests).toHaveLength(5)
  await page.setViewportSize({ width: 320, height: 640 })
  const lastPath = dialog.getByRole("button", { name: "billing.search" })
  await lastPath.click()
  await expect(
    dialog.getByRole("link", { name: "D billing-search-1" })
  ).toBeVisible()
  await dialog.getByRole("button", { name: "Close" }).click()
  await page
    .getByRole("button", {
      name: uiText("en-US", "diagnose.quick.clearSelection"),
    })
    .click()
  await expect(insights).toHaveCount(0)
  expect(unexpected).toEqual([])
})

for (const language of ["zh-CN", "en-US", "ja-JP"]) {
  for (const theme of ["light", "dark"]) {
    test(`${language} ${theme}: dense sources page across traces and retain the last link on return`, async ({
      page,
    }, testInfo) => {
      const sample = [
        ["docs", "docs", "docs", "docs", "crm", "crm", "tickets", "tickets"],
        ["docs", "docs", "docs", "docs", "crm", "crm", "tickets", "tickets"],
        ["docs", "docs", "docs", "docs", "crm", "crm", "tickets"],
      ].map(run)
      const { insights, dialog, baseline, requests, unexpected } =
        await openList(page, language, theme, sample)
      const links = dialog.getByRole("link")
      const controls = dialog.locator("[data-trace-record-controls]")
      const action = (key: string, count = 0) =>
        controls.getByRole("button", {
          name: uiText(language, "traceRecords." + key).replace(
            "{{count}}",
            String(count)
          ),
          exact: true,
        })
      const expectWindow = async (shown: number, total: number) => {
        await expect(links).toHaveCount(shown)
        await expect(controls.getByRole("status")).toHaveText(
          uiText(language, "traceRecords.shown")
            .replace("{{shown}}", String(shown))
            .replace("{{total}}", String(total))
        )
      }
      await insights.click()
      const docs = dialog.getByRole("row", { name: /docs\.search/ })
      await docs.getByRole("button").click()
      await expect(docs.getByRole("cell").first()).toHaveText("12")
      await page.mouse.move(0, 0)
      await page.screenshot({
        path: testInfo.outputPath(`sources-${language}-${theme}.png`),
        animations: "disabled",
      })
      await expectWindow(5, 12)
      await expect(links.last()).toHaveAccessibleName("B docs-search-1")
      await action("more", 5).click()
      await expectWindow(10, 12)
      await expect(links.last()).toHaveAccessibleName("C docs-search-2")
      await action("all").click()
      await expectWindow(12, 12)
      const targets = await links.evaluateAll((items) =>
        items.map((item) => {
          const params = new URL((item as HTMLAnchorElement).href).searchParams
          return [params.get("traceId"), params.get("focus_span")]
        })
      )
      expect(targets).toEqual(
        [a, b, c].flatMap((id) =>
          [1, 2, 3, 4].map((n) => [id, `docs-search-${n}`])
        )
      )
      await baseline(b).check()
      await expectWindow(12, 12)
      expect(requests).toHaveLength(3)
      const last = dialog.getByRole("link", { name: "C docs-search-4" })
      await last.click()
      const drawer = page.getByTestId("native-trace-detail")
      await expect(drawer).toHaveAttribute("data-guide-state", "ready")
      await expect(drawer).toHaveAttribute("data-guide-trace", c)
      await expect(drawer).toHaveAttribute(
        "data-guide-selected",
        "docs-search-4"
      )
      await page.keyboard.press("Escape")
      await expect(last).toBeFocused()
      await expect(baseline(b)).toBeChecked()
      await expectWindow(12, 12)
      await page.screenshot({
        path: testInfo.outputPath(`sources-return-${language}-${theme}.png`),
        animations: "disabled",
      })
      await action("collapse").click()
      await expectWindow(5, 12)
      await expect(docs.getByRole("cell").first()).toHaveText("12")
      await page.setViewportSize({ width: 390, height: 844 })
      await dialog.getByRole("button", { name: "crm.search" }).click()
      await expectWindow(5, 6)
      await controls.scrollIntoViewIfNeeded()
      await expect(action("all")).toBeInViewport({ ratio: 1 })
      await expect(action("more", 1)).toBeInViewport({ ratio: 1 })
      expect(
        await dialog.evaluate((node) => node.scrollWidth <= node.clientWidth)
      ).toBe(true)
      await page.screenshot({
        path: testInfo.outputPath(`sources-${language}-${theme}-narrow.png`),
        animations: "disabled",
      })
      await action("more", 1).click()
      await expectWindow(6, 6)
      await dialog.getByRole("button", { name: "tickets.search" }).click()
      await expect(links).toHaveCount(5)
      await expect(controls).toHaveCount(0)
      await docs.getByRole("button").click()
      await expectWindow(5, 12)
      expect(unexpected).toEqual([])
    })

    test(`${language} ${theme}: baseline and sources stay reachable at narrow widths`, async ({
      page,
    }, testInfo) => {
      const { insights, dialog, baseline, unexpected } = await openList(
        page,
        language,
        theme
      )
      await insights.click()
      const extra = uiText(language, "traceInsights.more_one").replace(
        "{{count}}",
        "1"
      )
      await expect(dialog.getByText(extra)).toBeVisible()
      await expect(
        dialog.getByText(uiText(language, "traceInsights.addedService"))
      ).toBeVisible()
      await expect(page.locator("html")).toHaveClass(new RegExp(theme))
      await page.screenshot({
        path: testInfo.outputPath(`${language}-${theme}.png`),
        animations: "disabled",
      })
      await page.setViewportSize({ width: 390, height: 844 })
      await expect(dialog).toBeInViewport()
      await expect(baseline(c)).toBeChecked()
      await baseline(c).press("ArrowLeft")
      await expect(baseline(b)).toBeChecked()
      const path = dialog.getByRole("button", { name: "crm.search" })
      await path.click()
      const link = dialog.getByRole("link", { name: "B crm-search-2" })
      await expect(link).toHaveAttribute("href", /focus_span=crm-search-2/)
      await link.scrollIntoViewIfNeeded()
      await expect(link).toBeInViewport({ ratio: 1 })
      const finalCell = dialog
        .getByRole("cell")
        .filter({ hasText: uiText(language, "traceInsights.missingService") })
        .last()
      await expect(finalCell).toHaveAttribute("data-label", "C")
      await expect(finalCell).toBeInViewport({ ratio: 1 })
      await expect(path).toBeInViewport({ ratio: 1 })
      await expect(
        dialog.getByRole("button", { name: uiText(language, "common.close") })
      ).toBeInViewport({ ratio: 1 })
      await expect(dialog.getByRole("columnheader")).toHaveCount(0)
      expect(
        await dialog
          .locator("button, a, label, td")
          .evaluateAll((items) =>
            items.every((item) => item.scrollWidth <= item.clientWidth)
          )
      ).toBe(true)
      expect(
        await dialog.evaluate(
          (element) => element.scrollWidth <= element.clientWidth
        )
      ).toBe(true)
      const bounds = (await dialog.boundingBox())!
      expect(bounds.x).toBeGreaterThanOrEqual(16)
      expect(bounds.x + bounds.width).toBeLessThanOrEqual(374)
      await page.screenshot({
        path: testInfo.outputPath(`${language}-${theme}-narrow.png`),
        animations: "disabled",
      })
      await page.keyboard.press("Escape")
      await expect(insights).toBeFocused()
      await expect(insights).toBeInViewport({ ratio: 1 })
      expect(unexpected).toEqual([])
    })
  }
}
