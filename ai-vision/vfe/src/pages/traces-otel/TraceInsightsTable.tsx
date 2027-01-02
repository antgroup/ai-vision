/** Filterable per-path dependency table for Architecture Insights. */
import { Fragment } from "react"
import { useTranslation } from "react-i18next"
import { ChevronDown, ChevronRight, Plug } from "lucide-react"

import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import {
  shortTraceId,
  type TraceInsightsCellChange,
  type TraceInsightsModel,
  type TraceInsightsToolRow,
  type TraceInsightsTraceCell,
} from "./traceInsightsData"
import {
  InsightsCard,
  InsightsTag,
  type TagTone,
  type TraceHref,
} from "./TraceInsightsParts"
import { SourceSpans } from "./TraceInsightsSpans"

type ReadyModel = Extract<TraceInsightsModel, { status: "ready" }>
type RowMatcher = (row: TraceInsightsToolRow) => boolean
export type RowFilter = keyof typeof ROW_FILTERS

const TD = "px-3 py-2.5"
const SUBTEXT = "text-[11px] text-[var(--color-text-description)]"
const SECONDARY = "text-[var(--color-text-secondary)]"
const EMPTY_STATE =
  "flex flex-col items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-page)] p-6 text-center text-sm text-[var(--color-text-secondary)]"

// [traceInsights.* label key, row matcher]
const ROW_FILTERS = {
  all: ["filterAll", () => true],
  changed: ["filterChanged", (row) => row.change !== "unchanged"],
  added_service: [
    "filterAddedServices",
    (row) => row.change === "added_service",
  ],
  extra_calls: ["filterExtraCalls", (row) => row.extraCallTraceIds.length > 0],
  missing: ["filterMissing", (row) => row.missingTraceIds.length > 0],
} satisfies Record<string, [string, RowMatcher]>

// [tag tone or null for plain text, traceInsights.* key]
const CELL_DISPLAY: Record<TraceInsightsCellChange, [TagTone | null, string]> =
  {
    baseline: [null, "baselineBadge"],
    unchanged: [null, "cellSame"],
    absent: [null, "cellNotCalled"],
    unavailable: [null, "traceUnavailable"],
    added_service: ["labs", "cellAddedService"],
    added_tool: ["labs", "cellAddedTool"],
    extra_calls: ["warning", "cellExtraCalls"],
    fewer_calls: ["default", "cellFewerCalls"],
    missing: ["error", "cellMissing"],
  }

function CellDelta({ cell }: { cell: TraceInsightsTraceCell }) {
  const { t } = useTranslation()
  const [tone, key] = CELL_DISPLAY[cell.change]
  const delta = cell.delta ?? 0
  const text = t(`traceInsights.${key}`, {
    delta: delta > 0 ? `+${delta}` : `−${Math.abs(delta)}`,
  })
  if (tone) return <InsightsTag tone={tone}>{text}</InsightsTag>
  const isBaseline = cell.change === "baseline"
  return (
    <span
      className={cn(
        "text-xs",
        isBaseline
          ? "text-[var(--color-labs)]"
          : "text-[var(--color-text-description)]"
      )}
    >
      {text}
    </span>
  )
}

function RowChangeBadges({ row }: { row: TraceInsightsToolRow }) {
  const { t } = useTranslation()
  if (row.change === "added_service" || row.change === "added_tool") {
    const key =
      row.change === "added_service"
        ? "badgeAddedService"
        : row.serviceInBaseline
          ? "badgeAddedTool"
          : "cellAddedTool"
    return <InsightsTag tone="labs">{t(`traceInsights.${key}`)}</InsightsTag>
  }
  if (row.change === "unchanged") {
    return <InsightsTag>{t("traceInsights.badgeUnchanged")}</InsightsTag>
  }
  const badges = [
    ["warning", "badgeExtraCalls", row.extraCallsTotal],
    ["error", "badgeMissingTraces", row.missingTraceIds.length],
    ["default", "badgeFewerCalls", row.fewerCallTraceIds.length],
  ] as const
  return (
    <div className="flex flex-wrap items-center gap-1">
      {badges.map(([tone, key, count]) =>
        count > 0 ? (
          <InsightsTag key={key} tone={tone}>
            {t(`traceInsights.${key}`, { count })}
          </InsightsTag>
        ) : null
      )}
    </div>
  )
}

