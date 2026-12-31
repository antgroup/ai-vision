import assert from "node:assert/strict"
import test from "node:test"

import {
  canCancelTask,
  taskDisplayStatus,
} from "../src/components/diagnose/job/taskCancellation.ts"
import type { TaskDTO, TaskStatus } from "../src/components/diagnose/types.ts"

const requested = "2026-12-31T15:00:00+08:00"

function task(
  status: TaskStatus,
  cancel_requested_at: string | null = null
): TaskDTO {
  return {
    uuid: "task",
    job_uuid: "job",
    status,
    cancel_requested_at,
    worker: "worker",
    scheduled_at: requested,
    started_at: requested,
    finished_at: null,
    attempt: 1,
    msg: "",
    stats: null,
    gmt_create: requested,
    gmt_modified: requested,
  }
}

test("only managers can cancel active tasks without an accepted stop request", () => {
  for (const status of ["pending", "dispatched", "running"] as const) {
    assert.equal(canCancelTask(task(status), true), true)
    assert.equal(canCancelTask(task(status), false), false)
    assert.equal(canCancelTask(task(status, requested), true), false)
  }

  for (const status of ["failed", "succeeded", "canceled"] as const) {
    assert.equal(canCancelTask(task(status), true), false)
  }
})

test("the presentation distinguishes running, accepted and stopped states", () => {
  assert.equal(taskDisplayStatus("running"), "running")
  assert.equal(taskDisplayStatus("running", requested), "canceling")
  assert.equal(taskDisplayStatus("canceled", requested), "canceled")
})
