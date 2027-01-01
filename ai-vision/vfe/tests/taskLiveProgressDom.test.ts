import assert from "node:assert/strict"
import test from "node:test"
import { existsSync, readFileSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, resolve } from "node:path"
import { fileURLToPath } from "node:url"
import { JSDOM } from "jsdom"
import { createInstance } from "i18next"
import { act, createElement, type ReactNode } from "react"
import ts from "typescript"

import type {
  TaskDTO,
  TaskLiveProgress,
} from "../src/components/diagnose/types.ts"
import { liveProgressFixture as progress } from "./taskLiveProgressFixture.ts"

const require = createRequire(import.meta.url)
// React DOM and TanStack Query read browser globals when first loaded.
const bootstrapDOM = new JSDOM("", { url: "https://test.invalid" })
const saved = new Map<string, PropertyDescriptor | undefined>()
for (const [name, value] of Object.entries({
  window: bootstrapDOM.window,
  document: bootstrapDOM.window.document,
})) {
  saved.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
  Object.defineProperty(globalThis, name, {
    configurable: true,
    value,
    writable: true,
  })
}
const { createRoot } =
  require("react-dom/client") as typeof import("react-dom/client")
const { QueryClient, QueryClientProvider, onlineManager } =
  require("@tanstack/react-query") as typeof import("@tanstack/react-query")
for (const [name, descriptor] of saved) {
  if (descriptor) Object.defineProperty(globalThis, name, descriptor)
  else Reflect.deleteProperty(globalThis, name)
}
bootstrapDOM.window.close()

const sourceRoot = fileURLToPath(new URL("../src/", import.meta.url))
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

const { ApiBusinessError } = load("lib/api.ts", {
  "@/lib/schemas/space": {},
}) as typeof import("../src/lib/api.ts")

const shell = (tag: string) => (props: { children?: ReactNode }) =>
  createElement(tag, null, props.children)

function load(
  file: string,
  boundaries: Record<string, unknown>,
  cache = new Map<string, unknown>()
): Record<string, unknown> {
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
    if (name in boundaries) return boundaries[name]
    if (name === "react-i18next")
      return { useTranslation: () => ({ t: i18n.t.bind(i18n), i18n }) }
    if (name.startsWith("@/components/ui/") || name === "lucide-react")
      return new Proxy({}, { get: () => shell("div") })
    if (name.startsWith("@/") || name.startsWith(".")) {
      const candidate = name.startsWith("@/")
        ? resolve(sourceRoot, name.slice(2))
        : resolve(dirname(path), name)
      const actual = [candidate + ".ts", candidate + ".tsx", candidate].find(
        (p) => existsSync(p)
      )
      if (!actual) throw Error(`missing dependency ${name}`)
      return load(actual, boundaries, cache)
    }
    return require(name)
  }, exports)
  return exports
}

// TanStack Query notifies observers on a timer; let it flush inside act.
const tick = () =>
  new Promise((r) => {
    setTimeout(r, 20)
  })

