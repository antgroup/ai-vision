import { expect, test } from "@playwright/test"
import { qualityPage } from "./qualityOverview.fixtures"

test.use({ timezoneId: "UTC" })

test("BadCase list keeps a failed job read stopped until an explicit retry", async ({
  page,
}) => {
  let requests = 0
  let allowed = 1
  let unavailable = true
  const { recordsRequests, unexpected } = await qualityPage(
    page,
    "en-US",
    "list",
    {
      jobsUnavailable: () => {
        expect(
          ++requests,
          "one job read per explicit attempt"
        ).toBeLessThanOrEqual(allowed)
        return unavailable
      },
    }
  )

  const error = page.getByRole("alert").filter({ hasText: /diagnosis jobs/i })
  const retry = error.getByRole("button", { name: "Retry" })
  await expect(retry).toBeVisible()
  await expect(
    page.getByText(/No (Matching BadCase|BadCase Records)/)
  ).toHaveCount(0)
  expect(recordsRequests).toHaveLength(0)

  await expect(
    page.waitForRequest("**/diagnose/jobs?*", { timeout: 750 })
  ).rejects.toThrow(/Timeout/)

  // A persistent failure must return to the same actionable state, not the
  // empty list. Only a later explicit retry may load the recovered service.
  allowed++
  await retry.click()
  await expect.poll(() => requests).toBe(2)
  await expect(retry).toBeVisible()
  expect(recordsRequests).toHaveLength(0)

  unavailable = false
  allowed++
  await retry.click()
  await expect(
    page.getByRole("combobox", { name: /Diagnosis Job/ })
  ).toContainText("Delivery review")
  await expect(
    page.getByText("No BadCase Records", { exact: true })
  ).toBeVisible()
  await expect(error).toHaveCount(0)
  expect(
    recordsRequests.some((url) =>
      url.searchParams.getAll("job_uuid").includes("job")
    )
  ).toBe(true)
  expect(requests).toBe(3)
  expect(unexpected).toEqual([])
})

for (const stillUnavailable of [false, true]) {
  test(`BadCase keeps an offline job retry pending when reconnection ${stillUnavailable ? "still fails" : "recovers"}`, async ({
    context,
    page,
  }) => {
    let requests = 0
    let allowed = 1
    let unavailable = true
    const { recordsRequests, unexpected } = await qualityPage(
      page,
      "en-US",
      "list",
      {
        jobsUnavailable: () => {
          expect(++requests, "one job read per attempt").toBeLessThanOrEqual(
            allowed
          )
          return unavailable
        },
      }
    )

    const retry = page.getByRole("button", { name: "Retry", exact: true })
    const reset = page.getByRole("button", {
      name: "Reset Filters",
      exact: true,
    })
    const empty = page.getByText(/No (Matching BadCase|BadCase Records)/)
    const waiting = page.getByRole("status").filter({
      hasText: "Waiting for a network connection to load diagnosis jobs.",
    })
    await expect(retry).toBeVisible()
    await context.setOffline(true)
    await page.waitForFunction(() => !navigator.onLine)
    await retry.click()

    await expect(empty).toHaveCount(0)
    await expect(waiting).toBeVisible()
    await expect(reset).toHaveCount(0)
    await expect(retry).toHaveCount(0)
    expect(requests).toBe(1)
    expect(recordsRequests).toHaveLength(0)

    unavailable = stillUnavailable
    allowed++
    await context.setOffline(false)
    if (stillUnavailable) {
      await expect(retry).toBeVisible()
      await expect(waiting).toHaveCount(0)
      await expect(empty).toHaveCount(0)
      await expect(reset).toHaveCount(0)
      expect(requests).toBe(2)
      expect(recordsRequests).toHaveLength(0)
      await expect(
        page.waitForRequest("**/diagnose/jobs?*", { timeout: 750 })
      ).rejects.toThrow(/Timeout/)

      unavailable = false
      allowed++
      await retry.click()
    }

    await expect(
      page.getByRole("combobox", { name: /Diagnosis Job/ })
    ).toContainText("Delivery review")
    await expect(
      page.getByText("No BadCase Records", { exact: true })
    ).toBeVisible()
    await expect(waiting).toHaveCount(0)
    await expect(retry).toHaveCount(0)
    expect(
      recordsRequests.some((url) =>
        url.searchParams.getAll("job_uuid").includes("job")
      )
    ).toBe(true)
    expect(requests).toBe(stillUnavailable ? 3 : 2)
    expect(unexpected).toEqual([])
  })
}
