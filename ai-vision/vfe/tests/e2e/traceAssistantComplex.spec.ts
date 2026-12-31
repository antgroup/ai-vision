import { expect, test, type Page } from "@playwright/test"
import type { OTelSpan } from "../../src/components/traces-otel/types"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

const timestamp = (ms: number) =>
  new Date(Date.UTC(2026, 9, 16) + ms).toISOString()

function call(
  id: string,
  parent: string | undefined,
  name: string,
  start: number,
  end: number,
  attributes: Record<string, unknown> = {},
  code = "OK"
): OTelSpan {
  return {
    trace_id: trace.traceId,
    span_id: id,
    parent_span_id: parent,
    name,
    start_time_unix_nano: timestamp(start),
    end_time_unix_nano: timestamp(end),
    status: { code, message: "" },
    attributes,
  }
}

const image = {
  type: "image_url",
  image_url: { url: "https://media.invalid/example?key=private-token" },
}
const readSkill = (skill: string) => ({
  "gen_ai.span.kind": "TOOL",
  "gen_ai.tool.name": "read_file",
  "gen_ai.tool.call.arguments": JSON.stringify({
    path: `/private/skills/${skill}/SKILL.md`,
  }),
})
const publish = {
  "gen_ai.span.kind": "TOOL",
  "gen_ai.tool.name": "publish_review",
}

// The parallel index branch puts all Skill and media calls outside a naive
// first-100 sample. Their reference numbers must still match the UI.
const spans = [
  call("root", undefined, "审查发布材料", 0, 12000, {}, "UNSET"),
  call("review", "root", "核对文档与多媒体", 100, 11000, {}, "UNSET"),
  call("index", "root", "索引变更文件", 140, 1250, {}, "UNSET"),
  ...Array.from({ length: 100 }, (_, i) =>
    call(`file-${i}`, "index", `检查文件 ${i + 1}`, 200 + 10 * i, 205 + 10 * i)
  ),
  {
    ...call("load", "review", "加载审查规范", 1300, 1450, {
      "gen_ai.operation.name": "execute_tool",
      "gen_ai.tool.name": "load_skill",
      "gen_ai.skill.name": "code-review",
    }),
    links: [{ trace_id: trace.traceId, span_id: "linked-read" }],
  },
  call(
    "linked-read",
    "load",
    "读取审查入口",
    1325,
    1360,
    readSkill("code-review")
  ),
  call("qa", "review", "读取验收规范", 1460, 1500, readSkill("qa")),
  call("media", "review", "核对审查附件", 1600, 2300, {
    "gen_ai.span.kind": "LLM",
    "gen_ai.input.messages": [
      {
        role: "user",
        content: [image, { type: "text", text: "private-prompt" }],
      },
      { role: "assistant", content: "private-reply" },
      {
        role: "user",
        content: [
          image,
          { type: "input_audio", input_audio: { format: "wav", data: "AAAA" } },
        ],
      },
    ],
    "gen_ai.output.messages": [
      {
        role: "assistant",
        content: [
          { type: "video_url", video_url: "https://media.invalid/movie" },
          { type: "file", mime_type: "application/pdf", data: "AAAA" },
        ],
      },
    ],
  }),
  call("failure", "review", "发布报告", 2500, 5000, publish, "ERROR"),
  call("retry", "review", "重试发布", 5100, 7800, publish),
  call("confirm", "review", "确认发布结果", 8000, 8150),
]

async function openAssistant(
  page: Page,
  spans: OTelSpan[],
  answer: string,
  language = "zh-CN"
) {
  await prepare(page, language)
  const fixture = await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions: [
      "telemetry.trace.read",
      "telemetry.trace.read_sensitive",
      "model_connection.read",
      "diagnosis.execute",
    ],
  })
  await page.route(`**/signoz/trace/${trace.traceId}/detail?*`, (route) =>
    route.fulfill({ json: { code: 0, data: { ...trace, spans } } })
  )
  const remote: string[] = []
  await page.route("https://media.invalid/**", (route) => {
    remote.push(route.request().url())
    return route.abort()
  })
  const connection = {
    uuid: "review",
    name: "审查助手",
    model_name: "review-model",
    api_key_configured: true,
    status: "available",
  }
  await page.route("**/spaces/space-a/diagnose/model-connections", (route) =>
    route.fulfill({
      json: { code: 0, data: { items: [connection], total: 1 } },
    })
  )
  const requests: { rows: unknown[] }[] = []
  await page.route("**/spaces/space-a/trace-assistant/ask", (route) => {
    requests.push(route.request().postDataJSON())
    return route.fulfill({
      json: {
        code: 0,
        data: {
          supported: true,
          answer,
        },
      },
    })
  })
  await page.goto(`/trace?spaceId=space-a&agent=Codex&traceId=${trace.traceId}`)
  const detail = page.getByTestId("native-trace-detail")
  await detail.getByTestId("trace-assistant-open").click()
  const panel = detail.getByTestId("trace-assistant")
  const citations = panel.getByTestId("trace-evidence")
  const composer = panel.locator("textarea")
  async function ask(question: string) {
    await composer.fill(question)
    await composer.press("Enter")
  }
  return {
    ask,
    panel,
    detail,
    citations,
    requests,
    fixture,
    connection,
    remote,
  }
}

