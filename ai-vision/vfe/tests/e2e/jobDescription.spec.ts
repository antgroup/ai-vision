import { expect, test } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const text = (key: string) => uiText("en-US", key)
const initialDescription = "Nightly checks"

for (const { label, input, expected } of [
  { label: "empty", input: "", expected: "" },
  { label: "whitespace-only", input: "   ", expected: "" },
  {
    label: "nonempty",
    input: "  Updated checks  ",
    expected: "Updated checks",
  },
]) {
  test(`the editor persists a trimmed description for ${label} input`, async ({
    page,
  }, info) => {
    await page.clock.setFixedTime(new Date("2026-10-01T10:00:00Z"))
    await prepare(page)
    await mcpPage(page, { navigate: false })
    const shared = {
      space_uuid: "space-a",
      agent_uuid: "agent",
      gmt_create: "2026-10-01T00:00:00Z",
      gmt_modified: "2026-10-01T00:00:00Z",
      creator: "reviewer",
      modifier: "reviewer",
    }
    const dataset = {
      ...shared,
      uuid: "dataset-a",
      name: "Review traces",
      type: "signoz",
      spec: { query: { limit: 100, time_range: "2m", time_offset: "1h" } },
    }
    const diagnoser = {
      ...shared,
      uuid: "rule-a",
      name: "Latency check",
      description: "",
      type: "builtin",
      mode: "rule",
      version: "1",
      spec: {},
    }
    const job = {
      ...shared,
      uuid: "job-a",
      name: "Nightly diagnosis",
      description: initialDescription,
      status: "enabled",
      trigger_type: "manual",
      schedule_cron: null,
      dataset_uuid: dataset.uuid,
      diagnoser_uuids: [diagnoser.uuid],
      spec: {},
    }
    await page.route("**/api/v1/spaces", (route) =>
      route.fulfill({
        json: {
          code: 0,
          message: "success",
          data: {
            items: [
              {
                space_id: shared.space_uuid,
                name: "Review space",
                type: 2,
                scope: 1,
                status: 1,
                role: 1,
                description: null,
                creator_name: "Reviewer",
                owner_uuid: "reviewer",
                is_owner: true,
                can_manage_admins: true,
                can_transfer_ownership: true,
                member_count: 1,
                agent_count: 1,
                gmt_create: shared.gmt_create,
                permissions: ["diagnosis.read", "diagnosis.job.manage"],
                collaboration_enabled: true,
              },
            ],
          },
        },
      })
    )
    const ok = (data: unknown) => ({
      json: { code: 0, message: "success", data },
    })
    const list = (items: unknown[]) => ok({ items, total: items.length })
    const base = "**/spaces/space-a"
    await page.route(`${base}/members`, (route) => route.fulfill(list([])))
    await page.route(`${base}/diagnose/tasks?*`, (route) =>
      route.fulfill(list([]))
    )
    await page.route(`${base}/diagnose/diagnosers?*`, (route) =>
      route.fulfill(list([diagnoser]))
    )
    await page.route(`${base}/diagnose/diagnosers/${diagnoser.uuid}`, (route) =>
      route.fulfill(ok(diagnoser))
    )
    await page.route(`${base}/diagnose/datasets?*`, (route) =>
      route.fulfill(list([dataset]))
    )
    await page.route(`${base}/diagnose/datasets/${dataset.uuid}`, (route) =>
      route.fulfill(ok(dataset))
    )
    await page.route(`${base}/diagnose/jobs?*`, (route) =>
      route.fulfill(list([job]))
    )
    const detailPath = `/api/v1/spaces/space-a/diagnose/jobs/${job.uuid}`
    await page.route(`**${detailPath}`, (route) => route.fulfill(ok(job)))
    const savePath = `${detailPath}/configuration`
    await page.route(`**${savePath}`, (route) => {
      const { dataset_query, ...fields } = route.request().postDataJSON()
      Object.assign(job, fields)
      Object.assign(dataset.spec.query, dataset_query)
      return route.fulfill(ok({ job, dataset }))
    })

    await page.goto(
      "/diagnose-jobs?spaceId=space-a&agent=Codex&agent_uuid=agent"
    )
    const openEditor = async () => {
      await page.getByRole("row").filter({ hasText: job.name }).click()
      await page
        .getByRole("button", {
          name: text("diagnose.job.drawer.edit"),
          exact: true,
        })
        .click()
    }
    const drawer = page.getByRole("dialog", {
      name: text("diagnose.job.drawer.titleEdit"),
    })
    const description = drawer.getByPlaceholder(
      text("diagnose.job.drawer.descriptionPlaceholder")
    )
    await openEditor()
    await expect(description).toHaveValue(initialDescription)
    await description.fill(input)
    const patch = page.waitForRequest(
      (req) =>
        new URL(req.url()).pathname === savePath && req.method() === "PATCH"
    )
    await drawer
      .getByRole("button", {
        name: text("diagnose.job.drawer.save"),
        exact: true,
      })
      .click()
    const request = await patch
    await expect(drawer).toBeHidden()

    // Reload to discard the React Query cache before reading the saved job.
    await page.reload()
    const readback = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === detailPath &&
        res.request().method() === "GET"
    )
    await openEditor()
    const response = await readback
    await expect(
      drawer.getByPlaceholder(text("diagnose.job.drawer.namePlaceholder"))
    ).toHaveValue(job.name)
    if (label === "empty") {
      await expect(
        drawer.getByText(diagnoser.name, { exact: true })
      ).toBeVisible()
      await drawer.screenshot({
        path: info.outputPath("reopened-job.png"),
        animations: "disabled",
      })
    }
    expect.soft(request.postDataJSON()).toHaveProperty("description", expected)
    expect.soft((await response.json()).data.description).toBe(expected)
    await expect(description).toHaveValue(expected)
  })
}
