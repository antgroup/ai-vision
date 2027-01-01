import { readFile } from "node:fs/promises"
import { join } from "node:path"
import { deriveMappedSessionId } from "../../src/features/telemetry-import/sessionMapping"
import {
  expect,
  test,
  type Download,
  type Locator,
  type Page,
} from "@playwright/test"
import {
  guideAgent,
  guideFixture,
  guideTraceId,
  type FixtureState,
} from "./productGuide.fixtures"
import { uiText } from "./traceLabs.fixtures"

import {
  agentUuid,
  crossesStage,
  emptyList,
  entryPoints,
  error,
  expiredAt,
  failing,
  failingId,
  fixture,
  from,
  host,
  importApi,
  instant,
  instantId,
  jobId,
  jobPath,
  mappedSession,
  mockNative,
  namespace,
  nativeApi,
  newer,
  newerId,
  ok,
  project,
  rawSession,
  spaceId,
  stageEdge,
  stageId,
  timeBounds,
  to,
  traceScope,
  wizard,
} from "./telemetryImport.fixtures"

test.use({ timezoneId: "UTC" })

const t = (key: string, locale = "en-US") =>
  uiText(locale, `telemetryImport.${key}`)
function importButton(page: Page, key: string, locale = "en-US") {
  return page.getByRole("button", { name: t(key, locale), exact: true })
}

function importTab(page: Page, key: string, locale = "en-US") {
  return page.getByRole("tab", { name: t(key, locale), exact: true })
}

function importSummary(page: Page, key: string, locale = "en-US") {
  return page.locator("summary").filter({ hasText: t(key, locale) })
}

const inspectJob = (page: Page, locale = "en-US") =>
  page.getByRole("button", {
    name: t("jobs.inspectProject", locale).replace("{{project}}", project),
    exact: true,
  })

async function capture(
  page: Page,
  name: string,
  { section, height }: { section?: Locator; height?: number } = {}
) {
  const dir = process.env.AIVISION_IMPORT_SCREENSHOTS
  if (!dir) return
  const options = {
    path: join(dir, `${name}.png`),
    animations: "disabled" as const,
  }
  const viewport = page.viewportSize()
  if (height && viewport) await page.setViewportSize({ ...viewport, height })
  try {
    if (section) await section.screenshot(options)
    else await page.screenshot(options)
  } finally {
    if (height && viewport) await page.setViewportSize(viewport)
  }
}

async function expectRoute(
  page: Page,
  path: string,
  params: Record<string, string>
) {
  await expect(page).toHaveURL((url) => {
    return (
      url.pathname === path &&
      Object.entries(params).every(
        ([key, value]) => url.searchParams.get(key) === value
      )
    )
  })
}

async function expectUnclippedText(text: Locator) {
  await expect(text).toBeVisible()
  await expect
    .poll(() =>
      text.evaluate((element) => {
        const range = document.createRange()
        range.selectNodeContents(element)
        const bounds = element.getBoundingClientRect()
        return [...range.getClientRects()].every(
          ({ left, right, top, bottom }) =>
            left >= Math.max(0, bounds.left) - 1 &&
            right <= Math.min(window.innerWidth, bounds.right) + 1 &&
            top >= bounds.top - 1 &&
            bottom <= bounds.bottom + 1
        )
      })
    )
    .toBe(true)
}

test("a new import starts without probes and a disabled deployment blocks setup", async ({
  page,
}) => {
  const { imports, native, controls, unexpected } = await fixture(page, {
    enabled: false,
  })
  await page.goto(wizard)
  await expect(
    page.getByRole("heading", { name: t("title"), exact: true })
  ).toBeVisible()
  await importButton(page, "flow.help").click()
  await expect(page.getByText(t("before.skip"), { exact: true })).toBeVisible()
  await expect(
    page.locator("p").filter({ hasText: t("before.skipHelp") })
  ).toBeVisible()
  await expect(
    page.getByText(t("historyIrreversible"), { exact: true })
  ).toBeVisible()
  await page.keyboard.press("Escape")
  expect(imports).toEqual([])
  expect(native).toEqual([])
  await capture(page, "01b-zero-probe-en")

  await importButton(page, "flow.checkEnv").click()
  await expect(
    page.getByText(t("issues.telemetry_import_disabled")).first()
  ).toBeVisible()
  await expect(
    page.getByText(t("readiness.disabled"), { exact: true })
  ).toBeVisible()
  await expect(importButton(page, "actions.start")).toHaveCount(0)
  await expect(importButton(page, "connect.test")).toHaveCount(0)
  expect(imports.map(({ method, url }) => [method, url.pathname])).toEqual([
    ["GET", `${importApi}/readiness`],
  ])
  expect(native).toEqual([])

  controls.enabled = true
  await importButton(page, "readiness.refresh").click()
  await expect(importButton(page, "flow.ready")).toBeVisible()
  await expect(importButton(page, "connect.test")).toBeEnabled()
  expect(imports.map(({ url }) => url.pathname)).toEqual([
    `${importApi}/readiness`,
    `${importApi}/readiness`,
  ])
  expect(native).toEqual([])
  expect(unexpected).toEqual([])
})

test("a blocked start shows the specific reasons or the preflight message alone", async ({
  page,
}) => {
  const { imports, native } = await fixture(page, { state: "ready" })
  await page.goto(jobPath)
  const key = "telemetry_import_preflight_blocked"
  const reasons = page
    .getByRole("alert")
    .filter({ hasText: t("blocking") })
    .getByRole("listitem")
  const blockStart = async (blockers?: string[]) => {
    await page.route(
      `**${importApi}/${jobId}/start`,
      (route) =>
        error(route, 409, key, { error_key: key, blocking_errors: blockers }),
      { times: 1 }
    )
    await importButton(page, "actions.start").click()
  }

  const agent = "target_agent_unavailable"
  const active = "space_import_already_active"
  await blockStart([agent, active, agent])
  await expect(reasons).toHaveText([
    t(`issues.${agent}`),
    t(`issues.${active}`),
  ])

  await blockStart(["future_blocker"])
  await expect(reasons).toHaveText([
    t("issues.unknownCode").replace("{{code}}", "future_blocker"),
  ])

  await blockStart()
  await expect(reasons).toHaveText([t(`issues.${key}`)])
  expect(
    imports.filter(({ url }) => url.pathname.endsWith("/readiness"))
  ).toHaveLength(1)
  expect(native).toEqual([])
})

test("draft creation explains target Agent lookup and ownership errors", async ({
  page,
}) => {
  const { native } = await fixture(page, { saved: false })
  await page.goto(wizard)
  await importButton(page, "flow.checkEnv").click()
  await importButton(page, "connect.test").click()
  await importButton(page, "flow.next").click()
  await page
    .getByRole("combobox", { name: t("target.agent"), exact: true })
    .click()
  await page.getByRole("option", { name: "Codex", exact: true }).click()
  await page
    .getByRole("button", {
      name: t("flow.days").replace("{{count}}", "7"),
      exact: true,
    })
    .click()
  const alert = page.getByRole("alert").filter({ hasText: t("blocking") })
  for (const [status, key] of [
    [404, "target_agent_not_found"],
    [403, "target_agent_not_owned"],
  ] as const) {
    await page.route(
      `**${importApi}`,
      (route) => error(route, status, key, { error_key: key }),
      { times: 1 }
    )
    await importButton(page, "target.createCheck").click()
    await expect(alert.getByRole("listitem")).toHaveText([t(`issues.${key}`)])
  }
  expect(native).toEqual([])
})

test("a returning Admin checks readiness only when opening an actionable import", async ({
  page,
}) => {
  const { imports, native } = await fixture(page, { state: "ready" })
  await page.goto(wizard)
  await importTab(page, "flow.history").click()
  const inspect = page.getByRole("button", {
    name: `Inspect import for ${project}`,
  })
  await expect(inspect).toBeVisible()
  expect(imports.map(({ method, url }) => [method, url.pathname])).toEqual([
    ["GET", importApi],
  ])
  await inspect.click()
  await expect(importButton(page, "actions.start")).toBeEnabled()
  expect(
    imports.filter(({ url }) => url.pathname.endsWith("/readiness"))
  ).toHaveLength(1)
  expect(native).toEqual([])
})

test("a direct job link waits for readiness and can retry a failed check", async ({
  page,
}) => {
  const { controls, imports } = await fixture(page, {
    state: "ready",
    enabled: false,
  })
  const gate = Promise.withResolvers<void>()
  await page.route(
    `**${importApi}/readiness`,
    async (route) => {
      await gate.promise
      await error(route, 503, "service_unavailable")
    },
    { times: 1 }
  )
  await page.goto(jobPath)
  const start = importButton(page, "actions.start")
  const check = importButton(page, "actions.check")
  const retry = importButton(page, "readiness.refresh")
  await expect(
    page.getByText(t("readiness.loading"), { exact: true })
  ).toBeVisible()
  await expect(start).toHaveCount(0)
  await expect(check).toHaveCount(0)
  await expect(importButton(page, "actions.cancel")).toBeEnabled()
  gate.resolve()
  await expect(retry).toBeEnabled()
  await expect(start).toHaveCount(0)
  await retry.click()
  await expect(
    page.getByText(t("issues.telemetry_import_disabled"), { exact: true })
  ).toBeVisible()
  await expect(start).toHaveCount(0)
  controls.enabled = true
  await retry.click()
  await expect(start).toBeEnabled()
  await expect(check).toBeEnabled()
  expect(imports.filter(({ method }) => method === "POST")).toHaveLength(0)
})

test("browser Back returns from job detail to Import history instead of exiting the page", async ({
  page,
}) => {
  await fixture(page, { state: "ready" })
  await entryPoints(page, 1, false)
  await page.goto(`/settings?spaceId=${spaceId}`)
  const settingsLink = page.getByRole("link", { name: t("settingsOpen") })
  await expect(settingsLink).toBeVisible()
  await settingsLink.click()
  await expect(
    page.getByRole("heading", { name: t("title"), exact: true })
  ).toBeVisible()

  await importTab(page, "flow.history").click()
  const inspect = inspectJob(page)
  await expect(inspect).toBeVisible()
  await expectRoute(page, "/settings/telemetry-import", {
    spaceId,
    view: "history",
  })

  await inspect.click()
  await expect(importButton(page, "actions.start")).toBeEnabled()
  await expectRoute(page, "/settings/telemetry-import", {
    spaceId,
    view: "history",
    job: jobId,
  })

  await page.goBack()
  await expect(inspect).toBeVisible()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/settings/telemetry-import" &&
      url.searchParams.get("view") === "history" &&
      !url.searchParams.has("job")
  )

  await page.goBack()
  await expect(importButton(page, "flow.checkEnv")).toBeVisible()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/settings/telemetry-import" &&
      !url.searchParams.has("view") &&
      !url.searchParams.has("job")
  )

  await page.goBack()
  await expectRoute(page, "/settings", { spaceId })
})

test("step 1 validates rate limit inline, step 2 preserves cutover milliseconds, and switching tabs clears secrets", async ({
  page,
}) => {
  const { imports } = await fixture(page, { saved: false })
  const cutoverId = "1c50e5c0c64f48609bf58d59ebbb4029"
  const subsecondCutover = "2026-12-11T00:00:15.345Z"
  await page.route(`**${nativeApi}/traces/list`, (route) =>
    ok(route, {
      ...emptyList,
      data: [
        {
          trace_id: cutoverId,
          start_time_unix_nano: String(
            BigInt(Date.parse(subsecondCutover)) * 1_000_000n
          ),
        },
      ],
    })
  )
  await page.route(`**${nativeApi}/trace/${cutoverId}/detail?*`, (route) =>
    ok(route, {
      traceId: cutoverId,
      meta: { complete: true },
      spans: [
        {
          span_id: "a000000000000001",
          resource: { "aivision.agent.id": agentUuid },
        },
      ],
    })
  )

  const field = (key: string) => page.getByLabel(t(key), { exact: true })
  await page.goto(wizard)
  await importButton(page, "flow.checkEnv").click()
  await importTab(page, "flow.manual").click()
  await field("connect.host").fill(host)
  await field("connect.publicKey").fill("fixture-public")
  await field("connect.secretKey").fill("fixture-secret")
  await importButton(page, "connect.test").click()
  const next = importButton(page, "flow.next")
  await expect(next).toBeEnabled()

  await importSummary(page, "connect.advanced").click()
  const rateInput = field("connect.rate")
  await rateInput.fill("0")
  await expect(
    page.getByRole("alert").filter({ hasText: t("issues.invalid_rate_limit") })
  ).toBeVisible()
  await expect(rateInput).toHaveAttribute("aria-invalid", "true")
  await expect(next).toBeDisabled()

  await rateInput.fill("")
  await expect(next).toBeDisabled()
  await expect(
    page.getByRole("alert").filter({ hasText: t("issues.invalid_rate_limit") })
  ).toBeVisible()

  await rateInput.fill("1.5")
  await expect(
    page.getByRole("alert").filter({ hasText: t("issues.invalid_rate_limit") })
  ).toHaveCount(0)
  await expect(rateInput).not.toHaveAttribute("aria-invalid", "true")
  await expect(next).toBeEnabled()

  // Switching to Import history unmounts setup and clears in-memory secrets.
  await importTab(page, "flow.history").click()
  await expect(field("connect.secretKey")).toHaveCount(0)
  await importTab(page, "flow.new").click()
  await expect(importButton(page, "flow.checkEnv")).toBeVisible()
  await importButton(page, "flow.checkEnv").click()
  await importButton(page, "connect.test").click()
  await importButton(page, "flow.next").click()

  await page
    .getByRole("combobox", { name: t("target.agent"), exact: true })
    .click()
  await page.getByRole("option", { name: "Codex", exact: true }).click()
  await page
    .getByRole("button", {
      name: t("flow.days").replace("{{count}}", "1"),
      exact: true,
    })
    .click()

  const fromInput = field("target.from")
  const toInput = field("target.to")
  await expect(fromInput).not.toHaveAttribute("step")
  await expect(toInput).not.toHaveAttribute("step")
  await expect(fromInput).toHaveValue(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/)
  await expect(toInput).toHaveValue(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/)

  await importButton(page, "flow.cut").click()
  await expect(toInput).toHaveValue("2026-12-11T00:00:15.345")
  await expect(toInput).toHaveAttribute("step", "0.001")

  await fromInput.fill("2026-12-10T00:00")
  const submit = importButton(page, "target.createCheck")
  await expect(submit).toHaveText("Check import scope")
  await submit.click()
  await expect
    .poll(() =>
      imports.find(
        ({ method, url }) => method === "POST" && url.pathname === importApi
      )
    )
    .toBeDefined()
  const create = imports.find(
    ({ method, url }) => method === "POST" && url.pathname === importApi
  )
  expect(create?.body).toMatchObject({
    window_from: "2026-12-10T00:00:00.000Z",
    window_to: subsecondCutover,
  })
})

