import assert from "node:assert/strict"
import test from "node:test"
import { nativeUiHarness } from "./nativeUiHarness.ts"

const {
  buildInsightsHref,
  buildInsightsSourceTraceHref,
  parseInsightsParams,
  withBaseline,
} = nativeUiHarness().load<
  typeof import("../src/pages/traces-otel/traceInsightsNavigation.ts")
>("pages/traces-otel/traceInsightsNavigation.ts")

const parse = (to: string) => {
  const url = new URL(to, "https://aivision.test")
  return { pathname: url.pathname, params: url.searchParams }
}

test("parseInsightsParams reads repeated, deduped and trimmed trace ids", () => {
  const params = new URLSearchParams()
  for (const id of ["b", " a ", "", "b", "c,d"]) params.append("trace", id)
  params.set("baseline", "a")
  assert.deepEqual(parseInsightsParams(params), {
    traceIds: ["b", "a", "c,d"],
    baselineTraceId: "a",
  })
  const roundTrip = new URLSearchParams(params.toString())
  assert.deepEqual(parseInsightsParams(roundTrip).traceIds, ["b", "a", "c,d"])
  assert.equal(
    parseInsightsParams(new URLSearchParams("trace=a&baseline="))
      .baselineTraceId,
    null
  )
})

test("buildInsightsHref keeps the checked order and list scope without a baseline", () => {
  const scoped = buildInsightsHref({
    traceIds: ["c", "a", "b"],
    searchParams: new URLSearchParams("spaceId=space&env=prod"),
    spaceId: "space",
    from: "2026-10-01T00:00:00Z",
    to: "2026-10-02T00:00:00Z",
    agentProduct: "Codex",
    agentUuid: "agent-1",
  })
  const { pathname, params } = parse(scoped.to)
  assert.equal(pathname, "/trace/insights")
  assert.deepEqual(params.getAll("trace"), ["c", "a", "b"])
  assert.equal(params.get("source_system"), "signoz")
  assert.equal(params.get("from"), "2026-10-01T00:00:00Z")
  assert.equal(params.get("to"), "2026-10-02T00:00:00Z")
  assert.equal(params.get("spaceId"), "space")
  assert.ok(params.get("agent"))
  assert.equal(params.get("agent_uuid"), "agent-1")
  assert.equal(params.has("baseline"), false)
  assert.equal(params.has("env"), false)
  assert.deepEqual(scoped.state, { fromTraceList: true })

  const personal = buildInsightsHref({
    traceIds: ["a", "b", "c"],
    searchParams: new URLSearchParams("env=prod"),
    spaceId: "personal",
    from: null,
    to: undefined,
    agentProduct: "Codex",
    agentUuid: null,
  })
  const personalUrl = parse(personal.to).params
  assert.equal(personalUrl.has("spaceId"), false)
  assert.equal(personalUrl.has("from"), false)
  assert.equal(personalUrl.has("agent_uuid"), false)
  assert.equal(personal.state.fromTraceList, true)
  const back = new URLSearchParams(personal.state.implicitSpaceReturnSearch)
  assert.equal(back.get("spaceId"), "personal")
  assert.equal(back.get("env"), "prod")
})

test("withBaseline replaces only the baseline", () => {
  const params = new URLSearchParams(
    "trace=a&trace=b&trace=c&baseline=a&agent=codex&spaceId=space"
  )
  const next = withBaseline(params, "c")
  assert.equal(next.get("baseline"), "c")
  assert.deepEqual(next.getAll("trace"), ["a", "b", "c"])
  assert.equal(next.get("agent"), "codex")
  assert.equal(next.get("spaceId"), "space")
  assert.equal(params.get("baseline"), "a")
})

test("buildInsightsSourceTraceHref opens the source span in the list scope", () => {
  const href = buildInsightsSourceTraceHref(
    new URLSearchParams(
      "trace=a&trace=b&trace=c&baseline=c&spaceId=space&agent=codex&agent_uuid=agent-1&source_system=signoz"
    ),
    "2026-10-01T00:00:00Z",
    "2026-10-02T00:00:00Z",
    "a",
    "a2"
  )
  const { pathname, params } = parse(href)
  assert.equal(pathname, "/trace")
  assert.equal(params.has("trace"), false)
  assert.equal(params.has("baseline"), false)
  assert.equal(params.get("traceId"), "a")
  assert.equal(params.get("focus_span"), "a2")
  assert.equal(params.get("trace_from"), "2026-10-01T00:00:00Z")
  assert.equal(params.get("trace_to"), "2026-10-02T00:00:00Z")
  assert.equal(params.get("from"), "2026-10-01T00:00:00Z")
  assert.equal(params.get("to"), "2026-10-02T00:00:00Z")
  assert.equal(params.get("spaceId"), "space")
  assert.equal(params.get("agent"), "codex")
  assert.equal(params.get("agent_uuid"), "agent-1")
  assert.equal(params.get("source_system"), "signoz")
})
