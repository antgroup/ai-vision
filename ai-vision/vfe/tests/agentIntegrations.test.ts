import assert from "node:assert/strict"
import test from "node:test"
import { readFileSync } from "node:fs"
import {
  getAgentMarketGroups,
  getIntegrationProjectIdentity,
} from "../src/pages/onboarding/integrations.ts"

const legacyTypes = [
  {
    agent_name: "langfuse",
    agent_product: "langfuse",
    category: "BUILT_IN",
    display_name: "Langfuse",
    config_guide: { frameworks: [] },
  },
  {
    agent_name: "nvidia-nemo-relay",
    agent_product: "nvidia-nemo-relay",
    category: "CUSTOM",
    display_name: "NVIDIA NeMo Relay",
    config_guide: { frameworks: [] },
  },
]

import {
  clientOptions,
  pilotPlatformChoices,
} from "../src/pages/onboarding/pilotClients.ts"

const pluginCatalog = JSON.parse(
  readFileSync(
    new URL("../../agent-plugins/agents.json", import.meta.url),
    "utf8"
  )
) as {
  key: string
  product: string
  name: string
  icon?: string
  integration?: Record<string, unknown>
  setup_mode?: string
  source_install?: boolean
  native_relay_onboarding?: { enabled: boolean }
  pilot?: { agent_id: string }
}[]

test("LoongSuite has its own market card and edit route without Langfuse", () => {
  const plugin = pluginCatalog.find(item => item.product === "loongsuite")!
  const entry = {
    agent_product: plugin.product,
    display_name: plugin.name,
    icon: plugin.icon,
    config_guide: { integration: plugin.integration, frameworks: [] },
  }
  const { integrations } = getAgentMarketGroups([entry])
  assert.equal(integrations.length, 1)
  const project = getIntegrationProjectIdentity({ agent_product: plugin.product, name: "Example" }, [entry])
  assert.equal(project?.integration.displayName, "LoongSuite")
  assert.equal(project?.integration.icon, "/assets/agents/loongsuite-logo.png")
  assert.equal(project?.integration.onboardingPath, "/access/loongsuite-onboarding")
  for (const [framework, label] of [["nodejs", "@loongsuite/otel-util-genai"], ["openai-go-v3", "OpenAI Go v3"]]) {
    const restored = getIntegrationProjectIdentity({ agent_product: plugin.product, name: "Example", metadata: { framework } }, [entry])
    assert.equal(restored?.framework, label)
  }
})

test("Pilot identities do not duplicate the platform matrix", () => {
  for (const { pilot } of pluginCatalog) {
    if (pilot) assert.ok(!("platforms" in pilot), pilot.agent_id)
  }
})

test("Pilot client choices match every published platform combination", () => {
  const rows = JSON.parse(
    readFileSync(
      new URL(
        "../../aivision-py-be/apps/core/services/agent-platform-support.json",
        import.meta.url
      ),
      "utf8"
    )
  ) as Parameters<typeof clientOptions>[0]
  const variants = pluginCatalog.flatMap(({ product, name, pilot }) =>
    pilot ? [{ product, label: name, appId: pilot.agent_id }] : []
  )
  for (const [platform, key] of [
    ["macos", "darwin"],
    ["linux", "linux"],
    ["windows", "win32"],
  ] as const) {
    const expected = rows
      .filter((row) => row[key] === "supported")
      .map((row) => row.client)
    const actual = clientOptions(rows, variants, platform, [platform]).map(
      (option) => option.label
    )
    assert.deepEqual(actual.sort(), expected.sort(), platform)
  }
})