test("correcting request rate sequentially after attempting to collapse Advanced settings keeps focus and submits 1.5", async ({
  page,
}) => {
  const { imports } = await fixture(page, { saved: false })
  const field = (key: string) => page.getByLabel(t(key), { exact: true })
  await page.goto(wizard)
  await importButton(page, "flow.checkEnv").click()
  await importButton(page, "connect.test").click()
  const next = importButton(page, "flow.next")
  await expect(next).toBeEnabled()

  const summary = importSummary(page, "connect.advanced")
  const details = summary.locator("..")
  await summary.click()
  await expect(details).toHaveAttribute("open", "")

  const rateInput = field("connect.rate")
  await rateInput.fill("")
  await expect(next).toBeDisabled()
  await expect(
    page.getByRole("alert").filter({ hasText: t("issues.invalid_rate_limit") })
  ).toBeVisible()

  // Attempting to collapse while invalid must keep the panel open without recording closed state.
  await summary.click()
  await expect(details).toHaveAttribute("open", "")
  await expect(next).toBeDisabled()

  // Refocus and type "1.5" one key at a time: "1" must not collapse the panel or drop ".5".
  await rateInput.focus()
  await rateInput.pressSequentially("1.5")
  await expect(details).toHaveAttribute("open", "")
  await expect(rateInput).toBeFocused()
  await expect(rateInput).toHaveValue("1.5")
  await expect(next).toBeEnabled()

  // Once valid, clicking summary collapses normally.
  await summary.click()
  await expect(details).not.toHaveAttribute("open", "")

  await next.click()
  await page
    .getByRole("combobox", { name: t("target.agent"), exact: true })
    .click()
  await page.getByRole("option", { name: "Codex", exact: true }).click()
  await page
    .getByRole("button", {
      name: t("flow.days").replace("{{count}}", "1"),
      exact: true,
    })
    .click()
  await importButton(page, "target.createCheck").click()
  await expect
    .poll(() =>
      imports.find(
        ({ method, url }) => method === "POST" && url.pathname === importApi
      )
    )
    .toBeDefined()
  const create = imports.find(
    ({ method, url }) => method === "POST" && url.pathname === importApi
  )
  expect(create?.body).toMatchObject({ rate_limit_rps: 1.5 })
})

test("browser Back after switching from Edit scope to Import history renders ordinary job detail without Edit scope", async ({
  page,
}) => {
  const { controls } = await fixture(page, { saved: false })
  const field = (key: string) => page.getByLabel(t(key), { exact: true })
  await page.goto(wizard)
  await importButton(page, "flow.checkEnv").click()
  await importTab(page, "flow.manual").click()
  await field("connect.host").fill(host)
  await field("connect.publicKey").fill("fixture-public")
  await field("connect.secretKey").fill("fixture-secret")
  await importButton(page, "connect.test").click()
  await importButton(page, "flow.next").click()
  await page
    .getByRole("combobox", { name: t("target.agent"), exact: true })
    .click()
  await page.getByRole("option", { name: "Codex", exact: true }).click()
  await page
    .getByRole("button", {
      name: t("flow.days").replace("{{count}}", "7"),
      exact: true,
    })
    .click()
  const originalFrom = await field("target.from").inputValue()
  controls.blocked = true
  await importButton(page, "target.createCheck").click()
  await expectRoute(page, "/settings/telemetry-import", {
    spaceId,
    view: "history",
    job: jobId,
  })
  await expect(importButton(page, "flow.editScope")).toBeVisible()

  // Edit scope while setup is still mounted restores Step 2 with form values intact.
  await importButton(page, "flow.editScope").click()
  await expect(field("target.from")).toHaveValue(originalFrom)

  // Leaving setup for Import history unmounts setup, clears secrets, and drops confirmation state.
  await importTab(page, "flow.history").click()
  await expectRoute(page, "/settings/telemetry-import", {
    spaceId,
    view: "history",
  })
  await expect(field("connect.secretKey")).toHaveCount(0)

  // Back #1 returns to fresh Step 1 without secrets.
  await page.goBack()
  await expect(importButton(page, "flow.checkEnv")).toBeVisible()
  await expect(field("connect.secretKey")).toHaveCount(0)

  // Back #2 returns to job detail as ordinary Import details without Edit scope or Step 3 stepper.
  await page.goBack()
  await expectRoute(page, "/settings/telemetry-import", {
    spaceId,
    view: "history",
    job: jobId,
  })
  await expect(
    page.getByRole("heading", { name: t("flow.detail"), exact: true })
  ).toBeVisible()
  await expect(importButton(page, "flow.editScope")).toHaveCount(0)
  await expect(page.locator('[aria-current="step"]')).toHaveCount(0)
  await expect(importButton(page, "flow.new")).toBeVisible()
  await expect(field("connect.secretKey")).toHaveCount(0)
})

test("Edit scope reopens Step 2 directly after Browser Back, Wizard Back to Step 1, and Browser Forward", async ({
  page,
}) => {
  const { controls } = await fixture(page, { saved: false })
  const field = (key: string) => page.getByLabel(t(key), { exact: true })
  await page.goto(wizard)
  await importButton(page, "flow.checkEnv").click()
  await importTab(page, "flow.manual").click()
  await field("connect.host").fill(host)
  await field("connect.publicKey").fill("fixture-public")
  await field("connect.secretKey").fill("fixture-secret")
  await importButton(page, "connect.test").click()
  await importButton(page, "flow.next").click()
  await page
    .getByRole("combobox", { name: t("target.agent"), exact: true })
    .click()
  await page.getByRole("option", { name: "Codex", exact: true }).click()
  await page
    .getByRole("button", {
      name: t("flow.days").replace("{{count}}", "7"),
      exact: true,
    })
    .click()
  const originalFrom = await field("target.from").inputValue()
  const originalTo = await field("target.to").inputValue()
  expect(originalFrom).toBeTruthy()
  expect(originalTo).toBeTruthy()

  controls.blocked = true
  await importButton(page, "target.createCheck").click()
  await expectRoute(page, "/settings/telemetry-import", {
    spaceId,
    view: "history",
    job: jobId,
  })
  await expect(importButton(page, "flow.editScope")).toBeVisible()

  // Browser Back -> Step 2, then Wizard Back -> Step 1.
  await page.goBack()
  await expect(field("target.from")).toBeVisible()
  await expect(field("target.from")).toHaveValue(originalFrom)
  await importButton(page, "flow.back").click()
  await expect(field("connect.host")).toBeVisible()
  await expect(field("target.from")).toBeHidden()
  await expect(page.locator('[aria-current="step"]')).toContainText(
    t("flow.connect")
  )

  // Browser Forward -> Step 3 without changing anything, then Edit scope -> Step 2 directly.
  await page.goForward()
  await expectRoute(page, "/settings/telemetry-import", {
    spaceId,
    view: "history",
    job: jobId,
  })
  await expect(importButton(page, "flow.editScope")).toBeVisible()

  await importButton(page, "flow.editScope").click()
  await expect(field("target.from")).toBeVisible()
  await expect(field("target.from")).toHaveValue(originalFrom)
  await expect(field("target.to")).toHaveValue(originalTo)
  await expect(field("connect.host")).toBeHidden()
  await expect(page.locator('[aria-current="step"]')).toContainText(
    t("flow.scope")
  )

  // If Step 1 rate is invalidated before returning to Step 3, Edit scope stays on Step 1.
  await importButton(page, "flow.back").click()
  await importSummary(page, "connect.advanced").click()
  await field("connect.rate").fill("0")
  await expect(
    page.getByRole("alert").filter({ hasText: t("issues.invalid_rate_limit") })
  ).toBeVisible()
  await expect(importButton(page, "flow.next")).toBeDisabled()

  await page.goBack()
  await expectRoute(page, "/settings/telemetry-import", {
    spaceId,
    view: "history",
    job: jobId,
  })
  await importButton(page, "flow.editScope").click()
  await expect(field("connect.host")).toBeVisible()
  await expect(field("target.from")).toBeHidden()
  await expect(page.locator('[aria-current="step"]')).toContainText(
    t("flow.connect")
  )
  await expect(
    page.getByRole("alert").filter({ hasText: t("issues.invalid_rate_limit") })
  ).toBeVisible()
})

for (const {
  label,
  cutover,
  expectedInitial,
  expectedStep,
  arrowRightCount,
  digits,
  expectedWindowTo,
  viewport,
} of [
  {
    label: "seconds 01:23:15 -> 05 at desktop width",
    cutover: "2026-12-11T01:23:15.000Z",
    expectedInitial: "2026-12-11T01:23:15",
    expectedStep: "1",
    arrowRightCount: 5,
    digits: "05",
    expectedWindowTo: "2026-12-11T01:23:05.000Z",
    viewport: { width: 1366, height: 900 },
  },
  {
    label: "milliseconds 01:23:15.345 -> 056 at mobile width",
    cutover: "2026-12-11T01:23:15.345Z",
    expectedInitial: "2026-12-11T01:23:15.345",
    expectedStep: "0.001",
    arrowRightCount: 6,
    digits: "056",
    expectedWindowTo: "2026-12-11T01:23:15.056Z",
    viewport: { width: 390, height: 844 },
  },
] as const) {
  test(`typing a leading zero after Find cutover preserves active segment (${label})`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport)
    const { imports } = await fixture(page, { saved: false })
    const cutoverId = "1c50e5c0c64f48609bf58d59ebbb4029"
    await page.route(`**${nativeApi}/traces/list`, (route) =>
      ok(route, {
        ...emptyList,
        data: [
          {
            trace_id: cutoverId,
            start_time_unix_nano: String(
              BigInt(Date.parse(cutover)) * 1_000_000n
            ),
          },
        ],
      })
    )
    await page.route(`**${nativeApi}/trace/${cutoverId}/detail?*`, (route) =>
      ok(route, {
        traceId: cutoverId,
        meta: { complete: true },
        spans: [
          {
            span_id: "a000000000000001",
            resource: { "aivision.agent.id": agentUuid },
          },
        ],
      })
    )

    const field = (key: string) => page.getByLabel(t(key), { exact: true })
    await page.goto(wizard)
    await importButton(page, "flow.checkEnv").click()
    await importButton(page, "connect.test").click()
    await importButton(page, "flow.next").click()
    await page
      .getByRole("combobox", { name: t("target.agent"), exact: true })
      .click()
    await page.getByRole("option", { name: "Codex", exact: true }).click()

    const fromInput = field("target.from")
    const toInput = field("target.to")
    await fromInput.fill("2026-12-10T01:23")
    await importButton(page, "flow.cut").click()
    await expect(toInput).toHaveValue(expectedInitial)
    await expect(toInput).toHaveAttribute("step", expectedStep)

    // Focus the datetime input, navigate to the seconds/milliseconds segment, and type one key at a time.
    await toInput.focus()
    for (let i = 0; i < arrowRightCount; i++) {
      await page.keyboard.press("ArrowRight")
    }
    for (const digit of digits) {
      await page.keyboard.press(digit)
    }
    await expect(toInput).toHaveAttribute("step", expectedStep)

    await importButton(page, "target.createCheck").click()
    await expect
      .poll(() =>
        imports.find(
          ({ method, url }) => method === "POST" && url.pathname === importApi
        )
      )
      .toBeDefined()
    const create = imports.find(
      ({ method, url }) => method === "POST" && url.pathname === importApi
    )
    expect(create?.body).toMatchObject({
      window_from: "2026-12-10T01:23:00.000Z",
      window_to: expectedWindowTo,
    })

    // Preset selection after Find cutover resets inputs back to minute-level precision.
    await importButton(page, "flow.editScope").click()
    await page
      .getByRole("button", {
        name: t("flow.days").replace("{{count}}", "1"),
        exact: true,
      })
      .click()
    await expect(fromInput).not.toHaveAttribute("step")
    await expect(toInput).not.toHaveAttribute("step")
  })
}

