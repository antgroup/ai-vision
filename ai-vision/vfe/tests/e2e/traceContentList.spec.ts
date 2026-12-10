import { expect, test } from "@playwright/test"

import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

type ContentRequest = {
  content_types?: string
  content_mode?: "all" | "any"
  content_direction?: "input" | "output"
  page: number
  limit: number
}

for (const source of ["signoz", "langfuse"] as const) {
  test(`${source} list filters by trace content and restores selection from its URL`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({
      width: source === "signoz" ? 390 : 1440,
      height: 900,
    })
    await prepare(page)
    await mcpPage(page, { navigate: false })
    await page.route("**/datasource-config", (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: { traceSources: [source], defaultSource: source },
        },
      })
    )
    const provider = source === "signoz" ? "signoz" : "lf"
    await page.route(new RegExp(`/${provider}/traces/(io|usage)$`), (route) =>
      route.fulfill({ json: { code: 0, data: { data: [] } } })
    )
    const requests: ContentRequest[] = []
    await page.route(`**/${provider}/traces/list`, (route) => {
      const request: ContentRequest = route.request().postDataJSON()
      requests.push(request)
      const trace = (
        id: string,
        name: string,
        matchedContentTypes: string[]
      ) => ({
        trace_id: id,
        id,
        name,
        start_time_unix_nano: "2026-10-16T00:05:00Z",
        end_time_unix_nano: "2026-10-16T00:05:01Z",
        timestamp: "2026-10-16T00:05:00Z",
        latency: 1,
        status_code: 1,
        tags: [],
        matchedContentTypes,
      })
      const requested = request.content_types?.split(",") ?? []
      const rows = [
        trace("combined", "Quarterly briefing", ["html", "mcp", "skill"]),
        trace("tool", "Tool activity", ["mcp"]),
      ]
        .map((row) => ({
          ...row,
          matchedContentTypes: row.matchedContentTypes.filter((type) =>
            requested.includes(type)
          ),
        }))
        .filter(
          ({ matchedContentTypes }) =>
            !requested.length ||
            (request.content_mode === "any"
              ? matchedContentTypes.length > 0
              : matchedContentTypes.length === requested.length)
        )
      return route.fulfill({
        json: {
          code: 0,
          data: {
            data: rows,
            facets: { env: [], scene: [], username: [], tags: [] },
            meta: {
              page: request.page,
              limit: request.limit,
              totalItems: rows.length,
              totalPages: 1,
              hasNext: false,
              complete: true,
              environmentFacetsComplete: true,
            },
          },
        },
      })
    })

    await page.goto(
      "/trace?spaceId=space-a&agent=Codex&agent_uuid=agent&from=2026-10-16T00%3A00%3A00Z&to=2026-10-16T01%3A00%3A00Z"
    )
    await expect(page.getByText("Tool activity", { exact: true })).toBeVisible()
    const combinedRow = page
      .getByRole("row")
      .filter({ hasText: "Quarterly briefing" })
    const rowHeight = () =>
      combinedRow.evaluate((element) => element.getBoundingClientRect().height)
    const baselineHeight = await rowHeight()
    const more = page.getByRole("button", {
      name: uiText("en-US", "traceFilters.more"),
      exact: true,
    })
    const picker = page.getByRole("dialog", {
      name: uiText("en-US", "traceFilters.more"),
    })
    const content = picker.getByRole("button", {
      name: uiText("en-US", "traceContentFilter.picker"),
      exact: true,
    })
    await more.click()
    await expect(content).toHaveAttribute("aria-expanded", "false")
    await page.screenshot({
      path: testInfo.outputPath("more-filters.png"),
      animations: "disabled",
    })
    await content.press("Enter")
    await expect(content).toHaveAttribute("aria-expanded", "true")
    await expect(page.getByRole("dialog")).toHaveCount(1)
    await page.keyboard.press("Tab")
    await expect(
      picker.getByRole("checkbox", { name: "Image", exact: true })
    ).toBeFocused()
    await expect(
      page.getByRole("checkbox", { name: "PowerPoint", exact: true })
    ).toBeVisible()
    await page.getByRole("checkbox", { name: "HTML", exact: true }).check()
    await page.getByRole("checkbox", { name: "MCP", exact: true }).check()
    await page
      .getByRole("radio", {
        name: uiText("en-US", "traceContentFilter.directions.output"),
        exact: true,
      })
      .check()
    await expect
      .poll(() => requests.at(-1))
      .toMatchObject({
        content_types: "html,mcp",
        content_direction: "output",
        page: 1,
      })
    await expect(page.getByText("Tool activity", { exact: true })).toHaveCount(
      0
    )

    const matchRule = picker.getByRole("radiogroup", {
      name: uiText("en-US", "traceContentFilter.combine"),
    })
    await matchRule
      .getByRole("radio", { name: uiText("en-US", "traceContentFilter.all") })
      .press("ArrowRight")
    await expect(
      matchRule.getByRole("radio", {
        name: uiText("en-US", "traceContentFilter.any"),
      })
    ).toBeChecked()
    await expect.poll(() => requests.at(-1)?.content_mode).toBe("any")
    const pickerBox = await picker.boundingBox()
    expect(pickerBox).not.toBeNull()
    expect((pickerBox?.y ?? 0) + (pickerBox?.height ?? 0)).toBeLessThanOrEqual(
      900
    )
    await page.screenshot({
      path: testInfo.outputPath("content-filter-menu.png"),
    })
    await page.keyboard.press("Escape")
    await expect(more).toBeFocused()

    const toolRow = page.getByRole("row").filter({ hasText: "Tool activity" })
    await expect(
      toolRow.getByRole("button", { name: /Matching content.*MCP/ })
    ).toBeVisible()
    await expect.poll(rowHeight).toBe(baselineHeight)
    await page.screenshot({
      path: testInfo.outputPath("content-filter-results.png"),
      animations: "disabled",
    })
    await page.reload()
    await expect(toolRow).toBeVisible()
    await expect
      .poll(() => requests.at(-1))
      .toMatchObject({
        content_types: "html,mcp",
        content_mode: "any",
        content_direction: "output",
      })
    const selected = page.getByRole("group", {
      name: uiText("en-US", "traceContentFilter.selected"),
    })
    const edit = selected.getByRole("button", { name: /^Content:/ })
    await expect(edit).toHaveAccessibleName(/2 types/)
    await more.click()
    await expect(content).toHaveAttribute("aria-expanded", "false")
    await page.keyboard.press("Escape")
    await edit.press("Enter")
    await expect(content).toHaveAttribute("aria-expanded", "true")
    await picker.getByRole("checkbox", { name: "Skill", exact: true }).check()
    await page.keyboard.press("Escape")
    await expect(edit).toBeFocused()
    await expect(edit).toHaveAccessibleName(/3 types/)
    const matchMarker = combinedRow.getByRole("button", {
      name: /Matching content.*HTML.*MCP.*Skill/,
    })
    await expect(matchMarker).toBeVisible()
    const listURL = page.url()
    await matchMarker.press("Enter")
    const matches = page.getByRole("dialog", {
      name: uiText("en-US", "traceContentFilter.matched"),
    })
    for (const topic of ["HTML", "MCP", "Skill"]) {
      await expect(matches.getByText(topic, { exact: true })).toBeVisible()
    }
    await expect(page).toHaveURL(listURL)
    await page.keyboard.press("Escape")
    await expect(matchMarker).toBeFocused()
    await edit.click()
    await picker.getByRole("checkbox", { name: "Skill", exact: true }).uncheck()
    await picker.getByRole("checkbox", { name: "HTML", exact: true }).uncheck()
    await expect.poll(() => requests.at(-1)?.content_types).toBe("mcp")
    await picker.getByRole("checkbox", { name: "MCP", exact: true }).uncheck()
    await expect.poll(() => requests.at(-1)?.content_types).toBeUndefined()
    await expect.poll(() => requests.at(-1)?.content_direction).toBe("output")
    await page.keyboard.press("Escape")
    await expect(
      selected.getByRole("button", { name: /File direction:.*Output/ })
    ).toBeFocused()
    await selected
      .getByRole("button", {
        name: uiText("en-US", "traceContentFilter.clear"),
      })
      .click()
    await expect(selected).toHaveCount(0)
    await expect.poll(() => requests.at(-1)?.content_direction).toBeUndefined()
    await expect(more).toBeFocused()
    await expect(page).toHaveURL(/agent_uuid=agent/)
  })
}
