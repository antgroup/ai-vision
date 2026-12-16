import { readFileSync } from "node:fs"
import { expect, test } from "@playwright/test"
import {
  mcpPage,
  prepare,
  publicTrace,
  trace,
  uiText,
} from "./traceLabs.fixtures"

// Synthetic nested trace: source steps start below the visible tree viewport.
const detail = {
  ...trace,
  spans: [
    trace.spans[0],
    ...Array.from({ length: 35 }, (_, index) => ({
      ...trace.spans[4],
      span_id: `filler-${index}`,
      name: `Unrelated step ${index}`,
      start_time_unix_nano: new Date(
        Date.UTC(2026, 9, 16) + index
      ).toISOString(),
    })),
    {
      ...trace.spans[4],
      span_id: "branch",
      name: "Nested source steps",
    },
    ...[trace.spans[1], trace.spans[3]].map((span) => ({
      ...span,
      parent_span_id: "branch",
    })),
  ],
}

function githubCallsTrace(count: number) {
  const at = (ms: number) => new Date(Date.UTC(2026, 9, 16) + ms).toISOString()
  const tool = trace.spans[3]
  const first = {
    ...tool,
    span_id: "github-first",
    name: "github.search",
    start_time_unix_nano: at(400),
    end_time_unix_nano: at(2400),
    attributes: { ...tool.attributes, "agentic.tool.duration_ms": 2000 },
    status: { code: "STATUS_CODE_ERROR", message: "" },
  }
  const retries = Array.from(
    { length: Math.max(0, count - 1) },
    (_, index) => ({
      ...tool,
      span_id:
        index === count - 2 ? "github-retry-last" : `github-retry-${index + 1}`,
      name: "github.search",
      parent_span_id: "retry-branch",
      start_time_unix_nano: at(2600 + index * 150),
      end_time_unix_nano: at(2700 + index * 150),
      attributes: { ...tool.attributes, "agentic.tool.duration_ms": 100 },
      status: { code: "STATUS_CODE_ERROR", message: "" },
    })
  )
  return {
    ...trace,
    spans: [
      { ...trace.spans[0], end_time_unix_nano: at(8000) },
      first,
      {
        ...trace.spans[4],
        span_id: "retry-branch",
        parent_span_id: "root",
        name: "MCP retries",
        start_time_unix_nano: at(2500),
        end_time_unix_nano: at(7000),
        attributes: { "gen_ai.span.kind": "AGENT" },
        status: { code: "OK", message: "" },
      },
      ...retries,
    ],
  }
}

