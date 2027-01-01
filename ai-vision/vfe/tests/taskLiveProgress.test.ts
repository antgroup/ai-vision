import assert from "node:assert/strict"
import test from "node:test"

import {
  acceptProgress,
  pollIntervalMs,
  progressView,
  runningElapsedMs,
  visibleProgress,
} from "../src/components/diagnose/job/taskLiveProgress.ts"
import { liveProgressFixture as progress } from "./taskLiveProgressFixture.ts"

test("poll interval follows task status and backs off after failed polls", () => {
  assert.equal(pollIntervalMs("running", 0), 2000)
  assert.equal(pollIntervalMs("pending", 0), 5000)
  assert.equal(pollIntervalMs("dispatched", 0), 5000)
  for (const status of ["succeeded", "failed", "canceled"] as const) {
    assert.equal(pollIntervalMs(status, 0), false)
    assert.equal(pollIntervalMs(status, 3), false)
  }
  assert.equal(pollIntervalMs(undefined, 0), false)
  assert.deepEqual(
    [1, 2, 3, 4, 5, 9].map((failures) => pollIntervalMs("running", failures)),
    [2000, 4000, 8000, 15000, 15000, 15000]
  )
  assert.equal(pollIntervalMs(undefined, 1), 2000)
})

test("progress view anchors age to the server and flags stale or reconnecting state", () => {
  const fresh = progressView(progress(), "running", 10_000, 11_500, false)
  assert.equal(fresh.ageMs, 2500)
  assert.equal(fresh.isStale, false)
  assert.equal(fresh.connection, "live")
  assert.equal(fresh.samplesPct, 42)
  assert.equal(fresh.checksPct, 42)

  const stale = progressView(progress(), "running", 10_000, 24_000, false)
  assert.equal(stale.ageMs, 15_000)
  assert.equal(stale.isStale, true)

  const terminal = progressView(progress(), "failed", 10_000, 99_000, true)
  assert.equal(terminal.isStale, false)
  assert.equal(terminal.connection, "reconnecting")
  assert.equal(terminal.interrupted, true)
  assert.equal(
    progressView(progress({ is_final: true }), "succeeded", 0, 0, false)
      .interrupted,
    false
  )

  // A browser clock behind the receipt time never produces a negative age.
  assert.equal(
    progressView(progress(), "running", 10_000, 0, false).ageMs,
    1000
  )

  const empty = progress()
  empty.samples = { scanned: 0, total: 0, hydrated: 0, completed: 0 }
  empty.checks = { ...empty.checks, planned: 0, completed: 0 }
  const zero = progressView(empty, "succeeded", 0, 0, false)
  assert.equal(zero.samplesPct, 100)
  assert.equal(zero.checksPct, 100)
})

test("progress is indeterminate before the sample total is known", () => {
  const discovering = progress({ active_stage: "trace_discovery" })
  discovering.samples = {
    scanned: null,
    total: null,
    hydrated: 0,
    completed: 0,
  }
  discovering.checks = { ...discovering.checks, planned: null, completed: 0 }
  const view = progressView(discovering, "running", 0, 0, false)
  assert.equal(view.samplesPct, null)
  assert.equal(view.checksPct, null)
})

test("accepted progress keeps the attempt and sequence high-water mark", () => {
  const first = progress({ seq: 5 })
  assert.deepEqual(acceptProgress(null, first), {
    accepted: true,
    progress: first,
  })
  assert.equal(acceptProgress(first, progress({ seq: 4 })).progress, first)
  assert.equal(acceptProgress(first, progress({ seq: 4 })).accepted, false)
  const same = progress({ seq: 5 })
  assert.equal(acceptProgress(first, same).progress, same)

  const retry = progress({ attempt: 2, seq: 1 })
  assert.equal(acceptProgress(first, retry).progress, retry)
  const late = progress({ attempt: 1, seq: 99 })
  assert.equal(acceptProgress(retry, late).progress, retry)

  const final = progress({ attempt: 2, seq: 1, is_final: true })
  assert.equal(acceptProgress(retry, final).progress, final)

  // A terminal response without progress keeps the last accepted snapshot.
  assert.deepEqual(acceptProgress(final, null), {
    accepted: false,
    progress: final,
  })
  assert.equal(acceptProgress(final, undefined).progress, final)
})

test("held progress is shown only for the task's current attempt and exposed statuses", () => {
  const held = progress({ attempt: 2 })
  assert.equal(visibleProgress(held, "running", 2), held)
  assert.equal(visibleProgress(held, "succeeded", 2), held)
  assert.equal(visibleProgress(held, "failed", 2), held)
  assert.equal(visibleProgress(held, "pending", 2), null)
  assert.equal(visibleProgress(held, "dispatched", 2), null)
  assert.equal(visibleProgress(held, "running", 3), null)
  assert.equal(visibleProgress(null, "running", 2), null)
})

test("running elapsed time uses the server clock plus local time since receipt", () => {
  assert.equal(
    runningElapsedMs(
      "2026-12-31T10:00:00+08:00",
      "2026-12-31T10:00:28+08:00",
      5000,
      7000
    ),
    30_000
  )
  assert.equal(runningElapsedMs(null, "2026-12-31T10:00:28+08:00", 0, 0), null)
  assert.equal(runningElapsedMs("2026-12-31T10:00:00+08:00", null, 0, 0), null)
})