for (const { locale, dark } of [
  { locale: "en-US", dark: false },
  { locale: "zh-CN", dark: true },
  { locale: "ja-JP", dark: true },
] as const) {
  test(`${locale} displays custom, disabled, and historical Agent labels`, async ({
    page,
  }) => {
    const { controls, job } = await fixture(page, {
      state: "ready",
      locale,
      dark,
    })
    const active = {
      ...controls.eligibleAgents[0],
      custom_name: "Checkout Production",
    }
    controls.eligibleAgents = [
      active,
      {
        ...active,
        uuid: "pending-checkout",
        custom_name: "Checkout Sandbox",
        status: 2,
      },
    ]
    const disabledTargets = [
      { uuid: "disabled-claude", agent_product: "ANT_CLAUDE_CODE" },
      {
        uuid: "disabled-checkout",
        agent_product: "Codex",
        custom_name:
          "Checkout Agent for archived payment authorization and order reconciliation across multiple regional environments",
      },
    ]
    await page.route(`**/api/v2/spaces/${spaceId}/agents`, (route) =>
      ok(route, {
        agents: [active],
        agent_types: [],
        disabled_agents: disabledTargets,
      })
    )
    const targets = [
      {
        uuid: "disabled-claude",
        project: "Legacy checkout",
        product: "ANT_CLAUDE_CODE",
        name: "Claude Code",
        disabled: true,
      },
      {
        uuid: "deleted-claude",
        project: "Older checkout",
        product: "ANT_CLAUDE_CODE",
        name: "Claude Code",
        disabled: false,
      },
      {
        uuid: active.uuid,
        project: "Current checkout",
        product: active.agent_product,
        name: active.custom_name,
        disabled: false,
      },
      {
        uuid: "disabled-checkout",
        project: "Archived payments",
        product: "Codex",
        name: disabledTargets[1].custom_name!,
        disabled: true,
      },
    ]
    const jobs = targets.map((target, index) => ({
      ...job(),
      uuid: `agent-label-${index}`,
      source_project_name: target.project,
      target_agent_uuid: target.uuid,
      target_agent_product: target.product,
    }))
    await page.route(`**${importApi}?*`, (route) =>
      ok(route, { items: jobs, total: jobs.length })
    )
    await page.route(`**${importApi}/agent-label-*`, (route) =>
      ok(
        route,
        jobs.find((entry) =>
          new URL(route.request().url()).pathname.endsWith(`/${entry.uuid}`)
        )
      )
    )

    const theme = dark ? /\bdark\b/ : /\blight\b/
    const screenshotSuffix = `${locale}-${dark ? "dark" : "light"}`
    const badgeName = t("target.disabled", locale)
    const history = importButton(page, "flow.history", locale)
    const inspect = (name: string) =>
      page.getByRole("button", {
        name: t("jobs.inspectProject", locale).replace("{{project}}", name),
        exact: true,
      })
    const targetHeading = (name: string) =>
      page.getByRole("heading", { level: 2 }).filter({ hasText: name })
    const badge = (section: Locator) =>
      section.getByText(badgeName, { exact: true })

    await page.goto(wizard)
    await expect(page.locator("html")).toHaveClass(theme)
    await importButton(page, "flow.checkEnv", locale).click()
    await importButton(page, "connect.test", locale).click()
    await importButton(page, "flow.next", locale).click()
    const selector = page.getByRole("combobox", {
      name: t("target.agent", locale),
      exact: true,
    })
    await selector.click()
    const customOption = page.getByRole("option", {
      name: active.custom_name,
      exact: true,
    })
    await expect(customOption).toBeVisible()
    await expect(
      page.getByRole("option", {
        name: `Checkout Sandbox · ${t("target.pending", locale)}`,
        exact: true,
      })
    ).toBeVisible()
    if (locale !== "ja-JP")
      await capture(page, `agent-labels-step-2-${screenshotSuffix}`)
    await customOption.click()
    await expect(selector).toHaveText(active.custom_name)

    await importTab(page, "flow.history", locale).click()
    for (const target of targets) {
      const row = page.getByRole("row").filter({ has: inspect(target.project) })
      await expect(row.getByText(target.name, { exact: true })).toBeVisible()
      await expect(badge(row)).toHaveCount(target.disabled ? 1 : 0)
    }
    if (locale !== "ja-JP")
      await capture(page, `agent-labels-history-${screenshotSuffix}`)

    for (const target of targets.slice(0, 3)) {
      await inspect(target.project).click()
      const heading = targetHeading(target.project)
      await expect(
        heading.getByText(target.name, { exact: true })
      ).toBeVisible()
      await expect(badge(heading)).toHaveCount(target.disabled ? 1 : 0)
      if (target.uuid === "disabled-claude" && locale !== "ja-JP")
        await capture(page, `agent-labels-detail-${screenshotSuffix}`)
      await history.click()
    }

    await page.setViewportSize({ width: 390, height: 844 })
    const archived = inspect("Archived payments")
    const name = disabledTargets[1].custom_name!
    const historyName = archived.getByText(name, { exact: true })
    await expect(historyName).toHaveCSS("text-overflow", "ellipsis")
    expect(
      await historyName.evaluate((el) => el.scrollWidth > el.clientWidth)
    ).toBe(true)
    await expectUnclippedText(badge(archived))
    await archived.click()
    const heading = targetHeading("Archived payments")
    const detailName = heading.getByText(name, { exact: true })
    await expectUnclippedText(detailName)
    expect(
      await detailName.evaluate((element) => {
        const range = document.createRange()
        range.selectNodeContents(element)
        return range.getClientRects().length
      })
    ).toBeGreaterThan(1)
    await expectUnclippedText(badge(heading))
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth)
    ).toBe(390)
    if (locale !== "ja-JP")
      await capture(page, `agent-labels-detail-narrow-${screenshotSuffix}`)
  })

  test(`${locale} hides native Trace links for a disabled target even with an active Agent of the same product`, async ({
    page,
  }) => {
    const { controls, imports, native, unexpected } = await fixture(page, {
      state: "completed",
      journal: "verified_available",
      locale,
      dark,
    })
    const target = controls.eligibleAgents[0]
    await page.route(`**/api/v2/spaces/${spaceId}/agents`, (route) =>
      ok(route, {
        agents: [{ ...target, uuid: "another-agent" }],
        agent_types: [],
        disabled_agents: [
          { uuid: agentUuid, agent_product: target.agent_product },
        ],
      })
    )
    await openJournal(page)
    const unavailable = importRow(page, failingId).getByText(
      t("traces.scopeUnavailable", locale),
      { exact: true }
    )
    await expectUnclippedText(unavailable)
    await expect(
      page.getByRole("link", { name: t("traces.openNative", locale) })
    ).toHaveCount(0)
    await capture(page, `disabled-target-traces-${locale}`)
    await page.setViewportSize({ width: 390, height: 844 })
    await expectUnclippedText(unavailable)
    expect(imports.some(({ url }) => url.pathname.endsWith("/readiness"))).toBe(
      false
    )
    expect(native).toEqual([])
    expect(unexpected).toEqual([])
  })
}

for (const { title, role, personal } of [
  { title: "Space Admin", role: 1, personal: false },
  { title: "Personal Space owner", role: 1, personal: true },
  { title: "Developer", role: 2, personal: false },
  { title: "Viewer", role: 3, personal: false },
]) {
  test(`${title} sees only authorized import entry points`, async ({
    page,
  }) => {
    const canImport = role === 1
    const { imports } = await fixture(page, { role, personal })
    await entryPoints(page, role, personal)
    const settingsLink = page.getByRole("link", { name: t("settingsOpen") })
    const shortcut = page.getByRole("link", {
      name: t("shortcut"),
      exact: true,
    })
    await page.goto(`/settings?spaceId=${spaceId}`)
    await expect(
      page.getByRole("heading", {
        name: uiText("en-US", "spaceSettings.page.title"),
      })
    ).toBeVisible()
    if (canImport) {
      await expect(settingsLink).toBeVisible()
      if (!personal) {
        await expect(page.locator('[data-slot="skeleton"]')).toHaveCount(0)
        await settingsLink.scrollIntoViewIfNeeded()
        await capture(page, "01-settings-entry-en")
      }
      await settingsLink.click()
      await expect(
        page.getByRole("heading", { name: t("title"), exact: true })
      ).toBeVisible()
    } else {
      await expect(
        page.getByRole("tab", {
          name: uiText("en-US", "spaceSettings.page.basic"),
        })
      ).toBeVisible()
      await expect(settingsLink).toHaveCount(0)
    }

    const onboardingScope = new URLSearchParams({
      spaceId,
      agent: "langfuse",
      agent_uuid: guideAgent,
    })
    await page.goto(`/access/langfuse-onboarding?${onboardingScope}`)
    const verify = page.getByRole("button", {
      name: uiText("en-US", "frameworkOnboarding.verify"),
      exact: true,
    })
    const traceInput = page.getByRole("textbox", {
      name: uiText("en-US", "frameworkOnboarding.traceId"),
    })
    await expect(traceInput).toBeVisible()
    await expect(shortcut).toHaveCount(0)
    await traceInput.fill(guideTraceId)
    await verify.click()
    await expect(
      page.getByText(`Trace ID: ${guideTraceId}`, { exact: true })
    ).toBeVisible()
    if (canImport) {
      await expect(shortcut).toHaveAttribute("href", wizard)
    } else {
      await expect(shortcut).toHaveCount(0)
    }

    await page.goto(`/trace?${onboardingScope}&source_system=langfuse`)
    await expect(
      page.getByText(t("externalNotice"), { exact: true })
    ).toBeVisible()
    if (canImport) await expect(shortcut).toHaveAttribute("href", wizard)
    else await expect(shortcut).toHaveCount(0)

    await page.goto(`/dashboard?${onboardingScope}`)
    await expect(
      page.getByText(uiText("en-US", "dashboard.requiresSignoz"), {
        exact: true,
      })
    ).toBeVisible()
    if (canImport) await expect(shortcut).toHaveAttribute("href", wizard)
    else await expect(shortcut).toHaveCount(0)

    if (!canImport) {
      await page.goto(jobPath)
      await expect(page.getByRole("alert")).toContainText(t("restricted"))
      await expect(importTab(page, "flow.history")).toHaveCount(0)
    }
    expect(imports).toEqual([])
  })
}

test.describe("presets across a fall-back transition", () => {
  test.use({ timezoneId: "America/New_York" })

  test("the 30-day preset submits a window within the duration limit", async ({
    page,
  }) => {
    const { imports } = await fixture(page, { saved: false })
    await page.clock.setFixedTime(new Date("2026-11-05T17:00:00Z"))
    await page.goto(wizard)
    await importButton(page, "flow.checkEnv").click()
    await importButton(page, "connect.test").click()
    await importButton(page, "flow.next").click()
    await page
      .getByRole("combobox", { name: t("target.agent"), exact: true })
      .click()
    await page.getByRole("option", { name: "Codex", exact: true }).click()
    await page
      .getByRole("button", {
        name: t("flow.days").replace("{{count}}", "30"),
        exact: true,
      })
      .click()
    const fromInput = page.getByLabel(t("target.from"), { exact: true })
    const toInput = page.getByLabel(t("target.to"), { exact: true })
    await expect(fromInput).toHaveValue("2026-10-06T01:00")
    await expect(toInput).toHaveValue("2026-11-05T00:00")
    await expect(fromInput).not.toHaveAttribute("step")
    await expect(toInput).not.toHaveAttribute("step")
    await capture(page, "preset-fall-back-en")

    await importButton(page, "target.createCheck").click()
    await expect
      .poll(() =>
        imports
          .filter(({ method }) => method === "POST")
          .slice(-2)
          .map(({ url }) => url.pathname)
      )
      .toEqual([importApi, `${importApi}/${jobId}/check`])
    const create = imports.find(
      ({ method, url }) => method === "POST" && url.pathname === importApi
    )
    expect(create?.body).toMatchObject({
      window_from: "2026-10-06T05:00:00.000Z",
      window_to: "2026-11-05T05:00:00.000Z",
    })
  })
})

