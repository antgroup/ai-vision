import {
  Fragment,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
  type Ref,
} from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import {
  ArrowLeft,
  ArrowRight,
  Check,
  ChevronDown,
  ChevronRight,
  CircleCheck,
  CircleHelp,
  LoaderCircle,
  Plus,
  RefreshCw,
  Shield,
} from "lucide-react"
import { useTranslation } from "react-i18next"
import { Link, useSearchParams } from "react-router-dom"
import { resolveAgentDisplayName } from "@/agents/lib/agent-display"
import { SpaceGuard } from "@/components/error/SpaceAgentGuard"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import {
  Table,
  TableHeader,
  TableHead,
  TableRow,
  TableBody,
  TableCell,
} from "@/components/ui/table"
import { cn } from "@/lib/utils"
import { useSpace } from "@/contexts/SpaceContext"
import { useAgent } from "@/contexts/AgentContext"
import { TelemetryImportResults } from "./TelemetryImportResults"
import {
  importJobQueryKey,
  importJobsQueryKey,
  telemetryImportApi,
} from "./api"
import { DeploymentReadiness, HistoryOriginInfo } from "./DeploymentReadiness"
import { isValidImportRate, readinessBlockers } from "./readiness"
import { ImportIssues, ImportRequestError } from "./feedback"
import { ImportTargetStep } from "./ImportTargetStep"
import { LangfuseConnectStep, type TestedSource } from "./LangfuseConnectStep"
import { canManageTelemetryImport } from "./navigation"
import {
  ImportJobBadge,
  ImportTime,
  JobCounters,
  TelemetryImportJobDetail,
} from "./TelemetryImportJobDetail"
import {
  importJobProgress,
  importRefreshInterval,
  liveImportStates,
  reconcileImportJob,
} from "./jobProgress"
import type {
  ImportJobDetail,
  ImportJobSummary,
  ImportReadiness,
  ResolveImportTarget,
} from "./types"

export function TelemetryImportPage() {
  const { t } = useTranslation()
  const { currentSpace } = useSpace()
  return (
    <SpaceGuard>
      <div className="mx-auto flex w-full max-w-5xl min-w-0 flex-col gap-5 p-4 sm:p-6">
        {currentSpace?.id && canManageTelemetryImport(currentSpace) ? (
          <ImportWorkspace
            key={currentSpace.id}
            spaceId={currentSpace.id}
            spaceName={currentSpace.name}
          />
        ) : (
          <Alert>
            <Shield aria-hidden="true" />
            <AlertDescription>
              {t("telemetryImport.restricted")}
            </AlertDescription>
          </Alert>
        )}
      </div>
    </SpaceGuard>
  )
}

function ImportSteps({ step }: { step: number }) {
  const { t } = useTranslation()
  return (
    <ol
      aria-label={t("telemetryImport.title")}
      className="mx-auto flex w-full max-w-2xl items-center gap-2 px-1 sm:gap-4 sm:px-4"
    >
      {["connect", "scope", "review"].map((name, i) => (
        <Fragment key={name}>
          {i > 0 && (
            <li
              aria-hidden="true"
              className={cn(
                "h-px min-w-2 flex-1",
                i <= step ? "bg-foreground/50" : "bg-border"
              )}
            />
          )}
          <li
            aria-current={step === i ? "step" : undefined}
            className={cn(
              "flex flex-col items-center gap-1 text-center text-xs sm:flex-row sm:gap-2 sm:text-sm",
              i > step ? "text-muted-foreground" : "font-medium"
            )}
          >
            <span
              className={cn(
                "flex size-6 shrink-0 items-center justify-center rounded-full border text-xs tabular-nums",
                i === step
                  ? "border-primary bg-primary text-primary-foreground"
                  : i < step
                    ? "border-foreground/30 bg-muted"
                    : "border-border"
              )}
            >
              {i < step ? (
                <Check className="size-3.5" aria-hidden="true" />
              ) : (
                i + 1
              )}
            </span>
            {t("telemetryImport.flow." + name)}
          </li>
        </Fragment>
      ))}
    </ol>
  )
}

