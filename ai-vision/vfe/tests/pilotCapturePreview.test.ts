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
import {
  buildPilotCapturePreviewConfig,
  buildPilotSetupWizardUrl,
  getPilotCaptureVisibleFields,
  PILOT_CAPTURE_PLACEHOLDER_CREDENTIAL,
  PILOT_CAPTURE_PLACEHOLDER_ORIGIN,
  PILOT_CAPTURE_PREVIEW_CLIENT_ID,
  PILOT_CAPTURE_PREVIEW_PRODUCT,
  PILOT_CAPTURE_SIMULATED_TASK,
} from "../src/components/product-guide/pilotCapturePreviewData.ts"
import { pilotConfiguration } from "../src/pages/onboarding/pilotSetup.ts"
import { findAgentMarketSetupCard } from "../src/pages/onboarding/integrations.ts"

const require = createRequire(import.meta.url)
const sourceRoot = fileURLToPath(new URL("../src", import.meta.url))
const locales = ["en-US", "zh-CN", "ja-JP"] as const
const resources = Object.fromEntries(
  locales.map((locale) => {
    const file = path.join(sourceRoot, "i18n/locales", `${locale}.json`)
    return [locale, { translation: JSON.parse(readFileSync(file, "utf8")) }]
  })
)

test("preview configuration uses production pilotConfiguration with placeholder credentials and updates both flags together", () => {
  for (const captureMessageContent of [false, true]) {
    const preview = buildPilotCapturePreviewConfig(captureMessageContent)
    assert.equal(preview.captureMessageContent, captureMessageContent)
    assert.equal(preview.clientCaptureMessageContent, captureMessageContent)
    assert.equal(preview.otlpCaptureMessageContent, captureMessageContent)

    const full = JSON.parse(preview.fullConfigJson)
    const client = JSON.parse(preview.clientConfigJson)
    const otlp = JSON.parse(preview.otlpConfigJson)

    assert.equal(full.agents[PILOT_CAPTURE_PREVIEW_CLIENT_ID].enabled, true)
    assert.equal(
      full.agents[PILOT_CAPTURE_PREVIEW_CLIENT_ID].captureMessageContent,
      captureMessageContent
    )
    assert.equal(full.otlpTrace.captureMessageContent, captureMessageContent)
    assert.deepEqual(client, { agents: full.agents })
    assert.deepEqual(otlp, { otlpTrace: full.otlpTrace })

    assert.equal(
      full.otlpTrace.endpoint,
      `${PILOT_CAPTURE_PLACEHOLDER_ORIGIN}/api/public/otel/v1/traces`
    )
    assert.equal(
      full.otlpTrace.headers[
        `X-AIVision-Pilot-${PILOT_CAPTURE_PREVIEW_CLIENT_ID}`
      ],
      `Basic ${PILOT_CAPTURE_PLACEHOLDER_CREDENTIAL}`
    )
    assert.doesNotMatch(preview.fullConfigJson, /example\.invalid/)
    assert.doesNotMatch(preview.fullConfigJson, /00000000-0000-4000-8000/)
    assert.doesNotMatch(preview.fullConfigJson, /<PROJECT_KEY>/)

    // Verify exact structural parity with the production generator output.
    const raw = pilotConfiguration({
      deploymentUrl: "https://example.invalid",
      agentId: PILOT_CAPTURE_PREVIEW_CLIENT_ID,
      projectUuid: "00000000-0000-4000-8000-000000000000",
      projectKey: "<PROJECT_KEY>",
      captureMessageContent,
      supplementalHttp: false,
    })
    assert.ok(raw)
    assert.deepEqual(Object.keys(full), Object.keys(JSON.parse(raw)))
  }
})

