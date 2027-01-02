import assert from "node:assert/strict"
import { test } from "node:test"
import {
  agentOnboardingMetadata,
  agentRemovalHints,
  detectCodexPilotPlatform,
  pilotConfigOrigin,
  pilotConfiguration,
  pilotInstallCommands,
  pilotUsesCleartextHttp,
} from "../src/pages/onboarding/pilotSetup.ts"
import {
  mergePilotConfig,
  pilotSummary,
  pilotCaptureEnabled,
} from "../src/pages/onboarding/pilotMerge.ts"

const project = {
  agentId: "claude-code",
  projectUuid: "11111111-1111-4111-8111-111111111111",
  projectKey: "synthetic-project-key",
}

test("Cursor IDE and CLI share a route but keep separate content policies", () => {
  const options = {
    ...project,
    agentId: "cursor",
    deploymentUrl: "https://aivision.example",
  }
  for (const captureMessageContent of [false, true]) {
    const config = pilotConfiguration({ ...options, captureMessageContent })!
    const source = JSON.parse(config)
    for (const transport of [source.otlpTrace, source.http]) {
      assert.deepEqual(Object.keys(transport.headers), [
        "X-AIVision-Pilot-cursor",
      ])
    }
    assert.deepEqual(source.agents["cursor-cli"], {
      enabled: true,
      captureMessageContent,
    })
    source.agents["cursor-cli"].captureMessageContent = !captureMessageContent
    const input = JSON.stringify(source)
    const edited = mergePilotConfig(input, config, false, true)
    assert.equal(
      JSON.parse(edited.output).agents["cursor-cli"].captureMessageContent,
      captureMessageContent
    )
    if (captureMessageContent) {
      const result = mergePilotConfig(input, config)
      assert.equal(
        JSON.parse(result.output).agents["cursor-cli"].captureMessageContent,
        false
      )
    }
  }
})

test("disabled shared clients stay disabled unless the user selects them", () => {
  const options = {
    ...project,
    agentId: "cursor",
    deploymentUrl: "https://aivision.example",
  }
  const source = JSON.parse(
    pilotConfiguration({ ...options, captureMessageContent: true })!
  )
  source.otlpTrace.captureMessageContent = true
  source.agents.cursor.captureMessageContent = false
  source.agents["cursor-cli"].enabled = false
  source.agents["cursor-cli"].captureMessageContent = true
  const config = pilotConfiguration({
    ...options,
    captureMessageContent: false,
  })!
  const ide = JSON.parse(
    mergePilotConfig(JSON.stringify(source), config, false, true, "cursor")
      .output
  )
  assert.deepEqual(ide.agents["cursor-cli"], {
    enabled: false,
    captureMessageContent: true,
  })
  assert.equal(ide.agents.cursor.captureMessageContent, false)
  const cli = JSON.parse(
    mergePilotConfig(JSON.stringify(source), config, false, true, "cursor-cli")
      .output
  )
  assert.deepEqual(cli.agents["cursor-cli"], {
    enabled: true,
    captureMessageContent: false,
  })
})

test("an explicit capture choice overrides imported per-client settings", () => {
  const options = {
    ...project,
    agentId: "cursor",
    deploymentUrl: "https://aivision.example",
  }
  const source = JSON.parse(
    pilotConfiguration({ ...options, captureMessageContent: true })!
  )
  source.otlpTrace.captureMessageContent = true
  source.agents.cursor.captureMessageContent = false
  source.agents["cursor-cli"].enabled = true
  source.agents["cursor-cli"].captureMessageContent = true
  const config = pilotConfiguration({
    ...options,
    captureMessageContent: false,
  })!
  const saved = JSON.parse(
    mergePilotConfig(JSON.stringify(source), config, false, true, "cursor-cli")
      .output
  )
  assert.equal(saved.otlpTrace.captureMessageContent, false)
  assert.equal(saved.agents.cursor.captureMessageContent, false)
  assert.equal(saved.agents["cursor-cli"].captureMessageContent, false)
})

test("importing a mixed policy preserves the other shared client capture", () => {
  const deploymentUrl = "https://aivision.example"
  const cursorMixed = JSON.stringify({
    otlpTrace: { captureMessageContent: true },
    agents: {
      cursor: { enabled: true, captureMessageContent: false },
      "cursor-cli": { enabled: true, captureMessageContent: true },
    },
  })
  const cursorCases = [
    { agentId: "cursor", capture: false },
    { agentId: "cursor-cli", capture: true },
    { agentId: "cursor-cli", capture: false },
  ]
  for (const { agentId, capture } of cursorCases) {
    const config = pilotConfiguration({
      ...project,
      agentId,
      deploymentUrl,
      captureMessageContent: capture,
    })!
    const merged = mergePilotConfig(cursorMixed, config, false, false, agentId)
    assert.deepEqual(
      JSON.parse(merged.output).agents,
      JSON.parse(cursorMixed).agents
    )
    if (agentId === "cursor-cli" && capture) {
      const summary = pilotSummary(
        cursorMixed,
        merged.output,
        "cursor",
        merged.kept
      )
      assert.equal(
        summary.changes.find((change) => change.label === "Cursor")?.action,
        "keepOff"
      )
    }
  }
  const qoderMixed = JSON.stringify({
    otlpTrace: { captureMessageContent: true },
    agents: {
      qoder: { enabled: true, captureMessageContent: false },
      "qoder-idea": { enabled: true, captureMessageContent: true },
    },
  })
  const qoderConfig = pilotConfiguration({
    ...project,
    agentId: "qoder-idea",
    deploymentUrl,
    captureMessageContent: true,
  })!
  const qoderAfterImport = pilotConfiguration({
    ...project,
    agentId: "qoder-idea",
    deploymentUrl,
    captureMessageContent: false,
  })!
  for (const config of [qoderConfig, qoderAfterImport]) {
    assert.deepEqual(
      JSON.parse(
        mergePilotConfig(qoderMixed, config, false, false, "qoder-idea").output
      ).agents,
      JSON.parse(qoderMixed).agents
    )
  }
})

