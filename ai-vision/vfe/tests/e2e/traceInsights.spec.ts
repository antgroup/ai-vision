import { expect, test } from "@playwright/test"
import type { OTelSpan } from "../../src/components/traces-otel/types"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const idA = "a3333333333333333333333333333333"
const idB = "b3333333333333333333333333333333"
const idC = "c3333333333333333333333333333333"

function mcpSpan(
  traceId: string,
  spanId: string,
  server: string,
  tool: string
): OTelSpan {
  return {
    trace_id: traceId,
    span_id: spanId,
    parent_span_id: traceId.slice(0, 15) + "0",
    name: `${server}.${tool}`,
    start_time_unix_nano: "2026-10-16T12:00:00.100Z",
    end_time_unix_nano: "2026-10-16T12:00:00.200Z",
    status: { code: "OK", message: "" },
    attributes: {
      "gen_ai.span.kind": "TOOL",
      "agentic.tool.raw_name": `mcp__${server}__${tool}`,
    },
  }
}

function rootSpan(traceId: string, name: string): OTelSpan {
  return {
    trace_id: traceId,
    span_id: traceId.slice(0, 15) + "0",
    name,
    start_time_unix_nano: "2026-10-16T12:00:00.000Z",
    end_time_unix_nano: "2026-10-16T12:00:00.500Z",
    status: { code: "OK", message: "" },
    attributes: { "gen_ai.span.kind": "AGENT" },
  }
}

test("Architecture Insights shows 4 docs.search / 1 crm.search, distinguishes extra call vs new service, switches baseline, opens source span and returns", async ({
  page,
}, info) => {
  await prepare(page, "en-US")
  await mcpPage(page, {
    navigate: false,
    spacePermissions: [
      "telemetry.trace.read",
      "telemetry.trace.read_sensitive",
      "diagnosis.execute",
    ],
  })
  const details: Record<string, OTelSpan[]> = {
    [idA]: [
      rootSpan(idA, "Trace A"),
      mcpSpan(idA, "a000000000000001", "docs", "search"),
      mcpSpan(idA, "a000000000000002", "docs", "search"),
    ],
    [idB]: [
      rootSpan(idB, "Trace B"),
      mcpSpan(idB, "b000000000000001", "docs", "search"),
      mcpSpan(idB, "b000000000000002", "crm", "search"),
    ],
    [idC]: [
      rootSpan(idC, "Trace C"),
      mcpSpan(idC, "c000000000000001", "docs", "search"),
    ],
  }
  await page.route("**/spaces/space-a/signoz/trace/*/detail?*", (route) => {
    const id = route.request().url().split("/signoz/trace/")[1].split("/")[0]
    return route.fulfill({
      json: {
        code: 0,
        data: { traceId: id, durationNano: "500000000", spans: details[id] },
      },
    })
  })
  await page.goto(
    `/trace/insights?spaceId=space-a&agent=Codex&agent_uuid=agent&source_system=signoz&traces=${idA},${idB},${idC}&baseline=${idC}`
  )
  await expect(page.getByTestId("insights-coverage")).toContainText("3/3")
  await expect(page.getByTestId("insights-total-docs.search")).toHaveText("4")
  await expect(page.getByTestId("insights-total-crm.search")).toHaveText("1")
  await expect(
    page.getByTestId(`insights-cell-docs.search-${idA}`)
  ).toContainText("Extra call (+1)")
  await expect(
    page.getByTestId(`insights-cell-crm.search-${idB}`)
  ).toContainText("New service")
  await page.screenshot({
    path: info.outputPath("insights-baseline-c.png"),
    animations: "disabled",
  })

  // Switch baseline to B -> C and A show Missing on crm.search
  await page.getByTestId("insights-baseline-select").selectOption(idB)
  await expect(page).toHaveURL(new RegExp(`baseline=${idB}`))
  await expect(
    page.getByTestId(`insights-cell-crm.search-${idA}`)
  ).toContainText(uiText("en-US", "traceInsights.diff.missing-dependency"))
  await page.screenshot({
    path: info.outputPath("insights-baseline-b.png"),
    animations: "disabled",
  })

  // Open a source call and return with selections & baseline intact
  await page
    .getByTestId(`insights-cell-docs.search-${idA}`)
    .getByTestId("insights-span-link")
    .first()
    .click()
  await expect(page).toHaveURL(
    new RegExp(`traceId=${idA}.*focus_span=a000000000000001`)
  )
  await page.goBack()
  await expect(page).toHaveURL(
    new RegExp(`traces=${idA}(?:,|%2C)${idB}(?:,|%2C)${idC}`)
  )
  await expect(page).toHaveURL(new RegExp(`baseline=${idB}`))
  await expect(page.getByTestId("insights-total-docs.search")).toHaveText("4")
})

