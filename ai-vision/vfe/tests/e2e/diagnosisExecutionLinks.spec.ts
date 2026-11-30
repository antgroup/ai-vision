import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

const scope = "spaceId=space-a&agent=Eino&agent_uuid=eino-checkout"
const traceId = "ae169fb608134967a18fd0832504ef12"
const expiredId = "b74837ed919a4ad8bb750999c79c050d"
const sourceTime = Date.parse("2026-10-16T00:00:00Z")
const endTime = sourceTime + 6_000
const finished = "2026-11-30T09:10:00Z"
const older = "2026-11-29T07:00:00Z"

async function fixture(page: Page, ids: string[] | null) {
  await prepare(page)
  await mcpPage(page, {
    navigate: false,
    spacePermissions: ["diagnosis.read", "diagnosis.job.manage"],
  })
  await page.clock.setFixedTime(new Date("2026-11-30T10:00:00Z"))
  await page.addInitScript(() =>
    localStorage.setItem(
      "ai-vision:onboarding:quality-overview:v2:reviewer",
      "done"
    )
  )
  const job = {
    uuid: "job-checkout",
    space_uuid: "space-a",
    agent_uuid: "eino-checkout",
    name: "Checkout quality",
    trigger_type: ids ? "manual" : "schedule",
    status: "enabled",
    dataset_uuid: "dataset-checkout",
    diagnoser_uuids: [],
    spec: {},
    gmt_create: older,
    gmt_modified: finished,
  }
  const counters = {
    good: 0,
    bad: 0,
    failed: 0,
    total: 0,
    skipped: ids?.length ?? 2,
  }
  const task = {
    uuid: "earlier-execution",
    job_uuid: job.uuid,
    status: "succeeded",
    worker: "worker-1",
    scheduled_at: older,
    started_at: older,
    finished_at: older,
    attempt: 1,
    msg: "",
    stats: {
      source: { total: ids?.length ?? 2 },
      schema_version: 3,
      diagnosers: { tool: { success: counters } },
    },
    definition_source: "task_snapshot",
    quick_run: ids ? { agent_uuid: job.agent_uuid, trace_ids: ids } : null,
  }
  const latest = {
    ...task,
    uuid: "latest-execution",
    scheduled_at: finished,
    started_at: finished,
    finished_at: finished,
  }
  const tasks = ids ? [task] : [latest, task]
  const requests: URL[] = []
  await page.route("**/spaces/space-a/agents", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          agents: ["eino-other", job.agent_uuid].map((uuid) => ({
            uuid,
            agent_product: "Eino",
            agent_name: uuid,
            runtime_type: "eino",
            category: "framework",
          })),
          agent_types: [],
        },
      },
    })
  )
  await page.route("**/spaces/space-a/members", (route) =>
    route.fulfill({ json: { code: 0, data: { items: [] } } })
  )
  await page.route("**/Eino/datasource-config", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          traceSources: ["langfuse", "signoz"],
          defaultSource: "langfuse",
        },
      },
    })
  )
  await page.route("**/spaces/space-a/signoz/**", (route) => {
    const url = new URL(route.request().url())
    requests.push(url)
    const data = url.pathname.endsWith("/detail")
      ? {
          ...trace,
          traceId,
          spans: [
            { ...trace.spans[0], name: "Checkout workflow", trace_id: traceId },
          ],
        }
      : { data: [], meta: { page: 1, limit: 20, totalItems: 0, totalPages: 0 } }
    return route.fulfill({ json: { code: 0, data } })
  })
  await page.route("**/diagnose/**", (route) => {
    const url = new URL(route.request().url())
    requests.push(url)
    const path = url.pathname.split("/diagnose/")[1]
    const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } })
    if (path === "jobs") return ok({ items: [job], total: 1 })
    if (path === "tasks") return ok({ items: tasks, total: tasks.length })
    if (path.startsWith("jobs/")) return ok(job)
    if (path.endsWith("/source-window")) {
      const selectedId = path.split("/")[3]
      return ok({
        trace_id: selectedId,
        window:
          selectedId === traceId
            ? { start_ms: sourceTime, end_ms: endTime }
            : null,
      })
    }
    if (path.startsWith("tasks/"))
      return ok(tasks.find((t) => path === "tasks/" + t.uuid))
    if (path === "stats") {
      const category = { id: "process", name: "Process" }
      const metric = {
        id: "success",
        name: "Tool success",
        score: null,
        ...counters,
      }
      const diagnoser = {
        uuid: "tool",
        name: "Tool success",
        weight: 1,
        score: null,
        score_role: "quality",
        metrics: [metric],
      }
      const selectedTask = url.searchParams.get("task_uuid")
      return ok({
        categories: [category],
        tasks: [...tasks]
          .reverse()
          .filter((t) => !selectedTask || selectedTask === t.uuid)
          .map((t) => ({
            task_uuid: t.uuid,
            time: t.finished_at,
            target_type: "trace",
            target_count: t.uuid === latest.uuid ? 8 : (ids?.length ?? 2),
            schema_version: 3,
            definition_source: "task_snapshot",
            global: {
              score: null,
              categories: [
                { ...category, score: null, diagnosers: [diagnoser] },
              ],
            },
          })),
      })
    }
    return ok({ items: [], total: 0 })
  })
  return { requests, job, task }
}

