import { expect, test, type Page } from "@playwright/test"
import {
  mcpPage,
  prepare,
  publicTrace,
  trace,
  uiText,
} from "./traceLabs.fixtures"

const sessionId = "conversation-2026-10-16-multi-turn-checkout-investigation"
const from = "2026-10-15T23:00:00.000Z"
const to = "2026-10-16T01:00:00.000Z"
const listUrl = `/trace?spaceId=space-a&agent=Codex&from=${from}&to=${to}`
const label = (key: string) => uiText("en-US", key)

async function traceListFixture(page: Page) {
  await prepare(page)
  const fixture = await mcpPage(page, { traceDetail: true, navigate: false })
  const traceRequests: URL[] = []
  const sessionRequests: URL[] = []
  const listFields: string[][] = []
  const linkedTrace = {
    ...trace.spans[0],
    trace_id: trace.traceId,
    name: "chat",
    session_id: sessionId,
  }
  const list = (rows: unknown[]) => ({
    data: rows,
    meta: { page: 1, limit: 20, totalItems: rows.length, totalPages: 1 },
  })
  await page.route("**/spaces/space-a/signoz/**", (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } })
    if (url.pathname.endsWith("/traces/list")) {
      const { fields, filters } = request.postDataJSON()
      listFields.push(fields)
      return ok(
        list(
          filters?.some(
            (filter: { field: string; op: string }) =>
              filter.field === "trace_id" && filter.op === "in"
          )
            ? [linkedTrace]
            : [
                linkedTrace,
                {
                  ...linkedTrace,
                  trace_id: "other-trace",
                  name: "isolated-call",
                  session_id: null,
                },
              ]
        )
      )
    }
    if (url.pathname.endsWith("/traces/io"))
      return ok({
        data: [{ id: trace.traceId, input: "Review checkout", output: "Done" }],
      })
    if (url.pathname.endsWith(`/trace/${trace.traceId}/detail`)) {
      traceRequests.push(url)
      return ok({
        ...trace,
        spans: trace.spans.map((span) =>
          span.span_id === "root"
            ? {
                ...span,
                attributes: {
                  ...span.attributes,
                  "gen_ai.conversation.id": sessionId,
                },
              }
            : span
        ),
      })
    }
    if (url.pathname.endsWith("/trace/other-trace/detail")) {
      traceRequests.push(url)
      return ok({ ...trace, traceId: "other-trace" })
    }
    if (url.pathname.endsWith(`/session/${sessionId}/detail`)) {
      sessionRequests.push(url)
      return ok({ sessionId, traceCount: 1, traceIds: [trace.traceId] })
    }
    if (url.pathname.endsWith("/sessions/list")) return ok(list([]))
    if (url.pathname.endsWith("/sessions/usage")) return ok({ data: [] })
    return route.fallback()
  })
  return { ...fixture, traceRequests, sessionRequests, listFields }
}

const sessionDrawer = (page: Page) =>
  page.getByRole("dialog", { name: label("traceLabels.sessionDetail") })