test("partial load failure shows 2/3 coverage and pauses comparison when baseline fails", async ({
  page,
}, info) => {
  await prepare(page, "en-US")
  await mcpPage(page, {
    navigate: false,
    spacePermissions: [
      "telemetry.trace.read",
      "telemetry.trace.read_sensitive",
    ],
  })
  await page.route("**/spaces/space-a/signoz/trace/*/detail?*", (route) => {
    const id = route.request().url().split("/signoz/trace/")[1].split("/")[0]
    if (id === idC) {
      return route.fulfill({
        status: 500,
        json: { code: 500, message: "boom" },
      })
    }
    return route.fulfill({
      json: {
        code: 0,
        data: {
          traceId: id,
          durationNano: "500000000",
          spans: [
            rootSpan(id, id),
            mcpSpan(id, id.slice(0, 15) + "1", "docs", "search"),
          ],
        },
      },
    })
  })
  await page.goto(
    `/trace/insights?spaceId=space-a&agent=Codex&agent_uuid=agent&source_system=signoz&traces=${idA},${idB},${idC}&baseline=${idC}`
  )
  await expect(page.getByTestId("insights-coverage")).toContainText("2/3")
  await expect(page.getByTestId("insights-baseline-missing")).toBeVisible()
  await page.screenshot({
    path: info.outputPath("insights-partial-coverage.png"),
    animations: "disabled",
  })
})

test("keeps dotted MCP tuples and reserved service names separate with exact span links", async ({
  page,
}) => {
  await prepare(page, "en-US")
  await mcpPage(page, {
    navigate: false,
    spacePermissions: [
      "telemetry.trace.read",
      "telemetry.trace.read_sensitive",
    ],
  })
  const explicit = (
    traceId: string,
    spanId: string,
    server: string,
    tool: string
  ): OTelSpan => ({
    ...mcpSpan(traceId, spanId, server, tool),
    attributes: {
      "mcp.server_id": server,
      "mcp.tool_name": tool,
      "agentic.tool.type": "mcp",
    },
  })
  const details: Record<string, OTelSpan[]> = {
    [idA]: [
      rootSpan(idA, "Trace A"),
      explicit(idA, "a000000000000001", "a.b", "c"),
    ],
    [idB]: [
      rootSpan(idB, "Trace B"),
      explicit(idB, "b000000000000001", "a", "b.c"),
      explicit(idB, "b000000000000002", "constructor", "search"),
    ],
    [idC]: [
      rootSpan(idC, "Trace C"),
      explicit(idC, "c000000000000001", "a.b", "c"),
    ],
  }
  await page.route("**/spaces/space-a/signoz/trace/*/detail?*", (route) => {
    const id = route.request().url().split("/signoz/trace/")[1].split("/")[0]
    return route.fulfill({
      json: {
        code: 0,
        data: { traceId: id, durationNano: "500000000", spans: details[id] },
      },
    })
  })
  await page.goto(
    `/trace/insights?spaceId=space-a&agent=Codex&agent_uuid=agent&source_system=signoz&traces=${idA},${idB},${idC}&baseline=${idC}`
  )
  const dotted = page.getByTestId("insights-row-a.b.c")
  await expect(dotted).toHaveCount(2)
  const existing = dotted.filter({ hasText: "a.b · c" })
  const added = dotted.filter({ hasText: "a · b.c" })
  await expect(existing).toHaveAttribute(
    "data-dependency-id",
    JSON.stringify(["a.b", "c"])
  )
  await expect(added).toHaveAttribute(
    "data-dependency-id",
    JSON.stringify(["a", "b.c"])
  )
  await expect(existing.getByTestId("insights-total-a.b.c")).toHaveText("2")
  await expect(added.getByTestId("insights-total-a.b.c")).toHaveText("1")
  const missingCell = existing.getByTestId(`insights-cell-a.b.c-${idB}`)
  const addedCell = added.getByTestId(`insights-cell-a.b.c-${idB}`)
  await expect(missingCell).toContainText("Missing")
  await expect(missingCell.getByTestId("insights-span-link")).toHaveCount(0)
  await expect(addedCell).toContainText("New service")
  await expect(addedCell.getByTestId("insights-span-link")).toHaveAttribute(
    "href",
    /focus_span=b000000000000001/
  )
  await expect(
    page.getByTestId(`insights-cell-constructor.search-${idB}`)
  ).toContainText("New service")
})
