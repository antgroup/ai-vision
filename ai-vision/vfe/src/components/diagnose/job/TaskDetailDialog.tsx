/**
 * TaskDetailDialog — 单个 Task 的详情弹窗
 *
 * 通过 spaceId + taskUuid 拉取详情 (useQuery)
 * 含：所属 Job / 状态 / 触发时间 / 开始 / 结束 / 耗时 / Worker / Attempt
 * 运行中按状态轮询，展示 attempt 内的实时进度；评分只来自终态 stats
 * 底部：取消按钮（pending/dispatched 状态可点）+ 关闭
 */

import { Link } from "react-router-dom"
import { useEffect, useId, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  type Query,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"
import { Loader2, X, Trash2 } from "lucide-react"
import { toast } from "sonner"

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { AlertDialogContent } from "@/components/dialogs/AlertDialogContent"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { DialogContent } from "@/components/dialogs/DialogContent"

import { useAgent } from "@/contexts/AgentContext"
import { parseTraceErrorRetryAfter } from "@/agents/traces/traceRetryAfter"
import { ApiBusinessError } from "@/lib/api"
import { ExecutionTraceLinks } from "../ExecutionTraceLinks"
import { qualityResultsUrl } from "../qualityResultsUrl"
import type { JobDTO, TaskDTO } from "../types"
import { useUser } from "@/contexts/UserContext"
import { useSpace } from "@/contexts/SpaceContext"

import { cancelTask, deleteTask, getTask } from "../diagnoseApi"
import { JudgeRequestSummaryView } from "../JudgeRequestSummaryView"
import { TaskStatsContent } from "./TaskOutcomeContent"
import { TaskLiveProgressPanel } from "./TaskLiveProgressPanel"
import {
  acceptProgress,
  formatDurationMs,
  pollIntervalMs,
  runningElapsedMs,
  visibleProgress,
} from "./taskLiveProgress"

interface TaskDetailDialogProps {
  spaceId: string
  job: JobDTO | null
  taskUuid: string | null
  onClose: () => void
}

interface PolledTask extends TaskDTO {
  receivedAt: number
  progressReceivedAt: number
  errorsAtSuccess: number
}

function canResumePoll({ state }: Query<PolledTask | null>) {
  const retry = parseTraceErrorRetryAfter(state.error, state.errorUpdatedAt)
  return state.data !== null && (!retry || retry.retryAt <= Date.now())
}

export function TaskDetailDialog({
  spaceId,
  job,
  taskUuid,
  onClose,
}: TaskDetailDialogProps) {
  const { t, i18n } = useTranslation()
  const { user } = useUser()
  const { currentSpace } = useSpace()
  const { currentAgent } = useAgent()
  const canManage =
    currentSpace?.id === spaceId &&
    currentSpace.permissions.includes("diagnosis.job.manage")
  const queryClient = useQueryClient()
  const taskReadId = useId()
  const open = !!taskUuid
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false)

  const taskQuery = useQuery<PolledTask | null>({
    queryKey: ["diagnose-task", spaceId, taskUuid, user?.user_uuid, taskReadId],
    queryFn: async ({ signal, client, queryKey }) => {
      const next = await getTask(spaceId, taskUuid!, signal).catch((error) => {
        if (isAccessError(error)) return null
        throw error
      })
      if (!next) return null
      const state = client.getQueryState<PolledTask | null>(queryKey)
      const previous = state?.data
      const errorsAtSuccess = state?.errorUpdateCount ?? 0
      if (
        previous &&
        !next.source_data_deleted &&
        (previous.source_data_deleted || next.attempt < previous.attempt)
      )
        return { ...previous, errorsAtSuccess }

      const receivedAt = Date.now()
      const { accepted, progress } = acceptProgress(
        visibleProgress(
          previous?.live_progress ?? null,
          next.status,
          next.attempt
        ),
        visibleProgress(next.live_progress ?? null, next.status, next.attempt)
      )
      return {
        ...next,
        live_progress: next.source_data_deleted ? null : progress,
        receivedAt,
        progressReceivedAt:
          accepted || !previous ? receivedAt : previous.progressReceivedAt,
        errorsAtSuccess,
      }
    },
    enabled: !!taskUuid && !!user?.user_uuid,
    gcTime: 0,
    staleTime: 0,
    retry: false,
    refetchOnWindowFocus: canResumePoll,
    refetchOnReconnect: canResumePoll,
    refetchInterval: ({ state }) => {
      if (state.data === null) return false
      const interval = pollIntervalMs(
        state.data?.status,
        state.errorUpdateCount - (state.data?.errorsAtSuccess ?? 0)
      )
      const retry = parseTraceErrorRetryAfter(state.error, state.errorUpdatedAt)
      const delay = retry?.delayMs ?? 0
      return interval === false || delay > 2_147_483_647
        ? false
        : Math.max(interval, delay)
    },
  })

  const cancelMutation = useMutation({
    mutationFn: () => cancelTask(spaceId, taskUuid!),
    onSuccess: () => {
      toast.success(t("diagnose.job.task.cancelSuccess"))
      queryClient.invalidateQueries({
        queryKey: ["diagnose-task", spaceId, taskUuid, user?.user_uuid],
      })
      queryClient.invalidateQueries({ queryKey: ["settings"] })
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const deleteMutation = useMutation({
    mutationFn: () => deleteTask(spaceId, taskUuid!),
    onSuccess: () => {
      toast.success(t("diagnose.job.task.deleteSuccess"))
      queryClient.invalidateQueries({ queryKey: ["diagnose-tasks"] })
      setDeleteConfirmOpen(false)
      onClose()
    },
    onError: (e: Error) => toast.error(e.message),
  })

  const task = taskQuery.data
  const pollFailed = taskQuery.isError || taskQuery.isPaused
  const settled = !taskQuery.isFetching || taskQuery.isRefetching
  const liveProgress = task?.live_progress
  const now = useTicker(task?.status === "running")
  const elapsedMs =
    task?.status === "running"
      ? runningElapsedMs(
          task.started_at,
          task.server_time,
          task.receivedAt,
          now
        )
      : null
  const scope =
    currentSpace?.id === spaceId &&
    job &&
    currentAgent?.uuid === job.agent_uuid &&
    task?.uuid === taskUuid &&
    task?.job_uuid === job.uuid &&
    (!task.quick_run || task.quick_run.agent_uuid === job.agent_uuid)
      ? {
          spaceId,
          agentUuid: job.agent_uuid,
          agentProduct: currentAgent.agent_product,
        }
      : null
  const canCancel =
    canManage &&
    !task?.quick_run &&
    (task?.status === "pending" || task?.status === "dispatched")
  const canDelete =
    canManage &&
    task &&
    !task.quick_run &&
    task.status !== "running" &&
    task.status !== "pending" &&
    task.status !== "dispatched"
  const taskDuration =
    task?.started_at && task?.finished_at
      ? formatDuration(task.started_at, task.finished_at)
      : null

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && !deleteMutation.isPending) {
          setDeleteConfirmOpen(false)
          onClose()
        }
      }}
    >
      <DialogContent size="detail" className="flex flex-col">
        <DialogHeader>
          <DialogTitle className="text-xl font-medium">
            {t("diagnose.job.task.title")}
          </DialogTitle>
          {task ? (
            <p className="mt-1 font-mono text-xs text-muted-foreground">
              {t("diagnose.job.history.taskId")}: {task.uuid.slice(0, 12)}
            </p>
          ) : null}
        </DialogHeader>

        <div className="min-h-0 flex-1 overflow-y-auto pr-1">
          {taskQuery.isLoading ? (
            <div className="flex items-center gap-2 py-6 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" />
              {t("common.loading")}
            </div>
          ) : !task ? (
            <div className="rounded border border-dashed p-4 text-center text-xs text-muted-foreground">
              {t("diagnose.job.task.loadFailed")}
            </div>
          ) : (
            <dl className="grid grid-cols-1 gap-x-4 gap-y-2 text-xs sm:grid-cols-[max-content_minmax(0,1fr)] [&>dd]:[overflow-wrap:anywhere]">
              <dt className="text-muted-foreground">
                {t("diagnose.job.task.job")}
              </dt>
              <dd className="font-mono">{task.job_uuid}</dd>

              <dt className="text-muted-foreground">
                {t("diagnose.job.task.status")}
              </dt>
              <dd>
                <Badge variant="outline" className="text-xs">
                  {t(`diagnose.job.taskStatus.${task.status}`)}
                </Badge>
                {settled && task.source_data_deleted ? (
                  <span role="status" className="ml-2 text-muted-foreground">
                    {t("diagnose.overview.sourceDataDeleted")}
                  </span>
                ) : null}
              </dd>

              <dt className="text-muted-foreground">
                {t("diagnose.job.task.scheduledAt")}
              </dt>
              <dd className="font-mono">
                {formatAbsoluteTime(task.scheduled_at, i18n?.resolvedLanguage)}
              </dd>

              <dt className="text-muted-foreground">
                {t("diagnose.job.task.startedAt")}
              </dt>
              <dd className="font-mono">
                {task.started_at
                  ? formatAbsoluteTime(task.started_at, i18n?.resolvedLanguage)
                  : "—"}
              </dd>

              <dt className="text-muted-foreground">
                {t("diagnose.job.task.finishedAt")}
              </dt>
              <dd className="font-mono">
                {task.finished_at
                  ? formatAbsoluteTime(task.finished_at, i18n?.resolvedLanguage)
                  : "—"}
              </dd>

              {taskDuration || elapsedMs !== null ? (
                <>
                  <dt className="text-muted-foreground">
                    {t("diagnose.job.task.duration")}
                  </dt>
                  <dd className="font-mono">
                    {taskDuration ?? formatDurationMs(elapsedMs ?? 0)}
                  </dd>
                </>
              ) : null}

              <dt className="text-muted-foreground">
                {t("diagnose.job.task.worker")}
              </dt>
              <dd className="font-mono">{task.worker ?? "—"}</dd>

              <dt className="text-muted-foreground">
                {t("diagnose.job.task.attempt")}
              </dt>
              <dd>{task.attempt}</dd>

              {settled &&
              !task.source_data_deleted &&
              task.status === "failed" &&
              task.msg ? (
                <>
                  <dt className="text-muted-foreground">
                    {t("diagnose.job.task.msg")}
                  </dt>
                  <dd className="text-xs break-all">{task.msg}</dd>
                </>
              ) : null}

              {scope && settled && !task.source_data_deleted ? (
                <>
                  <dt className="text-muted-foreground">{t("nav.trace")}</dt>
                  <dd>
                    <ExecutionTraceLinks scope={scope} task={task} />
                  </dd>
                </>
              ) : null}

              {settled && !task.source_data_deleted && liveProgress ? (
                <dd className="col-span-full mt-2 min-w-0">
                  <TaskLiveProgressPanel
                    progress={liveProgress}
                    status={task.status}
                    receivedAt={task.progressReceivedAt}
                    now={now}
                    pollFailed={pollFailed}
                  />
                </dd>
              ) : null}

              {settled &&
              !task.source_data_deleted &&
              (task.status === "succeeded" || task.status === "failed") ? (
                <>
                  <dd className="col-span-full mt-2 min-w-0 text-xs">
                    <TaskStatsContent stats={task.stats} metadata={task} />
                    <JudgeRequestSummaryView
                      summary={task.judge_request_summary}
                      state={task.judge_request_summary_state}
                    />
                  </dd>
                </>
              ) : null}
            </dl>
          )}
        </div>

        <DialogFooter className="shrink-0">
          {scope && task ? (
            <Button asChild size="sm">
              <Link to={qualityResultsUrl(scope, task.job_uuid, task.uuid)}>
                {t("diagnose.quick.openQualityResults")}
              </Link>
            </Button>
          ) : null}
          {canCancel ? (
            <Button
              variant="destructive"
              size="sm"
              disabled={cancelMutation.isPending}
              onClick={() => cancelMutation.mutate()}
            >
              {cancelMutation.isPending ? (
                <Loader2 className="mr-1 size-3 animate-spin" />
              ) : (
                <X className="mr-1 size-3" />
              )}
              {t("diagnose.job.task.cancel")}
            </Button>
          ) : null}
          {canDelete ? (
            <Button
              variant="destructive"
              size="sm"
              disabled={deleteMutation.isPending}
              onClick={() => setDeleteConfirmOpen(true)}
            >
              <Trash2 className="mr-1 size-3" />
              {t("diagnose.job.task.delete")}
            </Button>
          ) : null}
          <Button
            variant="outline"
            disabled={deleteMutation.isPending}
            onClick={() => {
              setDeleteConfirmOpen(false)
              onClose()
            }}
          >
            {t("common.close")}
          </Button>
        </DialogFooter>
      </DialogContent>
      <AlertDialog
        open={deleteConfirmOpen}
        onOpenChange={(next) => {
          if (!deleteMutation.isPending) setDeleteConfirmOpen(next)
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t("diagnose.job.task.deleteTitle")}
            </AlertDialogTitle>
            <AlertDialogDescription className="flex flex-col gap-1">
              <span>{t("diagnose.job.task.deleteIrreversible")}</span>
              <span>
                {t("diagnose.job.task.deleteConfirm", {
                  uuid: task?.uuid ?? taskUuid,
                })}
              </span>
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleteMutation.isPending}>
              {t("common.cancel")}
            </AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              disabled={!canDelete || deleteMutation.isPending}
              onClick={(event) => {
                event.preventDefault()
                if (canDelete) deleteMutation.mutate()
              }}
            >
              {deleteMutation.isPending ? (
                <Loader2 className="mr-1 size-3 animate-spin" />
              ) : null}
              {t("diagnose.job.task.confirmDelete")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Dialog>
  )
}

function isAccessError(error: unknown): boolean {
  if (!(error instanceof Error)) return false
  const status = (error as { statusCode?: number }).statusCode
  if (status === 408 || status === 429) return false
  if (error instanceof ApiBusinessError) {
    // Django maps AgentLens transport failures to HTTP 400 with no upstream data.
    if (
      status === 400 &&
      Number(error.code) === 5001 &&
      (error.data === null || error.data === undefined)
    )
      return false
    return status === undefined || status < 500
  }
  return status !== undefined && status < 500
}

function useTicker(active: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [active])
  return now
}

function formatAbsoluteTime(iso: string, locale: string | undefined): string {
  return new Date(iso).toLocaleString(locale, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  })
}

function formatDuration(startIso: string, endIso: string): string {
  return formatDurationMs(
    new Date(endIso).getTime() - new Date(startIso).getTime()
  )
}
