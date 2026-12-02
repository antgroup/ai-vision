import { expect, test } from "@playwright/test"
import type { NativeTraceDetailResponse } from "../../src/components/traces-otel/types"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

test("large trace loads its complete outline and reads only the selected node", async ({
  page,
}) => {
  const language = "en-US"
  const spaceId = "space-a"
  const traceId = trace.traceId
  const from = "2026-10-15T23:59:00.000Z"
  const to = "2026-10-16T00:01:00.000Z"
  const endpoint = `/api/v1/spaces/${spaceId}/signoz/trace/${traceId}`
  const outline: NativeTraceDetailResponse = {
    ...trace,
    view: "outline",
    meta: { complete: true, expectedSpanCount: 152, from, to },
    spans: [
      trace.spans[0],
      ...Array.from({ length: 151 }, (_, index) => ({
        ...trace.spans[4],
        span_id: `node-${index + 1}`,
        name: `Outline node ${index + 1}`,
        attributes: { "gen_ai.span.kind": "SPAN" },
      })),
    ],
  }
  const traceReads: URL[] = []
  const spanReads: URL[] = []
  const assertScope = (search: URLSearchParams) => {
    expect(search.get("agent_product")).toBe("Codex")
    expect(search.get("agent_uuid")).toBe("agent")
    expect(search.get("from")).toBe(from)
    expect(search.get("to")).toBe(to)
  }

  await prepare(page, language)
  const fixture = await mcpPage(page, { traceDetail: true, navigate: false })
  await page.route(
    (url) => url.pathname === `${endpoint}/detail`,
    (route) => {
      const url = new URL(route.request().url())
      traceReads.push(url)
      return route.fulfill({ json: { code: 0, data: outline } })
    }
  )
  await page.route(
    (url) => url.pathname.startsWith(`${endpoint}/span/`),
    (route) => {
      const url = new URL(route.request().url())
      spanReads.push(url)
      if (url.pathname === `${endpoint}/span/node-2/detail`) {
        return route.fulfill({
          status: 413,
          json: { code: 413, message: "Synthetic node exceeds loading limit" },
        })
      }
      return route.fulfill({
        json: {
          code: 0,
          data: {
            ...outline.spans[1],
            attributes: {
              ...outline.spans[1].attributes,
              "output.value": url.searchParams.has("media_view")
                ? "Enhanced synthetic output"
                : "Original synthetic output",
            },
          },
        },
      })
    }
  )
  const params = new URLSearchParams({
    spaceId,
    agent: "Codex",
    agent_uuid: "agent",
    traceId,
    trace_from: from,
    trace_to: to,
  })
  await page.goto(`/trace?${params}`)

  const drawer = page.getByTestId("native-trace-detail")
  const tree = drawer.getByTestId("trace-tree-results")
  const node = (id: number) =>
    tree.locator(`[data-testid="native-chain-span"][data-span-id="node-${id}"]`)

  await expect(
    drawer.getByText(uiText(language, "traceLabels.outlineLoaded"))
  ).toBeVisible()
  await expect(tree.getByTestId("native-chain-span")).toHaveCount(152)
  await expect(node(151)).toHaveText(/Outline node 151/)
  expect(traceReads).toHaveLength(1)
  expect(traceReads[0].searchParams.get("allow_outline")).toBe("1")
  assertScope(traceReads[0].searchParams)
  expect(spanReads).toEqual([])

  await node(1).click()
  const panel = drawer.getByTestId("native-span-detail")
  await expect(panel.getByTestId("trace-io-output")).toContainText(
    "Enhanced synthetic output"
  )
  expect(spanReads).toHaveLength(1)
  expect(spanReads[0].pathname).toBe(`${endpoint}/span/node-1/detail`)
  expect(spanReads[0].searchParams.get("lookup")).toBe("direct")
  assertScope(spanReads[0].searchParams)

  await drawer
    .getByRole("button", {
      name: uiText(language, "traceView.raw"),
      exact: true,
    })
    .click()
  await expect(panel.getByTestId("trace-io-output")).toContainText(
    "Original synthetic output"
  )
  expect(spanReads).toHaveLength(2)
  expect(spanReads[1].pathname).toBe(`${endpoint}/span/node-1/detail`)
  expect(traceReads).toHaveLength(1)

  await node(2).click()
  await expect(
    drawer.getByText(uiText(language, "traceLabels.spanTooLarge"))
  ).toBeVisible()
  await expect(tree.getByTestId("native-chain-span")).toHaveCount(152)
  expect(spanReads).toHaveLength(3)
  expect(spanReads[2].pathname).toBe(`${endpoint}/span/node-2/detail`)

  await node(1).click()
  await expect(panel.getByTestId("trace-io-output")).toContainText(
    "Original synthetic output"
  )
  expect(traceReads).toHaveLength(1)
  expect(fixture.unexpected).toEqual([])
})
