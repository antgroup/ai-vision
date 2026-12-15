import { expect, test, type Locator, type Page } from "@playwright/test"
import type { DiagnoserDTO, JobDTO } from "../../src/components/diagnose/types"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const now = "2026-11-17T02:00:00Z"
const latencyRule: DiagnoserDTO = {
  uuid: "personal-latency-rule",
  space_uuid: "space-a",
  agent_uuid: "agent",
  name: "运行耗时",
  description: "显示实测运行耗时；仅在显式配置有限场景预算时比较预算。",
  type: "builtin",
  mode: "rule",
  version: "3.0.0",
  spec: {
    executor: "total_latency",
    category: "system",
    scenario: "common",
    score_role: "signal",
    latency_budget_ms: 12345,
    metrics: [{ name: "latency_decomposition", desc: "运行耗时" }],
    detail: {
      materials: [
        {
          key: "outcome.total_latency_ms",
          label: "总耗时",
          desc: "Agent 从接收请求到最终输出的耗时，单位毫秒",
        },
      ],
      logic: ["缺少有效耗时 SKIP；仅比较显式有限预算。"],
      scoring: { text: "缺少有效耗时 SKIP；仅比较显式有限预算。" },
    },
  },
  creator: "system",
  modifier: "reviewer",
  gmt_create: now,
  gmt_modified: now,
}

async function prepareSpace(
  page: Page,
  permissions: string[],
  { language = "zh-CN", type = 1 } = {}
) {
  await page.setViewportSize({ width: 390, height: 844 })
  await prepare(page, language)
  await mcpPage(page, { navigate: false })
  await page.route("**/api/v1/spaces", (route) =>
    route.fulfill({
      json: {
        code: 0,
        message: "success",
        data: {
          items: [
            {
              space_id: "space-a",
              name: "QA space",
              type,
              scope: 1,
              description: null,
              creator_name: "Reviewer",
              owner_uuid: "reviewer",
              is_owner: true,
              can_manage_admins: false,
              can_transfer_ownership: false,
              member_count: 1,
              agent_count: 1,
              status: 1,
              gmt_create: now,
              role: 1,
              permissions,
              collaboration_enabled: type === 2,
            },
          ],
        },
      },
    })
  )
}

const routeUrl = "/diagnosers?spaceId=space-a&agent=Codex&agent_uuid=agent"

async function promptGroup(
  container: Locator,
  kind: "diagnosis" | "attribution",
  language = "zh-CN"
) {
  const key = "diagnose.diagnoser.llmExecution"
  const name = uiText(
    language,
    kind === "diagnosis"
      ? "diagnose.diagnoser.form.logic"
      : `${key}.attributionTitle`
  )
  const section = container.getByRole("region", { name, exact: true })
  const tabs = section.getByRole("tablist", { name, exact: true })
  const tab = (role: "user" | "system") =>
    tabs.getByRole("tab", {
      name: uiText(language, `${key}.${role}`),
      exact: true,
    })
  await expect(tabs.getByRole("tab")).toHaveCount(2)
  await expect(tab("user")).toHaveAttribute("aria-selected", "true")
  await expect(tab("system")).toBeVisible()
  return {
    tabs,
    user: tab("user"),
    system: tab("system"),
    panel: section.getByRole("tabpanel"),
    editor: section.locator(".cm-content[contenteditable=true]"),
    browse: section.getByRole("button", {
      name: uiText(language, "diagnose.diagnoser.form.browseTrace"),
    }),
  }
}

