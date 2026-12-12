import { useState } from "react"
import { useTranslation } from "react-i18next"
import {
  ArrowLeft,
  Clock3,
  MessagesSquare,
  RefreshCw,
  ThumbsDown,
  ThumbsUp,
} from "lucide-react"
import { useQuery, useQueryClient } from "@tanstack/react-query"

import { Button } from "@/components/ui/button"
import { TraceBadge } from "@/components/traces-otel/shared/TraceBadge"
import { formatNanoTimestamp } from "@/components/traces-otel/format"
import { formatMs } from "@/components/labs/shared/labsFormat"
import { cn } from "@/lib/utils"
import { getTrace, type AssistantTrace, type AssistantSpan } from "./api"
import { useExecutionPanel } from "./panel"

export function Outcome({ state }: Pick<AssistantTrace, "state">) {
  const { t } = useTranslation()
  const tone = {
    answered: "success",
    insufficient: "warning",
    failed: "error",
    stopped: "default",
  } as const
  return (
    <TraceBadge
      tone={tone[state]}
      className="h-auto max-w-full py-0.5 [&>span]:whitespace-normal"
    >
      {t("traceAssistant.journal." + state)}
    </TraceBadge>
  )
}

function Facts({ items }: { items: [string, string | number][] }) {
  return (
    <dl className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,8rem),1fr))] gap-3 text-xs">
      {items.map(([name, value]) => (
        <div key={name}>
          <dt className="text-muted-foreground">{name}</dt>
          <dd className="mt-1 font-medium wrap-anywhere tabular-nums">
            {value}
          </dd>
        </div>
      ))}
    </dl>
  )
}

const spanNames = {
  "assistant.turn": "turn",
  "ava.analyze": "analyze",
  "answer.local": "local",
  "model.request": "request",
  "context.sample": "sample",
  "period.fetch": "fetch",
  "model.trial": "trial",
  "answer.validate": "validate",
} as const

