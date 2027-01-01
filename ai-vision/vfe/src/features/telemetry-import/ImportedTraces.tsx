import {
  useEffect,
  useId,
  useRef,
  useState,
  type ClipboardEvent,
  type InputEvent,
} from "react"
import {
  useQuery,
  useQueryClient,
  type UseQueryResult,
} from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import {
  Copy,
  ExternalLink,
  TriangleAlert,
  ChevronDown,
  Search,
  ChevronLeft,
  ChevronRight,
  X,
} from "lucide-react"
import { toast } from "sonner"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { writeClipboardText } from "@/lib/clipboard"
import { ImportRequestError } from "./feedback"
import { ImportTime } from "./TelemetryImportJobDetail"
import { importRefreshInterval, liveImportStates } from "./jobProgress"
import {
  isJournalExpired,
  parseTelemetryImportError,
  verifiedTracesQuery,
} from "./api"
import { deriveMappedSessionId } from "./sessionMapping"
import { buildImportedTraceHref, importedTraceTimeRange } from "./traceLinks"
import { useImportAgents } from "./useImportAgents"
import type { ImportJobDetail, VerifiedTrace, VerifiedTraces } from "./types"

export function ImportJournalExpired({ error }: { error: unknown }) {
  const { t } = useTranslation()
  const { expiredAt } = parseTelemetryImportError(error)
  return (
    <p role="status" className="text-sm text-muted-foreground">
      {t("telemetryImport.results.journalExpired")}{" "}
      {expiredAt && (
        <>
          {t("telemetryImport.results.expiredAt")}{" "}
          <ImportTime timestamp={expiredAt} />
        </>
      )}
    </p>
  )
}

export function CopyableImportId({
  value,
  truncate = false,
}: {
  value: string
  truncate?: boolean
}) {
  const { t } = useTranslation()
  const copy = async () => {
    try {
      await writeClipboardText(value)
      toast.success(t("common.copied"))
    } catch {
      toast.error(t("common.copyFailed"))
    }
  }
  return (
    <span className="flex min-w-0 items-center gap-1">
      <code
        title={value}
        className={
          truncate
            ? "min-w-0 truncate"
            : "min-w-0 wrap-anywhere whitespace-pre-wrap"
        }
      >
        {value}
      </code>
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        aria-label={t("common.copy")}
        title={t("common.copy")}
        onClick={() => void copy()}
      >
        <Copy aria-hidden="true" />
      </Button>
    </span>
  )
}