test("a manager saves LLM prompts, attribution and model settings", async ({
  page,
}, info) => {
  await prepareSpace(page, ["diagnosis.read", "diagnosis.manage"])
  await page.setViewportSize({ width: 1440, height: 960 })
  let saved: DiagnoserDTO | undefined
  await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
    const request = route.request()
    const { pathname } = new URL(request.url())
    if (pathname.endsWith("/trace-sample")) {
      const trace_id = "a".repeat(32)
      const test_input = { trace_id, spans: [{ name: "review" }] }
      const samples = [{ trace_id, test_input }]
      return route.fulfill({ json: { code: 0, data: { samples } } })
    }
    if (request.method() === "POST" && pathname.endsWith("/diagnosers")) {
      saved = { ...latencyRule, ...request.postDataJSON(), uuid: "new-llm" }
      return route.fulfill({ json: { code: 0, data: saved } })
    }
    const existing = {
      ...latencyRule,
      spec: latencyRule.spec,
    }
    const items = pathname.endsWith("/diagnosers")
      ? saved
        ? [existing, saved]
        : [existing]
      : []
    return route.fulfill({
      json: { code: 0, data: { items, total: items.length } },
    })
  })
  await page.goto(routeUrl)
  await page.getByRole("button", { name: "新建诊断器", exact: true }).click()
  const form = page.getByRole("dialog")
  await form.getByPlaceholder("例如：回答相关性").fill("回答规范")
  await form
    .getByPlaceholder("可选，简述诊断目的")
    .fill("检查回答是否符合表达规范。")
  const submit = form.getByRole("button", { name: "创建诊断器", exact: true })
  const diagnosis = await promptGroup(form, "diagnosis")
  await expect(diagnosis.browse).toBeVisible()
  await diagnosis.editor.fill("检查 {{trace_id}}")
  await diagnosis.system.click()
  await diagnosis.editor.fill("遵循给定的判定标准")

  const toggle = form.getByRole("switch", { name: "开启归因" })
  await expect(toggle).not.toBeChecked()
  await expect(submit).toBeEnabled()
  await toggle.check()
  await expect(submit).toBeDisabled()
  const attribution = await promptGroup(form, "attribution")
  const markdown =
    "## 任务\n\n依据指标给出分类。\n\n- 保留判定理由\n- 引用 `evidence`"
  await attribution.system.click()
  await attribution.editor.fill(markdown)
  await expect(submit).toBeDisabled()
  await attribution.user.click()
  await attribution.editor.fill("归纳问题原因")
  await attribution.editor.press("End")
  await attribution.browse.click()
  const picker = page.getByRole("dialog", { name: "查看轨迹结构" })
  await picker.getByText("name", { exact: true }).click()
  await expect(picker.locator("textarea")).toHaveValue(
    "spans[name:review].name"
  )
  await picker.getByRole("button", { name: "插入变量" }).click()
  await expect(picker).toBeHidden()
  await expect(attribution.editor).toBeFocused()
  const attributed = "归纳问题原因{{spans[name:review].name}}"
  await expect(attribution.editor).toHaveText(attributed)
  await expect(diagnosis.editor).toHaveText("遵循给定的判定标准")
  await toggle.uncheck()
  await expect(attribution.tabs).toBeHidden()
  await expect(attribution.editor).toBeHidden()
  await toggle.check()
  await expect(attribution.editor).toHaveText(attributed)
  await form.getByText("高级设置", { exact: true }).click()
  await form.getByRole("spinbutton", { name: "温度" }).fill("0.3")
  await form.getByRole("combobox", { name: "结论概率" }).selectOption("on")
  await submit.click()
  await expect(form).toBeHidden()
  expect(saved?.spec).toMatchObject({
    system_prompt: "遵循给定的判定标准",
    prompt: "检查 {{trace_id}}",
    classification_enabled: true,
    classification_user_prompt: attributed,
    classification_system_prompt: markdown,
    temperature: 0.3,
    logprobs: true,
  })
  await page.reload()
  await expect(page.getByRole("heading", { name: "回答规范" })).toBeVisible()
  await page.getByRole("heading", { name: "回答规范" }).click()
  const drawer = page.getByRole("dialog", { name: "回答规范" })
  await expect(drawer.getByText(/温度 0.3.*结论概率开启/)).toBeVisible()
  const detail = await promptGroup(drawer, "diagnosis")
  const cause = await promptGroup(drawer, "attribution")
  await expect(drawer.getByRole("tab")).toHaveCount(4)
  await expect(detail.panel).toHaveText("检查 {{trace_id}}")
  await expect(cause.panel).toHaveText(attributed)
  await detail.system.click()
  await expect(detail.panel).toHaveText("遵循给定的判定标准")
  await expect(cause.panel).toHaveText(attributed)
  await cause.system.click()
  await expect(cause.panel.getByRole("heading", { name: "任务" })).toBeVisible()
  await expect(cause.panel.getByRole("listitem")).toHaveCount(2)
  await page.emulateMedia({ colorScheme: "dark" })
  await expect(page.locator("html")).toHaveClass(/dark/)
  await drawer.screenshot({
    path: info.outputPath("diagnoser-prompt-details.png"),
  })
  await page.setViewportSize({ width: 390, height: 844 })
  await cause.user.scrollIntoViewIfNeeded()
  await expect(cause.user).toBeInViewport()
  expect(
    await drawer.evaluate((node) => node.scrollWidth <= node.clientWidth + 1)
  ).toBe(true)

  // Older custom definitions can contain only the user prompt.
  expect(saved).toBeDefined()
  saved = { ...saved!, spec: { prompt: "历史诊断要求" } }
  await page.reload()
  await expect(drawer.getByRole("tab")).toHaveCount(2)
  await expect(cause.tabs).toBeHidden()
  await expect(detail.panel).toHaveText("历史诊断要求")
  await detail.system.click()
  await expect(detail.panel).toHaveText("未配置此 Prompt")
})

