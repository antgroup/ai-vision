import { useTranslation } from "react-i18next"
import type { TaskUsageField, TaskUsageSummary } from "./types"

const FIELDS: TaskUsageField[] = [
  "input_tokens",
  "output_tokens",
  "total_tokens",
]

/** Known zero stays 0; a missing measurement stays unknown with its known subtotal. */
export function TaskUsageSummaryView({
  summary,
}: {
  summary?: TaskUsageSummary | null
}) {
  const { t } = useTranslation()
  const label = (key: string) => t(`diagnose.job.task.usage.${key}`)
  if (!summary || (!summary.final && summary.attempted_requests === 0))
    return (
      <p className="text-xs text-muted-foreground" data-task-usage="unknown">
        {label("unknown")}
      </p>
    )
  if (summary.attempted_requests === 0)
    return (
      <p className="text-xs text-muted-foreground" data-task-usage="none">
        {label("noCalls")}
      </p>
    )
  return (
    <section className="space-y-2 rounded-lg border p-3 text-xs">
      <h3 className="text-sm font-medium">{label("title")}</h3>
      <dl className="flex flex-wrap gap-x-5 gap-y-2 tabular-nums">
        <div>
          <dt className="text-muted-foreground">{label("attempted")}</dt>
          <dd>{summary.attempted_requests}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">{label("requestErrors")}</dt>
          <dd>{summary.request_error_attempts}</dd>
        </div>
        {FIELDS.map((field) => (
          <div key={field}>
            <dt className="text-muted-foreground">{label(field)}</dt>
            <dd data-task-usage-field={field}>
              {summary[field] === null ? label("unknownValue") : summary[field]}
              {summary[field] === null &&
              summary.usage_known_attempts[field] > 0 ? (
                <span>
                  {" "}
                  · {label("partial")}: {summary.known_token_totals[field]} (
                  {summary.usage_known_attempts[field]}/
                  {summary.attempted_requests})
                </span>
              ) : null}
            </dd>
          </div>
        ))}
      </dl>
      {!summary.final ? (
        <p className="text-muted-foreground">{label("notFinal")}</p>
      ) : null}
    </section>
  )
}
