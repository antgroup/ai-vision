import { useEffect, useRef, useState } from "react"
import { useTranslation } from "react-i18next"

import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
} from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import {
  fetchNativeTraceDetail,
  fetchNativeTraceList,
} from "@/components/traces-otel/api"
import { parseTimestampNs } from "@/components/traces-otel/format"
import type { OTelSpan } from "@/components/traces-otel/types"
import { throwOnApiError } from "@/lib/api"
import { telemetryImportApi } from "./api"
import { ImportIssues, ImportRequestError } from "./feedback"
import { importSelectClass } from "./LangfuseConnectStep"
import type { TestedSource } from "./LangfuseConnectStep"
import type { ImportJobDetail, ImportReadiness, EligibleAgent } from "./types"

const HOUR_MS = 60 * 60 * 1000
const DAY_MS = 24 * HOUR_MS
const LIVE_LOOKBACK_DAYS = 7
const LIVE_LOOKUP_LIMIT = 3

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
  const result = await fetchNativeTraceList(
    spaceId,
    {
      agent_product: agent.agent_product,
      agent_uuid: agent.uuid,
      fields: ["trace_id", "start_time_unix_nano", "session_id"],
      from,
      to,
      page: 1,
      limit: LIVE_LOOKUP_LIMIT,
      orderBy: "start_time_unix_nano.asc",
    },
    signal
  )
  if (result.data.meta.complete === false) return null
  for (const row of result.data.data) {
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
    if (
      !detail.meta?.complete ||
      !detail.spans.length ||
      !detail.spans.every(isLiveSpan)
    ) {
      continue
    }
    const ns =
      row.start_time_unix_nano && parseTimestampNs(row.start_time_unix_nano)
    if (typeof ns === "bigint") return Number(ns / 1_000_000n)
  }
  return null
}

function localDateTime(milliseconds: number) {
  return new Date(
    milliseconds - new Date(milliseconds).getTimezoneOffset() * 60_000
  )
    .toISOString()
    .slice(0, 23)
}

export function ImportTargetStep({
  spaceId,
  readiness,
  source,
  rate,
  onCreated,
}: {
  spaceId: string
  readiness: ImportReadiness
  source: TestedSource | null
  rate: string
  onCreated: (job: ImportJobDetail, checkError: unknown) => void
}) {
  const { t, i18n } = useTranslation()
  const [agentId, setAgentId] = useState("")
  const [from, setFrom] = useState("")
  const [to, setTo] = useState("")
  const [validation, setValidation] = useState<string[]>([])
  const [lookupState, setLookupState] = useState<
    "loading" | "none" | "error" | "found"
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
      if (timestamp === null) {
        setLookupState("none")
      } else {
        setTo(localDateTime(timestamp))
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
    if (!Number.isFinite(rateLimit) || rateLimit < 0.1)
      errors.push("invalid_rate_limit")
    setValidation(errors)
    if (errors.length) return
    const controller = new AbortController()
    createRequest.current = controller
    setCreating(true)
    setCreateError(undefined)
    try {
      const draft = await telemetryImportApi.createJob(spaceId, {
        ...source.payload,
        source_project_id: source.project,
        target_agent_uuid: agent.uuid,
        window_from: new Date(start).toISOString(),
        window_to: new Date(end).toISOString(),
        rate_limit_rps: rateLimit,
      })
      if (controller.signal.aborted) return
      let job = draft
      let checkError: unknown
      try {
        job = await telemetryImportApi.checkJob(spaceId, draft.uuid)
      } catch (error) {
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
  return (
    <Card>
      <CardHeader>
        <h2 className="font-heading text-base font-medium">
          {t("telemetryImport.target.title")}
        </h2>
        <CardDescription>
          {t("telemetryImport.target.description")}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {agents.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {t("telemetryImport.target.noAgents")}
          </p>
        ) : (
          <label className="grid max-w-lg gap-2 text-sm font-medium">
            {t("telemetryImport.target.agent")}
            <select
              className={importSelectClass}
              value={agentId}
              disabled={creating}
              onChange={(event) => {
                lookup.current?.abort()
                setLookupState(undefined)
                setAgentId(event.target.value)
                if (lookupState === "found") setTo("")
                setValidation([])
              }}
            >
              <option value="">
                {t("telemetryImport.target.selectAgent")}
              </option>
              {agents.map((agent) => (
                <option key={agent.uuid} value={agent.uuid}>
                  {agent.name || agent.agent_product}
                  {agent.status === 2
                    ? ` · ${t("telemetryImport.target.pending")}`
                    : ""}
                </option>
              ))}
            </select>
          </label>
        )}
        {agent && (
          <div className="space-y-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={creating || lookupState === "loading"}
              onClick={() => void findCutover()}
            >
              {t(
                lookupState === "loading"
                  ? "telemetryImport.target.searching"
                  : "telemetryImport.target.findCutover"
              )}
            </Button>
            <p className="text-sm text-muted-foreground">
              {t("telemetryImport.target.lookupScope", {
                count: LIVE_LOOKBACK_DAYS,
              })}
            </p>
            {lookupState && lookupState !== "loading" && (
              <p className="text-sm" role="status">
                {t(`telemetryImport.target.lookup.${lookupState}`)}
              </p>
            )}
          </div>
        )}
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="min-w-0 space-y-2">
            <label className="block text-sm font-medium" htmlFor="import-from">
              {t("telemetryImport.target.from")}
            </label>
            <Input
              id="import-from"
              type="datetime-local"
              step="0.001"
              value={from}
              disabled={creating}
              onChange={(event) => {
                setFrom(event.target.value)
                setValidation([])
              }}
            />
          </div>
          <div className="min-w-0 space-y-2">
            <label className="block text-sm font-medium" htmlFor="import-to">
              {t("telemetryImport.target.to")}
            </label>
            <Input
              id="import-to"
              type="datetime-local"
              step="0.001"
              value={to}
              disabled={creating}
              onChange={(event) => {
                lookup.current?.abort()
                setLookupState(undefined)
                setTo(event.target.value)
                setValidation([])
              }}
            />
          </div>
        </div>
        <p className="text-sm text-muted-foreground">
          {t("telemetryImport.target.timezone", { zone })}
        </p>
        <p className="text-sm text-muted-foreground">
          {t("telemetryImport.sessionSplit")}
        </p>
        <ImportIssues kind="blocking" keys={validation} />
        {!!createError && <ImportRequestError error={createError} />}
        {!source && (
          <p className="text-sm text-muted-foreground">
            {t("telemetryImport.target.testFirst")}
          </p>
        )}
        <Button
          type="button"
          disabled={!source || !agent || !from || !to || creating}
          onClick={() => void createAndCheck()}
        >
          {t(
            creating
              ? "telemetryImport.target.checking"
              : "telemetryImport.target.createCheck"
          )}
        </Button>
      </CardContent>
    </Card>
  )
}
