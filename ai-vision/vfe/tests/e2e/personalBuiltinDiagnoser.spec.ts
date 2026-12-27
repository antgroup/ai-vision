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
  { language = "zh-CN", type = 1, hasAgent = true, role = 1 } = {}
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
              owner_uuid: role === 1 ? "reviewer" : "owner",
              is_owner: role === 1,
              can_manage_admins: false,
              can_transfer_ownership: false,
              member_count: 1,
              agent_count: hasAgent ? 1 : 0,
              status: 1,
              gmt_create: now,
              role,
              permissions,
              collaboration_enabled: type === 2,
            },
          ],
        },
      },
    })
  )
  if (!hasAgent) {
    await page.route("**/api/v2/spaces/space-a/agents", (route) =>
      route.fulfill({
        json: { code: 0, data: { agents: [], agent_types: [] } },
      })
    )
  }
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
  await form.getByRole("button", { name: "选择第一级分类" }).click()
  await page.getByRole("option", { name: "系统性能", exact: true }).click()
  const diagnosis = await promptGroup(form, "diagnosis")
  await expect(diagnosis.browse).toBeVisible()
  await diagnosis.editor.fill("检查 {{trace_id}}")
  await diagnosis.system.click()
  await diagnosis.editor.fill("遵循给定的判定标准")

  const toggle = form.getByRole("switch", { name: "开启归因" })
  await expect(toggle).not.toBeChecked()
  await expect(submit).toBeEnabled()
  for (const placeholder of ["例如：quality", "说明该指标判断的内容"]) {
    const field = form.getByPlaceholder(placeholder)
    const initial = await field.inputValue()
    await field.fill("测".repeat(513))
    await expect(field).toHaveAttribute("aria-invalid", "true")
    await expect(form.getByText("最多输入 512 个字符")).toBeVisible()
    await expect(submit).toBeDisabled()
    await field.fill("测".repeat(512))
    await expect(submit).toBeEnabled()
    await field.fill(initial)
  }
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
    category_path: ["system"],
    status: "调试中",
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

test("a business space without an agent directs managers to Agent Access in the same space", async ({
  page,
}, info) => {
  await prepareSpace(
    page,
    ["diagnosis.read", "diagnosis.manage", "agent.manage"],
    {
      type: 2,
      hasAgent: false,
    }
  )
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/diagnosers?spaceId=space-a")
  const create = page.getByRole("button", {
    name: uiText("zh-CN", "diagnose.diagnoser.create"),
  })
  const hint = uiText("zh-CN", "diagnose.diagnoser.connectAgent")
  await expect(create).toBeDisabled()
  await expect(page.getByText(hint)).toBeVisible()
  await expect(
    page.getByText(uiText("zh-CN", "diagnose.diagnoser.emptyNoMatch"))
  ).toHaveCount(0)
  await create.locator("..").hover()
  await expect(page.getByRole("tooltip")).toHaveText(hint)
  const access = page.getByRole("link", {
    name: uiText("zh-CN", "error.openAgentAccess"),
  })
  await expect(access).toHaveAttribute("href", "/access?spaceId=space-a")
  await page.screenshot({
    path: info.outputPath("diagnosers-no-agent.png"),
    animations: "disabled",
  })
  await access.click()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/access" &&
      url.searchParams.get("spaceId") === "space-a"
  )
})

for (const hasAgent of [true, false]) {
  test(`read-only members see the permission requirement ${hasAgent ? "with" : "without"} an agent`, async ({
    page,
  }, info) => {
    await prepareSpace(page, ["diagnosis.read", "agent.read"], {
      type: 2,
      role: 3,
      hasAgent,
    })
    await mockJobs(page, () => [])
    await page.goto(hasAgent ? routeUrl : "/diagnosers?spaceId=space-a")
    if (!hasAgent) {
      await expect(
        page.getByText(
          uiText("zh-CN", "diagnose.diagnoser.askAdminToConnectAgent")
        )
      ).toBeVisible()
      await expect(
        page.getByRole("link", {
          name: uiText("zh-CN", "error.openAgentAccess"),
        })
      ).toHaveCount(0)
    }
    const create = page.getByRole("button", {
      name: uiText("zh-CN", "diagnose.diagnoser.create"),
    })
    await expect(create).toBeDisabled()
    await create.locator("..").focus()
    await expect(page.getByRole("tooltip")).toHaveText(
      uiText("zh-CN", "diagnose.diagnoser.createPermissionDenied")
    )
    if (!hasAgent)
      await page.screenshot({
        path: info.outputPath("read-only-no-agent.png"),
        animations: "disabled",
      })
  })
}

function cardStatus(page: Page, name: string) {
  return page.getByRole("button", { name: "修改状态 · " + name, exact: true })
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
  await expect(
    page.getByRole("button", { name: latencyRule.name + "的操作" })
  ).toHaveCount(0)
  await expect(cardStatus(page, latencyRule.name)).toHaveCount(0)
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

test("a manager can configure a preset and open a previously saved rule copy", async ({
  page,
}, info) => {
  await prepareSpace(page, ["diagnosis.read", "diagnosis.manage"])
  let preset = structuredClone(latencyRule)
  const copyName = "我的耗时诊断"
  const copy: DiagnoserDTO = {
    ...structuredClone(preset),
    uuid: "legacy-custom-latency",
    type: "custom",
    name: copyName,
    spec: {
      ...preset.spec,
      latency_budget_ms: 2500,
      builtin_rule_source: { key: "total_latency", version: "3.0.0" },
    },
  }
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
    const items = url.pathname.endsWith("/diagnosers") ? [preset, copy] : []
    return route.fulfill({
      json: { code: 0, data: { items, total: items.length } },
    })
  })

  await page.goto(routeUrl)
  const create = page.getByRole("button", { name: "新建诊断器", exact: true })
  await expect(create).toBeEnabled()
  await expect(cardStatus(page, preset.name)).toBeEnabled()
  await expect(
    page.getByRole("button", { name: preset.name + "的操作" })
  ).toHaveCount(0)
  await page.getByRole("heading", { name: preset.name, exact: true }).click()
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
  await expect(presetDrawer.getByRole("button", { name: /复制/ })).toHaveCount(
    0
  )
  await presetDrawer
    .getByRole("button", { name: uiText("zh-CN", "common.close") })
    .click()
  await page.getByRole("heading", { name: copyName, exact: true }).click()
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
  ).toHaveCount(0)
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

test("deletion reconfirms new references and newly disabled jobs", async ({
  page,
}, info) => {
  await prepareSpace(
    page,
    ["diagnosis.read", "diagnosis.manage", "diagnosis.job.manage"],
    { type: 2 }
  )
  const custom = {
    ...latencyRule,
    uuid: "custom-rule",
    type: "custom",
    name: "Custom rule",
  }
  const jobs = ["First job", "Second job"].map((name, index) => ({
    ...schedule,
    uuid: `job-${index}`,
    name,
    spec: {},
    diagnoser_uuids: index ? [custom.uuid] : [custom.uuid, "other"],
  }))
  const writes: {
    method: string
    path: string
    scope: string | null
    unbind: string | null
    body: unknown
  }[] = []
  await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
    const method = route.request().method()
    const url = new URL(route.request().url())
    if (method !== "GET") {
      writes.push({
        method,
        path: url.pathname,
        scope: url.searchParams.get("agent_uuid"),
        unbind: url.searchParams.get("unbind_jobs"),
        body: route.request().postDataJSON(),
      })
      // Each conflict introduces one more referencing job.
      if (writes.length < 3)
        return route.fulfill({
          status: 409,
          json: { code: 4090, message: "Diagnoser is referenced" },
        })
      return route.fulfill({ json: { code: 0, data: null } })
    }
    let items: unknown[] = []
    if (url.pathname.endsWith("/diagnosers") && writes.length < 3)
      items = [custom]
    if (url.pathname.endsWith("/jobs") && writes.length < 3)
      items = jobs.slice(0, writes.length)
    return route.fulfill({
      json: { code: 0, data: { items, total: items.length } },
    })
  })

  await page.goto(routeUrl)
  await page
    .getByRole("heading", { name: custom.name })
    .locator("..")
    .getByRole("button")
    .click()
  await page
    .getByRole("menuitem", { name: uiText("zh-CN", "common.delete") })
    .click()
  const dialog = page.getByRole("alertdialog")
  const confirm = dialog.getByRole("button", {
    name: uiText("zh-CN", "diagnose.diagnoser.confirmDelete"),
  })
  await confirm.click()
  await expect(dialog).toContainText(jobs[0].name)
  await expect(dialog).not.toContainText(jobs[1].name)
  const warning = uiText(
    "zh-CN",
    "diagnose.diagnoser.deleteJobsAutoDisable"
  ).replace("{{jobs}}", jobs[1].name)
  await expect(dialog).not.toContainText(warning)
  const request = {
    method: "DELETE",
    path: "/api/v1/spaces/space-a/diagnose/diagnosers/custom-rule",
    scope: "agent",
  }
  expect(writes).toEqual([{ ...request, unbind: null, body: null }])
  await confirm.click()
  await expect(dialog).toContainText(jobs[0].name)
  await expect(dialog).toContainText(warning)
  await expect(confirm).toBeEnabled()
  expect(writes).toHaveLength(2)
  await page.screenshot({
    path: info.outputPath("reconfirm-affected-jobs.png"),
    animations: "disabled",
  })
  await confirm.click()
  await expect(dialog).toHaveCount(0)
  await expect(page.getByRole("heading", { name: custom.name })).toHaveCount(0)
  expect(writes).toEqual([
    { ...request, unbind: null, body: null },
    {
      ...request,
      unbind: "true",
      body: { confirmed_jobs: { "job-0": "unbind" } },
    },
    {
      ...request,
      unbind: "true",
      body: { confirmed_jobs: { "job-0": "unbind", "job-1": "disable" } },
    },
  ])
})