test("multi-branch trace preserves Skill and media evidence through AVA and model sampling", async ({
  page,
}, info) => {
  const {
    ask,
    panel,
    detail,
    citations,
    requests,
    fixture,
    connection,
    remote,
  } = await openAssistant(
    page,
    spans,
    "加载审查规范 [104] 后，调用 [107] 记录了四类媒体。"
  )
  await panel.getByTestId("ask-skills").click()
  await expect(citations).toHaveText([/\[104\]/, /\[106\]/])
  await expect(panel).toContainText("code-review")
  await ask("哪些调用包含图片、音频、视频或 PDF？")
  await expect(citations).toHaveCount(3)
  await expect(citations.last()).toContainText("核对审查附件")
  await page.screenshot({
    path: info.outputPath("complex-signals.png"),
    animations: "disabled",
  })
  await ask("对比失败与成功调用的耗时")
  await expect(citations).toHaveCount(6)
  await expect(citations.nth(3)).toContainText("发布报告")
  await expect(citations.nth(4)).toContainText("重试发布")
  expect(requests).toHaveLength(0)

  await panel.getByTestId("trace-assistant-model").selectOption(connection.uuid)
  await ask("结合 [101] 和后续的审查流程，说明附件出现在哪个阶段。")
  await expect(panel).toContainText("记录了四类媒体")
  expect(requests).toHaveLength(1)
  expect(requests[0]).toMatchObject({
    scope: "spans",
    total_rows: 110,
    summary: { error_count: 1, skill_count: 2, media_count: 1 },
    rows: expect.arrayContaining([
      expect.objectContaining({ ref: 101, name: "检查文件 98", parent_ref: 3 }),
      expect.objectContaining({
        ref: 104,
        skill: "code-review",
        parent_ref: 2,
      }),
      expect.objectContaining({ ref: 106, skill: "qa" }),
      expect.objectContaining({
        ref: 107,
        media: ["image", "audio", "video", "document"],
      }),
      expect.objectContaining({ ref: 108, status: "error" }),
      expect.objectContaining({ ref: 109, status: "ok" }),
    ]),
  })
  expect(requests[0].rows).toHaveLength(100)
  const sensitive =
    /media\.invalid|private-token|private-prompt|private-reply|SKILL\.md|AAAA/
  expect(JSON.stringify(requests)).not.toMatch(sensitive)
  await expect(panel).not.toContainText(sensitive)
  await expect(citations.last()).toContainText("[107]")
  await citations.last().click()
  await expect(detail).toHaveAttribute("data-guide-selected", "media")
  expect(remote).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

test("local rankings honor the requested call type and preserve original citations", async ({
  page,
}) => {
  // A model outlasts every tool, and a tool reports more tokens than either model.
  const calls = [
    ...trace.spans,
    call("draft", "root", "draft", 2700, 5700, {
      "gen_ai.span.kind": "LLM",
      "gen_ai.usage.total_tokens": 42,
    }),
    call("publish", "root", "publish", 5700, 5900, {
      ...publish,
      "gen_ai.usage.total_tokens": 93,
    }),
  ]
  const { ask, panel, citations, requests, detail, fixture } =
    await openAssistant(page, calls, "")
  await ask("Which tool was slowest?")
  const tools = [
    /\[4\].*github\.search.*2\.00s/,
    /\[7\].*publish.*200ms/,
    /\[5\].*ordinary-tool.*100ms/,
  ]
  await expect(citations).toHaveText(tools)
  await expect(panel).toContainText("P95 为 2.00s")
  await expect(panel).toContainText("另有 2 条记录的调用类型不明")

  await ask("Which model used the most tokens?")
  const rankings = [...tools, /\[6\].*draft.*42/, /\[3\].*chat-model.*15/]
  await expect(citations).toHaveText(rankings)
  await ask("How long did tool [6] take?")
  await expect(panel).toContainText(
    uiText("zh-CN", "traceAssistant.callTypeMismatch")
  )
  await expect(citations).toHaveCount(rankings.length)

  await ask("Compare successful and failed tool calls")
  await expect(panel).toContainText(
    "失败 1 条，平均耗时 2.00s。成功 2 条，平均耗时 150ms。"
  )
  await expect(citations).toHaveText([...rankings, ...tools])
  await citations.nth(rankings.length).click()
  await expect(detail).toHaveAttribute("data-guide-selected", "mcp")
  expect(requests).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

test("ranked tool status, failed Skill reads and SDK model groups open their own evidence", async ({
  page,
}, info) => {
  const calls = [
    call("root", undefined, "Review", 0, 9000),
    call("failed", "root", "read_file", 100, 2100, {
      ...readSkill("policy"),
      "output.value": {
        type: "tool",
        data: { status: "error", content: "private" },
      },
    }),
    call("read", "root", "read_file", 2200, 6200, {
      ...readSkill("review"),
      "gen_ai.tool.call.result": "Review instructions",
      "gen_ai.usage.total_tokens": 42,
    }),
    ...[
      "llm.model_name",
      "langfuse.observation.model.name",
      "gen_ai.request.model",
    ].map((key, i) =>
      call(
        "model-" + i,
        "root",
        "chat",
        6300 + i * 500,
        6600 + i * 500,
        {
          "gen_ai.span.kind": "LLM",
          [key]: ["router-a", "writer", "judge"][i],
          "gen_ai.usage.total_tokens": [235, 70, 10][i],
        },
        i ? "OK" : "ERROR"
      )
    ),
  ]
  const { ask, panel, citations, detail, requests } = await openAssistant(
    page,
    calls,
    ""
  )
  await ask("Which tool was slowest and did it fail?")
  await expect(citations).toHaveText([/\[3\].*4\.00s/])
  await expect(panel.getByRole("log")).toContainText(
    uiText("zh-CN", "traceAssistant.status.ok")
  )
  await ask("Which tool used the most tokens and did it fail?")
  await expect(citations.nth(1)).toContainText("[3]")
  await ask("Which SKILL.md read failed?")
  await expect(citations.nth(2)).toContainText(/\[2\].*2\.00s/)
  await expect(panel.getByRole("log")).not.toContainText("private")
  await ask(uiText("zh-CN", "traceAssistant.prompts.skills"))
  await expect(citations.nth(3)).toContainText("[3]")
  await ask("按模型比较 Token 用量")
  await expect(panel.getByTestId("assistant-group-row")).toHaveText([
    /router-a.*235/,
    /writer.*70/,
    /judge.*10/,
  ])
  await expect(
    panel.getByTestId("ava-plot-column").locator("canvas")
  ).toBeVisible()
  await page.screenshot({
    path: info.outputPath("assistant-models.png"),
    animations: "disabled",
  })
  await citations.nth(2).click()
  await expect(detail).toHaveAttribute("data-guide-selected", "failed")
  expect(requests).toEqual([])
})

test("tool rankings and media citations respect explicit outcomes before limiting results", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 1080, height: 930 })
  const calls = [
    call("root", undefined, "Image workflow", 0, 10000, {
      "gen_ai.span.kind": "AGENT",
    }),
    ...["inspect", "crop", "resize", "rotate", "render", "publish"].map(
      (tool, i) =>
        call(
          tool,
          "root",
          "image." + tool,
          100 + i * 1000,
          100 + i * 1000 + (i === 5 ? 2100 : 100 * (i + 1)),
          {
            "gen_ai.span.kind": "TOOL",
            "gen_ai.tool.name": "image." + tool,
            "gen_ai.input.messages": [{ role: "user", content: [image] }],
          },
          i === 5 ? "ERROR" : "OK"
        )
    ),
  ]
  const { ask, panel, citations, detail, requests } = await openAssistant(
    page,
    calls,
    "",
    "en-US"
  )
  await ask("Which successful tool was slowest?")
  await expect(citations).toHaveText([/\[6\].*image\.render.*500ms/])
  await ask("Which tool calls with images failed?")
  await expect(citations).toHaveText([
    /\[6\].*image\.render/,
    /\[7\].*image\.publish.*2\.10s/,
  ])
  await expect(citations.nth(1)).toContainText(
    uiText("en-US", "traceAssistant.kinds.image")
  )
  await expect(panel.getByRole("log")).toContainText(
    uiText("en-US", "traceAssistant.status.error")
  )
  await expect(panel.getByRole("log")).not.toContainText("private-token")
  await panel.screenshot({
    path: info.outputPath("tool-outcomes.png"),
    animations: "disabled",
  })
  await ask("Which tool calls with images did not fail?")
  await expect(panel.getByRole("log")).toContainText(
    uiText("en-US", "traceAssistant.unsupportedMediaOutcome")
  )
  await expect(citations).toHaveCount(2)
  await citations.nth(1).click()
  await expect(detail).toHaveAttribute("data-guide-selected", "publish")
  expect(requests).toEqual([])
})

test("late tool errors and requested audio stay discoverable after five unrelated matches", async ({
  page,
}) => {
  const audio = {
    type: "input_audio",
    input_audio: { format: "wav", data: "AAAA" },
  }
  const calls = [
    call("root", undefined, "review", 0, 12000, {}, "UNSET"),
    ...Array.from({ length: 119 }, (_, i) => {
      const ref = i + 2
      if (ref === 108)
        return call(
          "publish",
          "root",
          "publish_review",
          ref * 10,
          ref * 10 + 5,
          {
            ...publish,
            "gen_ai.tool.call.result": JSON.stringify({
              status: "error",
              message: "private-tool-output",
            }),
          }
        )
      const media = ref <= 6 ? image : ref === 107 ? audio : null
      return call(
        String(ref),
        "root",
        `review-${ref}`,
        ref * 10,
        ref * 10 + 5,
        {
          "gen_ai.span.kind": "LLM",
          ...(media
            ? { "gen_ai.input.messages": [{ role: "user", content: [media] }] }
            : {}),
        },
        ref <= 6 ? "ERROR" : "OK"
      )
    }),
  ]
  const { ask, panel, citations, requests, fixture, connection, remote } =
    await openAssistant(page, calls, "音频出现在调用 [107]。")
  await ask("Which tool failed?")
  await expect(citations).toHaveText([/\[108\].*publish_review/])
  await expect(panel).toContainText(
    "识别出 1 次工具调用，其中 1 次有明确状态，1 次报告了错误"
  )
  await panel.getByTestId("trace-assistant-model").selectOption(connection.uuid)
  await ask("Which call included audio?")
  await expect(panel).toContainText("音频出现在调用 [107]")
  expect(requests).toHaveLength(1)
  expect(requests[0].rows).toHaveLength(100)
  expect(requests[0]).toMatchObject({
    total_rows: 120,
    summary: { error_count: 6, media_count: 6 },
    rows: expect.arrayContaining([
      expect.objectContaining({ ref: 2, call_type: "model", status: "error" }),
      expect.objectContaining({ ref: 107, media: ["audio"] }),
      expect.objectContaining({ ref: 108, call_type: "tool", status: "error" }),
    ]),
  })
  expect(JSON.stringify(requests)).not.toMatch(
    /private-tool-output|private-token|AAAA/
  )
  await expect(citations.last()).toContainText("[107]")
  expect(remote).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

async function recommend(
  page: Page,
  type: "bar" | "column" | "pie",
  values: number[]
) {
  const data = values.map((value, i) => ({ category: "r" + (i + 1), value }))
  const prompts: string[] = []
  await page.route(
    "**/spaces/space-a/diagnose/diagnosers/llm/trial",
    (route) => {
      prompts.push(route.request().postDataJSON().test_input.spans[0].request)
      const reason = prompts.length % 2 ? type : JSON.stringify({ type, data })
      return route.fulfill({
        json: {
          code: 0,
          data: {
            execution: { status: "succeeded" },
            metrics: [
              { name: "chart_recommendation", verdict: "good", reason },
            ],
          },
        },
      })
    }
  )
  return prompts
}

const barComparison = (scenario: string, selection: string) =>
  [
    scenario,
    "Read",
    "Bash",
    "Write",
    `${selection}. Show a horizontal bar chart of their durations in milliseconds.`,
    "bar",
  ] as const

for (const [scenario, first, second, third, selection, type] of [
  [
    "two dotted names",
    "cache.lookup",
    "github.search",
    "unrelated.tool",
    "cache.lookup and github.search tools only",
    "column",
  ],
  barComparison("plain names", "Read and Bash only"),
  barComparison("explicit exclusion", 'Read and Bash only. Exclude "Write"'),
  barComparison("with", "Read with Bash"),
  barComparison("with and only", "Read with Bash only"),
  barComparison("against", "Read against Bash"),
  barComparison("compared to", "Read compared to Bash"),
  barComparison("quoted names", '"Read" and "Bash" only'),
  [
    "mixed names",
    "cache.lookup",
    "Bash",
    "Write",
    "cache.lookup and Bash tools only",
    "bar",
  ],
] as const) {
  test(`a named tool comparison excludes unrelated calls for ${scenario}`, async ({
    page,
  }, info) => {
    const tool = { "gen_ai.span.kind": "TOOL" }
    const { panel, connection, ask } = await openAssistant(
      page,
      [
        call("first", undefined, first, 0, 2000, tool),
        call("second", undefined, second, 10, 110, tool),
        call("third", undefined, third, 20, 9020, tool),
      ],
      "[1] took 2 seconds and [2] took 100 ms.",
      "en-US"
    )
    const prompts = await recommend(page, type, [2000, 100])
    await panel
      .getByTestId("trace-assistant-model")
      .selectOption(connection.uuid)
    const charts = panel.getByTestId("ava-recommended-chart")
    await ask("Compare the latency of " + selection)
    const named = charts.first()
    await expect(
      named.getByTestId("ava-plot-" + type).locator("canvas")
    ).toBeVisible()
    // AVA first selects a chart using the row count, then receives the actual rows.
    expect(prompts).toHaveLength(2)
    expect(prompts[0]).toMatch(/^Rows: 2$/m)
    expect(prompts[1]).toContain(
      JSON.stringify([
        { key: "r1", value: 2000 },
        { key: "r2", value: 100 },
      ])
    )
    const pair = [`[1] ${first} · 2.00s`, `[2] ${second} · 100ms`]
    await expect(named.getByRole("listitem")).toHaveText(pair)
    await expect(named).toContainText("2 of 3 records")
    await named.screenshot({
      path: info.outputPath("named-tools.png"),
      animations: "disabled",
    })

    await ask("Compare the latency of all tools")
    await expect(charts).toHaveCount(2)
    const all = charts.last()
    await expect(all.locator("canvas")).toBeVisible()
    expect(prompts[2]).toMatch(/^Rows: 3$/m)
    await expect(all.getByRole("listitem")).toHaveText([
      ...pair,
      `[3] ${third} · 9.00s`,
    ])
    await expect(all).toContainText("3 of 3 records")
  })
}

test("an unresolved tool comparison skips AVA and keeps measured citations", async ({
  page,
}) => {
  const tool = { "gen_ai.span.kind": "TOOL" }
  const { panel, connection, ask } = await openAssistant(
    page,
    [
      call("first", undefined, "Read", 0, 2000, tool),
      call("second", undefined, "Read", 10, 110, tool),
      call("third", undefined, "Write", 20, 9020, tool),
    ],
    "I only found Read calls [1] and [2].",
    "en-US"
  )
  const prompts = await recommend(page, "bar", [2000, 100])
  await panel.getByTestId("trace-assistant-model").selectOption(connection.uuid)
  await ask("Compare the latency of Read against Missing.")
  await expect(panel.locator("canvas")).toBeVisible()
  expect(prompts).toEqual([])
  const cited = panel.getByTestId("ava-plot-column")
  await expect(cited.getByRole("listitem")).toHaveText([
    "[1] Read · 2.00s",
    "[2] Read · 100ms",
  ])
})

for (const parent of ["parent", "missing-wrapper"]) {
  test(`a pie recommendation for overlapping span tokens shows columns with ${parent}`, async ({
    page,
  }, info) => {
    const usage = { "gen_ai.usage.total_tokens": 100 }
    const { panel, connection, ask, citations } = await openAssistant(
      page,
      [
        call("parent", undefined, "agent.run", 0, 2000, usage),
        call("child", parent, "llm.call", 100, 500, {
          ...usage,
          "gen_ai.span.kind": "LLM",
        }),
      ],
      "Both [1] and [2] reported 100 tokens.",
      "en-US"
    )
    await recommend(page, "pie", [100, 100])
    await panel
      .getByTestId("trace-assistant-model")
      .selectOption(connection.uuid)
    await ask("Compare token usage in a pie chart")
    const chart = panel.getByTestId("ava-recommended-chart")
    await expect(
      chart.getByTestId("ava-plot-column").locator("canvas")
    ).toBeVisible()
    await expect(chart.getByRole("listitem")).toHaveText([
      /agent\.run.*100/,
      /llm\.call.*100/,
    ])
    await expect(citations).toHaveText([
      /\[1\].*agent\.run/,
      /\[2\].*llm\.call/,
    ])
    await expect(chart).not.toContainText("%")
    await chart.screenshot({
      path: info.outputPath("nested-tokens.png"),
      animations: "disabled",
    })
  })
}

test("model answers without an analysis plan retain measured tool citations on recommendation failure", async ({
  page,
}, info) => {
  const { ask, panel, detail, connection, requests, fixture } =
    await openAssistant(
      page,
      trace.spans,
      "999 seconds [4], [5], [999]. [4] [3]"
    )
  await ask("用图表对比工具调用耗时")
  const local = panel.getByTestId("ava-plot-column").first()
  await expect(local.locator("canvas")).toBeVisible()
  await expect(local.getByRole("slider")).toHaveCount(0)
  await expect(local.getByRole("listitem")).toHaveText([
    /\[4\].*github.search.*2/,
    /\[5\].*ordinary-tool.*100/,
  ])
  expect(requests).toHaveLength(0)
  await panel.getByTestId("trace-assistant-model").selectOption(connection.uuid)
  await ask("哪次调用的 Token 用量最多？")
  await expect(panel.getByTestId("trace-evidence").last()).toContainText(
    "15 Token"
  )
  await expect(panel.getByTestId("ava-plot-column")).toHaveCount(1)
  await expect(panel.getByTestId("ava-recommended-chart")).toHaveCount(0)
  await expect(local).not.toContainText("999")
  expect(requests).toHaveLength(1)
  let trials = 0
  await page.route(
    "**/spaces/space-a/diagnose/diagnosers/llm/trial",
    (route) => {
      trials++
      return route.fulfill({ status: 503, json: { code: 503 } })
    }
  )
  const question = "Compare tool latency in a chart"
  await ask(question)
  const cited = panel.getByTestId("ava-plot-column").nth(1)
  await expect(cited.locator("canvas")).toBeVisible()
  await expect(panel.getByRole("log").getByText(question)).toBeInViewport({
    ratio: 1,
  })
  await expect(cited.getByRole("listitem")).toHaveText([
    /\[4\].*github.search.*2/,
    /\[5\].*ordinary-tool.*100/,
  ])
  await expect(cited).not.toContainText("999")
  expect(trials).toBe(1)
  expect(requests).toHaveLength(2)
  await panel.screenshot({
    path: info.outputPath("citation-chart.png"),
    animations: "disabled",
  })
  const canvas = local.locator("canvas")
  const height = await canvas.evaluate((node) => node.clientHeight)
  const initialTheme = await local.getAttribute("data-chart-theme")
  await panel.getByTestId("trace-evidence").first().press("d")
  await expect(local).toHaveAttribute(
    "data-chart-theme",
    initialTheme === "dark" ? "default" : "dark"
  )
  await expect(canvas).toBeVisible()
  await expect
    .poll(() => canvas.evaluate((node) => node.clientHeight))
    .toBe(height)
  await panel.getByTestId("trace-evidence").first().click()
  await expect(detail).toHaveAttribute(
    "data-guide-selected",
    trace.spans[3].span_id
  )
  expect(fixture.unexpected).toEqual([])
})

test("clearing the conversation cancels a pending chart recommendation", async ({
  page,
}) => {
  const { ask, panel, connection } = await openAssistant(
    page,
    trace.spans,
    "Compare [4] and [5].",
    "en-US"
  )
  const trial = "**/spaces/space-a/diagnose/diagnosers/llm/trial"
  const prompts = await recommend(page, "column", [2000, 100])
  let release!: () => void
  const waiting = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route(trial, async (route) => {
    await waiting
    await route.fallback()
  })
  await panel.getByTestId("trace-assistant-model").selectOption(connection.uuid)
  const started = page.waitForRequest(trial)
  await ask("Compare tool latency in a chart")
  const request = await started
  const cancelled = page.waitForEvent("requestfailed", (req) => req === request)
  await panel
    .getByRole("button", { name: uiText("en-US", "traceAssistant.clear") })
    .click()
  release()
  await cancelled
  await expect(panel.locator("textarea")).toBeEditable()
  await expect(panel.getByRole("log", { includeHidden: true })).toBeEmpty()
  await expect(panel.getByTestId("ava-recommended-chart")).toHaveCount(0)
  expect(prompts.length).toBeLessThan(2)
})

test("a short pane starts at the new answer and charts follow split resizing across history", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 680 })
  const answer = "工具调用 [4] 比 [5] 多耗时 1.9 秒。"
  const { ask, panel, detail, connection } = await openAssistant(
    page,
    trace.spans,
    answer
  )
  await ask("哪些出现了错误？")
  await expect(panel.getByTestId("trace-evidence")).toBeVisible()
  await panel.getByTestId("trace-assistant-model").selectOption(connection.uuid)
  const prompts = await recommend(page, "column", [2000, 100])
  const question = "用图表对比工具调用耗时"
  await ask(question)
  const log = panel.getByRole("log")
  const chart = log.getByTestId("ava-recommended-chart")
  const host = chart.getByTestId("ava-plot-host")
  await expect(host.locator("canvas")).toBeVisible()
  await expect(log.getByText(question)).toBeInViewport({ ratio: 1 })
  await expect(log.getByText(answer)).toBeInViewport({ ratio: 1 })

  // Resize the split without changing the window size, then resize it again
  // while the answer is hidden behind history.
  const split = detail.locator("[data-trace-detail-resize]")
  const width = () => host.evaluate((el) => el.clientWidth)
  const fits = () =>
    host.evaluate((el) => {
      const canvas = el.querySelector("canvas")
      return (
        canvas?.clientWidth === el.clientWidth &&
        canvas.clientHeight === el.clientHeight
      )
    })
  const initial = await width()
  await split.press("End")
  await expect.poll(width).toBeLessThan(initial)
  await expect.poll(fits).toBe(true)
  const history = panel.getByTestId("question-history-open")
  await history.click()
  await expect(host).toBeHidden()
  await split.press("Home")
  await history.click()
  await expect.poll(width).toBe(initial)
  await expect.poll(fits).toBe(true)
  await expect(chart.getByRole("listitem")).toHaveText([
    /\[4\].*github.search.*2/,
    /\[5\].*ordinary-tool.*100/,
  ])
  expect(prompts).toHaveLength(2)
})

