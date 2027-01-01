import assert from "node:assert/strict"
import { existsSync, readFileSync } from "node:fs"
import { createRequire } from "node:module"
import path from "node:path"
import test, { after, type TestContext } from "node:test"
import { fileURLToPath } from "node:url"
import { createInstance } from "i18next"
import { JSDOM } from "jsdom"
import { act, createElement, type ComponentProps } from "react"
import ts from "typescript"
import { PILOT_CAPTURE_PREVIEW_TASK } from "../src/pages/onboarding/pilotCapturePreview.ts"

const require = createRequire(import.meta.url)
const sourceRoot = fileURLToPath(new URL("../src", import.meta.url))
const locales = ["zh-CN", "en-US", "ja-JP"]
const i18n = createInstance()
await i18n.init({
  lng: "en-US",
  fallbackLng: false,
  resources: Object.fromEntries(
    locales.map((locale) => [
      locale,
      { translation: require(`../src/i18n/locales/${locale}.json`) },
    ])
  ),
})
const { window } = new JSDOM("<div id='root'></div>", {
  pretendToBeVisual: true,
})
const { document } = window
Object.assign(globalThis, {
  window,
  document,
  HTMLElement: window.HTMLElement,
  HTMLInputElement: window.HTMLInputElement,
  Node: window.Node,
  NodeFilter: window.NodeFilter,
  CustomEvent: window.CustomEvent,
  MutationObserver: window.MutationObserver,
  getComputedStyle: window.getComputedStyle,
  IS_REACT_ACT_ENVIRONMENT: true,
})
after(() => window.close())
const { createRoot } = await import("react-dom/client")