function mockJobs(page: Page, response: () => JobDTO[] | Promise<JobDTO[]>) {
  return page.route("**/api/v1/spaces/space-a/diagnose/**", async (route) => {
    const path = new URL(route.request().url()).pathname
    const items = path.endsWith("/jobs") ? await response() : []
    return route.fulfill({
      json: { code: 0, data: { items, total: items.length } },
    })
  })
}

function personalRunHint(language: string) {
  return uiText(language, "diagnose.job.personalRunHint")
    .replace("{{action}}", uiText(language, "diagnose.quick.open"))
    .replace("{{run}}", uiText(language, "diagnose.quick.run"))
}

test("personal jobs only suggest a one-off run when SigNoz is available", async ({
  page,
}, info) => {
  await prepareSpace(page, ["diagnosis.read", "diagnosis.execute"])
  await page.setViewportSize({ width: 1440, height: 900 })
  await mockJobs(page, () => [schedule])
  const config =
    "**/api/v2/spaces/space-a/agent-products/Codex/datasource-config"
  let traceSources = ["langfuse"]
  await page.route(config, (route) =>
    route.fulfill({
      json: { code: 0, data: { traceSources, defaultSource: "langfuse" } },
    })
  )
  const loaded = page.waitForResponse(config)
  await page.goto(jobRoute)
  await (await loaded).finished()
  const runHint = page.getByText(personalRunHint("zh-CN"))
  const scheduleHint = page.getByText(
    uiText("zh-CN", "diagnose.job.personalScheduleHint")
  )
  await expect(scheduleHint).toBeVisible()
  await expect(runHint).toHaveCount(0)
  await page.screenshot({
    path: info.outputPath("langfuse-only.png"),
    animations: "disabled",
  })
  traceSources = ["langfuse", "signoz"]
  await page.reload()
  await expect(runHint).toBeVisible()
  await expect(scheduleHint).toBeVisible()
})

for (const language of ["zh-CN", "en-US", "ja-JP"]) {
  test(`an empty personal diagnosis list makes no schedule promise in ${language}`, async ({
    page,
  }, info) => {
    await prepareSpace(
      page,
      ["diagnosis.read", "diagnosis.manage", "diagnosis.execute"],
      { language }
    )
    await mockJobs(page, () => [])
    await page.goto(jobRoute)
    const empty = page.getByText(
      uiText(language, "diagnose.job.personalEmptyHint")
    )
    await expect(empty).toBeVisible()
    await expect(
      page.getByText(uiText(language, "diagnose.job.personalScheduleHint"))
    ).toHaveCount(0)
    const runHint = personalRunHint(language)
    await expect(page.getByText(runHint)).toBeVisible()
    const create = page.getByRole("button", {
      name: uiText(language, "diagnose.job.createCta"),
    })
    await expect(create).toBeDisabled()
    await create.locator("..").hover()
    await expect(page.getByRole("tooltip")).toHaveText(
      uiText(language, "diagnose.job.personalCreateDisabled")
    )
    await page.screenshot({
      path: info.outputPath("personal-diagnosis-empty.png"),
      animations: "disabled",
    })
  })
}

async function mockDiagnoserList(
  page: Page,
  status: () => number | Promise<number>,
  item: DiagnoserDTO = latencyRule
) {
  await mockJobs(page, () => [])
  await page.route(
    "**/api/v1/spaces/space-a/diagnose/diagnosers**",
    async (route) => {
      const code = await status()
      return code !== 200
        ? route.fulfill({
            status: code,
            json: { code: 5001, message: "internal upstream details" },
          })
        : route.fulfill({
            json: { code: 0, data: { items: [item], total: 1 } },
          })
    }
  )
}