function Timeline({ spans, elapsed_ms }: AssistantTrace) {
  const { t } = useTranslation()
  const [selectedId, select] = useState<string>()
  const current = spans.find((s) => s.span_id === selectedId) ?? spans[0]
  if (!current) return <p>{t("common.noData")}</p>
  // A stopped browser can leave server work in flight past the root's duration.
  const extent = Math.max(
    1,
    elapsed_ms,
    ...spans.map((s) => s.offset_ms + s.duration_ms)
  )
  const parent = (s: AssistantSpan) =>
    spans.find((p) => p.span_id === s.parent_span_id)
  const label = (s: AssistantSpan) =>
    t("assistantTraces.steps." + spanNames[s.name])
  const hasServer = spans.some((s) => s.origin === "server")
  return (
    <section data-testid="assistant-trace-timeline" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-medium">{t("assistantTraces.timeline")}</h3>
        <div className="flex flex-wrap gap-3 text-xs text-muted-foreground">
          {(["browser", "server"] as const)
            .filter((origin) => spans.some((s) => s.origin === origin))
            .map((origin) => (
              <span key={origin} className="flex items-center gap-1.5">
                <span
                  className={cn(
                    "size-2 rounded-full",
                    origin === "browser" ? "bg-chart-1" : "bg-chart-2"
                  )}
                />
                {t("assistantTraces." + origin)}
              </span>
            ))}
        </div>
      </div>
      <div className="divide-y rounded-lg border text-xs">
        {spans.map((span) => {
          const failed = span.state === "failed" || span.state === "timeout"
          return (
            <button
              type="button"
              key={span.span_id}
              data-testid="assistant-trace-span"
              data-span-name={span.name}
              aria-pressed={current.span_id === span.span_id}
              onClick={() => select(span.span_id)}
              className="grid w-full grid-cols-[minmax(0,2fr)_minmax(0,3fr)_auto] items-center gap-2 px-2 py-2.5 text-left hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring aria-pressed:bg-chart-1/10 sm:px-3"
            >
              <span
                className={cn(
                  "wrap-anywhere",
                  span.parent_span_id && "pl-2",
                  parent(span)?.parent_span_id && "pl-4"
                )}
              >
                {label(span)}
                {span.state !== "ok" && (
                  <span
                    className={cn(
                      "block",
                      failed ? "text-destructive" : "text-muted-foreground"
                    )}
                  >
                    {t("assistantTraces.spanState." + span.state)}
                  </span>
                )}
              </span>
              <span className="relative h-2 rounded-sm bg-muted" aria-hidden>
                <span
                  className={cn(
                    "absolute inset-y-0 min-w-px rounded-sm",
                    span.origin === "browser" ? "bg-chart-1" : "bg-chart-2"
                  )}
                  style={{
                    left: `min(calc(100% - 1px),${(span.offset_ms / extent) * 100}%)`,
                    width: `${(span.duration_ms / extent) * 100}%`,
                  }}
                />
              </span>
              <span className="min-w-14 text-right tabular-nums">
                {formatMs(span.duration_ms)}
              </span>
            </button>
          )
        })}
      </div>
      <div className="space-y-3 rounded-lg bg-muted/50 p-3">
        <div className="flex flex-wrap items-center justify-between gap-1 text-xs">
          <code className="font-medium">{current.name}</code>
          <code className="text-muted-foreground">{current.span_id}</code>
        </div>
        <Facts
          items={[
            [
              t("assistantTraces.origin"),
              t("assistantTraces." + current.origin),
            ],
            [t("assistantTraces.start"), "+" + formatMs(current.offset_ms)],
            [
              t("assistantTraces.result"),
              t("assistantTraces.spanState." + current.state),
            ],
          ]}
        />
        {parent(current) && (
          <p className="text-xs text-muted-foreground">
            {t("assistantTraces.parent")} <code>{parent(current)?.name}</code>
          </p>
        )}
      </div>
      {hasServer && (
        <p className="text-xs leading-relaxed text-muted-foreground">
          {t("assistantTraces.timing")}
        </p>
      )}
    </section>
  )
}

type InspectorProps = {
  spaceId: string
  traceId: string
  projectKey: string[]
  close: () => void
  session: (id: string) => void
}