test("Pilot platform choices follow each client's effective restrictions", () => {
  const rows = [
    {
      id: "cursor",
      client: "Cursor IDE",
      darwin: "supported",
      linux: "supported",
      win32: "supported",
    },
    {
      id: "cursor-cli",
      client: "Cursor CLI",
      darwin: "unsupported",
      linux: "supported",
      win32: "unsupported",
    },
    {
      id: "qoder",
      client: "Qoder IDE",
      darwin: "supported",
      linux: "supported",
      win32: "supported",
    },
    {
      id: "qoder-jetbrains",
      client: "Qoder for JetBrains",
      darwin: "unsupported",
      linux: "unsupported",
      win32: "unsupported",
    },
  ] as const
  const variants = [
    {
      product: "Cursor",
      label: "Cursor",
      appId: "cursor",
      platforms: ["macos", "linux", "windows"],
    },
    {
      product: "Qoder",
      label: "Qoder",
      appId: "qoder",
      platforms: ["macos", "linux", "windows"],
    },
  ]
  const supported = ["macos", "linux", "windows"]
  assert.deepEqual(
    pilotPlatformChoices(
      rows as unknown as Parameters<typeof clientOptions>[0],
      variants,
      supported
    ),
    ["macos", "linux", "windows"]
  )
  assert.deepEqual(
    clientOptions(
      rows as unknown as Parameters<typeof clientOptions>[0],
      [variants[0]],
      "macos",
      supported
    ).map((option) => option.label),
    ["Cursor IDE"]
  )
  assert.deepEqual(
    clientOptions(
      rows as unknown as Parameters<typeof clientOptions>[0],
      [variants[0]],
      "linux",
      supported
    ).map((option) => option.label),
    ["Cursor IDE", "Cursor CLI"]
  )
  assert.deepEqual(
    clientOptions(
      rows as unknown as Parameters<typeof clientOptions>[0],
      [variants[1]],
      "macos",
      supported
    ).map((option) => option.label),
    ["Qoder IDE"]
  )
  assert.deepEqual(
    pilotPlatformChoices(
      rows.filter(
        (row) => row.id === "qoder-jetbrains"
      ) as unknown as Parameters<typeof clientOptions>[0],
      [variants[1]],
      supported
    ),
    []
  )
})

test("Codex shared IDs retain Linux when only one client is unverified", () => {
  const rows = [
    {
      id: "codex",
      client: "Codex CLI",
      darwin: "supported",
      linux: "supported",
      win32: "supported",
    },
    {
      id: "codex",
      client: "Codex Desktop",
      darwin: "supported",
      linux: "unverified",
      win32: "supported",
    },
    {
      id: "codex",
      client: "Codex IDE extension",
      darwin: "supported",
      linux: "supported",
      win32: "supported",
    },
  ] as const
  const variant = {
    product: "Codex",
    label: "Codex",
    appId: "codex",
    platforms: ["macos", "linux", "windows"],
  }
  const supported = ["macos", "linux", "windows"]
  assert.deepEqual(
    pilotPlatformChoices(
      rows as unknown as Parameters<typeof clientOptions>[0],
      [variant],
      supported
    ),
    ["macos", "linux", "windows"]
  )
  assert.deepEqual(
    clientOptions(
      rows as unknown as Parameters<typeof clientOptions>[0],
      [variant],
      "linux",
      supported
    ).map((option) => option.label),
    ["Codex CLI", "Codex IDE extension"]
  )
})