test("only a long answer offers a jump to its evidence without losing a draft", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 1280, height: 680 })
  const answer = [
    "github.search [4] 耗时 2 秒，是 ordinary-tool [5] 的 20 倍。前者报错，后者成功。",
    "调用顺序",
    "轨迹开始 400 毫秒后，github.search 开始执行。它在第 2.4 秒结束，随后 ordinary-tool 在第 2.5 秒开始，100 毫秒后返回。",
    "耗时分布",
    "整条轨迹持续 6 秒。github.search 占总时长的三分之一。两次工具调用之间相隔 100 毫秒，没有重叠。",
    "排查建议",
    "先打开 github.search 的记录查看错误信息。两次调用使用了不同工具，不能据此认定第二次调用是对第一个错误的重试。",
  ].join("\n\n")
  const { ask, panel, connection, requests } = await openAssistant(
    page,
    trace.spans,
    answer
  )
  const jump = panel.getByRole("button", {
    name: uiText("zh-CN", "traceAssistant.jumpToBottom"),
  })
  await ask("哪些出现了错误？")
  await expect(panel.getByTestId("trace-evidence")).toBeVisible()
  await expect(jump).toBeHidden()
  await panel.getByTestId("trace-assistant-model").selectOption(connection.uuid)
  await recommend(page, "column", [2000, 100])
  const question = "用图表对比工具调用耗时，并说明执行顺序和排查建议"
  await ask(question)
  await expect(
    panel.getByTestId("ava-plot-column").locator("canvas")
  ).toBeVisible()
  await expect(jump).toBeInViewport()
  await expect(panel.getByRole("log").getByText(question)).toBeInViewport()
  await panel.screenshot({
    path: info.outputPath("jump-to-bottom.png"),
    animations: "disabled",
  })
  const draft = "这次错误后来恢复了吗？"
  const input = panel.locator("textarea")
  await input.fill(draft)
  await jump.press("Enter")
  await expect(panel.getByTestId("trace-evidence").last()).toBeInViewport()
  await expect(jump).toBeHidden()
  await expect(input).toBeFocused()
  await expect(input).toHaveValue(draft)
  expect(requests).toHaveLength(1)
})