test("content shortcuts locate sources without a list filter and respect local node filters", async ({
  page,
}, testInfo) => {
  const htmlOutput = {
    type: "file",
    filename: "report.html",
    mime_type: "text/html",
    url: "https://media.example/report.html",
  }
  const contentTrace = {
    ...trace,
    spans: [
      { ...trace.spans[0], name: "Quarterly report export" },
      { ...trace.spans[3], status: { code: "OK", message: "" } },
      { ...trace.spans[4], span_id: "branch", name: "Report steps" },
      ...["report-first", "report-second"].map((id, index) => ({
        ...trace.spans[4],
        span_id: id,
        name: id,
        parent_span_id: "branch",
        attributes: {
          ...trace.spans[4].attributes,
          ...(index === 0
            ? { "input.value": [htmlOutput] }
            : {
                "gen_ai.span.kind": "LLM",
                "gen_ai.request.model": "briefing-model",
                "output.value": [htmlOutput, htmlOutput],
              }),
        },
      })),
    ],
  }
  await prepare(page)
  await mcpPage(page, { traceDetail: true, navigate: false })
  await page.route(/\/signoz\/trace\/labs-trace\/detail(?:\?|$)/, (route) =>
    route.fulfill({ json: { code: 0, data: contentTrace } })
  )
  const url = "/trace?spaceId=space-a&agent=Codex&traceId=labs-trace"
  await page.goto(url)

  const index = page
    .getByTestId("native-trace-header")
    .getByTestId("trace-content-index")
  const html = index.getByRole("button", { name: "Jump to HTML (2 spans)" })
  const mcp = index.getByRole("button", { name: "Jump to MCP (1 span)" })
  const row = (id: string) =>
    page.locator(`[data-testid="native-chain-span"][data-span-id="${id}"]`)
  const panel = page.getByTestId("native-span-detail")
  await expect(html).toBeVisible({ timeout: 15_000 })
  await expect(mcp).toBeVisible()
  const help = index.getByRole("button", {
    name: uiText("en-US", "traceContent.indexHelp"),
  })
  await help.press("Enter")
  await expect(page.getByRole("tooltip")).toContainText(
    uiText("en-US", "traceContent.indexHint")
  )
  await help.press("Escape")
  await expect(page.getByRole("tooltip")).toBeHidden()
  await expect(html).not.toHaveAttribute("data-list-content-match", "true")
  await page.screenshot({
    path: testInfo.outputPath("content-index-default.png"),
  })
  const report = row("report-second")
  const measureReport = async () => {
    const model = report.getByText("briefing-model", { exact: true })
    const duration = report.getByText("100ms", { exact: true })
    await expect(model).toBeVisible()
    const [rowBox, modelBox, durationBox] = await Promise.all(
      [report, model, duration].map((item) => item.boundingBox())
    )
    return {
      height: rowBox!.height,
      modelOffset: Math.round(modelBox!.y - rowBox!.y),
      durationInset: Math.round(
        rowBox!.x + rowBox!.width - durationBox!.x - durationBox!.width
      ),
    }
  }
  const unmarkedLayout = await measureReport()
  await row("branch").getByRole("button").click()
  await expect(row("report-first")).toHaveCount(0)
  await html.click()
  await expect(row("report-first")).toBeVisible()
  await expect(panel).toHaveAttribute("data-span-id", "report-first")
  await page.screenshot({
    path: testInfo.outputPath("content-index-html-source.png"),
    animations: "disabled",
  })
  await html.click()
  await expect(panel).toHaveAttribute("data-span-id", "report-second")

  const filterButton = page.getByRole("button", {
    name: uiText("en-US", "nativeSpanFilters.title"),
  })
  await filterButton.click()
  const nodeType = page.getByRole("checkbox", {
    name: uiText("en-US", "nativeSpanFilters.kinds.mcp"),
    exact: true,
  })
  await nodeType.check()
  await filterButton.click()
  await mcp.click()
  await expect(panel).toHaveAttribute("data-span-id", "mcp")
  await html.click()
  await expect(index.getByRole("status")).toContainText(
    uiText("en-US", "traceContent.indexHidden")
  )
  await expect(panel).toHaveAttribute("data-span-id", "mcp")
  await index
    .getByRole("button", {
      name: uiText("en-US", "nativeSpanFilters.revealSelected"),
    })
    .click()
  await expect(panel).toHaveAttribute("data-span-id", "report-first")
  await expect(row("report-first")).toBeVisible()

  await page.goto(url + "&content_types=html%2Cmcp&content_direction=output")
  await expect(html).toHaveAttribute("data-list-content-match", "true")
  await expect(mcp).toHaveAttribute("data-list-content-match", "true")
  const marker = report.getByRole("img", { name: /HTML/ })
  await expect(marker).toBeVisible()
  await expect(
    row("report-first").getByRole("img", { name: /HTML/ })
  ).toHaveCount(0)
  const mcpMarker = row("mcp").getByRole("img", { name: /MCP/ })
  await expect(mcpMarker.locator("svg.lucide-plug")).toBeVisible()
  await expect(row("mcp").locator("svg.lucide-plug")).toHaveCount(1)
  await expect.poll(measureReport).toEqual(unmarkedLayout)
  const markerBox = (await marker.boundingBox())!
  const nameBox = (await report
    .getByText("report-second", { exact: true })
    .boundingBox())!
  expect(markerBox.x).toBeGreaterThanOrEqual(nameBox.x + nameBox.width)
  expect(markerBox.y + markerBox.height / 2).toBeCloseTo(
    nameBox.y + nameBox.height / 2,
    0
  )
  await html.click()
  await expect(panel).toHaveAttribute("data-span-id", "report-second")
  await expect(html).toHaveAttribute("aria-pressed", "true")
  await page.screenshot({
    path: testInfo.outputPath("content-model-row.png"),
    animations: "disabled",
  })
  await page.locator("[data-return-trace]").click()
  await expect(html).toHaveAttribute("aria-pressed", "false")

  await page.setViewportSize({ width: 390, height: 640 })
  await html.click()
  await expect(page.getByTestId("trace-call-list-toggle")).toHaveAttribute(
    "aria-expanded",
    "false"
  )
  await expect(panel).toHaveAttribute("data-span-id", "report-second")
  await html.press("Enter")
  await expect(panel).toHaveAttribute("data-span-id", "report-first")
  await expect(html).toBeInViewport({ ratio: 1 })
  await page.screenshot({
    path: testInfo.outputPath("content-index-folded-call-list.png"),
    animations: "disabled",
  })
})