test("switching shared clients derives capture from the imported source", () => {
  const deploymentUrl = "https://aivision.example"
  const families = [
    ["cursor", "cursor-cli"],
    ["qoder", "qoder-idea"],
  ]
  for (const ids of families) {
    for (const capture of [false, true]) {
      const source = JSON.stringify({
        otlpTrace: { captureMessageContent: true },
        agents: {
          [ids[0]]: { enabled: true, captureMessageContent: capture },
          [ids[1]]: { enabled: true, captureMessageContent: !capture },
        },
      })
      for (const selected of ids) {
        const config = pilotConfiguration({
          ...project,
          agentId: selected === "cursor-cli" ? "cursor" : selected,
          deploymentUrl,
          captureMessageContent: pilotCaptureEnabled(source, selected),
        })!
        const merged = mergePilotConfig(source, config, false, false, selected)
        assert.deepEqual(
          JSON.parse(merged.output).agents,
          JSON.parse(source).agents
        )
        assert.equal(
          JSON.parse(merged.output).otlpTrace.captureMessageContent,
          true
        )
      }
    }
  }
})

test("non-boolean capture policies block merging even after a manual edit", () => {
  const config = pilotConfiguration({
    ...project,
    deploymentUrl: "https://aivision.example",
    agentId: "cursor",
  })!
  for (const name of ["cursor", "cursor-cli", "codex"]) {
    for (const captureMessageContent of [null, "false", 0, 1, {}, []]) {
      const source = JSON.stringify({
        agents: { [name]: { enabled: true, captureMessageContent } },
      })
      for (const edited of [false, true])
        assert.throws(
          () => mergePilotConfig(source, config, false, edited),
          /invalid/
        )
    }
  }
})

test("shared clients require independent opt-ins when capture is omitted", () => {
  for (const [ide, child] of [
    ["cursor", "cursor-cli"],
    ["qoder", "qoder-idea"],
  ]) {
    for (const selected of [ide, child]) {
      for (const global of [undefined, false, true]) {
        for (const optedIn of [undefined, ide, child]) {
          const source = JSON.stringify({
            otlpTrace: { captureMessageContent: global },
            agents: Object.fromEntries(
              [ide, child].map((name) => [
                name,
                {
                  enabled: true,
                  captureMessageContent: name === optedIn ? true : undefined,
                },
              ])
            ),
          })
          const config = pilotConfiguration({
            ...project,
            deploymentUrl: "https://aivision.example",
            agentId: ide === "cursor" ? ide : selected,
            captureMessageContent: pilotCaptureEnabled(source, selected),
          })!
          const merged = mergePilotConfig(
            source,
            config,
            false,
            false,
            selected
          )
          const output = JSON.parse(merged.output)
          const globalOn = output.otlpTrace.captureMessageContent !== false
          for (const name of [ide, child]) {
            assert.equal(
              globalOn && output.agents[name].captureMessageContent,
              name === optedIn && global !== false
            )
            if (name !== optedIn)
              assert.equal(output.agents[name].captureMessageContent, false)
          }
          assert.equal(globalOn, global !== false && optedIn !== undefined)
        }
      }
    }
  }
})

test("IDE-only imports keep IDE capture while adding a new shared client", () => {
  const deploymentUrl = "https://aivision.example"
  const families = [
    { ide: "cursor", child: "cursor-cli", configAgent: () => "cursor" },
    { ide: "qoder", child: "qoder-idea", configAgent: (id: string) => id },
  ]
  for (const family of families) {
    const source = JSON.stringify({
      otlpTrace: { captureMessageContent: true },
      agents: {
        [family.ide]: { enabled: true, captureMessageContent: true },
      },
    })
    for (const selected of [family.child, family.ide]) {
      const config = pilotConfiguration({
        ...project,
        agentId: family.configAgent(selected),
        deploymentUrl,
        captureMessageContent: pilotCaptureEnabled(source, selected),
      })!
      const merged = JSON.parse(
        mergePilotConfig(source, config, false, false, selected).output
      )
      assert.equal(merged.agents[family.ide].captureMessageContent, true)
      assert.equal(merged.otlpTrace.captureMessageContent, true)
      if (selected === family.child) {
        assert.equal(
          merged.agents[family.child].captureMessageContent,
          false
        )
      }
      const summary = pilotSummary(
        source,
        JSON.stringify(merged),
        family.ide,
        []
      )
      assert.equal(
        summary.changes.find(
          (change) => change.label === (family.ide === "qoder" ? "Qoder" : "Cursor")
        )?.action,
        "keepOn"
      )
    }
  }
})

test("Qoder opt-in starts capture without opting JetBrains in", () => {
  const source = JSON.stringify({ agents: { qoder: { enabled: true } } })
  for (const captureMessageContent of [false, true]) {
    const config = pilotConfiguration({
      ...project,
      agentId: "qoder",
      deploymentUrl: "https://aivision.example",
      captureMessageContent,
    })!
    const merged = mergePilotConfig(
      source,
      config,
      false,
      captureMessageContent
    )
    const summary = pilotSummary(source, merged.output, "qoder", merged.kept)
    assert.equal(summary.changes[0].action, captureMessageContent ? "start" : "keepOff")
    if (!captureMessageContent) continue
    for (const text of [config, merged.output]) {
      const saved = JSON.parse(text)
      assert.equal(saved.otlpTrace.captureMessageContent, true)
      assert.equal(saved.agents.qoder.captureMessageContent, true)
      assert.deepEqual(saved.agents["qoder-idea"], { captureMessageContent: false })
      assertContentSuppressed(
        applyPilotV1240ContentPolicy(qoderIdeaRecord(), saved.agents)
      )
      for (const enabled of [true, false]) {
        const policy = { enabled, captureMessageContent: true }
        saved.agents["qoder-idea"] = policy
        const result = mergePilotConfig(JSON.stringify(saved), config)
        assert.deepEqual(JSON.parse(result.output).agents["qoder-idea"], policy)
      }
    }
  }
})

test("lifting global capture preserves the JetBrains opt-out from Qoder", () => {
  const source = pilotConfiguration({
    ...project,
    agentId: "qoder",
    deploymentUrl: "https://aivision.example",
    captureMessageContent: false,
  })!
  const config = pilotConfiguration({
    ...project,
    agentId: "codex",
    deploymentUrl: "https://aivision.example",
    captureMessageContent: true,
  })!
  const merged = mergePilotConfig(source, config)
  const saved = JSON.parse(merged.output)
  assert.equal(saved.otlpTrace.captureMessageContent, true)
  assert.equal(saved.agents.qoder.captureMessageContent, false)
  assert.equal(saved.agents["qoder-idea"].captureMessageContent, false)
  assert.equal(saved.agents["qoder-idea"].enabled, undefined)
  assert.deepEqual(
    pilotSummary(source, merged.output, "codex", merged.kept).changes,
    [
      { label: "Codex", action: "addOn", moved: false },
      { label: "Qoder", action: "keepOff", moved: false },
    ]
  )
})

