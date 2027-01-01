import assert from "node:assert/strict"
import test from "node:test"
import {
  getNextScheduledTime,
  getServerOffsetMinutes,
  parseJobSchedule,
} from "../src/components/diagnose/job/jobSchedulePreview.ts"
import { nativeUiHarness, uiElements, uiText } from "./nativeUiHarness.ts"

type Component = (props: Record<string, unknown>) => unknown

function feedbackTime(timestamp: string) {
  const harness = nativeUiHarness({
    "@/lib/utils": { cn: (...values: string[]) => values.join(" ") },
    "../badcase/BadCaseStatusBadge": { BadCaseStatusBadge: "status" },
  })
  const { FeedbackBar } = harness.load<{ FeedbackBar: Component }>(
    "components/diagnose/badcase-detail/FeedbackBar.tsx"
  )
  const tree = FeedbackBar({
    status: "confirmed",
    reviewedAt: timestamp,
    onSubmit: () => {},
    onClose: () => {},
  })
  const footer = uiElements(tree, "ResolvedFooter")[0]
  assert.ok(footer)
  return uiText((footer.type as Component)(footer.props))
}

test("diagnosis feedback displays aware service times in the browser timezone", () => {
  const originalTimezone = process.env.TZ
  try {
    process.env.TZ = "Asia/Shanghai"
    for (const timestamp of [
      "2026-10-08T13:30:39.660141+00:00",
      "2026-10-08T13:30:39.660141Z",
      "2026-10-08T21:30:39.660141+08:00",
    ]) {
      assert.match(feedbackTime(timestamp), /2026-10-08 21:30:39/)
    }
    // Legacy Shanghai-local naive values retain the existing local parsing.
    assert.match(feedbackTime("2026-10-08T21:30:39"), /2026-10-08 21:30:39/)

    process.env.TZ = "UTC"
    assert.match(
      feedbackTime("2026-10-08T21:30:39+08:00"),
      /2026-10-08 13:30:39/
    )

    process.env.TZ = "America/New_York"
    assert.match(feedbackTime("2026-03-08T07:30:39Z"), /2026-03-08 03:30:39/)
  } finally {
    if (originalTimezone === undefined) delete process.env.TZ
    else process.env.TZ = originalTimezone
  }
})

const t = (key: string) => key

function withTimezones<T>(zones: string[], run: () => T): T[] {
  const originalTimezone = process.env.TZ
  try {
    return zones.map((zone) => {
      process.env.TZ = zone
      return run()
    })
  } finally {
    if (originalTimezone === undefined) delete process.env.TZ
    else process.env.TZ = originalTimezone
  }
}

test("server offset is read from the aware timestamp suffix", () => {
  assert.equal(getServerOffsetMinutes("2026-01-05T16:05:00+08:00"), 480)
  assert.equal(getServerOffsetMinutes("2026-01-05T03:05:00-05:00"), -300)
  assert.equal(getServerOffsetMinutes("2026-01-05T08:05:00Z"), 0)
  assert.equal(getServerOffsetMinutes("2026-01-05T08:05:00+00:00"), 0)
  assert.equal(getServerOffsetMinutes("2026-01-05T08:05:00"), 0)
  assert.equal(getServerOffsetMinutes("invalid"), 0)
  assert.equal(getServerOffsetMinutes(undefined), 0)
})

test("weekday preview resolves to one instant across browser timezones", () => {
  const schedule = parseJobSchedule("30 9 * * 1-5", t)
  assert.ok(schedule)
  const now = new Date("2026-01-05T08:05:00Z")
  const browserZones = ["UTC", "Asia/Shanghai", "America/New_York"]

  const utcServerOffset = getServerOffsetMinutes("2026-01-05T08:05:00Z")
  const utcServerResults = withTimezones(browserZones, () =>
    getNextScheduledTime(schedule, now, utcServerOffset)?.toISOString()
  )
  assert.deepEqual(utcServerResults, [
    "2026-01-05T09:30:00.000Z",
    "2026-01-05T09:30:00.000Z",
    "2026-01-05T09:30:00.000Z",
  ])

  const shanghaiServerOffset = getServerOffsetMinutes(
    "2026-01-05T16:05:00+08:00"
  )
  const shanghaiServerResults = withTimezones(browserZones, () =>
    getNextScheduledTime(schedule, now, shanghaiServerOffset)?.toISOString()
  )
  assert.deepEqual(shanghaiServerResults, [
    "2026-01-06T01:30:00.000Z",
    "2026-01-06T01:30:00.000Z",
    "2026-01-06T01:30:00.000Z",
  ])
})

test("weekday and daily previews keep server-calendar weekend boundaries", () => {
  const weekday = parseJobSchedule("30 9 * * 1-5", t)
  const daily = parseJobSchedule("30 9 * * *", t)
  assert.ok(weekday && daily)

  // Friday 10:00 UTC: weekday skips Sat/Sun to Monday, daily runs Saturday.
  assert.equal(
    getNextScheduledTime(
      weekday,
      new Date("2026-12-25T10:00:00Z"),
      0
    )?.toISOString(),
    "2026-12-28T09:30:00.000Z"
  )
  assert.equal(
    getNextScheduledTime(
      daily,
      new Date("2026-12-25T10:00:00Z"),
      0
    )?.toISOString(),
    "2026-12-26T09:30:00.000Z"
  )

  // Saturday 01:00 on the +08:00 server while UTC is still Friday 17:00;
  // the next daily run is later that same Saturday morning, not Sunday.
  const now = new Date("2026-12-25T17:00:00Z")
  assert.equal(
    getNextScheduledTime(weekday, now, 480)?.toISOString(),
    "2026-12-28T01:30:00.000Z"
  )
  assert.equal(
    getNextScheduledTime(daily, now, 480)?.toISOString(),
    "2026-12-26T01:30:00.000Z"
  )

  // 09:00 on a -05:00 server: morning slot is still ahead even though it is
  // already 14:00 UTC, and rolls to Tuesday once past 09:30 server time.
  assert.equal(
    getNextScheduledTime(
      weekday,
      new Date("2026-01-05T14:00:00Z"),
      -300
    )?.toISOString(),
    "2026-01-05T14:30:00.000Z"
  )
  assert.equal(
    getNextScheduledTime(
      weekday,
      new Date("2026-01-05T15:00:00Z"),
      -300
    )?.toISOString(),
    "2026-01-06T14:30:00.000Z"
  )
})