for (const language of ["en-US", "ja-JP"]) {
  test(`LLM prompt tabs and model settings fit the drawer in ${language}`, async ({
    page,
  }) => {
    await prepareSpace(page, ["diagnosis.read"], { language })
    const item: DiagnoserDTO = {
      ...latencyRule,
      uuid: "llm-detail",
      name: "Quality",
      description: "",
      type: "custom",
      mode: "llm",
      spec: {
        prompt: "Review {{trace_id}}",
        classification_enabled: true,
        classification_user_prompt: "Explain",
        temperature: 0.1,
        enable_thinking: null,
      },
    }
    await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
      const items = new URL(route.request().url()).pathname.endsWith(
        "/diagnosers"
      )
        ? [item]
        : []
      return route.fulfill({
        json: { code: 0, data: { items, total: items.length } },
      })
    })
    await page.goto(routeUrl)
    await page.getByRole("heading", { name: item.name, exact: true }).click()
    const drawer = page.getByRole("dialog", { name: item.name })
    const detail = await promptGroup(drawer, "diagnosis", language)
    const cause = await promptGroup(drawer, "attribution", language)
    await expect(detail.panel).toHaveText("Review {{trace_id}}")
    await expect(cause.panel).toHaveText("Explain")
    const tabs = drawer.getByRole("tab")
    const summary = drawer.getByText(
      uiText(language, "diagnose.diagnoser.llmExecution.logprobs")
    )
    await expect(tabs).toHaveCount(4)
    await expect(summary).toBeVisible()
    for (const width of [1024, 375]) {
      await page.setViewportSize({ width, height: 844 })
      // A visible button or badge can still paint its text outside its bounds.
      await expect
        .poll(() =>
          tabs.or(summary).evaluateAll((nodes) =>
            nodes
              .filter((node) => {
                const box = node.getBoundingClientRect()
                const range = document.createRange()
                range.selectNodeContents(node)
                return [...range.getClientRects()].some(
                  (rect) =>
                    rect.left < Math.max(0, box.left) - 1 ||
                    rect.right > Math.min(innerWidth, box.right) + 1 ||
                    rect.top < box.top - 1 ||
                    rect.bottom > box.bottom + 1
                )
              })
              .map((node) => node.textContent)
          )
        )
        .toEqual([])
    }
  })
}

