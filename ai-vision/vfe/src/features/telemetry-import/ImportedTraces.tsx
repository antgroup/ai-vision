import {
  useEffect,
  useId,
  useRef,
  useState,
  type ClipboardEvent,
  type FormEvent,
} from "react"
import { useQuery, type UseQueryResult } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import { Copy, ExternalLink, TriangleAlert } from "lucide-react"
import { toast } from "sonner"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { writeClipboardText } from "@/lib/clipboard"
import { ImportRequestError } from "./feedback"
import { ImportTime } from "./TelemetryImportJobDetail"
import { ImportMetrics } from "./resultMetrics"
import {
  isJournalExpired,
  parseTelemetryImportError,
  verifiedTracesQuery,
} from "./api"
import { deriveMappedSessionId } from "./sessionMapping"
import { buildImportedTraceHref, importedTraceTimeRange } from "./traceLinks"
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
        size="icon-sm"
        aria-label={t("common.copy")}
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
  fallbackProduct,
}: {
  item: VerifiedTrace
  job: ImportJobDetail
  fallbackProduct?: string
}) {
  const { t, i18n } = useTranslation()
  const fromTo = importedTraceTimeRange(item)
  const href = buildImportedTraceHref(item, job, fallbackProduct)
  const unknown = t("telemetryImport.results.unknown")
  return (
    <li className="min-w-0 space-y-2 py-3">
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-2">
        <CopyableImportId value={item.mapped_trace_id} />
        {href ? (
          <Button
            asChild
            variant="link"
            size="sm"
            className="h-auto px-0 whitespace-normal"
          >
            <Link to={href} target="_blank" rel="noopener noreferrer">
              {t("telemetryImport.traces.openNative")}
              <ExternalLink aria-hidden="true" />
            </Link>
          </Button>
        ) : (
          <p className="text-sm text-muted-foreground">
            {t(
              fromTo
                ? "telemetryImport.traces.scopeUnavailable"
                : "telemetryImport.traces.boundsUnavailable"
            )}
          </p>
        )}
      </div>
      {item.incomplete_source_warning && (
        <p className="flex items-start gap-2 rounded-md bg-muted px-2 py-1 text-sm">
          <TriangleAlert
            className="mt-0.5 size-4 shrink-0"
            aria-hidden="true"
          />
          {t("telemetryImport.traces.incompleteSource", {
            reason: t(
              `telemetryImport.results.completeness.${item.source_completeness}`,
              { defaultValue: unknown }
            ),
          })}
        </p>
      )}
      <ImportMetrics
        entries={[
          [
            t("telemetryImport.traces.observedRange"),
            fromTo ? (
              <>
                <ImportTime timestamp={fromTo.from} milliseconds /> –{" "}
                <ImportTime timestamp={fromTo.to} milliseconds />
              </>
            ) : (
              unknown
            ),
          ],
          [
            t("telemetryImport.traces.expectedSpans"),
            Intl.NumberFormat(i18n.language).format(item.expected_span_count),
          ],
          [
            t("telemetryImport.traces.verifiedAt"),
            item.verified_at ? (
              <ImportTime timestamp={item.verified_at} />
            ) : (
              unknown
            ),
          ],
          ...(item.mapped_session_id
            ? [
                [
                  t("telemetryImport.traces.mappedSession"),
                  <CopyableImportId
                    key="mapped-session"
                    value={item.mapped_session_id}
                    truncate
                  />,
                ] as const,
              ]
            : []),
        ]}
      />
    </li>
  )
}

// Textareas represent CR and CRLF as LF. Convert selection offsets back to the
// pasted string so clipboard line endings survive the lookup byte-for-byte.
function sourceOffset(raw: string, selectionOffset: number) {
  let offset = 0
  for (let index = 0; index < selectionOffset; index++) {
    offset += raw.startsWith("\r\n", offset) ? 2 : 1
  }
  return offset
}

