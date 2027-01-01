import { useEffect, useRef, useState } from "react"
import { useTranslation } from "react-i18next"

import { resolveAgentDisplayName } from "@/agents/lib/agent-display"
import { Button } from "@/components/ui/button"
import { ArrowRight, ArrowLeft, ScanSearch } from "lucide-react"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Input } from "@/components/ui/input"
import {
  fetchNativeTraceDetail,
  fetchNativeTraceList,
} from "@/components/traces-otel/api"
import { parseTimestampNs } from "@/components/traces-otel/format"
import type { OTelSpan } from "@/components/traces-otel/types"
import { useAgent } from "@/contexts/AgentContext"
import { throwOnApiError } from "@/lib/api"
import { telemetryImportApi } from "./api"
import { ImportIssues, ImportRequestError } from "./feedback"
import { isValidImportRate } from "./readiness"
import {
  DAY_MS,
  HOUR_MS,
  dateTimeInputStep,
  localDateTime,
  presetWindowRange,
  retainDateTimeInputStep,
  type DateTimeInputStep,
} from "./windowRange"

import type { TestedSource } from "./LangfuseConnectStep"
import type { ImportJobDetail, ImportReadiness, EligibleAgent } from "./types"

const LIVE_LOOKBACK_DAYS = 7
// Keep the first request small and bound the number of follow-up detail reads.
const LIVE_PAGE_SIZE = 3
const MAX_LIVE_PAGES = 5

function isLiveSpan(span: OTelSpan) {
  const attributes = span as OTelSpan & Record<string, unknown>
  const marker = "aivision.import.source"
  const flatMarker = `resource.attributes.${marker}`
  const resources = [
    span.resource,
    span.resource?.attributes,
    attributes.resource_attributes,
  ].filter(
    (value): value is Record<string, unknown> =>
      !!value && typeof value === "object"
  )
  return (
    !(flatMarker in attributes) &&
    !resources.some((resource) => marker in resource) &&
    (resources.length > 0 ||
      "resource.attributes.aivision.space.id" in attributes)
  )
}

async function earliestLiveTrace(
  spaceId: string,
  agent: EligibleAgent,
  signal: AbortSignal
) {
  const now = Date.now()
  const from = new Date(now - LIVE_LOOKBACK_DAYS * DAY_MS).toISOString()
  const to = new Date(now).toISOString()
  const seenTraceIds = new Set<string>()
  let expectedTotal: number | undefined
  for (let page = 1; page <= MAX_LIVE_PAGES; page++) {
    const {
      data: { data: rows, meta },
    } = await fetchNativeTraceList(
      spaceId,
      {
        agent_product: agent.agent_product,
        agent_uuid: agent.uuid,
        fields: ["trace_id", "start_time_unix_nano", "session_id"],
        from,
        to,
        page,
        limit: LIVE_PAGE_SIZE,
        orderBy: "start_time_unix_nano.asc",
      },
      signal
    )
    // Late spans can shift page boundaries even within a fixed time range.
    expectedTotal ??= meta.totalItems
    if (
      meta.complete === false ||
      (meta.incompleteItems ?? 0) > 0 ||
      meta.totalItems !== expectedTotal
    )
      return "incomplete"
    for (const { trace_id } of rows) {
      if (seenTraceIds.has(trace_id)) return "incomplete"
      seenTraceIds.add(trace_id)
    }
    for (const row of rows) {
      if (row.session_id?.startsWith("imp1-")) continue
      const detail = throwOnApiError(
        await fetchNativeTraceDetail(spaceId, row.trace_id, {
          agentProduct: agent.agent_product,
          agentUuid: agent.uuid,
          from,
          to,
          signal,
        })
      ).data
      // An unresolved earlier candidate makes a later cutover unsafe to suggest.
      if (!detail.meta?.complete || !detail.spans.length) return "incomplete"
      if (!detail.spans.every(isLiveSpan)) continue
      const ns =
        row.start_time_unix_nano && parseTimestampNs(row.start_time_unix_nano)
      return typeof ns === "bigint" ? Number(ns / 1_000_000n) : "incomplete"
    }
    if (page >= meta.totalPages)
      return seenTraceIds.size === expectedTotal ? "none" : "incomplete"
    if (!rows.length) return "incomplete"
  }
  return "incomplete"
}