interface RowProps {
  model: ReadyModel
  row: TraceInsightsToolRow
  traceHref: TraceHref
}

function RowSummaryCells({
  row,
  loaded,
}: {
  row: TraceInsightsToolRow
  loaded: number
}) {
  const { t } = useTranslation()
  const presence = { present: row.tracesWithCalls, loaded }
  return (
    <>
      <td className={TD}>
        <p className="mb-1 font-mono text-xs font-medium text-[var(--color-text-primary)]">
          {row.path}
        </p>
        <p className={SUBTEXT}>
          {row.serviceId
            ? t("traceInsights.serviceLabel", { service: row.serviceId })
            : t("traceInsights.unattributedService")}
        </p>
      </td>
      <td className={TD}>
        <RowChangeBadges row={row} />
      </td>
      <td className={TD}>
        <p
          data-testid={`insights-total-${row.path}`}
          className="mb-0.5 font-stats text-sm font-semibold text-[var(--color-text-primary)]"
        >
          {row.totalCalls}
        </p>
        <p className={SUBTEXT}>{t("traceInsights.tracesPresence", presence)}</p>
      </td>
    </>
  )
}

function DependencyRow({
  index,
  expanded,
  onToggle,
  ...props
}: RowProps & { index: number; expanded: boolean; onToggle: () => void }) {
  const { t } = useTranslation()
  const { model, row } = props
  const panelId = `insights-spans-row-${index}`
  const Chevron = expanded ? ChevronDown : ChevronRight
  return (
    <Fragment>
      <tr
        data-testid={`insights-row-${row.path}`}
        className="border-b border-[var(--color-border)] align-top hover:bg-[var(--color-bg-labs)]/40"
      >
        <RowSummaryCells row={row} loaded={model.coverage.loaded} />
        {model.orderedTraceIds.map((traceId) => (
          <td
            key={traceId}
            data-testid={`insights-cell-${row.path}-${traceId}`}
            className={TD}
          >
            <p className="mb-1 font-stats text-sm font-medium text-[var(--color-text-primary)]">
              {row.cells[traceId].count ?? "—"}
            </p>
            <CellDelta cell={row.cells[traceId]} />
          </td>
        ))}
        <td className={cn(TD, "text-right")}>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            aria-expanded={expanded}
            aria-controls={panelId}
            onClick={onToggle}
            className="h-7 gap-1 px-2 text-xs text-[var(--color-labs)] hover:bg-[var(--color-bg-labs-tag)] hover:text-[var(--color-labs)]"
          >
            <Chevron aria-hidden className="size-3.5" />
            {t("traceInsights.inspectSpans", { count: row.spans.length })}
          </Button>
        </td>
      </tr>
      {expanded ? (
        <SourceSpans
          id={panelId}
          row={row}
          colSpan={model.orderedTraceIds.length + 4}
          baselineTraceId={model.baselineTraceId}
          traceHref={props.traceHref}
        />
      ) : null}
    </Fragment>
  )
}

function TraceColumnHeader({
  traceId,
  isBaseline,
}: {
  traceId: string
  isBaseline: boolean
}) {
  const { t } = useTranslation()
  return (
    <th scope="col" className={cn(TD, "font-medium")}>
      <p
        className="mb-0.5 font-mono text-[var(--color-text-primary)]"
        title={traceId}
      >
        {shortTraceId(traceId)}
      </p>
      <p className={cn(SUBTEXT, "font-normal")}>
        {isBaseline
          ? t("traceInsights.baselineColumnLabel")
          : t("traceInsights.comparedColumnLabel")}
      </p>
    </th>
  )
}

