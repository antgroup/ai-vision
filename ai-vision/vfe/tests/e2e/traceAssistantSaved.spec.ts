import { expect, test } from "@playwright/test"
import { mcpPage, prepare, trace } from "./traceLabs.fixtures"

test("explicitly save a local answer, revisit it after reload, rate and delete it", async ({
  page,
}, info) => {
  await prepare(page, "zh-CN")
  const fixture = await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions: ["telemetry.trace.read"],
  })
  const agentApi = "/api/v1/spaces/space-a/trace-assistant/agents/agent/signoz"
  const path = agentApi + "/runs"
  const uuid = "11111111-2222-4333-8444-555555555555"
  const question = "调用 [4] 的状态和耗时如何？"
  const answer = "[4] 状态为失败，耗时 2.00s，Token 用量 未上报。"
  let reads = 0
  let items: Record<string, unknown>[] = []
  const writes: string[] = []
  const ratings: (boolean | null)[] = []
  await page.route("**" + agentApi + "/**", (route) => {
    const request = route.request()
    const endpoint = new URL(request.url()).pathname
    const method = request.method()
    const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } })
    if (method === "GET" && endpoint === path) {
      reads++
      return ok({ items, limit: 40 })
    }
    writes.push(method)
    if (method === "POST" && endpoint === path) {
      const { attached, ...run } = request.postDataJSON()
      // Saved answers must not carry excerpts, source IDs or the raw rows.
      expect(attached).toBe(false)
      expect(run).toEqual({
        scope: "spans",
        mode: "local",
        state: "answered",
        question,
        answer,
        total_rows: 5,
        citation_count: 1,
        elapsed_ms: expect.any(Number),
      })
      expect(Number.isInteger(run.elapsed_ms)).toBe(true)
      expect(run.elapsed_ms).toBeGreaterThanOrEqual(0)
      items = [
        { ...run, uuid, created_at: "2026-10-16T00:08:00Z", helpful: null },
      ]
      return ok(items[0])
    }
    if (endpoint !== path + "/" + uuid || !items.length) return route.fallback()
    if (method === "PATCH") {
      const body = request.postDataJSON()
      expect(body).toEqual({ helpful: body.helpful })
      expect([true, false, null]).toContain(body.helpful)
      ratings.push(body.helpful)
      items[0] = { ...items[0], helpful: body.helpful }
      return ok(items[0])
    }
    if (method === "DELETE") {
      items = []
      return ok({})
    }
    return route.fallback()
  })

  await page.goto("/trace?spaceId=space-a&agent=Codex&traceId=" + trace.traceId)
  const drawer = page.getByTestId("native-trace-detail")
  const open = drawer.getByTestId("trace-assistant-open")
  await open.click()
  const panel = drawer.getByTestId("trace-assistant")
  const composer = panel.locator("textarea")
  await composer.fill(question)
  await composer.press("Enter")
  await expect(panel).toContainText(answer)
  await expect(panel.getByTestId("trace-evidence")).toContainText(
    "github.search"
  )
  const browse = panel.getByTestId("question-history-open")
  await browse.click()
  const history = panel.getByTestId("question-history")
  const recent = history.getByTestId("question-run")
  await recent.locator("summary").click()
  await expect(
    recent.getByRole("button", { name: /github\.search/ })
  ).toBeVisible()
  await recent.getByTestId("save-run").click()
  expect(reads).toBe(0)
  await expect(page.getByTestId("confirm-save-run")).toBeVisible()
  expect(writes).toEqual([])
  await page.getByTestId("confirm-save-run").click()
  await expect.poll(() => items.length).toBe(1)
  await expect(recent.getByRole("status")).toBeVisible()
  expect(writes).toEqual(["POST"])

  const beforeReload = reads
  await page.reload()
  await open.click()
  await browse.click()
  await expect(recent).toHaveCount(0)
  await panel.getByTestId("saved-runs-tab").click()
  const saved = panel.locator('details[data-testid="saved-run"]')
  await expect(saved.locator("summary")).toContainText(question)
  expect(reads).toBeGreaterThan(beforeReload)
  await saved.locator("summary").click()
  await expect(saved.getByText(answer, { exact: true })).toBeVisible()
  // A saved reference is historical text and cannot select a current span.
  await expect(saved.getByTestId("trace-evidence")).toHaveCount(0)
  await expect(
    saved.getByRole("button", { name: /\[4\]|github\.search/ })
  ).toHaveCount(0)
  await expect(saved.getByRole("link")).toHaveCount(0)
  await saved.getByTestId("helpful-run").click()
  await expect.poll(() => ratings).toEqual([true])
  await expect(saved.getByTestId("helpful-run")).toHaveAttribute(
    "aria-pressed",
    "true"
  )
  await page.screenshot({
    path: info.outputPath("saved-runs.png"),
    animations: "disabled",
  })
  await saved.getByTestId("unhelpful-run").click()
  await expect.poll(() => ratings).toEqual([true, false])
  await expect(saved.getByTestId("unhelpful-run")).toHaveAttribute(
    "aria-pressed",
    "true"
  )
  const filters = history.getByRole("combobox")
  await filters.selectOption("helpful")
  await expect(saved).toHaveCount(0)
  await filters.selectOption("unhelpful")
  await saved.locator("summary").click()
  await saved.getByTestId("delete-run").click()
  await expect(page.getByTestId("confirm-delete-run")).toBeVisible()
  expect(items).toHaveLength(1)
  await page.getByTestId("confirm-delete-run").click()
  await expect(saved).toHaveCount(0)
  expect(items).toHaveLength(0)
  expect(writes).toEqual(["POST", "PATCH", "PATCH", "DELETE"])
  expect(fixture.unexpected).toEqual([])
})
