import assert from "node:assert/strict"
import test from "node:test"
import { environment, guides, install, springPom } from "../src/pages/onboarding/loongsuite.ts"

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

test("only standalone examples initialize modules or pin SDK versions", () => {
  for (const guide of guides) {
    const existing = install(guide)
    if (guide.example) {
      const command = install(guide, true)
      assert.ok(command)
      assert.ok((guide.language === "Java" ? springPom : command).includes(guide.dependency))
    }
    else assert.equal(install(guide, true), null)
    if (guide.mode === "unavailable") assert.equal(existing, null)
    else assert.ok(existing)
    assert.doesNotMatch(existing ?? "", /go mod init|go get |\[instruments\]/)
  }
})

test("each language uses its own runtime and model SDKs remain separate", () => {
  assert.equal(new Set(guides.map(item => item.id)).size, guides.length)
  const runtime = {Python: /loongsuite-instrument python/, Go: /^otel go build/, Java: /^java -javaagent:/, TypeScript: /node --require/}
  for (const guide of guides) {
    const command = install(guide)
    if (command) assert.match(command, runtime[guide.language])
  }
  assert.equal(guides.find(item => item.id === "openai")?.category, "modelSdk")
  assert.equal(guides.find(item => item.id === "openai-agents")?.category, "agentSdk")
})

test("Java agent 1.28 receives literal Basic headers while other exporters decode them", () => {
  const basic = `Basic ${btoa("fixture:local-only")}`
  for (const language of ["Python", "Go", "TypeScript", "Java"] as const) {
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
