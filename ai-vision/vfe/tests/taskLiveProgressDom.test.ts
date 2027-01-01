import assert from "node:assert/strict"
import { existsSync, readFileSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, resolve } from "node:path"
import test, { mock } from "node:test"
import { setImmediate as immediate } from "node:timers/promises"
import { fileURLToPath } from "node:url"
import { createInstance } from "i18next"
import { JSDOM } from "jsdom"
import { act, createElement, type ComponentType, type ReactNode } from "react"
import ts from "typescript"

const require = createRequire(import.meta.url)
const sourceRoot = fileURLToPath(new URL("../src/", import.meta.url))
const dom = new JSDOM("<div id='root'></div>", { url: "https://test.invalid" })
for (const name of ["window", "document", "HTMLElement", "sessionStorage"])
  Object.defineProperty(globalThis, name, {
    configurable: true,
    value: name === "window" ? dom.window : dom.window[name],
  })
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
// The component and the Query client must follow the same simulated clock.
Object.assign(dom.window, {
  setInterval: (...args: Parameters<typeof setInterval>) =>
    globalThis.setInterval(...args),
  clearInterval: (timer: ReturnType<typeof setInterval>) =>
    globalThis.clearInterval(timer),
})
const { createRoot } =
  require("react-dom/client") as typeof import("react-dom/client")
const { QueryClient, QueryClientProvider } =
  require("@tanstack/react-query") as typeof import("@tanstack/react-query")

const i18n = createInstance()
await i18n.init({
  lng: "en-US",
  resources: {
    "en-US": {
      translation: JSON.parse(
        readFileSync(resolve(sourceRoot, "i18n/locales/en-US.json"), "utf8")
      ),
    },
  },
  interpolation: { escapeValue: false },
})