test("the Conversation shortcut opens recorded Trace messages independently of primary span IO", async ({
  page,
}) => {
  const question = "Recorded Trace question"
  const response = "Recorded Trace response"
  const contentSpans = [
    {
      span_id: "trace-input",
      attributes: {
        "gen_ai.input.messages": "Ordinary primary input",
        "langfuse.trace.input": JSON.stringify([
          { role: "user", content: question },
        ]),
      },
    },
    {
      span_id: "trace-output",
      attributes: {
        "langfuse.observation.output": "Ordinary primary output",
        "langfuse.trace.output": [{ role: "assistant", content: response }],
      },
    },
  ].map((span) => ({ ...trace.spans[4], ...span, name: span.span_id }))
  await prepare(page)
  await mcpPage(page, { traceDetail: true, navigate: false })
  await page.route(/\/signoz\/trace\/labs-trace\/detail(?:\?|$)/, (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: { ...trace, spans: [trace.spans[0], ...contentSpans] },
      },
    })
  )
  await page.goto("/trace?spaceId=space-a&agent=Codex&traceId=labs-trace")

  const shortcut = page
    .getByTestId("trace-content-index")
    .getByRole("button", { name: "Jump to Conversation (2 spans)" })
  const panel = page.getByTestId("native-span-detail")
  await shortcut.click()
  await expect(panel).toHaveAttribute("data-span-id", "trace-input")
  const input = panel.locator('[data-focused-io="langfuse.trace.input"]')
  await expect(input.getByText(question)).toBeVisible()
  await expect(
    input.getByRole("button", { name: "Input", exact: true })
  ).toBeFocused()

  await shortcut.click()
  await expect(panel).toHaveAttribute("data-span-id", "trace-output")
  const output = panel.locator('[data-focused-io="langfuse.trace.output"]')
  await expect(output.getByText(response)).toBeVisible()
  await expect(
    output.getByRole("button", { name: "Output", exact: true })
  ).toBeFocused()
})

test("attachment shortcuts locate sources after chat text and across recorded output fields", async ({
  page,
}, testInfo) => {
  const message = {
    role: "user",
    content: '{"artifacts":[{"name":"quoted-example.html"}]}',
  }
  const contentSpans = [
    {
      span_id: "long-transcript",
      attributes: {
        "gen_ai.input.messages": [
          ...Array.from({ length: 1100 }, () => message),
          { type: "file", filename: "transcript.pdf" },
        ],
      },
    },
    {
      span_id: "recorded-output",
      attributes: {
        "langfuse.observation.output": "ok",
        "langfuse.trace.output": JSON.stringify([
          {
            type: "file",
            filename: "recorded.html",
            mime_type: "text/html",
            url: "https://media.example/recorded.html",
          },
        ]),
      },
    },
    {
      span_id: "download-link",
      attributes: {
        "langfuse.observation.output": {
          artifacts: [
            { id: "f1", download_url: "https://media.example/linked.pdf" },
          ],
        },
      },
    },
  ].map((span) => ({
    ...trace.spans[4],
    ...span,
    name: span.span_id,
  }))
  await prepare(page)
  await mcpPage(page, { traceDetail: true, navigate: false })
  await page.route(/\/signoz\/trace\/labs-trace\/detail(?:\?|$)/, (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: { ...trace, spans: [trace.spans[0], ...contentSpans] },
      },
    })
  )
  let htmlRequests = 0
  await page.route("https://media.example/recorded.html", (route) => {
    htmlRequests++
    return route.fulfill({
      contentType: "text/html",
      headers: { "Access-Control-Allow-Origin": "*" },
      body: "<!doctype html><html><body><h1>Recorded HTML</h1></body></html>",
    })
  })
  await page.goto("/trace?spaceId=space-a&agent=Codex&traceId=labs-trace")

  const index = page.getByTestId("trace-content-index")
  const html = index.getByRole("button", { name: "Jump to HTML (1 span)" })
  const pdf = index.getByRole("button", { name: "Jump to PDF (2 spans)" })
  const panel = page.getByTestId("native-span-detail")
  await html.click()
  await expect(panel).toHaveAttribute("data-span-id", "recorded-output")
  const htmlCard = panel.getByRole("group", { name: "recorded.html" })
  const loadHtml = htmlCard.getByRole("button", { name: "Load media" })
  await expect(loadHtml).toBeVisible()
  await expect(htmlCard.getByRole("link", { name: "Open source" })).toHaveCount(
    0
  )
  expect(htmlRequests).toBe(0)
  await page.screenshot({
    path: testInfo.outputPath("review-html-shortcut.png"),
  })
  await loadHtml.click()
  await expect(
    htmlCard.frameLocator("iframe").getByRole("heading", {
      name: "Recorded HTML",
    })
  ).toBeVisible()
  expect(htmlRequests).toBe(1)
  await page.getByRole("button", { name: "Original", exact: true }).click()
  await expect(
    panel.locator('[data-focused-io="langfuse.trace.output"]')
  ).toBeVisible()
  await expect(loadHtml).toHaveCount(0)
  await page.getByRole("button", { name: "Enhanced", exact: true }).click()
  await expect(loadHtml).toBeVisible()
  expect(htmlRequests).toBe(1)
  await pdf.click()
  await expect(panel).toHaveAttribute("data-span-id", "long-transcript")
  await pdf.click()
  await expect(panel).toHaveAttribute("data-span-id", "download-link")
  await page.screenshot({
    path: testInfo.outputPath("review-pdf-shortcut.png"),
  })
})