function ImportWorkspace({
  spaceId,
  spaceName,
}: {
  spaceId: string
  spaceName: string
}) {
  const { t } = useTranslation()
  const { agents, disabledAgents, agentTypes } = useAgent()
  const [search, setSearch] = useSearchParams()
  const job = search.get("job")
  const tab = search.get("view") === "history" ? "history" : "new"
  const [created, setCreated] = useState<{
    id: string
    error: unknown
    info: ImportReadiness
  }>()
  const [page, setPage] = useState(1)
  const queryClient = useQueryClient()
  const selected = useQuery<ImportJobDetail>({
    queryKey: importJobQueryKey(spaceId, job || ""),
    queryFn: ({ signal }) =>
      telemetryImportApi.getJob(spaceId, job || "", signal),
    enabled: false,
  })
  const confirming =
    !!job &&
    (selected.data?.state === "draft" || selected.data?.state === "ready") &&
    job === created?.id
  const setupMounted = (!job && tab === "new") || confirming
  if (created && !setupMounted) setCreated(undefined)
  const heading = useRef<HTMLHeadingElement>(null)
  const setup = useRef<ImportSetupHandle>(null)
  const info =
    created?.id === job
      ? created.info
      : queryClient.getQueryData<ImportReadiness>([
          "telemetry-import-readiness",
          spaceId,
        ])
  const navigate = (
    next: string,
    id?: string,
    options?: { replace?: boolean }
  ) => {
    const params = new URLSearchParams(search)
    if (id) params.set("job", id)
    else params.delete("job")
    if (next === "history") params.set("view", "history")
    else params.delete("view")
    if (params.toString() === search.toString()) return
    setSearch(params, { replace: options?.replace ?? false })
  }
  useEffect(() => {
    if (heading.current) {
      heading.current.focus({ preventScroll: true })
      heading.current.scrollIntoView({ block: "nearest" })
    }
  }, [job, confirming])
  const inventory = [...agents, ...(disabledAgents ?? [])]
  const resolveTarget: ResolveImportTarget = (uuid, fallbackProduct) => {
    const active = agents.find((a) => a.uuid === uuid)
    const disabled = disabledAgents?.find((a) => a.uuid === uuid)
    const matched = active ?? disabled
    const eligible = matched
      ? undefined
      : info?.eligible_agents?.find((a) => a.uuid === uuid)
    const displayName =
      matched && "display_name" in matched ? matched.display_name?.trim() : ""
    const jobProduct = fallbackProduct?.trim()
    const inventoryProduct = matched?.agent_product?.trim()
    return {
      name:
        matched?.custom_name?.trim() ||
        matched?.name?.trim() ||
        displayName ||
        eligible?.custom_name?.trim() ||
        eligible?.name?.trim() ||
        (jobProduct ? resolveAgentDisplayName(jobProduct, agentTypes) : "") ||
        (inventoryProduct
          ? resolveAgentDisplayName(inventoryProduct, agentTypes)
          : "") ||
        uuid,
      disabled: !active && !!disabled,
    }
  }
  const onDraftCreated = (draft: ImportJobDetail, replacedJobUuid?: string) => {
    if (replacedJobUuid && replacedJobUuid !== draft.uuid) {
      void queryClient.invalidateQueries({
        queryKey: importJobQueryKey(spaceId, replacedJobUuid),
      })
    }
    void queryClient.invalidateQueries({
      queryKey: importJobsQueryKey(spaceId),
    })
  }
  const onDraftChecked = (jobUuid: string) => {
    const jobKey = importJobQueryKey(spaceId, jobUuid)
    const listKey = importJobsQueryKey(spaceId)
    void Promise.all([
      queryClient.cancelQueries({ queryKey: jobKey, exact: true }),
      queryClient.cancelQueries({ queryKey: listKey }),
    ]).then(() => {
      void queryClient.invalidateQueries({
        queryKey: jobKey,
        exact: true,
        refetchType: "active",
      })
      void queryClient.invalidateQueries({
        queryKey: listKey,
      })
    })
  }
  const onCreated = (
    draft: ImportJobDetail,
    error: unknown,
    readiness: ImportReadiness
  ) => {
    const listKey = importJobsQueryKey(spaceId)
    queryClient.setQueryData(importJobQueryKey(spaceId, draft.uuid), draft)
    void queryClient.invalidateQueries({ queryKey: listKey })
    setCreated({ id: draft.uuid, error, info: readiness })
    setPage(1)
    navigate("history", draft.uuid)
  }
  return (
    <>
      <header className="flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          {job ? (
            <Button
              type="button"
              variant="ghost"
              size={confirming ? "sm" : "icon-sm"}
              className="-ml-1.5"
              title={t("telemetryImport.flow.history")}
              aria-label={t("telemetryImport.flow.history")}
              onClick={() => {
                setCreated(undefined)
                navigate("history")
              }}
            >
              <ArrowLeft aria-hidden="true" />
              {confirming && t("telemetryImport.flow.history")}
            </Button>
          ) : (
            <Button variant="ghost" size="icon-sm" className="-ml-1.5" asChild>
              <Link
                to={"/settings?" + new URLSearchParams({ spaceId })}
                aria-label={t("spaceSettings.page.title")}
                title={t("spaceSettings.page.title")}
              >
                <ArrowLeft />
              </Link>
            </Button>
          )}
          <h1
            ref={heading}
            tabIndex={-1}
            className="text-xl font-medium outline-none"
          >
            {t(
              job && !confirming
                ? "telemetryImport.flow.detail"
                : "telemetryImport.title"
            )}
          </h1>
        </div>
        {job && !confirming ? (
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              setCreated(undefined)
              navigate("new")
            }}
          >
            <Plus aria-hidden="true" />
            {t("telemetryImport.flow.new")}
          </Button>
        ) : (
          <Popover>
            <PopoverTrigger asChild>
              <Button
                variant="ghost"
                size="sm"
                className="text-muted-foreground"
                aria-label={t("telemetryImport.flow.help")}
              >
                <CircleHelp />
                <span className="hidden sm:inline">
                  {t("telemetryImport.flow.help")}
                </span>
              </Button>
            </PopoverTrigger>
            <PopoverContent
              align="end"
              className="w-80 max-w-[90vw] space-y-3 text-sm"
            >
              <p>{t("telemetryImport.before.cutover")}</p>
              <p>{t("telemetryImport.flow.split")}</p>
              <p>
                <strong>{t("telemetryImport.before.skip")}</strong>{" "}
                {t("telemetryImport.before.skipHelp")}
              </p>
              <HistoryOriginInfo history={info?.history_origin} />
            </PopoverContent>
          </Popover>
        )}
      </header>
      {job && (
        <>
          {confirming && <ImportSteps step={2} />}
          <TelemetryImportJobDetail
            key={job}
            spaceId={spaceId}
            jobUuid={job}
            readiness={info}
            resolveTarget={resolveTarget}
            initialError={created?.id === job ? created.error : undefined}
            onEditScope={
              confirming
                ? () => {
                    setup.current?.reopenScope()
                    navigate("new")
                  }
                : undefined
            }
            renderResults={(data) => (
              <TelemetryImportResults
                job={data}
                readiness={info}
                fallbackProduct={
                  info?.eligible_agents?.find(
                    (a) => a.uuid === data.target_agent_uuid
                  )?.agent_product ??
                  inventory.find((a) => a.uuid === data.target_agent_uuid)
                    ?.agent_product
                }
              />
            )}
          />
        </>
      )}
      {(!job || confirming) && (
        <div hidden={confirming}>
          <Tabs
            value={confirming ? "new" : tab}
            onValueChange={(next) => {
              if (next !== "new") setCreated(undefined)
              navigate(next)
            }}
            activationMode="manual"
            className="min-w-0 gap-5"
          >
            <TabsList variant="line" aria-label={t("telemetryImport.title")}>
              <TabsTrigger value="new">
                {t("telemetryImport.flow.new")}
              </TabsTrigger>
              <TabsTrigger value="history">
                {t("telemetryImport.flow.history")}
              </TabsTrigger>
            </TabsList>
            <TabsContent value="new" className="min-w-0">
              <ImportSetup
                ref={setup}
                spaceId={spaceId}
                spaceName={spaceName}
                onDraftCreated={onDraftCreated}
                onDraftChecked={onDraftChecked}
                onCreated={onCreated}
              />
            </TabsContent>
            <TabsContent value="history" className="min-w-0">
              <JobList
                spaceId={spaceId}
                page={page}
                setPage={setPage}
                open={(id) => {
                  setCreated(undefined)
                  navigate("history", id)
                }}
                resolveTarget={resolveTarget}
              />
            </TabsContent>
          </Tabs>
        </div>
      )}
    </>
  )
}