test("cleartext warnings apply only to non-loopback HTTP origins", () => {
  for (const url of [
    "https://aivision.example",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
    "http://[::1]:5174",
    "not-a-url",
  ])
    assert.equal(pilotUsesCleartextHttp(url), false, url)
  assert.equal(pilotUsesCleartextHttp("http://6.12.232.40:5174"), true)
})

test("Codex Pilot preselects desktop systems and leaves other devices unselected", () => {
  const device = { platform: "", userAgent: "", maxTouchPoints: 0 }
  assert.equal(
    detectCodexPilotPlatform({
      ...device,
      userAgentData: { platform: "Windows" },
    }),
    "windows"
  )
  assert.equal(
    detectCodexPilotPlatform({ ...device, userAgent: "Windows NT 10.0" }),
    "windows"
  )
  assert.equal(
    detectCodexPilotPlatform({ ...device, platform: "MacIntel" }),
    "unix"
  )
  assert.equal(
    detectCodexPilotPlatform({ ...device, platform: "Linux x86_64" }),
    "unix"
  )
  assert.equal(
    detectCodexPilotPlatform({
      ...device,
      platform: "MacIntel",
      maxTouchPoints: 5,
    }),
    ""
  )
  assert.equal(
    detectCodexPilotPlatform({
      ...device,
      platform: "Linux x86_64",
      userAgent: "CrOS",
    }),
    ""
  )
  assert.equal(detectCodexPilotPlatform(device), "")
})

test("only a loopback console can fall back to its own HTTP origin", () => {
  assert.equal(
    pilotConfigOrigin("https://aivision.example", "http://localhost:5174"),
    "https://aivision.example"
  )
  assert.equal(
    pilotConfigOrigin("http://aivision.example", "http://127.0.0.1:5174"),
    "http://127.0.0.1:5174"
  )
  assert.equal(
    pilotConfigOrigin("http://aivision.example", "http://aivision.example"),
    null
  )
})

test("the Codex development guide can use the deployment's exact HTTP origin", () => {
  const deploymentUrl = "http://aivision.example:5174"
  assert.equal(
    pilotConfigOrigin(deploymentUrl, deploymentUrl, true),
    deploymentUrl
  )
  assert.equal(
    pilotConfigOrigin(deploymentUrl, "https://aivision.example:5174", true),
    null
  )
  assert.equal(
    pilotConfigOrigin(deploymentUrl, "http://other.example:5174", true),
    null
  )
  const config = pilotConfiguration({
    ...project,
    agentId: "codex",
    deploymentUrl,
    allowHttp: true,
  })
  assert.ok(config)
  assert.deepEqual(JSON.parse(config).http, {
    enabled: true,
    url: `${deploymentUrl}/api/public/pilot/v1/events`,
    headers: JSON.parse(config).otlpTrace.headers,
  })
  assert.deepEqual(JSON.parse(config).otlpTrace, {
    endpoint: `${deploymentUrl}/api/public/otel/v1/traces`,
    headers: {
      "X-AIVision-Pilot-codex": `Basic ${Buffer.from(`${project.projectUuid}:${project.projectKey}`).toString("base64")}`,
    },
    captureMessageContent: false,
  })
  assert.equal(pilotConfiguration({ ...project, deploymentUrl }), null)
})

test("Pilot only generates configuration for valid Agent IDs and safe origins", () => {
  for (const deploymentUrl of [
    "http://example.com",
    "https://user@example.com",
    "https://example.com/path",
    "https://example.com/?key=unexpected",
    "https://example.com/#fragment",
    "https://%",
  ]) {
    assert.equal(pilotConfiguration({ ...project, deploymentUrl }), null)
  }
  const deploymentUrl = "http://127.0.0.1:4321"
  assert.equal(
    pilotConfiguration({
      ...project,
      deploymentUrl,
      agentId: "Invalid Agent ID",
    }),
    null
  )
  assert.equal(
    pilotConfiguration({
      ...project,
      deploymentUrl,
      projectUuid: "not-a-uuid",
    }),
    null
  )
  assert.equal(
    pilotConfiguration({ ...project, deploymentUrl, projectKey: "bad:key" }),
    null
  )
  assert.equal(
    JSON.parse(pilotConfiguration({ ...project, deploymentUrl })!).otlpTrace
      .endpoint,
    `${deploymentUrl}/api/public/otel/v1/traces`
  )
})

test("Pilot local merge keeps shared configuration for other applications intact", () => {
  const deploymentUrl = "https://aivision.example"
  const opencodeUuid = "22222222-2222-4222-8222-222222222222"
  const existing = {
    collectLog: false,
    collectTrace: true,
    cms: { enabled: false },
    agents: {
      opencode: { enabled: true, captureMessageContent: false },
    },
    http: {
      enabled: true,
      url: `${deploymentUrl}/api/public/pilot/v1/events`,
      headers: {
        "X-AIVision-Pilot-opencode": `Basic ${Buffer.from(`${opencodeUuid}:opencode-key`).toString("base64")}`,
      },
    },
    otlpTrace: {
      endpoint: `${deploymentUrl}/api/public/otel/v1/traces`,
      headers: {
        "X-AIVision-Pilot-opencode": `Basic ${Buffer.from(`${opencodeUuid}:opencode-key`).toString("base64")}`,
      },
      captureMessageContent: false,
    },
  }
  const config = pilotConfiguration({
    ...project,
    agentId: "codex",
    deploymentUrl,
  })!
  const { output: merged, kept } = mergePilotConfig(
    JSON.stringify(existing),
    config
  )
  assert.deepEqual(kept, ["opencode"])
  const output = JSON.parse(merged)
  assert.deepEqual(output.agents.opencode, existing.agents.opencode)
  assert.equal(output.agents.codex.enabled, true)
  assert.deepEqual(output.http.headers, {
    ...existing.http.headers,
    ...JSON.parse(config).otlpTrace.headers,
  })
  assert.deepEqual(output.otlpTrace.headers, output.http.headers)
  const compact = JSON.stringify(output)
  const repeated = mergePilotConfig(compact, config)
  assert.equal(repeated.changed, false)
  assert.equal(repeated.output, compact)
  const disabled = {
    ...existing,
    http: { enabled: false },
    custom: { keep: 42 },
  }
  const unchanged = JSON.parse(
    mergePilotConfig(JSON.stringify(disabled), config).output
  )
  assert.equal(unchanged.http.enabled, false)
  assert.deepEqual(unchanged.custom, disabled.custom)
  assert.throws(
    () =>
      mergePilotConfig(
        merged,
        pilotConfiguration({
          ...project,
          agentId: "codex",
          projectUuid: opencodeUuid,
          deploymentUrl,
        })!
      ),
    /project/
  )
  assert.throws(
    () =>
      mergePilotConfig(
        merged,
        pilotConfiguration({
          ...project,
          deploymentUrl: "https://other.example",
        })!
      ),
    /destination/
  )
  assert.throws(
    () => mergePilotConfig(' {"agents":{"other":{"enabled":true}}}', config),
    /binding/
  )
  for (const invalid of [
    "{",
    "[]",
    "null",
    '{"agents":{},"http":false}',
    '{"unrelated":true}',
    '{"agents":{},"id":9007199254740993}',
    '{"agents":{},"agents":{}}',
  ])
    assert.throws(() => mergePilotConfig(invalid, config), /invalid/)
})

