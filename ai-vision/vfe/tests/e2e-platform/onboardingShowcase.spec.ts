import { expect, test } from "@playwright/test"
import { uiText } from "../e2e/traceLabs.fixtures"

test.skip(
  !process.env.AIVISION_DEMO_SPACE_ID,
  "Requires an isolated empty Space"
)

const demoLocale = (process.env.AIVISION_DEMO_LOCALE || "zh-CN") as
  | "zh-CN"
  | "en-US"
  | "ja-JP"

test("the presenter can open each sample scene without a model connection", async ({
  browser,
  page,
}, testInfo) => {
  test.setTimeout(180_000)
  const spaceId = process.env.AIVISION_DEMO_SPACE_ID!
  const scope = encodeURIComponent(spaceId)
  const agentPath = `/api/v2/spaces/${scope}/agents`
  const modelsPath = `/api/v1/spaces/${scope}/diagnose/model-connections`
  const demoPath = `/api/v1/spaces/${scope}/onboarding/demo`
  const read = async (path: string) => {
    const response = await page.request.get(path)
    expect(response.ok(), path).toBeTruthy()
    const { code, data } = await response.json()
    expect(code).toBe(0)
    return data
  }
  const capture = async (name: string) => {
    const path = testInfo.outputPath(`${name}.png`)
    await page.screenshot({ path, animations: "disabled" })
    await testInfo.attach(name, { path, contentType: "image/png" })
  }
  expect((await read(agentPath)).agents).toEqual([])
  expect((await read(modelsPath)).items).toEqual([])
  await page.addInitScript((language) => {
    try {
      localStorage.setItem("language", language)
      localStorage.setItem("vite-ui-theme", "light")
    } catch {
      /* Sandbox frames have no storage. */
    }
  }, demoLocale)
  const label = (key: string) => uiText(demoLocale, key)
  await page.goto(`/dashboard?spaceId=${scope}`)
  const welcome = page.locator(".product-guide-offer")
  await expect(welcome).toBeVisible()

  const menu = page.getByRole("button", {
    name: label("productGuide.demo.headerEntry"),
    exact: true,
  })
  const dialog = page.getByRole("dialog", {
    name: label("productGuide.demo.entry"),
    exact: true,
  })
  const card = page.locator(".product-guide-card")
  const openScene = async (
    name: string,
    imported = true,
    expectGuide = false
  ) => {
    await menu.click()
    await dialog.getByText(name, { exact: true }).click()
    await expect(dialog.getByRole("radio", { name, exact: true })).toBeChecked()
    const pending = page.waitForResponse(
      (response) =>
        response.request().method() === "POST" &&
        new URL(response.url()).pathname === demoPath
    )
    await dialog
      .getByRole("button", {
        name: label(
          imported ? "productGuide.demo.openScene" : "productGuide.demo.confirm"
        ),
        exact: true,
      })
      .click()
    const response = await pending
    expect(response.ok()).toBeTruthy()
    const { code, data } = await response.json()
    expect(code).toBe(0)
    await expect(dialog).toHaveCount(0, { timeout: 65_000 })
    if (!expectGuide) await expect(card).toHaveCount(0)
    expect(new URL(page.url()).searchParams.get("agent_uuid")).toBe(
      data.agent_uuid
    )
    return data
  }

  await expect(menu).toBeVisible()
  await capture("00-showcase-entry")
  await welcome
    .getByRole("button", {
      name: label("productGuide.skip"),
      exact: true,
    })
    .click()
  await expect(welcome).toHaveCount(0)
  await menu.click()
  await expect(dialog.getByRole("radio")).toHaveCount(10)
  await expect(
    dialog.getByRole("radio", {
      name: label("productGuide.demo.scenarios.guided.title"),
    })
  ).toBeChecked()
  await expect(
    dialog.getByRole("radio", {
      name: label("productGuide.demo.scenarios.pilotCapture.title"),
    })
  ).not.toBeChecked()
  await capture("01-showcase-picker")
  await dialog
    .getByRole("button", { name: label("common.cancel"), exact: true })
    .click()
  expect((await read(agentPath)).agents).toEqual([])

  const demo = await openScene(
    label("productGuide.demo.scenarios.session.title"),
    false
  )
  const session = page.getByTestId("native-session-detail")
  await expect(session).toBeVisible()
  await expect(
    session.locator('[data-product-guide="demo-data"]')
  ).toBeVisible()
  expect(new URL(page.url()).searchParams.get("sessionId")).toBe(
    demo.scenarios.session.session_id
  )
  expect(demo.scenarios.session.turns).toHaveLength(3)
  await expect(session.getByTestId("native-session-turn")).toHaveCount(3)
  const simulatedCostLabel = label("modelPricing.cost.demoAmount")
    .split("{{")[0]
    .replace(/[:：]\s*$/, "")
    .trim()
  const cost = session.locator('[data-cost-summary][data-demo-cost="true"]')
  await expect(cost.first()).toContainText(
    new RegExp(`${simulatedCostLabel}.*USD.*[1-9]`)
  )
  await cost.first().locator("[data-cost-details-trigger]").click()
  await expect(
    page.getByText(label("modelPricing.cost.demoNote"))
  ).toBeVisible()
  await capture("02-session-cost")
  await cost.first().locator("[data-cost-details-trigger]").click()

  const shareGenerated = page.waitForResponse(
    (response) =>
      response.request().method() === "POST" &&
      new URL(response.url()).pathname.endsWith("/share-links/generate")
  )
  await session
    .getByRole("button", { name: label("traceLabels.share"), exact: true })
    .click()
  const shareResponse = await shareGenerated
  expect(shareResponse.ok()).toBeTruthy()
  const share = await shareResponse.json()
  expect(share.code).toBe(0)
  const shareUrl = new URL(share.data.url, page.url())
  expect(shareUrl.origin).toBe(new URL(page.url()).origin)
  const publicContext = await browser.newContext({ locale: demoLocale })
  try {
    const publicPage = await publicContext.newPage()
    await publicPage.goto(shareUrl.toString())
    const sharedSession = publicPage.getByTestId("native-session-detail")
    await expect(
      sharedSession.locator('[data-product-guide="demo-data"]')
    ).toBeVisible()
    await expect(
      sharedSession
        .locator('[data-cost-summary][data-demo-cost="true"]')
        .first()
    ).toContainText(simulatedCostLabel)
    await sharedSession
      .getByRole("button", { name: "Storage capacity forecast", exact: true })
      .click()
    const sharedTrace = publicPage.getByTestId("native-trace-detail")
    await expect(
      sharedTrace.locator('[data-cost-summary][data-demo-cost="true"]').first()
    ).toContainText(simulatedCostLabel)
  } finally {
    await publicContext.close()
  }
  const shareDialog = page.getByRole("dialog").last()
  await shareDialog
    .getByRole("button", { name: /Close|关闭|閉じる/ })
    .first()
    .click()
  await expect(
    session.getByRole("button", {
      name: label("productGuide.demo.headerEntry"),
    })
  ).toBeVisible()
  const detail = page.getByTestId("native-trace-detail")
  const verifyFocusedScene = async ({
    trace_id,
    span_id,
  }: {
    trace_id: string
    span_id: string
  }) => {
    await expect(page).toHaveURL(
      ({ searchParams }) =>
        searchParams.get("traceId") === trace_id &&
        searchParams.has("trace_from") &&
        searchParams.has("trace_to")
    )
    await expect(
      page.locator(
        `[data-product-guide="trace-row"][data-guide-trace="${trace_id}"]`
      )
    ).toBeAttached()
    await expect(detail).toHaveAttribute("data-guide-state", "ready")
    await expect(detail).toHaveAttribute("data-guide-selected", span_id)
  }
  const scenes = [
    [
      label("productGuide.demo.scenarios.mcp.title"),
      "mcp",
      "retrieve_policy",
      false,
    ],
    [
      label("productGuide.demo.scenarios.skill.title"),
      "skill",
      "retention-audit",
      true,
    ],
    [
      label("productGuide.demo.scenarios.decision.title"),
      "decision",
      "gpt-4.1-mini",
      false,
    ],
    [
      label("productGuide.demo.scenarios.subagent.title"),
      "subagent",
      "policy-verifier",
      true,
    ],
  ] as const

  for (const [title, key, evidence, guided] of scenes) {
    expect(await openScene(title, true, guided)).toEqual(demo)
    await verifyFocusedScene(demo.scenarios[key])
    await expect(detail).toContainText(evidence)
    await expect(
      detail.locator('[data-product-guide="demo-data"]')
    ).toBeVisible()
    if (key === "mcp") {
      await expect(
        detail.locator('[data-product-guide="mcp-span"]')
      ).toBeVisible()
      await expect(detail).toContainText("gpt-4o-mini")
      await expect(detail).toContainText("text-embedding-3-small")
      await expect(detail).not.toContainText("DemoPolicyChat")
    }
    if (key === "skill") {
      await expect(
        detail.getByText("shortfall_gib", { exact: true })
      ).toBeInViewport()
      await expect(card).toContainText(
        label("productGuide.steps.skillShortfall")
      )
      await card
        .getByRole("button", {
          name: label("productGuide.actions.finish"),
          exact: true,
        })
        .click()
    }
    if (key === "subagent") {
      await expect(card).toContainText(
        label("productGuide.steps.subagentBranch")
      )
      await card
        .getByRole("button", {
          name: label("productGuide.actions.next"),
          exact: true,
        })
        .click()
      await card
        .getByRole("button", {
          name: label("productGuide.actions.next"),
          exact: true,
        })
        .click()
      const tree = detail.getByTestId("trace-tree-results")
      await tree.getByText("Draft the release readiness report").click()
      await detail
        .locator('[data-trace-document="markdown"]:visible')
        .first()
        .click()
      await expect(
        page.getByRole("dialog", { name: /Markdown/i })
      ).toContainText("10 GiB/day × 30 days = 300 GiB")
      await capture("04a-subagent-markdown")
      await page
        .getByRole("dialog", { name: /Markdown/i })
        .getByRole("button", { name: label("common.close") })
        .click()
      await tree.getByText("publish_status_page").click()
      await detail
        .locator('[data-trace-document="html"]:visible')
        .first()
        .click()
      await expect(
        page.getByRole("dialog", { name: /HTML/i }).locator("iframe")
      ).toBeVisible()
      await capture("04b-subagent-html")
      await page
        .getByRole("dialog", { name: /HTML/i })
        .getByRole("button", { name: label("common.close") })
        .click()
      await card
        .getByRole("button", {
          name: label("productGuide.actions.finish"),
          exact: true,
        })
        .click()
    }
    await capture(`03-${key}-evidence`)
    if (key === "decision") {
      const decision = detail.locator("[data-decision-question]")
      await expect(decision).toHaveCount(1)
      await decision
        .getByRole("button", { name: "Draft the audit summary", exact: true })
        .click()
      await expect(detail).not.toHaveAttribute(
        "data-guide-selected",
        demo.scenarios.decision.span_id
      )
      await expect(
        detail.getByRole("heading", {
          name: "Draft the audit summary",
          exact: true,
        })
      ).toBeVisible()
      await capture("04-decision-execution")
    }
    await expect(
      detail.getByRole("button", {
        name: label("productGuide.demo.headerEntry"),
      })
    ).toBeVisible()
  }

  expect(
    await openScene(
      label("productGuide.demo.scenarios.assistant.title"),
      true,
      true
    )
  ).toEqual(demo)
  expect(new URL(page.url()).searchParams.get("scene")).toBe(
    demo.cost_comparison.scene
  )
  await expect(
    page.locator('[data-product-guide="assistant-cost"]')
  ).toHaveAttribute("data-guide-state", "ready", { timeout: 60_000 })
  await capture("08-assistant-totals")
  await card
    .getByRole("button", {
      name: label("productGuide.actions.next"),
      exact: true,
    })
    .click()
  const prompts = page.getByTestId("aggregate-prompts")
  await prompts
    .getByRole("button", {
      name: label("traceAssistant.costQA.askDrivers"),
      exact: true,
    })
    .click()
  await expect(page.getByTestId("aggregate-answer").last()).toContainText(
    "gpt-4o-mini"
  )
  await prompts
    .getByRole("button", {
      name: label("traceAssistant.costQA.askByGrowth"),
      exact: true,
    })
    .click()
  await expect(page.getByTestId("aggregate-answer").last()).toContainText(
    "gpt-4.1-mini"
  )
  await prompts
    .getByRole("button", {
      name: label("traceAssistant.costQA.askSavings"),
      exact: true,
    })
    .click()
  await expect(page.getByTestId("aggregate-answer").last()).toContainText(
    "0.0004656"
  )
  await capture("09-assistant-savings")
  await card
    .getByRole("button", {
      name: label("productGuide.actions.openUnknownUsage"),
      exact: true,
    })
    .click()
  await expect(page).toHaveURL(
    ({ searchParams }) =>
      searchParams.get("range") === "7d" &&
      !searchParams.has("scene") &&
      searchParams.get("traceId") === demo.scenarios.unknown_usage.trace_id
  )
  await expect(detail).toHaveAttribute(
    "data-guide-selected",
    demo.scenarios.unknown_usage.span_id
  )
  await capture("10-unknown-usage")
  await card
    .getByRole("button", {
      name: label("productGuide.actions.finish"),
      exact: true,
    })
    .click()

  expect(
    await openScene(label("productGuide.demo.scenarios.memory.title"))
  ).toEqual(demo)
  const memory = detail.locator("[data-powercontext-run]")

  const recall = demo.scenarios.memory

  await verifyFocusedScene(recall)
  const hits = memory.locator("[data-powercontext-run-hits]")
  const policy = memory.locator("[data-powercontext-item]")
  await expect(hits).toBeVisible()
  await expect(policy).toContainText("policy-atlas")
  await policy.scrollIntoViewIfNeeded()
  await expect(hits).toBeInViewport()
  await expect(policy).toBeInViewport()
  await capture("05-memory-recall")

  const now = Date.now()
  const memoryWindow = new URLSearchParams({
    agent_product: demo.agent_product,
    agent_uuid: demo.agent_uuid,
    fromTimestamp: String(now - 24 * 60 * 60 * 1000),
    toTimestamp: String(now),
  })
  const observations = await read(
    `/api/v2/spaces/${scope}/labs/memory/observations?${memoryWindow}`
  )
  const { servers } = observations
  expect(servers).toHaveLength(1)
  const engine = servers[0]
  expect(engine.serverId).toBe("powercontext")
  expect(engine.callKinds).toEqual(["native"])
  expect(engine.stats.calls).toBe(2)
  expect(engine.memoryStats.totalHits).toBe(1)
  const [recallCall, savedCall] = engine.recentCalls
  expect(recallCall).toMatchObject({
    toolName: "prepare_context",
    traceId: recall.trace_id,
    spanId: recall.span_id,
    hits: 1,
    status: "ok",
  })
  expect(savedCall).toMatchObject({
    toolName: "capture_content_source",
    status: "ok",
  })
  expect(savedCall.traceId).not.toBe(recallCall.traceId)
  const traceScope = new URLSearchParams({
    agent_product: demo.agent_product,
    agent_uuid: demo.agent_uuid,
    detail: "1",
  })
  const recalled = await read(
    `/api/v1/spaces/${scope}/signoz/trace/${recallCall.traceId}/detail?${traceScope}`
  )
  const saved = await read(
    `/api/v1/spaces/${scope}/signoz/trace/${savedCall.traceId}/detail?${traceScope}`
  )
  expect(recalled.sessionId).toMatch(/^demo-atlas-weekend-planning-/)
  expect(saved.sessionId).toMatch(/^demo-atlas-policy-handoff-/)

  await detail
    .getByRole("button", { name: label("common.close"), exact: true })
    .click()
  await page
    .getByRole("link", { name: new RegExp(label("nav.labsMemoryShort")) })
    .click()
  await page.getByRole("button", { name: /powercontext/i }).click()
  await page
    .getByRole("tab", {
      name: label("labs.mcp.drawer.tabCalls"),
      exact: true,
    })
    .click()
  const operations = page.getByRole("tabpanel")
  await expect(operations).toContainText(
    label("powerContextSpans.operation.prepareContext")
  )
  await expect(operations).toContainText(
    label("powerContextSpans.operation.captureContentSource")
  )
  await capture("06-memory-recent-operations")
  await operations.locator(`a[href*="focus_span=${savedCall.spanId}"]`).click()
  await expect(detail).toHaveAttribute("data-guide-selected", savedCall.spanId)
  await expect(memory.locator("[data-powercontext-run-sources]")).toBeVisible()
  await capture("07-memory-capture")

  expect(
    (await read(agentPath)).agents.map(({ uuid }: { uuid: string }) => uuid)
  ).toEqual([demo.agent_uuid])
  expect((await read(modelsPath)).items).toEqual([])
})
