import { vizInputSchema } from "@antv/ava/browser"
import { ChartFrame } from "./ChartFrame"
import { useTranslation } from "react-i18next"

type Props = {
  title: string
  rows: readonly { label: string; value: number | null; group?: string }[]
  formatValue?: (value: number, label: string) => string
}

// Keep missing cells in the layout. AVA bars accept measured values only.
// Render the normalized spec locally instead of embedding viz()'s CDN HTML.
export function ComparisonBarChart({ title, rows, formatValue }: Props) {
  const { t, i18n } = useTranslation()
  const spec = vizInputSchema.safeParse({
    chartType: "bar",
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
  for (const { category, value, group } of config.data) {
    categories.get(category)?.set(group, value)
  }
  const format =
    formatValue ??
    new Intl.NumberFormat(i18n.language, { maximumSignificantDigits: 17 })
      .format

  // Grouped rows can include private model names. Match the numbered list
  // below the chart and keep names out of the renderer.
  const data = Array.from(categories, ([name, values], i) => {
    const category = config.group || /[<>&]/.test(name) ? String(i + 1) : name
    return Array.from(series).flatMap((group) => {
      const value = values.get(group)
      return value === undefined ? [] : [{ category, value, group }]
    })
  }).flat()
  return (
    <ChartFrame
      testId="window-chart"
      title={title}
      config={{ type: "bar", group: config.group, data, label: false }}
    >
      {Array.from(categories, ([category, values]) => (
        <div key={category} className="space-y-1.5">
          {config.group && <bdi>{category}</bdi>}
          {Array.from(series, (group, index) => {
            const value = values.get(group)
            return (
              <div key={index} className="space-y-1">
                <dl className="flex flex-wrap items-baseline justify-between gap-x-2">
                  <dt className="min-w-0 text-muted-foreground">
                    <bdi>{group ?? category}</bdi>
                  </dt>
                  <dd className="ml-auto min-w-0 text-right tabular-nums">
                    {value === undefined
                      ? t("common.noData")
                      : format(value, category)}
                  </dd>
                </dl>
              </div>
            )
          })}
        </div>
      ))}
    </ChartFrame>
  )
}