test("visible fields keep tool metadata on by default and reveal content fields only when capture is enabled", () => {
  const off = getPilotCaptureVisibleFields(false)
  assert.equal(off.toolName, PILOT_CAPTURE_SIMULATED_TASK.toolName)
  assert.equal(off.durationMs, PILOT_CAPTURE_SIMULATED_TASK.durationMs)
  assert.equal(off.status, "OK")
  assert.equal(off.includeQuestionAndAnswer, false)
  assert.equal(off.toolArgumentsJson, null)
  assert.equal(off.toolResultJson, null)

  const on = getPilotCaptureVisibleFields(true)
  assert.equal(on.toolName, PILOT_CAPTURE_SIMULATED_TASK.toolName)
  assert.equal(on.durationMs, PILOT_CAPTURE_SIMULATED_TASK.durationMs)
  assert.equal(on.status, "OK")
  assert.equal(on.includeQuestionAndAnswer, true)
  assert.ok(on.toolArgumentsJson)
  assert.ok(on.toolResultJson)
  assert.deepEqual(
    JSON.parse(on.toolArgumentsJson),
    PILOT_CAPTURE_SIMULATED_TASK.toolArguments
  )
  assert.deepEqual(
    JSON.parse(on.toolResultJson),
    PILOT_CAPTURE_SIMULATED_TASK.toolResult
  )
})

test("setup wizard URL targets Codex on the market tab with the active space", () => {
  const url = new URL(buildPilotSetupWizardUrl("space-a"), "http://localhost")
  assert.equal(url.pathname, "/access")
  assert.equal(url.searchParams.get("tab"), "market")
  assert.equal(url.searchParams.get("setup"), PILOT_CAPTURE_PREVIEW_PRODUCT)
  assert.equal(url.searchParams.get("spaceId"), "space-a")
})

test("market setup card resolution shares getAgentMarketGroups visibility and excludes hidden, custom, service, and integration entries", () => {
  const catalog = [
    {
      agent_product: "langfuse",
      agent_name: "Langfuse",
      category: "framework",
      setup_mode: "OTHER",
      config_guide: { frameworks: [] },
    },
    {
      agent_product: "HiddenPilot",
      agent_name: "HiddenPilot",
      display_scope: "HIDDEN",
      category: "CUSTOM",
      setup_mode: "CLI",
      config_guide: {
        schema: "v2",
        plugin_key: "hidden-pilot",
        pilot: { agent_id: "hidden-pilot", platforms: ["macos"] },
        sections: [],
      },
    },
    {
      agent_product: "CustomPlaceholder",
      agent_name: "CUSTOM",
      category: "CUSTOM",
      setup_mode: "CLI",
      config_guide: { schema: "v2", plugin_key: "custom", sections: [] },
    },
    {
      agent_product: "ServiceIdentity",
      agent_name: "ServiceIdentity",
      category: "CUSTOM",
      setup_mode: "CLI",
      capabilities: { service_identity: true },
      config_guide: { schema: "v2", plugin_key: "service", sections: [] },
    },
    {
      agent_product: "Codex",
      agent_name: "Codex",
      display_scope: "ALL",
      category: "CUSTOM",
      setup_mode: "CLI",
      config_guide: {
        schema: "v2",
        plugin_key: "codex",
        pilot: { agent_id: "codex", platforms: ["macos", "linux", "windows"] },
        sections: [],
      },
    },
    {
      agent_product: "Qoder",
      agent_name: "Qoder",
      display_scope: "ALL",
      category: "CUSTOM",
      setup_mode: "OTHER",
      config_guide: {
        schema: "v2",
        pilot: { agent_id: "qoder", platforms: ["macos", "linux"] },
        sections: [],
      },
    },
    {
      agent_product: "QoderCN",
      agent_name: "QoderCN",
      display_scope: "ALL",
      category: "CUSTOM",
      setup_mode: "OTHER",
      config_guide: {
        schema: "v2",
        pilot: { agent_id: "qoder-cn", platforms: ["macos", "linux"] },
        sections: [],
      },
    },
    {
      agent_product: "QoderWorkCN",
      agent_name: "QoderWorkCN",
      display_scope: "HIDDEN",
      category: "CUSTOM",
      setup_mode: "OTHER",
      config_guide: {
        schema: "v2",
        pilot: { agent_id: "qoder-work-cn", platforms: ["macos", "windows"] },
        sections: [],
      },
    },
  ]

  for (const ignored of [
    null,
    "",
    "UnknownProduct",
    "langfuse",
    "HiddenPilot",
    "CustomPlaceholder",
    "ServiceIdentity",
    "QoderWorkCN",
  ]) {
    assert.equal(
      findAgentMarketSetupCard(ignored, catalog),
      null,
      String(ignored)
    )
  }

  const codexCard = findAgentMarketSetupCard("Codex", catalog)
  assert.ok(codexCard)
  assert.equal(codexCard.agentType.agent_product, "Codex")
  assert.equal(codexCard.variants, undefined)

  // Family lookup groups only visible members and never leaks HIDDEN variants.
  const qoderCard = findAgentMarketSetupCard("QoderCN", catalog)
  assert.ok(qoderCard)
  assert.equal(qoderCard.agentType.agent_product, "Qoder")
  assert.deepEqual(
    qoderCard.variants?.map((variant) => variant.agent_product),
    ["Qoder", "QoderCN"]
  )
})

