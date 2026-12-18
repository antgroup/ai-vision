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
