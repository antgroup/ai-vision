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
        status:
          index === 2
            ? { code: "STATUS_CODE_ERROR", message: "Native fixture error" }
            : trace.spans[4].status,
        attributes:
          index === 0
            ? { ...trace.spans[2].attributes }
            : {
                "gen_ai.span.kind": "SPAN",
                ...(index === 3 && {
                  "langfuse.observation.level": "ERROR",
                  "langfuse.observation.status_message":
                    "Langfuse fixture error",
                }),
              },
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
            usage: {
              cost: {
                total: "0.25",
                source: "reported",
                currency: "USD",
                pricingSource: "reported",
              },
            },
            costCoverage: {
              billableCalls: 1,
              knownCostCalls: 1,
              reportedCalls: 1,
              manualCalls: 0,
              aliasCalls: 0,
              catalogCalls: 0,
              referenceCalls: 0,
              subscriptionCalls: 0,
              listPriceEquivalentCalls: 0,
              unknownCalls: 0,
              knownSubtotal: "0.25",
              referenceSubtotal: null,
              listPriceEquivalentSubtotal: null,
              currency: "USD",
              unknownReasons: {},
              additive: true,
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
  const errorBadge = uiText(language, "traceLabels.error")
  await expect(node(3).getByText(errorBadge, { exact: true })).toBeVisible()
  await expect(node(4).getByText(errorBadge, { exact: true })).toBeVisible()
  await expect(node(1).getByText(errorBadge, { exact: true })).toHaveCount(0)
  expect(traceReads).toHaveLength(1)
  expect(traceReads[0].searchParams.get("allow_outline")).toBe("1")
  assertScope(traceReads[0].searchParams)
  expect(spanReads).toEqual([])

  await node(1).click()
  const panel = drawer.getByTestId("native-span-detail")
  await expect(panel.getByTestId("trace-io-output")).toContainText(
    "Enhanced synthetic output"
  )
  await expect(panel.locator("[data-cost-summary]")).toContainText("0.25")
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

for (const recovery of [
  {
    label: "span-count mismatch",
    reason: "span_count_mismatch",
    message: "Fixture storage message",
    hint: "incompleteTraceNarrow",
    retry: false,
  },
  {
    label: "legacy span-count mismatch",
    reason: null,
    message:
      "Incomplete trace spans or storage row limit; narrow the time range",
    hint: "incompleteTraceNarrow",
    retry: false,
  },
  {
    label: "changed snapshot",
    reason: "snapshot_changed",
    message: "Fixture storage message",
    hint: "incompleteTraceChanged",
    retry: true,
  },
  {
    label: "invalid snapshot",
    reason: "invalid_snapshot",
    message: "Fixture storage message",
    hint: "incompleteTraceRetry",
    retry: true,
  },
]) {
  test(`incomplete trace offers recovery for ${recovery.label}`, async ({
    page,
  }) => {
    const language = "en-US"
    const endpoint = `/api/v1/spaces/space-a/signoz/trace/${trace.traceId}/detail`
    const reads: string[] = []
    await prepare(page, language)
    const fixture = await mcpPage(page, { traceDetail: true, navigate: false })
    await page.route(
      (url) => url.pathname === endpoint,
      (route) => {
        reads.push(route.request().url())
        if (reads.length === 1) {
          return route.fulfill({
            status: 400,
            json: {
              code: 3035,
              message: recovery.message,
              data: recovery.reason ? { reason: recovery.reason } : null,
            },
          })
        }
        return route.fulfill({ json: { code: 0, data: trace } })
      }
    )
    await page.goto(
      `/trace?spaceId=space-a&agent=Codex&traceId=${trace.traceId}`
    )

    const drawer = page.getByTestId("native-trace-detail")
    const tree = drawer.getByTestId("trace-tree-results")
    await expect(
      drawer.getByText(uiText(language, "traceLabels.incompleteTrace"))
    ).toBeVisible()
    await expect(
      drawer.getByText(uiText(language, `traceLabels.${recovery.hint}`))
    ).toBeVisible()
    await expect(drawer.getByText(recovery.message)).toHaveCount(0)
    await expect(tree).toHaveCount(0)
    expect(reads).toHaveLength(1)
    await drawer
      .getByRole("button", {
        name: uiText(
          language,
          recovery.retry ? "common.retry" : "common.close"
        ),
        exact: true,
      })
      .click()
    if (recovery.retry) {
      await expect(tree.getByTestId("native-chain-span")).toHaveCount(
        trace.spans.length
      )
      expect(reads).toEqual([reads[0], reads[0]])
    } else {
      await expect(drawer).toBeHidden()
      expect(reads).toHaveLength(1)
    }
    expect(fixture.unexpected).toEqual([])
  })
}