test("Session ID column toggles and opens the Session without opening Trace detail", async ({
  page,
}, info) => {
  const fixture = await traceListFixture(page)
  await page.goto(listUrl)
  const columnName = label("traceLabels.sessionId")
  const toggle = page.getByRole("button", { name: columnName, exact: true })
  const column = page.getByRole("columnheader", {
    name: columnName,
    exact: true,
  })
  await expect(
    page.getByRole("cell", { name: "Review checkout" })
  ).toBeVisible()
  await expect(toggle).toHaveAttribute("aria-pressed", "false")
  await expect(column).toHaveCount(0)

  await toggle.press("Space")
  await expect(toggle).toHaveAttribute("aria-pressed", "true")
  await expect(column).toBeVisible()
  expect(fixture.listFields[0]).toContain("session_id")
  const sessionLink = page.getByRole("button", { name: sessionId, exact: true })
  await expect(sessionLink).toHaveAttribute("title", sessionId)
  await expect(sessionLink).toHaveCSS("text-overflow", "ellipsis")
  expect(
    await sessionLink.evaluate((link) => link.scrollWidth > link.clientWidth)
  ).toBe(true)
  const missingRow = page.getByRole("row").filter({ hasText: "isolated-call" })
  const columnIndex = await column.evaluate(
    (header: HTMLTableCellElement) => header.cellIndex
  )
  await expect(missingRow.getByRole("cell").nth(columnIndex)).toHaveText("-")
  await page.screenshot({
    path: info.outputPath("after-trace-list.png"),
    animations: "disabled",
  })

  await sessionLink.click()
  const session = sessionDrawer(page)
  await expect(session.getByTestId("native-session-turn")).toContainText(
    "Review checkout"
  )
  await expect(session.getByText(sessionId, { exact: true })).toBeVisible()
  await expect(page.getByTestId("native-trace-detail")).toHaveCount(0)
  expect(fixture.traceRequests).toEqual([])
  const query = fixture.sessionRequests[0].searchParams
  expect(query.get("from")).toBe(from)
  expect(query.get("to")).toBe(to)
  expect(query.get("agent_uuid")).toBe("agent")
  await expect(page).toHaveURL((url) => {
    const params = url.searchParams
    return (
      params.get("view") === "trace" &&
      params.get("sessionId") === sessionId &&
      params.get("session_from") === from &&
      params.get("session_to") === to
    )
  })
  const copiedSessionUrl = page.url()

  // Reloading restores the Session drawer and its window while keeping the originating Trace list behind it.
  await page.reload()
  await expect(session.getByTestId("native-session-turn")).toContainText(
    "Review checkout"
  )
  await expect(session.getByText(sessionId, { exact: true })).toBeVisible()
  expect(fixture.sessionRequests).toHaveLength(2)
  const reloadQuery = fixture.sessionRequests[1].searchParams
  expect(reloadQuery.get("from")).toBe(from)
  expect(reloadQuery.get("to")).toBe(to)

  // Closing the reloaded drawer returns to the originating Trace list and clears session URL params.
  await page.keyboard.press("Escape")
  await expect(session).toBeHidden()
  await expect(
    page.getByRole("cell", { name: "Review checkout" })
  ).toBeVisible()
  await expect(page).toHaveURL((url) => {
    const params = url.searchParams
    return (
      !params.has("view") &&
      !params.has("sessionId") &&
      !params.has("session_from") &&
      !params.has("session_to")
    )
  })

  // Opening the copied URL directly restores the Session drawer and returns to the Trace list on close.
  await page.goto(copiedSessionUrl)
  await expect(session.getByTestId("native-session-turn")).toContainText(
    "Review checkout"
  )
  await expect(session.getByText(sessionId, { exact: true })).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(session).toBeHidden()
  await expect(
    page.getByRole("cell", { name: "Review checkout" })
  ).toBeVisible()
  await expect(toggle).toHaveAttribute("aria-pressed", "false")
  await toggle.click()
  await expect(sessionLink).toBeVisible()
  await sessionLink.click()
  await expect(session).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(session).toBeHidden()
  await expect(sessionLink).toBeVisible()

  await toggle.click()
  await expect(toggle).toHaveAttribute("aria-pressed", "false")
  await expect(column).toHaveCount(0)
  await expect(sessionLink).toHaveCount(0)

  await missingRow.getByText("isolated-call", { exact: true }).click()
  const header = page.getByTestId("native-trace-header")
  await expect(header).toBeVisible()
  await expect(
    header.getByRole("button", {
      name: label("traceLabels.viewSession"),
      exact: true,
    })
  ).toHaveCount(0)
  expect(fixture.unexpected).toEqual([])
})

for (const colorScheme of ["light", "dark"] as const) {
  test(`Trace header action fits and opens the Session at 360px in ${colorScheme} mode`, async ({
    page,
  }, info) => {
    await page.setViewportSize({ width: 360, height: 800 })
    await page.emulateMedia({ colorScheme })
    const fixture = await traceListFixture(page)
    await page.goto(`${listUrl}&traceId=${trace.traceId}`)
    const header = page.getByTestId("native-trace-header")
    const viewSession = header.getByRole("button", {
      name: label("traceLabels.viewSession"),
      exact: true,
    })
    await expect(page.locator("html")).toHaveClass(
      new RegExp(`\\b${colorScheme}\\b`)
    )
    await expect(viewSession).toBeInViewport({ ratio: 1 })
    await expect(
      header.getByRole("button", { name: label("common.close"), exact: true })
    ).toBeInViewport({ ratio: 1 })
    expect(
      await header.evaluate((el) => el.scrollWidth <= el.clientWidth)
    ).toBe(true)
    await page.screenshot({
      path: info.outputPath(`after-trace-header-${colorScheme}.png`),
      animations: "disabled",
    })
    await viewSession.focus()
    await expect(page.getByRole("tooltip")).toHaveText(sessionId)
    await viewSession.press("Enter")
    await expect(
      sessionDrawer(page).getByTestId("native-session-turn")
    ).toContainText("Review checkout")
    await expect(header).toBeHidden()
    expect(fixture.unexpected).toEqual([])
  })
}

test("a public trace with a session keeps its session metadata read-only", async ({
  page,
}) => {
  await prepare(page)
  const unexpected = await publicTrace(page, { ...trace, sessionId })
  const header = page.getByTestId("native-trace-header")
  await expect(header).toBeVisible()
  await expect(
    header.getByRole("button", {
      name: label("traceLabels.viewSession"),
      exact: true,
    })
  ).toHaveCount(0)
  const preview = page.locator('[data-trace-panel="preview"]')
  await expect(preview.getByText(sessionId, { exact: true })).toBeVisible()
  await expect(
    preview.getByRole("button", { name: new RegExp(sessionId) })
  ).toHaveCount(0)
  expect(unexpected).toEqual([])
})
