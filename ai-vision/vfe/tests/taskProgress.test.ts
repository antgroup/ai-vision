import assert from "node:assert/strict"
import test from "node:test"
import {
  acceptProgressSnapshot,
  isProgressStale,
  progressAgeMs,
  type TaskProgressDTO,
} from "../src/components/diagnose/job/taskProgress.ts"

function makeProgress(
  attempt: number,
  sequence: number,
  updatedAt = "2027-01-01T12:00:00.000Z"
): TaskProgressDTO {
  return {
    schema_version: 1,
    worker_uuid: "w1",
    attempt,
    sequence,
    updated_at: updatedAt,
    samples: { completed: sequence, total: 100 },
    checks: { completed: sequence * 3, total: 300 },
    wall_elapsed_ms: 5000,
    cumulative_work_ms: 12000,
    throughput_samples_per_sec: 2,
    active_stage: "evaluate",
    stages: {
      retrieval: 100,
      pre_evaluate: 20,
      projection: 50,
      evaluate: 11830,
    },
    evaluators: {
      d1: {
        name: "SlowJudge",
        completed_checks: sequence,
        cumulative_ms: 9000,
        in_flight: 1,
      },
    },
    bottleneck: {
      kind: "evaluator",
      id: "d1",
      label: "SlowJudge",
      duration_ms: 9000,
      in_flight: 1,
    },
  }
}

test("acceptProgressSnapshot enforces monotonic (attempt, sequence) order on reconnect", () => {
  const s1 = makeProgress(1, 5)
  assert.equal(acceptProgressSnapshot(null, s1), s1)
  // Older sequence in same attempt is ignored
  assert.equal(acceptProgressSnapshot(s1, makeProgress(1, 4)), s1)
  // Equal sequence is ignored
  assert.equal(acceptProgressSnapshot(s1, makeProgress(1, 5)), s1)
  // Newer sequence accepted
  const s2 = makeProgress(1, 6)
  assert.equal(acceptProgressSnapshot(s1, s2), s2)
  // Higher attempt always supersedes even with lower sequence
  const a2 = makeProgress(2, 1)
  assert.equal(acceptProgressSnapshot(s2, a2), a2)
  // Stale attempt from reconnect is rejected
  assert.equal(acceptProgressSnapshot(a2, makeProgress(1, 99)), a2)
})

test("isProgressStale and progressAgeMs detect delayed updates accurately", () => {
  const base = makeProgress(1, 2, "2027-01-01T12:00:00.000Z")
  const baseMs = new Date("2027-01-01T12:00:00.000Z").getTime()
  assert.equal(isProgressStale(base, baseMs + 5_000, 10_000), false)
  assert.equal(isProgressStale(base, baseMs + 11_000, 10_000), true)
  assert.equal(progressAgeMs(base, baseMs + 4_500), 4_500)
  assert.equal(progressAgeMs(null, baseMs), null)
})