async function renderDemoDialog(locale: (typeof locales)[number]) {
  const dom = new JSDOM("<div id='root'></div>", {
    url: "https://vision.example/dashboard?spaceId=space-a",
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

  let storageReads = 0
  let storageWrites = 0
  const spyStorage = {
    getItem: () => {
      storageReads++
      return null
    },
    setItem: () => {
      storageWrites++
    },
    removeItem: () => {
      storageWrites++
    },
    clear: () => {
      storageWrites++
    },
    key: () => null,
    length: 0,
  }
  Object.defineProperty(dom.window, "localStorage", {
    value: spyStorage,
    configurable: true,
  })
  Object.defineProperty(dom.window, "sessionStorage", {
    value: spyStorage,
    configurable: true,
  })

  let fetchCalls = 0
  for (const [name, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    localStorage: spyStorage,
    sessionStorage: spyStorage,
    HTMLElement: dom.window.HTMLElement,
    HTMLInputElement: dom.window.HTMLInputElement,
    Element: dom.window.Element,
    Node: dom.window.Node,
    Event: dom.window.Event,
    MouseEvent: dom.window.MouseEvent,
    fetch: async () => {
      fetchCalls++
      throw new Error("Preview must not make network requests")
    },
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    setGlobal(name, value)
  }

  const { createRoot } = await import("react-dom/client")
  const root = createRoot(dom.window.document.getElementById("root")!)
  const i18n = createInstance()
  await i18n.init({
    lng: locale,
    resources,
    initImmediate: false,
  })

  let apiPostCalls = 0
  let onReadyCalls = 0
  let closeCalls = 0
  let navigateCloseCalls = 0
  const clickedLinks: string[] = []

  const SimpleWrapper =
    (tag: string) =>
    ({ children, ...props }: { children?: ReactNode; [k: string]: unknown }) =>
      createElement(tag, props, children)

  const dependencies: Record<string, unknown> = {
    "react-i18next": { useTranslation: () => ({ t: i18n.t.bind(i18n), i18n }) },
    "react-router-dom": {
      Link: ({
        to,
        onClick,
        children,
        ...rest
      }: {
        to: string
        onClick?: () => void
        children?: ReactNode
      }) =>
        createElement(
          "a",
          {
            ...rest,
            href: to,
            onClick: (event: Event) => {
              event.preventDefault()
              clickedLinks.push(to)
              onClick?.()
            },
          },
          children
        ),
    },
    "lucide-react": new Proxy(
      {},
      {
        get:
          () =>
          ({ className }: { className?: string }) =>
            createElement("svg", { className, "aria-hidden": "true" }),
      }
    ),
    "@/components/ui/button": {
      Button: ({
        asChild,
        children,
        ...props
      }: {
        asChild?: boolean
        children?: ReactNode
        [k: string]: unknown
      }) =>
        asChild
          ? children
          : createElement("button", { type: "button", ...props }, children),
    },
    "@/components/ui/badge": {
      Badge: ({
        children,
        ...props
      }: {
        children?: ReactNode
        [k: string]: unknown
      }) => createElement("span", props, children),
    },
    "@/components/ui/dialog": {
      Dialog: ({ children }: { children?: ReactNode }) =>
        createElement("div", { role: "dialog" }, children),
      DialogHeader: SimpleWrapper("header"),
      DialogTitle: SimpleWrapper("h2"),
      DialogDescription: SimpleWrapper("p"),
      DialogFooter: SimpleWrapper("footer"),
    },
    "@/components/dialogs/DialogContent": {
      DialogContent: ({ children }: { children?: ReactNode }) =>
        createElement("div", null, children),
    },
    "@/components/traces-otel/api": {
      fetchNativeSessionList: async () => {
        apiPostCalls++
        throw new Error("Unexpected session list fetch")
      },
      fetchNativeTraceDetail: async () => {
        apiPostCalls++
        throw new Error("Unexpected trace detail fetch")
      },
    },
    "@/lib/api": {
      api: {
        post: async () => {
          apiPostCalls++
          throw new Error("Preview must not call api.post")
        },
      },
      ApiBusinessError: class extends Error {},
      throwOnApiError: (value: unknown) => value,
    },
    "@/lib/timeFilter": {
      getPresetTimeWindow: () => ({ from: "", to: "" }),
    },
    "@/pages/onboarding/traceVerificationReport": {
      buildTraceVerificationReport: () => ({
        readState: "complete",
        missingParentIds: [],
        cycleSpanIds: [],
      }),
    },
    "@/i18n": {
      getCurrentLocale: () => locale,
    },
  }

  const moduleCache = new Map<string, { exports: Record<string, unknown> }>()
  function resolveSource(fromFile: string, specifier: string) {
    const base = specifier.startsWith("@/")
      ? path.join(sourceRoot, specifier.slice(2))
      : path.resolve(path.dirname(fromFile), specifier)
    for (const candidate of [
      base,
      `${base}.ts`,
      `${base}.tsx`,
      path.join(base, "index.ts"),
      path.join(base, "index.tsx"),
    ]) {
      if (existsSync(candidate) && statSync(candidate).isFile())
        return candidate
    }
    throw new Error(`Unable to resolve ${specifier} from ${fromFile}`)
  }

  function loadModule(file: string): Record<string, unknown> {
    const cached = moduleCache.get(file)
    if (cached) return cached.exports
    const moduleObj = { exports: {} as Record<string, unknown> }
    moduleCache.set(file, moduleObj)
    const source = readFileSync(file, "utf8")
    const { outputText } = ts.transpileModule(source, {
      fileName: file,
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.ReactJSX,
        esModuleInterop: true,
      },
    })
    const localRequire = (specifier: string) => {
      if (specifier in dependencies) return dependencies[specifier]
      if (specifier.startsWith("@/") || specifier.startsWith(".")) {
        return loadModule(resolveSource(file, specifier))
      }
      return require(specifier)
    }
    new Function("require", "module", "exports", outputText)(
      localRequire,
      moduleObj,
      moduleObj.exports
    )
    return moduleObj.exports
  }

  const { DemoConsentDialog } = loadModule(
    path.join(sourceRoot, "components/product-guide/DemoConsentDialog.tsx")
  ) as {
    DemoConsentDialog: ComponentType<{
      spaceId: string
      hasDemoAgent: boolean
      onClose: () => void
      onNavigateClose?: () => void
      onReady: () => Promise<void>
    }>
  }

  const mount = async () => {
    await act(async () => {
      root.render(
        createElement(DemoConsentDialog, {
          spaceId: "space-a",
          hasDemoAgent: false,
          onClose: () => {
            closeCalls++
          },
          onNavigateClose: () => {
            navigateCloseCalls++
          },
          onReady: async () => {
            onReadyCalls++
          },
        })
      )
    })
  }

  const unmount = async () => {
    await act(async () => {
      root.render(null)
    })
  }

  const cleanup = async () => {
    await act(async () => {
      root.unmount()
    })
    for (const [name, descriptor] of originals) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor)
      else Reflect.deleteProperty(globalThis, name)
    }
    dom.window.close()
  }

  await mount()

  return {
    document: dom.window.document,
    t: i18n.t.bind(i18n),
    mount,
    unmount,
    cleanup,
    stats: () => ({
      storageReads,
      storageWrites,
      fetchCalls,
      apiPostCalls,
      onReadyCalls,
      closeCalls,
      navigateCloseCalls,
      clickedLinks,
    }),
  }
}