test("a repeated HTML shortcut reopens the actionable field when the primary output is metadata", async ({
  page,
}) => {
  const url = "https://media.example/report.html"
  const span = {
    ...trace.spans[4],
    span_id: "duplicate-html",
    attributes: {
      "langfuse.observation.output": {
        artifacts: [{ name: "report.html" }],
      },
      "langfuse.trace.output": JSON.stringify({
        artifacts: [{ name: "report.html", mime_type: "text/html", url }],
      }),
    },
  }
  await prepare(page)
  await mcpPage(page, { traceDetail: true, navigate: false })
  await page.route(/\/signoz\/trace\/labs-trace\/detail(?:\?|$)/, (route) =>
    route.fulfill({
      json: { code: 0, data: { ...trace, spans: [trace.spans[0], span] } },
    })
  )
  let requests = 0
  await page.route(url, (route) => {
    requests++
    return route.fulfill({
      contentType: "text/html",
      headers: { "Access-Control-Allow-Origin": "*" },
      body: "<!doctype html><html><body><h1>Recorded report</h1></body></html>",
    })
  })
  await page.goto("/trace?spaceId=space-a&agent=Codex&traceId=labs-trace")
  const html = page
    .getByTestId("trace-content-index")
    .getByRole("button", { name: "Jump to HTML (1 span)" })
  const panel = page.getByTestId("native-span-detail")
  const field = panel.locator('[data-focused-io="langfuse.trace.output"]')
  const output = field.getByRole("button", { name: "Output", exact: true })
  const load = field
    .getByRole("group", { name: "report.html" })
    .getByRole("button", { name: "Load media" })
  await html.click()
  await expect(panel).toHaveAttribute("data-span-id", "duplicate-html")
  await expect(load).toBeVisible()
  await output.click()
  await expect(output).toHaveAttribute("aria-expanded", "false")
  await expect(load).toHaveCount(0)
  await html.click()
  await expect(output).toHaveAttribute("aria-expanded", "true")
  await expect(output).toBeFocused()
  await expect(load).toBeVisible()
  expect(requests).toBe(0)

  await load.click()
  const heading = field.frameLocator("iframe").getByRole("heading", {
    name: "Recorded report",
  })
  await expect(heading).toBeVisible()
  await html.click()
  await expect(heading).toBeVisible()
  expect(requests).toBe(1)
})

test("recorded PDF and PowerPoint download URLs are actionable on demand", async ({
  page,
}, testInfo) => {
  const slidesMime =
    "application/vnd.openxmlformats-officedocument.presentationml.presentation"
  const pdfUrl = "https://media.example/linked.pdf?signature=pdf-fixture"
  const slidesUrl =
    "https://media.example/presentation?signature=slides%2Bfixture&expires=123"
  const output = (span_id: string, value: unknown) => ({
    ...trace.spans[4],
    span_id,
    name: span_id,
    attributes: { "langfuse.observation.output": value },
  })
  const contentTrace = {
    ...trace,
    spans: [
      trace.spans[0],
      output("recorded-pdf", {
        artifacts: [{ id: "f1", download_url: pdfUrl }],
      }),
      output("recorded-powerpoint", {
        filename: "Review deck.pptx",
        contentType: slidesMime,
        download_url: slidesUrl,
      }),
    ],
  }
  await prepare(page)
  await mcpPage(page, { traceDetail: true, navigate: false })
  await page.route(/\/signoz\/trace\/labs-trace\/detail(?:\?|$)/, (route) =>
    route.fulfill({ json: { code: 0, data: contentTrace } })
  )
  const requests: string[] = []
  await page.context().route("https://media.example/**", (route) => {
    const url = route.request().url()
    requests.push(url)
    return url === pdfUrl
      ? route.fulfill({
          contentType: "application/pdf",
          headers: { "Access-Control-Allow-Origin": "*" },
          body: readFileSync(
            new URL("../fixtures/trace-media/sample.pdf", import.meta.url)
          ),
        })
      : route.fulfill({ contentType: "text/plain", body: "download fixture" })
  })
  await page.goto("/trace?spaceId=space-a&agent=Codex&traceId=labs-trace")

  const index = page.getByTestId("trace-content-index")
  const panel = page.getByTestId("native-span-detail")
  const pdf = index.getByRole("button", { name: "Jump to PDF (1 span)" })
  await pdf.click()
  await expect(panel).toHaveAttribute("data-span-id", "recorded-pdf")
  const outputDisclosure = panel.getByRole("button", {
    name: "Output",
    exact: true,
  })
  const pdfCard = panel.getByRole("group", { name: "linked.pdf" })
  const loadPdf = pdfCard.getByRole("button", { name: "Load media" })
  await expect(loadPdf).toBeVisible()
  await outputDisclosure.click()
  await expect(outputDisclosure).toHaveAttribute("aria-expanded", "false")
  await expect(loadPdf).toHaveCount(0)
  await pdf.click()
  await expect(outputDisclosure).toHaveAttribute("aria-expanded", "true")
  await expect(outputDisclosure).toBeFocused()
  await expect(loadPdf).toBeVisible()
  expect(requests).toEqual([])
  await loadPdf.click()
  await expect(pdfCard.getByText("1 / 2")).toBeVisible()
  await pdf.click()
  await expect(pdfCard.getByText("1 / 2")).toBeVisible()
  expect(requests).toEqual([pdfUrl])

  await index
    .getByRole("button", { name: "Jump to PowerPoint (1 span)" })
    .click()
  await expect(panel).toHaveAttribute("data-span-id", "recorded-powerpoint")
  const slidesCard = panel.getByRole("group", { name: "Review deck.pptx" })
  const open = slidesCard.getByRole("link", { name: "Open source" })
  await expect(open).toBeVisible()
  await expect(open).toHaveAttribute("href", slidesUrl)
  await expect(open).toHaveAttribute("target", "_blank")
  await expect(open).toHaveAttribute("rel", "noopener noreferrer")
  await expect(slidesCard).not.toContainText("slides%2Bfixture")
  expect(requests).toEqual([pdfUrl])
  await page.screenshot({ path: testInfo.outputPath("review-file-action.png") })
  const popup = page.waitForEvent("popup")
  await open.click()
  const file = await popup
  await expect.poll(() => requests).toEqual([pdfUrl, slidesUrl])
  await expect(file.locator("body")).toHaveText("download fixture")
  expect(await file.evaluate(() => [window.opener, document.referrer])).toEqual(
    [null, ""]
  )
  await file.close()
})