test("the catalog and job picker find the same specialist by its translated or stored name", async ({
  page,
}) => {
  await prepareSpace(page, ["diagnosis.read", "diagnosis.job.manage"], {
    language: "en-US",
    type: 2,
  })
  const specialist: DiagnoserDTO = {
    ...latencyRule,
    uuid: "required-tool",
    version: "1.0.0",
    name: "必需工具执行",
    description:
      "只确认 Framework 轨迹中指定工具的成功终态。缺少可信成功结果时跳过。",
    spec: {
      category: "process",
      executor: "specialist_tool",
      builtin_key: "required_tool_execution",
      canonical_variant: "observed_tool_completion",
      specialist_policy: {
        kind: "required_tool_execution_v1",
        tool_name: "lookup",
      },
    },
  }
  await mockDiagnoserList(page, () => 200, specialist)
  await page.goto(routeUrl)
  const title = "Required tool execution"
  const card = page.getByRole("heading", { name: title })
  const search = page.getByRole("searchbox")
  await search.fill("missing")
  await expect(card).toHaveCount(0)
  await search.fill("  REQUIRED tool ")
  await expect(card).toBeVisible()
  await search.fill(specialist.name)
  await card.click()
  await expect(page).toHaveURL(new RegExp(`diagnoser=${specialist.uuid}`))

  await page.goto(`${jobRoute}&create=1`)
  const picker = page.getByRole("dialog")
  const filter = picker.getByPlaceholder(
    uiText("en-US", "diagnose.job.drawer.searchDiagnosers")
  )
  const check = picker.getByRole("checkbox", { name: title })
  await filter.fill(specialist.name)
  await check.click()
  await filter.fill(title)
  await expect(check).toBeChecked()
  const label = picker.getByText(title, { exact: true })
  await expect(label).toBeVisible()
  expect(await label.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(
    true
  )
})

test("a failed diagnoser list can be retried without showing an empty result", async ({
  page,
}) => {
  await prepareSpace(page, ["diagnosis.read"], { type: 2 })
  let unavailable = true
  await mockDiagnoserList(page, () => (unavailable ? 503 : 200))
  await page.goto(routeUrl)
  const error = page
    .getByRole("alert")
    .filter({ hasText: "诊断器列表加载失败" })
  await expect(error).toContainText("HTTP 503")
  await expect(page.getByText("internal upstream details")).toHaveCount(0)
  await expect(page.getByRole("navigation", { name: "分类目录" })).toHaveCount(
    0
  )
  await expect(page.getByText(/共 0 个诊断器|没有匹配的诊断器/)).toHaveCount(0)

  unavailable = false
  await error.getByRole("button", { name: "重试" }).click()
  await expect(
    page.getByRole("heading", { name: latencyRule.name })
  ).toBeVisible()
  await expect(page.getByText("共 1 个诊断器")).toBeVisible()
  await expect(error).toHaveCount(0)
})

const customLlm: DiagnoserDTO = {
  ...latencyRule,
  uuid: "custom-llm",
  name: "回答完整性检查",
  description: "检查多条问题是否都得到回答。",
  type: "custom",
  mode: "llm",
  spec: {
    category_path: ["回答质量"],
    model_connection_uuid: "model-1",
    prompt: "检查是否回应了用户的每个问题。",
    metrics: [{ name: "coverage", desc: "完整性" }],
  },
}

for (const [language, reconnectStatus] of [
  ["en-US", 200],
  ["ja-JP", 503],
] as const) {
  test(`offline diagnoser retry resumes on reconnect with HTTP ${reconnectStatus}`, async ({
    page,
    context,
  }, info) => {
    await prepareSpace(page, ["diagnosis.read"], { type: 2, language })
    await page.emulateMedia({
      colorScheme: reconnectStatus === 200 ? "dark" : "light",
    })
    let status = 503
    await mockDiagnoserList(page, () => status, customLlm)
    await page.goto(routeUrl)
    const retry = page.getByRole("button", {
      name: uiText(language, "common.retry"),
    })
    const waiting = page.getByRole("status").filter({
      hasText: uiText(language, "diagnose.diagnoser.waitingForNetwork"),
    })
    await expect(retry).toBeVisible()
    await context.setOffline(true)
    await page.waitForFunction(() => !navigator.onLine)
    await retry.click()
    await expect(waiting).toBeVisible()
    await expect(retry).toHaveCount(0)
    await expect(
      page.getByText(uiText(language, "diagnose.diagnoser.emptyNoMatch"))
    ).toHaveCount(0)
    await page.screenshot({ path: info.outputPath(`waiting-${language}.png`) })
    status = reconnectStatus
    await context.setOffline(false)
    if (status === 503) {
      await expect(retry).toBeVisible()
      await expect(page.getByRole("alert")).toContainText("HTTP 503")
      status = 200
      await retry.click()
    }
    await expect(
      page.getByRole("heading", { name: customLlm.name })
    ).toBeVisible()
    await expect(waiting).toHaveCount(0)
    await expect(retry).toHaveCount(0)
    await expect(page).toHaveURL(routeUrl)
  })
}

for (const listFailed of [true, false]) {
  test(`diagnoser retry restores jobs and models when the list ${listFailed ? "also failed" : "already loaded"}`, async ({
    page,
  }, info) => {
    await prepareSpace(
      page,
      [
        "diagnosis.read",
        "diagnosis.manage",
        "diagnosis.job.manage",
        "model_connection.read",
      ],
      { type: 2 }
    )
    if (listFailed) await page.setViewportSize({ width: 1440, height: 900 })
    const job = {
      ...schedule,
      name: "夜间巡检",
      spec: {},
      diagnoser_uuids: [customLlm.uuid],
    }
    const model = {
      uuid: "model-1",
      name: "测试模型连接",
      status: "available",
      api_key_configured: true,
    }
    let unavailable = true
    let listReads = 0
    await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
      const path = new URL(route.request().url()).pathname
      const list = path.endsWith("/diagnosers")
      if (list) listReads++
      if (unavailable && (!list || listFailed)) {
        return route.fulfill({
          status: 503,
          json: { code: 5001, message: "internal upstream details" },
        })
      }
      const items = list
        ? [customLlm]
        : path.endsWith("/jobs")
          ? [job]
          : [model]
      return route.fulfill({
        json: { code: 0, data: { items, total: items.length } },
      })
    })
    await page.goto(routeUrl)
    const error = page
      .getByRole("alert")
      .filter({ hasText: "诊断任务加载失败" })
    await expect(error).toContainText("模型连接加载失败")
    await expect(error).not.toContainText("internal upstream details")
    const actions = page
      .getByRole("heading", { name: customLlm.name })
      .locator("..")
      .getByRole("button")
    const remove = page.getByRole("menuitem", { name: "删除" })
    if (listFailed) {
      await expect(error).toContainText("诊断器列表加载失败")
    } else {
      await expect(page.getByText("模型信息不可用")).toBeVisible()
      await expect(page.getByText("未配置模型")).toHaveCount(0)
      await actions.click()
      await expect(page.getByRole("menu")).toBeVisible()
      await expect(remove).toHaveCount(0)
      await page.keyboard.press("Escape")
    }
    await page.screenshot({
      path: info.outputPath("failed-reads.png"),
      animations: "disabled",
    })
    const initialReads = listReads
    unavailable = false
    await error.getByRole("button", { name: "重试" }).click()
    await expect(error).toHaveCount(0)
    await expect(page.getByText(model.name)).toBeVisible()
    await actions.click()
    await remove.click()
    const dialog = page.getByRole("alertdialog")
    await expect(dialog).toContainText(
      uiText("zh-CN", "diagnose.diagnoser.deleteJobsAutoDisable").replace(
        "{{jobs}}",
        job.name
      )
    )
    expect(listReads).toBe(initialReads + Number(listFailed))
    await page.screenshot({
      path: info.outputPath("recovered-impact.png"),
      animations: "disabled",
    })
  })
}

async function refreshStaleDiagnosers(page: Page) {
  // Reconnect after the cache goes stale to refresh the same query key.
  await page.clock.fastForward(31_000)
  await page.context().setOffline(true)
  await page.waitForFunction(() => !navigator.onLine)
  await page.context().setOffline(false)
}

function trackDiagnoserResponses(page: Page) {
  const responses: number[] = []
  page.on("response", (response) => {
    if (new URL(response.url()).pathname.endsWith("/diagnose/diagnosers"))
      responses.push(response.status())
  })
  return responses
}

for (const denied of [403, 404]) {
  test(`leaving offline after HTTP ${denied} cannot restore cached diagnosers`, async ({
    page,
    context,
  }) => {
    await prepareSpace(page, ["diagnosis.read", "telemetry.trace.read"], {
      type: 2,
    })
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.clock.install()
    const responses = trackDiagnoserResponses(page)
    let status = 200
    await mockDiagnoserList(page, () => status, customLlm)
    await page.goto(routeUrl)
    const card = page.getByRole("heading", { name: customLlm.name })
    await expect(card).toBeVisible()

    status = denied
    const refresh = page.waitForResponse("**/diagnose/diagnosers?*")
    await refreshStaleDiagnosers(page)
    await (await refresh).finished()
    await context.setOffline(true)
    await page.waitForFunction(() => !navigator.onLine)
    await expect(card).toHaveCount(0)
    // Leave while a default automatic retry would be paused offline.
    await page.clock.fastForward(1_500)
    const traces = page.getByRole("link", { name: "Agent 轨迹", exact: true })
    await traces.click()
    await expect(page).toHaveURL(/\/trace\?/)
    // The URL can change before React unmounts the Diagnosers page.
    // Reconnecting during that gap would refetch the still-observed list.
    await expect(traces).toHaveAttribute("aria-current", "page")

    status = 503
    await context.setOffline(false)
    await page.waitForFunction(() => navigator.onLine)
    expect(responses).toEqual([200, denied])
    await page.goBack()
    await expect(page).toHaveURL(routeUrl)
    const error = page.getByRole("alert").filter({ hasText: "HTTP 503" })
    await expect(error).toBeVisible()
    expect(responses).toEqual([200, denied, 503, 503])
    await expect(card).toHaveCount(0)
    await expect(page.getByText("查看详情")).toHaveCount(0)
    await expect(page.getByRole("dialog")).toHaveCount(0)

    status = 200
    await error.getByRole("button", { name: "重试" }).click()
    await card.click()
    await expect(
      page.getByRole("dialog", { name: customLlm.name })
    ).toContainText(String(customLlm.spec.prompt))
    expect(responses).toEqual([200, denied, 503, 503, 200])
  })
}

for (const lateStatus of [403, 404, 503]) {
  test(`late HTTP ${lateStatus} after leaving Diagnosers ${lateStatus === 503 ? "preserves" : "clears"} cached results`, async ({
    page,
  }, info) => {
    await prepareSpace(page, ["diagnosis.read", "telemetry.trace.read"], {
      type: 2,
    })
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.clock.install()
    const pending = Promise.withResolvers<number>()
    let status: number | Promise<number> = 200
    const responses = trackDiagnoserResponses(page)
    await mockDiagnoserList(page, () => status, customLlm)
    await page.goto(routeUrl)
    const card = page.getByRole("heading", { name: customLlm.name })
    await expect(card).toBeVisible()

    status = pending.promise
    const refresh = page.waitForRequest("**/diagnose/diagnosers?*")
    await refreshStaleDiagnosers(page)
    const request = await refresh
    await page.getByRole("link", { name: "Agent 轨迹", exact: true }).click()
    await expect(page).toHaveURL(/\/trace\?/)
    await expect(card).toHaveCount(0)
    status = 503
    pending.resolve(lateStatus)
    const response = await request.response()
    expect(response?.status()).toBe(lateStatus)
    await response?.finished()

    await page.goBack()
    await expect(page).toHaveURL(routeUrl)
    await expect.poll(() => responses).toEqual([200, lateStatus, 503, 503])
    const error = page.getByRole("alert").filter({ hasText: "HTTP 503" })
    const retry = error.getByRole("button", { name: "重试" })
    await expect(retry).toBeEnabled()
    if (lateStatus === 503) {
      await expect(error).toContainText("显示上次结果")
      await expect(card).toBeVisible()
    } else {
      await expect(error).toContainText("诊断器列表加载失败")
      await expect(card).toHaveCount(0)
      await expect(page.getByText("查看详情")).toHaveCount(0)
      await expect(page.getByRole("dialog")).toHaveCount(0)
      await page.screenshot({ path: info.outputPath(`late-${lateStatus}.png`) })
      status = 200
      await retry.click()
      await expect(error).toHaveCount(0)
    }
    await card.click()
    await expect(
      page.getByRole("dialog", { name: customLlm.name })
    ).toContainText(String(customLlm.spec.prompt))
  })
}

