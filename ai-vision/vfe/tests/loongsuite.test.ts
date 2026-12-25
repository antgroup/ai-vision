import assert from "node:assert/strict"
import test from "node:test"
import { collectorConfig, openClawConfig, pluginSetup } from "../src/pages/onboarding/loongsuiteNative.ts"

test("JS application plugins use a loopback receiver and leave project authorization to the collector", () => {
  const entry = JSON.parse(openClawConfig).plugins.entries["opentelemetry-instrumentation-openclaw"]
  const collector = collectorConfig("https://example.org")
  assert.equal(entry.hooks.allowConversationAccess, false)
  assert.equal(entry.config.headers, undefined)
  assert.ok(collector.includes(`endpoint: ${new URL(entry.config.endpoint).host}`))
  assert.ok(collector.includes("https://example.org/api/public/otel/v1/traces"))
  assert.ok(collector.includes("${env:AIV_PROJECT_AUTH}"))
  assert.match(pluginSetup("OpenClaw"), /openclaw plugins install/)
  assert.doesNotMatch(pluginSetup("Claude Code"), /openclaw|AIV_PROJECT_AUTH/)
})
import { environment, guides, install } from "../src/pages/onboarding/loongsuite.ts"

test("LangChain agents install both instrumentations exactly once", () => {
  for (const id of ["langchain", "local-agents", "langgraph", "deepagents"]) {
    const guide = guides.find(item => item.id === id)
    assert.ok(guide)
    for (const complete of [false, true]) {
      const command = install(guide, complete)
      assert.ok(command)
      for (const plugin of ["langchain", "langgraph"]) {
        const dependency = `loongsuite-instrumentation-${plugin}${complete ? "[instruments]" : ""}==0.9.0`
        assert.equal(command.split(dependency).length, 2, `${id}: ${dependency}`)
      }
    }
  }
})

test("OTLP headers select only the requested project and use HTTP protobuf", () => {
  const first = environment("https://example.org", "one", "test-only")
  const second = environment("https://example.org", "two", "other")
  const firstAuth = encodeURIComponent(btoa("one:test-only"))
  assert.ok(first.includes(`Authorization=Basic%20${firstAuth}`))
  assert.ok(!second.includes(firstAuth))
  assert.ok(!environment("https://example.org", "two", null).includes(firstAuth))
  assert.ok(first.includes("https://example.org/api/public/otel/v1/traces"))
  assert.ok(first.includes("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf"))
  assert.ok(first.includes("OTEL_METRICS_EXPORTER=none"))
  assert.ok(first.includes("CAPTURE_MESSAGE_CONTENT=false"))
})

test("Go uses compile-time instrumentation, not Python, and unpublished packages are not suggested", () => {
  const commands = Object.fromEntries(guides.map(guide => [guide.id, install(guide)]))
  assert.match(commands.eino!, /^otel go build/)
  assert.match(commands["openai-agents"], /subdirectory=util\/opentelemetry-util-genai/)
  assert.match(commands["openai-agents"], /subdirectory=instrumentation-loongsuite\/loongsuite-instrumentation-openai-agents/)
  assert.match(commands.deepagents!, /loongsuite-instrumentation-langgraph/)
})

test("ADK uses native tracing without registering a second model span", () => {
  const adk = guides.find(guide => guide.id === "google-adk")!
  for (const complete of [true, false]) {
    const command = install(adk, complete)!
    assert.doesNotMatch(command, /loongsuite-instrumentation-google-adk/)
    assert.match(command, /&& OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=.*google-adk" loongsuite-instrument/)
  }
  assert.ok(guides.every(guide => guide === adk || !install(guide)?.includes("OTEL_PYTHON_DISABLED_INSTRUMENTATIONS")))
})

test("custom Agents models attach measured usage to one generation", () => {
  const example = guides.find(guide => guide.id === "openai-agents")!.example!
  assert.equal(example.match(/with generation_span\(/g)?.length, 1)
  assert.match(example, /span.span_data.usage = dict\(input_tokens=inputs, output_tokens=outputs\)/)
})

test("only standalone examples initialize modules or pin SDK versions", () => {
  for (const guide of guides) {
    const existing = install(guide)
    if (guide.example) {
      const command = install(guide, true)
      assert.ok(command)
      assert.ok(command.includes(guide.dependency))
    }
    else assert.equal(install(guide, true), null)
    if (guide.mode === "unavailable") assert.equal(existing, null)
    else assert.ok(existing)
    assert.doesNotMatch(existing ?? "", /go mod init|go get |\[instruments\]/)
  }
})

test("each language uses its own runtime and model SDKs remain separate", () => {
  assert.equal(new Set(guides.map(item => item.id)).size, guides.length)
  const runtime = {Python: /loongsuite-instrument python/, Go: /^otel go build/}
  for (const guide of guides) {
    const command = install(guide)
    if (command) assert.match(command, runtime[guide.language])
  }
  assert.equal(guides.find(item => item.id === "openai")?.category, "modelSdk")
  assert.equal(guides.find(item => item.id === "openai-agents")?.category, "agentSdk")
})

test("LoongSuite Java receives literal Basic headers while other exporters decode them", () => {
  const basic = `Basic ${btoa("fixture:local-only")}`
  for (const language of ["Python", "Go", "Java"] as const) {
    const config = environment("https://example.org", "fixture", "local-only", language)
    const expected = language === "Java" ? basic : encodeURIComponent(basic)
    assert.ok(config.includes(`Authorization=${expected}'`))
  }
})

test("AgentScope example pins compatible MCP without modifying existing SDK versions", () => {
  const scope = guides.find(item => item.id === "agentscope")!
  assert.match(install(scope, true)!, /mcp==1\.30\.0 greenlet==3\.5\.6 tqdm==4\.70\.2/)
  assert.doesNotMatch(install(scope)!, /mcp==|agentscope==1\./)
})