test("local call filters expand, refine and open original calls without loading attachments", async ({
  page,
}, info) => {
  const audio = {
    type: "input_audio",
    input_audio: { format: "wav", data: "AAAA" },
  }
  const calls = [
    call("root", undefined, "Visual report", 0, 11000, {
      "gen_ai.span.kind": "AGENT",
    }),
    ...[
      "inspect",
      "crop",
      "resize",
      "rotate",
      "render",
      "publish",
      "outline",
    ].map((tool, i) =>
      call(
        tool,
        "root",
        "image." + tool,
        100 + i * 1000,
        100 + i * 1000 + (i === 5 ? 2100 : 100 * (i + 1)),
        {
          "gen_ai.span.kind": "TOOL",
          "gen_ai.tool.name": "image." + tool,
          "gen_ai.input.messages": [
            { role: "user", content: i === 1 ? [image, audio] : [image] },
          ],
        },
        i === 5 ? "ERROR" : i === 6 ? "UNSET" : "OK"
      )
    ),
  ]
  const { ask, panel, citations, detail, requests, remote, fixture } =
    await openAssistant(page, calls, "", "en-US")
  await ask("Which tool calls contained images?")
  const filters = panel.getByTestId("call-filters")
  const field = (key: string) =>
    filters.getByRole("combobox", {
      name: uiText("en-US", "traceAssistant." + key),
    })
  const type = field("filters.callType")
  const outcome = field("insights.field.status")
  const media = field("insights.kind.media")
  const order = field("filters.sort")
  await expect(type).toHaveValue("tool")
  await expect(media).toHaveValue("image")
  await expect(citations).toHaveCount(5)
  await expect(panel).toContainText("Showing 5 of 7 matches")
  await panel.screenshot({
    path: info.outputPath("filter-matches.png"),
    animations: "disabled",
  })
  await panel.getByRole("button", { name: "Show 2 more" }).click()
  await expect(citations).toHaveCount(7)
  await expect(citations.last()).toContainText("Status unknown")
  await order.selectOption("durationMs")
  await expect(citations).toHaveCount(5)
  await expect(panel).toContainText("Showing 5 of 7 matches")
  await expect(citations.first()).toContainText(/\[7\].*image\.publish.*2\.10s/)
  const chart = panel.getByTestId("ava-plot-column")
  await expect(chart.locator("canvas")).toBeVisible()
  const points = chart.getByRole("listitem")
  await expect(points).toHaveCount(5)
  await expect(points.first()).toHaveText("[7] image.publish · 2.10s")
  await panel.screenshot({
    path: info.outputPath("filter-longest-first.png"),
    animations: "disabled",
  })
  await panel.getByRole("button", { name: "Show 2 more" }).click()
  await expect(points).toHaveCount(7)
  await expect(points.last()).toHaveText("[2] image.inspect · 100ms")
  await order.selectOption("")
  await expect(chart).toHaveCount(0)
  await outcome.selectOption("error")
  await expect(citations).toHaveText([/\[7\].*image\.publish/])
  await outcome.selectOption("unknown")
  await expect(citations).toHaveText([/\[8\].*image\.outline/])
  await outcome.selectOption("")
  await type.selectOption("tool:image.crop")
  await expect(citations).toHaveText([/\[3\].*Image.*Audio/])
  await media.selectOption("")
  await expect(type).toHaveValue("tool:image.crop")
  await type.selectOption("")
  await expect(panel).toContainText("Showing 5 of 8 matches")
  await type.selectOption("tool")
  await media.selectOption("image")
  await outcome.selectOption("error")
  await ask("What about successful audio?")
  await expect(media).toHaveValue("audio")
  await expect(type).toHaveValue("tool")
  await expect(outcome).toHaveValue("ok")
  await expect(citations).toHaveText([
    /\[7\].*image\.publish/,
    /\[3\].*image\.crop/,
  ])
  await expect(panel.getByRole("log")).not.toContainText(
    /media\.invalid|private-token|AAAA/
  )
  await citations.last().click()
  await expect(detail).toHaveAttribute("data-guide-selected", "crop")
  expect(requests).toEqual([])
  expect(remote).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

const reviewSpans = [
  call(
    "root",
    undefined,
    "Visual report",
    0,
    13000,
    {
      "gen_ai.span.kind": "AGENT",
    },
    "UNSET"
  ),
  ...(
    [
      ["image.inspect", "TOOL", "OK", 100, null],
      ["image.publish", "TOOL", "ERROR", 2100, 80],
      ["image.outline", "TOOL", "UNSET", 700, 10],
      ["vision", "LLM", "OK", 4000, 900],
      ["audio.play", "TOOL", "OK", 3000, 400],
    ] as const
  ).map(([name, kind, status, duration, tokens], index) =>
    call(
      name,
      "root",
      name,
      (index + 1) * 1000,
      (index + 1) * 1000 + duration,
      {
        "gen_ai.span.kind": kind,
        ...(kind === "TOOL"
          ? { "gen_ai.tool.name": name }
          : { "gen_ai.request.model": "vision" }),
        "gen_ai.input.messages": [
          {
            role: "user",
            content: [
              name === "audio.play"
                ? {
                    type: "input_audio",
                    input_audio: { format: "wav", data: "AAAA" },
                  }
                : image,
            ],
          },
        ],
        ...(tokens === null ? {} : { "gen_ai.usage.total_tokens": tokens }),
      },
      status
    )
  ),
]

test("local review: status of the slowest image tool differs from the slowest success", async ({
  page,
}) => {
  const { ask, panel, citations, detail, requests, remote, fixture } =
    await openAssistant(page, reviewSpans, "", "en-US")
  await ask("Which image tool was the slowest, was it successful?")
  await expect(citations).toHaveText([/\[3\].*image\.publish/])
  await expect(panel.getByRole("log")).toContainText("Failure reported")
  await expect(panel.getByTestId("call-filters")).toHaveCount(0)
  await panel
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.clear"),
    })
    .click()
  await ask("Which successful image tool was slowest?")
  await expect(citations).toHaveText([/\[2\].*image\.inspect/])
  await expect(panel.getByRole("combobox", { name: "Status" })).toHaveValue(
    "ok"
  )
  await citations.first().click()
  await expect(detail).toHaveAttribute("data-guide-selected", "image.inspect")
  expect(requests).toEqual([])
  expect(remote).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

test("local review: an unreported token count is not an unknown outcome", async ({
  page,
}) => {
  const { ask, panel, citations, requests, remote, fixture } =
    await openAssistant(page, reviewSpans, "", "en-US")
  await ask("Which image tools have unknown token usage?")
  await expect(panel.getByRole("log")).toContainText(
    "Local analysis cannot filter for unreported token usage."
  )
  await expect(citations).toHaveCount(0)
  await expect(panel.getByTestId("call-filters")).toHaveCount(0)
  await ask("Which image tools have unknown status?")
  await expect(citations).toHaveText([/\[4\].*image\.outline/])
  await expect(panel.getByRole("combobox", { name: "Status" })).toHaveValue(
    "unknown"
  )
  await ask("How many tokens did [4] use?")
  await expect(panel.getByRole("log")).toContainText("Tokens 10.")
  expect(requests).toEqual([])
  expect(remote).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

test("local review: all calls in a follow-up also shows the matching model", async ({
  page,
}) => {
  const { ask, panel, citations, requests, remote, fixture } =
    await openAssistant(page, reviewSpans, "", "en-US")
  await ask("Which tool calls contained images?")
  const filters = panel.getByTestId("call-filters")
  const type = filters.getByRole("combobox", { name: "Call type or tool" })
  await expect(type).toHaveValue("tool")
  await expect(citations).toHaveCount(3)
  await ask("What about all calls with images?")
  await expect(type).toHaveValue("")
  await expect(filters.getByRole("combobox", { name: "Media" })).toHaveValue(
    "image"
  )
  await expect(panel.getByRole("log")).toContainText("Showing 4 of 4 matches")
  await expect(citations).toHaveText([
    /\[2\].*image\.inspect/,
    /\[3\].*image\.publish/,
    /\[4\].*image\.outline/,
    /\[2\].*image\.inspect/,
    /\[3\].*image\.publish/,
    /\[4\].*image\.outline/,
    /\[5\].*vision/,
  ])
  expect(requests).toEqual([])
  expect(remote).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

test("local review: regardless of status clears outcome without clearing tool and media", async ({
  page,
}) => {
  const { ask, panel, citations, requests, remote, fixture } =
    await openAssistant(page, reviewSpans, "", "en-US")
  await ask("Which tool calls with images failed?")
  const filters = panel.getByTestId("call-filters")
  const status = filters.getByRole("combobox", { name: "Status" })
  await expect(status).toHaveValue("error")
  await expect(citations).toHaveText([/\[3\].*image\.publish/])
  await ask("What about image tools regardless of status?")
  await expect(status).toHaveValue("")
  await expect(
    filters.getByRole("combobox", { name: "Call type or tool" })
  ).toHaveValue("tool")
  await expect(filters.getByRole("combobox", { name: "Media" })).toHaveValue(
    "image"
  )
  await expect(panel.getByRole("log")).toContainText("Showing 3 of 3 matches")
  await expect(citations).toHaveText([
    /\[3\].*image\.publish/,
    /\[2\].*image\.inspect/,
    /\[3\].*image\.publish/,
    /\[4\].*image\.outline/,
  ])
  expect(requests).toEqual([])
  expect(remote).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

const reviewedQuestions = [
  {
    name: "status question succeeds-first",
    question: "Did the slowest image tool succeed or fail?",
    refs: [3],
    outcome: "Failure reported",
  },
  {
    name: "status question fails-first",
    question: "Did the slowest image tool fail or succeed?",
    refs: [3],
    outcome: "Failure reported",
  },
  {
    name: "success qualifier after ranking words",
    question: "哪个图片工具耗时最长且状态为成功？",
    refs: [2],
    language: "zh-CN",
    filteredOutcome: "ok",
  },
  {
    name: "success qualifier before ranking words",
    question: "状态为成功且耗时最长的图片工具是哪一个？",
    refs: [2],
    language: "zh-CN",
    filteredOutcome: "ok",
  },
  {
    name: "holdout asks about a winner from an explicitly successful cohort",
    question: "Did the slowest successful image tool succeed, or fail?",
    refs: [2],
    outcome: "Success reported",
  },
  {
    name: "holdout asks about a paired outcome with a reported result",
    question: "Did the slowest image tool succeed or did it report a failure?",
    refs: [3],
    outcome: "Failure reported",
  },
  {
    name: "holdout asks about paired noun outcomes",
    question: "Was the slowest image tool a success or a failure?",
    refs: [3],
    outcome: "Failure reported",
  },
]

function refsAre(refs: number[]) {
  return refs.map((ref) => new RegExp("\\[" + ref + "\\]"))
}

for (const {
  name,
  question,
  refs,
  outcome,
  language = "en-US",
  filteredOutcome,
} of reviewedQuestions) {
  test("local re-review: " + name, async ({ page }) => {
    const { ask, panel, citations, remote, requests, fixture } =
      await openAssistant(page, reviewSpans, "", language)
    await ask(question)
    await expect(citations).toHaveText(refsAre(refs))
    const filters = panel.getByTestId("call-filters")
    if (filteredOutcome) {
      for (const [key, value] of [
        ["traceAssistant.filters.callType", "tool"],
        ["traceAssistant.insights.field.status", filteredOutcome],
        ["traceAssistant.filters.sort", "durationMs"],
      ])
        await expect(
          filters.getByRole("combobox", {
            name: uiText(language, key),
          })
        ).toHaveValue(value)
    } else {
      await expect(filters).toHaveCount(0)
      await expect(panel.getByRole("log")).toContainText(outcome!)
    }
    expect(requests).toEqual([])
    expect(remote).toEqual([])
    expect(fixture.unexpected).toEqual([])
  })
}

for (const question of [
  "Which image tools have token usage marked as unknown?",
  "Which image tools have token usage that is unknown?",
  "Which image tools have token counts recorded as missing?",
  "Which image tools have token usage status marked as unknown?",
]) {
  test(
    "local re-review: no status citations for " + question,
    async ({ page }) => {
      const { ask, panel, citations, remote, requests, fixture } =
        await openAssistant(page, reviewSpans, "", "en-US")
      const log = panel.getByRole("log")
      await ask(question)
      await expect(log).toContainText(
        uiText("en-US", "traceAssistant.filters.unreportedTokens")
      )
      await expect(citations).toHaveCount(0)
      const filters = panel.getByTestId("call-filters")
      await expect(filters).toHaveCount(0)
      await ask("Which image tools have status marked as unknown?")
      await expect(citations).toHaveText(refsAre([4]))
      await expect(
        filters.getByRole("combobox", { name: "Status" })
      ).toHaveValue("unknown")
      await ask("How many tokens did [4] use?")
      await expect(log).toContainText("Tokens 10.")
      expect(requests).toEqual([])
      expect(remote).toEqual([])
      expect(fixture.unexpected).toEqual([])
    }
  )
}

for (const question of [
  "What about all successful calls with images?",
  "What about all calls with images that succeeded?",
  "What about all successful image calls?",
]) {
  test(
    "local re-review: expand the call type for " + question,
    async ({ page }) => {
      const { ask, panel, citations, remote, requests, fixture } =
        await openAssistant(page, reviewSpans, "", "en-US")
      await ask("Which tool calls with images failed?")
      await expect(citations).toHaveText(refsAre([3]))
      await ask(question)
      const log = panel.getByRole("log")
      await expect(log).toContainText("Showing 2 of 2 matches")
      const filters = panel.getByTestId("call-filters")
      await expect(
        filters.getByRole("combobox", { name: "Call type or tool" })
      ).toHaveValue("")
      await expect(
        filters.getByRole("combobox", { name: "Status" })
      ).toHaveValue("ok")
      await expect(citations).toHaveText(refsAre([3, 2, 5]))
      expect(requests).toEqual([])
      expect(remote).toEqual([])
      expect(fixture.unexpected).toEqual([])
    }
  )
}

for (const [name, prior, order, matches] of [
  ["fresh all-matches request drops old rank", true, "", [2, 3, 4, 5]],
  ["standalone all-matches control", false, "", [2, 3, 4, 5]],
  [
    "holdout preserves an explicitly requested metric",
    true,
    "tokens",
    [5, 3, 4],
  ],
] as const) {
  test("local re-review: " + name, async ({ page }) => {
    const { ask, panel, citations, remote, requests, fixture } =
      await openAssistant(page, reviewSpans, "", "en-US")
    const filters = panel.getByTestId("call-filters")
    const sort = filters.getByRole("combobox", { name: "Order by" })
    if (prior) {
      await ask("Which image tool used the most tokens?")
      await expect(sort).toHaveValue("tokens")
      await expect(citations).toHaveText(refsAre([3, 4]))
    }
    await ask(
      order
        ? "Show all calls with images regardless of status, sorted by tokens."
        : "Show all calls with images regardless of status."
    )
    await expect(sort).toHaveValue(order)
    await expect(
      filters.getByRole("combobox", { name: "Call type or tool" })
    ).toHaveValue("")
    await expect(filters.getByRole("combobox", { name: "Status" })).toHaveValue(
      ""
    )
    await expect(panel.getByRole("log")).toContainText(
      "Showing " + matches.length + " of " + matches.length + " matches"
    )
    await expect(citations).toHaveText(
      refsAre(prior ? [3, 4, ...matches] : [...matches])
    )
    expect(requests).toEqual([])
    expect(remote).toEqual([])
    expect(fixture.unexpected).toEqual([])
  })
}

for (const particle of ["", "吗"]) {
  const question = "最慢的图片工具真的成功了" + particle + "？"
  test(
    "local final review: Chinese ranked outcome " + question,
    async ({ page }) => {
      const { ask, panel, citations, remote, requests, fixture } =
        await openAssistant(page, reviewSpans, "", "zh-CN")
      await ask(question)
      await expect(citations).toHaveText([/\[3\].*image\.publish/])
      await expect(panel.getByRole("log")).toContainText(
        "状态为失败，耗时 2.10s"
      )
      await expect(panel.getByTestId("call-filters")).toHaveCount(0)
      expect(requests).toEqual([])
      expect(remote).toEqual([])
      expect(fixture.unexpected).toEqual([])
    }
  )
}

for (const [language, ranking, fullScope] of [
  [
    "zh-CN",
    "哪些图片工具的 Token 用量最多？",
    "显示所有带图片的调用，不限状态。",
  ],
  [
    "en-US",
    "Which image tool used the most tokens?",
    "Show all the calls with images regardless of status.",
  ],
] as const) {
  for (const prior of [false, true]) {
    test(
      "local final review: " +
        language +
        " complete scope " +
        (prior ? "after ranking" : "on its own"),
      async ({ page }) => {
        const { ask, panel, citations, remote, requests, fixture } =
          await openAssistant(page, reviewSpans, "", language)
        const filters = panel.getByTestId("call-filters")
        const type = filters.getByRole("combobox", {
          name: uiText(language, "traceAssistant.filters.callType"),
        })
        const order = filters.getByRole("combobox", {
          name: uiText(language, "traceAssistant.filters.sort"),
        })
        if (prior) {
          await ask(ranking)
          await expect(type).toHaveValue("tool")
          await expect(order).toHaveValue("tokens")
          await expect(citations).toHaveText(refsAre([3, 4]))
        }
        await ask(fullScope)
        await expect(citations).toHaveText(
          refsAre(prior ? [3, 4, 2, 3, 4, 5] : [2, 3, 4, 5])
        )
        await expect(type).toHaveValue("")
        await expect(order).toHaveValue("")
        await expect(
          filters.getByRole("combobox", {
            name: uiText(language, "traceAssistant.insights.field.status"),
          })
        ).toHaveValue("")
        await expect(
          filters.getByRole("combobox", {
            name: uiText(language, "traceAssistant.insights.kind.media"),
          })
        ).toHaveValue("image")
        await expect(panel.getByRole("log")).toContainText(
          uiText(language, "traceAssistant.filters.shown")
            .replace("{{shown}}", "4")
            .replace("{{total}}", "4")
        )
        expect(requests).toEqual([])
        expect(remote).toEqual([])
        expect(fixture.unexpected).toEqual([])
      }
    )
  }
}

test("local final review: a Chinese question clause does not filter by success", async ({
  page,
}) => {
  const { ask, panel, citations, remote, requests, fixture } =
    await openAssistant(page, reviewSpans, "", "zh-CN")
  await ask("哪个图片工具耗时最长，那个真的成功了？")
  await expect(citations).toHaveText([/\[3\].*image\.publish/])
  await expect(panel.getByRole("log")).toContainText("状态为失败，耗时 2.10s")
  await expect(panel.getByTestId("call-filters")).toHaveCount(0)
  expect(requests).toEqual([])
  expect(remote).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

test("local final review: a reset with two media types does not inherit an old tool ranking", async ({
  page,
}) => {
  const { ask, panel, citations, remote, requests, fixture } =
    await openAssistant(page, reviewSpans, "", "en-US")
  await ask("Which image tool used the most tokens?")
  await expect(citations).toHaveText(refsAre([3, 4]))
  await ask("Show all the image and audio calls regardless of status.")
  await expect(citations).toHaveText(refsAre([3, 4, 2, 3, 4, 5, 6]))
  const filters = panel.getByTestId("call-filters")
  await expect(
    filters.getByRole("combobox", { name: "Call type or tool" })
  ).toHaveValue("")
  await expect(
    filters.getByRole("combobox", {
      name: uiText("en-US", "traceAssistant.filters.sort"),
    })
  ).toHaveValue("")
  await expect(panel.getByRole("log")).toContainText("Showing 5 of 5 matches")
  expect(requests).toEqual([])
  expect(remote).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

for (const [question, expected, outcome] of [
  ["哪个图片工具耗时最长且调用成功？", [2], "ok"],
  ["哪个图片工具调用成功且耗时最长？", [2], "ok"],
  ["哪个音频工具耗时最长且调用失败？", [], "error"],
  ["哪个音频工具既耗时最长又调用失败？", [], "error"],
  ["哪个音频工具既调用失败又耗时最长？", [], "error"],
] as const) {
  test(
    "local intent review: rank an outcome cohort " + question,
    async ({ page }) => {
      const language = "zh-CN"
      const { ask, panel, citations, requests, remote, fixture } =
        await openAssistant(page, reviewSpans, "", language)
      await ask(question)
      await expect(citations).toHaveCount(expected.length)
      if (expected.length)
        await expect(citations).toHaveText(refsAre([...expected]))
      const filters = panel.getByTestId("call-filters")
      for (const [key, value] of [
        ["traceAssistant.filters.callType", "tool"],
        ["traceAssistant.insights.field.status", outcome],
        ["traceAssistant.filters.sort", "durationMs"],
      ])
        await expect(
          filters.getByRole("combobox", { name: uiText(language, key) })
        ).toHaveValue(value)
      expect(requests).toEqual([])
      expect(remote).toEqual([])
      expect(fixture.unexpected).toEqual([])
    }
  )
}

for (const [language, ranking, request] of [
  [
    "zh-CN",
    "哪些图片工具的 Token 用量最多？",
    "显示所有携带图片的调用，不限状态。",
  ],
  [
    "zh-CN",
    "哪些图片工具的 Token 用量最多？",
    "显示所有内嵌图片的调用，不限状态。",
  ],
  [
    "en-US",
    "Which image tool used the most tokens?",
    "Show all of the image-bearing calls regardless of status.",
  ],
] as const) {
  test(
    "local intent review: complete scope is invariant to history " + request,
    async ({ page }) => {
      const { ask, panel, citations, requests, remote, fixture } =
        await openAssistant(page, reviewSpans, "", language)
      const filters = panel.getByTestId("call-filters")
      async function expectComplete(history: number[]) {
        await expect(citations).toHaveText(refsAre([...history, 2, 3, 4, 5]))
        for (const [key, value] of [
          ["traceAssistant.filters.callType", ""],
          ["traceAssistant.insights.field.status", ""],
          ["traceAssistant.insights.kind.media", "image"],
          ["traceAssistant.filters.sort", ""],
        ])
          await expect(
            filters.getByRole("combobox", { name: uiText(language, key) })
          ).toHaveValue(value)
        await expect(panel.getByRole("log")).toContainText(
          uiText(language, "traceAssistant.filters.shown")
            .replace("{{shown}}", "4")
            .replace("{{total}}", "4")
        )
      }
      await ask(request)
      await expectComplete([])
      await panel
        .getByRole("button", { name: uiText(language, "traceAssistant.clear") })
        .click()
      await ask(ranking)
      await expect(citations).toHaveText(refsAre([3, 4]))
      await expect(
        filters.getByRole("combobox", {
          name: uiText(language, "traceAssistant.filters.sort"),
        })
      ).toHaveValue("tokens")
      await ask(request)
      await expectComplete([3, 4])
      expect(requests).toEqual([])
      expect(remote).toEqual([])
      expect(fixture.unexpected).toEqual([])
    }
  )
}

for (const [language, ranking, request] of [
  [
    "zh-CN",
    "哪些图片工具的 Token 用量最多？",
    "显示所有这些带图片的调用，不限状态。",
  ],
  [
    "en-US",
    "Which image tool used the most tokens?",
    "Show all those calls with images regardless of status.",
  ],
] as const) {
  test(
    "local intent review: quantified reference keeps the selected scope " +
      language,
    async ({ page }) => {
      const { ask, panel, citations, requests, remote, fixture } =
        await openAssistant(page, reviewSpans, "", language)
      const filters = panel.getByTestId("call-filters")
      const type = filters.getByRole("combobox", {
        name: uiText(language, "traceAssistant.filters.callType"),
      })
      const status = filters.getByRole("combobox", {
        name: uiText(language, "traceAssistant.insights.field.status"),
      })
      const order = filters.getByRole("combobox", {
        name: uiText(language, "traceAssistant.filters.sort"),
      })
      await ask(ranking)
      await expect(citations).toHaveText(refsAre([3, 4]))
      await type.selectOption("tool:image.publish")
      await status.selectOption("error")
      await expect(citations).toHaveText(refsAre([3]))
      await ask(request)
      await expect(citations).toHaveText(refsAre([3, 3]))
      await expect(type).toHaveValue("tool:image.publish")
      await expect(status).toHaveValue("")
      await expect(order).toHaveValue("tokens")
      expect(requests).toEqual([])
      expect(remote).toEqual([])
      expect(fixture.unexpected).toEqual([])
    }
  )
}
