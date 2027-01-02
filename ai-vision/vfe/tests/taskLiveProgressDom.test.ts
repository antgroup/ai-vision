import assert from "node:assert/strict"
import test from "node:test"
import { readFileSync, existsSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, resolve } from "node:path"
import { fileURLToPath } from "node:url"
import { JSDOM } from "jsdom"
import { createInstance } from "i18next"
import React, { act, createElement } from "react"
import ts from "typescript"

import {
  TASK_LIVE_POLL_INTERVAL_MS,
  acceptTaskUpdate,
  formatProgressDurationMs,
  formatThroughputRate,
  isPermanentPollError,
  isProgressStale,
  progressPercent,
  resolveTaskPollInterval,
  sanitizeTaskProgress,
} from "../src/components/diagnose/taskProgress.ts"
import type {
  TaskDTO,
  TaskProgressDTO,
} from "../src/components/diagnose/types.ts"

const require = createRequire(import.meta.url)
const sourceRoot = fileURLToPath(new URL("../src/", import.meta.url))

function localeResource(locale: string) {
  return JSON.parse(
    readFileSync(resolve(sourceRoot, "i18n/locales", `${locale}.json`), "utf8")
  )
}

function sampleProgress(
  overrides: Partial<TaskProgressDTO> = {}
): TaskProgressDTO {
  return {
    attempt: 2,
    sequence: 4,
    phase: "evaluating",
    started_at: "2026-12-01T00:58:00.000Z",
    updated_at: "2026-12-01T00:59:55.000Z",
    stale: false,
    stale_after_sec: 60,
    samples: { total: 100, completed: 40, in_progress: 2, failed: 1 },
    checks: {
      total: 300,
      completed: 120,
      evaluated: 112,
      skipped: 6,
      failed: 2,
      in_progress: 3,
    },
    timing: {
      wall_elapsed_ms: 12_400,
      cumulative_work_ms: 31_000,
      parallelism_ratio: 2.5,
    },
    throughput: {
      window_sec: 30,
      samples_per_sec: 3.25,
      checks_per_sec: 9.75,
    },
    stages: [
      {
        stage: "trace_retrieval",
        wall_ms: 1_200,
        cumulative_ms: 1_200,
        count: 4,
        avg_ms: 300,
        max_ms: 420,
        share_pct: 9.7,
        active: false,
      },
      {
        stage: "pre_evaluation",
        wall_ms: 120,
        cumulative_ms: 120,
        count: 40,
        avg_ms: 3,
        max_ms: 8,
        share_pct: 1.0,
        active: false,
      },
      {
        stage: "trace_projection",
        wall_ms: 280,
        cumulative_ms: 280,
        count: 40,
        avg_ms: 7,
        max_ms: 18,
        share_pct: 2.3,
        active: false,
      },
      {
        stage: "evaluator_execution",
        wall_ms: 10_600,
        cumulative_ms: 29_200,
        count: 120,
        avg_ms: 243.3,
        max_ms: 1_850,
        share_pct: 85.5,
        active: true,
      },
      {
        stage: "record_persistence",
        wall_ms: 200,
        cumulative_ms: 200,
        count: 114,
        avg_ms: 1.8,
        max_ms: 12,
        share_pct: 1.6,
        active: false,
      },
    ],
    evaluators: [
      {
        diagnoser_uuid: "dg-rule",
        name: "Tool Success",
        mode: "rule",
        model_name: null,
        completed: 40,
        skipped: 0,
        failed: 0,
        in_progress: 0,
        cumulative_ms: 180,
        avg_ms: 4.5,
        max_ms: 14,
        share_pct: 0.6,
      },
      {
        diagnoser_uuid: "dg-llm-fast",
        name: "Fast LLM Judge",
        mode: "llm",
        model_name: "fast-judge-v1",
        completed: 40,
        skipped: 6,
        failed: 0,
        in_progress: 1,
        cumulative_ms: 3_620,
        avg_ms: 90.5,
        max_ms: 210,
        share_pct: 12.4,
      },
      {
        diagnoser_uuid: "dg-llm-slow",
        name: "Deep Reasoning Judge",
        mode: "llm",
        model_name: "deep-reasoner-70b",
        completed: 40,
        skipped: 0,
        failed: 2,
        in_progress: 2,
        cumulative_ms: 25_400,
        avg_ms: 635.0,
        max_ms: 1_850,
        share_pct: 87.0,
      },
    ],
    bottleneck: {
      kind: "evaluator",
      stage: "evaluator_execution",
      diagnoser_uuid: "dg-llm-slow",
      label: "Deep Reasoning Judge",
      mode: "llm",
      model_name: "deep-reasoner-70b",
      elapsed_ms: 25_400,
      share_pct: 87.0,
      stage_share_pct: 85.5,
    },
    ...overrides,
  }
}

