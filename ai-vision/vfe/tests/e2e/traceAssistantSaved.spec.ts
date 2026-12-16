import { expect, test } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

test("saved rankings include measured values and inert references after reload", async ({
  page,
}) => {
  await prepare(page)
  await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions: ["telemetry.trace.read"],
  })
  const saved: Record<string, unknown>[] = []
  await page.route("**/trace-assistant/agents/agent/signoz/runs", (route) => {
    const request = route.request()
    if (request.method() === "POST") {
      const item = {
        ...request.postDataJSON(),
        uuid: "saved-" + saved.length,
        created_at: new Date().toISOString(),
        helpful: null,
      }
      saved.push(item)
      return route.fulfill({ json: { code: 0, data: item } })
    }
    return route.fulfill({
      json: { code: 0, data: { items: saved, limit: 40 } },
    })
  })
  await page.goto("/trace?spaceId=space-a&agent=Codex&traceId=" + trace.traceId)
  const drawer = page.getByTestId("native-trace-detail")
  const panel = drawer.getByTestId("trace-assistant")
  const open = drawer.getByTestId("trace-assistant-open")
  const history = panel.getByTestId("question-history-open")
  await open.click()
  const checks = [
    ["tokens", "[3] · 15 tokens"],
    ["latency", "[1] · 6.00s"],
  ]
  for (const [index, [topic, result]] of checks.entries()) {
    await panel.getByTestId("ask-" + topic).click()
    await expect(panel.getByTestId("trace-evidence").first()).toBeVisible()
    await history.click()
    const recent = panel.getByTestId("question-run").first()
    await recent.locator("summary").click()
    await recent.getByTestId("save-run").click()
    await expect(recent.getByTestId("save-preview")).toContainText(result)
    await recent.getByTestId("confirm-save-run").click()
    await expect.poll(() => saved[index]?.answer).toContain(result)
    expect(saved[index].answer).not.toMatch(
      /github.search|chat-model|labs-trace/
    )
    await history.click()
    await panel
      .getByRole("button", { name: uiText("en-US", "traceAssistant.clear") })
      .click()
  }
  await page.reload()
  await open.click()
  await history.click()
  await panel.getByTestId("saved-runs-tab").click()
  for (const [index, [, result]] of checks.entries()) {
    const item = panel.getByTestId("saved-run").nth(index)
    await item.locator("summary").click()
    await expect(item).toContainText(result)
    await expect(item.locator("a, [data-testid=trace-evidence]")).toHaveCount(0)
  }
})

for (const sensitive of [false, true]) {
  test(
    sensitive
      ? "reusing a media starter preserves its scope until the question changes"
      : "native media starters stay hidden without sensitive read access",
    async ({ page }) => {
      await prepare(page)
      await mcpPage(page, {
        traceDetail: true,
        navigate: false,
        spacePermissions: [
          "telemetry.trace.read",
          ...(sensitive ? ["telemetry.trace.read_sensitive"] : []),
        ],
      })
      const spans = trace.spans.map((span, index) =>
        index !== 2
          ? span
          : {
              ...span,
              attributes: {
                ...span.attributes,
                "gen_ai.input.messages": [
                  {
                    role: "user",
                    content: [
                      {
                        type: "image_url",
                        image_url: { url: "https://media.invalid/example" },
                      },
                    ],
                  },
                ],
              },
            }
      )
      await page.route(`**/signoz/trace/${trace.traceId}/detail?*`, (route) =>
        route.fulfill({ json: { code: 0, data: { ...trace, spans } } })
      )
      await page.goto(
        "/trace?spaceId=space-a&agent=Codex&traceId=" + trace.traceId
      )
      const drawer = page.getByTestId("native-trace-detail")
      await drawer.getByTestId("trace-assistant-open").click()
      const panel = drawer.getByTestId("trace-assistant")
      if (!sensitive) {
        await expect(panel.getByTestId("ask-errors")).toBeVisible()
        await expect(panel.getByTestId("ask-media")).toHaveCount(0)
        return
      }
      await panel.getByTestId("ask-media").click()
      const evidence = panel.getByTestId("trace-evidence")
      await expect(evidence).toHaveCount(1)
      const input = panel.locator("textarea")
      for (const changed of [false, true]) {
        await panel.getByTestId("question-history-open").click()
        const item = panel.getByTestId("question-run").first()
        await item.locator("summary").click()
        await item
          .getByText(uiText("en-US", "traceAssistant.journal.reuse"))
          .click()
        await expect(input).toHaveValue(
          uiText("en-US", "traceAssistant.prompts.media")
        )
        if (changed) await input.fill("Which calls contain documents?")
        await input.press("Enter")
        await expect(evidence).toHaveCount(2)
        await expect(evidence.last()).toContainText("[3]")
      }
      await expect(panel.getByRole("log")).toContainText("Matching records for")
      await input.fill(uiText("en-US", "traceAssistant.prompts.media"))
      await input.press("Enter")
      await expect(evidence).toHaveCount(3)
      await expect(evidence.last()).toContainText("[3]")
    }
  )
}

test("explicitly save a local answer, find it after reload and delete it", async ({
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
  // Existing bookmarks can still carry feedback from an older client.
  items[0].helpful = true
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
  await expect(saved.getByTestId(/^(un)?helpful-run$/)).toHaveCount(0)
  await expect(history.getByRole("combobox")).toHaveCount(0)
  await page.screenshot({
    path: info.outputPath("saved-runs.png"),
    animations: "disabled",
  })
  const search = history.getByRole("searchbox")
  await search.fill("3.00s")
  await expect(saved).toHaveCount(0)
  await search.fill("2.00s")
  await expect(saved.locator("summary")).toContainText(question)
  await saved.locator("summary").click()
  await saved.getByTestId("delete-run").click()
  await expect(page.getByTestId("confirm-delete-run")).toBeVisible()
  expect(items).toHaveLength(1)
  await page.getByTestId("confirm-delete-run").click()
  await expect(saved).toHaveCount(0)
  expect(items).toHaveLength(0)
  expect(writes).toEqual(["POST", "DELETE"])
  expect(fixture.unexpected).toEqual([])
})
