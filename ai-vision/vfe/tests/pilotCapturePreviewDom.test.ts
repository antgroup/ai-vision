import assert from "node:assert/strict"
import { existsSync, readFileSync, statSync } from "node:fs"
import { createRequire } from "node:module"
import path from "node:path"
import { fileURLToPath } from "node:url"
import test from "node:test"
import { JSDOM } from "jsdom"
import { act, createElement, type ComponentType, type ReactNode } from "react"
import { createInstance } from "i18next"
import ts from "typescript"
import { SIMULATED_PILOT_TASK } from "../src/components/product-guide/pilotCaptureFixture.ts"

const require = createRequire(import.meta.url)
const sourceRoot = fileURLToPath(new URL("../src", import.meta.url))
const locales = ["en-US", "zh-CN", "ja-JP"] as const
const resources = Object.fromEntries(
  locales.map((locale) => {
    const file = path.join(sourceRoot, "i18n/locales", `${locale}.json`)
    return [locale, { translation: JSON.parse(readFileSync(file, "utf8")) }]
  })
)

function resolveTsFile(basePath: string) {
  const candidates = [
    basePath,
    `${basePath}.ts`,
    `${basePath}.tsx`,
    path.join(basePath, "index.ts"),
    path.join(basePath, "index.tsx"),
  ]
  for (const candidate of candidates) {
    if (existsSync(candidate) && statSync(candidate).isFile()) return candidate
  }
  return null
}

async function mountDemoDialog(locale: (typeof locales)[number] = "en-US") {
  const dom = new JSDOM("<div id='root'></div>", {
    url: "https://vision.example/dashboard?spaceId=space-42",
    pretendToBeVisual: true,
  })
  const originals = new Map<string, PropertyDescriptor | undefined>()
  function setGlobal(name: string, value: unknown) {
    originals.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
    Object.defineProperty(globalThis, name, {
      value,
      configurable: true,
      writable: true,
    })
  }
  for (const [name, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement,
    HTMLInputElement: dom.window.HTMLInputElement,
    Element: dom.window.Element,
    Node: dom.window.Node,
    NodeFilter: dom.window.NodeFilter,
    CustomEvent: dom.window.CustomEvent,
    Event: dom.window.Event,
    MutationObserver: dom.window.MutationObserver,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
    cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
    IS_REACT_ACT_ENVIRONMENT: true,
    ResizeObserver: class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  }))
    setGlobal(name, value)

  const { createRoot } = await import("react-dom/client")
  const root = createRoot(dom.window.document.getElementById("root")!)
  const i18n = createInstance()
  await i18n.init({
    lng: locale,
    resources,
    initImmediate: false,
  })

  const apiCalls: unknown[][] = []
  const readyCalls: unknown[][] = []
  const closeCalls: number[] = []
  const wizardNavigations: string[] = []

  const React = require("react")
  const iconStub = () => null
  const stubs: Record<string, unknown> = {
    "lucide-react": new Proxy(
      {},
      {
        get: (_target, prop) => (prop === "__esModule" ? true : iconStub),
      }
    ),
    "react-i18next": {
      useTranslation: () => ({
        t: i18n.t.bind(i18n),
        i18n,
      }),
    },
    "@/i18n": {
      getCurrentLocale: () => locale,
    },
    "@/lib/api": {
      api: {
        post: async (...args: unknown[]) => {
          apiCalls.push(args)
          throw new Error("Demo preview must not call api.post")
        },
      },
      ApiBusinessError: class extends Error {
        statusCode = 500
        code = 0
      },
      throwOnApiError: (value: unknown) => value,
    },
    "@/lib/timeFilter": {
      getPresetTimeWindow: () => ({ from: "2026-01-01", to: "2026-01-08" }),
    },
    "@/components/traces-otel/api": {
      fetchNativeSessionList: async () => {
        apiCalls.push(["fetchNativeSessionList"])
        throw new Error("Demo preview must not read sessions")
      },
      fetchNativeTraceDetail: async () => {
        apiCalls.push(["fetchNativeTraceDetail"])
        throw new Error("Demo preview must not fetch traces")
      },
    },
    "@/pages/onboarding/traceVerificationReport": {
      buildTraceVerificationReport: () => ({
        readState: "complete",
        missingParentIds: [],
        cycleSpanIds: [],
      }),
    },
    "@/components/ui/dialog": {
      Dialog: ({ children }: { children: ReactNode }) =>
        React.createElement("div", { role: "dialog" }, children),
      DialogHeader: ({ children }: { children: ReactNode }) =>
        React.createElement("header", null, children),
      DialogTitle: ({ children }: { children: ReactNode }) =>
        React.createElement("h2", null, children),
      DialogDescription: ({ children }: { children: ReactNode }) =>
        React.createElement("p", null, children),
      DialogFooter: ({ children }: { children: ReactNode }) =>
        React.createElement("footer", null, children),
    },
    "@/components/dialogs/DialogContent": {
      DialogContent: ({ children }: { children: ReactNode }) =>
        React.createElement("div", null, children),
    },
    "@/components/ui/button": {
      Button: ({
        children,
        onClick,
        disabled,
        ...rest
      }: Record<string, unknown>) =>
        React.createElement(
          "button",
          {
            type: "button",
            onClick,
            disabled,
            "data-testid": rest["data-testid"],
          },
          children
        ),
    },
    "@/components/ui/badge": {
      Badge: ({ children, ...rest }: Record<string, unknown>) =>
        React.createElement(
          "span",
          { "data-testid": rest["data-testid"] },
          children
        ),
    },
  }

  const cache = new Map<string, { exports: Record<string, unknown> }>()
  function loadModule(filename: string): Record<string, unknown> {
    const cached = cache.get(filename)
    if (cached) return cached.exports
    const module = { exports: {} }
    cache.set(filename, module)
    const source = readFileSync(filename, "utf8")
    const { outputText } = ts.transpileModule(source, {
      fileName: filename,
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.ReactJSX,
        esModuleInterop: true,
      },
    })
    const localRequire = (specifier: string) => {
      if (Object.hasOwn(stubs, specifier)) return stubs[specifier]
      if (specifier.startsWith("@/")) {
        const resolved = resolveTsFile(
          path.join(sourceRoot, specifier.slice(2))
        )
        if (resolved) return loadModule(resolved)
      }
      if (specifier.startsWith(".")) {
        const resolved = resolveTsFile(
          path.resolve(path.dirname(filename), specifier)
        )
        if (resolved) return loadModule(resolved)
      }
      return require(specifier)
    }
    const fn = new Function(
      "require",
      "module",
      "exports",
      "__filename",
      "__dirname",
      outputText
    )
    fn(localRequire, module, module.exports, filename, path.dirname(filename))
    return module.exports
  }

  const { DemoConsentDialog } = loadModule(
    path.join(sourceRoot, "components/product-guide/DemoConsentDialog.tsx")
  ) as {
    DemoConsentDialog: ComponentType<{
      spaceId: string
      hasDemoAgent: boolean
      onClose: () => void
      onReady: (...args: unknown[]) => Promise<void>
      onOpenSetupWizard?: (path: string) => void
    }>
  }

  const render = async (key = 0) => {
    await act(async () => {
      root.render(
        createElement(DemoConsentDialog, {
          key,
          spaceId: "space-42",
          hasDemoAgent: false,
          onClose: () => closeCalls.push(1),
          onReady: async (...args: unknown[]) => {
            readyCalls.push(args)
          },
          onOpenSetupWizard: (target: string) => wizardNavigations.push(target),
        })
      )
    })
  }

  const unmount = async () => {
    await act(async () => {
      root.unmount()
    })
    dom.window.close()
    for (const [name, descriptor] of originals) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor)
      else Reflect.deleteProperty(globalThis, name)
    }
  }

  await render(0)

  return {
    document: dom.window.document,
    i18n,
    apiCalls,
    readyCalls,
    closeCalls,
    wizardNavigations,
    reopen: (key: number) => render(key),
    unmount,
  }
}

