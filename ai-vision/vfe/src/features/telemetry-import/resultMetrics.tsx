import { ChevronRight } from "lucide-react"
import { useId, type ReactNode } from "react"
import { useTranslation } from "react-i18next"

import { cn } from "@/lib/utils"

import { nonSuccessDeliveryStates } from "./types"

const deliveryCore = [
  "verified",
  "already_present",
  "accepted_unverified",
  "pending",
]
const deliveryPendingKeys = ["discovered", "pending_dispatch"]
const completenessExceptions = [
  "missing_parent",
  "missing_parent_outside_window",
  "possibly_truncated",
  "trace_without_observations",
  "bounded_unverified",
]

const metricStyles = {
  default: { label: "text-muted-foreground", value: "font-medium" },
  muted: { label: "text-muted-foreground", value: "text-muted-foreground" },
  exception: { label: "font-medium text-foreground", value: "font-semibold" },
  failure: {
    label: "font-medium text-foreground",
    value: "font-semibold text-destructive",
  },
}
type MetricEntry = readonly [string, ReactNode, (keyof typeof metricStyles)?]

export function ImportMetrics({
  entries,
  alignCounts = false,
}: {
  entries: readonly MetricEntry[]
  alignCounts?: boolean
}) {
  return (
    <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2 lg:grid-cols-3">
      {entries.map(([label, value, tone = "default"]) => (
        <div
          key={label}
          className={cn(
            "flex min-w-0 justify-between gap-x-2 gap-y-1 text-sm wrap-anywhere",
            !alignCounts && "flex-wrap"
          )}
        >
          <dt className={metricStyles[tone].label}>{label}</dt>
          <dd
            className={cn(
              "tabular-nums",
              metricStyles[tone].value,
              alignCounts && "shrink-0"
            )}
          >
            {value}
          </dd>
        </div>
      ))}
    </dl>
  )
}

function BreakdownSection({
  kind,
  counts,
  coreKeys,
  exceptionKeys,
}: {
  kind: "delivery" | "completeness"
  counts: Record<string, number>
  coreKeys: readonly string[]
  exceptionKeys: readonly string[]
}) {
  const { t, i18n } = useTranslation()
  const id = useId()
  const number = new Intl.NumberFormat(i18n.language)
  const labelFor = (key: string) => t(`telemetryImport.results.${kind}.${key}`)
  const visible = coreKeys.map<MetricEntry>((key) => {
    const count = counts[key] ?? 0
    return [
      labelFor(key),
      number.format(count),
      count === 0 ? "muted" : "default",
    ]
  })
  const zeros: MetricEntry[] = []
  const exceptionTone = kind === "delivery" ? "failure" : "exception"
  for (const key of exceptionKeys) {
    const count = counts[key] ?? 0
    if (count === 0) zeros.push([labelFor(key), number.format(count), "muted"])
    else visible.push([labelFor(key), number.format(count), exceptionTone])
  }
  const knownKeys = new Set([
    ...coreKeys,
    ...exceptionKeys,
    ...(kind === "delivery" ? deliveryPendingKeys : []),
  ])
  for (const [key, count] of Object.entries(counts)) {
    if (count > 0 && !knownKeys.has(key)) {
      visible.push([
        t(`telemetryImport.results.${kind}.${key}`, { defaultValue: key }),
        number.format(count),
        exceptionTone,
      ])
    }
  }

  return (
    <section aria-labelledby={id} className="space-y-2">
      <h3 id={id} className="text-sm font-medium">
        {t(`telemetryImport.results.${kind}Title`)}
      </h3>
      <ImportMetrics entries={visible} alignCounts />
      {zeros.length > 0 && (
        <details className="group/zeros space-y-2">
          <summary className="flex w-fit cursor-pointer list-none items-center gap-1.5 rounded-sm py-1 text-xs text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
            <ChevronRight
              className="size-4 shrink-0 group-open/zeros:rotate-90"
              aria-hidden="true"
            />
            {t("telemetryImport.results.zeroCount", { count: zeros.length })}
          </summary>
          <ImportMetrics entries={zeros} alignCounts />
        </details>
      )}
    </section>
  )
}

export function ImportBreakdowns({
  delivery,
  completeness,
}: {
  delivery: Record<string, number>
  completeness: Record<string, number>
}) {
  const pending = deliveryPendingKeys.reduce(
    (count, key) => count + (delivery[key] ?? 0),
    delivery.pending ?? 0
  )
  return (
    <div className="grid gap-5">
      <BreakdownSection
        kind="delivery"
        counts={{ ...delivery, pending }}
        coreKeys={deliveryCore}
        exceptionKeys={nonSuccessDeliveryStates}
      />
      <BreakdownSection
        kind="completeness"
        counts={completeness}
        coreKeys={["complete"]}
        exceptionKeys={completenessExceptions}
      />
    </div>
  )
}