test("a personal-space preset exposes its active rule details on a narrow screen", async ({
  page,
}, info) => {
  await prepareSpace(page, ["diagnosis.read"])
  const diagnoseRequests: { method: string; url: URL }[] = []
  await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
    const request = route.request()
    const url = new URL(request.url())
    diagnoseRequests.push({ method: request.method(), url })
    const items = url.pathname.endsWith("/diagnosers") ? [latencyRule] : []
    return route.fulfill({
      json: {
        code: 0,
        message: "success",
        data: { items, total: items.length },
      },
    })
  })

  await page.goto(routeUrl)
  await expect(page.getByText(latencyRule.name, { exact: true })).toBeVisible()
  const view = page.getByRole("button", { name: "查看详情", exact: true })
  await expect(view).toBeVisible()
  await page.screenshot({
    path: info.outputPath("personal-preset-list.png"),
    animations: "disabled",
  })
  await view.click()

  const drawer = page.getByRole("dialog", { name: latencyRule.name })
  await expect(drawer.getByText("规则版本", { exact: true })).toBeVisible()
  await expect(
    drawer.getByText(latencyRule.version, { exact: true })
  ).toBeVisible()
  await expect(drawer.getByRole("heading", { name: "诊断逻辑" })).toBeVisible()
  await expect(drawer.getByText(/缺少有效耗时时跳过/)).toBeVisible()
  await expect(drawer.getByText("耗时预算", { exact: true })).toBeVisible()
  await expect(drawer.getByText(/12[,，]?345\s*(?:毫秒|ms)/i)).toBeVisible()
  await expect(drawer.getByRole("heading", { name: "判定材料" })).toBeVisible()
  await expect(
    drawer.getByText("outcome.total_latency_ms", { exact: true })
  ).toBeVisible()
  await expect(drawer.getByText(/给出最终输出的耗时/)).toBeVisible()
  await expect(drawer.getByRole("heading", { name: "诊断指标" })).toBeVisible()
  await expect(
    drawer.getByText("latency_decomposition", { exact: true })
  ).toBeVisible()
  expect(
    await drawer.evaluate((node) => node.scrollWidth <= node.clientWidth + 1)
  ).toBe(true)
  await page.screenshot({
    path: info.outputPath("personal-preset-details.png"),
    animations: "disabled",
  })
  await drawer
    .getByRole("button", { name: uiText("zh-CN", "common.close") })
    .click()
  await expect(drawer).toHaveCount(0)
  await expect(view).toBeVisible()
  expect(
    diagnoseRequests.some(
      ({ url }) =>
        url.pathname.endsWith("/diagnosers") &&
        url.searchParams.get("agent_uuid") === latencyRule.agent_uuid
    )
  ).toBe(true)
  expect(diagnoseRequests.every(({ method }) => method === "GET")).toBe(true)
})