function sampleTask(overrides: Partial<TaskDTO> = {}): TaskDTO {
  return {
    uuid: "t-live-001",
    job_uuid: "job-001",
    status: "running",
    worker: "worker-a/10.0.0.1",
    scheduled_at: "2026-12-01T00:57:00.000Z",
    started_at: "2026-12-01T00:58:00.000Z",
    finished_at: null,
    attempt: 2,
    msg: "",
    stats: null,
    progress: sampleProgress(),
    gmt_create: "2026-12-01T00:57:00.000Z",
    gmt_modified: "2026-12-01T00:59:55.000Z",
    ...overrides,
  }
}

test("acceptTaskUpdate rejects stale attempts, lower sequences, and terminal regressions", () => {
  const attempt2Seq4 = sampleTask({
    attempt: 2,
    progress: sampleProgress({ attempt: 2, sequence: 4 }),
  })

  // Stale attempt 1 after attempt 2 is ignored.
  const staleAttempt1 = sampleTask({
    attempt: 1,
    progress: sampleProgress({ attempt: 1, sequence: 99 }),
  })
  assert.equal(acceptTaskUpdate(attempt2Seq4, staleAttempt1), attempt2Seq4)

  // Out-of-order lower sequence in same attempt is ignored.
  const olderSeq = sampleTask({
    attempt: 2,
    progress: sampleProgress({ attempt: 2, sequence: 2 }),
  })
  assert.equal(acceptTaskUpdate(attempt2Seq4, olderSeq), attempt2Seq4)

  // Higher sequence in same attempt is accepted.
  const newerSeq = sampleTask({
    attempt: 2,
    progress: sampleProgress({ attempt: 2, sequence: 5 }),
  })
  assert.equal(acceptTaskUpdate(attempt2Seq4, newerSeq), newerSeq)

  // Terminal state is never regressed back to running on the same attempt.
  const terminal = sampleTask({
    attempt: 2,
    status: "succeeded",
    finished_at: "2026-12-01T01:00:10.000Z",
    progress: sampleProgress({ attempt: 2, sequence: 6, phase: "completed" }),
  })
  assert.equal(acceptTaskUpdate(terminal, newerSeq), terminal)

  // New attempt 3 supersedes earlier attempt 2.
  const attempt3 = sampleTask({
    attempt: 3,
    progress: sampleProgress({ attempt: 3, sequence: 1 }),
  })
  assert.equal(acceptTaskUpdate(attempt2Seq4, attempt3), attempt3)

  // Progress from an older attempt attached to a higher-attempt task is stripped.
  const mismatched = sanitizeTaskProgress(
    sampleTask({
      attempt: 3,
      progress: sampleProgress({ attempt: 2, sequence: 10 }),
    })
  )
  assert.equal(mismatched.progress, null)
})

test("isProgressStale trusts server-derived stale flag without client clock skew false positives", () => {
  const runningFreshServer = sampleTask({
    progress: sampleProgress({
      // Even if updated_at looks hours old to a skewed client clock, server stale=false wins.
      updated_at: "2020-01-01T00:00:00.000Z",
      stale: false,
    }),
  })
  const runningStaleServer = sampleTask({
    progress: sampleProgress({ stale: true }),
  })

  assert.equal(isProgressStale(runningFreshServer), false)
  assert.equal(isProgressStale(runningStaleServer), true)
  assert.equal(
    isProgressStale({ ...runningStaleServer, status: "succeeded" }),
    false
  )
  assert.equal(progressPercent(40, 100), 40)
  assert.equal(progressPercent(5, null), null)
  assert.equal(formatProgressDurationMs(420), "420 ms")
  assert.equal(formatProgressDurationMs(12_400), "12.4 s")
  assert.equal(formatProgressDurationMs(125_000), "2m 5s")
  assert.equal(formatThroughputRate(3.25), "3.25")
  assert.equal(formatThroughputRate(125.4), "125")
})