test("native output offers one action per typed or nested PDF reference", async ({
  page,
}) => {
  const url = "https://media.example/report.pdf?signature=signed%2Bquery"
  const nestedUrl = "https://media.example/mixed-artifact.pdf"
  const span = (span_id: string, value: unknown, tool = false) => ({
    ...trace.spans[4],
    span_id,
    name: span_id,
    attributes: {
      "langfuse.observation.output": value,
      ...(tool ? { "gen_ai.operation.name": "execute_tool" } : {}),
    },
  })
  const result = {
    artifacts: [{ download_url: url }, { download_url: url }],
    summary: "Preserved report summary",
  }
  await prepare(page)
  await mcpPage(page, { traceDetail: true, navigate: false })
  await page.route(/\/signoz\/trace\/labs-trace\/detail(?:\?|$)/, (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          ...trace,
          spans: [
            trace.spans[0],
            span("typed-file", { type: "file", url }),
            span("nested-artifact", { result }),
            span(
              "mixed-artifact",
              [
                { type: "file", url },
                {
                  result: {
                    artifacts: [
                      { download_url: url },
                      { download_url: nestedUrl },
                    ],
                  },
                },
              ],
              true
            ),
          ],
        },
      },
    })
  )
  const requests: string[] = []
  await page.context().route("https://media.example/**", (route) => {
    requests.push(route.request().url())
    return route.fulfill({
      contentType: "application/pdf",
      headers: { "Access-Control-Allow-Origin": "*" },
      body: readFileSync(
        new URL("../fixtures/trace-media/sample.pdf", import.meta.url)
      ),
    })
  })
  await page.goto("/trace?spaceId=space-a&agent=Codex&traceId=labs-trace")

  const pdf = page
    .getByTestId("trace-content-index")
    .getByRole("button", { name: "Jump to PDF (3 spans)" })
  const panel = page.getByTestId("native-span-detail")
  const card = panel.getByRole("group", { name: "report.pdf" })
  for (const [index, spanId] of [
    "typed-file",
    "nested-artifact",
    "mixed-artifact",
  ].entries()) {
    await pdf.click()
    await expect(panel).toHaveAttribute("data-span-id", spanId)
    await expect(card).toHaveCount(1)
    const load = card.getByRole("button", { name: "Load media" })
    await expect(load).toBeVisible()
    expect(requests).toEqual(Array.from({ length: index }, () => url))
    await load.click()
    await expect(card.getByText("1 / 2")).toBeVisible()
    if (spanId === "nested-artifact")
      await expect(panel.getByText("result", { exact: true })).toBeVisible()
  }
  const nestedCard = panel.getByRole("group", { name: "mixed-artifact.pdf" })
  await expect(nestedCard).toHaveCount(1)
  expect(requests).toEqual([url, url, url])
  await nestedCard.getByRole("button", { name: "Load media" }).click()
  await expect(nestedCard.getByText("1 / 2")).toBeVisible()
  expect(requests).toEqual([url, url, url, nestedUrl])
})