test("cutover scans past imported pages and distinguishes incomplete, empty and failed searches", async ({
  page,
}) => {
  const { native } = await fixture(page, { saved: false })
  const liveId = "1c50e5c0c64f48609bf58d59ebbb4029"
  const imported = [1, 2, 3].map((id) => ({
    trace_id: String(id).repeat(32),
    session_id: mappedSession,
    start_time_unix_nano: stageEdge,
  }))
  const live = {
    trace_id: liveId,
    session_id: "live",
    start_time_unix_nano: to,
  }
  const candidates = {
    incomplete: [live],
    empty: [],
    partialDetail: [live],
    failed: [],
    changedTotal: [...imported, live],
    repeatedImport: [...imported, imported[2]],
    limit: Array.from({ length: 16 }, (_, i) => ({
      ...imported[0],
      trace_id: (i + 1).toString(16).padStart(32, "0"),
    })),
    fourth: [...imported, live],
  }
  const pages: number[] = []
  let scenario: keyof typeof candidates = "incomplete"
  await page.route(`**${nativeApi}/traces/list`, (route) => {
    const { page, limit } = route.request().postDataJSON()
    pages.push(page)
    if (scenario === "failed") return error(route, 503, "service_unavailable")
    const rows = candidates[scenario]
    const totalItems =
      scenario === "changedTotal" && page === 1 ? rows.length + 1 : rows.length
    return ok(route, {
      meta: {
        page,
        limit,
        complete: scenario !== "incomplete",
        totalItems,
        totalPages: Math.ceil(totalItems / limit),
      },
      data: rows.slice((page - 1) * limit, page * limit),
    })
  })
  await page.route(`**${nativeApi}/trace/${liveId}/detail?*`, (route) =>
    ok(route, {
      traceId: liveId,
      meta: { complete: scenario !== "partialDetail" },
      spans: [
        {
          span_id: "a000000000000001",
          resource: { "aivision.agent.id": agentUuid },
        },
      ],
    })
  )
  await page.goto(wizard)
  await importButton(page, "flow.checkEnv").click()
  await importButton(page, "connect.test").click()
  await importButton(page, "flow.next").click()
  await page
    .getByRole("combobox", { name: t("target.agent"), exact: true })
    .click()
  await page.getByRole("option", { name: "Codex", exact: true }).click()

  const end = page.getByLabel(t("target.to"), { exact: true })
  const original = "2026-12-10T17:15"
  await end.fill(original)
  const search = async (mode: keyof typeof candidates, expected: string) => {
    scenario = mode
    pages.length = 0
    await importButton(page, "flow.cut").click()
    await expect(
      page.getByText(t(`target.lookup.${expected}`), { exact: true })
    ).toBeVisible()
    if (expected !== "found") await expect(end).toHaveValue(original)
  }
  await search("incomplete", "incomplete")
  expect(pages).toEqual([1])
  await search("empty", "none")
  await search("changedTotal", "incomplete")
  expect(pages).toEqual([1, 2])
  await search("failed", "error")
  await search("partialDetail", "incomplete")
  expect(native.at(-1)?.url.pathname).toBe(
    `${nativeApi}/trace/${liveId}/detail`
  )
  await search("repeatedImport", "incomplete")
  expect(pages).toEqual([1, 2])
  await search("limit", "incomplete")
  expect(pages).toEqual([1, 2, 3, 4, 5])
  expect(
    native.filter(({ url }) => url.pathname.endsWith("/detail"))
  ).toHaveLength(1)
  await search("fourth", "found")
  expect(pages).toEqual([1, 2])
  await expect(end).toHaveValue("2026-12-11T00:00")
  const [first, second, detail] = native.slice(-3)
  expect(second.body).toEqual({ ...(first.body as object), page: 2 })
  expect(detail.url.pathname).toBe(`${nativeApi}/trace/${liveId}/detail`)
})

test("connects a saved or manual source, checks a closed window, and controls the job lifecycle", async ({
  page,
}) => {
  const { controls, imports, native, unexpected } = await fixture(page, {
    saved: false,
  })
  const otherId = "e654d9404fe747d284b238b6bc6b81805"
  const cutoverId = "1c50e5c0c64f48609bf58d59ebbb4029"
  await page.route(`**${nativeApi}/traces/list`, (route) =>
    ok(route, {
      ...emptyList,
      data: [
        {
          trace_id: otherId,
          start_time_unix_nano: stageEdge,
          session_id: mappedSession,
        },
        { trace_id: cutoverId, start_time_unix_nano: to },
        { trace_id: newerId, start_time_unix_nano: timeBounds(newer).from },
      ],
    })
  )
  await page.route(`**${nativeApi}/trace/${cutoverId}/detail?*`, (route) =>
    ok(route, {
      traceId: cutoverId,
      meta: { complete: true },
      spans: [
        {
          span_id: "a000000000000001",
          resource: { "aivision.agent.id": agentUuid },
        },
      ],
    })
  )
  await page.goto(wizard)
  await importButton(page, "flow.checkEnv").click()
  const connect = importButton(page, "connect.test")
  await connect.click()
  const connectionRequests = () =>
    imports.filter(({ url }) => url.pathname.endsWith("/test-connection"))
  expect(connectionRequests()[0].body).toEqual({
    source_type: "langfuse",
    use_space_datasource: true,
    source_datasource_id: 42,
  })
  await expect(
    page.getByRole("combobox", { name: t("connect.project"), exact: true })
  ).toHaveText(project)
  await expect(
    page.getByLabel(t("connect.secretKey"), { exact: true })
  ).toHaveCount(0)

  await importTab(page, "flow.manual").click()
  await page.getByLabel(t("connect.host"), { exact: true }).fill(host)
  await page
    .getByLabel(t("connect.publicKey"), { exact: true })
    .fill("fixture-public")
  const secret = page.getByLabel(t("connect.secretKey"), { exact: true })
  await expect(secret).toHaveAttribute("type", "password")
  await secret.fill("fixture-secret")
  for (const [status, key] of [
    [400, "source_unreachable"],
    [400, "source_address_blocked"],
    [400, "source_credentials_invalid"],
    [400, "source_api_generation_unsupported"],
  ] as const) {
    controls.connectionError = { status, key }
    await connect.click()
    await expect(
      page.getByRole("alert").filter({ hasText: t(`issues.${key}`) })
    ).toBeVisible()
  }
  controls.connectionError = undefined
  await connect.click()
  await expect(importSummary(page, "connect.connected")).toBeVisible()
  expect(connectionRequests().at(-1)?.body).toEqual({
    source_type: "langfuse",
    host,
    public_key: "fixture-public",
    secret_key: "fixture-secret",
  })

  await importButton(page, "flow.ready").click()
  await capture(page, "02a-readiness-and-connection-en")
  await importButton(page, "flow.next").click()
  await page
    .getByRole("combobox", { name: t("target.agent"), exact: true })
    .click()
  await page.getByRole("option", { name: "Codex", exact: true }).click()
  expect(native).toEqual([])
  await importButton(page, "flow.cut").click()
  await expect(
    page.getByText(t("target.lookup.found"), { exact: true })
  ).toBeVisible()
  await expect(page.getByLabel(t("target.to"), { exact: true })).toHaveValue(
    "2026-12-11T00:00"
  )
  expect(native.map(({ url }) => url.pathname)).toEqual([
    `${nativeApi}/traces/list`,
    `${nativeApi}/trace/${cutoverId}/detail`,
  ])
  expect(native[0].body).toMatchObject({
    agent_uuid: agentUuid,
    orderBy: "start_time_unix_nano.asc",
    limit: 3,
  })

  await page
    .getByLabel(t("target.from"), { exact: true })
    .fill("2026-12-11T00:00")
  await importButton(page, "target.createCheck").click()
  await expect(
    page.getByText(t("issues.invalid_window"), { exact: true })
  ).toBeVisible()
  expect(
    imports.some(
      ({ method, url }) => method === "POST" && url.pathname === importApi
    )
  ).toBe(false)
  await page
    .getByLabel(t("target.from"), { exact: true })
    .fill("2026-12-10T00:00")
  controls.blocked = true
  await importButton(page, "target.createCheck").click()
  await expect(
    page.getByText(t("issues.history_origin_after_window_start"), {
      exact: true,
    })
  ).toBeVisible()
  const create = imports.find(
    ({ method, url }) => method === "POST" && url.pathname === importApi
  )
  expect(create?.body).toMatchObject({
    target_agent_uuid: agentUuid,
    source_project_id: namespace.source_project_id,
    window_from: from,
    window_to: to,
  })
  const history = page.getByText(t("historyIrreversible"), { exact: true })
  await expect(history.first()).toBeVisible()
  await expect(
    page.getByText(t("historyOperator"), { exact: true }).first()
  ).toContainText("AIVISION_NATIVE_TRACE_HISTORY_START")
  await expect(
    page.getByText(t("issues.overlapping_source_window"), { exact: true })
  ).toBeVisible()
  await expect(importButton(page, "actions.start")).toHaveCount(0)
  await capture(page, "02-wizard-preflight-en")

  controls.blocked = false
  const check = importButton(page, "actions.check")
  await check.click()
  await expectMetric(page, t("preflight.estimatedTraces"), "42")
  await importButton(page, "actions.start").click()
  await importButton(page, "actions.pause").click()
  await expect(
    page.getByText(t("status.paused"), { exact: true }).first()
  ).toBeVisible()
  await importButton(page, "actions.resume").click()

  const cancel = importButton(page, "actions.cancel").and(
    page.locator('[data-slot="alert-dialog-trigger"]')
  )
  await cancel.click()
  const dialog = page.getByRole("alertdialog")
  await expect(dialog).toContainText(t("confirm.cancel.body"))
  expect(imports.some(({ url }) => url.pathname.endsWith("/cancel"))).toBe(
    false
  )
  await dialog.getByRole("button", { name: t("confirm.keep") }).click()
  await expect(dialog).toBeHidden()
  expect(imports.some(({ url }) => url.pathname.endsWith("/cancel"))).toBe(
    false
  )
  await cancel.click()
  await dialog.getByRole("button", { name: t("actions.cancel") }).click()
  await expect(
    page.getByText(t("status.cancelled"), { exact: true }).first()
  ).toBeVisible()
  await expect(importButton(page, "actions.retry-failed")).toHaveCount(0)

  // A cancelled job erases its credentials. Exercise retry on a saved partial
  // failure instead, then let the fixture worker settle the retry before close.
  controls.state = "completed_with_errors"
  controls.journal = "verified_available"
  await page.goto(jobPath)
  await importButton(page, "actions.retry-failed").click()
  await expect(
    page.getByText(t("status.queued"), { exact: true }).first()
  ).toBeVisible()
  controls.state = "completed_with_errors"
  await importButton(page, "jobs.refresh").click()
  const close = importButton(page, "actions.close")
  await close.click()
  await expect(dialog).toContainText(t("confirm.close.body"))
  expect(imports.some(({ url }) => url.pathname.endsWith("/close"))).toBe(false)
  await dialog.getByRole("button", { name: t("actions.close") }).click()
  await expect(
    page.getByText(t("status.closed"), { exact: true }).first()
  ).toBeVisible()
  expect(
    imports
      .filter(
        ({ method, url }) =>
          method === "POST" && url.pathname.startsWith(`${importApi}/${jobId}/`)
      )
      .map(({ url }) => url.pathname.split("/").at(-1))
  ).toEqual([
    "check",
    "check",
    "start",
    "pause",
    "resume",
    "cancel",
    "retry-failed",
    "close",
  ])
  expect(unexpected).toEqual([])
})

test("editing a blocked review preserves manual connection and scope through a successful replacement draft", async ({
  page,
}) => {
  const { controls, imports, native, unexpected } = await fixture(page, {
    saved: false,
  })
  const projectName = () => page.locator(`[title="${project}"]`)
  const field = (key: string) => page.getByLabel(t(key), { exact: true })
  await page.goto(wizard)
  expect(imports).toEqual([])
  expect(native).toEqual([])
  await importButton(page, "flow.checkEnv").click()
  await importTab(page, "flow.manual").click()
  await field("connect.host").fill(host)
  await field("connect.publicKey").fill("fixture-public")
  await field("connect.secretKey").fill("fixture-secret")
  await importSummary(page, "connect.advanced").click()
  await field("connect.rate").fill("4.5")
  await importButton(page, "connect.test").click()
  await importButton(page, "flow.next").click()
  const agent = page.getByRole("combobox", {
    name: t("target.agent"),
    exact: true,
  })
  await agent.click()
  await page.getByRole("option", { name: "Codex", exact: true }).click()
  const preset = page.getByRole("button", {
    name: t("flow.days").replace("{{count}}", "7"),
    exact: true,
  })
  await preset.click()
  const originalFrom = await field("target.from").inputValue()
  const originalTo = await field("target.to").inputValue()
  const shortened = new Date(Date.parse(`${originalFrom}Z`) + 86_400_000)
    .toISOString()
    .slice(0, 16)
  controls.blocked = true
  await importButton(page, "target.createCheck").click()
  await expect(
    page.getByText(t("issues.history_origin_after_window_start"), {
      exact: true,
    })
  ).toBeVisible()
  await expect(
    page.getByText(t("issues.memory_pressure"), { exact: true })
  ).toBeVisible()
  await expect(importButton(page, "actions.start")).toHaveCount(0)
  await capture(page, "blocked-review-edit-scope")

  await importButton(page, "flow.editScope").click()
  await expect(projectName()).toBeVisible()
  await expect(agent).toHaveText("Codex")
  await expect(field("target.from")).toHaveValue(originalFrom)
  await expect(field("target.to")).toHaveValue(originalTo)
  await expect(preset).toHaveAttribute("aria-pressed", "true")
  await capture(page, "restored-import-scope")

  await importButton(page, "flow.back").click()
  await expect(importTab(page, "flow.manual")).toHaveAttribute(
    "aria-selected",
    "true"
  )
  await expect(field("connect.host")).toHaveValue(host)
  await expect(field("connect.publicKey")).toHaveValue("fixture-public")
  await expect(field("connect.secretKey")).toHaveValue("fixture-secret")
  await expect(field("connect.rate")).toHaveValue("4.5")
  await expect(importSummary(page, "connect.connected")).toBeVisible()
  await field("connect.rate").fill("1.5")
  await importButton(page, "flow.next").click()
  await expect(field("target.from")).toHaveValue(originalFrom)
  await field("target.from").fill(shortened)

  controls.jobId = "revised-draft"
  controls.blocked = false
  await importButton(page, "target.createCheck").click()
  await importButton(page, "actions.start").click()
  await expect(
    page.getByText(t("status.queued"), { exact: true }).first()
  ).toBeVisible()
  await expect(field("connect.secretKey")).toHaveCount(0)
  const creates = imports.filter(
    ({ method, url }) => method === "POST" && url.pathname === importApi
  )
  expect(creates).toHaveLength(2)
  expect(creates[0].body).toMatchObject({ rate_limit_rps: 4.5 })
  expect(creates[1].body).toEqual({
    ...(creates[0].body as Record<string, unknown>),
    window_from: new Date(`${shortened}Z`).toISOString(),
    rate_limit_rps: 1.5,
    replace_job_uuid: jobId,
  })
  for (const suffix of ["readiness", "test-connection"])
    expect(
      imports.filter(({ url }) => url.pathname.endsWith(`/${suffix}`))
    ).toHaveLength(1)
  expect(
    imports.some(
      ({ method, url }) => method === "POST" && url.pathname.endsWith("/cancel")
    )
  ).toBe(false)
  expect(
    imports.some(
      ({ url }) => url.pathname === `${importApi}/revised-draft/start`
    )
  ).toBe(true)
  expect(unexpected).toEqual([])
  await importButton(page, "flow.new").click()
  await expect(importButton(page, "flow.checkEnv")).toBeVisible()
})

