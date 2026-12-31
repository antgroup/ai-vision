import assert from "node:assert/strict"
import test from "node:test"
import {
  getPresetTimeWindow,
  getTracePresetTimeWindow,
} from "../src/lib/timeFilter.ts"

test("yesterday covers the previous local calendar day with an exclusive end", () => {
  const originalTZ = process.env.TZ
  try {
    const cases = [
      [
        "Asia/Shanghai",
        "2026-12-31T05:10:01Z",
        "2026-12-29T16:00:00.000Z",
        "2026-12-30T16:00:00.000Z",
      ],
      [
        "Asia/Shanghai",
        "2027-01-01T05:10:01Z",
        "2026-12-30T16:00:00.000Z",
        "2026-12-31T16:00:00.000Z",
      ],
      [
        "Asia/Shanghai",
        "2026-03-01T05:10:01Z",
        "2026-02-27T16:00:00.000Z",
        "2026-02-28T16:00:00.000Z",
      ],
      [
        "America/New_York",
        "2026-03-09T16:00:00Z",
        "2026-03-08T05:00:00.000Z",
        "2026-03-09T04:00:00.000Z",
      ],
      [
        "America/New_York",
        "2026-11-02T17:00:00Z",
        "2026-11-01T04:00:00.000Z",
        "2026-11-02T05:00:00.000Z",
      ],
    ]
    for (const [zone, now, from, to] of cases) {
      process.env.TZ = zone
      const window = getTracePresetTimeWindow("yesterday", new Date(now))
      assert.deepEqual(window, { from, to }, `${zone}: ${now}`)
      assert.deepEqual(getPresetTimeWindow("yesterday", new Date(now)), {
        from,
        to: new Date(Date.parse(to) - 1000).toISOString(),
      })
    }
    process.env.TZ = "Asia/Shanghai"
    const window = getTracePresetTimeWindow(
      "yesterday",
      new Date("2026-12-31T05:10:01Z")
    )
    const contains = (sample: string) =>
      Date.parse(window.from) <= Date.parse(sample) &&
      Date.parse(sample) < Date.parse(window.to)
    assert.equal(contains("2026-12-30T15:59:59.000Z"), true)
    assert.equal(contains("2026-12-30T15:59:59.500Z"), true)
    assert.equal(contains("2026-12-30T15:59:59.999Z"), true)
    assert.equal(contains("2026-12-30T16:00:00.000Z"), false)
  } finally {
    if (originalTZ === undefined) delete process.env.TZ
    else process.env.TZ = originalTZ
  }
})