test("the optional tool failure filter keeps other errors visible and can be removed", async ({
  page,
}) => {
  const language = "zh-CN"
  const label = (key: string) => uiText(language, `nativeSpanFilters.${key}`)
  const requests: string[] = []
  page.on("request", (request) => {
    if (request.url().includes("/api/")) requests.push(request.url())
  })
  await page.setViewportSize({ width: 390, height: 850 })
  await prepare(page, language)
  const unexpected = await publicTrace(page, {
    ...trace,
    spans: [
      ...trace.spans,
      {
        ...trace.spans[4],
        span_id: "service-error",
        name: "Storage connection",
        attributes: { "gen_ai.span.kind": "SPAN" },
        status: { code: "ERROR", message: "Unavailable" },
      },
    ],
  })
  const tree = page.getByTestId("trace-tree-results")
  const failedTool = tree.getByText("github.search", { exact: true })
  const serviceError = tree.getByText("Storage connection", { exact: true })
  await expect(failedTool).toBeVisible()
  await page.getByRole("button", { name: label("errors"), exact: true }).click()
  await expect(failedTool).toBeVisible()
  await expect(serviceError).toBeVisible()
  const filterPanel = page.getByRole("button", { name: label("title") })
  await filterPanel.click()
  const hideToolErrors = page.getByRole("checkbox", {
    name: label("hideCompletedTurnToolErrors"),
  })
  await hideToolErrors.check()
  await filterPanel.click()
  await expect(failedTool).toHaveCount(0)
  await expect(serviceError).toBeVisible()
  for (const view of ["timeline", "graph", "chain"]) {
    await page
      .getByRole("radio", { name: uiText(language, `traceLabels.${view}`) })
      .click()
    await expect(failedTool).toHaveCount(0)
    await expect(serviceError).toBeVisible()
  }
  const removeCondition = label("removeCondition").replace(
    "{{label}}",
    label("hideCompletedTurnToolErrors")
  )
  await page.getByRole("button", { name: removeCondition, exact: true }).click()
  await expect(failedTool).toBeVisible()
  await expect(serviceError).toBeVisible()
  expect(requests).toHaveLength(1)
  expect(unexpected).toEqual([])
})

test("switching from Enhanced to Original keeps the selected span after the trace reloads", async ({
  page,
}, testInfo) => {
  await prepare(page)
  await mcpPage(page, { traceDetail: true, navigate: false })
  const modes: string[] = []
  await page.route(/\/signoz\/trace\/labs-trace\/detail(?:\?|$)/, (route) => {
    const enhanced = new URL(route.request().url()).searchParams.has(
      "media_view"
    )
    modes.push(enhanced ? "enhanced" : "original")
    return route.fulfill({
      json: {
        code: 0,
        data: {
          ...trace,
          spans: trace.spans.map((span) =>
            span.span_id === "plain"
              ? {
                  ...span,
                  attributes: {
                    ...span.attributes,
                    "output.value": enhanced
                      ? "Enhanced fixture output"
                      : "Original fixture output",
                  },
                }
              : span
          ),
        },
      },
    })
  })
  await page.goto("/trace?spaceId=space-a&agent=Codex&traceId=labs-trace")
  await page
    .locator('[data-testid="native-chain-span"][data-span-id="plain"]')
    .click()
  const panel = page.getByTestId("native-span-detail")
  await expect(panel).toHaveAttribute("data-span-id", "plain")
  const original = page.getByRole("button", {
    name: uiText("en-US", "traceView.raw"),
    exact: true,
  })
  await original.click()
  await expect.poll(() => modes).toEqual(["enhanced", "original"])
  await expect(panel).toHaveAttribute("data-span-id", "plain")
  await expect(panel.getByTestId("trace-io-output")).toContainText(
    "Original fixture output"
  )
  await panel.screenshot({ path: testInfo.outputPath("span-original.png") })
})