test("edit scope retires unstarted drafts atomically via replace_job_uuid, preserves started jobs, and handles delayed check", async ({
  page,
}) => {
  const { controls, imports, unexpected } = await fixture(page, {
    saved: false,
  })
  const createRequests = () =>
    imports.filter(
      ({ method, url }) => method === "POST" && url.pathname === importApi
    )
  await page.goto(wizard)
  await importButton(page, "flow.checkEnv").click()
  await importButton(page, "connect.test").click()
  await importButton(page, "flow.next").click()
  await page
    .getByRole("combobox", { name: t("target.agent"), exact: true })
    .click()
  await page.getByRole("option", { name: "Codex", exact: true }).click()
  await page
    .getByRole("button", {
      name: t("flow.days").replace("{{count}}", "7"),
      exact: true,
    })
    .click()

  controls.blocked = true
  await importButton(page, "target.createCheck").click()
  await expect(importButton(page, "flow.editScope")).toBeVisible()

  // Edit scope -> replacement sends replace_job_uuid and retires jobId without POST /cancel.
  await importButton(page, "flow.editScope").click()
  controls.jobId = "revised-draft"
  controls.blocked = false
  await importButton(page, "target.createCheck").click()
  await expect(importButton(page, "actions.start")).toBeEnabled()
  expect(createRequests().at(-1)?.body).toMatchObject({
    replace_job_uuid: jobId,
  })
  expect(controls.createdJobs.get(jobId)?.state).toBe("cancelled")
  expect(
    imports.some(
      ({ method, url }) => method === "POST" && url.pathname.endsWith("/cancel")
    )
  ).toBe(false)

  // Cross-tab started job (queued): submitting replacement with replace_job_uuid
  // leaves the started job untouched, sends no POST /cancel, and preflight blocks
  // with space_import_already_active while keeping the replacement in draft.
  const startedJob = controls.createdJobs.get("revised-draft")
  expect(startedJob).toBeTruthy()
  if (startedJob) {
    controls.createdJobs.set("revised-draft", {
      ...startedJob,
      state: "queued",
    })
  }
  await importButton(page, "flow.editScope").click()
  controls.jobId = "third-draft"
  await importButton(page, "target.createCheck").click()
  expect(createRequests().at(-1)?.body).toMatchObject({
    replace_job_uuid: "revised-draft",
  })
  expect(controls.createdJobs.get("revised-draft")?.state).toBe("queued")
  await expect(
    page.getByText(t("issues.space_import_already_active"), { exact: true })
  ).toBeVisible()
  await expect(
    page.getByText(t("status.draft"), { exact: true }).first()
  ).toBeVisible()
  await expect(importButton(page, "actions.start")).toHaveCount(0)
  expect(
    imports.some(
      ({ method, url }) => method === "POST" && url.pathname.endsWith("/cancel")
    )
  ).toBe(false)

  // Finish the cross-tab active job so subsequent preflight checks can pass.
  if (startedJob) {
    controls.createdJobs.set("revised-draft", {
      ...startedJob,
      state: "completed",
      finished_at: "2026-12-13T12:00:00.000Z",
    })
  }

  // Delayed /check (P2): navigate to Import history after 201 create but before /check resolves.
  await importButton(page, "flow.editScope").click()
  let releaseCheck: (() => void) | undefined
  controls.checkGate = new Promise<void>((resolve) => {
    releaseCheck = resolve
  })
  controls.jobId = "delayed-check-draft"
  await importButton(page, "target.createCheck").click()
  await expect
    .poll(() =>
      imports.some(
        ({ method, url }) =>
          method === "POST" &&
          url.pathname === `${importApi}/delayed-check-draft/check`
      )
    )
    .toBe(true)

  await importTab(page, "flow.history").click()
  const rows = page.locator("tbody tr")
  await expect(rows).toHaveCount(4)
  await expect(rows.nth(0)).toContainText(t("status.draft"))
  await expect(rows.nth(1)).toContainText(t("status.cancelled"))
  await expect(rows.nth(2)).toContainText(t("status.completed"))
  await expect(rows.nth(3)).toContainText(t("status.cancelled"))

  releaseCheck?.()
  controls.checkGate = null
  await expect(rows).toHaveCount(4)
  await expect(rows.nth(0)).toContainText(t("status.ready"))

  // Immediately open the replacement from Import history (without manual refresh)
  // and verify it shows Ready with Start import enabled rather than stale Draft.
  await rows.nth(0).click()
  await expect(page).toHaveURL(/job=delayed-check-draft/)
  await expect(
    page.getByText(t("status.ready"), { exact: true }).first()
  ).toBeVisible()
  await expect(importButton(page, "actions.start")).toBeVisible()
  await expect(importButton(page, "actions.start")).toBeEnabled()

  // Leaving setup and starting a separate new import must not send replace_job_uuid.
  await importButton(page, "flow.new").click()
  await importButton(page, "flow.checkEnv").click()
  await importButton(page, "connect.test").click()
  await importButton(page, "flow.next").click()
  await page
    .getByRole("combobox", { name: t("target.agent"), exact: true })
    .click()
  await page.getByRole("option", { name: "Codex", exact: true }).click()
  await page
    .getByRole("button", {
      name: t("flow.days").replace("{{count}}", "7"),
      exact: true,
    })
    .click()
  controls.jobId = "fresh-draft"
  await importButton(page, "target.createCheck").click()
  await expect(importButton(page, "actions.start")).toBeEnabled()
  expect(
    (createRequests().at(-1)?.body as Record<string, unknown> | undefined)
      ?.replace_job_uuid
  ).toBeUndefined()
  expect(
    imports.some(
      ({ method, url }) => method === "POST" && url.pathname.endsWith("/cancel")
    )
  ).toBe(false)
  expect(unexpected).toEqual([])
})

for (const [action, expectedState] of [
  ["start", "queued"],
  ["cancel", "cancelled"],
] as const) {
  test(`late /check response does not roll back ${expectedState} status in Import details`, async ({
    page,
  }) => {
    const { controls, imports, unexpected } = await fixture(page, {
      saved: false,
    })
    await page.goto(wizard)
    await importButton(page, "flow.checkEnv").click()
    await importButton(page, "connect.test").click()
    await importButton(page, "flow.next").click()
    await page
      .getByRole("combobox", { name: t("target.agent"), exact: true })
      .click()
    await page.getByRole("option", { name: "Codex", exact: true }).click()
    await page
      .getByRole("button", {
        name: t("flow.days").replace("{{count}}", "7"),
        exact: true,
      })
      .click()

    controls.blocked = true
    await importButton(page, "target.createCheck").click()
    await expect(importButton(page, "flow.editScope")).toBeVisible()

    await importButton(page, "flow.editScope").click()
    controls.blocked = false
    let releaseCheckResponse: (() => void) | undefined
    controls.checkResponseGate = new Promise<void>((resolve) => {
      releaseCheckResponse = resolve
    })
    const draftId = `late-check-${expectedState}`
    controls.jobId = draftId
    await importButton(page, "target.createCheck").click()
    await expect
      .poll(() => controls.createdJobs.get(draftId)?.state)
      .toBe("ready")

    await importTab(page, "flow.history").click()
    const rows = page.locator("tbody tr")
    await expect(rows).toHaveCount(2)
    await rows.nth(0).click()
    await expect(page).toHaveURL(new RegExp(`job=${draftId}`))
    await expect(importButton(page, "actions.start")).toBeEnabled()

    if (action === "start") {
      await importButton(page, "actions.start").click()
    } else {
      const cancel = importButton(page, "actions.cancel").and(
        page.locator('[data-slot="alert-dialog-trigger"]')
      )
      await cancel.click()
      const dialog = page.getByRole("alertdialog")
      await dialog.getByRole("button", { name: t("actions.cancel") }).click()
    }
    await expect(
      page.getByText(t(`status.${expectedState}`), { exact: true }).first()
    ).toBeVisible()
    await expect(importButton(page, "actions.start")).toHaveCount(0)

    const detailGets = () =>
      imports.filter(
        ({ method, url }) =>
          method === "GET" && url.pathname === `${importApi}/${draftId}`
      ).length
    const detailGetsBefore = detailGets()

    controls.checkResponseGate = null
    releaseCheckResponse?.()
    await expect.poll(detailGets).toBeGreaterThan(detailGetsBefore)
    await expect(
      page.getByText(t(`status.${expectedState}`), { exact: true }).first()
    ).toBeVisible()
    await expect(
      page.getByText(t("status.ready"), { exact: true })
    ).toHaveCount(0)
    await expect(importButton(page, "actions.start")).toHaveCount(0)
    expect(unexpected).toEqual([])
  })
}

test("late in-flight Draft detail GET released after /check does not overwrite Ready", async ({
  page,
}) => {
  const { controls, imports, unexpected } = await fixture(page, {
    saved: false,
  })
  await page.goto(wizard)
  await importButton(page, "flow.checkEnv").click()
  await importButton(page, "connect.test").click()
  await importButton(page, "flow.next").click()
  await page
    .getByRole("combobox", { name: t("target.agent"), exact: true })
    .click()
  await page.getByRole("option", { name: "Codex", exact: true }).click()
  await page
    .getByRole("button", {
      name: t("flow.days").replace("{{count}}", "7"),
      exact: true,
    })
    .click()

  controls.blocked = true
  await importButton(page, "target.createCheck").click()
  await expect(importButton(page, "flow.editScope")).toBeVisible()

  await importButton(page, "flow.editScope").click()
  controls.blocked = false
  let releaseCheck: (() => void) | undefined
  controls.checkGate = new Promise<void>((resolve) => {
    releaseCheck = resolve
  })
  const draftId = "stale-detail-draft"
  controls.jobId = draftId
  await importButton(page, "target.createCheck").click()
  await expect
    .poll(() =>
      imports.some(
        ({ method, url }) =>
          method === "POST" && url.pathname === `${importApi}/${draftId}/check`
      )
    )
    .toBe(true)

  await importTab(page, "flow.history").click()
  const rows = page.locator("tbody tr")
  await expect(rows).toHaveCount(2)
  await expect(rows.nth(0)).toContainText(t("status.draft"))

  let releaseDetail: (() => void) | undefined
  controls.detailResponseGate = new Promise<void>((resolve) => {
    releaseDetail = resolve
  })
  await rows.nth(0).click()
  await expect(page).toHaveURL(new RegExp(`job=${draftId}`))
  await expect.poll(() => controls.detailResponseGate === null).toBe(true)

  const detailGets = () =>
    imports.filter(
      ({ method, url }) =>
        method === "GET" && url.pathname === `${importApi}/${draftId}`
    ).length
  expect(detailGets()).toBe(1)

  // Deliver /check (Ready) first while the Draft GET is still held in flight.
  controls.checkGate = null
  releaseCheck?.()
  await expect.poll(detailGets).toBe(2)
  await expect(
    page.getByText(t("status.ready"), { exact: true }).first()
  ).toBeVisible()
  await expect(importButton(page, "actions.start")).toBeVisible()
  await expect(importButton(page, "actions.start")).toBeEnabled()

  // Release the held Draft GET response and verify Ready is preserved.
  releaseDetail?.()
  await page.evaluate(
    () =>
      new Promise<void>((resolve) => {
        setTimeout(resolve, 50)
      })
  )
  await expect(
    page.getByText(t("status.ready"), { exact: true }).first()
  ).toBeVisible()
  await expect(page.getByText(t("status.draft"), { exact: true })).toHaveCount(
    0
  )
  await expect(importButton(page, "actions.start")).toBeVisible()
  await expect(importButton(page, "actions.start")).toBeEnabled()
  expect(unexpected).toEqual([])
})