const codex = {
  ...project,
  agentId: "codex",
  deploymentUrl: "https://aivision.example",
}
const codexConfig = pilotConfiguration(codex)!

test("new Pilot configurations report events and traces without collecting logs or content", () => {
  for (const agentId of ["codex", "opencode"]) {
    const config = JSON.parse(pilotConfiguration({ ...codex, agentId })!)
    assert.equal(config.collectTrace, true)
    assert.equal(config.collectLog, false)
    assert.equal(config.agents[agentId].captureMessageContent, false)
    assert.equal(config.otlpTrace.captureMessageContent, false)
    assert.deepEqual(config.http, {
      enabled: true,
      url: "https://aivision.example/api/public/pilot/v1/events",
      headers: config.otlpTrace.headers,
    })
    assert.deepEqual(Object.keys(config.http.headers), [
      `X-AIVision-Pilot-${agentId}`,
    ])
  }
})

const pilotPairs = [
  ["codex", "opencode"],
  ["opencode", "codex"],
] as const

const catalogAppIds = ["codex", "opencode", "claude-code", "qoder", "cursor"]

test("only the selected Pilot app can opt in to content in a new file", () => {
  for (const agentId of ["codex", "opencode", "claude-code", "qoder"]) {
    for (const captureMessageContent of [false, true]) {
      const config = pilotConfiguration({
        ...codex,
        agentId,
        catalogAppIds,
        captureMessageContent,
      })!
      const { agents, http } = JSON.parse(config)
      assert.deepEqual(Object.keys(http.headers), [
        "X-AIVision-Pilot-" + agentId,
      ])
      for (const id of [...catalogAppIds, "qoder-idea", "cursor-cli"]) {
        const record = { ...qoderIdeaRecord(), "gen_ai.agent.type": id }
        const filtered = applyPilotV1240ContentPolicy(record, agents)
        if (id === agentId && captureMessageContent) {
          assert.deepEqual(filtered, record)
        } else {
          assertContentSuppressed(filtered, id)
        }
        assert.equal(agents[id].enabled, id === agentId ? true : undefined)
      }
      const saved = mergePilotConfig(config, config)
      assert.equal(saved.changed, false)
      assert.deepEqual(saved.kept, [])
      assert.equal(
        pilotSummary(config, saved.output, agentId, saved.kept).changes.length,
        1
      )
    }
  }
})

test("stopping and reconnecting Pilot does not require credentials for protected apps", () => {
  for (const [agentId, other] of pilotPairs) {
    const config = pilotConfiguration({ ...codex, agentId, catalogAppIds })!
    const stopped = JSON.parse(config)
    stopped.agents[agentId].enabled = false
    for (const channel of [stopped.http, stopped.otlpTrace])
      delete channel.headers["X-AIVision-Pilot-" + agentId]
    const text = JSON.stringify(stopped)
    const restored = mergePilotConfig(text, config)
    assert.deepEqual(JSON.parse(restored.output), JSON.parse(config))
    const second = pilotConfiguration({
      ...codex,
      agentId: other,
      catalogAppIds,
    })!
    const switched = mergePilotConfig(text, second)
    assert.equal(JSON.parse(switched.output).agents[agentId].enabled, false)
    assert.equal(
      pilotSummary(text, switched.output, other, switched.kept).changes[0]
        .action,
      "addOff"
    )
    stopped.agents[other].enabled = true
    assert.throws(
      () => mergePilotConfig(JSON.stringify(stopped), config),
      /binding/
    )
  }
})

test("HTTP-only Pilot files recover the selected route without binding protected apps", () => {
  for (const [agentId, other] of pilotPairs) {
    const config = pilotConfiguration({ ...codex, agentId, catalogAppIds })!
    const source = JSON.parse(config)
    delete source.otlpTrace
    const saved = mergePilotConfig(JSON.stringify(source), config)
    assert.deepEqual(JSON.parse(saved.output), JSON.parse(config))
    source.http.headers["X-AIVision-Pilot-" + other] = "invalid"
    assert.throws(
      () => mergePilotConfig(JSON.stringify(source), config),
      /binding/
    )
  }
})

test("a content policy alone does not replace the other client's binding", () => {
  for (const [selected, other] of pilotPairs) {
    const config = pilotConfiguration({
      ...codex,
      agentId: selected,
      catalogAppIds,
    })!
    const source = JSON.parse(config)
    const text = JSON.stringify(source)
    const second = pilotConfiguration({
      ...codex,
      agentId: other,
      catalogAppIds,
      projectUuid: "22222222-2222-4222-8222-222222222222",
    })!
    const merged = mergePilotConfig(text, second)
    const saved = JSON.parse(merged.output)
    assert.deepEqual(saved.http.headers, {
      ...source.http.headers,
      ...JSON.parse(second).http.headers,
    })
    assert.deepEqual(saved.otlpTrace.headers, saved.http.headers)
    assert.deepEqual(saved.agents[other], {
      enabled: true,
      captureMessageContent: false,
    })
    assert.equal(
      pilotSummary(text, merged.output, other, merged.kept).changes[0].action,
      "addOff"
    )
    assert.equal(mergePilotConfig(merged.output, second).changed, false)
    source.agents[other].enabled = true
    assert.throws(
      () => mergePilotConfig(JSON.stringify(source), config),
      /binding/
    )
    const unbound = { agents: { [other]: { captureMessageContent: false } } }
    assert.throws(
      () => mergePilotConfig(JSON.stringify(unbound), config),
      /binding/
    )
  }
})

