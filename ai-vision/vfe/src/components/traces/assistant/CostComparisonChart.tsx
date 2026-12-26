import { vizInputSchema } from "@antv/ava/browser"
import { useTranslation } from "react-i18next"
import type { CostComparisonChartSpec } from "./aggregateTypes"

// Mockup 02A: paired non-negative Baseline vs. Current horizontal bars on a
// shared scale, with signed monetary deltas and growth rates alongside.
// Values are validated through AVA's bar schema and rendered locally as text
// and SVG so untrusted model labels never enter raw HTML or chart code.
export function CostComparisonChart({
  title,
  baselineLabel,
  currentLabel,
  unit,
  rows,
  note,
}: CostComparisonChartSpec) {
  const { t } = useTranslation()
  const validRows = rows.every(
    (row) =>
      Number.isFinite(row.baselineValue) &&
      Number.isFinite(row.currentValue) &&
      row.baselineValue >= 0 &&
      row.currentValue >= 0
  )
  const spec = validRows
    ? vizInputSchema.safeParse({
        chartType: "bar",
        config: {
          title,
          group: true,
          data: rows.flatMap((row) => [
            {
              category: row.label,
              group: baselineLabel,
              value: row.baselineValue,
            },
            {
              category: row.label,
              group: currentLabel,
              value: row.currentValue,
            },
          ]),
        },
      })
    : null
  if (!spec?.success || spec.data.chartType !== "bar" || !rows.length) {
    return null
  }

  let maximum = 0
  for (const datum of spec.data.config.data) {
    maximum = Math.max(maximum, datum.value)
  }
  const barWidth = (value: number) =>
    `${maximum > 0 ? (value / maximum) * 100 : 0}%`

  return (
    <figure
      data-testid="cost-comparison-chart"
      className="min-w-0 space-y-3 rounded-lg border px-3 py-2.5 text-xs [overflow-wrap:anywhere]"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <figcaption className="font-medium">
          {spec.data.config.title}
        </figcaption>
        <span className="text-[11px] text-muted-foreground tabular-nums">
          {t("traceAssistant.cost.unit", { currency: unit })}
        </span>
      </div>
      <div
        className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted-foreground"
        aria-hidden="true"
      >
        <span className="inline-flex items-center gap-1.5">
          <span className="size-2 shrink-0 rounded-xs bg-muted-foreground/50" />
          {baselineLabel}
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="size-2 shrink-0 rounded-xs bg-chart-1" />
          {currentLabel}
        </span>
      </div>
      <ol className="space-y-3">
        {rows.map((row, index) => (
          <li
            key={`${row.label}-${index}`}
            data-testid="cost-comparison-row"
            className="space-y-1.5 border-t pt-2.5 first:border-t-0 first:pt-0"
          >
            <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5">
              <span className="min-w-0 font-medium text-foreground">
                <bdi>
                  {index + 1}. {row.label}
                </bdi>
              </span>
              <span className="ml-auto flex flex-wrap items-baseline justify-end gap-x-1.5 text-right tabular-nums">
                <span
                  data-testid="cost-comparison-delta"
                  className={
                    row.deltaSign === "−"
                      ? "font-semibold text-muted-foreground"
                      : "font-semibold text-foreground"
                  }
                >
                  {row.deltaDisplay}
                </span>
                {row.growthDisplay ? (
                  <span
                    data-testid="cost-comparison-growth"
                    className="text-muted-foreground"
                  >
                    ({row.growthDisplay})
                  </span>
                ) : (
                  row.zeroBaseline && (
                    <span
                      data-testid="cost-comparison-zero-baseline"
                      className="text-muted-foreground"
                    >
                      ({t("traceAssistant.cost.zeroBaselineBadge")})
                    </span>
                  )
                )}
              </span>
            </div>
            <div className="space-y-1.5">
              <div className="space-y-1">
                <dl className="flex flex-wrap items-baseline justify-between gap-x-2 text-[11px]">
                  <dt className="min-w-0 text-muted-foreground">
                    <bdi>{baselineLabel}</bdi>
                  </dt>
                  <dd className="ml-auto min-w-0 text-right text-muted-foreground tabular-nums">
                    {row.baselineDisplay}
                  </dd>
                </dl>
                <svg
                  aria-hidden="true"
                  className="block h-1.5 w-full rounded-full bg-muted"
                >
                  <rect
                    width={barWidth(row.baselineValue)}
                    height="100%"
                    rx="3"
                    className="fill-muted-foreground/50"
                  />
                </svg>
              </div>
              <div className="space-y-1">
                <dl className="flex flex-wrap items-baseline justify-between gap-x-2 text-[11px]">
                  <dt className="min-w-0 text-muted-foreground">
                    <bdi>{currentLabel}</bdi>
                  </dt>
                  <dd className="ml-auto min-w-0 text-right font-medium text-foreground tabular-nums">
                    {row.currentDisplay}
                  </dd>
                </dl>
                <svg
                  aria-hidden="true"
                  className="block h-1.5 w-full rounded-full bg-muted"
                >
                  <rect
                    width={barWidth(row.currentValue)}
                    height="100%"
                    rx="3"
                    className="fill-chart-1"
                  />
                </svg>
              </div>
            </div>
          </li>
        ))}
      </ol>
      {note && (
        <p
          data-testid="cost-comparison-note"
          className="border-t pt-2 text-[11px] leading-relaxed text-muted-foreground"
        >
          {note}
        </p>
      )}
    </figure>
  )
}