export function ImportTargetStep({
  spaceId,
  readiness,
  source,
  rate,
  replaceJobUuid,
  onDraftCreated,
  onDraftChecked,
  onCreated,
  onBack,
}: {
  spaceId: string
  readiness: ImportReadiness
  source: TestedSource | null
  rate: string
  replaceJobUuid?: string
  onDraftCreated?: (draft: ImportJobDetail, replacedJobUuid?: string) => void
  onDraftChecked?: (jobUuid: string) => void
  onBack: () => void
  onCreated: (job: ImportJobDetail, checkError: unknown) => void
}) {
  const { t, i18n } = useTranslation()
  const { agentTypes } = useAgent()
  const [preset, setPreset] = useState<number>()
  const [agentId, setAgentId] = useState("")
  const [from, setFrom] = useState("")
  const [fromStep, setFromStep] = useState<DateTimeInputStep>()
  const [to, setTo] = useState("")
  const [toStep, setToStep] = useState<DateTimeInputStep>()
  const [validation, setValidation] = useState<string[]>([])
  const [lookupState, setLookupState] = useState<
    "loading" | "none" | "incomplete" | "error" | "found"
  >()
  const [createError, setCreateError] = useState<unknown>()
  const [creating, setCreating] = useState(false)
  const lookup = useRef<AbortController | null>(null)
  const createRequest = useRef<AbortController | null>(null)
  useEffect(
    () => () => {
      lookup.current?.abort()
      createRequest.current?.abort()
    },
    []
  )

  const agents = readiness.eligible_agents ?? []
  const agent = agents.find((item) => item.uuid === agentId)

  const findCutover = async () => {
    if (!agent) return
    lookup.current?.abort()
    const controller = new AbortController()
    lookup.current = controller
    setLookupState("loading")
    try {
      const timestamp = await earliestLiveTrace(
        spaceId,
        agent,
        controller.signal
      )
      if (controller.signal.aborted) return
      if (typeof timestamp !== "number") {
        setLookupState(timestamp)
      } else {
        const cutover = localDateTime(timestamp)
        setPreset(undefined)
        setTo(cutover)
        setToStep(dateTimeInputStep(cutover))
        setLookupState("found")
        setValidation([])
      }
    } catch {
      if (!controller.signal.aborted) setLookupState("error")
    }
  }

  const createAndCheck = async () => {
    if (!source || !agent || createRequest.current) return
    const start = Date.parse(from)
    const end = Date.parse(to)
    const rateLimit = Number(rate)
    const errors = []
    if (!Number.isFinite(start) || !Number.isFinite(end) || start >= end)
      errors.push("invalid_window")
    if (end > Date.now() - HOUR_MS) errors.push("window_end_too_recent")
    if (end - start > readiness.job_limits.max_window_days * DAY_MS)
      errors.push("window_limit_exceeded")
    if (!isValidImportRate(rate)) errors.push("invalid_rate_limit")
    setValidation(errors)
    if (errors.length) return
    const controller = new AbortController()
    createRequest.current = controller
    setCreating(true)
    setCreateError(undefined)
    const replacedJobUuid = replaceJobUuid
    try {
      const draft = await telemetryImportApi.createJob(spaceId, {
        ...source.payload,
        source_project_id: source.project,
        target_agent_uuid: agent.uuid,
        window_from: new Date(start).toISOString(),
        window_to: new Date(end).toISOString(),
        rate_limit_rps: rateLimit,
        ...(replacedJobUuid ? { replace_job_uuid: replacedJobUuid } : {}),
      })
      onDraftCreated?.(draft, replacedJobUuid)
      if (controller.signal.aborted) return
      let job = draft
      let checkError: unknown
      try {
        job = await telemetryImportApi.checkJob(spaceId, draft.uuid)
        if (controller.signal.aborted) {
          onDraftChecked?.(draft.uuid)
          return
        }
      } catch (error) {
        if (controller.signal.aborted) return
        checkError = error
      }
      if (!controller.signal.aborted) onCreated(job, checkError)
    } catch (error) {
      if (!controller.signal.aborted) setCreateError(error)
    } finally {
      if (!controller.signal.aborted) {
        createRequest.current = null
        setCreating(false)
      }
    }
  }

  const zone = Intl.DateTimeFormat(i18n.language).resolvedOptions().timeZone
  const applyDays = (days: number, now: number) => {
    lookup.current?.abort()
    setLookupState(undefined)
    const range = presetWindowRange(
      days,
      now,
      readiness.job_limits.max_window_days
    )
    setPreset(days)
    setFrom(range.from)
    setFromStep(dateTimeInputStep(range.from))
    setTo(range.to)
    setToStep(dateTimeInputStep(range.to))
    setValidation([])
  }
  return (
    <div className="space-y-3 text-sm sm:space-y-5">
      <div className="grid min-w-0 grid-cols-[3fr_auto_5fr] items-end gap-2 sm:grid-cols-[1fr_auto_1fr] sm:gap-3">
        <div className="grid min-w-0 gap-2">
          <span className="font-medium">
            {t("telemetryImport.connect.project")}
          </span>
          <div className="flex h-9 min-w-0 items-center gap-2">
            <img className="size-5" alt="" src="/assets/agents/langfuse.svg" />
            <span title={source?.name || source?.project} className="truncate">
              {source?.name || source?.project}
            </span>
          </div>
        </div>
        <ArrowRight
          className="mb-2.5 size-4 text-muted-foreground"
          aria-hidden="true"
        />
        <div className="grid min-w-0 gap-2">
          <label htmlFor="import-agent" className="font-medium">
            {t("telemetryImport.target.agent")}
          </label>
          {agents.length === 0 ? (
            <p>{t("telemetryImport.target.noAgents")}</p>
          ) : (
            <Select
              disabled={creating}
              value={agentId}
              onValueChange={(id) => {
                lookup.current?.abort()
                setLookupState(undefined)
                setAgentId(id)
                if (lookupState === "found") {
                  setTo("")
                  setToStep(undefined)
                }
                setValidation([])
              }}
            >
              <SelectTrigger
                className="w-full min-w-0 px-2 *:data-[slot=select-value]:min-w-0 sm:px-3"
                id="import-agent"
              >
                <SelectValue
                  placeholder={t("telemetryImport.target.selectAgent")}
                />
              </SelectTrigger>
              <SelectContent
                position="popper"
                align="end"
                collisionPadding={8}
                className="w-(--radix-select-trigger-width) max-w-(--radix-select-content-available-width) min-w-[min(16rem,var(--radix-select-content-available-width))]"
              >
                {agents.map((a) => (
                  <SelectItem
                    key={a.uuid}
                    value={a.uuid}
                    className="[&>span:last-child]:min-w-0"
                  >
                    <span className="truncate">
                      {a.custom_name?.trim() ||
                        a.name?.trim() ||
                        resolveAgentDisplayName(a.agent_product, agentTypes)}
                    </span>
                    {a.status === 2 && (
                      <span className="shrink-0 text-xs">
                        {" · " + t("telemetryImport.target.pending")}
                      </span>
                    )}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </div>
      </div>
      <div className="space-y-2 border-t pt-3 sm:space-y-3 sm:pt-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="font-medium">
            {t("telemetryImport.flow.range")}{" "}
            <span className="ml-1 text-xs font-normal text-muted-foreground">
              {zone}
            </span>
          </span>
          <div className="flex flex-wrap items-center gap-1.5">
            {[1, 7, 30]
              .filter((days) => days <= readiness.job_limits.max_window_days)
              .map((days) => (
                <Button
                  type="button"
                  key={days}
                  size="xs"
                  aria-pressed={days === preset}
                  variant={days === preset ? "secondary" : "outline"}
                  className="aria-pressed:border-foreground/50"
                  disabled={creating}
                  onClick={() => applyDays(days, Date.now())}
                >
                  {t("telemetryImport.flow.days", { count: days })}
                </Button>
              ))}
          </div>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="grid min-w-0 gap-1.5">
            <label
              className="text-xs text-muted-foreground"
              htmlFor="import-from"
            >
              {t("telemetryImport.target.from")}
            </label>
            <Input
              id="import-from"
              type="datetime-local"
              step={fromStep}
              value={from}
              disabled={creating}
              onChange={(e) => {
                const value = e.target.value
                setPreset(undefined)
                setFrom(value)
                setFromStep((current) =>
                  retainDateTimeInputStep(current, value)
                )
                setValidation([])
              }}
            />
          </div>
          <div className="grid min-w-0 gap-1.5">
            <label
              className="text-xs text-muted-foreground"
              htmlFor="import-to"
            >
              {t("telemetryImport.target.to")}
            </label>
            <Input
              id="import-to"
              type="datetime-local"
              step={toStep}
              value={to}
              disabled={creating}
              onChange={(e) => {
                const value = e.target.value
                lookup.current?.abort()
                setLookupState(undefined)
                setPreset(undefined)
                setTo(value)
                setToStep((current) => retainDateTimeInputStep(current, value))
                setValidation([])
              }}
            />
          </div>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-xs text-muted-foreground">
            {t("telemetryImport.flow.limits", {
              count: readiness.job_limits.max_window_days,
            })}
          </p>
          {agent && (
            <Button
              size="xs"
              variant="ghost"
              disabled={creating || lookupState === "loading"}
              title={t("telemetryImport.target.lookupScope", {
                count: LIVE_LOOKBACK_DAYS,
              })}
              onClick={() => void findCutover()}
            >
              <ScanSearch className="size-3.5" />
              {t(
                lookupState === "loading"
                  ? "telemetryImport.target.searching"
                  : "telemetryImport.flow.cut"
              )}
            </Button>
          )}
        </div>
        {lookupState && lookupState !== "loading" && (
          <p className="text-xs" role="status">
            {t("telemetryImport.target.lookup." + lookupState)}
          </p>
        )}
      </div>
      <ImportIssues kind="blocking" keys={validation} />
      {!!createError && <ImportRequestError error={createError} />}
      <p className="text-xs text-muted-foreground">
        {t("telemetryImport.flow.split")}
      </p>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-3 sm:pt-4">
        <Button disabled={creating} variant="outline" onClick={onBack}>
          <ArrowLeft />
          {t("telemetryImport.flow.back")}
        </Button>
        <Button
          disabled={!source || !agent || !from || !to || creating}
          onClick={() => void createAndCheck()}
        >
          {t(
            creating
              ? "telemetryImport.target.checking"
              : "telemetryImport.target.createCheck"
          )}
        </Button>
      </div>
    </div>
  )
}