for (const [action, expectedState] of [
  ["start", "queued"],
  ["cancel", "cancelled"],
] as const) {
  test(`detail GET triggered by late /check during ${action} does not overwrite ${expectedState}`, async ({
    page,
  }) => {
    const { controls, unexpected } = await fixture(page, {
      saved: false,
    })
    await page.goto(wizard)
    await importButton(page, "flow.checkEnv").click()
    await importButton(page, "connect.test").click()
    await importButton(page, "flow.next").click()
    await page
      .getByRole("combobox", { name: t("target.agent"), exact: true })
      .click()
    await page.getByRole("option", { name: "Codex", exact: true }).click()
    await page
      .getByRole("button", {
        name: t("flow.days").replace("{{count}}", "7"),
        exact: true,
      })
      .click()

    controls.blocked = true
    await importButton(page, "target.createCheck").click()
    await expect(importButton(page, "flow.editScope")).toBeVisible()

    await importButton(page, "flow.editScope").click()
    controls.blocked = false
    let releaseCheckResponse: (() => void) | undefined
    controls.checkResponseGate = new Promise<void>((resolve) => {
      releaseCheckResponse = resolve
    })
    const draftId = `inflight-check-during-${action}`
    controls.jobId = draftId
    await importButton(page, "target.createCheck").click()
    await expect
      .poll(() => controls.createdJobs.get(draftId)?.state)
      .toBe("ready")

    await importTab(page, "flow.history").click()
    const rows = page.locator("tbody tr")
    await expect(rows).toHaveCount(2)
    await rows.nth(0).click()
    await expect(page).toHaveURL(new RegExp(`job=${draftId}`))
    await expect(importButton(page, "actions.start")).toBeEnabled()

    let releaseAction: (() => void) | undefined
    controls.actionGate = new Promise<void>((resolve) => {
      releaseAction = resolve
    })
    if (action === "start") {
      await importButton(page, "actions.start").click()
    } else {
      const cancel = importButton(page, "actions.cancel").and(
        page.locator('[data-slot="alert-dialog-trigger"]')
      )
      await cancel.click()
      const dialog = page.getByRole("alertdialog")
      await dialog.getByRole("button", { name: t("actions.cancel") }).click()
    }
    await expect.poll(() => controls.actionGate === null).toBe(true)

    let releaseDetail: (() => void) | undefined
    controls.detailResponseGate = new Promise<void>((resolve) => {
      releaseDetail = resolve
    })
    controls.checkResponseGate = null
    releaseCheckResponse?.()
    await expect.poll(() => controls.detailResponseGate === null).toBe(true)

    releaseAction?.()
    await expect(
      page.getByText(t(`status.${expectedState}`), { exact: true }).first()
    ).toBeVisible()
    await expect(importButton(page, "actions.start")).toHaveCount(0)

    releaseDetail?.()
    await page.evaluate(
      () =>
        new Promise<void>((resolve) => {
          setTimeout(resolve, 50)
        })
    )
    await expect(
      page.getByText(t(`status.${expectedState}`), { exact: true }).first()
    ).toBeVisible()
    await expect(
      page.getByText(t("status.ready"), { exact: true })
    ).toHaveCount(0)
    await expect(importButton(page, "actions.start")).toHaveCount(0)
    expect(unexpected).toEqual([])
  })
}

test("first-load Import history list GET held across /check updates to Ready automatically", async ({
  page,
}) => {
  const { controls, imports, unexpected } = await fixture(page, {
    saved: false,
  })
  await page.goto(wizard)
  await importButton(page, "flow.checkEnv").click()
  await importButton(page, "connect.test").click()
  await importButton(page, "flow.next").click()
  await page
    .getByRole("combobox", { name: t("target.agent"), exact: true })
    .click()
  await page.getByRole("option", { name: "Codex", exact: true }).click()
  await page
    .getByRole("button", {
      name: t("flow.days").replace("{{count}}", "7"),
      exact: true,
    })
    .click()

  controls.blocked = true
  await importButton(page, "target.createCheck").click()
  await expect(importButton(page, "flow.editScope")).toBeVisible()

  await importButton(page, "flow.editScope").click()
  controls.blocked = false
  let releaseCheck: (() => void) | undefined
  controls.checkGate = new Promise<void>((resolve) => {
    releaseCheck = resolve
  })
  const draftId = "first-load-history-draft"
  controls.jobId = draftId
  await importButton(page, "target.createCheck").click()
  await expect
    .poll(() =>
      imports.some(
        ({ method, url }) =>
          method === "POST" && url.pathname === `${importApi}/${draftId}/check`
      )
    )
    .toBe(true)

  let releaseList: (() => void) | undefined
  controls.listResponseGate = new Promise<void>((resolve) => {
    releaseList = resolve
  })
  await importTab(page, "flow.history").click()
  await expect.poll(() => controls.listResponseGate === null).toBe(true)
  const listGets = () =>
    imports.filter(
      ({ method, url }) => method === "GET" && url.pathname === importApi
    ).length
  expect(listGets()).toBe(1)

  controls.checkGate = null
  releaseCheck?.()
  await expect.poll(listGets).toBe(2)
  const rows = page.locator("tbody tr")
  await expect(rows).toHaveCount(2)
  await expect(rows.nth(0)).toContainText(t("status.ready"))

  releaseList?.()
  await page.evaluate(
    () =>
      new Promise<void>((resolve) => {
        setTimeout(resolve, 50)
      })
  )
  await expect(rows.nth(0)).toContainText(t("status.ready"))
  await expect(rows.nth(0)).not.toContainText(t("status.draft"))
  expect(unexpected).toEqual([])
})

function importRow(page: Page, id: string) {
  return page
    .getByRole("listitem")
    .filter({ has: page.getByText(id, { exact: true }) })
}

async function openJournal(page: Page) {
  await page.goto(jobPath)
  await expect(importRow(page, failingId)).toBeVisible()
}

test("a verified trace becomes readable during a running multi-batch import", async ({
  page,
}) => {
  const { imports, controls, requestURLs } = await fixture(page, {
    state: "running",
  })
  await page.goto(jobPath)
  await expect(
    page.getByText(t("traces.status.pending_verification"), { exact: true })
  ).toBeVisible()
  await expect(page.getByLabel(t("traces.originalSession"))).toHaveCount(0)
  controls.journal = "verified_available"
  await expect(importRow(page, failingId)).toBeVisible()
  const next = importButton(page, "traces.next")
  const previous = importButton(page, "traces.previous")
  await expect(importRow(page, failingId)).toContainText(
    "Incomplete source · Missing parent span"
  )
  await expect(previous).toBeDisabled()
  await next.click()
  await expect(importRow(page, stageId)).toBeVisible()
  await expect(next).toBeDisabled()
  await expect(previous).toBeEnabled()
  expect(
    imports
      .find(({ url }) => url.searchParams.has("cursor"))
      ?.url.searchParams.get("cursor")
  ).toBe("stage-2-cursor")
  await previous.click()
  await expect(importRow(page, failingId)).toBeVisible()

  await page
    .getByLabel(t("traces.originalSession"), { exact: true })
    .fill(rawSession)
  await importButton(page, "traces.filter").click()
  await expect(importRow(page, failingId)).toBeVisible()
  await expect(importRow(page, instantId)).toHaveCount(0)
  await expect(importRow(page, failingId)).toContainText(
    "Incomplete source · Missing parent span"
  )
  const lookups = imports.filter(({ url }) =>
    url.searchParams.has("mapped_session_id")
  )
  expect(lookups).toHaveLength(1)
  expect([...lookups[0].url.searchParams]).toEqual([
    ["mapped_session_id", mappedSession],
  ])
  expect(new URL(page.url()).search).not.toContain("session")
  for (const url of requestURLs)
    expect(decodeURIComponent(url.href.replaceAll("+", " "))).not.toContain(
      rawSession.trim()
    )
  expect(decodeURIComponent(page.url())).not.toContain(rawSession.trim())
  await expect(
    page.getByText(t("status.running"), { exact: true }).first()
  ).toBeVisible()
  await expect(importSummary(page, "results.stageProgress")).toContainText(
    "1 / 2"
  )
  await capture(page, "03-running-verified-traces-en")
  await importSummary(page, "jobs.information").click()
  await expect(page.getByText(/^Fetching · 23 found/)).toBeVisible()
})

for (const [title, row] of [
  ["Trace that crosses the import window", failing],
  ["zero-duration Trace with a 1 ms exclusive range", instant],
  ["Trace whose end extends beyond a stage boundary", crossesStage],
] as const) {
  test(`opens a ${title} with the journal's exact bounds`, async ({ page }) => {
    const { native } = await fixture(page, {
      state: "running",
      journal: "verified_available",
    })
    await mockNative(page)
    await openJournal(page)
    if (row === crossesStage) await importButton(page, "traces.next").click()
    const bounds = timeBounds(row)
    const nativeLink = importRow(page, row.mapped_trace_id).getByRole("link", {
      name: t("traces.openNative"),
    })
    const [opened] = await Promise.all([
      page.waitForEvent("popup"),
      nativeLink.click(),
    ])
    await expectRoute(opened, "/trace", {
      ...traceScope,
      traceId: row.mapped_trace_id,
      trace_from: bounds.from,
      trace_to: bounds.to,
    })
    await expect(opened.getByTestId("native-trace-detail")).toHaveAttribute(
      "data-guide-state",
      "ready"
    )
    const detail = native.find(({ url }) =>
      url.pathname.endsWith(`/trace/${row.mapped_trace_id}/detail`)
    )
    expect(detail?.url.searchParams.get("agent_uuid")).toBe(agentUuid)
    expect(detail?.url.searchParams.get("from")).toBe(bounds.from)
    expect(detail?.url.searchParams.get("to")).toBe(bounds.to)
  })
}

async function downloaded(download: Download) {
  const path = await download.path()
  expect(path).not.toBeNull()
  return readFile(path!, "utf-8")
}

async function expectMetric(page: Page, label: string, value: string) {
  await expect(
    page
      .getByText(label, { exact: true })
      .locator("..")
      .getByText(value, { exact: true })
  ).toBeVisible()
}

test("partial results separate source completeness, verification and their compact and audit exports", async ({
  page,
}) => {
  const locale = "zh-CN"
  const { imports, report } = await fixture(page, {
    state: "completed_with_errors",
    journal: "verified_available",
    locale,
    dark: true,
  })
  await page.goto(jobPath)
  await expect(page.locator("html")).toHaveClass(/\bdark\b/)
  await importTab(page, "report.tab", locale).click()
  await expect(
    page.getByText(t("report.partial", locale), { exact: true })
  ).toBeVisible()
  await importSummary(page, "report.breakdowns", locale).click()
  for (const { kind, visible, folded, count } of [
    {
      kind: "delivery",
      visible: "source_failed",
      folded: "rejected",
      count: 10,
    },
    {
      kind: "completeness",
      visible: "missing_parent",
      folded: "possibly_truncated",
      count: 4,
    },
  ]) {
    const region = page.getByRole("region", {
      name: t(`results.${kind}Title`, locale),
      exact: true,
    })
    const metric = (key: string) =>
      region.getByText(t(`results.${kind}.${key}`, locale), { exact: true })
    await expect(metric(visible)).toBeVisible()
    await expect(metric(folded)).toBeHidden()
    const summary = region.locator("summary")
    await expect(summary).toHaveText(
      t("results.zeroCount_other", locale).replace("{{count}}", String(count))
    )
    await summary.focus()
    await summary.press("Enter")
    await expect(metric(folded)).toBeVisible()
    await summary.press("Space")
    await expect(metric(folded)).toBeHidden()
  }
  await importSummary(page, "report.verifiedTotals", locale).click()
  await importSummary(page, "report.leftBehind", locale).click()
  await expectMetric(page, t("report.usage.input", locale), "0")
  await expectMetric(
    page,
    t("report.usage.output", locale),
    t("results.unknown", locale)
  )
  await expectMetric(page, t("report.scores", locale), "4")
  await expectMetric(page, t("report.anomaly.end_time_missing", locale), "1")
  await page
    .getByText(
      t("report.exceptionGroup", locale)
        .replace("{{category}}", t("results.delivery.source_failed", locale))
        .replace("{{value}}", "1"),
      { exact: true }
    )
    .click()
  await expect(
    page.getByText("source-checkout-timeout", { exact: true })
  ).toBeVisible()
  await expect(
    page.getByText(t("report.auditOnly", locale), { exact: true })
  ).toBeVisible()
  await capture(page, "04-report-and-exports-zh-dark", {
    section: page.getByRole("region", { name: t("report.title", locale) }),
    height: 1700,
  })
  const [json] = await Promise.all([
    page.waitForEvent("download"),
    importButton(page, "report.download", locale).click(),
  ])
  expect(json.suggestedFilename()).toBe(`telemetry-import-${jobId}-report.json`)
  expect(JSON.parse(await downloaded(json))).toEqual(report())
  const [ndjson] = await Promise.all([
    page.waitForEvent("download"),
    importButton(page, "report.export", locale).click(),
  ])
  expect(ndjson.suggestedFilename()).toBe("checkout-trace-ids.ndjson")
  expect(JSON.parse(await downloaded(ndjson))).toEqual({
    source_trace_id: "checkout-first-turn",
    mapped_trace_id: failingId,
    outcome: "verified",
  })
  expect(
    imports
      .filter(({ url }) => url.pathname.endsWith("/imported-trace-ids"))
      .map(({ method }) => method)
  ).toEqual(["GET"])
})

for (const { state, journal, text } of [
  {
    state: "completed",
    journal: "unchanged_only",
    text: "Replay confirmed existing Trace IDs before sending (2 already present). No new writes were verified.",
  },
  {
    state: "failed",
    journal: "no_verified_writes",
    text: "This job ended without verified writes. Already present (0) · Exceptions (1).",
  },
] as const) {
  test(`${state} shows the distinct ${journal} result`, async ({ page }) => {
    await fixture(page, { state, journal })
    await page.goto(jobPath)
    await expect(page.getByText(text, { exact: true })).toBeVisible()
    await expect(page.getByLabel(t("traces.originalSession"))).toHaveCount(0)
    await expect(
      page.getByText(t("status." + state), { exact: true }).first()
    ).toBeVisible()
    await expect(
      page.getByText(t("report.partial"), { exact: true })
    ).toHaveCount(0)
  })
}