const requests: string[] = []
const dependencies: Record<string, unknown> = {
  "react-i18next": { useTranslation: () => ({ t: i18n.t.bind(i18n) }) },
  "react-router-dom": {
    Link: ({ to, ...props }: ComponentProps<"a"> & { to: string }) =>
      createElement("a", { ...props, href: to }),
  },
  "@/i18n": { getCurrentLocale: () => i18n.language },
  "@/lib/api": {
    api: {
      get: (url: string) => requests.push(`GET ${url}`),
      post: (url: string) => {
        requests.push(`POST ${url}`)
        return new Promise(() => {})
      },
    },
  },
  "@/components/traces-otel/api": {
    fetchNativeSessionList: () => requests.push("sessions"),
    fetchNativeTraceDetail: () => requests.push("trace"),
  },
}
const cache = new Map<string, Record<string, unknown>>()
function loadSource(filename: string): Record<string, unknown> {
  const fullPath = [filename, `${filename}.ts`, `${filename}.tsx`].find(
    existsSync
  )
  assert.ok(fullPath, `Module exists: ${filename}`)
  if (cache.has(fullPath)) return cache.get(fullPath)!
  const output = ts.transpileModule(readFileSync(fullPath, "utf8"), {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText
  const exports: Record<string, unknown> = {}
  cache.set(fullPath, exports)
  new Function("require", "exports", output)((name: string) => {
    if (name in dependencies) return dependencies[name]
    if (name.startsWith("@/"))
      return loadSource(path.join(sourceRoot, name.slice(2)))
    if (name.startsWith("."))
      return loadSource(path.resolve(path.dirname(fullPath), name))
    return require(name)
  }, exports)
  return exports
}
const { DemoConsentDialog } = loadSource(
  path.join(sourceRoot, "components/product-guide/DemoConsentDialog.tsx")
) as typeof import("../src/components/product-guide/DemoConsentDialog")

async function renderDialog(context: TestContext, locale = "en-US") {
  requests.length = 0
  await i18n.changeLanguage(locale)
  const onClose = context.mock.fn()
  const onReady = context.mock.fn(async () => {})
  const mount = async () => {
    const root = createRoot(document.getElementById("root")!)
    await act(async () =>
      root.render(
        createElement(DemoConsentDialog, {
          spaceId: "space-a",
          hasDemoAgent: false,
          onClose,
          onReady,
        })
      )
    )
    return root
  }
  let root = await mount()
  const unmount = () => act(async () => root.unmount())
  context.after(async () => {
    await unmount()
    assert.equal(onReady.mock.callCount(), 0)
  })
  return {
    onClose,
    async remount() {
      await unmount()
      root = await mount()
    },
  }
}

const text = (key: string) => i18n.t(key, { client: "Codex" })
const button = (key: string) =>
  [...document.querySelectorAll("button")].find(
    (element) => element.textContent?.trim() === text(key)
  )
const entry = () => button("pilotCapturePreview.entryAction")!
const click = (element: HTMLElement) => act(async () => element.click())
function previewElement<T extends HTMLElement = HTMLElement>(id: string) {
  const element = document.querySelector<T>(
    `[data-testid="pilot-capture-${id}"]`
  )
  assert.ok(element, id)
  return element
}
const toggle = () => previewElement<HTMLInputElement>("toggle")

function assertCapture(enabled: boolean) {
  assert.equal(toggle().checked, enabled)
  const task = previewElement("task")
  for (const value of ["read_file", "184.0 ms", "OK"])
    assert.ok(task.textContent?.includes(value), value)
  const omitted = [...task.querySelectorAll("dd")].filter(
    (row) => row.textContent === text("pilotCapturePreview.notCollected")
  )
  assert.equal(omitted.length, enabled ? 0 : 4)
  for (const { value } of PILOT_CAPTURE_PREVIEW_TASK.content)
    assert.equal(
      (enabled ? task : document.body).textContent?.includes(value),
      enabled,
      value
    )
  for (const id of ["client-config", "otlp-config"])
    assert.ok(
      previewElement(id).textContent?.includes(
        `"captureMessageContent": ${enabled}`
      ),
      id
    )
}

for (const locale of locales) {
  test(`preview opens locally with capture off in ${locale}`, async (context) => {
    await renderDialog(context, locale)
    await click(entry())
    const preview = previewElement("preview")
    assert.equal(
      document.querySelector('[data-slot="dialog-title"]')?.textContent,
      text("pilotCapturePreview.title")
    )
    assert.equal(document.activeElement, toggle())
    assertCapture(false)
    assert.ok(preview.querySelector('[data-product-guide="demo-data"]'))
    const verification = previewElement("verification")
    for (const key of [
      "verifyStep1",
      "verifyStep2",
      "verifyStep3",
      "limitationProof",
      "limitationHistory",
    ]) {
      assert.ok(
        verification.textContent?.includes(text(`pilotCapturePreview.${key}`)),
        key
      )
    }
    assert.equal(
      previewElement("open-wizard").getAttribute("href"),
      "/access?tab=market&spaceId=space-a&setup=Codex"
    )
    assert.doesNotMatch(document.body.textContent!, /pilotCapturePreview\./)
    assert.equal(document.querySelector('input[type="file"]'), null)
    assert.equal(button("productGuide.demo.confirm"), undefined)
    assert.deepEqual(requests, [])
  })
}

test("toggle reveals content and updates both previews together", async (context) => {
  await renderDialog(context)
  await click(entry())
  await click(toggle())
  assertCapture(true)
  await click(toggle())
  assertCapture(false)
  assert.deepEqual(requests, [])
})

test("back and reopen reset the toggle", async (context) => {
  const { remount } = await renderDialog(context)
  const radios = () =>
    document.querySelectorAll<HTMLInputElement>('input[type="radio"]')
  const scenario = radios()[1]
  await click(scenario)
  await click(entry())
  await click(toggle())
  await click(button("pilotCapturePreview.back")!)
  assert.equal(radios().length, 9)
  assert.equal(
    document.querySelector<HTMLInputElement>('input[type="radio"]:checked')
      ?.value,
    scenario.value
  )
  assert.equal(document.activeElement, entry())
  await click(entry())
  assertCapture(false)
  await click(toggle())
  await remount()
  await click(entry())
  assertCapture(false)
  assert.deepEqual(requests, [])
})

test("opening the setup wizard closes the demo without restoring focus", async (context) => {
  const { onClose } = await renderDialog(context)
  await click(entry())
  const link = previewElement("open-wizard")
  link.addEventListener("click", (event) => event.preventDefault())
  await click(link)
  assert.deepEqual(
    onClose.mock.calls.map((call) => call.arguments),
    [[{ restoreFocus: false }]]
  )
  assert.deepEqual(requests, [])
})

test("preview entry is disabled while a demo import is running", async (context) => {
  await renderDialog(context)
  await click(button("productGuide.demo.confirm")!)
  assert.deepEqual(requests, ["POST /spaces/space-a/onboarding/demo"])
  assert.equal(entry().disabled, true)
})