for (const refreshStatus of [403, 404, 503]) {
  test(`cached diagnoser list and details after HTTP ${refreshStatus} refresh`, async ({
    page,
  }, info) => {
    await prepareSpace(page, ["diagnosis.read"], { type: 2 })
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.clock.install()
    const responses = trackDiagnoserResponses(page)
    let status = 200
    await mockDiagnoserList(page, () => status, customLlm)
    await page.goto(routeUrl)
    const search = page.getByRole("searchbox")
    await search.fill("完整性")
    const heading = page.getByRole("heading", { name: customLlm.name })
    await heading.click()
    const drawer = page.getByRole("dialog", { name: customLlm.name })
    await expect(drawer).toContainText(String(customLlm.spec.prompt))
    status = refreshStatus
    await refreshStaleDiagnosers(page)
    const error = page
      .getByRole("alert", { includeHidden: true })
      .filter({ hasText: /HTTP \d+/ })
    await expect(error).toContainText(`HTTP ${refreshStatus}`)
    expect(responses).toEqual(
      refreshStatus === 503 ? [200, 503, 503] : [200, refreshStatus]
    )
    if (refreshStatus === 503) {
      await expect(drawer).toBeVisible()
      await page.keyboard.press("Escape")
      await expect(heading).toBeVisible()
      await expect(search).toHaveValue("完整性")
      await expect(error).toContainText("显示上次结果")
    } else {
      await expect(drawer).toHaveCount(0)
      await expect(heading).toHaveCount(0)
      await expect(
        page.getByRole("navigation", { name: "分类目录" })
      ).toHaveCount(0)
      await expect(error).toContainText("诊断器列表加载失败")
      await page.screenshot({
        path: info.outputPath(`denied-${refreshStatus}.png`),
      })
      status = 503
      await error.getByRole("button", { name: "重试" }).click()
      await expect(error).toContainText("HTTP 503")
      await expect(heading).toHaveCount(0)
      await expect(drawer).toHaveCount(0)
    }
    status = 200
    await error.getByRole("button", { name: "重试" }).click()
    await expect(error).toHaveCount(0)
    if (refreshStatus !== 503) {
      await expect(drawer).toBeVisible()
      await page.keyboard.press("Escape")
    }
    await expect(heading).toBeVisible()
  })
}

test("Pi notices follow the returned diagnosers and jobs", async ({
  page,
}, info) => {
  await prepareSpace(page, ["diagnosis.read"])
  await page.setViewportSize({ width: 1440, height: 960 })
  await page.route("**/api/v2/spaces/space-a/agents", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          agents: [
            {
              uuid: "agent",
              agent_name: "Pi",
              agent_product: "Pi",
              runtime_type: "pi",
              category: "agent",
            },
          ],
          agent_types: [],
        },
      },
    })
  )
  let items = [latencyRule]
  await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
    const path = new URL(route.request().url()).pathname
    const rows = path.endsWith("/diagnosers")
      ? items
      : path.endsWith("/jobs")
        ? [schedule]
        : []
    return route.fulfill({
      json: { code: 0, data: { items: rows, total: rows.length } },
    })
  })
  await page.goto("/diagnosers?spaceId=space-a&agent=Pi&agent_uuid=agent")
  await expect(
    page.getByRole("heading", { name: latencyRule.name })
  ).toBeVisible()
  const noBuiltins = page.getByText(/暂未内置诊断器|暂无可见的平台内置诊断器/)
  await expect(noBuiltins).toHaveCount(0)
  await page.screenshot({
    path: info.outputPath("pi-builtins.png"),
    animations: "disabled",
  })
  items = [{ ...latencyRule, type: "custom", name: "Pi custom rule" }]
  await page.reload()
  await expect(
    page.getByRole("heading", { name: "Pi custom rule" })
  ).toBeVisible()
  await expect(noBuiltins).toHaveText("「Pi」当前暂无可见的平台内置诊断器。")
  await page.goto("/diagnose-jobs?spaceId=space-a&agent=Pi&agent_uuid=agent")
  await expect(page.getByText(schedule.name, { exact: true })).toBeVisible()
  await expect(
    page.getByText(uiText("zh-CN", "diagnose.job.personalScheduleHint"))
  ).toBeVisible()
  await expect(noBuiltins).toHaveCount(0)
})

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

test("diagnoser directory counts and navigates categories and combines filters", async ({
  page,
}, info) => {
  await prepareSpace(page, ["diagnosis.read"])
  await page.setViewportSize({ width: 1440, height: 960 })
  const fixtures = [
    {
      ...latencyRule,
      spec: {
        ...latencyRule.spec,
        category_path: ["回答质量", "响应时间"],
        status: "上线",
      },
    },
    {
      ...latencyRule,
      uuid: "rule-tests",
      name: "测试覆盖检查",
      type: "custom",
      spec: {
        category: "回答质量/验证",
        status: "调试中",
      },
    },
    {
      ...latencyRule,
      uuid: "rule-answer",
      name: "回答完整性检查",
      type: "custom",
      mode: "llm",
      spec: {
        category: "outcome",
        category_path: ["回答质量", "内容相关性"],
        status: "上线",
      },
    },
    {
      ...latencyRule,
      uuid: "rule-legacy",
      name: "历史规则",
      type: "custom",
      spec: {},
    },
  ]
  await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
    const items = new URL(route.request().url()).pathname.endsWith(
      "/diagnosers"
    )
      ? fixtures
      : []
    return route.fulfill({
      json: { code: 0, data: { items, total: items.length } },
    })
  })
  await page.goto(routeUrl)
  const directory = page.getByRole("navigation", { name: "分类目录" })
  const root = directory.getByRole("button", {
    name: "全部诊断器 4",
    exact: true,
  })
  await expect(root).toHaveAttribute("aria-current", "true")
  const outcome = directory.getByRole("button", {
    name: "回答质量 3",
    exact: true,
  })
  const view = page.getByRole("button", { name: "查看详情", exact: true })
  const statusFilter = page.getByRole("combobox", { name: "状态", exact: true })
  const sourceFilter = page.getByRole("combobox", { name: "来源", exact: true })
  const typeFilter = page.getByRole("combobox", { name: "类型", exact: true })
  await expect(statusFilter).toHaveText("状态：全部")
  await expect(sourceFilter).toHaveText("来源：全部")
  await expect(typeFilter).toHaveText("类型：全部")
  await expect(view).toHaveCount(4)
  await page.screenshot({
    path: info.outputPath("diagnoser-directory.png"),
    animations: "disabled",
  })
  await outcome.click()
  await expect(view).toHaveCount(3)
  const branch = outcome.locator("xpath=ancestor::li[1]")
  await branch
    .getByRole("button", { name: "内容相关性 1", exact: true })
    .click()
  await expect(view).toHaveCount(1)
  await expect(
    page.getByRole("heading", { name: "回答完整性检查" })
  ).toBeVisible()
  const search = page.getByRole("searchbox", { name: "搜索诊断器名称" })
  const list = page.locator("section").filter({ has: view })
  const expectCardGap = async () => {
    // The full toolbar may wrap below the search input.
    const bottom = await search
      .locator("..")
      .evaluate((element) => element.getBoundingClientRect().bottom)
    const top = await list
      .locator(":scope > *")
      .evaluate((element) => element.getBoundingClientRect().top)
    expect(Math.abs(top - bottom - 16)).toBeLessThanOrEqual(2)
  }
  await expectCardGap()
  await directory.getByRole("button", { name: "收起「回答质量」" }).click()
  await expect(
    branch.getByRole("button", { name: "内容相关性 1", exact: true })
  ).toHaveCount(0)
  await expect(view).toHaveCount(1)
  const listWidth = () => list.evaluate((element) => element.clientWidth)
  const openWidth = await listWidth()
  await page.getByRole("button", { name: "隐藏分类目录" }).click()
  await expect(directory).toBeHidden()
  await expect(view).toHaveCount(1)
  expect(await listWidth()).toBeGreaterThan(openWidth)
  await expectCardGap()
  await page.screenshot({
    path: info.outputPath("diagnoser-directory-hidden.png"),
    animations: "disabled",
  })
  await page.getByRole("button", { name: "显示分类目录" }).click()
  await expect(
    directory.getByRole("button", { name: "展开「回答质量」" })
  ).toBeVisible()
  await directory.getByRole("button", { name: "展开「回答质量」" }).click()
  await expect(
    branch.getByRole("button", { name: "内容相关性 1", exact: true })
  ).toHaveAttribute("aria-current", "true")
  await root.click()
  await expect(view).toHaveCount(4)
  await sourceFilter.click()
  await page.getByRole("option", { name: "自定义", exact: true }).click()
  await expect(sourceFilter).toHaveText("来源：自定义")
  await expect(root).toBeVisible()
  await expect(view).toHaveCount(3)
  await statusFilter.click()
  await page.getByRole("option", { name: "未知", exact: true }).click()
  await expect(statusFilter).toHaveText("状态：未知")
  await expect(page.getByRole("heading", { name: "历史规则" })).toBeVisible()
  await expect(view).toHaveCount(1)
  await outcome.click()
  await expect(outcome).toHaveAttribute("aria-current", "true")
  await expect(view).toHaveCount(0)
  await root.click()
  await expect(view).toHaveCount(1)
  await page.getByRole("button", { name: "清除筛选", exact: true }).click()
  await typeFilter.click()
  await page.getByRole("option", { name: "LLM", exact: true }).click()
  await expect(typeFilter).toHaveText("类型：LLM")
  await search.fill("完整")
  await expect(view).toHaveCount(1)
  await page.getByRole("button", { name: "清除筛选", exact: true }).click()
  await expect(view).toHaveCount(4)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.reload()
  await expect(
    directory.getByRole("button", { name: "展开「全部诊断器」" })
  ).toBeVisible()
  await directory.getByRole("button", { name: "展开「全部诊断器」" }).click()
  await outcome.click()
  await expect(view).toHaveCount(3)
  await page.getByRole("button", { name: "隐藏分类目录" }).click()
  await expect(directory).toBeHidden()
  await expect(view).toHaveCount(3)
  await page.getByRole("button", { name: "显示分类目录" }).click()
  await expect(outcome).toHaveAttribute("aria-current", "true")
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth
    )
  ).toBe(true)
})