test("nanosecond trace keeps its duration and reveals only the selected collapsed branch", async ({
  page,
}) => {
  const nested = {
    ...detail,
    spans: [
      ...detail.spans,
      { ...trace.spans[4], span_id: "other-branch", name: "Other branch" },
      {
        ...trace.spans[4],
        parent_span_id: "other-branch",
        span_id: "other-child",
        name: "Other hidden child",
      },
    ].map((span) => ({
      ...span,
      start_time_unix_nano: String(
        BigInt(Date.parse(span.start_time_unix_nano!)) * 1000000n
      ),
      end_time_unix_nano: String(
        BigInt(Date.parse(span.end_time_unix_nano!)) * 1000000n
      ),
    })),
  }
  await prepare(page)
  const unexpected = await publicTrace(page, nested)
  await expect(
    page.getByText(`${nested.spans.length} spans · 6.00s`, { exact: true })
  ).toBeVisible()
  await page.getByRole("radio", { name: "Timeline", exact: true }).click()
  await page
    .locator('button[data-slot="tooltip-trigger"]')
    .filter({ has: page.locator("svg.lucide-chevrons-down-up") })
    .click()
  await expect(page.getByText("github.search", { exact: true })).toHaveCount(0)
  await page.getByRole("cell", { name: "github", exact: true }).click()
  await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
    "data-span-id",
    "mcp"
  )
  const row = page.locator("div.cursor-pointer").filter({
    has: page.getByText("github.search", { exact: true }),
  })
  await expect(row).toBeInViewport({ ratio: 1 })
  await expect(row.locator(".absolute.top-1")).toHaveCount(1)
  await expect(
    page
      .getByTestId("trace-tree-results")
      .getByText("Other hidden child", { exact: true })
  ).toHaveCount(0)
  expect(unexpected).toEqual([])
})

for (const view of ["Chain", "Timeline"] as const) {
  for (const source of ["decision", "MCP"] as const) {
    test(`${view}: ${source} summary retains filters until its source is explicitly revealed`, async ({
      page,
    }) => {
      await prepare(page)
      const unexpected = await publicTrace(page, detail)
      await page.getByRole("radio", { name: view, exact: true }).click()
      const branch = page.locator("div.cursor-pointer").filter({
        has: page.getByText("Nested source steps", { exact: true }),
      })
      const sourceName = source === "decision" ? "route-model" : "github.search"
      const rowName =
        source === "decision" && view === "Chain" ? "Model routing" : sourceName
      const sourceRow = page.locator("div.cursor-pointer").filter({
        has: page.getByText(rowName, { exact: true }),
      })
      await expect(sourceRow).toHaveCount(1)
      await branch.getByRole("button").click()
      await expect(sourceRow).toHaveCount(0)

      // Summary navigation retains the current call-list query.
      if (source === "decision") {
        await page
          .getByRole("button", {
            name: uiText("en-US", "nativeSpanFilters.errors"),
            exact: true,
          })
          .click()
      } else {
        const filterButton = page.getByRole("button", {
          name: uiText("en-US", "nativeSpanFilters.title"),
        })
        await filterButton.click()
        await page
          .getByRole("checkbox", {
            name: uiText("en-US", "nativeSpanFilters.lowConfidence"),
            exact: true,
          })
          .check()
        await filterButton.click()
      }
      const search = page.getByPlaceholder("Search span name, ID, or scene...")
      const activeFilter = page.getByRole("button", {
        name: uiText("en-US", "nativeSpanFilters.removeCondition").replace(
          "{{label}}",
          uiText(
            "en-US",
            `nativeSpanFilters.${source === "decision" ? "errors" : "lowConfidence"}`
          )
        ),
        exact: true,
      })
      await search.fill("Unrelated step 0")
      await expect(page.getByText("0/0", { exact: true })).toBeVisible()

      // Also leave a debounce pending: it must not steal scroll after the jump.
      await search.fill("Unrelated step 1")
      await page
        .getByRole("cell")
        .filter({
          // Compact summary cells also include their column label ("Type").
          has: page.getByText(
            source === "decision" ? "Model routing" : "github",
            {
              exact: true,
            }
          ),
        })
        .click()

      await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
        "data-span-id",
        source === "decision" ? "route" : "mcp"
      )
      await expect(
        page.getByRole("heading", { name: sourceName, exact: true })
      ).toBeVisible()
      await expect(search).toHaveValue("Unrelated step 1")
      await expect(activeFilter).toBeVisible()
      await expect(sourceRow).toHaveCount(0)
      await expect(page.getByTestId("filtered-selection-notice")).toBeVisible()
      await page
        .getByRole("button", {
          name: uiText("en-US", "nativeSpanFilters.revealSelected"),
          exact: true,
        })
        .click()
      await expect(search).toHaveValue("")
      await expect(activeFilter).toHaveCount(0)
      await expect(sourceRow).toBeInViewport({ ratio: 1 })
      if (view === "Chain")
        await expect(sourceRow.locator(".ring-1")).toHaveCount(1)
      else await expect(sourceRow).toHaveClass(/bg-accent/)
      await expect(page.getByText("0/0", { exact: true })).toHaveCount(0)
      expect(unexpected).toEqual([])
    })
  }
}