test("a personal-space manager can restore a threshold and copy its rule", async ({
  page,
}, info) => {
  await prepareSpace(page, ["diagnosis.read", "diagnosis.manage"])
  let preset = structuredClone(latencyRule)
  let copy: DiagnoserDTO | undefined
  const writes: { method: string; agent: string | null; body: unknown }[] = []
  await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
    const request = route.request()
    const method = request.method()
    const url = new URL(request.url())
    if (method === "PATCH") {
      const body = request.postDataJSON()
      writes.push({ method, agent: url.searchParams.get("agent_uuid"), body })
      preset = { ...preset, spec: { ...preset.spec } }
      if (body.spec.latency_budget_ms === null)
        delete preset.spec.latency_budget_ms
      else preset.spec.latency_budget_ms = body.spec.latency_budget_ms
      return route.fulfill({ json: { code: 0, data: preset } })
    }
    if (method === "POST" && url.pathname.endsWith("/copy")) {
      const body = request.postDataJSON()
      writes.push({ method, agent: url.searchParams.get("agent_uuid"), body })
      copy = {
        ...preset,
        uuid: "custom-latency-rule",
        type: "custom",
        name: body.name,
        spec: {
          ...preset.spec,
          builtin_rule_source: { key: "total_latency", version: "3.0.0" },
        },
      }
      return route.fulfill({ json: { code: 0, data: copy } })
    }
    const items = url.pathname.endsWith("/diagnosers")
      ? copy
        ? [preset, copy]
        : [preset]
      : []
    return route.fulfill({
      json: { code: 0, data: { items, total: items.length } },
    })
  })

  await page.goto(routeUrl)
  const create = page.getByRole("button", { name: "新建诊断器", exact: true })
  await expect(create).toBeEnabled()
  await page.getByRole("button", { name: "查看详情", exact: true }).click()
  const presetDrawer = page.getByRole("dialog", {
    name: preset.name,
    exact: true,
  })
  await presetDrawer.getByRole("button", { name: "编辑阈值" }).click()
  const settings = page.getByRole("dialog", { name: "编辑阈值" })
  await settings.getByRole("button", { name: "恢复默认" }).click()
  await settings.getByRole("button", { name: "保存", exact: true }).click()
  await expect(
    presetDrawer.getByText("未设置预算，仅记录实测耗时")
  ).toBeVisible()
  await presetDrawer.getByRole("button", { name: "编辑阈值" }).click()
  await settings.getByRole("spinbutton", { name: /耗时预算/ }).fill("2500")
  await page.screenshot({
    path: info.outputPath("personal-preset-threshold.png"),
    animations: "disabled",
  })
  await settings.getByRole("button", { name: "保存", exact: true }).click()
  await expect(presetDrawer.getByText("2,500 毫秒")).toBeVisible()
  await presetDrawer.getByRole("button", { name: "复制为自定义" }).click()
  const copyDialog = page.getByRole("dialog", { name: "复制为自定义" })
  const copyName = "我的耗时诊断"
  await copyDialog.getByRole("textbox", { name: "名称" }).fill(copyName)
  await copyDialog
    .getByRole("button", { name: "复制为自定义", exact: true })
    .click()
  const copyDrawer = page.getByRole("dialog", { name: copyName, exact: true })
  await expect(copyDrawer.getByText("2,500 毫秒")).toBeVisible()
  await expect(
    copyDrawer.getByText("outcome.total_latency_ms", { exact: true })
  ).toBeVisible()
  await expect(
    copyDrawer.getByRole("button", { name: "编辑配置", exact: true })
  ).toBeVisible()
  await expect(
    copyDrawer.getByRole("button", { name: "编写 Python 规则" })
  ).toBeVisible()
  await page.screenshot({
    path: info.outputPath("personal-preset-copy.png"),
    animations: "disabled",
  })
  expect(writes).toEqual([
    {
      method: "PATCH",
      agent: "agent",
      body: { spec: { latency_budget_ms: null } },
    },
    {
      method: "PATCH",
      agent: "agent",
      body: { spec: { latency_budget_ms: 2500 } },
    },
    { method: "POST", agent: "agent", body: { name: copyName } },
  ])
})