test("resolveTaskPollInterval stops on permanent 4xx/auth errors and prefers guarded acceptedTask over stale responses", () => {
  const authRedirectErr = Object.assign(new Error("Authentication failed"), {
    name: "ApiAuthRedirectError",
  })
  const err401 = Object.assign(new Error("Unauthorized"), { statusCode: 401 })
  const err403 = Object.assign(new Error("Forbidden"), { statusCode: 403 })
  const err404 = Object.assign(new Error("Not Found"), { statusCode: 404 })
  const err429 = Object.assign(new Error("Rate limited"), { statusCode: 429 })
  const err503 = Object.assign(new Error("Unavailable"), { statusCode: 503 })
  const bizForbidden = Object.assign(new Error("Forbidden"), {
    name: "ApiBusinessError",
    code: 3002,
  })

  assert.equal(isPermanentPollError(authRedirectErr), true)
  assert.equal(isPermanentPollError(err401), true)
  assert.equal(isPermanentPollError(err403), true)
  assert.equal(isPermanentPollError(err404), true)
  assert.equal(isPermanentPollError(bizForbidden), true)
  assert.equal(isPermanentPollError(err429), false)
  assert.equal(isPermanentPollError(err503), false)

  const running = sampleTask({ status: "running", attempt: 2 })
  const terminal = sampleTask({
    status: "succeeded",
    attempt: 2,
    finished_at: "2026-12-01T01:00:10.000Z",
  })
  const staleRunning = sampleTask({ status: "running", attempt: 1 })

  // Transient 503 keeps polling while task is active.
  assert.equal(
    resolveTaskPollInterval(running.uuid, running, running, err503),
    TASK_LIVE_POLL_INTERVAL_MS
  )
  // Permanent 401/403/404 and auth redirects immediately halt polling.
  for (const permanentError of [authRedirectErr, err401, err403, err404]) {
    assert.equal(
      resolveTaskPollInterval(running.uuid, running, running, permanentError),
      false
    )
  }
  // Once acceptedTask reached terminal status, a stale running queryData cannot restart polling.
  assert.equal(
    resolveTaskPollInterval(terminal.uuid, terminal, staleRunning, null),
    false
  )
})

function loadProgressSection(locale: string) {
  const i18n = createInstance()
  i18n.init({
    lng: locale,
    resources: { [locale]: { translation: localeResource(locale) } },
    initImmediate: false,
  })
  const cache = new Map<string, unknown>()
  function load(file: string): Record<string, unknown> {
    const path = resolve(sourceRoot, file)
    if (cache.has(path)) return cache.get(path) as Record<string, unknown>
    const exports = {}
    cache.set(path, exports)
    const code = ts.transpileModule(readFileSync(path, "utf8"), {
      fileName: path,
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.ReactJSX,
      },
    }).outputText
    new Function("require", "exports", code)((name: string) => {
      if (name === "react-i18next") {
        return {
          useTranslation: () => ({
            t: i18n.t.bind(i18n),
            i18n: { resolvedLanguage: locale },
          }),
        }
      }
      if (name === "@/components/ui/badge") {
        return {
          Badge: ({ variant: _variant, ...props }: Record<string, unknown>) => {
            void _variant
            return createElement("span", props)
          },
        }
      }
      if (name === "@/components/ui/button") {
        return {
          Button: ({
            variant: _variant,
            size: _size,
            ...props
          }: Record<string, unknown>) => {
            void _variant
            void _size
            return createElement("button", { type: "button", ...props })
          },
        }
      }
      if (name === "@/lib/utils") {
        return {
          cn: (...values: Array<string | false | null | undefined>) =>
            values.filter(Boolean).join(" "),
        }
      }
      if (name.startsWith("@/") || name.startsWith(".")) {
        const candidate = name.startsWith("@/")
          ? resolve(sourceRoot, name.slice(2))
          : resolve(dirname(path), name)
        const actual = [candidate, candidate + ".ts", candidate + ".tsx"].find(
          (candidatePath) => existsSync(candidatePath)
        )
        if (!actual) throw new Error(`missing dependency ${name}`)
        return load(actual)
      }
      return require(name)
    }, exports)
    return exports
  }
  return load("components/diagnose/job/TaskLiveProgressSection.tsx") as {
    TaskLiveProgressSection: React.FC<{
      task: TaskDTO
      reconnecting?: boolean
      onRetry?: () => void
      nowMs?: number
    }>
  }
}