for (const locale of locales) {
  test(`DemoConsentDialog Pilot capture preview toggles, resets, avoids side effects, and links to setup wizard in ${locale}`, async () => {
    const view = await renderDemoDialog(locale)
    try {
      const { document, t } = view

      // Chooser shows all 10 scenarios with Guided checked by default.
      const radios = Array.from(
        document.querySelectorAll<HTMLInputElement>('input[type="radio"]')
      )
      assert.equal(radios.length, 10)
      assert.equal(
        radios.find((input) => input.value === "guided")?.checked,
        true
      )
      const pilotRadio = radios.find((input) => input.value === "pilotCapture")
      assert.ok(pilotRadio)
      assert.equal(pilotRadio.checked, false)

      // Select Pilot capture scenario and open preview without API/storage side effects.
      await act(async () => {
        pilotRadio.click()
      })
      assert.equal(pilotRadio.checked, true)
      const openPreviewButton = Array.from(
        document.querySelectorAll("button")
      ).find(
        (button) =>
          button.textContent?.trim() === t("productGuide.demo.openPreview")
      )
      assert.ok(openPreviewButton)
      await act(async () => {
        openPreviewButton.click()
      })

      // Default OFF state: metadata visible, content fields hidden, both configs false, focus moves to toggle.
      const toggle = document.querySelector<HTMLInputElement>(
        'input[type="checkbox"]'
      )
      assert.ok(toggle)
      assert.equal(toggle.checked, false)
      assert.equal(document.activeElement, toggle)

      const taskPreview = document.querySelector(
        '[data-testid="pilot-capture-task-preview"]'
      )
      assert.ok(taskPreview)
      assert.match(taskPreview.textContent ?? "", /shell_command/)
      assert.match(taskPreview.textContent ?? "", /420 ms/)
      assert.match(taskPreview.textContent ?? "", /OK/)
      assert.ok(
        document.querySelector('[data-testid="pilot-capture-omitted-notice"]')
      )
      assert.equal(
        document.querySelector('[data-testid="pilot-capture-content-fields"]'),
        null
      )
      assert.doesNotMatch(
        taskPreview.textContent ?? "",
        new RegExp(t("productGuide.demo.pilotCapture.sample.question"))
      )
      assert.doesNotMatch(
        taskPreview.textContent ?? "",
        /npm run check:config|OTLP_ENDPOINT/
      )

      const clientConfig = document.querySelector(
        '[data-testid="pilot-capture-client-config"]'
      )
      const otlpConfig = document.querySelector(
        '[data-testid="pilot-capture-otlp-config"]'
      )
      assert.ok(clientConfig && otlpConfig)
      assert.match(
        clientConfig.textContent ?? "",
        /"captureMessageContent":\s*false/
      )
      assert.match(
        otlpConfig.textContent ?? "",
        /"captureMessageContent":\s*false/
      )
      assert.match(otlpConfig.textContent ?? "", /<AI_VISION_ORIGIN>/)
      assert.match(
        otlpConfig.textContent ?? "",
        /<BASE64_AGENT_UUID_AND_PROJECT_KEY>/
      )

      // Simulated badge, verification guidance, and caveat are rendered.
      assert.match(
        document.querySelector('[data-testid="pilot-capture-simulated-badge"]')
          ?.textContent ?? "",
        new RegExp(t("productGuide.demo.pilotCapture.simulatedBadge"))
      )
      const verifyNote = document.querySelector(
        '[data-testid="pilot-capture-verification-note"]'
      )
      assert.ok(verifyNote)
      assert.ok(
        verifyNote.textContent?.includes(
          t("productGuide.demo.pilotCapture.verifySteps")
        )
      )
      assert.ok(
        verifyNote.textContent?.includes(
          t("productGuide.demo.pilotCapture.verifyCaveat")
        )
      )

      // Toggle ON: reveals Q&A and tool args/result, updates both config previews together.
      await act(async () => {
        toggle.click()
      })
      assert.equal(toggle.checked, true)
      const contentFields = document.querySelector(
        '[data-testid="pilot-capture-content-fields"]'
      )
      assert.ok(contentFields)
      assert.ok(
        contentFields.textContent?.includes(
          t("productGuide.demo.pilotCapture.sample.question")
        )
      )
      assert.ok(
        contentFields.textContent?.includes(
          t("productGuide.demo.pilotCapture.sample.answer")
        )
      )
      assert.match(contentFields.textContent ?? "", /npm run check:config/)
      assert.match(contentFields.textContent ?? "", /OTLP_ENDPOINT/)
      assert.match(
        clientConfig.textContent ?? "",
        /"captureMessageContent":\s*true/
      )
      assert.match(
        otlpConfig.textContent ?? "",
        /"captureMessageContent":\s*true/
      )

      // Back to scenarios restores focus to the selected scenario radio; re-entering resets toggle to OFF.
      const backButton = Array.from(document.querySelectorAll("button")).find(
        (button) =>
          button.textContent?.includes(t("productGuide.demo.pilotCapture.back"))
      )
      assert.ok(backButton)
      await act(async () => {
        backButton.click()
      })
      const returnedPilotRadio = Array.from(
        document.querySelectorAll<HTMLInputElement>('input[type="radio"]')
      ).find((input) => input.value === "pilotCapture")
      assert.ok(returnedPilotRadio)
      assert.equal(document.activeElement, returnedPilotRadio)
      const reopenPreviewButton = Array.from(
        document.querySelectorAll("button")
      ).find(
        (button) =>
          button.textContent?.trim() === t("productGuide.demo.openPreview")
      )
      assert.ok(reopenPreviewButton)
      await act(async () => {
        reopenPreviewButton.click()
      })
      const reopenedToggle = document.querySelector<HTMLInputElement>(
        'input[type="checkbox"]'
      )
      assert.equal(reopenedToggle?.checked, false)
      assert.equal(document.activeElement, reopenedToggle)

      // Toggle ON again, then unmount/remount (reopen dialog) -> resets scenario to Guided and toggle to OFF.
      await act(async () => {
        document
          .querySelector<HTMLInputElement>('input[type="checkbox"]')
          ?.click()
      })
      assert.equal(
        document.querySelector<HTMLInputElement>('input[type="checkbox"]')
          ?.checked,
        true
      )
      await view.unmount()
      await view.mount()

      const reopenedRadios = Array.from(
        document.querySelectorAll<HTMLInputElement>('input[type="radio"]')
      )
      assert.equal(reopenedRadios.length, 10)
      assert.equal(
        reopenedRadios.find((input) => input.value === "guided")?.checked,
        true
      )
      await act(async () => {
        reopenedRadios.find((input) => input.value === "pilotCapture")?.click()
      })
      await act(async () => {
        Array.from(document.querySelectorAll("button"))
          .find(
            (button) =>
              button.textContent?.trim() === t("productGuide.demo.openPreview")
          )
          ?.click()
      })
      assert.equal(
        document.querySelector<HTMLInputElement>('input[type="checkbox"]')
          ?.checked,
        false
      )

      // Voluntary setup wizard link navigates to /access Codex wizard without creating projects.
      const wizardLink = document.querySelector<HTMLAnchorElement>("a[href]")
      assert.ok(wizardLink)
      assert.equal(
        wizardLink.getAttribute("href"),
        "/access?tab=market&setup=Codex&spaceId=space-a"
      )
      await act(async () => {
        wizardLink.click()
      })

      const stats = view.stats()
      assert.equal(stats.storageReads, 0)
      assert.equal(stats.storageWrites, 0)
      assert.equal(stats.fetchCalls, 0)
      assert.equal(stats.apiPostCalls, 0)
      assert.equal(stats.onReadyCalls, 0)
      assert.equal(stats.navigateCloseCalls, 1)
      assert.deepEqual(stats.clickedLinks, [
        "/access?tab=market&setup=Codex&spaceId=space-a",
      ])
    } finally {
      await view.cleanup()
    }
  })
}