test("an HTTP 410 disables the expired journal and export while the saved report stays readable", async ({
  page,
}) => {
  const locale = "ja-JP"
  const { imports } = await fixture(page, {
    state: "closed",
    journal: "expired",
    locale,
  })
  const expiration = page.waitForResponse(
    (response) =>
      response.url().endsWith("/verified-traces") && response.status() === 410
  )
  await page.goto(jobPath)
  expect(await (await expiration).json()).toMatchObject({
    error_code: "telemetry_import_journal_expired",
    data: { expired_at: expiredAt },
  })
  const expired = page
    .getByRole("status")
    .filter({ hasText: t("results.journalExpired", locale) })
    .first()
  await expect(expired).toContainText(t("results.expiredAt", locale))
  await expect(expired.locator("time")).toHaveAttribute("datetime", expiredAt)
  await expect(
    page.getByLabel(t("traces.originalSession", locale))
  ).toHaveCount(0)
  await importTab(page, "report.tab", locale).click()
  await expect(importButton(page, "report.export", locale)).toBeDisabled()
  await expect(importButton(page, "report.download", locale)).toBeEnabled()
  await importSummary(page, "report.leftBehind", locale).click()
  await expectMetric(page, t("report.scores", locale), "4")
  await capture(page, "05-expired-410-and-rbac-ja", { height: 1700 })
  const [json] = await Promise.all([
    page.waitForEvent("download"),
    importButton(page, "report.download", locale).click(),
  ])
  expect(JSON.parse(await downloaded(json))).toMatchObject({
    job_state: "closed",
    execution_outcome: "completed_with_errors",
  })
  expect(
    imports.some(({ url }) => url.pathname.endsWith("/imported-trace-ids"))
  ).toBe(false)
})

for (const locale of ["en-US", "zh-CN", "ja-JP"] as const) {
  test(`${locale} circuit-breaker pause reports six failures and reconciles unknown history counts`, async ({
    page,
  }) => {
    const { controls } = await fixture(page, {
      state: "paused",
      journal: "verified_available",
      locale,
    })
    controls.detail = {
      last_error_code: "verify_mismatch_circuit_breaker",
      counters: { discovered: 9, verified: 1 },
      delivery_breakdown: {
        verify_mismatch: 6,
        verified: 1,
        accepted_unverified: 2,
      },
    }
    await page.goto(wizard)
    await importTab(page, "flow.history", locale).click()
    const row = page.getByRole("row").filter({ has: inspectJob(page, locale) })
    await expect(row.getByRole("cell").nth(2)).toHaveText("1")
    await expect(row.getByRole("cell").nth(3)).toHaveText("—")

    await inspectJob(page, locale).click()
    const alert = page.getByRole("alert").filter({
      hasText: t("issues.verify_mismatch_circuit_breaker", locale),
    })
    await expect(alert).toBeVisible()
    await expect(
      page.getByText(t("requestFailed", locale), { exact: true })
    ).toHaveCount(0)
    await expectMetric(page, t("results.discovered", locale), "9")
    await expectMetric(page, t("flow.verified", locale), "1")
    await expectMetric(page, t("results.delivery.already_present", locale), "0")
    await expectMetric(page, t("results.waiting", locale), "2")
    await expectMetric(page, t("flow.failed", locale), "6")
    await importSummary(page, "jobs.information", locale).click()
    const counts = t("jobs.counts", locale)
      .replace("{{found}}", "9")
      .replace("{{verified}}", "1")
      .replace("{{unchanged}}", "0")
      .replace("{{failed}}", "6")
    await expect(page.getByText(counts, { exact: true })).toBeVisible()
    const stageFailure = {
      "en-US": { completed: "0 failed", fetching: "— failed" },
      "zh-CN": { completed: "失败 0", fetching: "失败 —" },
      "ja-JP": { completed: "失敗 0", fetching: "失敗 —" },
    }[locale]
    for (const [state, failure] of Object.entries(stageFailure)) {
      const stage = page.getByRole("listitem").filter({
        hasText: `${t(`stage.${state}`, locale)} ·`,
      })
      await expect(stage).toBeVisible()
      await expect(stage).toContainText(failure)
    }
    await capture(page, `06-paused-circuit-breaker-${locale}`, { height: 1350 })

    await importButton(page, "flow.history", locale).click()
    await expect(row.getByRole("cell").nth(3)).toHaveText("6")
  })
}

test("uncertain deliveries reconcile remaining work, completion, history, and retry", async ({
  page,
}) => {
  const { controls, job, imports } = await fixture(page, {
    state: "running",
    journal: "verified_available",
  })
  const { preflight_result: preflight } = job()
  controls.detail = {
    counters: { discovered: 13, verified: 10, failed: 0 },
    delivery_breakdown: { verified: 10, delivery_uncertain: 3 },
    preflight_result: {
      ...preflight,
      estimate: {
        estimated_traces: 13,
        estimated_duration_seconds: 13,
        estimated_raw_bytes: 0,
        media_references_detected: false,
      },
    },
  }
  await page.goto(wizard)
  await importTab(page, "flow.history").click()
  const row = page.getByRole("row").filter({ has: inspectJob(page) })
  await inspectJob(page).click()
  await expect(
    page.getByText(t("results.stageProgress"), { exact: false }).first()
  ).toBeVisible()
  await expect(
    page.getByText(t("results.remaining"), { exact: false })
  ).toHaveCount(0)

  controls.state = "completed_with_errors"
  await importButton(page, "jobs.refresh").click()
  for (const [key, value] of Object.entries({
    "results.discovered": "13",
    "flow.verified": "10",
    "results.delivery.already_present": "0",
    "results.waiting": "0",
    "flow.failed": "3",
  }))
    await expectMetric(page, t(key), value)
  await importSummary(page, "jobs.information").click()
  const counts = t("jobs.counts")
    .replace("{{found}}", "13")
    .replace("{{verified}}", "10")
    .replace("{{unchanged}}", "0")
    .replace("{{failed}}", "3")
  await expect(page.getByText(counts, { exact: true })).toBeVisible()
  await expect(
    page.getByText(t("results.remaining"), { exact: false })
  ).toHaveCount(0)
  await expect(importButton(page, "actions.retry-failed")).toBeEnabled()
  await capture(page, "completed-uncertain-deliveries")

  await importButton(page, "flow.history").click()
  await expect(row.getByRole("cell").nth(2)).toHaveText("10")
  await expect(row.getByRole("cell").nth(3)).toHaveText("3")
  await inspectJob(page).click()
  await importButton(page, "actions.retry-failed").click()
  await expect(
    page.getByText(t("status.queued"), { exact: true }).first()
  ).toBeVisible()
  expect(
    imports.some(({ url }) => url.pathname.endsWith("/retry-failed"))
  ).toBe(true)
})

async function pasteSessionId(input: Locator, value: string) {
  await input.evaluate((element: HTMLTextAreaElement, text) => {
    element.select()
    const clipboardData = new DataTransfer()
    clipboardData.setData("text/plain", text)
    element.dispatchEvent(
      new ClipboardEvent("paste", {
        clipboardData,
        bubbles: true,
        cancelable: true,
      })
    )
  }, value)
}

test("Session Enter submits exact input and Shift+Enter and pasted CRLF preserve multiline IDs", async ({
  page,
}) => {
  const { controls, imports } = await fixture(page, {
    state: "completed",
    journal: "verified_available",
  })
  const input = page.getByRole("textbox", { name: t("traces.originalSession") })
  const lookups = () =>
    imports.flatMap(({ url }) => {
      const mapped = url.searchParams.get("mapped_session_id")
      return mapped ? [mapped] : []
    })
  const select = (start: number, end = start) =>
    input.evaluate(
      (element: HTMLTextAreaElement, range) => {
        element.setSelectionRange(range.start, range.end)
      },
      { start, end }
    )
  const expected = [mappedSession]
  const submit = async (raw: string) => {
    await expect(input).toHaveValue(raw.replaceAll("\r\n", "\n"))
    controls.sessionFilter = await deriveMappedSessionId(namespace, raw)
    expected.push(controls.sessionFilter)
    await input.press("Enter")
    await expect.poll(lookups).toEqual(expected)
    await expect(importRow(page, failingId)).toBeVisible()
  }
  const pasted = `${rawSession}\r\nsecond`
  await page.goto(jobPath)

  // Deleting a paste restores the initial DOM value. The filter must clear too.
  await pasteSessionId(input, pasted)
  await expect(input).toHaveValue(`${rawSession}\nsecond`)
  await input.selectText()
  await input.press("Backspace")
  await expect(importButton(page, "traces.filter")).toBeDisabled()
  await input.press("Enter")
  await expect(input).toHaveValue("")
  expect(lookups()).toEqual([])

  await input.fill(rawSession)
  await input.press("Enter")
  await expect(importRow(page, instantId)).toHaveCount(0)
  await expect(importRow(page, failingId)).toBeVisible()
  await expect(input).toHaveValue(rawSession)
  expect(lookups()).toEqual([mappedSession])

  await input.press("End")
  await input.press("Shift+Enter")
  await expect(input).toHaveValue(`${rawSession}\n`)
  expect(lookups()).toHaveLength(1)
  await input.pressSequentially("second")
  const multiline = `${rawSession}\nsecond`
  await submit(multiline)
  await pasteSessionId(input, pasted)
  await submit(pasted)
  expect(expected.at(-1)).not.toBe(expected.at(-2))

  // Type and delete next to a pasted CRLF and a newly inserted LF.
  const offset = rawSession.length
  await select(offset + 1)
  await input.press("Shift+Enter")
  await input.pressSequentially("X")
  await input.press("Delete")
  await submit(`${rawSession}\r\n\nXecond`)

  // Replacing only the CRLF with LF leaves the displayed text unchanged.
  await select(offset, offset + 1)
  await input.press("Shift+Enter")
  await submit(`${rawSession}\n\nXecond`)

  // The same replacement must also remove any selected characters after it.
  await pasteSessionId(input, pasted)
  await select(offset, offset + 2)
  await input.press("Shift+Enter")
  await submit(`${rawSession}\necond`)
})

test("a running Session filter picks up later verified batches by poll, repeat submit and job refresh", async ({
  page,
}) => {
  const locale = "zh-CN"
  const { imports, controls, requestURLs } = await fixture(page, {
    state: "running",
    journal: "verified_available",
    locale,
    dark: true,
    useClock: true,
  })
  const pasted = "  Checkout/会話\r\n#7\t "
  const mapped = await deriveMappedSessionId(namespace, pasted)
  controls.sessionFilter = mapped
  controls.sessionMatches = []
  controls.detail.delivery_breakdown = { verified: 1, accepted_unverified: 3 }
  const verifyForSession = (row: typeof failing) => {
    controls.sessionMatches.push({ ...row, mapped_session_id: mapped })
    controls.detail.delivery_breakdown = {
      verified: 1 + controls.sessionMatches.length,
      accepted_unverified: 3 - controls.sessionMatches.length,
    }
  }
  await page.goto(jobPath)
  await expect(importRow(page, instantId)).toBeVisible()

  const input = page.getByRole("textbox", {
    name: t("traces.originalSession", locale),
  })
  await pasteSessionId(input, pasted)
  const filter = importButton(page, "traces.filter", locale)
  const lookups = () =>
    imports.filter(({ url }) => url.searchParams.has("mapped_session_id"))
  await filter.click()
  await expect(
    page.getByText(t("traces.noSessionMatches", locale), { exact: true })
  ).toBeVisible()
  expect(lookups()).toHaveLength(1)

  verifyForSession(failing)
  await page.clock.fastForward(4000)
  await expect(importRow(page, failingId)).toBeVisible()
  await expect(importRow(page, instantId)).toHaveCount(0)
  await expect(
    page.getByText(t("status.running", locale), { exact: true })
  ).toBeVisible()
  expect(lookups()).toHaveLength(2)

  verifyForSession(crossesStage)
  await filter.click()
  await expect(importRow(page, stageId)).toBeVisible()
  expect(lookups()).toHaveLength(3)

  const unfiltered = () =>
    imports.filter(
      ({ url }) => url.pathname.endsWith("/verified-traces") && !url.search
    )
  const unfilteredCount = unfiltered().length
  verifyForSession(newer)
  await importButton(page, "jobs.refresh", locale).click()
  await expect(importRow(page, newerId)).toBeVisible()
  await expectMetric(page, t("flow.verified", locale), "4")
  expect(lookups()).toHaveLength(4)
  expect(unfiltered().length).toBeGreaterThan(unfilteredCount)
  await expect(input).toHaveValue(pasted.replace("\r\n", "\n"))
  await expect(page).toHaveURL((url) => url.pathname + url.search === jobPath)
  for (const { url } of lookups())
    expect([...url.searchParams]).toEqual([["mapped_session_id", mapped]])
  for (const url of [new URL(page.url()), ...requestURLs])
    expect(decodeURIComponent(url.href)).not.toContain("Checkout/会話")
  expect(imports.some(({ url }) => url.pathname === importApi)).toBe(false)
  await capture(page, "07-running-refreshed-session-zh-dark")

  await page.setViewportSize({ width: 390, height: 844 })
  await expect(importRow(page, newerId)).toBeVisible()
  await expect(input).toBeInViewport()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    390
  )
  await capture(page, "08-running-refreshed-session-zh-mobile-dark")

  controls.journal = "expired"
  await page.clock.fastForward(4000)
  await expect(
    page
      .getByRole("status")
      .filter({ hasText: t("results.journalExpired", locale) })
  ).toBeVisible()
  const countAtExpiry = imports.filter(({ url }) =>
    url.pathname.endsWith("/verified-traces")
  ).length
  await page.clock.fastForward(8000)
  expect(
    imports.filter(({ url }) => url.pathname.endsWith("/verified-traces"))
  ).toHaveLength(countAtExpiry)
})