for (const mode of ["llm", "rule"] as const) {
  for (const reopen of [false, true]) {
    test(`late ${mode} save refreshes the list and preserves ${reopen ? "a reopened editor" : "another editor"}`, async ({
      page,
    }, info) => {
      const itemA: DiagnoserDTO = {
        ...latencyRule,
        uuid: "diagnoser-a",
        name: "Diagnoser A",
        description: "Original A",
        type: "custom",
        mode,
        spec: {
          category: "outcome",
          scenario: "common",
          ...(mode === "llm"
            ? { prompt: "Evaluate the outcome." }
            : { code: "def diagnose(data):\n    return []" }),
        },
      }
      const itemB = {
        ...itemA,
        uuid: "diagnoser-b",
        name: "Diagnoser B",
        description: "Original B",
      }
      const items = [itemA, itemB]
      const saveGate = Promise.withResolvers<void>()
      const writes: string[] = []
      const locale = "en-US"
      const text = (key: string) => uiText(locale, key)
      await prepareSpace(page, ["diagnosis.read", "diagnosis.manage"], {
        language: locale,
      })
      await page.setViewportSize({ width: 1440, height: 1000 })
      await page.route(
        "**/api/v1/spaces/space-a/diagnose/**",
        async (route) => {
          const request = route.request()
          const { pathname } = new URL(request.url())
          const ok = (data: unknown) =>
            route.fulfill({ json: { code: 0, message: "success", data } })
          if (request.method() === "PATCH") {
            const item = items.find((item) =>
              pathname.endsWith(`/${item.uuid}`)
            )
            if (!item) return route.fulfill({ status: 404 })
            writes.push(item.uuid)
            if (writes.length === 1) await saveGate.promise
            item.description = request.postDataJSON().description
            return ok(item)
          }
          if (pathname.endsWith("/diagnosers"))
            return ok({ items, total: items.length })
          if (pathname.endsWith("/trace-sample")) return ok({ samples: [] })
          return ok({ items: [], total: 0 })
        }
      )

      const dialog = page.getByRole("dialog", {
        name: text("diagnose.diagnoser.form.editTitle"),
      })
      const description = dialog.getByPlaceholder(
        text("diagnose.diagnoser.llm.descriptionPlaceholder")
      )
      const save = dialog.getByRole("button", {
        name: text("common.save"),
        exact: true,
      })
      const close = dialog.getByRole("button", {
        name: text("common.close"),
        exact: true,
      })

      const edit = async (item: DiagnoserDTO) => {
        await page
          .getByRole("heading", { name: item.name, exact: true })
          .locator("..")
          .getByRole("button")
          .click()
        await page
          .getByRole("menuitem", { name: text("common.edit"), exact: true })
          .click()
        await expect(description).toHaveValue(item.description)
      }
      const savedDescription = "Saved A from the first opening"
      const draft = "Draft from the current opening"
      const currentItem = reopen ? itemA : itemB

      await page.goto(routeUrl)
      try {
        await edit(itemA)
        await description.fill(savedDescription)
        await save.click()
        await expect.poll(() => writes.slice()).toEqual([itemA.uuid])
        await close.click()
        await expect(dialog).toBeHidden()
        await edit(currentItem)
        await description.fill(draft)
      } finally {
        saveGate.resolve()
      }

      await expect(
        page.getByText(savedDescription, { exact: true })
      ).toBeVisible()
      if (!reopen) {
        await page.screenshot({
          path: info.outputPath(`late-${mode}-save.png`),
          animations: "disabled",
        })
      }
      await expect(dialog).toBeVisible()
      await expect(description).toHaveValue(draft)
      await save.click()
      await expect(dialog).toBeHidden()
      await expect(
        page.getByText(draft, { exact: true }).and(page.locator("p"))
      ).toBeVisible()
      expect(writes).toEqual([itemA.uuid, currentItem.uuid])
    })
  }
}

const jobRoute = "/diagnose-jobs?spaceId=space-a&agent=Codex&agent_uuid=agent"
const schedule: JobDTO = {
  uuid: "built-in-schedule",
  space_uuid: "space-a",
  agent_uuid: "agent",
  name: "Scheduled diagnosis",
  description: "",
  trigger_type: "schedule",
  schedule_cron: "0 * * * *",
  status: "enabled",
  dataset_uuid: "fixture-dataset",
  diagnoser_uuids: [],
  spec: { managed_by: "aivision.personal_diagnosis" },
  creator: "AI Vision",
  modifier: "AI Vision",
  gmt_create: now,
  gmt_modified: now,
}

function mockJobs(page: Page, response: () => JobDTO[] | Promise<JobDTO[]>) {
  return page.route("**/api/v1/spaces/space-a/diagnose/**", async (route) => {
    const path = new URL(route.request().url()).pathname
    const items = path.endsWith("/jobs") ? await response() : []
    return route.fulfill({
      json: { code: 0, data: { items, total: items.length } },
    })
  })
}

