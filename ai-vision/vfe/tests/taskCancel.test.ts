import assert from "node:assert/strict"
import test from "node:test"
import { nativeUiHarness, uiElements, uiText } from "./nativeUiHarness.ts"
import type { TaskDTO, TaskStatus } from "../src/components/diagnose/types.ts"

type MutationOptions = {
  mutationFn: () => Promise<unknown>
  onSuccess: (value: TaskDTO) => void
}
type QueryOptions = {
  refetchInterval: (query: {
    state: { error: unknown; data?: TaskDTO }
  }) => number | false
}

function task(status: TaskStatus, overrides: Partial<TaskDTO> = {}): TaskDTO {
  return {
    uuid: "t-running-1",
    job_uuid: "j-1",
    status,
    worker: "worker-1",
    scheduled_at: "2026-12-31T10:00:00",
    started_at: "2026-12-31T10:00:01",
    finished_at: null,
    attempt: 1,
    msg: "",
    stats: null,
    gmt_create: "2026-12-31T10:00:00",
    gmt_modified: "2026-12-31T10:00:01",
    ...overrides,
  }
}

function renderDialog(current: TaskDTO, permissions: string[]) {
  const mutations: MutationOptions[] = []
  const queries: QueryOptions[] = []
  const toasts: string[] = []
  const invalidated: unknown[] = []
  const { TaskDetailDialog } = nativeUiHarness({
    "@tanstack/react-query": {
      useQueryClient: () => ({
        invalidateQueries: (filter: { queryKey: unknown[] }) =>
          invalidated.push(filter.queryKey),
      }),
      useQuery: (options: QueryOptions) => {
        queries.push(options)
        return {
          data: current,
          isLoading: false,
          isError: false,
          isFetching: false,
          error: null,
        }
      },
      useMutation: (options: MutationOptions) => {
        mutations.push(options)
        return { mutate: () => {}, isPending: false }
      },
    },
    sonner: {
      toast: {
        success: (message: string) => toasts.push(message),
        error: () => {},
      },
    },
    "@/contexts/UserContext": { useUser: () => ({ user: { user_uuid: "u" } }) },
    "@/contexts/SpaceContext": {
      useSpace: () => ({ currentSpace: { id: "space-1", permissions } }),
    },
    "@/contexts/AgentContext": { useAgent: () => ({ currentAgent: null }) },
    "@/components/dialogs/DialogContent": { DialogContent: "DialogContent" },
    "@/components/dialogs/AlertDialogContent": {
      AlertDialogContent: "AlertDialogContent",
    },
    "../ExecutionTraceLinks": { ExecutionTraceLinks: "ExecutionTraceLinks" },
    "../qualityResultsUrl": { qualityResultsUrl: () => "/quality" },
    "../diagnoseApi": {
      cancelTask: async () => current,
      deleteTask: async () => {},
      getTask: async () => current,
    },
    "../JudgeRequestSummaryView": {
      JudgeRequestSummaryView: "JudgeRequestSummaryView",
    },
    "../TaskUsageSummaryView": {
      TaskUsageSummaryView: "TaskUsageSummaryView",
    },
    "./TaskOutcomeContent": { TaskStatsContent: "TaskStatsContent" },
  }).load<typeof import("../src/components/diagnose/job/TaskDetailDialog.tsx")>(
    "components/diagnose/job/TaskDetailDialog.tsx"
  )
  const tree = TaskDetailDialog({
    spaceId: "space-1",
    job: null,
    taskUuid: current.uuid,
    onClose: () => {},
  })
  const buttons = uiElements(tree, "Button").map((button) => ({
    text: uiText(button),
    disabled: button.props.disabled,
  }))
  return { tree, buttons, mutations, queries, toasts, invalidated }
}

const MANAGE = ["diagnosis.read", "diagnosis.job.manage"]

test("a running task can be canceled by managers but not by viewers", () => {
  const manager = renderDialog(task("running"), MANAGE)
  assert.ok(manager.buttons.some((b) => b.text === "diagnose.job.task.cancel"))
  assert.ok(!manager.buttons.some((b) => b.text === "diagnose.job.task.delete"))

  const viewer = renderDialog(task("running"), ["diagnosis.read"])
  assert.ok(!viewer.buttons.some((b) => b.text === "diagnose.job.task.cancel"))
})