function VerifiedTraceRow({
  item,
  job,
  activeTargetProduct,
  agentMessage,
}: {
  item: VerifiedTrace
  job: ImportJobDetail
  activeTargetProduct?: string
  agentMessage: string
}) {
  const { t, i18n } = useTranslation()
  const fromTo = importedTraceTimeRange(item)
  // Historical jobs retain their product even after the target is disabled.
  const href = activeTargetProduct
    ? buildImportedTraceHref(item, job, activeTargetProduct)
    : null
  const unknown = t("telemetryImport.results.unknown")
  const [expanded, setExpanded] = useState(false)
  const detailsId = useId()
  return (
    <li className="min-w-0 py-2.5 sm:px-2">
      <div className="grid min-w-0 items-center gap-x-3 gap-y-1 sm:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)_auto]">
        <div className="flex min-w-0 items-center gap-1.5 text-xs">
          <Button
            variant="ghost"
            size="icon-xs"
            type="button"
            aria-label={t("telemetryImport.traces.details")}
            aria-expanded={expanded}
            aria-controls={detailsId}
            onClick={() => setExpanded(!expanded)}
          >
            <ChevronDown
              className={expanded ? "" : "-rotate-90"}
              aria-hidden="true"
            />
          </Button>
          <CopyableImportId value={item.mapped_trace_id} truncate />
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-xs max-sm:pl-8">
          <span
            className="text-muted-foreground"
            title={t("telemetryImport.traces.expectedSpans")}
          >
            {t("telemetryImport.traces.expectedSpans")}{" "}
            {Intl.NumberFormat(i18n.language).format(item.expected_span_count)}
          </span>
          {item.incomplete_source_warning && (
            <span className="flex min-w-0 items-start gap-1 text-foreground">
              <TriangleAlert
                className="mt-px size-3.5 shrink-0 text-[var(--color-warning)]"
                aria-hidden="true"
              />
              {t("telemetryImport.traces.incompleteSource", {
                reason: t(
                  `telemetryImport.results.completeness.${item.source_completeness}`,
                  { defaultValue: unknown }
                ),
              })}
            </span>
          )}
        </div>
        {href ? (
          <Button
            asChild
            variant="link"
            size="sm"
            className="justify-self-start px-0 text-xs max-sm:ml-8"
          >
            <Link to={href} target="_blank" rel="noopener noreferrer">
              {t("telemetryImport.traces.openNative")}
              <ExternalLink aria-hidden="true" className="size-3.5" />
            </Link>
          </Button>
        ) : (
          <p className="text-xs text-muted-foreground">
            {fromTo
              ? agentMessage
              : t("telemetryImport.traces.boundsUnavailable")}
          </p>
        )}
      </div>
      <dl
        id={detailsId}
        hidden={!expanded}
        className="mt-2 space-y-2 bg-muted/40 p-3 text-xs wrap-anywhere"
      >
        <div className="flex flex-wrap items-baseline gap-x-3">
          <dt className="text-muted-foreground">
            {t("telemetryImport.traces.traceId")}
          </dt>
          <dd className="min-w-0 font-mono">{item.mapped_trace_id}</dd>
        </div>
        {item.mapped_session_id && (
          <div className="flex flex-wrap items-center gap-x-3">
            <dt className="text-muted-foreground">
              {t("telemetryImport.traces.mappedSession")}
            </dt>
            <dd className="min-w-0">
              <CopyableImportId value={item.mapped_session_id} />
            </dd>
          </div>
        )}
        <div className="flex flex-wrap items-baseline gap-x-3">
          <dt className="text-muted-foreground">
            {t("telemetryImport.traces.observedRange")}
          </dt>
          <dd>
            {fromTo ? (
              <>
                <ImportTime timestamp={fromTo.from} milliseconds /> –{" "}
                <ImportTime timestamp={fromTo.to} milliseconds />
              </>
            ) : (
              unknown
            )}
          </dd>
        </div>
        <div className="flex flex-wrap items-baseline gap-x-3">
          <dt className="text-muted-foreground">
            {t("telemetryImport.traces.verifiedAt")}
          </dt>
          <dd>
            {item.verified_at ? (
              <ImportTime timestamp={item.verified_at} />
            ) : (
              unknown
            )}
          </dd>
        </div>
        <div className="flex flex-wrap items-baseline gap-x-3">
          <dt className="text-muted-foreground">
            {t("telemetryImport.traces.expectedSpans")}
          </dt>
          <dd>
            {Intl.NumberFormat(i18n.language).format(item.expected_span_count)}
          </dd>
        </div>
        <div className="flex flex-wrap items-baseline gap-x-3">
          <dt className="text-muted-foreground">
            {t("telemetryImport.traces.sourceData")}
          </dt>
          <dd>
            {t(
              `telemetryImport.results.completeness.${item.source_completeness}`,
              { defaultValue: unknown }
            )}
          </dd>
        </div>
      </dl>
    </li>
  )
}

// The textarea represents CR and CRLF as LF, but the lookup uses the raw ID.
function sessionDisplay(raw: string) {
  return raw.replace(/\r\n?/g, "\n")
}

function sourceOffset(raw: string, selectionOffset: number) {
  let offset = 0
  for (let index = 0; index < selectionOffset; index++) {
    offset += raw.startsWith("\r\n", offset) ? 2 : 1
  }
  return offset
}