for (const language of ["zh-CN", "en-US", "ja-JP"]) {
  test(`an empty personal diagnosis list makes no schedule promise in ${language}`, async ({
    page,
  }, info) => {
    await prepareSpace(page, ["diagnosis.read"], { language })
    await mockJobs(page, () => [])
    await page.goto(jobRoute)
    const empty = page.getByText(
      uiText(language, "diagnose.job.personalEmptyHint")
    )
    await expect(empty).toBeVisible()
    await expect(
      page.getByText(uiText(language, "diagnose.job.personalScheduleHint"))
    ).toHaveCount(0)
    await expect(
      page.getByRole("button", {
        name: uiText(language, "diagnose.job.createCta"),
      })
    ).toBeDisabled()
    await page.screenshot({
      path: info.outputPath("personal-diagnosis-empty.png"),
      animations: "disabled",
    })
  })
}

test("the personal schedule notice follows an enabled managed job across result-page changes", async ({
  page,
}, info) => {
  await prepareSpace(page, ["diagnosis.read"])
  let finishJobs!: (jobs: JobDTO[]) => void
  const pending = new Promise<JobDTO[]>((resolve) => {
    finishJobs = resolve
  })
  let jobs: JobDTO[] | Promise<JobDTO[]> = pending
  await mockJobs(page, () => jobs)
  const requested = page.waitForRequest(
    "**/api/v1/spaces/space-a/diagnose/jobs?**"
  )
  await page.goto(jobRoute)
  await requested
  const hint = page.getByText(
    uiText("zh-CN", "diagnose.job.personalScheduleHint")
  )
  await expect(hint).toHaveCount(0)
  await expect(
    page.getByText(uiText("zh-CN", "diagnose.job.personalEmptyHint"))
  ).toHaveCount(0)
  // Give the enabled platform job its own page, after unscheduled jobs.
  const manualJobs = Array.from({ length: 20 }, (_, index) => ({
    ...schedule,
    uuid: `manual-${index}`,
    name: `Run manually ${index}`,
    trigger_type: "manual" as const,
    schedule_cron: null,
    spec: {},
  }))
  finishJobs([...manualJobs, schedule])
  await expect(hint).toBeVisible()
  await expect(page.getByText(schedule.name, { exact: true })).toHaveCount(0)
  await page.getByRole("link", { name: "2", exact: true }).click()
  await expect(page.getByText(schedule.name, { exact: true })).toBeVisible()
  await expect(hint).toBeVisible()
  await page
    .getByPlaceholder(uiText("zh-CN", "diagnose.job.searchPlaceholder"))
    .fill("no match")
  await expect(
    page.getByText(uiText("zh-CN", "diagnose.job.noMatch"))
  ).toBeVisible()
  await expect(hint).toBeVisible()
  await page.screenshot({
    path: info.outputPath("personal-diagnosis-active.png"),
    animations: "disabled",
  })

  jobs = [
    { ...schedule, status: "disabled" },
    { ...schedule, uuid: "custom-schedule", name: "Custom schedule", spec: {} },
  ]
  await page.reload()
  await expect(page.getByText(schedule.name, { exact: true })).toBeVisible()
  await expect(hint).toHaveCount(0)
})

test("a Team schedule has no personal notice and keeps its job management action", async ({
  page,
}) => {
  await prepareSpace(page, ["diagnosis.read", "diagnosis.job.manage"], {
    type: 2,
  })
  await mockJobs(page, () => [schedule])
  await page.goto(jobRoute)
  await expect(page.getByText(schedule.name, { exact: true })).toBeVisible()
  await expect(
    page.getByText(uiText("zh-CN", "diagnose.job.personalScheduleHint"))
  ).toHaveCount(0)
  await expect(
    page.getByRole("button", {
      name: uiText("zh-CN", "diagnose.job.createCta"),
    })
  ).toBeEnabled()
})
