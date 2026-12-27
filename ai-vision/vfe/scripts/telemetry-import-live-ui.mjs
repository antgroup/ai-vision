#!/usr/bin/env node
import { access, readFile, mkdir, writeFile } from "node:fs/promises"
import { join } from "node:path"
import { parseArgs } from "node:util"

import { chromium, expect } from "@playwright/test"

const locale = JSON.parse(
  await readFile(new URL("../src/i18n/locales/en-US.json", import.meta.url), "utf8")
)
const label = (key) => key.split(".").reduce((parent, part) => parent[part], locale)
const telemetry = (key) => label(`telemetryImport.${key}`)
const terminal = new Set(["completed", "completed_with_errors", "failed", "cancelled", "closed"])
const phases = new Set(["ready", "queued", "running", "paused", ...terminal])
const TRACE_ID = /^[a-f0-9]{32}$/i
const SPAN_ID = /^[a-f0-9]{16}$/i

function requireEvidence(condition, label) {
  if (!condition) throw new Error(label)
}

function argumentsForRun() {
  const strings = [
    "base-url", "space-uuid", "agent-uuid", "job-uuid", "email", "password",
    "manifest-json", "out-dir", "timeout-seconds",
  ]
  // Accept both bare switches and an explicit true/false value.
  const booleans = ["start-job", "run-post-checks"]
  const args = process.argv.slice(2).map((arg, index, all) =>
    booleans.some((key) => arg === `--${key}`) &&
    !["true", "false"].includes(all[index + 1]) ? `${arg}=true` : arg
  )
  const { values } = parseArgs({
    args,
    options: Object.fromEntries([...strings, ...booleans].map((key) => [key, { type: "string" }])),
  })
  const settings = {
    base: new URL(values["base-url"] || process.env.BENCH_BASE_URL),
    space: values["space-uuid"] || process.env.BENCH_SPACE_UUID,
    agent: values["agent-uuid"] || process.env.BENCH_AGENT_UUID,
    job: values["job-uuid"] || process.env.BENCH_JOB_UUID,
    email: values.email || process.env.BENCH_EMAIL,
    password: values.password || process.env.BENCH_PASSWORD,
    manifest: values["manifest-json"] || process.env.BENCH_MANIFEST_PATH,
    out: values["out-dir"],
    start: (values["start-job"] ?? "true") === "true",
    post: (values["run-post-checks"] ?? "true") === "true",
    timeout: Number(values["timeout-seconds"] ?? 1800) * 1000,
  }
  requireEvidence(
    ["http:", "https:"].includes(settings.base.protocol) &&
    !settings.base.username && !settings.base.password &&
    ["space", "agent", "job"].every((key) => /^[a-z0-9-]+$/i.test(settings[key] || "")) &&
    settings.email && settings.password && settings.manifest && settings.out &&
    Number.isFinite(settings.timeout) && settings.timeout > 0 &&
    booleans.every((key) => values[key] === undefined || ["true", "false"].includes(values[key])),
    "Invalid acceptance arguments"
  )
  return settings
}

function traceTarget(href, settings, verified) {
  const url = new URL(href, settings.base)
  const traceId = url.searchParams.get("traceId")
  requireEvidence(
    url.origin === settings.base.origin && url.pathname === "/trace" &&
    url.searchParams.get("spaceId") === settings.space &&
    url.searchParams.get("agent_uuid") === settings.agent &&
    url.searchParams.get("source_system") === "signoz" &&
    TRACE_ID.test(traceId || "") && verified.has(traceId),
    "Verified Trace link has unexpected scope"
  )
  const target = new URLSearchParams()
  for (const key of ["spaceId", "agent", "agent_uuid", "source_system", "traceId", "trace_from", "trace_to"]) {
    const value = url.searchParams.get(key)
    if (value && /^[a-z0-9._:+@% -]+$/i.test(value)) target.set(key, value)
  }
  return { traceId, href: `/trace?${target}`, params: url.searchParams }
}

async function getData(context, settings, path, params) {
  const url = new URL(path, settings.base)
  if (params) url.search = new URLSearchParams(params).toString()
  const response = await context.request.get(url.href, { maxRedirects: 0, timeout: 15_000 })
  const data = await response.json()
  requireEvidence(response.status() === 200 && data.code === 0 && data.data, "API request failed")
  return data.data
}