function load(file: string, cache = new Map<string, unknown>()) {
  const path = resolve(sourceRoot, file)
  if (cache.has(path)) return cache.get(path) as Record<string, unknown>
  const exports: Record<string, unknown> = {}
  cache.set(path, exports)
  const code = ts.transpileModule(readFileSync(path, "utf8"), {
    fileName: path,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText
  const plain = new Proxy(
    {},
    {
      get:
        () =>
        ({ children, open }: { children?: ReactNode; open?: boolean }) =>
          open === false ? null : createElement("div", null, children),
    }
  )
  new Function("require", "exports", code)((name: string) => {
    if (name === "react-i18next")
      return { useTranslation: () => ({ t: i18n.t, i18n }) }
    if (name === "react-router-dom") return { Link: () => null }
    if (name === "@/i18n") return { isChineseLocale: () => false }
    if (name === "@/contexts/UserContext")
      return { useUser: () => ({ user: { user_uuid: "user" } }) }
    if (name === "@/contexts/SpaceContext")
      return { useSpace: () => ({ currentSpace: null }) }
    if (name === "@/contexts/AgentContext")
      return { useAgent: () => ({ currentAgent: null }) }
    if (/^@\/components\/(ui|dialogs)\//.test(name)) return plain
    if (name.startsWith("@/") || name.startsWith(".")) {
      const base = name.startsWith("@/")
        ? resolve(sourceRoot, name.slice(2))
        : resolve(dirname(path), name)
      const actual = [`${base}.ts`, `${base}.tsx`].find((candidate) =>
        existsSync(candidate)
      )
      assert.ok(actual, name)
      return load(actual, cache)
    }
    return require(name)
  }, exports)
  return exports
}

const { TaskDetailDialog } = load(
  "components/diagnose/job/TaskDetailDialog.tsx"
) as { TaskDetailDialog: ComponentType<Record<string, unknown>> }

type Json = Record<string, unknown>
type Reply = { status?: number; headers?: Record<string, string>; body: Json }

function progress(completed: number, overrides: Json = {}): Json {
  return {
    attempt: 2,
    sequence: completed,
    updated_at: "2026-12-31T10:00:00+08:00",
    age_ms: 500,
    stale_after_ms: 15_000,
    stage: "evaluation",
    stage_ms: 4_000,
    elapsed_ms: 60_000,
    samples: { completed, total: 100 },
    checks: { completed: completed * 3 + 2, skipped: 1, total: 300 },
    throughput: {
      window_ms: 30_000,
      samples_per_minute: 12.34,
      checks_per_minute: 37,
    },
    stages: [
      { stage: "trace_loading", wall_ms: 9_000 },
      { stage: "evaluation", wall_ms: 51_000 },
    ],
    cumulative_check_ms: 140_000,
    evaluators: [
      evaluator("policy", "Policy compliance", 50_000, 4_000),
      evaluator("answer", "Answer quality", 45_000, null),
      evaluator("tools", "Tool results", 45_000, null, "rule"),
    ],
    evaluator_count: 3,
    slowest: {
      stage: "evaluation",
      evaluator_uuid: "policy",
      spent_ms: 29_000,
    },
    ...overrides,
  }
}

function evaluator(
  uuid: string,
  name: string,
  work_ms: number,
  current_call_ms: number | null,
  mode = "llm"
): Json {
  return {
    uuid,
    name,
    mode,
    completed: 40,
    skipped: 0,
    work_ms,
    current_call_ms,
  }
}

function running(live: Json | null, overrides: Json = {}): Reply {
  return {
    body: {
      code: 0,
      data: {
        uuid: "task",
        job_uuid: "job",
        status: "running",
        worker: "worker",
        scheduled_at: "2026-12-31T10:00:00+08:00",
        started_at: "2026-12-31T10:00:00+08:00",
        finished_at: null,
        attempt: 2,
        msg: "",
        stats: null,
        progress: live,
        ...overrides,
      },
    },
  }
}

const succeeded = running(null, {
  status: "succeeded",
  finished_at: "2026-12-31T10:05:00+08:00",
  stats: {
    source: { total: 100 },
    diagnosers: {
      policy: { quality: { total: 100, good: 97, bad: 3, failed: 0 } },
    },
  },
})
const failure = (
  status: number,
  body: Json,
  headers?: Record<string, string>
) => ({ status, body, headers }) satisfies Reply

// Finish pending promises, and the immediate timers that Query uses to notify.
const settle = () =>
  act(async () => {
    for (let index = 0; index < 4; index++) {
      for (let turn = 0; turn < 5; turn++) await immediate()
      mock.timers.tick(1)
    }
  })

async function open(replies: (Reply | Error)[]) {
  mock.timers.reset()
  mock.timers.enable({
    apis: ["setTimeout", "setInterval", "Date"],
    now: Date.parse("2026-12-31T09:00:00+08:00"),
  })
  let taskReads = 0
  globalThis.fetch = (async (input: string) => {
    let reply: Reply | Error | undefined
    if (input.endsWith("/auth/refresh")) reply = failure(503, {})
    else {
      assert.equal(input, "/api/v1/spaces/space/diagnose/tasks/task")
      reply = replies[taskReads++]
    }
    assert.ok(reply, "unexpected extra read")
    if (reply instanceof Error) throw reply
    return new Response(JSON.stringify(reply.body), {
      status: reply.status ?? 200,
      headers: { "Content-Type": "application/json", ...reply.headers },
    })
  }) as typeof fetch
  const container = document.createElement("div")
  document.body.append(container)
  const root = createRoot(container)
  const client = new QueryClient()
  await act(async () =>
    root.render(
      createElement(
        QueryClientProvider,
        { client },
        createElement(TaskDetailDialog, {
          spaceId: "space",
          job: null,
          taskUuid: "task",
          onClose: () => {},
        })
      )
    )
  )
  await settle()
  return {
    text: () => container.textContent ?? "",
    container,
    reads: () => taskReads,
    async advance(ms: number) {
      // Small steps let each response schedule the next read.
      for (let passed = 0; passed < ms; passed += 500) {
        await act(async () => mock.timers.tick(Math.min(500, ms - passed)))
        await settle()
      }
    },
    async close() {
      await act(async () => root.unmount())
      client.clear()
      container.remove()
      mock.timers.reset()
    },
  }
}

const RECONNECTING = "Showing the last received figures while reconnecting"
const LOAD_FAILED = "Task does not exist or is invalid"

test("a running task shows separate samples, checks, work and wall time", async () => {
  const view = await open([
    running(progress(40)),
    running(progress(60)),
    succeeded,
  ])
  for (const expected of [
    "Attempt 2",
    "Samples40 / 100",
    "Checks122 / 300 (1 skipped)",
    "12.3 samples/min, 37 checks/min",
    "Elapsed time1.0 min",
    "Evaluator time, summed2.3 min",
    "Slowest in the last 30 s: Policy compliance (LLM judge) (29.0 s)",
  ])
    assert.ok(view.text().includes(expected), `${expected}: ${view.text()}`)
  const slowest = view.container.querySelectorAll("[data-slowest]")
  assert.equal(slowest.length, 1)
  assert.match(slowest[0].textContent ?? "", /Policy compliance.*4\.0 s/)

  await view.advance(2_000)
  assert.ok(view.text().includes("Samples60 / 100"))
  await view.advance(2_000)
  // Only final statistics remain, and polling has ended.
  assert.ok(!view.text().includes("Live progress"))
  assert.ok(view.text().includes("Selected 100 Traces"), view.text())
  await view.advance(60_000)
  assert.equal(view.reads(), 3)
  await view.close()
})

test("slow Trace retrieval is shown as the affected stage", async () => {
  const view = await open([
    running(
      progress(0, {
        sequence: 1,
        stage: "trace_loading",
        checks: { completed: 0, skipped: 0, total: 300 },
        slowest: {
          stage: "trace_loading",
          evaluator_uuid: null,
          spent_ms: 28_000,
        },
      })
    ),
  ])
  assert.ok(
    view.text().includes("30 s: Trace retrieval: loading content (28.0 s)")
  )
  const slowest = view.container.querySelectorAll("[data-slowest]")
  assert.equal(slowest.length, 1)
  assert.match(slowest[0].textContent ?? "", /Trace retrieval/)
  await view.close()
})

for (const [name, reply, delay] of [
  [
    "HTTP 429 with Retry-After",
    failure(429, { code: 429, message: "slow down" }, { "Retry-After": "7" }),
    7_000,
  ],
  ["HTTP 503", failure(503, { code: 503, message: "restarting" }), 2_000],
  [
    "AgentLens unreachable from the platform",
    failure(400, { code: 5001, message: "failed", data: null }),
    2_000,
  ],
  ["a network failure", new TypeError("Failed to fetch"), 2_000],
  [
    "an unavailable session refresh",
    failure(401, { code: 401, message: "expired" }),
    2_000,
  ],
] as const)
  test(`${name}: the last progress stays visible until polling recovers`, async () => {
    const view = await open([running(progress(40)), reply, reply, succeeded])
    await view.advance(2_000)
    assert.equal(view.reads(), 2)
    assert.ok(view.text().includes("Samples40 / 100"))
    assert.ok(view.text().includes(RECONNECTING))
    await view.advance(delay - 500)
    assert.equal(view.reads(), 2)
    await view.advance(500)
    assert.equal(view.reads(), 3)
    await view.advance(8_000)
    assert.equal(view.reads(), 4)
    assert.ok(!view.text().includes(RECONNECTING))
    assert.ok(view.text().includes("Selected 100 Traces"))
    await view.close()
  })

for (const [name, reply] of [
  ["revoked access", failure(403, { code: 3002, message: "denied" })],
  ["a deleted task", failure(404, { code: 4040, message: "missing" })],
  [
    "a request that AgentLens rejected",
    failure(400, {
      code: 5001,
      message: "invalid",
      data: { agentlens_code: "unknown", http_status: 400 },
    }),
  ],
] as const)
  test(`${name}: progress is hidden and polling stops`, async () => {
    const view = await open([running(progress(40)), reply])
    await view.advance(60_000)
    assert.equal(view.reads(), 2)
    assert.ok(!view.text().includes("40 / 100"))
    assert.ok(view.text().includes(LOAD_FAILED))
    await view.close()
  })

test("responses from earlier attempts and earlier updates are ignored", async () => {
  const view = await open([
    running(progress(40)),
    running(progress(90, { attempt: 1 }), { attempt: 1 }),
    running(progress(30)),
    running(progress(90, { attempt: 1 }), { attempt: 2 }),
    running(progress(5, { attempt: 3 }), { attempt: 3 }),
    running(progress(90, { attempt: 2 }), { attempt: 2 }),
  ])
  for (let read = 0; read < 2; read++) {
    await view.advance(2_000)
    assert.ok(view.text().includes("Attempt 2"))
    assert.ok(view.text().includes("Samples40 / 100"))
  }
  // The task moved on, but the attached snapshot belongs to another attempt.
  await view.advance(2_000)
  assert.ok(view.text().includes("No progress has been reported"))
  for (let read = 0; read < 2; read++) {
    await view.advance(2_000)
    assert.ok(view.text().includes("Attempt 3"))
    assert.ok(view.text().includes("Samples5 / 100"))
  }
  assert.equal(view.reads(), 6)
  await view.close()
})

test("stale updates are flagged without comparing browser and server clocks", async () => {
  // The browser clock is an hour behind updated_at throughout this file.
  const unreachable = new TypeError("Failed to fetch")
  const view = await open([
    running(progress(40)),
    ...Array.from({ length: 4 }, () => unreachable),
  ])
  assert.ok(view.text().includes("Last update 1 s ago"))
  assert.equal(view.container.querySelector("[role=alert]"), null)
  await view.advance(16_000)
  assert.ok(view.text().includes("Last update 16 s ago"))
  assert.ok(
    view.container
      .querySelector("[role=alert]")
      ?.textContent?.includes("may be out of date")
  )
  await view.close()

  // The connection works, but the worker no longer writes.
  const dead = await open([running(progress(40, { age_ms: 20_000 }))])
  assert.ok(dead.container.querySelector("[role=alert]"))
  await dead.close()
})

test("a first read that fails for now keeps trying", async () => {
  const view = await open([
    failure(503, { code: 503, message: "restarting" }),
    running(null, { status: "pending", attempt: 0 }),
    running(null),
  ])
  assert.ok(view.text().includes("Trying again"))
  await view.advance(2_000)
  assert.ok(view.text().includes("Waiting to start"))
  await view.advance(2_000)
  assert.ok(view.text().includes("No progress has been reported"))
  await view.close()
})