// Use input events even when an edit restores the pre-paste value or replaces
// CRLF with LF without changing the displayed text.
function editSessionId(raw: string, event: InputEvent<HTMLTextAreaElement>) {
  const { value, selectionStart: caret } = event.currentTarget
  if (!raw.includes("\r")) return value

  // Preserve both untouched ranges. Anchor the suffix at the caret so editing
  // adjacent, visually identical line breaks preserves the correct one.
  const previous = sessionDisplay(raw)
  let end = previous.length
  let nextEnd = value.length
  while (
    nextEnd > caret &&
    end > 0 &&
    previous[end - 1] === value[nextEnd - 1]
  ) {
    end--
    nextEnd--
  }
  // A newly inserted LF is never part of the untouched prefix, even when
  // Shift+Enter replaces a selection starting with a pasted line break.
  const { inputType } = event.nativeEvent
  const prefixEnd =
    inputType === "insertLineBreak" || inputType === "insertParagraph"
      ? caret - 1
      : caret
  let start = 0
  while (start < end && start < prefixEnd && previous[start] === value[start]) {
    start++
  }
  return (
    raw.slice(0, sourceOffset(raw, start)) +
    value.slice(start, nextEnd) +
    raw.slice(sourceOffset(raw, end))
  )
}

export function ImportedTraces({
  job,
  journal,
  expiredJournal,
  onJournalExpired,
}: {
  job: ImportJobDetail
  journal: UseQueryResult<VerifiedTraces, Error>
  expiredJournal: unknown
  onJournalExpired: (error: unknown) => void
}) {
  const { t, i18n } = useTranslation()
  const panelId = useId()
  const queryClient = useQueryClient()
  const live = liveImportStates.has(job.state)
  const [rawSessionId, setRawSessionId] = useState("")
  const [mappedSessionId, setMappedSessionId] = useState<string>()
  const [cursors, setCursors] = useState<string[]>([])
  const [mapping, setMapping] = useState(false)
  const [mappingError, setMappingError] = useState(false)
  const searchAttempt = useRef(0)
  const cursor = cursors.at(-1)
  const firstUnfilteredPage =
    cursor === undefined && mappedSessionId === undefined
  const pageQuery = verifiedTracesQuery(
    job,
    { cursor, mapped_session_id: mappedSessionId },
    onJournalExpired
  )
  const page = useQuery({
    ...pageQuery,
    staleTime: 0,
    refetchInterval: (query) =>
      live && !isJournalExpired(query.state.error)
        ? importRefreshInterval
        : false,
    enabled:
      !firstUnfilteredPage &&
      !expiredJournal &&
      !isJournalExpired(journal.error),
  })
  useEffect(
    () => () => {
      searchAttempt.current++
    },
    []
  )
  const current = firstUnfilteredPage ? journal : page
  const error =
    expiredJournal ??
    (isJournalExpired(journal.error) ? journal.error : current.error)
  const expired = isJournalExpired(error)
  const boundsUnavailable =
    parseTelemetryImportError(error).key ===
    "telemetry_import_bounds_unavailable"
  const initialBoundsUnavailable =
    parseTelemetryImportError(journal.error).key ===
    "telemetry_import_bounds_unavailable"
  const status = journal.data?.status
  const hasVerified =
    status === "verified_available" ||
    (job.delivery_breakdown.verified ?? job.counters.verified ?? 0) > 0
  const available = hasVerified && !expired && !initialBoundsUnavailable
  const inventory = useImportAgents(
    job.space_uuid,
    job.uuid,
    available &&
      !boundsUnavailable &&
      !!job.target_agent_uuid &&
      !!current.data?.items.length
  )
  const checking = inventory.fetchStatus !== "idle"
  // An omitted type ID is compatible with older responses. Null means unbound.
  const activeTargetProduct =
    inventory.isSuccess && !checking
      ? inventory.data.agents.find(
          (a) => a.uuid === job.target_agent_uuid && a.agent_type_id !== null
        )?.agent_product
      : undefined
  const agentMessage = checking
    ? t("appState.loadingAgents")
    : inventory.isError
      ? t("appState.agentsFailed")
      : t("telemetryImport.traces.scopeUnavailable")
  const number = new Intl.NumberFormat(i18n.language)

  const handleSearch = async () => {
    if (!rawSessionId || mapping) return
    const attempt = ++searchAttempt.current
    setMapping(true)
    setMappingError(false)
    try {
      const mapped = await deriveMappedSessionId(
        job.source_namespace,
        rawSessionId
      )
      if (attempt !== searchAttempt.current) return
      if (mapped === mappedSessionId && !cursor) {
        await queryClient.cancelQueries({
          queryKey: pageQuery.queryKey,
          exact: true,
        })
        if (attempt !== searchAttempt.current) return
        void page.refetch()
      }
      setMappedSessionId(mapped)
      setCursors([])
    } catch {
      if (attempt === searchAttempt.current) setMappingError(true)
    } finally {
      if (attempt === searchAttempt.current) setMapping(false)
    }
  }

  const clear = () => {
    searchAttempt.current++
    setRawSessionId("")
    setMappedSessionId(undefined)
    setCursors([])
    setMapping(false)
    setMappingError(false)
  }

  const preservePaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    const text = event.clipboardData.getData("text/plain")
    if (!text.includes("\r") && !rawSessionId.includes("\r")) return
    event.preventDefault()
    const input = event.currentTarget
    const start = sourceOffset(rawSessionId, input.selectionStart)
    const end = sourceOffset(rawSessionId, input.selectionEnd)
    input.setRangeText(
      sessionDisplay(text),
      input.selectionStart,
      input.selectionEnd,
      "end"
    )
    setRawSessionId(
      rawSessionId.slice(0, start) + text + rawSessionId.slice(end)
    )
  }

  return (
    <section
      className="min-w-0 space-y-2"
      aria-label={t("telemetryImport.traces.view")}
    >
      {expired ? (
        <ImportJournalExpired error={error} />
      ) : initialBoundsUnavailable ? (
        <p role="status" className="text-sm text-muted-foreground">
          {t("telemetryImport.traces.boundsUnavailable")}
        </p>
      ) : !available && journal.isPending ? (
        <p role="status" className="text-sm text-muted-foreground">
          {t("telemetryImport.traces.loading")}
        </p>
      ) : (
        !hasVerified &&
        status && (
          <p role="status" className="text-sm text-muted-foreground">
            {t(`telemetryImport.traces.status.${status}`, {
              unchanged: number.format(
                journal.data?.already_present_count ?? 0
              ),
              exceptions: number.format(journal.data?.non_success_count ?? 0),
            })}
          </p>
        )
      )}
      {!expired && error && !available && (
        <div className="space-y-2">
          {!boundsUnavailable && <ImportRequestError error={error} />}
          <Button
            variant="outline"
            size="sm"
            disabled={current.isFetching}
            onClick={() => void current.refetch()}
          >
            {t("common.retry")}
          </Button>
        </div>
      )}
      {available && (
        <div id={panelId} className="min-w-0 space-y-3">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <form
              onSubmit={(event) => {
                event.preventDefault()
                void handleSearch()
              }}
              className="flex min-w-0 grow basis-72 items-start gap-2 sm:max-w-md"
            >
              <div className="group relative min-w-0 flex-1">
                <label htmlFor={`${panelId}-session`} className="sr-only">
                  {t("telemetryImport.traces.originalSession")}
                </label>
                <Search
                  className="pointer-events-none absolute top-2 left-3 size-4 text-muted-foreground"
                  aria-hidden="true"
                />
                <Textarea
                  id={`${panelId}-session`}
                  rows={1}
                  value={sessionDisplay(rawSessionId)}
                  autoComplete="off"
                  spellCheck={false}
                  placeholder={t("telemetryImport.traces.originalSession")}
                  className="max-h-24 min-h-8 min-w-0 rounded-xl py-1.5 pr-8 pl-9 text-sm leading-[18px] wrap-anywhere"
                  aria-describedby={`${panelId}-session-help`}
                  onPaste={preservePaste}
                  onKeyDown={(event) => {
                    if (
                      event.key === "Enter" &&
                      !event.shiftKey &&
                      !event.nativeEvent.isComposing
                    ) {
                      event.preventDefault()
                      void handleSearch()
                    }
                  }}
                  onInput={(event) =>
                    setRawSessionId(editSessionId(rawSessionId, event))
                  }
                />
                {(rawSessionId || mappedSessionId) && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-xs"
                    className="absolute top-1 right-1"
                    aria-label={t("telemetryImport.traces.clear")}
                    title={t("telemetryImport.traces.clear")}
                    onClick={clear}
                  >
                    <X aria-hidden="true" />
                  </Button>
                )}
                <p
                  id={`${panelId}-session-help`}
                  className="mt-1 hidden text-xs text-muted-foreground group-focus-within:block"
                >
                  {t("telemetryImport.traces.originalSessionHelp")}
                </p>
              </div>
              <Button
                type="submit"
                size="sm"
                variant="outline"
                disabled={!rawSessionId || mapping}
              >
                {t("telemetryImport.traces.filter")}
              </Button>
            </form>
            {(cursors.length > 0 || current.data?.has_more) && (
              <div className="ml-auto flex shrink-0 items-center gap-1 self-start">
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={t("telemetryImport.traces.previous")}
                  disabled={cursors.length === 0}
                  onClick={() =>
                    setCursors((previous) => previous.slice(0, -1))
                  }
                >
                  <ChevronLeft aria-hidden="true" />
                </Button>
                <span className="text-xs text-muted-foreground">
                  {t("telemetryImport.traces.page", {
                    value: number.format(cursors.length + 1),
                  })}
                </span>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={t("telemetryImport.traces.next")}
                  disabled={
                    !current.data?.has_more || !current.data.next_cursor
                  }
                  onClick={() => {
                    const nextCursor = current.data?.next_cursor
                    if (nextCursor)
                      setCursors((previous) => [...previous, nextCursor])
                  }}
                >
                  <ChevronRight aria-hidden="true" />
                </Button>
              </div>
            )}
          </div>
          {mappingError && (
            <p role="alert" className="text-sm text-destructive">
              {t("telemetryImport.traces.mappingFailed")}
            </p>
          )}
          {mappedSessionId && (
            <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
              {t("telemetryImport.traces.mappedSession")}
              <Badge
                variant="outline"
                className="h-auto max-w-full rounded-lg font-mono wrap-anywhere whitespace-normal"
              >
                {mappedSessionId}
              </Badge>
            </div>
          )}
          {error && (
            <div className="space-y-2">
              {boundsUnavailable ? (
                <p role="status" className="text-sm text-muted-foreground">
                  {t("telemetryImport.traces.boundsUnavailable")}
                </p>
              ) : (
                <ImportRequestError error={error} />
              )}
              <Button
                variant="outline"
                size="sm"
                onClick={() => void current.refetch()}
              >
                {t("common.retry")}
              </Button>
            </div>
          )}
          {current.isPending && !error && (
            <p role="status" className="text-sm">
              {t("telemetryImport.traces.loading")}
            </p>
          )}
          {current.data && !current.data.items.length && !error && (
            <p role="status" className="text-sm text-muted-foreground">
              {t(
                mappedSessionId
                  ? "telemetryImport.traces.noSessionMatches"
                  : "telemetryImport.traces.noPageItems"
              )}
            </p>
          )}
          {!!current.data?.items.length && !boundsUnavailable && (
            <ul className="divide-y border-y">
              {current.data.items.map((item) => (
                <VerifiedTraceRow
                  key={item.mapped_trace_id}
                  item={item}
                  job={job}
                  activeTargetProduct={activeTargetProduct}
                  agentMessage={agentMessage}
                />
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  )
}