interface ImportSetupHandle {
  reopenScope: () => void
}

function ImportSetup({
  ref,
  spaceId,
  spaceName,
  onDraftCreated,
  onDraftChecked,
  onCreated,
}: {
  ref?: Ref<ImportSetupHandle>
  spaceId: string
  spaceName: string
  onDraftCreated: (draft: ImportJobDetail, replacedJobUuid?: string) => void
  onDraftChecked: (jobUuid: string) => void
  onCreated: (
    job: ImportJobDetail,
    error: unknown,
    info: ImportReadiness
  ) => void
}) {
  const { t } = useTranslation()
  const [optedIn, setOptedIn] = useState(false)
  const [diagnostics, setDiagnostics] = useState(false)
  const [scope, setScope] = useState(false)
  const [tested, setTested] = useState<TestedSource | null>(null)
  const [rate, setRate] = useState("5")
  const [replaceJobUuid, setReplaceJobUuid] = useState<string>()
  const stepsRef = useRef<HTMLDivElement>(null)
  const readiness = useQuery({
    queryKey: ["telemetry-import-readiness", spaceId],
    queryFn: ({ signal }) => telemetryImportApi.getReadiness(spaceId, signal),
    enabled: optedIn,
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  const info = optedIn ? readiness.data : undefined
  const ready = !!info && readinessBlockers(info, "langfuse").length === 0
  const canOpenScope =
    ready &&
    !readiness.isFetching &&
    !readiness.isError &&
    !!tested &&
    isValidImportRate(rate)
  useImperativeHandle(
    ref,
    () => ({
      reopenScope: () => {
        setScope(canOpenScope)
      },
    }),
    [canOpenScope]
  )
  const changeStep = (next: boolean) => {
    setScope(next)
    requestAnimationFrame(() => {
      stepsRef.current?.focus({ preventScroll: true })
      stepsRef.current?.scrollIntoView({ block: "nearest" })
    })
  }
  return (
    <Card className="gap-0 py-0">
      <CardContent className="px-0">
        <div
          ref={stepsRef}
          tabIndex={-1}
          className="border-b px-4 py-3.5 outline-none sm:py-6"
        >
          <ImportSteps step={scope ? 1 : 0} />
        </div>
        <div className="mx-auto max-w-3xl min-w-0 px-4 py-4 sm:px-8 sm:py-8">
          {!optedIn ? (
            <div className="space-y-7">
              <div className="grid grid-cols-[1fr_auto_1fr] items-center gap-2 sm:gap-6">
                <div className="flex min-w-0 flex-col items-center gap-2 text-center sm:flex-row sm:justify-center sm:gap-3 sm:text-left">
                  <img
                    src="/assets/agents/langfuse.svg"
                    className="size-9 shrink-0 sm:size-11"
                    alt=""
                  />
                  <div>
                    <h2 className="text-base font-medium">Langfuse</h2>
                    <p className="text-xs text-muted-foreground sm:text-sm">
                      {t("telemetryImport.flow.version")}
                    </p>
                  </div>
                </div>
                <div
                  className="flex w-10 items-center text-muted-foreground sm:w-28"
                  aria-hidden="true"
                >
                  <div className="h-px flex-1 bg-border" />
                  <ArrowRight className="size-4" />
                </div>
                <div className="flex min-w-0 flex-col items-center gap-2 text-center sm:flex-row sm:justify-center sm:gap-3 sm:text-left">
                  <img
                    src="/assets/aivision.svg"
                    className="size-9 shrink-0 sm:size-11"
                    alt=""
                  />
                  <div className="min-w-0">
                    <h2 className="text-base font-medium">AI Vision</h2>
                    <p
                      className="truncate text-xs text-muted-foreground sm:text-sm"
                      title={spaceName}
                    >
                      {spaceName}
                    </p>
                  </div>
                </div>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-4 border-t pt-5">
                <p className="text-sm text-muted-foreground">
                  {t("telemetryImport.flow.cutover")}
                </p>
                <Button
                  type="button"
                  onClick={() => setOptedIn(true)}
                  className="ml-auto"
                >
                  {t("telemetryImport.flow.checkEnv")}
                  <ArrowRight data-icon="inline-end" />
                </Button>
              </div>
            </div>
          ) : readiness.isFetching ? (
            <div role="status" className="flex items-center gap-2">
              <LoaderCircle className="size-4 animate-spin motion-reduce:animate-none" />
              {t("telemetryImport.readiness.loading")}
            </div>
          ) : readiness.isError ? (
            <div className="space-y-3">
              <ImportRequestError error={readiness.error} />
              <Button
                variant="outline"
                onClick={() => void readiness.refetch()}
              >
                {t("common.retry")}
              </Button>
            </div>
          ) : (
            info && (
              <>
                <div hidden={scope} className="space-y-5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <img
                        alt=""
                        className="size-6"
                        src="/assets/agents/langfuse.svg"
                      />
                      <span className="font-medium">Langfuse</span>
                      <span className="text-xs text-muted-foreground">
                        {t("telemetryImport.flow.version")}
                      </span>
                    </div>
                    {ready && (
                      <button
                        type="button"
                        aria-expanded={diagnostics}
                        aria-controls="environment-details"
                        className="flex min-h-8 cursor-pointer items-center gap-1.5 rounded-sm text-sm text-muted-foreground hover:text-foreground focus-visible:ring-2"
                        onClick={() => setDiagnostics((v) => !v)}
                      >
                        <CircleCheck className="size-4 text-emerald-600 dark:text-emerald-400" />
                        {t("telemetryImport.flow.ready")}
                        <ChevronDown
                          className={cn(
                            "size-3.5",
                            diagnostics && "rotate-180"
                          )}
                        />
                      </button>
                    )}
                  </div>

                  {ready && !diagnostics && info.memory_headroom.pressure && (
                    <ImportIssues keys={["memory_pressure"]} kind="warning" />
                  )}
                  {(!ready || diagnostics) && (
                    <div id="environment-details">
                      <div className="mt-3 space-y-3">
                        <DeploymentReadiness
                          readiness={info}
                          source="langfuse"
                        />
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            setTested(null)
                            void readiness.refetch()
                          }}
                        >
                          <RefreshCw />
                          {t("telemetryImport.readiness.refresh")}
                        </Button>
                      </div>
                    </div>
                  )}
                  {ready && (
                    <LangfuseConnectStep
                      spaceId={spaceId}
                      sources={(info.reusable_datasources ?? []).filter(
                        (i) => i.source_type === "langfuse"
                      )}
                      rate={rate}
                      onRateChange={setRate}
                      onTested={setTested}
                      onNext={() => changeStep(true)}
                    />
                  )}
                </div>
                {ready && tested && (
                  <div hidden={!scope}>
                    <ImportTargetStep
                      key={tested.project}
                      spaceId={spaceId}
                      readiness={info}
                      source={tested}
                      rate={rate}
                      replaceJobUuid={replaceJobUuid}
                      onDraftCreated={onDraftCreated}
                      onDraftChecked={onDraftChecked}
                      onBack={() => changeStep(false)}
                      onCreated={(job, error) => {
                        setReplaceJobUuid(job.uuid)
                        onCreated(job, error, info)
                      }}
                    />
                  </div>
                )}
              </>
            )
          )}
        </div>
      </CardContent>
    </Card>
  )
}

