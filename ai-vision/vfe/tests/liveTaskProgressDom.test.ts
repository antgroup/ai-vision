import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { createRequire } from "node:module"
import test from "node:test"
import { createInstance } from "i18next"
import { JSDOM } from "jsdom"
import { createElement, type ComponentType } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import * as reactI18next from "react-i18next"
import ts from "typescript"
import * as liveProgress from "../src/components/diagnose/job/liveTaskProgress.ts"
import type { TaskDTO } from "../src/components/diagnose/types"
import { fixtureTime, liveTask } from "./liveTaskProgress.fixtures.ts"

const require = createRequire(import.meta.url)
const path = new URL(
  "../src/components/diagnose/job/TaskLiveProgress.tsx",
  import.meta.url
)
const transpiled = ts.transpileModule(readFileSync(path, "utf8"), {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
    jsx: ts.JsxEmit.ReactJSX,
  },
}).outputText
const exports: { TaskLiveProgress?: ComponentType<{ task: TaskDTO }> } = {}
new Function("require", "exports", transpiled)((name: string) => {
  if (name === "./liveTaskProgress") return liveProgress
  if (name === "react-i18next") return reactI18next
  if (name === "@/lib/utils")
    return { cn: (...items: unknown[]) => items.filter(Boolean).join(" ") }
  if (name === "@/components/ui/badge") {
    return {
      Badge: ({ children, role }: { children: string; role?: string }) =>
        createElement("span", { role }, children),
    }
  }
  return require(name)
}, exports)
const TaskLiveProgress = exports.TaskLiveProgress!

test("attempt and snapshot ordering survive stale and terminal responses", () => {
  const current = liveTask("judge")
  const older = liveTask("retrieval")
  older.attempt = older.progress.attempt = 1
  assert.equal(liveProgress.newestTaskResponse(current, older), current)
  assert.equal(liveProgress.newestTaskResponse(older, current), current)
  older.attempt = older.progress.attempt = 2
  older.progress.updated_at = "2026-12-01T09:59:59Z"
  assert.equal(liveProgress.newestTaskResponse(current, older), current)
  const complete = { ...current, status: "succeeded" as const }
  assert.equal(liveProgress.newestTaskResponse(current, complete), complete)
  assert.equal(liveProgress.newestTaskResponse(complete, current), complete)
  assert.equal(liveProgress.currentTaskProgress(complete), null)
  assert.equal(
    liveProgress.currentTaskProgress({ ...current, attempt: 3 }),
    null
  )
})

test("progress becomes stale at 15 seconds", () => {
  const timestamp = Date.parse(fixtureTime)
  assert.equal(
    liveProgress.isTaskUpdateStale(fixtureTime, timestamp + 14_999),
    false
  )
  assert.equal(
    liveProgress.isTaskUpdateStale(fixtureTime, timestamp + 15_000),
    true
  )
})

for (const [locale, samples, checks, work, wall, slow] of [
  [
    "en-US",
    "Samples",
    "Checks",
    "Cumulative parallel work",
    "Wall time",
    "Slowest stage",
  ],
  ["zh-CN", "样本", "检查", "并行工作累计耗时", "实际经过时间", "最慢阶段"],
  [
    "ja-JP",
    "サンプル",
    "チェック",
    "並列処理の累積時間",
    "実経過時間",
    "最も時間のかかったステージ",
  ],
]) {
  test(`${locale} renders localized counters, stale status, and separate timings`, async () => {
    const i18n = createInstance()
    const translation = JSON.parse(
      readFileSync(
        new URL(`../src/i18n/locales/${locale}.json`, import.meta.url),
        "utf8"
      )
    )
    await i18n.init({ lng: locale, resources: { [locale]: { translation } } })
    const task = liveTask("judge")
    task.progress.updated_at = new Date(Date.now() - 30_000).toISOString()
    const markup = renderToStaticMarkup(
      createElement(
        reactI18next.I18nextProvider,
        { i18n },
        createElement(TaskLiveProgress, { task })
      )
    )
    const { window } = new JSDOM(markup)
    const { document } = window
    const sampleBar = document.querySelector(
      `progress[aria-label="${samples}"]`
    )
    const checkBar = document.querySelector(`progress[aria-label="${checks}"]`)
    assert.equal(sampleBar?.getAttribute("value"), "40")
    assert.equal(sampleBar?.getAttribute("max"), "100")
    assert.equal(checkBar?.getAttribute("value"), "122")
    assert.equal(checkBar?.getAttribute("max"), "300")
    assert.ok(document.querySelector('[role="status"]')?.textContent)
    const highlighted = [...document.querySelectorAll("h5")].find(
      (node) => node.textContent === "Answer grounding"
    )!.parentElement!.parentElement!
    assert.ok(highlighted.textContent?.includes(slow))
    assert.ok(highlighted.textContent?.includes(work))
    assert.ok(highlighted.textContent?.includes(wall))
    window.close()
  })
}
