import { vizInputSchema } from "@antv/ava/browser"
import { useTranslation } from "react-i18next"

type Props = {
  title: string
  kind?: "bar"
  rows: readonly { label: string; value: number | null; group?: string }[]
  formatValue?: (value: number, label: string) => string
}

// Keep missing cells in the layout. AVA bars accept measured values only.
// Render the normalized spec locally instead of embedding viz()'s CDN HTML.
export function WindowChart({ title, kind = "bar", rows, formatValue }: Props) {
  const { t, i18n } = useTranslation()
  const spec = vizInputSchema.safeParse({
    chartType: kind,
    config: {
      title,
      group: rows.some((row) => row.group !== undefined),
      data: rows.flatMap(({ label, value, group }) =>
        value !== null && Number.isFinite(value) && value >= 0
          ? [{ category: label, value, group }]
          : []
      ),
    },
  })
  if (!spec.success || spec.data.chartType !== "bar") return null

  const { config } = spec.data
  const categories = new Map<string, Map<string | undefined, number>>()
  const series = new Set<string | undefined>()
  for (const { label, group } of rows) {
    if (!categories.has(label)) categories.set(label, new Map())
    series.add(group)
  }
  let maximum = 0
  for (const { category, value, group } of config.data) {
    categories.get(category)?.set(group, value)
    maximum = Math.max(maximum, value)
  }
  const format =
    formatValue ??
    new Intl.NumberFormat(i18n.language, { maximumSignificantDigits: 17 })
      .format

  return (
    <figure
      data-testid="window-chart"
      className="min-w-0 space-y-3 rounded-lg border px-3 py-2.5 text-xs [overflow-wrap:anywhere]"
    >
      <figcaption className="font-medium">{config.title}</figcaption>
      {Array.from(categories, ([category, values], rowIndex) => (
        <div key={category} className="space-y-1.5">
          {config.group && <bdi className="font-medium">{category}</bdi>}
          {Array.from(series, (group, index) => {
            const value = values.get(group)
            return (
              <div key={index} className="space-y-1">
                <dl className="flex flex-wrap items-baseline justify-between gap-x-2">
                  <dt className="min-w-0 text-muted-foreground">
                    <bdi>{group ?? category}</bdi>
                  </dt>
                  <dd className="ml-auto min-w-0 text-right font-medium tabular-nums">
                    {value === undefined
                      ? t("common.noData")
                      : format(value, category)}
                  </dd>
                </dl>
                {value !== undefined && (
                  <svg
                    aria-hidden="true"
                    className="block h-1.5 w-full rounded-full bg-muted"
                  >
                    <rect
                      width={`${maximum ? (value / maximum) * 100 : 0}%`}
                      height="100%"
                      rx="3"
                      className={
                        config.group
                          ? index
                            ? "fill-chart-2"
                            : "fill-chart-1"
                          : rowIndex === 0
                            ? "fill-muted-foreground"
                            : "fill-chart-1"
                      }
                    />
                  </svg>
                )}
              </div>
            )
          })}
        </div>
      ))}
    </figure>
  )
}