async function openExecution(page: Page) {
  await page.goto(`/diagnose-jobs?${scope}`)
  await page
    .getByRole("row")
    .filter({ hasText: "Checkout quality" })
    .locator("button")
    .filter({ has: page.locator(".lucide-history") })
    .click()
  const history = page.getByRole("dialog", {
    name: uiText("en-US", "diagnose.job.executionHistory"),
    exact: true,
  })
  await history.getByRole("row").filter({ hasText: "earlier-exec" }).click()
  const dialog = page.getByRole("dialog", {
    name: uiText("en-US", "diagnose.job.task.title"),
    exact: true,
  })
  await expect(dialog.getByText("job-checkout", { exact: true })).toBeVisible()
  return dialog
}

test("execution history opens the older scheduled result and keeps it on reload", async ({
  page,
}) => {
  const { requests, job, task } = await fixture(page, null)
  const dialog = await openExecution(page)
  await expect(
    dialog.getByText(/no saved list of selected trace IDs/)
  ).toBeVisible()
  await dialog.getByRole("link", { name: "View quality results" }).click()
  await expect(page).toHaveURL(
    (url) =>
      url.searchParams.get("job") === job.uuid &&
      url.searchParams.get("task") === task.uuid
  )
  for (const reload of [false, true]) {
    if (reload) await page.reload()
    await expect(
      page.getByText("Selected 2 Traces", { exact: true })
    ).toBeVisible()
    await expect(
      page.getByText(/no saved list of selected trace IDs/)
    ).toBeVisible()
    await expect(
      page.getByRole("link", { name: /View original trace/ })
    ).toHaveCount(0)
    await expect
      .poll(
        () =>
          requests.filter(
            (u) =>
              u.pathname.endsWith("/stats") &&
              u.searchParams.get("task_uuid") === task.uuid
          ).length
      )
      .toBeGreaterThan(reload ? 1 : 0)
  }
})

