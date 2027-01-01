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
import type * as apiTypes from "../src/lib/api"
import type * as progressTypes from "../src/components/diagnose/job/liveTaskProgress"
import type { TaskDTO } from "../src/components/diagnose/types"
import { fixtureTime, liveTask } from "./liveTaskProgress.fixtures.ts"
import { nativeUiHarness } from "./nativeUiHarness.ts"

const apiModule = nativeUiHarness().load<typeof apiTypes>("lib/api.ts")
const {
  ApiBusinessError,
  ApiAuthRedirectError,
  ApiTokenRefreshUnavailableError,
  api,
} = apiModule
const liveProgress = nativeUiHarness({ "@/lib/api": apiModule }).load<
  typeof progressTypes
>("components/diagnose/job/liveTaskProgress.ts")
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

test("task reads retry transient errors and stop on access and validation errors", () => {
  for (const error of [
    new TypeError("Failed to fetch"),
    new ApiTokenRefreshUnavailableError(),
    new ApiBusinessError(5001, "AgentLens request failed", 400),
    ...[429, 502, 503, 504].map(
      (status) => new ApiBusinessError(status, "Temporary", status)
    ),
  ]) {
    assert.equal(liveProgress.isTransientTaskReadError(error), true)
  }
  for (const error of [
    new ApiAuthRedirectError(),
    new ApiBusinessError(3002, "Space denied"),
    new ApiBusinessError(4220, "Invalid task", 400),
    new ApiTokenRefreshUnavailableError(new Response(null, { status: 404 })),
    ...[401, 403, 404].map(
      (status) => new ApiBusinessError(5001, "Task unavailable", status)
    ),
  ]) {
    assert.equal(liveProgress.isTransientTaskReadError(error), false)
  }
})

test("task retry delay respects both Retry-After formats and caps exponential backoff", () => {
  const now = Date.parse(fixtureTime)
  const error = new ApiBusinessError(429, "Rate limited", 429)
  const delay = (failures: number, header: string, observedAt = now) =>
    liveProgress.taskReadRetryDelay(
      failures,
      new ApiBusinessError(
        429,
        "Rate limited",
        429,
        undefined,
        header,
        observedAt
      ),
      now
    )
  assert.equal(delay(2, "1"), 1_000)
  assert.equal(delay(2, "10", now - 3_000), 7_000)
  assert.equal(delay(2, new Date(now + 4_000).toUTCString()), 4_000)
  assert.equal(delay(2, new Date(now - 4_000).toUTCString()), 1_000)
  assert.equal(delay(0, "600"), 60_000)
  assert.equal(delay(0, "0"), 1_000)
  assert.equal(delay(0, "-2"), 2_500)
  assert.equal(delay(0, "December 1, 2026"), 2_500)
  const refreshError = new ApiTokenRefreshUnavailableError(
    new Response(null, { status: 429, headers: { "Retry-After": "4" } })
  )
  assert.equal(liveProgress.isTransientTaskReadError(refreshError), true)
  assert.equal(
    liveProgress.taskReadRetryDelay(
      0,
      refreshError,
      refreshError.retryAfterObservedAt
    ),
    4_000
  )
  assert.deepEqual(
    [0, 1, 2, 3, 4, 5, 30].map((failures) =>
      liveProgress.taskReadRetryDelay(failures, error, now)
    ),
    [2_500, 5_000, 10_000, 20_000, 40_000, 60_000, 60_000]
  )
})

for (const isJson of [true, false]) {
  test(`task HTTP errors preserve Retry-After from ${isJson ? "JSON" : "plain-text"} responses`, async (t) => {
    t.mock.method(
      globalThis,
      "fetch",
      async () =>
        new Response(
          isJson
            ? JSON.stringify({ code: 429, message: "Rate limited" })
            : "Rate limited",
          {
            status: 429,
            headers: { "Retry-After": "1" },
          }
        )
    )
    await assert.rejects(
      api.get("/spaces/space-a/diagnose/tasks/task-a"),
      (
        error: Error & {
          statusCode?: number
          retryAfter?: string
          retryAfterObservedAt?: number
        }
      ) => {
        assert.equal(error.statusCode, 429)
        assert.equal(error.retryAfter, "1")
        assert.equal(liveProgress.isTransientTaskReadError(error), true)
        assert.equal(
          liveProgress.taskReadRetryDelay(0, error, error.retryAfterObservedAt),
          1_000
        )
        return true
      }
    )
  })
}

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
