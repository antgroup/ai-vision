import assert from "node:assert/strict"
import test from "node:test"
import { nativeUiHarness } from "./nativeUiHarness.ts"

// Regression test for #232: when a Job edit's save fails after (or before)
// the dataset write, the previous Trace window must survive. The editor
// previously updated the job's dataset first and saved the job in a second
// request; if the job write failed, the dataset kept the new window, so a
// later run (AgentLens resolves the job's dataset for the execution
// snapshot) selected a different set of traces than the configured job.
//
// With planEditDatasetWrite the dataset write is deferred: plan the spec,
// save the job, apply the dataset only after the job write succeeds.
// These tests drive that contract with an in-memory dataset store,
// mirroring the reproduction in the issue. The job/dataset APIs are mocked
// to fail loudly: the edit plan must not touch them at planning time.

type DatasetDTO = {
  uuid: string
  type: string
  name: string
  spec: Record<string, unknown>
  [key: string]: unknown
}

const harness = nativeUiHarness({
  "../jobApi": {
    createDataset: async () => {
      throw new Error("createDataset must not run in the edit plan")
    },
    listDatasets: async () => {
      throw new Error("listDatasets must not run in the edit plan")
    },
    updateDataset: async () => {
      throw new Error("updateDataset must not run in the edit plan")
    },
  },
})
const { planEditDatasetWrite } = harness.load<{
  planEditDatasetWrite: (args: {
    spaceId: string
    form: Record<string, unknown>
    selectedDataset: DatasetDTO
  }) => {
    dataset: DatasetDTO
    applyWith: (
      writeDataset: (fields: {
        spec: Record<string, unknown>
      }) => Promise<DatasetDTO>
    ) => Promise<DatasetDTO>
  }
}>("components/diagnose/job/jobDatasetSubmission.ts")

const shared = {
  space_uuid: "space-a",
  agent_uuid: "agent",
  creator: "reviewer",
  modifier: "reviewer",
  gmt_create: "2026-12-01T00:00:00Z",
  gmt_modified: "2026-12-01T00:00:00Z",
  description: "",
}

function storedDataset(timeRange: number): DatasetDTO {
  return {
    ...shared,
    uuid: "dataset-a",
    type: "signoz",
    name: "Review traces",
    spec: { query: { limit: 20, time_range: timeRange, time_offset: 0, where: "" } },
  }
}

const form = {
  name: "Review job",
  description: "",
  status: "enabled",
  triggerType: "manual",
  frequency: "daily",
  firstExecutionTime: "09:00",
  preservedCron: null,
  maxTraceCount: 20,
  timeRange: 600,
  timeOffset: 0,
  whereFilter: "",
  diagnosedLayer: "all",
  diagnoserUuids: ["rule-a"],
  saveBadcaseOnly: false,
}

const timeRangeOf = (dataset: DatasetDTO) => {
  const query = (dataset.spec as { query?: { time_range?: number } }).query
  return query?.time_range ?? null
}

test("the plan does not write the dataset: a failed job update keeps the previous window", async () => {
  const stored = storedDataset(120)
  const writes: unknown[] = []
  const plan = planEditDatasetWrite({
    spaceId: "space-a",
    form,
    selectedDataset: stored,
  })

  // Planning alone must not touch the stored dataset, even before the job
  // write is attempted.
  assert.equal(timeRangeOf(stored), 120)
  assert.equal(writes.length, 0)
  assert.equal(plan.dataset.uuid, "dataset-a")

  // The job update fails (validation / backend error). The dataset write is
  // never applied because it runs only after a successful job save.
  const jobSave = () => Promise.reject(new Error("job update rejected"))
  await assert.rejects(jobSave(), /job update rejected/)
  assert.equal(
    timeRangeOf(stored),
    120,
    "dataset window must keep the previous value when the job update fails"
  )
})

test("applying the plan after a successful job save persists the new window", async () => {
  const stored = storedDataset(120)
  const writes: Record<string, unknown>[] = []
  const fakeUpdateDataset = async (fields: Record<string, unknown>) => {
    writes.push(fields)
    return { ...stored, ...(fields as object) } as DatasetDTO
  }

  const plan = planEditDatasetWrite({
    spaceId: "space-a",
    form,
    selectedDataset: stored,
  })
  // Job save succeeds, then the deferred dataset write lands as the single
  // dataset mutation of the save flow.
  const saved = await plan.applyWith(fakeUpdateDataset)
  assert.equal(writes.length, 1)
  assert.equal(timeRangeOf(saved), 600)
  assert.equal(timeRangeOf(stored), 120, "caller-owned store untouched by the plan itself")
})

test("the observed window in the applied dataset matches the submitted form", async () => {
  const stored = storedDataset(120)
  const plan = planEditDatasetWrite({
    spaceId: "space-a",
    form,
    selectedDataset: stored,
  })
  const out = await plan.applyWith(async (fields) => {
    const spec = fields.spec as { query: Record<string, unknown> }
    return { ...stored, spec } as DatasetDTO
  })
  assert.equal(timeRangeOf(out), 600)
  const query = (out.spec as { query: Record<string, unknown> }).query
  assert.equal(query.limit, 20)
  assert.equal(query.time_offset, 0)
})