test("native Relay and Pilot-only applications appear without an AI Vision installer", () => {
  const sourcePlugins = pluginCatalog.filter((plugin) => plugin.source_install)
  assert.ok(sourcePlugins.some((plugin) => plugin.key === "hermes"))
  const entries = sourcePlugins.map((plugin) => ({
    agent_name: plugin.product,
    agent_product: plugin.product,
    display_name: plugin.name,
    category: "CUSTOM",
    setup_mode: plugin.setup_mode,
    config_guide: {
      schema: "v2",
      native_relay_onboarding: plugin.native_relay_onboarding,
      pilot: plugin.pilot,
      sections:
        plugin.native_relay_onboarding?.enabled || plugin.pilot
          ? []
          : [
              {
                type: "setup_steps",
                title: "Install source plugin",
                platforms: {
                  "macOS/Linux": {
                    modes: {
                      source: {
                        label: "Source",
                        steps: [
                          {
                            title: "Install",
                            command: `make -C <repo>/ai-vision/agent-plugins/${plugin.key} install`,
                          },
                        ],
                      },
                    },
                  },
                },
              },
            ],
    },
  }))
  const groups = getAgentMarketGroups(entries)
  assert.deepEqual(groups.integrations, [])
  assert.deepEqual(
    groups.pluginAgents.map((entry) => entry.agent_product),
    sourcePlugins.map((plugin) => plugin.product)
  )
  for (const entry of groups.pluginAgents) {
    assert.equal("plugin_key" in entry.config_guide, false)
    assert.equal(entry.setup_mode, "OTHER")
  }
})

test("an empty guide only becomes a native application for enabled Hermes Relay", () => {
  const entry = {
    agent_name: "Hermes",
    agent_product: "Hermes",
    category: "CUSTOM",
    setup_mode: "OTHER",
    config_guide: {
      schema: "v2",
      native_relay_onboarding: { enabled: true },
      sections: [],
    },
  }
  const malformedEntries = [
    { ...entry, agent_product: "unrelated-app" },
    { ...entry, setup_mode: "AUTO" },
    { ...entry, display_scope: "HIDDEN" },
    { ...entry, config_guide: { ...entry.config_guide, schema: "v1" } },
    {
      ...entry,
      config_guide: {
        ...entry.config_guide,
        native_relay_onboarding: { enabled: false },
      },
    },
  ]
  assert.deepEqual(getAgentMarketGroups(malformedEntries).pluginAgents, [])
})

test("a service identity stays out of the Agent market buckets", () => {
  const groups = getAgentMarketGroups([
    {
      agent_name: "POWERCONTEXT_SERVER",
      agent_product: "powercontext-server",
      category: "CUSTOM",
      setup_mode: "OTHER",
      display_name: "PowerContext Server",
      capabilities: { service_identity: true },
      config_guide: {
        schema: "v2",
        sections: [
          {
            type: "prerequisites",
            title: "PowerContext Server",
            items: [{ label: "Server version", value: "1.6.0" }],
          },
          {
            type: "verification",
            title: "Verify the Server stream",
            steps: ["Run the acceptance probe."],
          },
        ],
      },
    },
  ])

  assert.deepEqual(groups.integrations, [])
  assert.deepEqual(groups.builtInAgents, [])
  assert.deepEqual(groups.pluginAgents, [])
})

test("legacy SDK and Relay entries appear once as integrations, never as application plugins", () => {
  const groups = getAgentMarketGroups([
    ...legacyTypes,
    {
      agent_name: "codex",
      agent_product: "codex",
      category: "CUSTOM",
      config_guide: { plugin_key: "codex" },
    },
    {
      agent_name: "manual-custom",
      agent_product: "manual-custom",
      category: "CUSTOM",
      config_guide: {},
    },
  ])

  assert.deepEqual(
    groups.integrations.map(({ product, onboardingPath }) => [
      product,
      onboardingPath,
    ]),
    [
      ["langfuse", "/access/langfuse-onboarding"],
      ["nvidia-nemo-relay", "/access/relay-onboarding"],
    ]
  )
  assert.deepEqual(groups.builtInAgents, [])
  assert.deepEqual(
    groups.pluginAgents.map(({ agent_product }) => agent_product),
    ["codex"]
  )
})

