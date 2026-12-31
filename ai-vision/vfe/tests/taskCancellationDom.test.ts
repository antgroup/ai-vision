import assert from "node:assert/strict"
import { existsSync, readFileSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, resolve } from "node:path"
import test, { afterEach, mock } from "node:test"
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
const { createRoot } =
  require("react-dom/client") as typeof import("react-dom/client")
const { QueryClient, QueryClientProvider, notifyManager } =
  require("@tanstack/react-query") as typeof import("@tanstack/react-query")
// Deliver query results without a timer, so that they also arrive while timers are mocked.
notifyManager.setScheduler(queueMicrotask)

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
const label = (key: string) => i18n.t(`diagnose.job.${key}`)

class ApiBusinessError extends Error {
  statusCode: number
  constructor(statusCode: number) {
    super("upstream detail")
    this.statusCode = statusCode
  }
}

type Task = Record<string, unknown>
let task: Task
let cancel: () => Promise<Task>
let reads = 0
let toasts: string[] = []
let permissions: string[] = []

const Plain = ({ children, open }: { children?: ReactNode; open?: boolean }) =>
  open === false ? null : createElement("div", null, children)
const Button = ({
  children,
  disabled,
  onClick,
}: {
  children?: ReactNode
  disabled?: boolean
  onClick?: () => void
}) => createElement("button", { type: "button", disabled, onClick }, children)
const stubs: Record<string, unknown> = {
  "react-i18next": { useTranslation: () => ({ t: i18n.t, i18n }) },
  "react-router-dom": { Link: () => null },
  sonner: {
    toast: {
      success: (message: string) => toasts.push(message),
      error: (message: string) => toasts.push(message),
    },
  },
  "@/i18n": { getCurrentLocale: () => "en-US", isChineseLocale: () => false },
  "@/lib/api": { ApiBusinessError },
  "@/contexts/UserContext": {
    useUser: () => ({ user: { user_uuid: "user" } }),
  },
  "@/contexts/SpaceContext": {
    useSpace: () => ({ currentSpace: { id: "space", permissions } }),
  },
  "@/contexts/AgentContext": { useAgent: () => ({ currentAgent: null }) },
  "@/components/ui/button": { Button },
}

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
  new Function("require", "exports", code)((name: string) => {
    if (name in stubs) return stubs[name]
    if (/(^|\/)diagnoseApi$/.test(name))
      return {
        getTask: async () => {
          reads += 1
          return task
        },
        cancelTask: () => cancel(),
        deleteTask: async () => {},
      }
    if (/^@\/components\/(ui|dialogs)\//.test(name))
      return new Proxy({}, { get: () => Plain })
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

const usage = {
  attempts: 6,
  finished_attempts: 4,
  input_tokens: null,
  output_tokens: 0,
  total_tokens: null,
  usage_known_attempts: { input_tokens: 4, output_tokens: 6, total_tokens: 0 },
  known_token_totals: { input_tokens: 20, output_tokens: 0, total_tokens: 0 },
}
const running: Task = {
  uuid: "task",
  job_uuid: "job",
  status: "running",
  worker: "worker",
  attempt: 1,
  msg: "",
  stats: null,
  scheduled_at: "2026-12-31T10:00:00+08:00",
  started_at: "2026-12-31T10:00:01+08:00",
  finished_at: null,
  judge_usage: usage,
}
const canceling = { ...running, status: "canceling" }
const canceled = {
  ...running,
  status: "canceled",
  finished_at: "2026-12-31T10:01:00+08:00",
}

let unmount = () => {}
afterEach(() => {
  unmount()
  mock.timers.reset()
})

async function settle() {
  for (let index = 0; index < 5; index += 1) await act(() => immediate())
}

async function open(initial: Task, granted = ["diagnosis.job.manage"]) {
  permissions = granted
  task = initial
  reads = 0
  toasts = []
  cancel = async () => assert.fail("no cancellation expected")
  const client = new QueryClient({
    defaultOptions: { mutations: { gcTime: Infinity } },
  })
  const root = createRoot(document.getElementById("root")!)
  unmount = () => {
    act(() => root.unmount())
    client.clear()
  }
  act(() =>
    root.render(
      createElement(
        QueryClientProvider,
        { client },
        createElement(TaskDetailDialog, {
          spaceId: "space",
          taskUuid: "task",
          open: true,
          onClose: () => {},
        })
      )
    )
  )
  await settle()
}

const text = () => document.body.textContent ?? ""
const button = (key: string) =>
  [...document.querySelectorAll("button")].find(
    (element) => element.textContent === label(key)
  )
async function clickCancel() {
  act(() => button("task.cancel")!.click())
  await settle()
}

test("a running task shows accepted, then stopped, without a reload", async () => {
  mock.timers.enable({ apis: ["setTimeout", "setInterval"] })
  await open(running)
  cancel = async () => (task = canceling)
  await clickCancel()

  assert.deepEqual(toasts, [label("task.cancelRequested")])
  assert.match(text(), new RegExp(label("taskStatus.canceling")))
  assert.ok(text().includes(label("task.cancelingHint")))
  assert.equal(button("task.cancel"), undefined)
  assert.equal(button("task.delete"), undefined)

  task = canceled
  act(() => mock.timers.tick(2000))
  await settle()
  assert.ok(text().includes(label("task.canceledHint")))
  assert.ok(!text().includes(label("task.cancelingHint")))
  assert.ok(button("task.delete"))
  const settled = reads
  act(() => mock.timers.tick(10_000))
  await settle()
  assert.equal(reads, settled)
})

test("a queued task is reported as canceled right away", async () => {
  await open({ ...running, status: "pending", started_at: null })
  cancel = async () => (task = { ...canceled, started_at: null })
  await clickCancel()
  assert.deepEqual(toasts, [label("task.cancelSuccess")])
  assert.ok(!text().includes(label("task.canceledHint")))
})

test("a canceled task separates unknown usage from zero", async () => {
  await open(canceled)
  const budget = (key: string) => i18n.t(`diagnose.quick.budget.${key}`)
  const values = Object.fromEntries(
    [...document.querySelectorAll("dl dl > div, section dl > div")].map(
      (row) => [
        row.querySelector("dt")!.textContent,
        row.querySelector("dd")!.textContent,
      ]
    )
  )
  assert.equal(values[label("task.modelUsage.attempts")], "6")
  assert.equal(values[label("task.modelUsage.finished_attempts")], "4")
  assert.equal(values[budget("output_tokens")], "0")
  assert.equal(values[budget("total_tokens")], budget("unknown"))
  assert.equal(
    values[budget("input_tokens")],
    `${budget("unknown")} · ${budget("partial")}: 20 (4/6)`
  )
})

test("a refused cancellation is explained and the current state is loaded", async () => {
  await open(running)
  cancel = async () => {
    task = { ...canceled, status: "succeeded" }
    throw new ApiBusinessError(409)
  }
  await clickCancel()
  assert.deepEqual(toasts, [label("task.cancelConflict")])
  assert.equal(button("task.cancel"), undefined)
})

test("a member without job management sees the state but no cancel action", async () => {
  for (const state of [running, canceling]) {
    await open(state, ["diagnosis.read"])
    assert.ok(text().includes(label(`taskStatus.${state.status}`)))
    assert.equal(button("task.cancel"), undefined)
    unmount()
  }
  unmount = () => {}
})
