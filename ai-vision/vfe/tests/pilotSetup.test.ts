import assert from "node:assert/strict"
import { test } from "node:test"
import {
  detectCodexPilotPlatform,
  pilotConfigOrigin,
  pilotConfiguration,
  pilotInstallCommands,
} from "../src/pages/onboarding/pilotSetup.ts"
import {
  mergePilotConfig,
  pilotSwitches,
} from "../src/pages/onboarding/pilotMerge.ts"

const project = {
  agentId: "claude-code",
  projectUuid: "11111111-1111-4111-8111-111111111111",
  projectKey: "synthetic-project-key",
}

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
    supplementalHttp: true,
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
  const optedIn = pilotConfiguration({
    ...project,
    agentId: "codex",
    deploymentUrl,
    supplementalHttp: true,
  })!
  const enabled = JSON.parse(
    mergePilotConfig(JSON.stringify(disabled), optedIn, false, true).output
  )
  assert.deepEqual(enabled.http.headers, output.http.headers)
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
    () => mergePilotConfig(' {"agents":{"other":{"enabled":true}}}', optedIn),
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

function openCodeConfig() {
  return JSON.parse(
    pilotConfiguration({
      ...codex,
      agentId: "opencode",
      projectUuid: "22222222-2222-4222-8222-222222222222",
      supplementalHttp: true,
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

test("Pilot import and merge use the HTTP URL only when enabled is omitted", () => {
  for (const enabled of [undefined, true, false]) {
    const source = openCodeConfig()
    source.http.enabled = enabled
    const text = JSON.stringify(source)
    const expected = enabled ?? true
    assert.equal(pilotSwitches(text, "codex").http, expected)
    const config = pilotConfiguration({
      ...codex,
      supplementalHttp: !expected,
    })!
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