async function visibleTrace(page, traceId, spanIds, timeout) {
  const mark = await page.waitForFunction(({ id, spans }) => {
    const drawer = document.querySelector('[data-testid="native-trace-detail"][data-guide-state="ready"]')
    if (drawer?.getAttribute("data-guide-trace") !== id) return false
    for (const item of drawer.querySelectorAll("[data-span-id]")) {
      if (spans.includes(item.getAttribute("data-span-id")) && item.getClientRects().length) {
        return performance.timeOrigin + performance.now()
      }
    }
    return false
  }, { id: traceId, spans: spanIds }, { timeout })
  return mark.jsonValue()
}

async function openVerified(page, link, settings, verified) {
  const target = traceTarget(await link.getAttribute("href"), settings, verified)
  const [viewer] = await Promise.all([
    page.waitForEvent("popup", { timeout: settings.timeout }),
    link.click(),
  ])
  const renderedAt = await visibleTrace(viewer, target.traceId, verified.get(target.traceId), settings.timeout)
  return { viewer, target, renderedAt }
}

function screenshot(page, settings, name) {
  return page.screenshot({ path: join(settings.out, `${name}.png`), animations: "disabled" })
}

async function openFromResults(page, linkById, settings, traceId) {
  await page.reload({ waitUntil: "domcontentloaded" })
  const tab = page.getByRole("tab", { name: telemetry("results.importedTraces"), exact: true })
  await tab.click()
  const panel = page.getByRole("tabpanel", { name: telemetry("results.importedTraces") })
  const next = panel.getByRole("button", { name: telemetry("traces.next"), exact: true })
  const link = linkById(traceId)
  for (let index = 0; index < settings.resultPages; index++) {
    await panel.getByRole("link", { name: telemetry("traces.openNative"), exact: true }).first().waitFor()
    if (await link.isVisible()) return link
    if (!(await next.isEnabled())) break
    const current = await panel.getByRole("link", { name: telemetry("traces.openNative"), exact: true }).first().getAttribute("href")
    await next.click()
    await expect(panel.getByRole("link", { name: telemetry("traces.openNative"), exact: true }).first()).not.toHaveAttribute("href", current)
  }
  throw new Error("First Trace link was not found in Results")
}

async function postChecks(context, viewer, settings, manifest, firstTarget, result) {
  const high = manifest.high_token_error_session
  const errorId = high.error_mapped_trace_id
  const compareId = high.compare_mapped_trace_id
  const spanId = high.failing_tool_mapped_span_id
  requireEvidence(TRACE_ID.test(errorId) && TRACE_ID.test(compareId) && SPAN_ID.test(spanId), "Invalid comparison manifest")
  const scope = {
    spaceId: settings.space,
    agent: firstTarget.params.get("agent"),
    agent_uuid: settings.agent,
    source_system: "signoz",
    from: String(Date.parse(manifest.window_from)),
    to: String(Date.parse(manifest.window_to)),
  }
  requireEvidence(scope.agent && Number.isFinite(+scope.from) && Number.isFinite(+scope.to), "Missing native Trace scope")
  const pathname = (path, params) => `${path}?${new URLSearchParams(params)}`
  const sessionsPath = `/api/v1/spaces/${settings.space}/signoz/sessions/list`
  const [sessionResponse] = await Promise.all([
    viewer.waitForResponse((response) => {
      const request = response.request()
      if (new URL(response.url()).pathname !== sessionsPath || request.method() !== "POST") return false
      const payload = request.postDataJSON()
      return payload.session_keyword === high.mapped_session_id &&
        payload.session_status === "error" && payload.min_total_tokens === 10000
    }, { timeout: settings.timeout }),
    viewer.goto(pathname("/trace", {
      ...scope, view: "session", query_sessionid: high.mapped_session_id, status: "error", min_total_tokens: "10000",
    })),
  ])
  const sessionPayload = await sessionResponse.json()
  requireEvidence(
    sessionResponse.status() === 200 && sessionPayload.code === 0 &&
    sessionPayload.data.data.some((row) => row.session_id === high.mapped_session_id &&
      row.total_tokens === 11500 && row.session_status === "error"),
    "High-token error Session did not appear in the native result"
  )
  await viewer.getByRole("row").filter({
    has: viewer.getByRole("cell", { name: high.mapped_session_id, exact: true }),
  }).waitFor({ timeout: settings.timeout })
  result.high_token_session_found = true
  await screenshot(viewer, settings, "03-high-token-session")

  const list = { ...scope, view: "trace" }
  await viewer.goto(pathname("/trace", {
    ...list, traceId: errorId, trace_from: scope.from, trace_to: scope.to,
  }))
  await visibleTrace(viewer, errorId, [spanId], settings.timeout)
  const drawer = viewer.getByTestId("native-trace-detail")
  await drawer.getByText(high.failing_tool_name, { exact: true }).filter({ visible: true }).first().waitFor()
  const options = await getData(context, settings, `/api/v1/spaces/${settings.space}/diagnose/runs/options`, {
    agent_uuid: settings.agent,
  })
  const tool = options.diagnosers.find(
    (row) =>
      (row.executor === "tool_success" || row.builtin_key === "tool_success") &&
      row.mode === "rule" &&
      row.selectable === true
  )
  requireEvidence(tool, "Tool Execution Results is unavailable")
  await drawer.getByRole("button", { name: label("diagnose.quick.open"), exact: true }).click()
  const diagnosis = viewer.getByRole("dialog", { name: label("diagnose.quick.title"), exact: true })
  await diagnosis.locator('[data-product-guide="diagnosis-select"]').selectOption(tool.uuid)
  await diagnosis.locator('[data-product-guide="diagnosis-run"]').click()
  const finding = diagnosis.locator(`[data-source-span="${spanId}"]`).first()
  await finding.waitFor({ timeout: settings.timeout })
  await screenshot(viewer, settings, "04-tool-diagnosis")
  await finding.click()
  await expect(drawer).toHaveAttribute("data-guide-selected", spanId)
  await drawer.getByText(high.failing_tool_name, { exact: true }).filter({ visible: true }).first().waitFor()
  result.diagnosis_identified_failing_span = true

  // The native comparison route works across Trace list pages.
  await viewer.goto(pathname("/trace/compare", { ...list, a: errorId, b: compareId }))
  const compare = viewer.locator('[data-product-guide="trace-comparison"]')
  await expect(compare).toHaveAttribute("data-guide-state", "ready", { timeout: settings.timeout })
  for (const traceId of [errorId, compareId]) {
    await compare.getByRole("link", { name: label("traceCompare.viewTrace"), exact: true })
      .and(compare.locator(`[href*="traceId=${traceId}"]`)).first().waitFor()
  }
  result.trace_compare_rendered = true
  await screenshot(viewer, settings, "05-trace-compare")
}