test("a manager creates a nested category and reopens the saved diagnoser", async ({
  page,
}, info) => {
  await prepareSpace(page, ["diagnosis.read", "diagnosis.manage"])
  await page.setViewportSize({ width: 1440, height: 960 })
  let saved: DiagnoserDTO | undefined
  await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
    const request = route.request()
    if (
      request.method() === "POST" &&
      new URL(request.url()).pathname.endsWith("/diagnosers")
    ) {
      saved = { ...latencyRule, ...request.postDataJSON(), uuid: "new-llm" }
      return route.fulfill({ json: { code: 0, data: saved } })
    }
    const existing = {
      ...latencyRule,
      spec: { ...latencyRule.spec, category_path: ["回答质量", "响应时间"] },
    }
    const items = new URL(request.url()).pathname.endsWith("/diagnosers")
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
  await expect(submit).toBeDisabled()
  const status = form.getByRole("combobox", { name: "状态", exact: true })
  await expect(status).toHaveText("调试中")
  const trigger = (await status.boundingBox())!
  await status.click()
  const menu = page.getByRole("listbox")
  await expect(menu.getByRole("option")).toHaveText([
    "调试中",
    "已上线",
    "已下线",
  ])
  await expect(menu.getByRole("option", { selected: true })).toHaveText(
    "调试中"
  )
  for (const theme of ["dark", "light"] as const) {
    await page.emulateMedia({ colorScheme: theme })
    await expect(page.locator("html")).toHaveClass(new RegExp(theme))
    const box = (await menu.boundingBox())!
    expect(Math.abs(box.width - trigger.width)).toBeLessThan(2)
    await page.screenshot({
      path: info.outputPath(`diagnoser-status-${theme}.png`),
      clip: {
        x: trigger.x - 4,
        y: trigger.y - 30,
        width: trigger.width + 8,
        height: box.y + box.height - trigger.y + 34,
      },
      animations: "disabled",
    })
  }
  await page.keyboard.press("ArrowDown")
  await expect(menu.getByRole("option", { name: "已上线" })).toBeFocused()
  await page.keyboard.press("Enter")
  await expect(status).toHaveText("已上线")
  await page.emulateMedia({ colorScheme: "dark" })
  await form.getByRole("button", { name: "状态 说明" }).hover()
  await expect(page.getByRole("tooltip")).toHaveText(
    "仅作管理标记，不影响试跑、任务执行或调度。"
  )
  await form.getByPlaceholder("例如：回答相关性").hover()
  await expect(page.getByRole("tooltip")).toBeHidden()
  const category = form.getByRole("group", { name: "分类" })
  await category.getByRole("button", { name: "分类 说明" }).hover()
  const tip = page.getByRole("tooltip")
  await expect(tip).toHaveText(
    "点击分类名可更换分类，点击「＋」添加下级。要移除末级分类，点击它的名称。"
  )
  const bubble = (await page
    .locator('[data-slot="tooltip-content"]')
    .boundingBox())!
  const first = category.getByRole("button", { name: "选择第一级分类" })
  const button = (await first.boundingBox())!
  const top = Math.min(bubble.y, button.y) - 8
  const left = Math.min(bubble.x, button.x) - 8
  await page.screenshot({
    path: info.outputPath("diagnoser-category-help.png"),
    clip: {
      x: left,
      y: top,
      width:
        Math.max(bubble.x + bubble.width, button.x + button.width) - left + 8,
      height:
        Math.max(bubble.y + bubble.height, button.y + button.height) - top + 8,
    },
    animations: "disabled",
  })
  await first.click()
  await page.getByRole("option", { name: "回答质量", exact: true }).click()
  await category.getByRole("button", { name: "添加下级分类" }).click()
  await page.getByRole("option", { name: "响应时间", exact: true }).click()
  await category.getByRole("button", { name: "响应时间", exact: true }).click()
  const search = page.getByRole("combobox", { name: "搜索或输入分类名称" })
  await search.fill("表达规范")
  await page.getByRole("option", { name: "新建「表达规范」" }).click()
  const leaf = category.getByRole("button", { name: "表达规范", exact: true })
  await leaf.click()
  await page.getByRole("button", { name: "移除末级分类" }).click()
  await expect(leaf).toHaveCount(0)
  await expect(
    category.getByRole("button", { name: "回答质量", exact: true })
  ).toBeVisible()
  await category.getByRole("button", { name: "添加下级分类" }).click()
  await search.fill("表达规范")
  await page.getByRole("option", { name: "新建「表达规范」" }).click()
  await expect(leaf).toBeVisible()
  await page.emulateMedia({ colorScheme: "light" })
  await page.screenshot({
    path: info.outputPath("diagnoser-create.png"),
    animations: "disabled",
  })
  await submit.click()
  await expect(form).toBeHidden()
  expect(saved?.spec).toMatchObject({
    category_path: ["回答质量", "表达规范"],
    status: "上线",
  })
  await page.reload()
  await page.getByRole("button", { name: "表达规范 1", exact: true }).click()
  await expect(page.getByRole("heading", { name: "回答规范" })).toBeVisible()
  await page.getByRole("button", { name: "查看详情", exact: true }).click()
  const drawer = page.getByRole("dialog", { name: "回答规范" })
  await expect(drawer.getByText("检查回答是否符合表达规范。")).toBeVisible()
  await expect(drawer.getByText("new-llm")).toBeVisible()
})