export function TraceInspector({
  spaceId,
  traceId,
  projectKey,
  close,
  session,
}: InspectorProps) {
  const { t, i18n } = useTranslation()
  const client = useQueryClient()
  const panel = useExecutionPanel()
  const [saving, setSaving] = useState(false)
  const [failed, setFailed] = useState(false)
  const queryKey = [...projectKey, "trace", traceId]
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) => getTrace(spaceId, traceId, signal),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  })
  const trace = query.isError ? undefined : query.data
  async function rate(helpful: boolean) {
    if (!panel || !trace?.can_rate || saving) return
    setSaving(true)
    setFailed(false)
    try {
      const updated = await panel.rate(
        traceId,
        trace.helpful === helpful ? null : helpful
      )
      client.setQueryData(queryKey, updated)
      void client.invalidateQueries({ queryKey: [...projectKey, "list"] })
    } catch {
      setFailed(true)
    } finally {
      setSaving(false)
    }
  }

  return (
    <article
      className="mx-auto max-w-2xl min-w-0 space-y-4 p-4 text-sm"
      data-testid="assistant-trace-detail"
    >
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="xs"
          variant="ghost"
          onClick={close}
          className="mr-auto -ml-2"
        >
          <ArrowLeft />
          {t("assistantTraces.back")}
        </Button>
        {trace && (
          <Button
            size="xs"
            variant="outline"
            onClick={() => session(trace.session_id)}
            data-testid="assistant-trace-session"
          >
            <MessagesSquare />
            {t("assistantTraces.showSession")}
          </Button>
        )}
        <Button
          size="icon-xs"
          variant="ghost"
          aria-label={t("common.refresh")}
          title={t("common.refresh")}
          disabled={query.isFetching || saving}
          onClick={() => void query.refetch()}
        >
          <RefreshCw
            className={query.isFetching ? "motion-safe:animate-spin" : ""}
          />
        </Button>
      </div>
      {query.isPending && <p role="status">{t("common.loading")}</p>}
      {query.isError ? (
        <div role="alert" className="space-y-2">
          <p>{t("assistantTraces.detailError")}</p>
          <Button
            variant="outline"
            size="sm"
            onClick={() => void query.refetch()}
          >
            {t("common.retry")}
          </Button>
        </div>
      ) : (
        trace && (
          <>
            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-base font-semibold">
                  {t("assistantTraces.topic." + trace.topic)}
                </h2>
                <Outcome state={trace.state} />
                {trace.server_state && trace.server_state !== trace.state && (
                  <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
                    {t("assistantTraces.serverResult")}{" "}
                    <Outcome state={trace.server_state} />
                  </span>
                )}
                <span className="flex items-center gap-1 text-xs tabular-nums">
                  <Clock3 className="size-3.5" />
                  {formatMs(trace.elapsed_ms)}
                </span>
              </div>
              <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
                <time dateTime={trace.created_at}>
                  {formatNanoTimestamp(
                    trace.created_at,
                    i18n.language,
                    "seconds-offset"
                  )}
                </time>
                <span>{t("assistantTraces.mode." + trace.mode)}</span>
                <span>{t("traceAssistant.scope." + trace.scope)}</span>
                {trace.source && (
                  <span>
                    {trace.source === "signoz" ? "SigNoz" : "Langfuse"}
                  </span>
                )}
                <span>{t("assistantTraces.turn", { turn: trace.turn })}</span>
              </div>
              <code className="block text-xs break-all text-muted-foreground">
                {trace.trace_id}
              </code>
            </div>
            <Facts
              items={[
                [t("assistantTraces.rows"), trace.total_rows],
                [t("assistantTraces.sample"), trace.sample_rows ?? "—"],
                [t("assistantTraces.citations"), trace.citation_count],
                [
                  t("assistantTraces.attached"),
                  t(
                    trace.attached
                      ? "assistantTraces.yes"
                      : "assistantTraces.no"
                  ),
                ],
              ]}
            />
            <Timeline {...trace} />
            <div className="flex flex-wrap items-center gap-2 border-t pt-3 text-xs">
              {trace.can_rate ? (
                <>
                  <span className="mr-auto">{t("assistantTraces.rate")}</span>
                  {([true, false] as const).map((value) => {
                    const name = value ? "helpful" : "unhelpful"
                    return (
                      <Button
                        key={name}
                        size="sm"
                        disabled={saving}
                        data-testid={`assistant-trace-${name}`}
                        aria-pressed={trace.helpful === value}
                        variant={
                          trace.helpful === value ? "default" : "outline"
                        }
                        onClick={() => void rate(value)}
                      >
                        {value ? <ThumbsUp /> : <ThumbsDown />}
                        {t("traceAssistant.saved." + name)}
                      </Button>
                    )
                  })}
                  {failed && (
                    <p role="alert" className="w-full text-destructive">
                      {t("assistantTraces.rateError")}
                    </p>
                  )}
                </>
              ) : (
                <span>
                  {t("assistantTraces.rating")} ·{" "}
                  {t(
                    "traceAssistant.saved." +
                      (trace.helpful === null
                        ? "unrated"
                        : trace.helpful
                          ? "helpful"
                          : "unhelpful")
                  )}
                </span>
              )}
            </div>
            <div className="flex flex-wrap justify-between gap-2 text-xs text-muted-foreground">
              <span>
                {t("assistantTraces.session")}{" "}
                <code className="break-all">{trace.session_id}</code>
              </span>
              <span>
                {t("assistantTraces.version")} <code>{trace.version}</code>
              </span>
            </div>
          </>
        )
      )}
    </article>
  )
}
