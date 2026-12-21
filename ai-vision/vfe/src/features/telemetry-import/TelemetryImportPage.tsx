import { useState } from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import {
  ArchiveRestore,
  ChevronDown,
  ChevronUp,
  History,
  Shield,
} from "lucide-react"
import { useTranslation } from "react-i18next"
import { Link, useSearchParams } from "react-router-dom"

import { SpaceGuard } from "@/components/error/SpaceAgentGuard"
import { Alert, AlertDescription } from "@/components/ui/alert"
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from "@/components/ui/breadcrumb"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
} from "@/components/ui/card"
import { useSpace } from "@/contexts/SpaceContext"
import { useAgent } from "@/contexts/AgentContext"
import { TelemetryImportResults } from "./TelemetryImportResults"
import {
  importJobQueryKey,
  importJobsQueryKey,
  telemetryImportApi,
} from "./api"
import { DeploymentReadiness } from "./DeploymentReadiness"
import { readinessBlockers } from "./readiness"
import { ImportRequestError } from "./feedback"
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
  importSourceTypes,
  type ImportJobDetail,
  type ImportSourceType,
} from "./types"

export function TelemetryImportPage() {
  const { t } = useTranslation()
  const { currentSpace } = useSpace()
  const spaceId = currentSpace?.id
  const settingsSearch = spaceId ? `?${new URLSearchParams({ spaceId })}` : ""

  return (
    <SpaceGuard>
      <div className="mx-auto w-full max-w-5xl space-y-5 px-4 py-5 sm:px-6">
        <Breadcrumb>
          <BreadcrumbList>
            <BreadcrumbItem>
              <Link
                className="hover:text-foreground"
                to={`/settings${settingsSearch}`}
              >
                {t("spaceSettings.page.title")}
              </Link>
            </BreadcrumbItem>
            <BreadcrumbSeparator />
            <BreadcrumbItem>
              <BreadcrumbPage>{t("telemetryImport.title")}</BreadcrumbPage>
            </BreadcrumbItem>
          </BreadcrumbList>
        </Breadcrumb>
        <header className="space-y-2">
          <h1 className="flex items-center gap-2 text-xl font-semibold sm:text-2xl">
            <ArchiveRestore
              className="size-5 shrink-0 text-muted-foreground"
              aria-hidden="true"
            />
            {t("telemetryImport.title")}
          </h1>
          <p className="text-sm text-muted-foreground">
            {t("telemetryImport.settingsDescription")}
          </p>
        </header>
        {spaceId && canManageTelemetryImport(currentSpace) ? (
          <ImportWorkspace key={spaceId} spaceId={spaceId} />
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

function ImportWorkspace({ spaceId }: { spaceId: string }) {
  const { t } = useTranslation()
  const { agents, disabledAgents } = useAgent()
  const [search, setSearch] = useSearchParams()
  const requestedJob = search.get("job")
  const [source, setSource] = useState<ImportSourceType>(
    () =>
      importSourceTypes.find((type) => type === search.get("source")) ??
      importSourceTypes[0]
  )
  const [optedIn, setOptedIn] = useState(false)
  const [showExisting, setShowExisting] = useState(false)
  const [tested, setTested] = useState<TestedSource | null>(null)
  const [rate, setRate] = useState("5")
  const [created, setCreated] = useState<{ uuid: string; error: unknown }>()
  const [page, setPage] = useState(1)
  const pageSize = 10
  const queryClient = useQueryClient()
  const readinessKey = ["telemetry-import-readiness", spaceId] as const
  const readiness = useQuery({
    queryKey: readinessKey,
    queryFn: ({ signal }) => telemetryImportApi.getReadiness(spaceId, signal),
    enabled: optedIn,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  const showJobs = showExisting || !!requestedJob
  const jobs = useQuery({
    queryKey: [...importJobsQueryKey(spaceId), page],
    queryFn: ({ signal }) =>
      telemetryImportApi.listJobs(spaceId, { page, pageSize }, signal),
    enabled: showJobs,
    retry: false,
    refetchOnWindowFocus: false,
  })

  const selected = requestedJob ?? created?.uuid
  const info = readiness.data
  const ready = info && readinessBlockers(info, source).length === 0
  const agentName = (uuid: string) => {
    const agent = agents.find((item) => item.uuid === uuid)
    return (
      info?.eligible_agents?.find((item) => item.uuid === uuid)?.name ||
      agent?.name ||
      agent?.display_name ||
      uuid
    )
  }

  const chooseMigration = (enable: boolean) => {
    setOptedIn(enable)
    if (!enable) {
      void queryClient.cancelQueries({ queryKey: readinessKey })
      setTested(null)
    }
  }

  const selectJob = (jobUuid: string | null) => {
    setSearch(
      (current) => {
        const next = new URLSearchParams(current)
        if (jobUuid) next.set("job", jobUuid)
        else next.delete("job")
        return next
      },
      { replace: true }
    )
  }

  const onCreated = (job: ImportJobDetail, checkError: unknown) => {
    queryClient.setQueryData(importJobQueryKey(spaceId, job.uuid), job)
    void queryClient.invalidateQueries({
      queryKey: importJobsQueryKey(spaceId),
    })
    setCreated({ uuid: job.uuid, error: checkError })
    setTested(null)
    if (requestedJob) selectJob(null)
  }

  return (
    <>
      <Card>
        <CardHeader>
          <h2 className="font-heading text-base font-medium">
            {t("telemetryImport.before.title")}
          </h2>
          <CardDescription>
            {t("telemetryImport.before.cutover")}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="text-sm text-muted-foreground">
            {t("telemetryImport.sessionSplit")}
          </p>
          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">
              {t("telemetryImport.before.source")}
            </legend>
            <div className="flex flex-wrap gap-2">
              {importSourceTypes.map((type) => (
                <label
                  key={type}
                  className="flex items-center gap-2 rounded-md border px-3 py-2 text-sm font-medium has-checked:border-primary"
                >
                  <input
                    type="radio"
                    name="telemetry-import-source"
                    checked={source === type}
                    onChange={() => {
                      setSource(type)
                      setTested(null)
                    }}
                  />
                  {t(`telemetryImport.sources.${type}`)}
                </label>
              ))}
            </div>
          </fieldset>
          <fieldset className="grid gap-2 sm:grid-cols-2">
            <legend className="mb-2 text-sm font-medium">
              {t("telemetryImport.before.choice")}
            </legend>
            {([false, true] as const).map((enable) => (
              <label
                key={String(enable)}
                className="flex items-start gap-2 rounded-md border p-3 has-checked:border-primary"
              >
                <input
                  type="radio"
                  className="mt-1"
                  name="telemetry-import-opt-in"
                  checked={optedIn === enable}
                  onChange={() => chooseMigration(enable)}
                />
                <span className="flex flex-col gap-1 text-sm">
                  <span className="font-medium">
                    {t(
                      enable
                        ? "telemetryImport.before.enable"
                        : "telemetryImport.before.skip"
                    )}
                  </span>
                  <span className="text-muted-foreground">
                    {t(
                      enable
                        ? "telemetryImport.before.enableHelp"
                        : "telemetryImport.before.skipHelp"
                    )}
                  </span>
                </span>
              </label>
            ))}
          </fieldset>
        </CardContent>
      </Card>

      <section
        className="space-y-3"
        aria-label={t("telemetryImport.jobs.title")}
      >
        <Button
          type="button"
          variant="outline"
          aria-expanded={showJobs}
          aria-controls="telemetry-import-existing"
          onClick={() => {
            setShowExisting(!showJobs)
            if (showJobs && requestedJob) selectJob(null)
          }}
        >
          <History className="size-4" aria-hidden="true" />
          {t("telemetryImport.jobs.title")}
          {showJobs ? (
            <ChevronUp className="size-4" aria-hidden="true" />
          ) : (
            <ChevronDown className="size-4" aria-hidden="true" />
          )}
        </Button>
        <div id="telemetry-import-existing" hidden={!showJobs}>
          {showJobs && (
            <Card>
              <CardContent className="space-y-3">
                {jobs.isPending && (
                  <p role="status" className="text-sm">
                    {t("telemetryImport.jobs.loading")}
                  </p>
                )}
                {jobs.isError && (
                  <>
                    <ImportRequestError error={jobs.error} />
                    <Button
                      type="button"
                      variant="outline"
                      onClick={() => void jobs.refetch()}
                    >
                      {t("common.retry")}
                    </Button>
                  </>
                )}
                {jobs.data?.total === 0 && (
                  <p className="text-sm text-muted-foreground">
                    {t("telemetryImport.jobs.empty")}
                  </p>
                )}
                {!!jobs.data?.items.length && (
                  <ul className="divide-y">
                    {jobs.data.items.map((job) => (
                      <li
                        key={job.uuid}
                        className="flex flex-wrap items-center justify-between gap-3 py-3 first:pt-0 last:pb-0"
                      >
                        <div className="min-w-0 space-y-1 text-sm wrap-anywhere">
                          <div className="flex flex-wrap items-center gap-2 font-medium">
                            <span>
                              {job.source_project_name || job.source_project_id}{" "}
                              → {agentName(job.target_agent_uuid)}
                            </span>
                            <ImportJobBadge state={job.state} />
                          </div>
                          <p className="text-xs text-muted-foreground">
                            <ImportTime timestamp={job.window_from} /> –{" "}
                            <ImportTime timestamp={job.window_to} />
                          </p>
                          <p className="text-xs text-muted-foreground">
                            <JobCounters job={job} /> ·{" "}
                            {t("telemetryImport.jobs.created")}{" "}
                            <ImportTime timestamp={job.gmt_create} />
                            {job.finished_at && (
                              <>
                                {" "}
                                · {t("telemetryImport.jobs.finished")}{" "}
                                <ImportTime timestamp={job.finished_at} />
                              </>
                            )}
                          </p>
                        </div>
                        <Button
                          type="button"
                          size="sm"
                          variant={
                            selected === job.uuid ? "secondary" : "outline"
                          }
                          aria-pressed={selected === job.uuid}
                          aria-label={t("telemetryImport.jobs.inspectProject", {
                            project:
                              job.source_project_name || job.source_project_id,
                          })}
                          onClick={() => selectJob(job.uuid)}
                        >
                          {t("telemetryImport.jobs.inspect")}
                        </Button>
                      </li>
                    ))}
                  </ul>
                )}
                {jobs.data && jobs.data.total > pageSize && (
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={page <= 1}
                      onClick={() => setPage(page - 1)}
                    >
                      {t("telemetryImport.jobs.previous")}
                    </Button>
                    <span>
                      {t("telemetryImport.jobs.page", {
                        page,
                        pages: Math.ceil(jobs.data.total / pageSize),
                      })}
                    </span>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={page * pageSize >= jobs.data.total}
                      onClick={() => setPage(page + 1)}
                    >
                      {t("telemetryImport.jobs.next")}
                    </Button>
                  </div>
                )}
              </CardContent>
            </Card>
          )}
        </div>
      </section>

      {optedIn && (
        <div className="space-y-4">
          {readiness.isFetching && (
            <p role="status" className="text-sm">
              {t("telemetryImport.readiness.loading")}
            </p>
          )}
          {readiness.isError && (
            <div className="space-y-2">
              <ImportRequestError error={readiness.error} />
              <Button
                type="button"
                variant="outline"
                onClick={() => {
                  setTested(null)
                  void readiness.refetch()
                }}
              >
                {t("common.retry")}
              </Button>
            </div>
          )}
          {info && (
            <>
              <DeploymentReadiness readiness={info} source={source} />
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={readiness.isFetching}
                onClick={() => {
                  setTested(null)
                  void readiness.refetch()
                }}
              >
                {t("telemetryImport.readiness.refresh")}
              </Button>
            </>
          )}
          {ready && !created && !readiness.isFetching && (
            <>
              {source === "langfuse" && (
                <LangfuseConnectStep
                  spaceId={spaceId}
                  sources={(info.reusable_datasources ?? []).filter(
                    (item) => item.source_type === source
                  )}
                  rate={rate}
                  onRateChange={setRate}
                  onTested={setTested}
                />
              )}
              <ImportTargetStep
                spaceId={spaceId}
                readiness={info}
                source={tested}
                rate={rate}
                onCreated={onCreated}
              />
            </>
          )}
          {ready && created && (
            <Button
              type="button"
              variant="outline"
              onClick={() => {
                setCreated(undefined)
                setRate("5")
              }}
            >
              {t("telemetryImport.before.another")}
            </Button>
          )}
        </div>
      )}
      {selected && (
        <TelemetryImportJobDetail
          key={selected}
          spaceId={spaceId}
          jobUuid={selected}
          readiness={info}
          agentName={agentName}
          initialError={created?.uuid === selected ? created.error : undefined}
          renderResults={(job) => (
            <TelemetryImportResults
              job={job}
              readiness={info}
              fallbackProduct={
                info?.eligible_agents?.find(
                  (agent) => agent.uuid === job.target_agent_uuid
                )?.agent_product ??
                agents.find((agent) => agent.uuid === job.target_agent_uuid)
                  ?.agent_product ??
                disabledAgents?.find(
                  (agent) => agent.uuid === job.target_agent_uuid
                )?.agent_product
              }
            />
          )}
        />
      )}
    </>
  )
}