for (const mode of ["rule", "llm"] as const) {
  async function prepareDraft(
    page: Page,
    name = "原诊断器",
    metricDesc = "质量"
  ) {
    await prepareSpace(page, ["diagnosis.read", "diagnosis.manage"])
    await page.setViewportSize({ width: 1440, height: 960 })
    const source: DiagnoserDTO = {
      ...latencyRule,
      name,
      uuid: "source",
      type: "custom",
      mode,
      spec: {
        status: "上线",
        category: "safety",
        category_path: ["On-call/Incident", "质量"],
        metrics: [{ name: "quality", desc: metricDesc }],
        ...(mode === "llm"
          ? {
              prompt: "Check {{trace_id}}",
              classification_enabled: true,
              classification_user_prompt: "Explain",
              model_connection_uuid: "model-a",
            }
          : { code: "def evaluate(trace): return {}", scenario: "legacy" }),
      },
    }
    const items = [source]
    const patches: unknown[] = []
    await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
      const req = route.request()
      const path = new URL(req.url()).pathname
      const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } })
      if (req.method() === "POST" && path.endsWith("/diagnosers")) {
        const copied = {
          ...source,
          ...req.postDataJSON(),
          uuid: "copy",
          creator: "editor-id",
          modifier: "editor-id",
        }
        items.push(copied)
        return ok(copied)
      }
      if (req.method() === "PATCH") {
        const target = items.find((item) => path.endsWith("/" + item.uuid))!
        expect(target).toBeDefined()
        const body = req.postDataJSON()
        patches.push(body)
        if (body.name === source.name)
          return route.fulfill({
            status: 409,
            json: { code: 409, message: "Name conflict" },
          })
        if (body.name) target.name = body.name
        Object.assign(target.spec, body.spec_patch)
        return ok(target)
      }
      return ok(
        path.endsWith("/diagnosers")
          ? { items, total: items.length }
          : { items: [], total: 0, samples: [] }
      )
    })
    await page.goto(routeUrl)
    const menu = async (name: string, action: string) => {
      await page
        .getByRole("heading", { name, exact: true })
        .locator("..")
        .getByRole("button")
        .click()
      await page.getByRole("menuitem", { name: action, exact: true }).click()
    }
    const dialog = page.getByRole("dialog")
    return { source, items, patches, menu, dialog }
  }

  test(`a status-only ${mode} edit preserves a concurrent rename of a whitespace-padded name`, async ({
    page,
  }) => {
    const { source, patches, menu, dialog } = await prepareDraft(
      page,
      " Alpha "
    )
    await menu("Alpha", "编辑")
    await expect(dialog.getByPlaceholder("例如：回答相关性")).toHaveValue(
      " Alpha "
    )
    source.name = "Beta"
    await dialog.getByRole("combobox", { name: "状态", exact: true }).click()
    await page.getByRole("option", { name: "已下线" }).click()
    await dialog.getByRole("button", { name: "保存", exact: true }).click()
    await expect(dialog).toBeHidden()
    expect(patches).toEqual([{ spec_patch: { status: "下线" } }])
    await expect(
      page.getByRole("heading", { name: "Beta", exact: true })
    ).toBeVisible()
  })

  if (mode === "llm") {
    test("an oversized legacy LLM metric permits a status change but blocks execution edits", async ({
      page,
    }) => {
      const { source, patches, menu, dialog } = await prepareDraft(
        page,
        "Legacy",
        "x".repeat(513)
      )
      await menu(source.name, "编辑")
      await dialog.getByRole("combobox", { name: "状态", exact: true }).click()
      await page.getByRole("option", { name: "已下线" }).click()
      const save = dialog.getByRole("button", { name: "保存", exact: true })
      const { editor } = await promptGroup(dialog, "diagnosis")
      await editor.fill("Changed")
      await expect(save).toBeDisabled()
      await editor.fill("Check {{trace_id}}")
      await save.click()
      await expect(dialog).toBeHidden()
      expect(patches).toEqual([{ spec_patch: { status: "下线" } }])
    })

    test("legacy LLM edits and copies carry the agent runtime for Codex prompts", async ({
      page,
    }) => {
      const { source, items, patches, menu, dialog } = await prepareDraft(page)
      const save = dialog.getByRole("button", { name: "保存", exact: true })
      await menu(source.name, "编辑")
      await dialog.getByRole("combobox", { name: "状态", exact: true }).click()
      await page.getByRole("option", { name: "已下线" }).click()
      await save.click()
      await expect(dialog).toBeHidden()
      expect(patches).toEqual([{ spec_patch: { status: "下线" } }])

      const expected = { prompt: "{{user_query}}", runtime_type: "codex" }
      for (const action of ["复制", "编辑"]) {
        await menu(source.name, action)
        const editor = dialog.locator(".cm-content").first()
        await editor.click()
        await page.keyboard.press("ControlOrMeta+a")
        await page.keyboard.insertText(expected.prompt)
        await expect(editor).toHaveText(expected.prompt)
        if (action === "复制") {
          await dialog
            .getByRole("button", { name: "创建诊断器", exact: true })
            .click()
          await expect(dialog).toBeHidden()
          expect(items[1].spec).toMatchObject(expected)
          expect(source.spec).not.toHaveProperty("runtime_type")
        } else {
          await save.click()
          await expect(dialog).toBeHidden()
          expect(patches.at(-1)).toEqual({ spec_patch: expected })
        }
      }
    })

    for (const [stage, role, field] of [
      ["diagnosis", "system", "system_prompt"],
      ["attribution", "system", "classification_system_prompt"],
      ["attribution", "user", "classification_user_prompt"],
    ] as const) {
      test(`editing only ${field} includes the missing agent runtime`, async ({
        page,
      }) => {
        const { source, patches, menu, dialog } = await prepareDraft(page)
        await menu(source.name, "编辑")
        const group = await promptGroup(dialog, stage)
        await group[role].click()
        await group.editor.fill("Check {{user_query}}")
        await dialog.getByRole("button", { name: "保存", exact: true }).click()
        await expect(dialog).toBeHidden()
        expect(patches).toEqual([
          {
            spec_patch: {
              [field]: "Check {{user_query}}",
              runtime_type: "codex",
            },
          },
        ])
      })
    }
  }

  test(`rapidly dismissing a ${mode} copy restores card interaction`, async ({
    page,
  }) => {
    const { source, menu, dialog } = await prepareDraft(page)
    const trigger = page.getByRole("button", { name: source.name + "的操作" })
    const layers = page.locator('[role="dialog"], [role="menu"]')
    for (const dismiss of ["Escape", "backdrop"]) {
      await menu(source.name, "复制")
      // Close while the menu is still animating out, before waiting for the form.
      if (dismiss === "Escape") await page.keyboard.press("Escape")
      else await page.mouse.click(8, 8)
      await expect(layers).toHaveCount(0)
      await expect(page.locator("body")).toHaveCSS("pointer-events", "auto")
      await expect(trigger).toBeFocused()
      await page
        .getByRole("heading", { name: source.name, exact: true })
        .click()
      await expect(dialog).toHaveAccessibleName(source.name)
      await page.keyboard.press("Escape")
      await expect(layers).toHaveCount(0)
    }

    await trigger.press("Enter")
    await page
      .getByRole("menuitem", { name: "复制", exact: true })
      .press("Enter")
    await expect(page.locator('[role="menu"]')).toHaveCount(0)
    await expect(dialog.locator(":focus")).toHaveCount(1)
    await page.keyboard.press("Escape")
    await expect(trigger).toBeFocused()
  })

  test(`a ${mode} draft is created independently and renaming sends only the name`, async ({
    page,
  }, info) => {
    const { source, items, patches, menu, dialog } = await prepareDraft(page)
    await menu(source.name, "复制")
    await expect(
      dialog.getByRole("combobox", { name: "状态", exact: true })
    ).toHaveText("调试中")
    const nameInput = dialog.getByPlaceholder("例如：回答相关性")
    await expect(nameInput).toHaveValue("原诊断器（副本）")
    await dialog.getByRole("button", { name: "取消", exact: true }).click()
    expect(items).toHaveLength(1)
    await menu(source.name, "复制")
    await nameInput.fill("草稿 A")
    await dialog
      .getByRole("button", {
        name: mode === "rule" ? "创建" : "创建诊断器",
        exact: true,
      })
      .click()
    await expect(
      page.getByRole("heading", { name: "草稿 A", exact: true })
    ).toBeVisible()
    expect(items[1].spec).toEqual({
      ...source.spec,
      ...(mode === "llm" ? { runtime_type: "codex" } : {}),
      status: "调试中",
    })
    expect(source.spec.status).toBe("上线")
    await menu("草稿 A", "编辑")
    await nameInput.fill(source.name)
    await dialog.getByRole("button", { name: "保存", exact: true }).click()
    await expect(dialog.getByRole("alert")).toHaveText("此名称已被使用")
    // A second editor publishes the copy while this form is open.
    items[1].spec.status = "上线"
    await nameInput.fill("改名后的草稿")
    await dialog.screenshot({ path: info.outputPath("rename-draft.png") })
    await dialog.getByRole("button", { name: "保存", exact: true }).click()
    await expect(
      page.getByRole("heading", { name: "改名后的草稿", exact: true })
    ).toBeVisible()
    expect(patches).toEqual([{ name: source.name }, { name: "改名后的草稿" }])
    expect(items[1].spec.status).toBe("上线")
    await page.getByRole("button", { name: "改名后的草稿的操作" }).click()
    await expect(page.getByRole("menuitem")).toHaveText([
      "编辑",
      "复制",
      "删除",
    ])
    await page
      .getByRole("menu")
      .screenshot({ path: info.outputPath("diagnoser-actions.png") })
    await page.keyboard.press("Escape")
    await expect(page.getByRole("menu")).toHaveCount(0)
    const status = cardStatus(page, "改名后的草稿")
    await expect(status).toHaveText("已上线")
    await status.click()
    await expect(page.getByRole("menuitemradio")).toHaveCount(3)
    await expect(
      page.getByRole("menuitemradio", { name: "调试中", exact: true })
    ).toBeVisible()
    const current = page.getByRole("menuitemradio", { checked: true })
    await expect(current).toHaveText("已上线")
    await page.screenshot({
      path: info.outputPath("diagnoser-status-menu.png"),
      animations: "disabled",
    })
    await current.click()
    await expect(page.getByRole("menu")).toHaveCount(0)
    expect(patches).toHaveLength(2)
    await status.click()
    await page.getByRole("menuitemradio", { name: "已下线" }).click()
    await expect(status).toHaveText("已下线")
    await expect(dialog).toHaveCount(0)
    expect(patches.slice(2)).toEqual([{ spec_patch: { status: "下线" } }])
    await expect(cardStatus(page, source.name)).toHaveText("已上线")
    await page
      .getByRole("heading", { name: "改名后的草稿", exact: true })
      .click()
    await expect(
      dialog.getByRole("row", { name: "quality 质量" })
    ).toBeVisible()
    await expect(dialog.getByText(/^(创建人|最近修改人|修改人)$/)).toHaveCount(
      0
    )
    await dialog.screenshot({ path: info.outputPath("diagnoser-detail.png") })
  })
}