test("first Pilot merge keeps installer choices and sets up both routes once", () => {
  for (const [selected, disabled] of pilotPairs) {
    const source = {
      enabled: true,
      dashboard: { port: 8765 },
      agents: {
        [selected]: { enabled: true },
        [disabled]: { enabled: false },
      },
    }
    const config = pilotConfiguration({
      ...codex,
      agentId: selected,
      catalogAppIds,
    })!
    const { output } = mergePilotConfig(JSON.stringify(source), config)
    const saved = JSON.parse(output)
    assert.deepEqual(saved.dashboard, source.dashboard)
    assert.deepEqual(saved.agents, {
      ...source.agents,
      [selected]: { enabled: true, captureMessageContent: false },
      "claude-code": { captureMessageContent: false },
      cursor: { captureMessageContent: false },
      "cursor-cli": { captureMessageContent: false },
      qoder: { captureMessageContent: false },
      "qoder-idea": { captureMessageContent: false },
    })
    assert.equal(saved.http.enabled, true)
    assert.deepEqual(saved.http, JSON.parse(config).http)
    assert.deepEqual(saved.otlpTrace, JSON.parse(config).otlpTrace)
    assert.equal(mergePilotConfig(output, config).changed, false)
    for (const agents of [
      { [selected]: { enabled: true } },
      { [selected]: { enabled: true }, cursor: { enabled: false } },
    ]) {
      const partial = mergePilotConfig(
        JSON.stringify({ ...source, agents }),
        config
      )
      const result = JSON.parse(partial.output)
      assert.deepEqual(result.http, { enabled: false })
      assert.equal(result.agents[disabled], undefined)
    }
    source.agents[disabled].enabled = true
    assert.throws(
      () => mergePilotConfig(JSON.stringify(source), config),
      /binding/
    )
  }
})

test("a Pilot merge preserves opted-out and trace-only reporting", () => {
  const agents = { codex: { enabled: true }, opencode: { enabled: false } }
  for (const source of [
    { agents, http: { enabled: false } },
    { agents, otlpTrace: JSON.parse(codexConfig).otlpTrace },
    { agents, sls: { enabled: true }, collectLog: true },
    { agents, jsonl: { enabled: true } },
  ]) {
    const saved = JSON.parse(
      mergePilotConfig(JSON.stringify(source), codexConfig).output
    )
    assert.deepEqual(saved.http, { enabled: false })
    assert.equal(saved.collectLog, source.collectLog)
  }
})

function openCodeConfig() {
  return JSON.parse(
    pilotConfiguration({
      ...codex,
      agentId: "opencode",
      catalogAppIds: ["codex", "opencode"],
      projectUuid: "22222222-2222-4222-8222-222222222222",
    })!
  )
}

test("enabling Codex capture preserves OpenCode's effective opt-out", () => {
  const config = pilotConfiguration({ ...codex, captureMessageContent: true })!
  for (const captureMessageContent of [undefined, false, true]) {
    const source = openCodeConfig()
    source.agents.opencode.captureMessageContent = captureMessageContent
    const saved = mergePilotConfig(JSON.stringify(source), config).output
    const { agents, otlpTrace } = JSON.parse(saved)
    assert.equal(otlpTrace.captureMessageContent, true)
    assert.equal(agents.codex.captureMessageContent, true)
    assert.equal(agents.opencode.captureMessageContent, false)
  }
})

test("Pilot merges use the HTTP URL only when enabled is omitted", () => {
  for (const enabled of [undefined, true, false]) {
    const source = openCodeConfig()
    source.http.enabled = enabled
    const text = JSON.stringify(source)
    const expected = enabled ?? true
    const config = codexConfig
    const { http } = JSON.parse(mergePilotConfig(text, config).output)
    assert.equal(http.enabled, expected)
    if (expected)
      assert.deepEqual(http.headers, {
        ...source.http.headers,
        ...JSON.parse(config).otlpTrace.headers,
      })
  }
})

test("Pilot merge preserves implicit and explicit SLS logging decisions", () => {
  const sls = {
    enabled: true,
    project: "example",
    logstore: "logs",
    endpoint: "https://sls.example",
  }
  for (const collectLog of [undefined, true, false]) {
    const source = JSON.stringify({ ...openCodeConfig(), sls, collectLog })
    const saved = JSON.parse(mergePilotConfig(source, codexConfig).output)
    assert.equal(saved.collectLog, collectLog)
    assert.deepEqual(saved.sls, sls)
  }
})

test("Pilot merge blocks conflicting active CMS but retains inactive CMS", () => {
  const endpoint = "https://cms.example"
  const licenseKey = "synthetic"
  const source = openCodeConfig()
  delete source.otlpTrace.endpoint
  for (const enabled of [undefined, false, true]) {
    source.cms = { enabled, endpoint, licenseKey }
    assert.throws(
      () => mergePilotConfig(JSON.stringify(source), codexConfig),
      /destination/
    )
  }
  for (const cms of [{ endpoint }, { licenseKey }]) {
    source.cms = cms
    const saved = mergePilotConfig(JSON.stringify(source), codexConfig).output
    assert.deepEqual(JSON.parse(saved).cms, cms)
  }
})

test("missing OTLP routes require a same-deployment binding even with HTTP off", () => {
  const key = "X-AIVision-Pilot-opencode"
  for (const enabled of [true, false]) {
    const source = openCodeConfig()
    source.http.enabled = enabled
    delete source.otlpTrace.headers[key]
    const saved = mergePilotConfig(JSON.stringify(source), codexConfig).output
    assert.equal(
      JSON.parse(saved).otlpTrace.headers[key],
      source.http.headers[key]
    )
    for (const http of [
      { ...source.http, headers: {} },
      { ...source.http, url: undefined },
    ]) {
      assert.throws(
        () =>
          mergePilotConfig(JSON.stringify({ ...source, http }), codexConfig),
        /binding/
      )
    }
  }
})

test("Pilot summary distinguishes JetBrains protection from onboarding", () => {
  for (const agentId of ["qoder", "qoder-idea"]) {
    const config = pilotConfiguration({
      ...codex,
      agentId,
      captureMessageContent: true,
    })!
    const labels = pilotSummary("", config, "qoder", []).changes.map(
      (change) => change.label
    )
    assert.deepEqual(
      labels,
      agentId === "qoder" ? ["Qoder"] : ["Qoder", "Qoder (JetBrains)"]
    )
  }
})