for (const view of ["Chain", "Timeline"] as const) {
  test(`${view}: a selected MCP retry expands and stands apart from the active search match`, async ({
    page,
  }) => {
    const rowTestId =
      view === "Chain" ? "native-chain-span" : "native-timeline-span"
    const row = (spanId: string) =>
      page.locator(`[data-testid="${rowTestId}"][data-span-id="${spanId}"]`)
    await prepare(page)
    const unexpected = await publicTrace(page, githubCallsTrace(2))
    await page.getByRole("radio", { name: view, exact: true }).click()
    await page
      .getByRole("button", {
        name: uiText("en-US", "nativeSpanFilters.errors"),
        exact: true,
      })
      .click()
    await page
      .getByRole("button", {
        name: uiText("en-US", "traceLabels.collapseAll"),
        exact: true,
      })
      .click()
    const search = page.getByPlaceholder("Search span name, ID, or scene...")
    await search.fill("github.search")
    await expect(page.getByText("1/2", { exact: true })).toBeVisible()
    const firstRow = row("github-first")
    const retryRow = row("github-retry-last")
    await expect(firstRow).toHaveAttribute("data-search-active", "true")
    await expect(retryRow).toHaveCount(0)

    const serverRow = page
      .getByRole("row")
      .filter({ has: page.getByText("github", { exact: true }) })
    await serverRow.click()
    await expect(page.locator("[data-mcp-call]")).toHaveCount(2)
    const retryCall = page.locator(
      '[data-mcp-call] button[title="github-retry-last"]'
    )
    await retryCall.click()
    const panel = page.getByTestId("native-span-detail")
    await expect(panel).toHaveAttribute("data-span-id", "github-retry-last")
    await expect(retryRow).toBeVisible()
    await expect(retryRow).toHaveAttribute("data-selected", "true")
    expect(await retryRow.getAttribute("data-search-active")).toBeNull()
    await expect(retryRow).toBeInViewport({ ratio: 1 })
    await expect(firstRow).toHaveAttribute("data-search-active", "true")
    expect(await firstRow.getAttribute("data-selected")).toBeNull()
    const activeFilter = page.getByRole("button", {
      name: uiText("en-US", "nativeSpanFilters.removeCondition").replace(
        "{{label}}",
        uiText("en-US", "nativeSpanFilters.errors")
      ),
      exact: true,
    })
    await expect(search).toHaveValue("github.search")
    await expect(page.getByText("1/2", { exact: true })).toBeVisible()
    await expect(activeFilter).toBeVisible()

    await page.locator("[data-return-trace]").click()
    await expect(retryCall).toBeFocused()
    await expect(search).toHaveValue("github.search")
    await expect(page.getByText("1/2", { exact: true })).toBeVisible()
    await expect(activeFilter).toBeVisible()
    await expect(retryRow).toHaveCount(0)
    await expect(firstRow).toBeInViewport({ ratio: 1 })
    await expect(firstRow).toHaveAttribute("data-search-active", "true")
    expect(unexpected).toEqual([])
  })
}

for (const width of [390, 800]) {
  test(`narrow ${width}px: Back to trace restores an open Call list after opening the last MCP call`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 900 })
    await prepare(page)
    const unexpected = await publicTrace(page, githubCallsTrace(8))
    const toggle = page.getByTestId("trace-call-list-toggle")
    await expect(toggle).toHaveAttribute("aria-expanded", "true")
    await expect(page.getByTestId("trace-tree-pane")).toBeVisible()
    const serverRow = page
      .getByRole("row")
      .filter({ has: page.getByText("github", { exact: true }) })
    await serverRow.scrollIntoViewIfNeeded()
    await serverRow.click()
    await expect(page.locator("[data-mcp-call]")).toHaveCount(5)
    await page
      .getByRole("button", {
        name: uiText("en-US", "traceRecords.all"),
        exact: true,
      })
      .click()
    await expect(page.locator("[data-mcp-call]")).toHaveCount(8)
    const lastCall = page.locator(
      '[data-mcp-call] button[title="github-retry-last"]'
    )
    await lastCall.scrollIntoViewIfNeeded()
    const before = await lastCall.boundingBox()
    await lastCall.click()
    await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
      "data-span-id",
      "github-retry-last"
    )
    await expect(toggle).toHaveAttribute("aria-expanded", "false")
    await expect(page.getByTestId("trace-tree-pane")).toBeHidden()

    await page.locator("[data-return-trace]").click()
    await expect(toggle).toHaveAttribute("aria-expanded", "true")
    await expect(page.getByTestId("trace-tree-pane")).toBeVisible()
    await expect(lastCall).toBeFocused()
    await expect(lastCall).toBeInViewport({ ratio: 1 })
    await expect(page.locator("[data-mcp-call]")).toHaveCount(8)
    await expect
      .poll(async () => {
        const after = await lastCall.boundingBox()
        return before && after ? Math.abs(after.y - before.y) : Infinity
      })
      .toBeLessThan(2)
    expect(unexpected).toEqual([])
  })
}
