import { expect, test } from "@playwright/test"
import { prepare, publicTrace, trace, uiText } from "./traceLabs.fixtures"

const example = trace.spans.find((span) => span.span_id === "plain")!
const directory = "/example/skills/check"

function shell(id: string, second: number, command: string) {
  return {
    ...example,
    name: id,
    span_id: id,
    start_time_unix_nano: `2026-10-16T00:00:0${second}.000Z`,
    end_time_unix_nano: `2026-10-16T00:00:0${second}.100Z`,
    attributes: {
      "gen_ai.span.kind": "TOOL",
      "gen_ai.tool.name": "shell",
      "gen_ai.turn.id": "turn",
      "gen_ai.skill.name": "check",
      "gen_ai.tool.call.arguments": JSON.stringify({ command }),
      "gen_ai.tool.call.result": '{"exit_code":0}',
    },
  }
}

test("Skill association opens the owning command with its Skill card", async ({ page }) => {
  await prepare(page, "zh-CN")
  const operations = ["cat references/marker.md", "python scripts/check.py"].map(
    (command, index) => {
      const span = shell(`related-${index}`, index + 1, command)
      return {
        ...span,
        attributes: {
          ...span.attributes,
          "gen_ai.operation.name": "execute_tool",
          "gen_ai.tool.name": "exec_command",
          "gen_ai.tool.call.result": '{"exit_code":0,"stdout":"marker-ok"}',
        },
      }
    }
  )
  await publicTrace(page, { ...trace, spans: [trace.spans[0], ...operations] })
  await page.getByTestId("native-trace-root").getByText("check", { exact: true }).click()
  await page.getByText("关联操作 #1", { exact: true }).click()
  const detail = page.getByTestId("native-span-detail")
  await expect(detail).toHaveAttribute("data-span-id", "related-0")
  const card = detail
    .locator('section[data-variant="detail"]')
    .filter({ hasText: "Skill 详情" })
  await expect(card.getByText("check", { exact: true })).toBeVisible()
  const call = card.locator("[data-skill-call-details]")
  await expect(call.getByText("exec_command", { exact: true })).toBeVisible()
  await expect(call.getByText("cat references/marker.md")).toBeVisible()
  await expect(call.getByText("marker-ok")).toBeVisible()
  await expect(detail.getByText("工具调用重点", { exact: true })).toHaveCount(0)
})

for (const [language, theme] of [
  ["zh-CN", "light"],
  ["en-US", "dark"],
  ["ja-JP", "light"],
]) {
  test(`${language} ${theme}: normalized Pilot calls retain their source and count model usage once`, async ({
    page,
  }) => {
    await prepare(page, language)
    await page.addInitScript(
      (value) => localStorage.setItem("theme", value),
      theme
    )
    const unexpected = await publicTrace(
      page,
      {
        ...trace,
        spans: [
          ...trace.spans.map((span) =>
            span.span_id === "root"
              ? {
                  ...span,
                  attributes: {
                    "gen_ai.span.kind": "AGENT",
                    "gen_ai.usage.total_tokens": 15,
                  },
                }
              : span
          ),
          {
            ...example,
            name: "execute_tool search_memory",
            span_id: "memory",
            attributes: {
              "gen_ai.span.kind": "TOOL",
              "gen_ai.tool.name": "search_memory",
              "gen_ai.tool.type": "function",
              "agentic.tool.type": "mcp",
              "agentic.tool.raw_name": "mcp__powercontext__search_memory",
              "gen_ai.tool.call.result":
                'Wall time: 0.03 seconds\nOutput:\n{"hits":[{"memory":{"text":"sample entry"}}]}',
            },
            status: { code: "UNSET", message: "" },
          },
          shell("entry", 3, `cat ${directory}/SKILL.md`),
          shell("reference", 4, `cat ${directory}/references/guide.md`),
          shell("script", 5, `python3 ${directory}/scripts/check.py`),
        ],
      },
      "Example"
    )
    const row = (id: string) =>
      page.locator(`[data-testid="native-chain-span"][data-span-id="${id}"]`)
    const detail = page.getByTestId("native-span-detail")
    await expect(row("root").getByText("15", { exact: true })).toBeVisible()
    await row("mcp").click()
    await expect(
      detail.getByRole("heading", {
        name: uiText(language, "labs.mcp.span.title"),
        exact: true,
      })
    ).toBeVisible()
    await row("memory").click()
    await expect(
      detail.getByRole("heading", {
        name: uiText(language, "labs.memory.span.title"),
        exact: true,
      })
    ).toBeVisible()
    await expect(detail.locator("[data-memory-result]")).toContainText(
      "sample entry"
    )
    await row("entry").click()
    await expect(
      detail.getByText("references/guide.md", { exact: false }).first()
    ).toBeVisible()
    const script = detail.getByRole("button", { name: /scripts\/check\.py/ })
    await expect(script).toBeVisible()
    await script.click()
    await expect(detail).toHaveAttribute("data-span-id", "script")
    expect(unexpected).toEqual([])
  })
}