test("managed Rule status can be cancelled or retried from the card", async ({
  page,
}) => {
  await prepareSpace(page, ["diagnosis.read", "diagnosis.manage"])
  const target = structuredClone(latencyRule)
  const writes: unknown[] = []
  await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    if (req.method() === "PATCH") {
      expect(path).toMatch(/\/personal-latency-rule$/)
      const body = req.postDataJSON()
      writes.push(body)
      if (writes.length === 1)
        return route.fulfill({
          status: 503,
          json: { code: 503, message: "暂时无法保存" },
        })
      Object.assign(target.spec, body.spec)
      return route.fulfill({ json: { code: 0, data: target } })
    }
    const items = path.endsWith("/diagnosers") ? [target] : []
    return route.fulfill({
      json: { code: 0, data: { items, total: items.length } },
    })
  })
  await page.goto(routeUrl)
  const trigger = cardStatus(page, target.name)
  const debugging = page.getByRole("menuitemradio", { name: "调试中" })
  await expect(trigger).toHaveText("未知")
  await trigger.press("Enter")
  await expect(debugging).toBeVisible()
  await expect(page.getByRole("dialog")).toHaveCount(0)
  await page.keyboard.press("Escape")
  await expect(page.getByRole("menu")).toHaveCount(0)
  await expect(trigger).toBeFocused()
  expect(writes).toHaveLength(0)
  await trigger.click()
  await debugging.click()
  await expect(
    page.locator("[data-sonner-toast]").filter({ hasText: "暂时无法保存" })
  ).toBeVisible()
  await expect(page.getByRole("menu")).toHaveCount(0)
  await expect(trigger).toHaveText("未知")
  await trigger.click()
  await debugging.click()
  await expect(trigger).toHaveText("调试中")
  await expect(page.getByRole("dialog")).toHaveCount(0)
  expect(writes).toEqual([
    { spec: { status: "调试中" } },
    { spec: { status: "调试中" } },
  ])
})

test("editing only a preset directory preserves a newer status", async ({
  page,
}) => {
  await prepareSpace(page, ["diagnosis.read", "diagnosis.manage"])
  await page.setViewportSize({ width: 1440, height: 960 })
  const target = structuredClone(latencyRule)
  target.spec.category_path = ["system", "原目录"]
  target.spec.status = "上线"
  const other = {
    ...latencyRule,
    uuid: "other-rule",
    name: "其他诊断器",
    type: "custom",
    spec: { category_path: ["Other"], metrics: [{ name: "quality" }] },
  }
  const writes: unknown[] = []
  await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
    const req = route.request()
    if (req.method() === "PATCH") {
      const body = req.postDataJSON()
      writes.push(body)
      Object.assign(target.spec, body.spec)
      return route.fulfill({ json: { code: 0, data: target } })
    }
    const items = new URL(req.url()).pathname.endsWith("/diagnosers")
      ? [target, other]
      : []
    return route.fulfill({
      json: { code: 0, data: { items, total: items.length } },
    })
  })
  await page.goto(routeUrl)
  const directory = page.getByRole("navigation", { name: "分类目录" })
  const original = directory.getByRole("button", {
    name: "原目录 1",
    exact: true,
  })
  await original.click()
  await expect(original).toHaveAttribute("aria-current", "true")
  await page.getByRole("button", { name: "查看详情", exact: true }).click()
  const drawer = page.getByRole("dialog", { name: target.name })
  await drawer.getByRole("button", { name: "编辑分类与状态" }).click()
  const save = drawer.getByRole("button", { name: "保存", exact: true })
  await expect(save).toBeDisabled()
  target.spec.status = "下线" // Another editor takes the rule offline.
  await drawer.getByRole("button", { name: "原目录", exact: true }).click()
  await page
    .getByRole("combobox", { name: "搜索或输入分类名称" })
    .fill("耗时/Latency")
  await page.getByRole("option", { name: "新建「耗时/Latency」" }).click()
  await save.click()
  await expect(
    drawer.getByRole("button", { name: "编辑分类与状态" })
  ).toBeVisible()
  expect(writes).toEqual([
    { spec: { category_path: ["system", "耗时/Latency"] } },
  ])
  expect(target.spec.category).toBe("system")
  expect(target.spec.status).toBe("下线")
  await drawer
    .getByRole("button", { name: uiText("zh-CN", "common.close") })
    .click()
  await expect(original).toHaveCount(0)
  await expect(
    directory.getByRole("button", { name: "全部诊断器 2" })
  ).toHaveAttribute("aria-current", "true")
  const otherCard = page.getByRole("heading", { name: other.name })
  await expect(otherCard).toBeVisible()

  // Moving the rule back recreates the folder after the selection fell back to All.
  await page.getByRole("heading", { name: target.name }).click()
  await drawer.getByRole("button", { name: "编辑分类与状态" }).click()
  await drawer
    .getByRole("button", { name: "耗时/Latency", exact: true })
    .click()
  await page
    .getByRole("combobox", { name: "搜索或输入分类名称" })
    .fill("原目录")
  await page.getByRole("option", { name: "新建「原目录」" }).click()
  await save.click()
  await expect(
    drawer.getByRole("button", { name: "编辑分类与状态" })
  ).toBeVisible()
  await drawer
    .getByRole("button", { name: uiText("zh-CN", "common.close") })
    .click()
  await expect(original).toBeVisible()
  await expect(otherCard).toBeVisible()
  await expect(
    directory.getByRole("button", { name: "全部诊断器 2" })
  ).toHaveAttribute("aria-current", "true")
})