test("reimporting Qoder protection does not imply JetBrains onboarding", () => {
  const source = pilotConfiguration({
    ...codex,
    agentId: "qoder",
    captureMessageContent: true,
  })!
  const saved = mergePilotConfig(source, source)
  assert.equal(saved.changed, false)
  assert.deepEqual(pilotSummary(source, saved.output, "qoder", saved.kept).changes, [
    { label: "Qoder", action: "keepOn", moved: false },
  ])
  const config = pilotConfiguration({ ...codex, agentId: "qoder-idea" })!
  const added = mergePilotConfig(
    saved.output,
    config,
    false,
    false,
    "qoder-idea"
  )
  const summary = pilotSummary(saved.output, added.output, "qoder", added.kept)
  assert.equal(summary.changes.find(({ label }) => label === "Qoder (JetBrains)")?.action, "addOff")
})

test("adding Codex preserves legacy Qoder when global capture is already on", () => {
  const legacy = JSON.parse(pilotConfiguration({ ...codex, agentId: "qoder" })!)
  legacy.otlpTrace.captureMessageContent = true
  legacy.agents.qoder.captureMessageContent = true
  for (const captureMessageContent of [false, true]) {
    const config = pilotConfiguration({ ...codex, captureMessageContent })!
    const merged = mergePilotConfig(JSON.stringify(legacy), config)
    assert.deepEqual(JSON.parse(merged.output).agents, {
      ...legacy.agents,
      codex: { enabled: true, captureMessageContent },
    })
  }
})

test("Pilot summary inherits global capture only for route-only apps", () => {
  const config = pilotConfiguration({ ...codex, captureMessageContent: false })!
  for (const capture of [true, false]) {
    const source = openCodeConfig()
    delete source.agents
    source.otlpTrace.captureMessageContent = capture
    const text = JSON.stringify(source)
    const merged = mergePilotConfig(text, config)
    const summary = pilotSummary(text, merged.output, "codex", merged.kept)
    assert.equal(
      summary.changes.find(({ label }) => label === "OpenCode")?.action,
      capture ? "keepOn" : "keepOff"
    )
  }
})

test("Pilot summary compares inherited content and reporting settings", () => {
  const source = openCodeConfig()
  delete source.agents
  delete source.http.enabled
  const config = pilotConfiguration({
    ...codex,
    agentId: "opencode",
    projectUuid: "22222222-2222-4222-8222-222222222222",
    captureMessageContent: true,
  })!
  const text = JSON.stringify(source)
  const merged = mergePilotConfig(text, config)
  const summary = pilotSummary(text, merged.output, "opencode", merged.kept)
  assert.deepEqual(summary.changes, [
    { label: "OpenCode", action: "start", moved: false },
  ])
  assert.equal(summary.reporting, undefined)
  const off = mergePilotConfig(
    merged.output,
    JSON.stringify(openCodeConfig()),
    false,
    true
  )
  const changed = pilotSummary(merged.output, off.output, "opencode", off.kept)
  assert.equal(changed.changes[0].action, "stop")
  assert.equal(changed.reporting, undefined)
})

test("HTTP-only imports recover OTLP only for a matching deployment", () => {
  const { http } = openCodeConfig()
  const text = JSON.stringify({ http })
  const saved = JSON.parse(mergePilotConfig(text, codexConfig).output)
  assert.deepEqual(saved.otlpTrace.headers, {
    ...http.headers,
    ...JSON.parse(codexConfig).otlpTrace.headers,
  })
  assert.deepEqual(saved.http.headers, saved.otlpTrace.headers)
  delete http.url
  assert.throws(
    () => mergePilotConfig(JSON.stringify({ http }), codexConfig),
    /binding/
  )
})

test("ordinary Qoder protects JetBrains without enabling it or overriding an explicit opt-out", () => {
  const config = pilotConfiguration({ ...codex, agentId: "qoder" })!
  const source = JSON.parse(config)
  assert.deepEqual(source.agents["qoder-idea"], {
    captureMessageContent: false,
  })
  source.agents["qoder-idea"] = { enabled: false, captureMessageContent: false }
  const merged = mergePilotConfig(JSON.stringify(source), config)
  assert.deepEqual(JSON.parse(merged.output).agents, source.agents)
})

test("Qoder reimport preserves mixed policies until capture is edited", () => {
  for (const captureMessageContent of [true, false]) {
    const config = pilotConfiguration({
      ...codex,
      agentId: "qoder-idea",
      captureMessageContent,
    })!
    const source = JSON.parse(config)
    source.otlpTrace.captureMessageContent = true
    source.agents["qoder-idea"].captureMessageContent = !captureMessageContent
    const text = JSON.stringify(source)
    const saved = JSON.parse(mergePilotConfig(text, config).output)
    assert.deepEqual(saved.agents, source.agents)
    assert.equal(saved.otlpTrace.captureMessageContent, true)
    const edited = JSON.parse(
      mergePilotConfig(text, config, false, true).output
    )
    assert.deepEqual(edited.agents, JSON.parse(config).agents)
    assert.equal(edited.otlpTrace.captureMessageContent, captureMessageContent)
  }
})

test("route-only apps preserve capture and recover same-deployment bindings", () => {
  const config = pilotConfiguration({ ...codex, captureMessageContent: true })!
  for (const missing of ["otlpTrace", "http"]) {
    const source = openCodeConfig()
    delete source.agents
    delete source[missing].headers
    const merged = mergePilotConfig(JSON.stringify(source), config)
    const saved = JSON.parse(merged.output)
    assert.deepEqual(merged.kept, ["opencode"])
    assert.equal(saved.agents.opencode.captureMessageContent, false)
    assert.deepEqual(saved.http.headers, saved.otlpTrace.headers)
    assert.equal(
      saved.http.headers["X-AIVision-Pilot-opencode"],
      openCodeConfig().http.headers["X-AIVision-Pilot-opencode"]
    )
  }
  const source = openCodeConfig()
  source.agents.opencode = { enabled: false }
  delete source.http.headers
  const saved = JSON.parse(
    mergePilotConfig(JSON.stringify(source), config).output
  )
  assert.deepEqual(saved.agents.opencode, { enabled: false })
  assert.equal(saved.http.headers["X-AIVision-Pilot-opencode"], undefined)
})