function JobList({
  spaceId,
  page,
  setPage,
  open,
  resolveTarget,
}: {
  spaceId: string
  page: number
  setPage: (n: number) => void
  open: (id: string) => void
  resolveTarget: ResolveImportTarget
}) {
  const { t, i18n } = useTranslation()
  const queryClient = useQueryClient()
  const jobs = useQuery({
    queryKey: [...importJobsQueryKey(spaceId), page],
    queryFn: async ({ signal }) => {
      const list = await telemetryImportApi.listJobs(
        spaceId,
        { page, pageSize: 10 },
        signal
      )
      return {
        ...list,
        items: list.items.map((item) => {
          const detailKey = importJobQueryKey(spaceId, item.uuid)
          const detail = queryClient.getQueryState(detailKey)?.isInvalidated
            ? undefined
            : queryClient.getQueryData<ImportJobDetail>(detailKey)
          return reconcileImportJob(item, detail)
        }),
      }
    },
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
    refetchInterval: (q) =>
      q.state.data?.items.some((item) => liveImportStates.has(item.state))
        ? importRefreshInterval
        : false,
  })
  const date = (value: string) =>
    new Intl.DateTimeFormat(i18n.language, {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).format(new Date(value))
  const project = (j: ImportJobSummary) =>
    j.source_project_name || j.source_project_id
  const number = new Intl.NumberFormat(i18n.language)
  const count = (n?: number) => (n === undefined ? "—" : number.format(n))
  const unknownLabel = t("telemetryImport.results.unknown")
  if (jobs.isPending)
    return <p role="status">{t("telemetryImport.jobs.loading")}</p>
  if (jobs.isError && !jobs.data)
    return (
      <div className="space-y-2">
        <ImportRequestError error={jobs.error} />
        <Button variant="outline" onClick={() => void jobs.refetch()}>
          {t("common.retry")}
        </Button>
      </div>
    )
  return (
    <Card className="gap-0 py-0">
      {jobs.isError && <ImportRequestError error={jobs.error} />}
      {!jobs.data?.items.length ? (
        <p className="p-8 text-center text-muted-foreground">
          {t("telemetryImport.jobs.empty")}
        </p>
      ) : (
        <Table className="table-fixed">
          <TableHeader>
            <TableRow className="bg-muted/40">
              <TableHead className="w-[54%] pl-4 sm:w-[39%] sm:pl-6 lg:w-[30%]">
                {t("telemetryImport.flow.project")}
              </TableHead>
              <TableHead className="hidden w-[25%] lg:table-cell">
                {t("telemetryImport.jobs.window")}
              </TableHead>
              <TableHead className="hidden w-[14%] text-right sm:table-cell">
                {t("telemetryImport.flow.verified")}
              </TableHead>
              <TableHead className="hidden w-[11%] text-right sm:table-cell">
                {t("telemetryImport.flow.failed")}
              </TableHead>
              <TableHead className="pl-3 sm:pl-6">
                {t("telemetryImport.flow.state")}
              </TableHead>
              <TableHead className="w-12 pr-4">
                <Button
                  size="icon-xs"
                  variant="ghost"
                  aria-label={t("telemetryImport.flow.refresh")}
                  title={t("telemetryImport.flow.refresh")}
                  onClick={() => void jobs.refetch()}
                >
                  <RefreshCw />
                </Button>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {jobs.data.items.map((j) => {
              const progress = importJobProgress(j)
              const target = resolveTarget(
                j.target_agent_uuid,
                j.target_agent_product
              )
              return (
                <TableRow
                  key={j.uuid}
                  className="cursor-pointer"
                  onClick={() => open(j.uuid)}
                >
                  <TableCell className="py-4 pl-4 sm:pl-6">
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation()
                        open(j.uuid)
                      }}
                      aria-label={t("telemetryImport.jobs.inspectProject", {
                        project: project(j),
                      })}
                      className="flex w-full cursor-pointer items-center gap-3 text-left outline-none focus-visible:ring-2"
                    >
                      <img
                        src="/assets/agents/langfuse.svg"
                        className="hidden size-6 shrink-0 sm:block"
                        alt=""
                      />
                      <span className="grid min-w-0 grid-cols-1 gap-1">
                        <span
                          className="truncate font-medium"
                          title={project(j)}
                        >
                          {project(j)}
                        </span>
                        <span className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
                          <span className="truncate" title={target.name}>
                            {target.name}
                          </span>
                          {target.disabled && (
                            <Badge
                              variant="outline"
                              className="shrink-0 text-muted-foreground"
                            >
                              {t("telemetryImport.target.disabled")}
                            </Badge>
                          )}
                        </span>
                        <span className="text-xs whitespace-normal text-muted-foreground lg:hidden">
                          <span className="block">{date(j.window_from)}</span>
                          <span className="block">{date(j.window_to)}</span>
                        </span>
                      </span>
                    </button>
                    <p className="mt-1 text-xs text-muted-foreground sm:hidden">
                      <JobCounters job={j} />
                    </p>
                  </TableCell>
                  <TableCell className="hidden text-xs leading-5 tabular-nums lg:table-cell">
                    {date(j.window_from)}
                    <br />
                    {date(j.window_to)}
                  </TableCell>
                  <TableCell
                    className="hidden text-right tabular-nums sm:table-cell"
                    aria-label={
                      progress.verified === undefined ? unknownLabel : undefined
                    }
                  >
                    {count(progress.verified)}
                  </TableCell>
                  <TableCell
                    className="hidden text-right tabular-nums sm:table-cell"
                    aria-label={
                      progress.failed === undefined ? unknownLabel : undefined
                    }
                  >
                    {count(progress.failed)}
                  </TableCell>
                  <TableCell className="pl-3 whitespace-normal sm:pl-6">
                    <ImportJobBadge state={j.state} />
                    {j.finished_at && (
                      <div className="mt-1 text-xs text-muted-foreground">
                        {t("telemetryImport.jobs.finished")}{" "}
                        <ImportTime timestamp={j.finished_at} />
                      </div>
                    )}
                  </TableCell>
                  <TableCell>
                    <ChevronRight
                      className="size-4 text-muted-foreground"
                      aria-hidden="true"
                    />
                  </TableCell>
                </TableRow>
              )
            })}
          </TableBody>
        </Table>
      )}
      {jobs.data && jobs.data.total > 10 && (
        <div className="flex items-center justify-end gap-3 border-t p-3">
          <Button
            size="sm"
            variant="outline"
            disabled={page === 1}
            onClick={() => setPage(page - 1)}
          >
            {t("telemetryImport.jobs.previous")}
          </Button>
          <span className="text-xs">
            {t("telemetryImport.jobs.page", {
              page,
              pages: Math.ceil(jobs.data.total / 10),
            })}
          </span>
          <Button
            size="sm"
            variant="outline"
            disabled={page * 10 >= jobs.data.total}
            onClick={() => setPage(page + 1)}
          >
            {t("telemetryImport.jobs.next")}
          </Button>
        </div>
      )}
    </Card>
  )
}