test("quick runs stay non-cancelable while running", () => {
  const quick = renderDialog(
    task("running", {
      quick_run: {
        request_id: "r",
        agent_uuid: "a",
        trace_ids: ["t"],
        can_feedback: false,
        can_retest: false,
        retest_denial_reason: null,
        comparison: null,
      } as unknown as TaskDTO["quick_run"],
    }),
    MANAGE
  )
  assert.ok(!quick.buttons.some((b) => b.text === "diagnose.job.task.cancel"))
})

test("an accepted running cancellation toasts the request, not the final state", () => {
  const view = renderDialog(task("running"), MANAGE)
  const [cancel] = view.mutations
  cancel.onSuccess(task("canceling", { cancel_requested_at: "x" }))
  cancel.onSuccess(task("canceled"))
  assert.deepEqual(view.toasts, [
    "diagnose.job.task.cancelRequested",
    "diagnose.job.task.cancelSuccess",
  ])
  assert.ok(
    view.invalidated.some(
      (key) => Array.isArray(key) && key[0] === "diagnose-tasks"
    )
  )
})

test("canceling shows a disabled stopping state, request times and no delete", () => {
  const view = renderDialog(
    task("canceling", { cancel_requested_at: "2026-12-31T10:00:05" }),
    MANAGE
  )
  const stopping = view.buttons.find(
    (b) => b.text === "diagnose.job.task.canceling"
  )
  assert.equal(stopping?.disabled, true)
  assert.ok(!view.buttons.some((b) => b.text === "diagnose.job.task.cancel"))
  assert.ok(!view.buttons.some((b) => b.text === "diagnose.job.task.delete"))
  const text = uiText(view.tree)
  assert.match(text, /diagnose\.job\.task\.cancelRequestedAt/)
  assert.match(text, /diagnose\.job\.task\.cancelAwaitingWorker/)
  assert.equal(uiElements(view.tree, "TaskUsageSummaryView").length, 1)
  assert.equal(uiElements(view.tree, "JudgeRequestSummaryView").length, 0)
})

test("a canceled run keeps an available request budget next to its usage", () => {
  const view = renderDialog(
    task("canceled", {
      judge_request_summary_state: "available",
      judge_request_summary: {} as TaskDTO["judge_request_summary"],
    }),
    MANAGE
  )
  assert.equal(uiElements(view.tree, "JudgeRequestSummaryView").length, 1)
  assert.equal(uiElements(view.tree, "TaskUsageSummaryView").length, 1)
})

test("task detail polls until canceling converges to canceled", () => {
  const { queries } = renderDialog(task("canceling"), MANAGE)
  const interval = queries[0].refetchInterval
  assert.equal(
    interval({ state: { error: null, data: task("canceling") } }),
    2000
  )
  assert.equal(
    interval({ state: { error: null, data: task("running") } }),
    2000
  )
  assert.equal(
    interval({ state: { error: null, data: task("canceled") } }),
    false
  )
  assert.equal(
    interval({ state: { error: new Error("x"), data: task("canceling") } }),
    false
  )
  const done = renderDialog(
    task("canceled", {
      cancel_requested_at: "2026-12-31T10:00:05",
      cancel_acknowledged_at: null,
      finished_at: "2026-12-31T10:01:05",
    }),
    MANAGE
  )
  assert.doesNotMatch(uiText(done.tree), /cancelAwaitingWorker/)
  assert.ok(done.buttons.some((b) => b.text === "diagnose.job.task.delete"))
})

test("execution history shows a distinct canceling badge", () => {
  const { TaskStatusText } = nativeUiHarness({
    "@/i18n": { getCurrentLocale: () => "en-US" },
    "@/lib/utils": {
      cn: (...values: unknown[]) => values.filter(Boolean).join(" "),
    },
    "../diagnoseApi": { listTasks: async () => ({}), toTaskRecord: () => ({}) },
    "./TaskDetailDialog": { TaskDetailDialog: "TaskDetailDialog" },
    "./TaskOutcomeContent": { TaskOutcomeContent: "TaskOutcomeContent" },
  }).load<
    typeof import("../src/components/diagnose/job/ExecutionHistoryDrawer.tsx")
  >("components/diagnose/job/ExecutionHistoryDrawer.tsx")

  const canceling = TaskStatusText({ status: "canceling" })
  assert.equal(uiText(canceling), "diagnose.job.taskStatus.canceling")
  assert.equal(uiElements(canceling, "Loader2").length, 1)
  const running = TaskStatusText({ status: "running" })
  assert.equal(uiElements(running, "Loader2").length, 0)
  assert.notEqual(
    (canceling as { props: { className: string } }).props.className,
    (running as { props: { className: string } }).props.className
  )
})