test("background completion reconciles the cached history row before another list response", async ({
  page,
}) => {
  const { controls, imports, job } = await fixture(page, {
    state: "running",
    journal: "verified_available",
    useClock: true,
  })
  const listReads = () =>
    imports.filter(({ url }) => url.pathname === importApi)
  await page.goto(wizard)
  await importTab(page, "flow.history").click()
  const row = page.getByRole("row").filter({ has: inspectJob(page) })
  await expect(row).toContainText(t("status.running"))
  controls.listSnapshot = job()
  await inspectJob(page).click()
  await expect(importRow(page, failingId)).toBeVisible()

  const finishedAt = "2026-12-13T12:00:06.000Z"
  controls.state = "completed_with_errors"
  controls.detail = {
    delivery_breakdown: { verified: 3, source_failed: 2, already_present: 4 },
    counters: {},
    finished_at: finishedAt,
    gmt_modified: finishedAt,
  }
  await page.clock.fastForward(4000)
  await expect(
    page.getByText(t("status.completed_with_errors"), { exact: true })
  ).toBeVisible()
  await expectMetric(page, t("flow.verified"), "3")
  await expectMetric(page, t("flow.failed"), "2")

  const previousReads = listReads().length
  await importButton(page, "jobs.refresh").click()
  await expect.poll(() => listReads().length).toBeGreaterThan(previousReads)
  await importTab(page, "report.tab").click()
  await expect(importButton(page, "report.download")).toBeEnabled()
  await capture(page, "09-audit-report-en")

  let releaseHistory: () => void = () => {}
  const pendingHistory = new Promise<void>((done) => {
    releaseHistory = done
  })
  await page.route(`**${importApi}?**`, async (route) => {
    await pendingHistory
    await route.fallback()
  })
  try {
    await importButton(page, "flow.history").click()
    await expect(row).toContainText(t("status.completed_with_errors"))
    await expect(row.getByRole("cell").nth(2)).toHaveText("3")
    await expect(row.getByRole("cell").nth(3)).toHaveText("2")
    await expect(row.locator("time")).toHaveAttribute("datetime", finishedAt)
    await capture(page, "10-history-synced-en")
  } finally {
    releaseHistory()
  }
})

for (const locale of ["en-US", "zh-CN"] as const) {
  test(`${locale} start and scope fit a 390 px screen`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    const { imports, native } = await fixture(page, {
      locale,
      dark: locale === "en-US",
    })
    await page.goto(wizard)
    const check = importButton(page, "flow.checkEnv", locale)
    await expect(check).toBeInViewport()
    expect(imports).toEqual([])
    expect(native).toEqual([])
    await capture(page, `11-start-mobile-${locale}`)
    await check.click()
    await importButton(page, "connect.test", locale).click()
    await importButton(page, "flow.next", locale).click()
    await page
      .getByRole("combobox", { name: t("target.agent", locale) })
      .click()
    await page.getByRole("option", { name: "Codex", exact: true }).click()
    await page
      .getByRole("button", {
        name: t("flow.days", locale).replace("{{count}}", "1"),
        exact: true,
      })
      .click()
    await expect(
      page.getByText(t("flow.split", locale), { exact: true })
    ).toBeVisible()
    expect(native).toEqual([])
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth)
    ).toBe(390)
    await capture(page, `12-scope-mobile-${locale}`)
  })
}

test("long and pending target names fit the Step 2 selector at 390 px", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const { controls } = await fixture(page)
  const activeName = "Checkout Production ".repeat(7).slice(0, 128)
  const pendingName = "Checkout Sandbox ".repeat(8).slice(0, 127) + "1"
  const active = { ...controls.eligibleAgents[0], custom_name: activeName }
  const pending = {
    ...active,
    uuid: "pending-checkout",
    custom_name: pendingName,
    status: 2,
  }
  controls.eligibleAgents = [active, pending]
  await page.goto(wizard)
  await importButton(page, "flow.checkEnv").click()
  await importButton(page, "connect.test").click()
  await importButton(page, "flow.next").click()
  const trigger = page.getByRole("combobox", {
    name: t("target.agent"),
    exact: true,
  })

  const expectBoundedName = async (item: Locator, name: string) => {
    const label = item.getByText(name, { exact: true })
    await expect(label).toHaveCSS("text-overflow", "ellipsis")
    expect(
      await item.evaluate((element) => {
        const bounds = element.getBoundingClientRect()
        return (
          bounds.left >= 0 &&
          bounds.right <= window.innerWidth &&
          element.scrollWidth <= element.clientWidth
        )
      })
    ).toBe(true)
    expect(
      await label.evaluate(
        (element) =>
          element.clientWidth >= 30 && element.scrollWidth > element.clientWidth
      )
    ).toBe(true)
  }

  await trigger.click()
  const listbox = page.getByRole("listbox")
  const activeOption = listbox.getByRole("option", {
    name: activeName,
    exact: true,
  })
  const pendingOption = listbox.getByRole("option", {
    name: `${pendingName} · ${t("target.pending")}`,
    exact: true,
  })
  await expectBoundedName(activeOption, activeName)
  await expectBoundedName(pendingOption, pendingName)
  await expectUnclippedText(
    pendingOption.getByText(`· ${t("target.pending")}`, { exact: true })
  )
  await capture(page, "agent-labels-step-2-menu-narrow-en-US-light")
  await pendingOption.click()
  await expectBoundedName(trigger, pendingName)
  await expectUnclippedText(
    trigger.getByText(`· ${t("target.pending")}`, { exact: true })
  )
  expect(
    await trigger.evaluate((element) => {
      const bounds = element.getBoundingClientRect()
      const column = element.parentElement!.getBoundingClientRect()
      return bounds.left >= column.left && bounds.right <= column.right
    })
  ).toBe(true)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    390
  )
  await capture(page, "agent-labels-step-2-selected-narrow-en-US-light")
})

test("a high-token failing Session hands its verified Trace to diagnosis and native comparison", async ({
  page,
}) => {
  const { native } = await fixture(page, {
    state: "running",
    journal: "verified_available",
  })
  await mockNative(page)
  const failSpan = "3333333333333333"
  await page.context().route("**/Codex/datasource-config", (route) =>
    ok(route, {
      traceSources: ["langfuse", "signoz"],
      defaultSource: "langfuse",
    })
  )
  const runRequests: { url: URL; body: unknown }[] = []
  const guide: FixtureState = { runs: 0, unexpected: [], guidePending: false }
  await page.context().route("**/diagnose/**", (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.pathname.endsWith("/runs") && request.method() === "POST")
      runRequests.push({ url, body: request.postDataJSON() })
    const { status, body } = guideFixture(
      url.pathname,
      request.method(),
      request.postData() ? request.postDataJSON() : null,
      guide,
      url.searchParams
    )
    if (url.pathname.endsWith("/tasks/task-a")) {
      const task = (body as { data: Record<string, unknown> }).data
      return ok(route, {
        ...task,
        quick_run: {
          ...(task.quick_run as object),
          agent_uuid: agentUuid,
          trace_ids: [failingId],
        },
      })
    }
    if (url.pathname.endsWith("/records/record-a")) {
      return ok(route, {
        ...(body as { data: Record<string, unknown> }).data,
        target_id: failingId,
        target_created_at: timeBounds(failing).from,
        summary: "Payment authorization timed out",
        metrics: [
          {
            name: "runtime",
            verdict: "bad",
            reason: "Payment authorization timed out",
            evidence: { bad_spans: [{ span_id: failSpan }] },
          },
        ],
      })
    }
    return route.fulfill({ status, json: body })
  })
  await openJournal(page)
  await page
    .getByLabel(t("traces.originalSession"), { exact: true })
    .fill(rawSession)
  await importButton(page, "traces.filter").click()
  await expect(importRow(page, instantId)).toHaveCount(0)
  const [viewer] = await Promise.all([
    page.waitForEvent("popup"),
    importRow(page, failingId)
      .getByRole("link", { name: t("traces.openNative") })
      .click(),
  ])
  const bounds = timeBounds(failing)
  const originalRoute = {
    ...traceScope,
    traceId: failingId,
    trace_from: bounds.from,
    trace_to: bounds.to,
  }
  await expectRoute(viewer, "/trace", originalRoute)
  const drawer = viewer.getByTestId("native-trace-detail")
  await expect(drawer).toHaveAttribute("data-guide-state", "ready")
  await expect(
    drawer.getByRole("heading", { name: "Checkout agent failed" })
  ).toBeVisible()
  await expect(drawer.getByText(/128[,.]?420|128\.4K/i).first()).toBeVisible()
  await expect(
    drawer
      .getByText("authorize_payment", { exact: true })
      .filter({ visible: true })
      .first()
  ).toBeVisible()
  await drawer
    .getByRole("button", {
      name: uiText("en-US", "diagnose.quick.open"),
      exact: true,
    })
    .click()
  const diagnosis = viewer.getByRole("dialog", {
    name: uiText("en-US", "diagnose.quick.title"),
  })
  await diagnosis
    .getByText(
      uiText("en-US", "diagnose.quick.selectedTraces").replace(
        "{{count}}",
        "1"
      ),
      { exact: true }
    )
    .click()
  await expect(diagnosis.getByText(failingId, { exact: true })).toBeVisible()
  await diagnosis
    .locator('[data-product-guide="diagnosis-select"]')
    .selectOption("rule-a")
  await diagnosis.locator('[data-product-guide="diagnosis-run"]').click()
  await expect(
    diagnosis
      .getByText("Payment authorization timed out", { exact: true })
      .first()
  ).toBeVisible()
  expect(runRequests).toHaveLength(1)
  expect(runRequests[0].url.pathname).toBe(
    `/api/v1/spaces/${spaceId}/diagnose/runs`
  )
  expect(runRequests[0].url.searchParams.get("agent_uuid")).toBe(agentUuid)
  expect(runRequests[0].body).toMatchObject({ trace_ids: [failingId] })

  await diagnosis.locator(`[data-source-span="${failSpan}"]`).click()
  await expect(diagnosis).toHaveCount(0)
  await expectRoute(viewer, "/trace", {
    ...originalRoute,
    focus_span: failSpan,
  })
  await expect(drawer).toHaveAttribute("data-guide-selected", failSpan)
  await expect(
    drawer
      .getByText("authorize_payment", { exact: true })
      .filter({ visible: true })
      .first()
  ).toBeVisible()
  await capture(viewer, "06-native-trace-diagnosis-compare")

  // The list window covers both runs. The imported detail link above keeps the
  // narrower exact bounds, independent of the list's time filter.
  const list = { ...traceScope, from: bounds.from, to: timeBounds(newer).to }
  await viewer.goto(`/trace?${new URLSearchParams(list)}`)
  const selectTrace = (id: string) =>
    viewer.getByRole("checkbox", {
      name: uiText("en-US", "diagnose.quick.selectTrace").replace("{{id}}", id),
      exact: true,
    })
  await selectTrace(failingId).check()
  await selectTrace(newerId).check()
  await viewer
    .getByRole("button", {
      name: uiText("en-US", "traceCompare.compare"),
      exact: true,
    })
    .click()
  await expectRoute(viewer, "/trace/compare", {
    ...list,
    a: failingId,
    b: newerId,
  })
  await expect(
    viewer.locator('[data-product-guide="trace-comparison"]')
  ).toHaveAttribute("data-guide-state", "ready")
  for (const id of [failingId, newerId]) {
    const read = native
      .filter(({ url }) => url.pathname.endsWith(`/trace/${id}/detail`))
      .at(-1)
    expect(read?.url.searchParams.get("agent_uuid")).toBe(agentUuid)
    expect(read?.url.searchParams.get("from")).toBe(list.from)
    expect(read?.url.searchParams.get("to")).toBe(list.to)
  }
  await expect(
    viewer.getByText("Checkout agent failed", { exact: true })
  ).toBeVisible()
  await expect(
    viewer.getByText("Checkout agent completed", { exact: true })
  ).toBeVisible()
  await capture(viewer, "06b-native-trace-compare")
  const sourceLink = viewer
    .getByRole("link", {
      name: uiText("en-US", "traceCompare.viewTrace"),
      exact: true,
    })
    .and(viewer.locator(`[href*="traceId=${failingId}"]`))
  await sourceLink.click()
  await expectRoute(viewer, "/trace", {
    ...traceScope,
    traceId: failingId,
    trace_from: list.from,
    trace_to: list.to,
  })
  await drawer.locator(`[data-span-id="${failSpan}"]`).click()
  await expect(drawer).toHaveAttribute("data-guide-selected", failSpan)
})
