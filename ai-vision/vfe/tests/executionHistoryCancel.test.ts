import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { resolve } from "node:path"
import test from "node:test"
import { fileURLToPath } from "node:url"

import { nativeUiHarness, uiText } from "./nativeUiHarness.ts"
import type {
  JudgeRequestSummary,
  TaskDTO,
  TaskRecord,
} from "../src/components/diagnose/types.ts"

const localesDir = resolve(
  fileURLToPath(new URL("../src/i18n/locales/", import.meta.url))
)

function makeTask(overrides: Partial<TaskDTO> = {}): TaskDTO {
  return {
    uuid: "t-cancel-001",
    job_uuid: "j-1",
    status: "running",
    worker: "worker-1",
    scheduled_at: "2027-01-01T01:00:00+08:00",
    started_at: "2027-01-01T01:00:05+08:00",
    cancel_requested_at: null,
    finished_at: null,
    attempt: 1,
    msg: "",
    stats: null,
    gmt_create: "2027-01-01T01:00:00+08:00",
    gmt_modified: "2027-01-01T01:00:05+08:00",
    ...overrides,
  }
}

test("toTaskRecord preserves canceling status, cancel_requested_at, and nullable unbounded caps", () => {
  const { load } = nativeUiHarness({
    "./diagnoser/management": {
      directoryCategory: () => ({}),
      managementStatus: () => "unknown",
    },
    "./resourceScopes": { isUserSharedSpace: () => false },
    "./specialistLabels": { specialistLabels: () => null },
    "./builtinDiagnoserPolicy": { builtinRuleSource: () => null },
    "./diagnosisResultLabels": { builtinResultLabels: () => null },
    "./diagnosisEvidence": { diagnosisEvidence: () => ({}) },
    "./diagnosisRunLabels": {
      coreDiagnoserLabels: () => null,
      savedCoreVariant: () => null,
    },
  })
  const { toTaskRecord } = load("components/diagnose/diagnoseAdapters.ts") as {
    toTaskRecord: (dto: TaskDTO) => TaskRecord
  }
  const dto = makeTask({
    status: "canceling",
    cancel_requested_at: "2027-01-01T01:01:00+08:00",
    finished_at: null,
    judge_request_summary_state: "available",
    judge_request_summary: {
      reserved_slots: 3,
      response_confirmed_attempts: 3,
      unknown_attempts: 0,
      request_error_attempts: 0,
      total_cap: null,
      per_case_cap: null,
      input_tokens: 0,
      output_tokens: null,
      total_tokens: null,
      usage_known_attempts: {
        input_tokens: 3,
        output_tokens: 1,
        total_tokens: 1,
      },
      known_token_totals: {
        input_tokens: 0,
        output_tokens: 15,
        total_tokens: 15,
      },
    },
  })

  const record = toTaskRecord(dto)
  assert.equal(record.status, "canceling")
  assert.equal(record.cancelRequestedAt, "2027-01-01T01:01:00+08:00")
  assert.equal(record.finishedAt, null)
  assert.equal(record.judgeRequestSummary?.input_tokens, 0)
  assert.equal(record.judgeRequestSummary?.output_tokens, null)
  assert.equal(record.judgeRequestSummary?.total_cap, null)
})

test("quickOutcome treats canceling as in-progress and canceled as terminal", () => {
  const { load } = nativeUiHarness()
  const { quickOutcome } = load("components/diagnose/quickDiagnosis.ts") as {
    quickOutcome: (task: TaskDTO) => string
  }
  assert.equal(quickOutcome(makeTask({ status: "canceling" })), "running")
  assert.equal(quickOutcome(makeTask({ status: "canceled" })), "failed")
})

test("JudgeRequestSummaryView distinguishes explicit zero from unknown and omits caps when null", () => {
  const { load } = nativeUiHarness()
  const { JudgeRequestSummaryView } = load(
    "components/diagnose/JudgeRequestSummaryView.tsx"
  ) as {
    JudgeRequestSummaryView: (props: {
      summary: JudgeRequestSummary | null
      state: "available" | "not_enabled" | "unavailable"
    }) => unknown
  }
  const tree = JudgeRequestSummaryView({
    state: "available",
    summary: {
      reserved_slots: 2,
      response_confirmed_attempts: 2,
      unknown_attempts: 0,
      request_error_attempts: 0,
      total_cap: null,
      per_case_cap: null,
      input_tokens: 0,
      output_tokens: null,
      total_tokens: null,
      usage_known_attempts: {
        input_tokens: 2,
        output_tokens: 1,
        total_tokens: 1,
      },
      known_token_totals: {
        input_tokens: 0,
        output_tokens: 42,
        total_tokens: 42,
      },
    },
  })
  const text = uiText(tree)
  assert.ok(!text.includes("diagnose.quick.budget.caps"))
  assert.ok(text.includes("diagnose.quick.budget.unknown"))
  assert.ok(text.includes("42"))
})

test("cooperative cancellation i18n keys have 1-to-1 parity across en-US, zh-CN, and ja-JP", () => {
  for (const locale of ["en-US", "zh-CN", "ja-JP"]) {
    const json = JSON.parse(
      readFileSync(resolve(localesDir, `${locale}.json`), "utf8")
    ) as {
      diagnose: {
        job: {
          taskStatus: Record<string, string>
          task: Record<string, string>
        }
      }
    }
    const status = json.diagnose.job.taskStatus
    const task = json.diagnose.job.task
    assert.ok(
      status.canceling?.trim(),
      `${locale}: missing taskStatus.canceling`
    )
    assert.ok(status.canceled?.trim(), `${locale}: missing taskStatus.canceled`)
    assert.notEqual(
      status.canceling,
      status.canceled,
      `${locale}: canceling and canceled labels must be distinct`
    )
    assert.ok(
      task.cancelRequested?.trim(),
      `${locale}: missing task.cancelRequested`
    )
    assert.ok(
      task.cancelRequestedAt?.trim(),
      `${locale}: missing task.cancelRequestedAt`
    )
  }
})