test("Qoder merges two policies on one route in either direction", () => {
  for (const reporting of [false, true]) {
    for (const captureMessageContent of [false, true]) {
      const qoder = pilotConfiguration({
        ...codex,
        agentId: "qoder-idea",
        captureMessageContent,
      })!
      const other = pilotConfiguration({
        ...codex,
        captureMessageContent: !captureMessageContent,
      })!
      for (const [source, target] of [
        [qoder, other],
        [other, qoder],
      ]) {
        const input = JSON.parse(source)
        if (!reporting) input.http = { enabled: false }
        const saved = JSON.parse(
          mergePilotConfig(JSON.stringify(input), target).output
        )
        assert.deepEqual(saved.agents, {
          ...input.agents,
          codex: {
            enabled: true,
            captureMessageContent: !captureMessageContent,
          },
          qoder: { enabled: true, captureMessageContent },
          "qoder-idea": { enabled: true, captureMessageContent },
        })
        assert.equal(saved.otlpTrace.captureMessageContent, true)
        assert.equal(saved.http.enabled, reporting)
        assert.deepEqual(saved.otlpTrace.headers, {
          ...JSON.parse(other).otlpTrace.headers,
          ...JSON.parse(qoder).otlpTrace.headers,
        })
        if (reporting)
          assert.deepEqual(saved.http.headers, saved.otlpTrace.headers)
      }
    }
  }
  const cn = pilotConfiguration({ ...codex, agentId: "qoder-cn" })!
  assert.equal(JSON.parse(cn).agents["qoder-idea"], undefined)
})

type PilotAgentPolicy = {
  enabled?: boolean
  captureMessageContent?: boolean
}
type PilotRecord = Record<string, unknown> & {
  attributes?: Record<string, unknown>
}

const pilotDefaultAgentPolicy: PilotAgentPolicy = {
  captureMessageContent: true,
}

const pilotAgentTypeToConfigKey: Record<string, string> = {
  "qoder-app": "qoder",
  "qoder-cli": "qoder",
  "qoder-cli-hook": "qoder",
  "cursor-hook": "cursor",
  hermes: "hermes-agent",
}

const pilotMessageContentFields = [
  "gen_ai.input.messages",
  "gen_ai.input.messages_delta",
  "gen_ai.input.multimodal_metadata",
  "gen_ai.input.multimodal_metadata_delta",
  "gen_ai.output.messages",
  "gen_ai.output.messages_delta",
  "gen_ai.output.multimodal_metadata",
  "gen_ai.tool.call.arguments",
  "gen_ai.tool.call.result",
  "gen_ai.system_instructions",
  "gen_ai.tool.definitions",
  "gen_ai.llm.reasoning.text",
  "gen_ai.guardrail.reason",
  "input.messages",
  "input.messages_delta",
  "output.messages",
  "tool.arguments",
  "tool.result",
  "tool.result.payload",
  "system_instructions",
  "tool.definitions",
  "content",
  "inlineDiffMessage",
  "agent.content",
  "agent.inline_diff_message",
  "agent._cinput",
  "agent._ctext",
  "agent._ccontent",
  "agent._cthinking",
  "agent.doubao_work.tool_observations",
  "agent.doubao_work.task_input",
  "agent.doubao_work.task_output",
  "agent.doubao_work.assistant_rounds",
  "agent.openclaw.persisted_message",
  "agent.openclaw.message",
  "agent.openclaw.last_assistant_message",
  "error",
  "error.message",
  "error_message",
]

const pilotMessageContentAttributeFields = [
  "gen_ai.guardrail.reason",
  "content",
  "inlineDiffMessage",
  "agent.content",
  "agent.inline_diff_message",
  "_cinput",
  "_ctext",
  "_ccontent",
  "_cthinking",
  "agent._cinput",
  "agent._ctext",
  "agent._ccontent",
  "agent._cthinking",
]

function resolvePilotV1240AgentPolicy(
  record: PilotRecord,
  agents: Record<string, PilotAgentPolicy>
) {
  const agentType = (record["gen_ai.agent.type"] ?? record["agent.type"]) as
    | string
    | undefined
  if (!agentType) return pilotDefaultAgentPolicy
  if (agents[agentType]) return agents[agentType]
  const mapped = pilotAgentTypeToConfigKey[agentType]
  if (mapped && agents[mapped]) return agents[mapped]
  return pilotDefaultAgentPolicy
}

function applyPilotV1240ContentPolicy(
  record: PilotRecord,
  agents: Record<string, PilotAgentPolicy>
): PilotRecord {
  const policy = resolvePilotV1240AgentPolicy(record, agents)
  if (policy.captureMessageContent) return { ...record }
  const next: PilotRecord = { ...record }
  for (const field of pilotMessageContentFields) delete next[field]
  if (next.attributes) {
    const attributes = { ...next.attributes }
    for (const field of pilotMessageContentAttributeFields)
      delete attributes[field]
    next.attributes = attributes
  }
  return next
}

function qoderIdeaRecord(): PilotRecord {
  return {
    "gen_ai.agent.type": "qoder-idea",
    "event.id": "qoder-idea-event-1",
    "gen_ai.session.id": "qoder-idea-session-1",
    "gen_ai.input.messages": "prompt",
    "gen_ai.output.messages": "reply",
    "gen_ai.tool.call.arguments": '{"path":"README.md"}',
    "gen_ai.tool.call.result": "tool output",
    attributes: {
      "gen_ai.agent.type": "qoder-idea",
      "gen_ai.session.id": "qoder-idea-session-1",
      "gen_ai.tool.name": "read_file",
      content: "prompt",
    },
  }
}

const qoderIdeaContentFields = [
  "gen_ai.input.messages",
  "gen_ai.output.messages",
  "gen_ai.tool.call.arguments",
  "gen_ai.tool.call.result",
]

const qoderIdeaAttributeContentFields = ["content"]

function assertContentSuppressed(record: PilotRecord, agentId = "qoder-idea") {
  assert.equal(record["gen_ai.agent.type"], agentId)
  assert.equal(record["event.id"], "qoder-idea-event-1")
  assert.equal(record["gen_ai.session.id"], "qoder-idea-session-1")
  for (const field of qoderIdeaContentFields) {
    assert.equal(Object.hasOwn(record, field), false, field)
  }
  const attributes = record.attributes
  assert.ok(attributes)
  for (const field of qoderIdeaAttributeContentFields) {
    assert.equal(Object.hasOwn(attributes, field), false, field)
  }
  assert.equal(attributes["gen_ai.session.id"], "qoder-idea-session-1")
  assert.equal(attributes["gen_ai.tool.name"], "read_file")
}

