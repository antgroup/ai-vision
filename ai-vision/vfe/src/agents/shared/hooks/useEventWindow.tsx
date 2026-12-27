import { useMemo, useState } from "react"
import { useTranslation } from "react-i18next"

import {
  useSectionQuery,
  type UseSectionQueryReturn,
} from "@/agents/shared/hooks/useSectionQuery"

import {
  EventTable,
  type EventTableRow,
  type EventTableOption,
} from "@/components/bizcharts/eventtable/EventTable"
import { formatToken, formatDuration } from "@/lib/formatters"
import { measurementNumber } from "@/components/bizcharts/helpers/measurements"

function formatTokenCell(value: unknown) {
  const tokens = measurementNumber(value)
  return tokens === null ? "—" : formatToken(tokens)
}

function createRows(rows: Record<string, unknown>[]): EventTableRow[] {
  const costs = rows.map((row) =>
    measurementNumber(row.cost_ms ?? row.duration_ms ?? row.cost)
  )
  const maxCost = costs.reduce<number>((max, cost) => Math.max(max, cost ?? 0), 1)
  return rows.map((row, index) => {
    const cost = costs[index]
    return {
      id: String(row.id ?? row.event_id ?? `${row.time ?? index}-${index}`),
      time: String(row.time ?? row.timestamp ?? row.gmt_create ?? "-"),
      event: String(row.event ?? row.event_type ?? row.type ?? "-"),
      cost: cost === null ? "—" : formatDuration(cost),
      costRatio: ((cost ?? 0) / maxCost) * 100,
      model: String(row.model ?? row.model_name ?? "-"),
      inputTokens: formatTokenCell(row.input_tokens ?? row.input),
      cacheReadTokens: formatTokenCell(
        row.cache_read_tokens ?? row.cache_read ?? row.cache_tokens
      ),
      cacheWriteTokens: formatTokenCell(row.cache_creation_tokens),
      outputTokens: formatTokenCell(row.output_tokens ?? row.output),
    }
  })
}

function buildEventOptions(
  rows: Pick<EventTableRow, "event">[],
  allLabel: string
): EventTableOption[] {
  const types = Array.from(new Set(rows.map((r) => String(r.event))))
    .filter(Boolean)
    .sort()
  return [
    { label: allLabel, value: "all" },
    ...types.map((t) => ({ label: t, value: t })),
  ]
}

export function useEventWindow(
  input: Parameters<typeof useSectionQuery>[0],
  shared?: UseSectionQueryReturn
) {
  const { t } = useTranslation()
  const local = useSectionQuery({ ...input, enabled: !shared })
  const first = shared ?? local
  const [eventPage, setEventPage] = useState("1")
  const [eventType, setEventType] = useState("all")
  const identity = JSON.stringify([input, eventType])
  const [window, setWindow] = useState({ identity, offset: 0 })
  const offset = identity === window.identity ? window.offset : 0
  const size = first.data?.rows.length ?? 0
  const remote = size > 0 && Number(first.data?.rows[0]?.event_total) > size
  const enabled = remote && (offset > 0 || eventType !== "all")
  const page = useSectionQuery({
    ...input,
    enabled,
    params: {
      offset,
      limit: size,
      ...(eventType === "all" ? {} : { event: eventType }),
    },
  })
  const events = enabled ? page : first
  const count = events.data?.rows.length ?? 0
  const total = Number(events.data?.rows[0]?.event_total)
  const move = (next: number) => {
    setWindow({ identity, offset: next })
    setEventPage("1")
  }
  const toolbar =
    remote && (offset > 0 || total > count) ? (
      <div className="flex items-center gap-2 text-xs">
        <button
          type="button"
          className="rounded border px-2 py-1 disabled:opacity-50"
          disabled={!offset}
          onClick={() => move(Math.max(0, offset - size))}
        >
          {t("common.prev")}
        </button>
        {count > 0 && Number.isFinite(total) && (
          <span>
            {offset + 1}–{offset + count} / {total}
          </span>
        )}
        <button
          type="button"
          className="rounded border px-2 py-1 disabled:opacity-50"
          disabled={!count || !(offset + count < total)}
          onClick={() => move(offset + count)}
        >
          {t("common.next")}
        </button>
      </div>
    ) : null
  const allEventRows = useMemo(
    () => createRows(events.data?.rows ?? []),
    [events.data]
  )

  const [eventPageSize, setEventPageSize] = useState("10")
  const [showAll, setShowAll] = useState(false)

  const filteredRows = useMemo(() => {
    if (eventType === "all") return allEventRows
    return allEventRows.filter((r) => r.event === eventType)
  }, [allEventRows, eventType])

  const numericPageSize = Math.max(1, Number(eventPageSize) || 10)
  const totalPages = Math.max(
    1,
    Math.ceil(filteredRows.length / numericPageSize)
  )
  const numericPage = Math.min(Math.max(1, Number(eventPage) || 1), totalPages)
  const pagedRows = showAll
    ? filteredRows
    : filteredRows.slice(
        (numericPage - 1) * numericPageSize,
        numericPage * numericPageSize
      )
  const pageOptions: EventTableOption[] = useMemo(
    () =>
      Array.from({ length: totalPages }, (_, i) => ({
        label: t("common.page", { page: i + 1 }),
        value: String(i + 1),
      })),
    [totalPages, t]
  )
  const eventTable = (
    <EventTable
      className="col-span-24 xl:col-span-17"
      rows={pagedRows}
      toolbarActions={toolbar}
      title={t("metrics.eventStream")}
      loading={events.loading}
      error={events.error ? t("metrics.loadFailed") : undefined}
      total={filteredRows.length}
      page={String(numericPage)}
      pageOptions={pageOptions}
      pageSize={eventPageSize}
      pageSizeOptions={[
        { label: t("common.perPage", { count: 10 }), value: "10" },
        { label: t("common.perPage", { count: 20 }), value: "20" },
        { label: t("common.perPage", { count: 50 }), value: "50" },
      ]}
      eventType={eventType}
      eventTypeOptions={buildEventOptions(
        first === events
          ? allEventRows
          : [
              ...createRows(first.data?.rows ?? []),
              ...allEventRows,
              ...(eventType === "all" ? [] : [{ event: eventType }]),
            ],
        t("dashboard.allEvents")
      )}
      showAll={showAll}
      onPageChange={setEventPage}
      onPageSizeChange={(v) => {
        setEventPage("1")
        setEventPageSize(v)
        setShowAll(false)
      }}
      onEventTypeChange={(v) => {
        setEventPage("1")
        setEventType(v)
      }}
      onShowAllToggle={() => {
        setShowAll((prev) => !prev)
        setEventPage("1")
      }}
    />
  )
  return { events, eventTable }
}