test("TaskLiveProgressSection renders samples vs checks, wall vs work, bottleneck, stale & reconnect across locales", async () => {
  const dom = new JSDOM(
    "<!doctype html><html><body><div id='root'></div></body></html>",
    {
      url: "https://test.invalid",
    }
  )
  const originals = new Map<string, PropertyDescriptor | undefined>()
  const globals = {
    window: dom.window,
    document: dom.window.document,
    HTMLElement: dom.window.HTMLElement,
    IS_REACT_ACT_ENVIRONMENT: true,
  }
  for (const [key, value] of Object.entries(globals)) {
    originals.set(key, Object.getOwnPropertyDescriptor(globalThis, key))
    Object.defineProperty(globalThis, key, {
      configurable: true,
      writable: true,
      value,
    })
  }
  const { createRoot } =
    require("react-dom/client") as typeof import("react-dom/client")

  try {
    const container = dom.window.document.getElementById("root")!
    const root = createRoot(container)
    let retried = 0
    const handleRetry = () => {
      retried += 1
    }

    for (const [locale, expectedTitle, expectedStale] of [
      ["en-US", "Live Execution Progress", "Stale progress"],
      ["zh-CN", "实时执行进度", "进度停滞"],
      ["ja-JP", "リアルタイム実行進捗", "進捗停滞"],
    ] as const) {
      const { TaskLiveProgressSection } = loadProgressSection(locale)
      await act(async () => {
        root.render(
          createElement(TaskLiveProgressSection, {
            task: sampleTask({
              progress: sampleProgress({ stale: true }),
            }),
            reconnecting: true,
            onRetry: handleRetry,
          })
        )
      })
      const text = container.textContent ?? ""
      assert.ok(text.includes(expectedTitle), `${locale}: missing title`)
      assert.ok(text.includes(expectedStale), `${locale}: missing stale badge`)
      assert.ok(text.includes("40 / 100"), `${locale}: missing sample counts`)
      assert.ok(text.includes("120 / 300"), `${locale}: missing check counts`)
      assert.ok(text.includes("12.4 s"), `${locale}: missing wall time`)
      assert.ok(text.includes("31.0 s"), `${locale}: missing cumulative work`)
      assert.ok(
        text.includes("Deep Reasoning Judge"),
        `${locale}: missing slowest evaluator`
      )
      assert.ok(
        text.includes("deep-reasoner-70b"),
        `${locale}: missing model name`
      )
      assert.ok(
        !text.includes("diagnose.job.progress."),
        `${locale}: leaked raw i18n key`
      )
      const evalRows = Array.from(
        container.querySelectorAll("[data-evaluator-row]")
      ).map((row) => row.getAttribute("data-evaluator-row"))
      assert.deepEqual(
        evalRows,
        ["dg-llm-slow", "dg-llm-fast", "dg-rule"],
        `${locale}: slowest evaluator must sort to top`
      )
      const retryButton = container.querySelector("button")
      assert.ok(retryButton, `${locale}: missing retry button`)
      await act(async () => {
        retryButton.click()
      })
    }
    assert.equal(retried, 3)

    await act(async () => {
      root.unmount()
    })
  } finally {
    for (const [key, descriptor] of originals) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor)
      else Reflect.deleteProperty(globalThis, key)
    }
    dom.window.close()
  }
})