function assertQoderIdeaContentPreserved(record: PilotRecord) {
  assert.equal(record["gen_ai.input.messages"], "prompt")
  assert.equal(record["gen_ai.output.messages"], "reply")
  assert.equal(record["gen_ai.tool.call.arguments"], '{"path":"README.md"}')
  assert.equal(record["gen_ai.tool.call.result"], "tool output")
  assert.equal(record.attributes?.content, "prompt")
}

test("Pilot v1.24.0 content policy suppresses qoder-idea prompts, replies, and tool payloads in full and merged configs", () => {
  const deploymentUrl = "https://aivision.example"
  const record = qoderIdeaRecord()
  assertQoderIdeaContentPreserved(record)

  assertQoderIdeaContentPreserved(
    applyPilotV1240ContentPolicy(record, {
      qoder: { enabled: true, captureMessageContent: false },
    })
  )

  const fullConfig = JSON.parse(
    pilotConfiguration({
      ...project,
      agentId: "qoder-idea",
      deploymentUrl,
    })!
  )
  assert.deepEqual(fullConfig.agents, {
    qoder: { enabled: true, captureMessageContent: false },
    "qoder-idea": { enabled: true, captureMessageContent: false },
  })
  assertContentSuppressed(
    applyPilotV1240ContentPolicy(record, fullConfig.agents)
  )

  const captureFullConfig = JSON.parse(
    pilotConfiguration({
      ...project,
      agentId: "qoder-idea",
      deploymentUrl,
      captureMessageContent: true,
    })!
  )
  assertQoderIdeaContentPreserved(
    applyPilotV1240ContentPolicy(record, captureFullConfig.agents)
  )

  const existing = openCodeConfig()
  existing.agents.opencode.captureMessageContent = true
  delete existing.otlpTrace.captureMessageContent
  const merge = (captureEdited = false) =>
    JSON.parse(
      mergePilotConfig(
        JSON.stringify(existing),
        JSON.stringify(fullConfig),
        false,
        captureEdited
      ).output
    )
  const mergedWithoutGlobalCapture = merge()
  assert.equal(
    mergedWithoutGlobalCapture.otlpTrace.captureMessageContent,
    undefined
  )
  assertContentSuppressed(
    applyPilotV1240ContentPolicy(record, mergedWithoutGlobalCapture.agents)
  )
  existing.otlpTrace.captureMessageContent = true
  Object.assign(existing.agents, captureFullConfig.agents)
  const mergedWithGlobalCapture = merge(true)
  assert.equal(mergedWithGlobalCapture.otlpTrace.captureMessageContent, true)
  assert.deepEqual(mergedWithGlobalCapture.agents, {
    opencode: { enabled: true, captureMessageContent: true },
    codex: { captureMessageContent: false },
    qoder: { enabled: true, captureMessageContent: false },
    "qoder-idea": { enabled: true, captureMessageContent: false },
  })
  assertContentSuppressed(
    applyPilotV1240ContentPolicy(record, mergedWithGlobalCapture.agents)
  )
})

test("Agent removal guidance reflects recorded onboarding sources and stays conservative for legacy records", () => {
  assert.deepEqual(agentOnboardingMetadata("pilot", "opencode"), {
    onboarding_source: "pilot",
    pilot_app_id: "opencode",
  })
  assert.deepEqual(agentOnboardingMetadata("pilot"), {
    onboarding_source: "pilot",
  })
  assert.deepEqual(agentOnboardingMetadata("native", "opencode"), {
    onboarding_source: "native",
  })
  assert.deepEqual(agentRemovalHints(null, "codex"), {
    native: true,
    pilot: true,
    pilotAppId: "codex",
  })
  assert.deepEqual(agentRemovalHints({}, "codex"), {
    native: true,
    pilot: true,
    pilotAppId: "codex",
  })
  assert.deepEqual(
    agentRemovalHints(agentOnboardingMetadata("pilot", "opencode"), "codex"),
    { native: false, pilot: true, pilotAppId: "opencode" }
  )
  assert.deepEqual(
    agentRemovalHints(agentOnboardingMetadata("pilot"), "codex"),
    { native: false, pilot: true, pilotAppId: "codex" }
  )
  assert.deepEqual(
    agentRemovalHints(agentOnboardingMetadata("native"), "codex"),
    { native: true, pilot: false }
  )
  assert.deepEqual(agentRemovalHints(null, undefined), {
    native: true,
    pilot: true,
  })
  assert.deepEqual(agentRemovalHints({}, undefined), {
    native: true,
    pilot: true,
  })
  assert.deepEqual(
    agentRemovalHints(
      { onboarding_source: "native", pilot_app_id: "conflicting-pilot" },
      "codex"
    ),
    { native: true, pilot: true, pilotAppId: "conflicting-pilot" }
  )
  assert.deepEqual(
    agentRemovalHints(
      { onboarding_source: "unknown", pilot_app_id: "legacy-pilot" },
      undefined
    ),
    { native: true, pilot: true, pilotAppId: "legacy-pilot" }
  )
  assert.deepEqual(
    agentRemovalHints(agentOnboardingMetadata("pilot"), undefined),
    { native: false, pilot: true }
  )
  assert.deepEqual(
    agentRemovalHints(
      { onboarding_source: "pilot", pilot_app_id: "legacy-pilot" },
      undefined
    ),
    { native: false, pilot: true, pilotAppId: "legacy-pilot" }
  )
})

test("the Pilot installers and packages follow the latest GitHub release", () => {
  const latest =
    "https://github.com/alibaba/loongsuite-pilot/releases/latest/download"
  assert.ok(pilotInstallCommands.unix.includes(`${latest}/installer.sh`))
  assert.ok(pilotInstallCommands.windows.includes(`${latest}/installer.ps1`))
  assert.match(
    pilotInstallCommands.unix,
    /&& bash \/tmp\/loongsuite-pilot-installer\.sh install --package-url /
  )
  assert.ok(
    pilotInstallCommands.unix.endsWith(`${latest}/loongsuite-pilot.tar.gz`)
  )
  assert.ok(
    pilotInstallCommands.windows.endsWith(
      `-PackageUrl "${latest}/loongsuite-pilot.zip"`
    )
  )
})