export interface DependenciesCardProps {
  model: ReadyModel
  traceHref: TraceHref
  filter: RowFilter
  onFilterChange: (filter: RowFilter) => void
  expandedRowKeys: Record<string, boolean>
  onToggleRow: (key: string) => void
}

function DependencyTable({
  rows,
  expandedRowKeys,
  onToggleRow,
  model,
  traceHref,
}: DependenciesCardProps & { rows: TraceInsightsToolRow[] }) {
  const { t } = useTranslation()
  const headers = ["colDependencyPath", "colChange", "colTotalCalls"]
  return (
    <div className="overflow-x-auto rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-page)]">
      <table className="w-full min-w-[760px] border-collapse text-left text-xs">
        <thead>
          <tr
            className={cn(
              "border-b border-[var(--color-border)] bg-[var(--color-bg-labs)]",
              SECONDARY
            )}
          >
            {headers.map((key) => (
              <th key={key} scope="col" className={cn(TD, "font-medium")}>
                {t(`traceInsights.${key}`)}
              </th>
            ))}
            {model.orderedTraceIds.map((traceId) => (
              <TraceColumnHeader
                key={traceId}
                traceId={traceId}
                isBaseline={traceId === model.baselineTraceId}
              />
            ))}
            <th scope="col" className={cn(TD, "text-right font-medium")}>
              {t("traceInsights.colSourceSpans")}
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <DependencyRow
              key={row.key}
              model={model}
              row={row}
              traceHref={traceHref}
              index={index}
              expanded={!!expandedRowKeys[row.key]}
              onToggle={() => onToggleRow(row.key)}
            />
          ))}
        </tbody>
      </table>
    </div>
  )
}

function FilterButtons({
  rows,
  filter,
  onFilterChange,
}: Pick<DependenciesCardProps, "filter" | "onFilterChange"> & {
  rows: TraceInsightsToolRow[]
}) {
  const { t } = useTranslation()
  return (
    <div
      role="group"
      aria-label={t("traceInsights.filterGroupLabel")}
      className="flex flex-wrap items-center gap-1.5"
    >
      {(Object.keys(ROW_FILTERS) as RowFilter[]).map((key) => (
        <button
          key={key}
          type="button"
          aria-pressed={filter === key}
          onClick={() => onFilterChange(key)}
          className={cn(
            "inline-flex h-6 items-center gap-1 rounded-md border px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-labs)]",
            filter === key
              ? "border-[var(--color-labs)] bg-[var(--color-bg-page)] font-medium text-[var(--color-labs)]"
              : "border-[var(--color-border)] bg-transparent text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-page)]"
          )}
        >
          <span>{t(`traceInsights.${ROW_FILTERS[key][0]}`)}</span>
          <span className="font-stats opacity-80">
            {rows.filter(ROW_FILTERS[key][1]).length}
          </span>
        </button>
      ))}
    </div>
  )
}

export function DependenciesCard(props: DependenciesCardProps) {
  const { t } = useTranslation()
  const { model, filter, onFilterChange } = props
  const visibleRows = model.rows.filter(ROW_FILTERS[filter][1])
  return (
    <InsightsCard
      icon={Plug}
      title={t("traceInsights.dependenciesCardTitle")}
      summary={<FilterButtons {...props} rows={model.rows} />}
    >
      {model.rows.length === 0 ? (
        <div className={EMPTY_STATE}>{t("traceInsights.noDependencies")}</div>
      ) : visibleRows.length === 0 ? (
        <div className={EMPTY_STATE}>
          <p>{t("traceInsights.noMatchingDependencies")}</p>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() => onFilterChange("all")}
          >
            {t("traceCompare.showAllCalls")}
          </Button>
        </div>
      ) : (
        <DependencyTable {...props} rows={visibleRows} />
      )}
    </InsightsCard>
  )
}
