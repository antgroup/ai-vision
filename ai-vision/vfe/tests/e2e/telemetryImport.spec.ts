import { readFile } from "node:fs/promises"
import { join } from "node:path"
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

test("a new import starts without probes and a disabled deployment blocks setup", async ({
  page,
}) => {
  const { imports, native, controls, unexpected } = await fixture(page, {
    enabled: false,
  })
  await page.goto(wizard)
  await expect(
    page.getByRole("heading", { name: t("before.title") })
  ).toBeVisible()
  const skip = page.getByRole("radio", { name: /^No import needed/ })
  await expect(skip).toBeChecked()
  await skip.click()
  expect(imports).toEqual([])
  expect(native).toEqual([])
  await capture(page, "01b-zero-probe-en")

  await page.getByRole("radio", { name: /^Enable migration/ }).check()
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
  await expect(
    page.getByText(t("readiness.enabled"), { exact: true })
  ).toBeVisible()
  await expect(importButton(page, "connect.test")).toBeEnabled()
  expect(imports.map(({ url }) => url.pathname)).toEqual([
    `${importApi}/readiness`,
    `${importApi}/readiness`,
  ])
  expect(native).toEqual([])
  expect(unexpected).toEqual([])
})

test("a returning Admin lists and opens an existing import without checking readiness", async ({
  page,
}) => {
  const { imports, native } = await fixture(page, { state: "ready" })
  await page.goto(wizard)
  await importButton(page, "jobs.title").click()
  const inspect = page.getByRole("button", {
    name: `Inspect import for ${project}`,
  })
  await expect(inspect).toBeVisible()
  expect(imports.map(({ method, url }) => [method, url.pathname])).toEqual([
    ["GET", importApi],
  ])
  await inspect.click()
  await expect(importButton(page, "actions.start")).toBeEnabled()
  expect(imports.some(({ url }) => url.pathname.endsWith("/readiness"))).toBe(
    false
  )
  expect(native).toEqual([])
})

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
        page.getByRole("heading", { name: t("before.title") })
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
      await expect(importButton(page, "jobs.title")).toHaveCount(0)
    }
    expect(imports).toEqual([])
  })
}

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
  await page.getByRole("radio", { name: /^Enable migration/ }).check()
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
    page.getByRole("combobox", { name: /Langfuse project/ })
  ).toHaveValue(namespace.source_project_id)
  await expect(
    page.getByRole("option", { name: project, exact: true })
  ).toHaveCount(1)
  await expect(
    page.getByLabel(t("connect.secretKey"), { exact: true })
  ).toHaveCount(0)

  await page.getByRole("radio", { name: t("connect.manual") }).check()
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
  await expect(
    page.getByText(t("connect.connected"), { exact: true })
  ).toBeVisible()
  expect(connectionRequests().at(-1)?.body).toEqual({
    source_type: "langfuse",
    host,
    public_key: "fixture-public",
    secret_key: "fixture-secret",
  })

  await page
    .getByRole("heading", { name: t("readiness.title") })
    .scrollIntoViewIfNeeded()
  await capture(page, "02a-readiness-and-connection-en", { height: 1750 })
  await page
    .getByRole("combobox", { name: /Target Agent/ })
    .selectOption(agentUuid)
  expect(native).toEqual([])
  await importButton(page, "target.findCutover").click()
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
  await capture(page, "02-wizard-preflight-en", {
    section: page.locator('[data-slot="card"]').filter({
      has: page.getByRole("heading", { name: t("jobs.detail"), exact: true }),
    }),
    height: 1300,
  })

  controls.blocked = false
  const check = importButton(page, "actions.check")
  await check.click()
  await expect(page.getByText(/Sampled estimate.*42 traces/)).toBeVisible()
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

function importRow(page: Page, id: string) {
  return page
    .getByRole("listitem")
    .filter({ has: page.getByText(id, { exact: true }) })
}

async function openJournal(page: Page) {
  await page.goto(jobPath)
  await importButton(page, "traces.view").click()
  await expect(importRow(page, failingId)).toBeVisible()
}

test("a verified trace becomes readable during a running multi-batch import", async ({
  page,
}) => {
  const { imports, controls, requestURLs } = await fixture(page, {
    state: "running",
  })
  await page.goto(jobPath)
  const view = importButton(page, "traces.view")
  await expect(
    page.getByText(t("traces.status.pending_verification"), { exact: true })
  ).toBeVisible()
  await expect(view).toBeDisabled()
  controls.journal = "verified_available"
  await view.click()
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
  await expect(page.getByText("1 of 2", { exact: true })).toBeVisible()
  const detail = page.locator('[data-slot="card"]').filter({
    has: page.getByRole("heading", { name: t("jobs.detail"), exact: true }),
  })
  await detail.getByText("Stages (2)", { exact: true }).click()
  await expect(detail.getByText(/^Fetching · 23 found/)).toBeVisible()
  await capture(page, "03-running-verified-traces-en", {
    section: detail,
    height: 1700,
  })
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
  await expect(
    page.getByText(t("report.partial", locale), { exact: true })
  ).toBeVisible()
  await expect(
    page.getByText(t("results.deliveryTitle", locale), { exact: true })
  ).toBeVisible()
  await expect(
    page.getByText(t("results.completenessTitle", locale), { exact: true })
  ).toBeVisible()
  await expectMetric(page, t("report.usage.input", locale), "0")
  await expectMetric(
    page,
    t("report.usage.output", locale),
    t("results.unknown", locale)
  )
  await expectMetric(page, t("report.scores", locale), "4")
  await expectMetric(page, t("report.anomaly.end_time_missing", locale), "1")
  await page
    .getByText(t("report.exceptionIds", locale), { exact: true })
    .click()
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
    await expect(importButton(page, "traces.view")).toBeDisabled()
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
  await expect(importButton(page, "traces.view", locale)).toBeDisabled()
  await expect(importButton(page, "report.export", locale)).toBeDisabled()
  await expect(importButton(page, "report.download", locale)).toBeEnabled()
  await expectMetric(page, t("report.scores", locale), "4")
  await expired.scrollIntoViewIfNeeded()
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