test("DemoConsentDialog previews LoongSuite Pilot content capture with zero side effects, synchronized config updates, reset on reopen, and wizard link", async () => {
  const ctx = await mountDemoDialog("en-US")
  try {
    const { document, i18n } = ctx
    const openPreviewFlow = async () => {
      const radio = document.querySelector<HTMLInputElement>(
        'input[type="radio"][value="pilotCapture"]'
      )
      assert.ok(radio, "pilotCapture scenario radio should exist")
      await act(async () => {
        radio.click()
      })
      const buttons = Array.from(document.querySelectorAll("button"))
      const openPreviewButton = buttons.find(
        (button) =>
          button.textContent?.trim() === i18n.t("productGuide.demo.openPreview")
      )
      assert.ok(openPreviewButton, "Open preview button should appear")
      await act(async () => {
        openPreviewButton.click()
      })
    }

    await openPreviewFlow()

    // Zero API / session / project-import calls
    assert.equal(ctx.apiCalls.length, 0)
    assert.equal(ctx.readyCalls.length, 0)

    const preview = document.querySelector(
      '[data-testid="pilot-capture-preview"]'
    )
    assert.ok(preview, "Pilot capture preview should render")
    assert.equal(preview.getAttribute("data-capture-enabled"), "false")

    // Simulated data badge & verification guidance + caveat
    assert.ok(
      document
        .querySelector('[data-testid="pilot-preview-simulated-badge"]')
        ?.textContent?.includes("Simulated")
    )
    const caveat =
      document.querySelector('[data-testid="pilot-preview-caveat"]')
        ?.textContent ?? ""
    assert.match(caveat, /Simulated output cannot prove/i)
    assert.match(caveat, /earlier traces/i)
    assert.match(document.body.textContent ?? "", /new task/i)

    // Default OFF state: tool metadata visible, content fields hidden
    assert.equal(
      document.querySelector('[data-testid="pilot-preview-tool-name"]')
        ?.textContent,
      SIMULATED_PILOT_TASK.toolName
    )
    assert.equal(
      document.querySelector('[data-testid="pilot-preview-duration"]')
        ?.textContent,
      `${SIMULATED_PILOT_TASK.durationMs} ms`
    )
    assert.match(
      document.querySelector('[data-testid="pilot-preview-status"]')
        ?.textContent ?? "",
      /OK/
    )
    const bodyOff = document.body.textContent ?? ""
    assert.equal(bodyOff.includes(SIMULATED_PILOT_TASK.question), false)
    assert.equal(bodyOff.includes(SIMULATED_PILOT_TASK.answer), false)
    assert.equal(bodyOff.includes("src/retry.ts"), false)
    assert.equal(bodyOff.includes("max_attempts"), false)

    // Both client and OTLP config previews start with captureMessageContent: false and placeholders
    const clientOff = JSON.parse(
      document.querySelector('[data-testid="pilot-preview-client-config"]')
        ?.textContent ?? "{}"
    )
    const otlpOff = JSON.parse(
      document.querySelector('[data-testid="pilot-preview-otlp-config"]')
        ?.textContent ?? "{}"
    )
    assert.equal(clientOff.agents.codex.captureMessageContent, false)
    assert.equal(otlpOff.otlpTrace.captureMessageContent, false)
    assert.equal(
      otlpOff.otlpTrace.endpoint,
      "<AI_VISION_ORIGIN>/api/public/otel/v1/traces"
    )
    assert.equal(
      otlpOff.otlpTrace.headers["X-AIVision-Pilot-codex"],
      "Basic <BASE64_AGENT_UUID_AND_PROJECT_KEY>"
    )

    // Toggle ON: reveals Q&A + tool args/result AND updates both client & OTLP configs together
    const toggle = document.querySelector<HTMLInputElement>(
      '[data-testid="pilot-capture-preview"] input[type="checkbox"]'
    )
    assert.ok(toggle, "Capture toggle checkbox should exist")
    assert.equal(toggle.checked, false)
    await act(async () => {
      toggle.click()
    })
    assert.equal(toggle.checked, true)
    assert.equal(preview.getAttribute("data-capture-enabled"), "true")

    const bodyOn = document.body.textContent ?? ""
    assert.ok(bodyOn.includes(SIMULATED_PILOT_TASK.question))
    assert.ok(bodyOn.includes(SIMULATED_PILOT_TASK.answer))
    assert.ok(bodyOn.includes("src/retry.ts"))
    assert.ok(bodyOn.includes("max_attempts"))

    const clientOn = JSON.parse(
      document.querySelector('[data-testid="pilot-preview-client-config"]')
        ?.textContent ?? "{}"
    )
    const otlpOn = JSON.parse(
      document.querySelector('[data-testid="pilot-preview-otlp-config"]')
        ?.textContent ?? "{}"
    )
    assert.equal(clientOn.agents.codex.captureMessageContent, true)
    assert.equal(otlpOn.otlpTrace.captureMessageContent, true)

    // Reopening resets toggle to OFF (both via Back -> reopen and full dialog remount)
    const backButton = Array.from(document.querySelectorAll("button")).find(
      (button) =>
        button.textContent?.includes(
          i18n.t("productGuide.demo.pilotCapture.back")
        )
    )
    assert.ok(backButton, "Back button should exist")
    await act(async () => {
      backButton.click()
    })
    await openPreviewFlow()
    const toggleAfterBack = document.querySelector<HTMLInputElement>(
      '[data-testid="pilot-capture-preview"] input[type="checkbox"]'
    )
    assert.equal(toggleAfterBack?.checked, false)

    // Toggle on again, then remount dialog to simulate closing & reopening
    await act(async () => {
      toggleAfterBack!.click()
    })
    assert.equal(toggleAfterBack?.checked, true)
    await ctx.reopen(1)
    await openPreviewFlow()
    const toggleAfterReopen = document.querySelector<HTMLInputElement>(
      '[data-testid="pilot-capture-preview"] input[type="checkbox"]'
    )
    assert.equal(toggleAfterReopen?.checked, false)

    // Clicking setup wizard button navigates voluntarily without API calls
    const wizardButton = document.querySelector<HTMLButtonElement>(
      '[data-testid="pilot-preview-open-wizard"]'
    )
    assert.ok(wizardButton, "Setup wizard button should exist")
    await act(async () => {
      wizardButton.click()
    })
    assert.deepEqual(ctx.wizardNavigations, [
      "/access?spaceId=space-42&tab=market&pilot=Codex",
    ])
    assert.equal(ctx.apiCalls.length, 0)
    assert.equal(ctx.readyCalls.length, 0)
  } finally {
    await ctx.unmount()
  }
})
