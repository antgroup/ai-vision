import { Fragment, lazy, Suspense, useMemo, useState } from "react"
import { ChevronDown, ChevronRight, CornerDownRight } from "lucide-react"
import { useTranslation } from "react-i18next"
import { Evidence } from "./Evidence"
import { formatDuration } from "@/lib/formatters"
import { cn } from "@/lib/utils"
import type { Report, Scope, Trace } from "./api"
import { groupTraces, measures } from "./metrics"

const TopicPlot = lazy(() => import("./TopicPlot"))

// Keep a topic's visual identity when a filter changes its rank.
const colors = [
  "#4074f5",
  "#18b6a4",
  "#f2a640",
  "#9273e9",
  "#ef6b85",
  "#48b9ed",
  "#80b64a",
  "#d668bc",
  "#247f98",
  "#b97950",
]

function percent(value: number | null) {
  return value === null ? "—" : Number((value * 100).toFixed(1)) + "%"
}

function TopicRow({
  name,
  description,
  rows,
  total,
  color,
  expanded,
  toggle,
}: {
  name: string
  description?: string
  rows: Trace[]
  total: number
  color?: string
  expanded: boolean
  toggle: () => void
}) {
  const { t, i18n } = useTranslation()
  const metrics = measures(rows)
  const Chevron = expanded ? ChevronDown : ChevronRight
  const columns = [
    ["analyzed", rows.length.toLocaleString(i18n.language)],
    ["share", percent(rows.length / total)],
    ["errorRate", percent(metrics.errorRate)],
    ["p50", metrics.duration === null ? "—" : formatDuration(metrics.duration)],
    ["tokens", metrics.tokens?.toLocaleString(i18n.language) ?? "—"],
  ]
  return (
    <button
      type="button"
      aria-expanded={expanded}
      onClick={toggle}
      className={cn(
        "grid w-full cursor-pointer grid-cols-2 items-center gap-x-4 gap-y-2 border-t px-2 py-3 text-left text-sm hover:bg-muted/50 sm:grid-cols-5 md:grid-cols-[minmax(14rem,3fr)_repeat(5,minmax(0,1fr))] md:text-right",
        !color && "bg-muted/20",
        expanded && "bg-muted/35"
      )}
    >
      <span
        className={cn(
          "col-span-full flex min-w-0 items-start gap-2 text-left md:col-span-1",
          !color && "pl-6"
        )}
      >
        <Chevron className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        {color && (
          <span
            aria-hidden
            className="mt-1.5 size-2.5 shrink-0 rounded-sm"
            style={{ backgroundColor: color }}
          />
        )}
        <span className="wrap-anywhere">
          <span className="font-medium">{name}</span>
          {description && (
            <span className="mt-0.5 block text-xs text-muted-foreground">
              {description}
            </span>
          )}
        </span>
      </span>
      {columns.map(([key, value]) => (
        <span className="tabular-nums" key={key}>
          <span className="block text-xs text-muted-foreground md:sr-only">
            {t("insights." + key)}
          </span>
          {value}
        </span>
      ))}
    </button>
  )
}