export function ImportedTraces({
  job,
  fallbackProduct,
  journal,
  expiredJournal,
  onJournalExpired,
}: {
  job: ImportJobDetail
  fallbackProduct?: string
  journal: UseQueryResult<VerifiedTraces, Error>
  expiredJournal: unknown
  onJournalExpired: (error: unknown) => void
}) {
  const { t, i18n } = useTranslation()
  const panelId = useId()
  const [open, setOpen] = useState(false)
  const [rawSessionId, setRawSessionId] = useState("")
  const [mappedSessionId, setMappedSessionId] = useState<string>()
  const [cursors, setCursors] = useState<string[]>([])
  const [mapping, setMapping] = useState(false)
  const [mappingError, setMappingError] = useState(false)
  const searchAttempt = useRef(0)
  const cursor = cursors.at(-1)
  const firstUnfilteredPage =
    cursor === undefined && mappedSessionId === undefined
  const page = useQuery({
    ...verifiedTracesQuery(job, { cursor, mapped_session_id: mappedSessionId }),
    enabled:
      open &&
      !firstUnfilteredPage &&
      !expiredJournal &&
      !isJournalExpired(journal.error),
  })
  useEffect(() => {
    if (isJournalExpired(page.error)) onJournalExpired(page.error)
  }, [onJournalExpired, page.error])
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
  const number = new Intl.NumberFormat(i18n.language)

  const handleSearch = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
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
    setRawSessionId(
      rawSessionId.slice(0, start) + text + rawSessionId.slice(end)
    )
  }

  return (
    <section
      className="min-w-0 space-y-2"
      aria-label={t("telemetryImport.traces.view")}
    >
      <Button
        type="button"
        variant="outline"
        disabled={!available}
        aria-expanded={open && available}
        aria-controls={panelId}
        onClick={() => {
          if (!open && !journal.isFetching) void journal.refetch()
          setOpen(!open)
        }}
      >
        {t("telemetryImport.traces.view")}
      </Button>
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
        (hasVerified || status) && (
          <p role="status" className="text-sm text-muted-foreground">
            {t(
              `telemetryImport.traces.status.${hasVerified ? "verified_available" : status}`,
              {
                unchanged: number.format(
                  journal.data?.already_present_count ?? 0
                ),
                exceptions: number.format(journal.data?.non_success_count ?? 0),
              }
            )}
          </p>
        )
      )}
      {!expired && error && (!open || !available) && (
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
      {open && available && (
        <div id={panelId} className="min-w-0 space-y-3 rounded-md border p-3">
          <form
            onSubmit={(event) => void handleSearch(event)}
            className="space-y-2"
          >
            <label
              htmlFor={`${panelId}-session`}
              className="block text-sm font-medium"
            >
              {t("telemetryImport.traces.originalSession")}
            </label>
            <Textarea
              id={`${panelId}-session`}
              rows={1}
              value={rawSessionId}
              autoComplete="off"
              spellCheck={false}
              className="min-h-9 max-w-lg font-mono wrap-anywhere"
              aria-describedby={`${panelId}-session-help`}
              onPaste={preservePaste}
              onChange={(event) => setRawSessionId(event.target.value)}
            />
            <p
              id={`${panelId}-session-help`}
              className="text-sm text-muted-foreground"
            >
              {t("telemetryImport.traces.originalSessionHelp")}
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                type="submit"
                size="sm"
                disabled={!rawSessionId || mapping}
              >
                {t("telemetryImport.traces.filter")}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={!rawSessionId && !mappedSessionId}
                onClick={clear}
              >
                {t("telemetryImport.traces.clear")}
              </Button>
            </div>
          </form>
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
                className="max-w-full font-mono wrap-anywhere whitespace-normal"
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
            <ul className="divide-y">
              {current.data.items.map((item) => (
                <VerifiedTraceRow
                  key={item.mapped_trace_id}
                  item={item}
                  job={job}
                  fallbackProduct={fallbackProduct}
                />
              ))}
            </ul>
          )}
          {(cursors.length > 0 || current.data?.has_more) && (
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={cursors.length === 0}
                onClick={() => setCursors((previous) => previous.slice(0, -1))}
              >
                {t("telemetryImport.traces.previous")}
              </Button>
              <span className="text-sm text-muted-foreground">
                {t("telemetryImport.traces.page", {
                  value: number.format(cursors.length + 1),
                })}
              </span>
              <Button
                variant="outline"
                size="sm"
                disabled={!current.data?.has_more || !current.data.next_cursor}
                onClick={() => {
                  const nextCursor = current.data?.next_cursor
                  if (nextCursor)
                    setCursors((previous) => [...previous, nextCursor])
                }}
              >
                {t("telemetryImport.traces.next")}
              </Button>
            </div>
          )}
        </div>
      )}
    </section>
  )
}