for (const ids of [[traceId], [traceId, expiredId]]) {
  test(`${ids.length} selected traces survive all checks skipping`, async ({
    page,
  }, info) => {
    const { requests, task } = await fixture(page, ids)
    const dialog = await openExecution(page)
    const multiple = ids.length > 1
    if (multiple) await dialog.getByText("Original traces (2)").click()
    const links = dialog.getByRole("link", { name: /View original trace/ })
    await expect(links).toHaveCount(ids.length)
    await page.screenshot({
      path: info.outputPath("task.png"),
      animations: "disabled",
    })
    const destination = await links.first().getAttribute("href")
    await dialog.getByRole("link", { name: "View quality results" }).click()
    await expect(page).toHaveURL(
      (url) =>
        url.pathname === "/badcase" &&
        url.searchParams.get("task") === task.uuid
    )
    await expect(dialog).toHaveCount(0)
    if (multiple) await page.getByText("Original traces (2)").click()
    const originals = page.getByRole("link", { name: /View original trace/ })
    await expect(originals).toHaveCount(ids.length)
    await expect(originals.first()).toHaveAttribute("href", destination!)
    await expect(
      page.getByText(uiText("en-US", "diagnose.scope.no_evaluation"), {
        exact: true,
      })
    ).toBeVisible()
    await page.screenshot({
      path: info.outputPath("quality.png"),
      animations: "disabled",
    })
    expect(
      requests.some((url) => url.pathname.endsWith("/source-window"))
    ).toBe(false)
    if (multiple) {
      await originals.filter({ hasText: expiredId }).click()
      await expect(page.getByText(expiredId, { exact: true })).toBeVisible()
      await expect(page.getByText(/may have expired/)).toBeVisible()
      await page.screenshot({
        path: info.outputPath("expired.png"),
        animations: "disabled",
      })
    } else {
      await originals.first().click()
      await expect(page.getByTestId("native-trace-detail")).toHaveAttribute(
        "data-guide-state",
        "ready"
      )
      const url = new URL(page.url())
      expect(url.searchParams.get("agent_uuid")).toBe("eino-checkout")
      expect(url.searchParams.get("spaceId")).toBe("space-a")
      expect(url.searchParams.get("source_system")).toBe("signoz")
      expect(url.searchParams.get("traceId")).toBe(traceId)
      const detail = requests.find((u) =>
        u.pathname.endsWith(`/signoz/trace/${traceId}/detail`)
      )!
      expect(detail.searchParams.get("agent_uuid")).toBe("eino-checkout")
      expect(Date.parse(url.searchParams.get("trace_from")!)).toBe(
        sourceTime - 600_000
      )
      expect(Date.parse(url.searchParams.get("trace_to")!)).toBe(
        endTime + 600_000
      )
      expect(detail.searchParams.get("from")).toBe(
        url.searchParams.get("trace_from")
      )
      expect(detail.searchParams.get("to")).toBe(
        url.searchParams.get("trace_to")
      )
      await page.screenshot({
        path: info.outputPath("historical-trace.png"),
        animations: "disabled",
      })
    }
    const lookup = requests.find((u) => u.pathname.endsWith("/source-window"))!
    expect(lookup.pathname).toContain(
      `/tasks/${task.uuid}/traces/${multiple ? expiredId : traceId}/`
    )
    expect(lookup.searchParams.get("agent_uuid")).toBe("eino-checkout")
  })
}

test("the default overview offers the latest fixed selection without needing a saved case", async ({
  page,
}) => {
  const { job } = await fixture(page, [traceId])
  await page.goto(`/badcase?${scope}&job=${job.uuid}`)
  await expect(
    page.getByRole("link", { name: new RegExp(traceId) })
  ).toBeVisible()
})

test("a transient source failure can be retried from the task's trace link", async ({
  page,
}) => {
  await fixture(page, [traceId])
  await page.route(
    "**/source-window?*",
    (route) =>
      route.fulfill({
        status: 503,
        json: { code: 5030, message: "Source unavailable" },
      }),
    { times: 1 }
  )
  const dialog = await openExecution(page)
  await dialog.getByRole("link", { name: new RegExp(traceId) }).click()
  await expect(page.getByText(traceId, { exact: true })).toBeVisible()
  await expect(page.getByText(/could not be reached/)).toBeVisible()
  await page
    .getByRole("button", { name: uiText("en-US", "common.retry") })
    .click()
  await expect(page.getByTestId("native-trace-detail")).toHaveAttribute(
    "data-guide-state",
    "ready"
  )
})