function Topics({
  report,
  rows,
  scope,
}: {
  report: Report
  rows: Trace[]
  scope: Scope
}) {
  const { t } = useTranslation()
  const [focus, setFocus] = useState<{ topic: string; child?: string }>()
  const zone = report.time_zone || "UTC"
  const { topics, series, hourly } = useMemo(
    () => groupTraces(report, rows),
    [report, rows]
  )
  const size = topics.reduce((sum, topic) => sum + topic.rows.length, 0)
  const direction = report.direction
  const usage = direction === "usage"
  const negative = direction === "negative"
  const factor = (name: string) =>
    t(negative ? "insights.cause" : "insights.practiceName", { name })
  const active = topics.find((topic) => topic.name === focus?.topic)
  const toggleTopic = (name: string) =>
    setFocus(active?.name === name ? undefined : { topic: name })
  const chart = useMemo(
    () =>
      topics.map((topic) => ({
        topic: topic.name,
        name: topic.description ? topic.name : t("insights.other"),
        color: topic.description
          ? colors[topic.index % colors.length]
          : "#939eaf",
        count: topic.rows.length,
        key: "topic" + topic.index,
      })),
    [topics, t]
  )
  const selected = chart.find((item) => item.topic === active?.name)
  const pick = (key: string) => {
    const item = chart.find((row) => row.key === key)
    if (item) toggleTopic(item.topic)
  }
  const distribution = t(
    usage
      ? "insights.topics"
      : negative
        ? "insights.problems"
        : "insights.successes"
  )
  const trend = t(hourly ? "insights.hourly" : "insights.trend", { zone })
  const counts = useMemo(
    () =>
      series.map((point) => {
        const values = selected
          ? { [selected.key]: point.counts[selected.key] ?? 0 }
          : point.counts
        return {
          ...point,
          counts: values,
          total: Object.values(values).reduce((sum, count) => sum + count, 0),
        }
      }),
    [series, selected]
  )
  const peak = Math.max(...counts.map((point) => point.total))
  const peaks = counts.filter((point) => point.total === peak)
  return (
    <div className="space-y-5">
      <div className="@container">
        <div className="grid gap-y-4 border-b pb-4 @min-[52rem]:grid-cols-[minmax(23rem,2fr)_minmax(0,3fr)]">
          <section
            data-testid="insight-distribution"
            className="min-w-0 @min-[52rem]:pr-6"
          >
            <h2 className="text-[15px] font-semibold">{distribution}</h2>
            <div className="mt-2 flex min-h-40 flex-col items-center justify-center gap-3 sm:min-h-48 @min-[20rem]:flex-row @min-[64rem]:gap-5">
              <div className="relative size-32 shrink-0 @min-[25rem]:size-36 @min-[64rem]:size-44">
                <Suspense fallback={null}>
                  <TopicPlot
                    items={chart}
                    active={selected?.key}
                    onSelect={pick}
                  />
                </Suspense>
                <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center gap-0.5">
                  <span className="font-stats text-3xl font-semibold tabular-nums">
                    {selected?.count ?? size}
                  </span>
                  <span className="max-w-[61%] truncate text-xs text-muted-foreground">
                    {selected?.name ??
                      t(
                        usage
                          ? "insights.analyzed"
                          : negative
                            ? "insights.outcomes.problem"
                            : "insights.outcomes.success"
                      )}
                  </span>
                </div>
              </div>
              <ul className="max-h-48 w-full min-w-0 overflow-y-auto text-[13px] @min-[20rem]:flex-1">
                {chart.map((item) => (
                  <li key={item.key}>
                    <button
                      type="button"
                      aria-label={t("insights.focus", { name: item.name })}
                      aria-pressed={item.key === selected?.key}
                      onClick={() => toggleTopic(item.topic)}
                      className="flex min-h-8 w-full cursor-pointer items-center gap-2 rounded-md px-1.5 text-left hover:bg-muted focus-visible:ring-inset aria-pressed:bg-muted"
                    >
                      <span
                        className="size-2.5 shrink-0 rounded-[3px]"
                        style={{ backgroundColor: item.color }}
                      />
                      <span className="truncate" title={item.name}>
                        {item.name}
                      </span>
                      <span className="ml-auto font-medium tabular-nums">
                        {item.count}
                      </span>
                      <span className="w-12 shrink-0 text-right text-muted-foreground tabular-nums">
                        {percent(item.count / size)}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          </section>
          <section
            data-testid="insight-trend"
            className="min-w-0 border-t pt-4 @min-[52rem]:border-t-0 @min-[52rem]:border-l @min-[52rem]:pt-0 @min-[52rem]:pl-6"
          >
            <div className="flex flex-wrap items-center justify-between gap-1">
              <h2 className="text-[15px] font-semibold wrap-anywhere">
                {trend}
                {selected && (
                  <span className="ml-1 font-normal text-muted-foreground">
                    {" "}
                    · {selected.name}
                  </span>
                )}
              </h2>
              <span className="text-xs text-muted-foreground tabular-nums">
                {peaks.length === 1 && counts.length > 1
                  ? t("insights.peak", { time: peaks[0].label, size: peak })
                  : t("insights.trendScope")}
              </span>
            </div>
            <div className="mt-2 h-48">
              <Suspense fallback={null}>
                <TopicPlot items={chart} series={counts} onSelect={pick} />
              </Suspense>
            </div>
            <div className="sr-only">
              <table>
                <caption>
                  {trend} {selected?.name ?? distribution}
                </caption>
                <tbody>
                  {counts.map(({ key, label, total }) => (
                    <tr key={key}>
                      <th scope="row">{label}</th>
                      <td>{total}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      </div>
      <section>
        <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-[15px] font-semibold">
            {t(
              usage
                ? "insights.breakdown"
                : negative
                  ? "insights.causes"
                  : "insights.practices"
            )}
          </h2>
          <p className="text-xs text-muted-foreground">
            {t("insights.coverage", { size })}{" "}
            {report.interval_minutes && t("insights.liveDelay")}
          </p>
        </div>
        <div
          className="hidden grid-cols-[minmax(14rem,3fr)_repeat(5,minmax(0,1fr))] items-center gap-x-4 rounded-t-md bg-muted/50 px-2 py-2 text-right text-xs text-muted-foreground md:grid"
          aria-hidden
        >
          {["topic", "analyzed", "share", "errorRate", "p50", "tokens"].map(
            (key) => (
              <span className="first:text-left" key={key}>
                {t("insights." + key)}
              </span>
            )
          )}
        </div>
        <div className="border-b">
          {topics.map((topic, i) => {
            const expanded = focus?.topic === topic.name
            const [leading, examples] = topic.children[0]
            return (
              <Fragment key={topic.name}>
                <TopicRow
                  name={chart[i].name}
                  color={chart[i].color}
                  description={
                    !expanded && !usage && topic.description
                      ? factor(leading) +
                        " · " +
                        examples.length +
                        " / " +
                        topic.rows.length
                      : topic.description
                  }
                  rows={topic.rows}
                  total={size}
                  expanded={expanded}
                  toggle={() => toggleTopic(topic.name)}
                />
                {expanded &&
                  topic.children.map(([child, rows]) => {
                    const selected = focus.child === child
                    const action = report.categories[
                      topic.index
                    ]?.subcategories.find((item) => item.name === child)?.action
                    return (
                      <Fragment key={child}>
                        <TopicRow
                          name={
                            !topic.description
                              ? t("insights.other")
                              : usage
                                ? child
                                : factor(child)
                          }
                          description={
                            action &&
                            t(negative ? "insights.check" : "insights.reuse", {
                              action,
                            })
                          }
                          rows={rows}
                          total={size}
                          expanded={selected}
                          toggle={() =>
                            setFocus({
                              topic: topic.name,
                              child: selected ? undefined : child,
                            })
                          }
                        />
                        {selected && (
                          <Evidence
                            rows={rows}
                            scope={scope}
                            cohort={report.traces}
                            timeZone={report.time_zone || undefined}
                          />
                        )}
                      </Fragment>
                    )
                  })}
              </Fragment>
            )
          })}
        </div>
      </section>
    </div>
  )
}

export function Breakdown({ report, scope }: { report: Report; scope: Scope }) {
  const { t } = useTranslation()
  const negative = report.direction === "negative"
  const target = negative ? "problem" : "success"
  const [filter, setFilter] = useState<
    "problem" | "success" | "unknown" | "subset"
  >(target)
  const cohort = report.traces
  if (report.direction === "usage") {
    return <Topics report={report} rows={cohort} scope={scope} />
  }
  const samples = {
    problem: cohort.filter((row) => row.outcome === "problem"),
    success: cohort.filter((row) => row.outcome === "success"),
    unknown: cohort.filter((row) => row.outcome === "unknown"),
    subset: cohort.filter(
      (row) => row.outcome === target && row.is_error === !negative
    ),
  }
  const keys = negative
    ? (["problem", "subset", "success", "unknown"] as const)
    : (["success", "subset", "problem", "unknown"] as const)
  const rows = samples[filter]
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-1 border-b sm:gap-2">
        <div
          className="grid w-full grid-cols-2 gap-x-2 sm:flex sm:w-auto sm:flex-wrap sm:items-center sm:gap-x-5"
          role="group"
          aria-label={t("insights.outcomeFilter")}
        >
          {keys.map((key) => (
            <button
              key={key}
              type="button"
              aria-pressed={filter === key}
              className="group inline-flex cursor-pointer items-center gap-2 border-b-2 border-transparent py-1.5 text-left text-sm text-muted-foreground hover:text-foreground aria-pressed:border-foreground aria-pressed:font-medium aria-pressed:text-foreground sm:py-2.5"
              onClick={() => setFilter(key)}
            >
              {key === "subset" && (
                <CornerDownRight aria-hidden className="size-3.5 opacity-70" />
              )}
              {key === "subset"
                ? t(negative ? "insights.silent" : "insights.recovered")
                : t("insights.outcomes." + key)}
              <span className="rounded-md bg-muted px-1.5 text-[13px] leading-5 font-semibold tabular-nums group-aria-pressed:bg-foreground group-aria-pressed:text-background">
                {samples[key].length}
              </span>
            </button>
          ))}
        </div>
        <span className="pb-2 text-xs text-muted-foreground xl:pb-0">
          {t("insights.cohort", { size: cohort.length })}
        </span>
      </div>
      {!rows.length ? (
        <p
          role="status"
          className="rounded-lg border border-dashed p-8 text-center text-sm text-muted-foreground"
        >
          {t("insights.noOutcome")}
        </p>
      ) : filter === target || filter === "subset" ? (
        <Topics key={filter} report={report} scope={scope} rows={rows} />
      ) : (
        <Evidence
          key={filter}
          rows={rows}
          scope={scope}
          cohort={cohort}
          timeZone={report.time_zone || undefined}
        />
      )}
    </div>
  )
}
