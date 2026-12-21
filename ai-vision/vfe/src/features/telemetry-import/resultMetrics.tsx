import { useId, type ReactNode } from "react"
import { useTranslation } from "react-i18next"

import { nonSuccessDeliveryStates } from "./types"

const deliveryKeys = [
  "verified",
  "already_present",
  "accepted_unverified",
  "pending",
  ...nonSuccessDeliveryStates,
]
const completenessKeys = [
  "complete",
  "missing_parent",
  "missing_parent_outside_window",
  "possibly_truncated",
  "trace_without_observations",
  "bounded_unverified",
]

export function ImportMetrics({
  entries,
}: {
  entries: ReadonlyArray<readonly [string, ReactNode]>
}) {
  return (
    <dl className="grid gap-x-4 gap-y-2 text-sm sm:grid-cols-2 lg:grid-cols-3">
      {entries.map(([label, value]) => (
        <div key={label} className="min-w-0 wrap-anywhere">
          <dt className="text-muted-foreground">{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  )
}

export function ImportBreakdowns({
  delivery,
  completeness,
}: {
  delivery: Record<string, number>
  completeness: Record<string, number>
}) {
  const { t, i18n } = useTranslation()
  const id = useId()
  const number = new Intl.NumberFormat(i18n.language)
  const pending =
    (delivery.pending ?? 0) +
    (delivery.discovered ?? 0) +
    (delivery.pending_dispatch ?? 0)
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <section
        aria-labelledby={`${id}-delivery`}
        className="space-y-2 rounded-md border p-3"
      >
        <h3 id={`${id}-delivery`} className="text-sm font-medium">
          {t("telemetryImport.results.deliveryTitle")}
        </h3>
        <ImportMetrics
          entries={deliveryKeys.map((key) => [
            t(`telemetryImport.results.delivery.${key}`),
            number.format(key === "pending" ? pending : (delivery[key] ?? 0)),
          ])}
        />
      </section>
      <section
        aria-labelledby={`${id}-source`}
        className="space-y-2 rounded-md border p-3"
      >
        <h3 id={`${id}-source`} className="text-sm font-medium">
          {t("telemetryImport.results.completenessTitle")}
        </h3>
        <ImportMetrics
          entries={completenessKeys.map((key) => [
            t(`telemetryImport.results.completeness.${key}`),
            number.format(completeness[key] ?? 0),
          ])}
        />
      </section>
    </div>
  )
}