test("a newly configured SDK joins onboarding without a product-specific frontend branch", () => {
  const groups = getAgentMarketGroups([
    {
      agent_name: "future-observer",
      agent_product: "future-observer",
      category: "CUSTOM",
      display_name: "Future Observer",
      description: "Capture requests from supported frameworks",
      icon: "/assets/observer.svg",
      config_guide: {
        integration: {
          kind: "observability_sdk",
          onboardingPath: "/access/future-observer",
          docsUrl: "https://observer.example/docs",
          verifiedVersions: ["1.2.3"],
        },
        frameworks: [
          { id: "langgraph", label: "LangGraph", logo: "/langgraph.svg" },
        ],
      },
    },
  ])

  assert.equal(groups.integrations.length, 1)
  assert.equal(groups.integrations[0].displayName, "Future Observer")
  assert.equal(groups.integrations[0].kind, "observability_sdk")
  assert.equal(groups.integrations[0].onboardingPath, "/access/future-observer")
  assert.deepEqual(groups.pluginAgents, [])
  assert.deepEqual(groups.builtInAgents, [])
})

test("hidden and malformed entries do not become public integration cards", () => {
  const groups = getAgentMarketGroups([
    { ...legacyTypes[0], display_scope: "HIDDEN" },
    {
      agent_name: "broken",
      agent_product: "broken",
      category: "CUSTOM",
      config_guide: {
        integration: {
          kind: "observability_sdk",
          onboardingPath: "https://outside.example",
        },
      },
    },
    {
      agent_name: "empty-plugin",
      agent_product: "empty-plugin",
      category: "CUSTOM",
      config_guide: { plugin_key: "" },
    },
  ])
  assert.deepEqual(groups.integrations, [])
  assert.deepEqual(groups.pluginAgents, [])
})

test("built-in catalog entries without an onboarding guide do not gain a dead market action", () => {
  const groups = getAgentMarketGroups([
    {
      agent_name: "internal-agent",
      agent_product: "internal-agent",
      category: "BUILT_IN",
      config_guide: null,
    },
  ])
  assert.deepEqual(groups.builtInAgents, [])
})

test("Relay fleet identity keeps the business project and resolves the framework label", () => {
  const identity = getIntegrationProjectIdentity(
    {
      agent_product: "nvidia-nemo-relay",
      name: "fallback-project-name",
      custom_name: "Support Assistant",
      metadata: { framework: "deepagents" },
    },
    [
      {
        ...legacyTypes[1],
        config_guide: {
          frameworks: [
            { id: "deepagents", label: "Deep Agents", logo: "/deepagents.svg" },
          ],
        },
      },
    ]
  )
  assert.equal(identity?.displayName, "Support Assistant")
  assert.equal(identity?.framework, "Deep Agents")
  assert.equal(identity?.integration.displayName, "NVIDIA NeMo Relay")
  assert.equal(identity?.integration.kind, "partner_runtime")
})

test("saved JavaScript project identities resolve framework labels without logos", () => {
  for (const [product, framework, label] of [
    ["langfuse", "langgraph-js", "LangGraph"],
    ["nvidia-nemo-relay", "nodejs", "Node.js SDK"],
  ]) {
    const identity = getIntegrationProjectIdentity(
      {
        agent_product: product,
        name: "JavaScript project",
        metadata: { framework },
      },
      [
        {
          agent_product: product,
          config_guide: { frameworks: [{ id: framework, label }] },
        },
      ]
    )
    assert.equal(identity?.framework, label)
  }
})

test("future SDK projects use their own names while application plugins stay applications", () => {
  const types = [
    {
      agent_name: "future-observer",
      agent_product: "future-observer",
      category: "CUSTOM",
      display_name: "Future Observer",
      config_guide: {
        integration: {
          kind: "observability_sdk",
          onboardingPath: "/access/future-observer",
          docsUrl: "https://observer.example/docs",
          verifiedVersions: [],
        },
      },
    },
  ]
  assert.equal(
    getIntegrationProjectIdentity(
      {
        agent_product: "future-observer",
        name: "Finance Assistant",
        metadata: { framework: "Custom" },
      },
      types
    )?.displayName,
    "Finance Assistant"
  )
  assert.equal(
    getIntegrationProjectIdentity(
      { agent_product: "codex", name: "Codex" },
      types
    ),
    null
  )
})