for (const mode of ["rule", "llm"] as const) {
  test(`uncategorized legacy ${mode} can be renamed but its copy requires a category`, async ({
    page,
  }) => {
    await prepareSpace(page, ["diagnosis.read", "diagnosis.manage"])
    const target = {
      ...latencyRule,
      type: "custom",
      mode,
      name: "旧诊断器",
      spec: {
        metrics: [{ name: "quality", desc: "质量" }],
        ...(mode === "llm"
          ? { prompt: "Check {{trace_id}}" }
          : { code: "def evaluate(trace): return {}" }),
      },
    }
    const writes: unknown[] = []
    await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
      const req = route.request()
      if (req.method() === "PATCH") {
        const body = req.postDataJSON()
        writes.push(body)
        target.name = body.name
        return route.fulfill({ json: { code: 0, data: target } })
      }
      const items = new URL(req.url()).pathname.endsWith("/diagnosers")
        ? [target]
        : []
      return route.fulfill({
        json: { code: 0, data: { items, total: items.length } },
      })
    })
    await page.goto(routeUrl)
    await page.getByRole("button", { name: "旧诊断器的操作" }).click()
    await page.getByRole("menuitem", { name: "编辑", exact: true }).click()
    const form = page.getByRole("dialog")
    await form.getByPlaceholder("例如：回答相关性").fill("新名称")
    await form.getByRole("button", { name: "保存", exact: true }).click()
    await expect(form).toBeHidden()
    expect(writes).toEqual([{ name: "新名称" }])
    await page.getByRole("button", { name: "新名称的操作" }).click()
    await page.getByRole("menuitem", { name: "复制", exact: true }).click()
    const create = form.getByRole("button", {
      name: mode === "llm" ? "创建诊断器" : "创建",
      exact: true,
    })
    await expect(create).toBeDisabled()
    await form.getByRole("button", { name: "选择第一级分类" }).click()
    await page
      .getByRole("combobox", { name: "搜索或输入分类名称" })
      .fill("质量")
    await page.getByRole("option", { name: "新建「质量」" }).click()
    await expect(create).toBeEnabled()
  })
}

test("category search saves the raw key and distinguishes a literal folder with the same label", async ({
  page,
}) => {
  await prepareSpace(page, ["diagnosis.read", "diagnosis.manage"])
  await page.setViewportSize({ width: 1440, height: 960 })
  const source: DiagnoserDTO = {
    ...latencyRule,
    type: "custom",
    mode: "llm",
    name: "待分类",
    uuid: "source",
    spec: {
      prompt: "{{spans}}",
      category_path: ["其他"],
      metrics: [{ name: "quality", desc: "质量" }],
    },
  }
  const items: DiagnoserDTO[] = [
    {
      ...source,
      uuid: "legacy",
      name: "旧分类",
      spec: { category: "safety", prompt: "{{spans}}" },
    },
    source,
  ]
  const patches: unknown[] = []
  await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
    const req = route.request()
    if (req.method() === "PATCH") {
      const body = req.postDataJSON()
      patches.push(body)
      Object.assign(source.spec, body.spec_patch)
      return route.fulfill({ json: { code: 0, data: source } })
    }
    const rows = new URL(req.url()).pathname.endsWith("/diagnosers")
      ? items
      : []
    return route.fulfill({
      json: { code: 0, data: { items: rows, total: rows.length, samples: [] } },
    })
  })
  await page.goto(routeUrl)
  const dialog = page.getByRole("dialog", { name: "编辑诊断器", exact: true })
  const openPicker = async (name: string) => {
    await page.getByRole("button", { name: "待分类的操作" }).click()
    await page.getByRole("menuitem", { name: "编辑", exact: true }).click()
    await dialog.getByRole("button", { name, exact: true }).click()
  }
  await openPicker("其他")
  const search = page.getByRole("combobox", { name: "搜索或输入分类名称" })
  const options = page.getByRole("listbox").getByRole("option")
  for (const query of ["safety", "安全合规"]) {
    await search.fill(query)
    await expect(options).toHaveText(["安全合规"])
  }
  await options.click()
  await dialog.getByRole("button", { name: "保存", exact: true }).click()
  await expect(dialog).toBeHidden()
  expect(patches).toEqual([{ spec_patch: { category_path: ["safety"] } }])

  items.push({
    ...source,
    uuid: "literal",
    name: "中文分类",
    spec: { ...source.spec, category_path: ["安全合规"] },
  })
  await page.reload()
  const directory = page.getByRole("navigation", { name: "分类目录" })
  await directory
    .getByRole("button", { name: "安全合规 1", exact: true })
    .click()
  await expect(page.getByRole("heading", { name: "中文分类" })).toBeVisible()
  await expect(page.getByRole("heading", { name: "旧分类" })).toHaveCount(0)
  await directory
    .getByRole("button", { name: "安全合规 (safety) 2", exact: true })
    .click()
  await expect(page.getByRole("heading", { name: "中文分类" })).toHaveCount(0)
  await expect(page.getByRole("heading", { name: "旧分类" })).toBeVisible()
  await openPicker("安全合规 (safety)")
  await search.fill("安全合规")
  await expect(options).toHaveText(["安全合规 (safety)", "安全合规"])
  await options.filter({ hasText: /^安全合规$/ }).click()
  await dialog.getByRole("button", { name: "保存", exact: true }).click()
  await expect(dialog).toBeHidden()
  expect(patches.at(-1)).toEqual({
    spec_patch: { category_path: ["安全合规"] },
  })
})

for (const language of ["zh-CN", "en-US", "ja-JP"]) {
  test(`directory localizes legacy dimensions and preserves custom paths in ${language}`, async ({
    page,
  }, info) => {
    await prepareSpace(page, ["diagnosis.read"], { language })
    await page.setViewportSize({ width: 1440, height: 960 })
    const uncategorized = uiText(
      language,
      "diagnose.diagnoser.management.uncategorized"
    )
    const systemGroup = uiText(
      language,
      "diagnose.diagnoser.management.systemUncategorized"
    )
    const legacy = ["safety", "outcome", "process", "system"].map(
      (category) => ({
        ...latencyRule,
        type: "custom",
        name: `legacy-${category}`,
        uuid: `legacy-${category}`,
        spec: { category },
      })
    )
    const items = [
      {
        ...latencyRule,
        type: "custom",
        uuid: "custom-path",
        name: "custom-path",
        spec: { category_path: ["safety", "process"] },
      },
      {
        ...latencyRule,
        type: "custom",
        uuid: "nested-system",
        name: "nested-system",
        spec: { category: "system/耗时" },
      },
      ...legacy,
      {
        ...latencyRule,
        type: "custom",
        name: "no-path",
        uuid: "no-path",
        spec: {},
      },
      {
        ...latencyRule,
        type: "custom",
        name: "literal",
        uuid: "literal",
        spec: { category_path: [uncategorized] },
      },
    ]
    await page.route("**/api/v1/spaces/space-a/diagnose/**", (route) => {
      const rows = new URL(route.request().url()).pathname.endsWith(
        "/diagnosers"
      )
        ? items
        : []
      return route.fulfill({
        json: { code: 0, data: { items: rows, total: rows.length } },
      })
    })
    await page.goto(routeUrl)
    const directory = page.getByRole("navigation", {
      name: uiText(language, "diagnose.diagnoser.directory"),
    })
    const folder = (label: string, count = 1) =>
      directory.getByRole("button", { name: label + " " + count, exact: true })
    const labels = ["Safety", "Outcome", "Process", "System"].map((key) =>
      uiText(language, "diagnose.diagnoser.cat" + key)
    )
    for (const label of labels.slice(1, 3))
      await expect(folder(label)).toBeVisible()
    await folder(labels[3], 2).click()
    await expect(
      page.getByRole("heading", { name: "nested-system", exact: true })
    ).toBeVisible()
    await expect(
      page.getByRole("heading", { name: "legacy-system", exact: true })
    ).toBeVisible()
    if (language === "zh-CN")
      await directory.screenshot({
        path: info.outputPath("localized-legacy-directory.png"),
      })
    await folder(systemGroup).click()
    await expect(
      page.getByRole("heading", { name: "no-path", exact: true })
    ).toBeVisible()
    await expect(
      page.getByRole("heading", { name: "literal", exact: true })
    ).toHaveCount(0)
    await page.getByRole("heading", { name: "no-path", exact: true }).click()
    const drawer = page.getByRole("dialog", { name: "no-path" })
    await expect(drawer.getByText(systemGroup, { exact: true })).toBeVisible()
    await page.keyboard.press("Escape")
    await expect(drawer).toBeHidden()
    await folder(uncategorized).click()
    await expect(
      page.getByRole("heading", { name: "literal", exact: true })
    ).toBeVisible()
    await expect(
      page.getByRole("heading", { name: "no-path", exact: true })
    ).toHaveCount(0)
    await folder(labels[0], 2).click()
    await expect(
      page.getByRole("heading", { name: "legacy-safety", exact: true })
    ).toBeVisible()
    await expect(
      page.getByRole("heading", { name: "custom-path", exact: true })
    ).toBeVisible()
    await folder("process").click()
    await expect(
      page.getByRole("heading", { name: "custom-path", exact: true })
    ).toBeVisible()
    await expect(
      page.getByRole("heading", { name: "legacy-safety", exact: true })
    ).toHaveCount(0)
  })
}