async function mount(node: ReactNode) {
  const dom = new JSDOM("<div id='root'></div>", {
    url: "https://test.invalid",
  })
  const originals = new Map<string, PropertyDescriptor | undefined>()
  for (const [name, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement,
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    originals.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
    Object.defineProperty(globalThis, name, {
      configurable: true,
      value,
      writable: true,
    })
  }
  const root = createRoot(dom.window.document.getElementById("root")!)
  await act(async () => {
    root.render(node)
    await tick()
  })
  return {
    dom,
    text: () => dom.window.document.body.textContent ?? "",
    async unmount() {
      await act(async () => root.unmount())
      for (const [name, descriptor] of originals) {
        if (descriptor) Object.defineProperty(globalThis, name, descriptor)
        else Reflect.deleteProperty(globalThis, name)
      }
      dom.window.close()
    },
  }
}

const { TaskLiveProgressPanel } = load(
  "components/diagnose/job/TaskLiveProgressPanel.tsx",
  {}
) as {
  TaskLiveProgressPanel: (props: Record<string, unknown>) => ReactNode
}

function panel(
  value: TaskLiveProgress,
  props: Record<string, unknown> = {}
): ReactNode {
  return createElement(TaskLiveProgressPanel, {
    progress: value,
    status: "running",
    receivedAt: 1000,
    now: 1000,
    pollFailed: false,
    ...props,
  })
}

test("panel separates samples from checks and wall time from cumulative work", async () => {
  const view = await mount(panel(progress()))
  const doc = view.dom.window.document
  const section = (name: string) =>
    doc.querySelector(`[data-live-progress='${name}']`)?.textContent ?? ""
  assert.match(view.text(), /Attempt #1/)
  assert.match(view.text(), /Evaluation/)
  assert.match(view.text(), /Updated 1s ago/)
  assert.equal(doc.querySelector("time")?.dateTime, progress().updated_at)
  assert.match(section("samples"), /Samples42 \/ 100/)
  assert.match(section("samples"), /Full traces loaded: 100/)
  assert.match(section("checks"), /Checks126 \/ 300/)
  assert.match(
    section("checks"),
    /Evaluated 118 · Pre-evaluated 0 · Skipped 6 · Failed 2 · In progress 3/
  )
  assert.match(section("checks"), /Diagnosers per sample: 3/)
  assert.match(
    section("throughput"),
    /\(30s window\).*90 samples\/min · 270 checks\/min/
  )
  assert.match(section("wall"), /Wall time: 28s/)
  assert.match(section("wall"), /Evaluation27s/)
  assert.match(section("work"), /Total work: 29s/)
  assert.match(section("work"), /Average parallelism: 1\.1×/)
  assert.match(section("work"), /Queue wait: 120ms/)
  assert.match(view.text(), /does not affect quality scores/)
  await view.unmount()

  const empty = progress({ is_final: true, active_stage: "finalizing" })
  empty.samples = { scanned: 0, total: 0, hydrated: 0, completed: 0 }
  empty.checks = { ...empty.checks, planned: 0, completed: 0 }
  const zero = await mount(panel(empty, { status: "succeeded" }))
  assert.match(zero.text(), /Samples0 \/ 0/)
  assert.doesNotMatch(zero.text(), /NaN/)
  const bars = [
    ...zero.dom.window.document.querySelectorAll("[role='progressbar']"),
  ]
  assert.deepEqual(
    bars.map((bar) => bar.getAttribute("aria-valuenow")),
    ["100", "100"]
  )
  await zero.unmount()
})

test("bottleneck card names slow trace retrieval or the slow evaluator", async () => {
  const retrieval = progress({
    bottleneck: {
      kind: "trace_retrieval",
      stage: "trace_hydration",
      stage_share_pct: 75,
      diagnoser_uuid: null,
      diagnoser_name: null,
      evaluator_share_pct: null,
    },
  })
  let view = await mount(panel(retrieval))
  assert.match(
    view.text(),
    /Slowest stage: Slow trace retrieval — Trace loading takes 75% of wall time\./
  )
  await view.unmount()

  view = await mount(panel(progress()))
  assert.match(
    view.text(),
    /Slow evaluator — Hallucination Judge is on the critical path for 99\.1% of evaluation time\./
  )
  await view.unmount()
})

test("panel flags stale and reconnecting updates", async () => {
  let view = await mount(panel(progress({ age_ms: 20_000 })))
  assert.match(view.text(), /No progress update for 20s/)
  await view.unmount()

  view = await mount(panel(progress(), { pollFailed: true }))
  assert.match(view.text(), /Connection lost\. Reconnecting/)
  await view.unmount()

  view = await mount(panel(progress(), { status: "failed" }))
  assert.match(view.text(), /Interrupted — last progress/)
  await view.unmount()
})

function task(overrides: Partial<TaskDTO> = {}): TaskDTO {
  return {
    uuid: "task-1",
    job_uuid: "job-1",
    status: "running",
    worker: "w",
    scheduled_at: "2026-12-31T10:00:00+08:00",
    started_at: "2026-12-31T10:00:00+08:00",
    finished_at: null,
    attempt: 1,
    msg: "",
    stats: null,
    gmt_create: "2026-12-31T10:00:00+08:00",
    gmt_modified: "2026-12-31T10:00:00+08:00",
    live_progress: progress(),
    live_progress_state: "available",
    server_time: "2026-12-31T10:00:28+08:00",
    ...overrides,
  }
}

async function mountDialog(responses: Array<TaskDTO | Error>) {
  const calls: number[] = []
  const { TaskDetailDialog } = load(
    "components/diagnose/job/TaskDetailDialog.tsx",
    {
      "react-router-dom": { Link: shell("a") },
      sonner: { toast: { success() {}, error() {} } },
      "@/lib/api": { ApiBusinessError },
      "@/contexts/UserContext": {
        useUser: () => ({ user: { user_uuid: "u1" } }),
      },
      "@/contexts/SpaceContext": {
        useSpace: () => ({ currentSpace: null }),
      },
      "@/contexts/AgentContext": { useAgent: () => ({ currentAgent: null }) },
      "@/components/dialogs/AlertDialogContent": {
        AlertDialogContent: shell("div"),
      },
      "@/components/dialogs/DialogContent": { DialogContent: shell("div") },
      "../ExecutionTraceLinks": { ExecutionTraceLinks: () => null },
      "../qualityResultsUrl": { qualityResultsUrl: () => "" },
      "../JudgeRequestSummaryView": { JudgeRequestSummaryView: () => null },
      "./TaskOutcomeContent": {
        TaskStatsContent: ({ stats }: { stats: unknown }) =>
          createElement("div", {
            "data-task-stats": JSON.stringify(stats),
          }),
      },
      "../diagnoseApi": {
        getTask: async () => {
          calls.push(calls.length)
          const next = responses[Math.min(calls.length, responses.length) - 1]
          if (next instanceof Error) throw next
          return next
        },
      },
    }
  ) as { TaskDetailDialog: (props: Record<string, unknown>) => ReactNode }
  const client = new QueryClient()
  const view = await mount(
    createElement(
      QueryClientProvider,
      { client },
      createElement(TaskDetailDialog, {
        spaceId: "s1",
        job: null,
        taskUuid: "task-1",
        onClose() {},
      })
    )
  )
  // Wait for the query to go idle instead of a fixed delay; loaded CI hosts are slow.
  const settle = async () => {
    for (let i = 0; i < 250 && (i === 0 || client.isFetching()); i++)
      await act(async () => {
        await tick()
      })
  }
  const poll = async () => {
    await act(async () => {
      await client.refetchQueries()
    })
    await settle()
  }
  await settle()
  return {
    ...view,
    calls,
    poll,
    async unmount() {
      await view.unmount()
      client.clear()
    },
  }
}

const panelOf = (view: { dom: JSDOM }) =>
  view.dom.window.document.querySelector("[data-live-progress-attempt]")

test("dialog backs off on transport failures, resets on recovery and stops on access errors", async (context) => {
  context.mock.timers.enable({ apis: ["setInterval"] })
  const view = await mountDialog([
    task(),
    new ApiBusinessError(5001, "AgentLens request failed", 400, null),
    new Error("network down"),
    new ApiBusinessError(5001, "bad gateway", 502),
    new Error("network down"),
    task(),
    new ApiBusinessError(408, "timeout", 408),
    new ApiBusinessError(429, "busy", 429, null, "21"),
    new ApiBusinessError(3002, "forbidden", 403),
  ])
  const advance = async (ms: number) =>
    act(async () => {
      context.mock.timers.tick(ms)
      await tick()
    })
  const expectPollAfter = async (delay: number) => {
    const before = view.calls.length
    await advance(delay - 1)
    assert.equal(view.calls.length, before)
    await advance(1)
    assert.equal(view.calls.length, before + 1)
  }
  try {
    for (const delay of [2000, 2000, 4000, 8000]) {
      await expectPollAfter(delay)
      assert.ok(panelOf(view))
      assert.match(view.text(), /Connection lost\. Reconnecting/)
    }
    await expectPollAfter(15000)
    assert.doesNotMatch(view.text(), /Reconnecting/)
    await expectPollAfter(2000)
    await expectPollAfter(2000)
    assert.match(view.text(), /Connection lost\. Reconnecting/)
    await act(async () => {
      onlineManager.setOnline(false)
      onlineManager.setOnline(true)
      await tick()
    })
    await expectPollAfter(21000)
    assert.equal(panelOf(view), null)
    assert.match(view.text(), /Task does not exist or is invalid/)
    await advance(16000)
    assert.equal(view.calls.length, 9)
  } finally {
    await view.unmount()
  }
})

test("dialog shows reconnecting while offline polling is paused", async () => {
  const view = await mountDialog([
    task(),
    task({ attempt: 2, live_progress: progress({ attempt: 2 }) }),
  ])
  try {
    onlineManager.setOnline(false)
    await view.poll()
    assert.equal(view.calls.length, 1)
    assert.match(view.text(), /Connection lost\. Reconnecting/)
    await act(async () => {
      onlineManager.setOnline(true)
      await tick()
    })
    assert.match(view.text(), /Attempt #2/)
    assert.doesNotMatch(view.text(), /Reconnecting/)
  } finally {
    onlineManager.setOnline(true)
    await view.unmount()
  }
})

test("unavailable or older snapshots never refresh the age of the retained progress", async (context) => {
  context.mock.timers.enable({ apis: ["Date", "setInterval"], now: 10000 })
  const view = await mountDialog([
    task({ live_progress: progress({ seq: 9, age_ms: 14_500 }) }),
    task({ live_progress: null, live_progress_state: "unavailable" }),
    task({ live_progress: progress({ seq: 3 }) }),
    task({ live_progress: progress({ seq: 10 }) }),
  ])
  try {
    await act(() => context.mock.timers.tick(1000))
    assert.match(view.text(), /No progress update for 15s/)
    await view.poll()
    assert.match(view.text(), /No progress update for 15s/)
    await view.poll()
    assert.match(view.text(), /No progress update for 15s/)
    await view.poll()
    assert.doesNotMatch(view.text(), /No progress update/)
  } finally {
    await view.unmount()
  }
})

test("dialog never steps back to an older attempt or sequence", async () => {
  const view = await mountDialog([
    task({ live_progress: progress({ seq: 9 }) }),
    task({ live_progress: progress({ seq: 3, active_stage: "projection" }) }),
    task({ attempt: 2, live_progress: null }),
    task({
      status: "failed",
      live_progress: progress({ seq: 10, is_final: true }),
    }),
    task({ attempt: 2, live_progress: progress({ attempt: 2, seq: 1 }) }),
    task({ attempt: 1, live_progress: progress({ attempt: 1, seq: 20 }) }),
  ])
  try {
    const header = () =>
      panelOf(view)?.querySelector("header")?.textContent ?? ""
    assert.match(header(), /Evaluation/)
    await view.poll()
    assert.equal(view.calls.length, 2)
    assert.match(header(), /Evaluation/)
    assert.doesNotMatch(header(), /Projection/)
    await view.poll()
    assert.equal(panelOf(view), null)
    await view.poll()
    assert.equal(panelOf(view), null)
    assert.equal(
      view.dom.window.document.querySelector("[data-task-stats]"),
      null
    )
    await view.poll()
    assert.equal(panelOf(view)?.getAttribute("data-live-progress-attempt"), "2")
    await view.poll()
    assert.match(header(), /Attempt #2/)
  } finally {
    await view.unmount()
  }
})

test("running stats and progress from a retired source stay hidden", async () => {
  const stats = { source: { total: 100 }, diagnosers: {} }
  const view = await mountDialog([
    task({ stats }),
    task({ source_data_deleted: true, live_progress: null }),
    task({ status: "succeeded", stats }),
  ])
  const rendered = () =>
    view.dom.window.document.querySelector("[data-task-stats]")
  try {
    assert.ok(panelOf(view))
    assert.equal(rendered(), null)
    await view.poll()
    assert.equal(panelOf(view), null)
    await view.poll()
    assert.equal(panelOf(view), null)
    assert.equal(rendered(), null)
  } finally {
    await view.unmount()
  }
})

test("completion stops polling and shows scores only from final stats", async (context) => {
  context.mock.timers.enable({ apis: ["setInterval"] })
  const stats = { source: { total: 100 }, diagnosers: {} }
  const view = await mountDialog([
    task(),
    task({
      status: "succeeded",
      finished_at: "2026-12-31T10:01:00+08:00",
      stats,
      live_progress: progress({
        is_final: true,
        active_stage: "finalizing",
      }),
    }),
  ])
  try {
    await view.poll()
    assert.ok(panelOf(view))
    assert.match(view.text(), /Finalizing/)
    assert.doesNotMatch(view.text(), /Interrupted/)
    const rendered = view.dom.window.document.querySelector("[data-task-stats]")
    assert.deepEqual(
      JSON.parse(rendered?.getAttribute("data-task-stats") ?? "null"),
      stats
    )
    assert.match(view.text(), /1m0s/)
    await act(async () => {
      context.mock.timers.tick(10_000)
      await tick()
    })
    assert.equal(view.calls.length, 2)
  } finally {
    await view.unmount()
  }
})