async function acceptance(settings, result) {
  const manifest = JSON.parse(await readFile(settings.manifest, "utf8"))
  requireEvidence(manifest.agent_uuid === settings.agent, "Manifest Agent does not match")
  const verified = new Map(manifest.traces.filter((trace) => trace.observation_count > 0).map(
    (trace) => [trace.mapped_trace_id, Object.values(trace.span_ids)]
  ))
  requireEvidence(verified.size > 0, "Manifest has no deliverable Traces")
  settings.resultPages = verified.size + 1
  const browser = await chromium.launch({ headless: true })
  try {
    const context = await browser.newContext({
      baseURL: settings.base.origin,
      locale: "en-US",
      timezoneId: "UTC",
      viewport: { width: 1550, height: 1000 },
    })
    await context.addInitScript(() => {
      localStorage.setItem("language", "en-US")
    })
    const page = await context.newPage()
    page.setDefaultTimeout(20_000)
    result.stage = "sign_in"
    const [csrfResponse] = await Promise.all([
      page.waitForResponse((response) =>
        response.url() === new URL("/api/v1/auth/csrf", settings.base).href &&
        response.request().method() === "GET"
      ),
      page.goto("/login"),
    ])
    requireEvidence(csrfResponse.ok(), "Could not initialize login CSRF protection")
    await page.waitForFunction(() => document.cookie.split(";").some(
      (cookie) => cookie.trim().startsWith("csrftoken=") && cookie.trim() !== "csrftoken="
    ))
    await page.locator('input[name="email"]').fill(settings.email)
    await page.locator('input[name="password"]').fill(settings.password)
    await Promise.all([
      page.waitForURL((url) => url.pathname !== "/login"),
      page.locator('button[type="submit"]').click(),
    ])

    result.stage = "open_job"
    const jobPath = `/api/v1/spaces/${settings.space}/telemetry-imports/${settings.job}`
    const getJob = () => getData(context, settings, jobPath)
    await page.goto(`/settings/telemetry-import?${new URLSearchParams({ spaceId: settings.space, job: settings.job })}`)
    const job = await getJob()
    requireEvidence(
      phases.has(job.state) && job.target_agent_uuid === settings.agent,
      "Job has unexpected state or target Agent"
    )
    let clickedAt = null
    if (settings.start && job.state === "ready") {
      result.stage = "start_job"
      const start = page.getByRole("button", { name: telemetry("actions.start"), exact: true })
      // The page's native click event marks Start before the React handler
      // submits the request. The popup records its render on the same clock.
      await start.evaluate((button) => {
        button.addEventListener("click", () => {
          window.__telemetryBenchmarkStart = performance.timeOrigin + performance.now()
        }, { capture: true, once: true })
      })
      if ((await getJob()).state === "ready") {
        const [response] = await Promise.all([
          page.waitForResponse((response) => new URL(response.url()).pathname === `${jobPath}/start` && response.request().method() === "POST"),
          start.click(),
        ])
        const payload = await response.json()
        if (response.ok() && payload.code === 0) {
          clickedAt = await page.evaluate(() => window.__telemetryBenchmarkStart)
          requireEvidence(Number.isFinite(clickedAt), "Start click timestamp is missing")
          result.start_clicked = true
        } else {
          requireEvidence((await getJob()).state !== "ready", "UI Start request failed")
        }
      }
    }

    result.stage = "first_verified_render"
    const links = page.getByRole("link", { name: telemetry("traces.openNative"), exact: true })
    const linkById = (id) => links.and(page.locator(`[href*="traceId=${id}"]`)).first()
    await links.first().waitFor({ timeout: settings.timeout })
    const first = await openVerified(page, links.first(), settings, verified)
    const state = await getJob()
    result.time_to_first_verified_render_seconds = clickedAt === null ? null : Number(((first.renderedAt - clickedAt) / 1000).toFixed(3))
    result.first_open_link_target = first.target.href
    result.job_state_at_render = phases.has(state.state) ? state.state : null
    result.delivery_breakdown_at_render = Object.fromEntries(
      Object.entries(state.delivery_breakdown).filter(([key, count]) => /^[a-z_]+$/.test(key) && Number.isSafeInteger(count) && count >= 0)
    )
    const delivered = state.delivery_breakdown.verified ?? 0
    result.later_batches_pending_at_render = state.state === "running" && delivered > 0 && delivered < verified.size
    await screenshot(first.viewer, settings, "01-first-verified-trace")
    await first.viewer.close()

    result.stage = "job_completion"
    await expect.poll(async () => terminal.has((await getJob()).state), {
      timeout: settings.timeout, intervals: [500, 1000, 2000],
    }).toBe(true)
    requireEvidence((await getJob()).state === "completed_with_errors", "Job did not reach the expected terminal state")
    if (settings.post) {
      const settled = process.env.BENCH_POST_CHECKS_READY_PATH
      if (settled) {
        result.stage = "wait_for_storage_snapshot"
        await expect.poll(() => access(settled).then(() => true, () => false), {
          timeout: settings.timeout, intervals: [250, 500, 1000],
        }).toBe(true)
      }
      result.stage = "reopen_results"
      const link = await openFromResults(page, linkById, settings, first.target.traceId)
      const reopened = await openVerified(page, link, settings, verified)
      result.reopen_from_results_passed = true
      result.reopen_link_target = reopened.target.href
      await screenshot(reopened.viewer, settings, "02-reopened-from-results")
      result.stage = "session_diagnosis_compare"
      await postChecks(context, reopened.viewer, settings, manifest, reopened.target, result)
    }
    result.stage = "complete"
    result.passed = !settings.start || (
      result.start_clicked === true &&
      result.time_to_first_verified_render_seconds >= 0 && result.later_batches_pending_at_render
    )
  } finally {
    await browser.close()
  }
}

async function main() {
  const settings = argumentsForRun()
  const result = {
    passed: false, start_clicked: false,
    time_to_first_verified_render_seconds: null,
    first_open_link_target: null, job_state_at_render: null,
    delivery_breakdown_at_render: null, later_batches_pending_at_render: false,
    reopen_from_results_passed: null, reopen_link_target: null,
    high_token_session_found: null, diagnosis_identified_failing_span: null,
    trace_compare_rendered: null,
  }
  await mkdir(settings.out, { recursive: true })
  try {
    await acceptance(settings, result)
  } catch {
    // Playwright's diagnostic strings can include filled credential values.
    // The last named stage identifies the failing operation safely.
    console.error(`Live UI acceptance failed at ${result.stage || "initialization"}`)
  }
  await writeFile(join(settings.out, "ui-acceptance.json"), JSON.stringify(result, null, 2) + "\n")
  if (!result.passed) process.exitCode = 1
}

main().catch(() => {
  console.error("Live UI acceptance could not start or write evidence")
  process.exitCode = 1
})
