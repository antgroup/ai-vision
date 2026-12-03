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
      const combined = trace("combined", "Quarterly briefing", ["html", "mcp"])
      const toolOnly = trace("tool", "Tool activity", ["mcp"])
      const rows =
        request.content_types === "html,mcp"
          ? request.content_mode === "any"
            ? [combined, toolOnly]
            : [combined]
          : [combined, toolOnly].map((row) => ({
              ...row,
              matchedContentTypes: [],
            }))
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
    const content = page.getByRole("button", { name: /^Content(?:\s+\d+)?$/ })
    await content.click()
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

    await page
      .getByRole("radio", {
        name: uiText("en-US", "traceContentFilter.any"),
        exact: true,
      })
      .check()
    await expect.poll(() => requests.at(-1)?.content_mode).toBe("any")
    const picker = page
      .getByRole("dialog")
      .filter({ hasText: "File direction" })
    const pickerBox = await picker.boundingBox()
    expect(pickerBox).not.toBeNull()
    expect((pickerBox?.y ?? 0) + (pickerBox?.height ?? 0)).toBeLessThanOrEqual(
      900
    )
    await page.screenshot({
      path: testInfo.outputPath("content-filter-menu.png"),
    })
    await page.keyboard.press("Escape")
    await expect(content).toBeFocused()

    const toolRow = page.getByRole("row").filter({ hasText: "Tool activity" })
    await expect(
      toolRow.getByRole("group", {
        name: uiText("en-US", "traceContentFilter.matched"),
      })
    ).toHaveText("MCP")
    await page.screenshot({
      path: testInfo.outputPath("content-filter-results.png"),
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
    await expect(
      page.getByRole("group", {
        name: uiText("en-US", "traceContentFilter.selected"),
      })
    ).toContainText("HTML")
    await content.click()
    await page
      .getByRole("button", {
        name: uiText("en-US", "traceContentFilter.clear"),
        exact: true,
      })
      .click()
    await expect.poll(() => requests.at(-1)?.content_types).toBeUndefined()
    await expect(
      page.getByRole("group", {
        name: uiText("en-US", "traceContentFilter.selected"),
      })
    ).toHaveCount(0)
    await expect(page).toHaveURL(/agent_uuid=agent/)
  })
}
