import { ChevronRight } from "lucide-react"
import { useTranslation } from "react-i18next"
import { cn } from "@/lib/utils"
import type { Preview, SavedTrace } from "./api"

export function OutcomeDetails({
  outcome,
  showQuestion = false,
}: {
  outcome: Preview["outcome"] | SavedTrace
  showQuestion?: boolean
}) {
  const { t } = useTranslation()
  const failed = outcome.status === "failed"
  return (
    <div className="min-w-0 space-y-4 text-sm leading-relaxed [overflow-wrap:anywhere]">
      <dl className="space-y-4">
        {showQuestion && (
          <div>
            <dt className="mb-1 text-xs text-muted-foreground">
              {t("pcOutcome.question")}
            </dt>
            <dd className="font-medium whitespace-pre-wrap">
              {outcome.objective}
            </dd>
          </div>
        )}
        <div>
          <dt className="mb-1 text-xs text-muted-foreground">
            {t("pcOutcome.reply")}
          </dt>
          <dd className="whitespace-pre-wrap">{outcome.summary}</dd>
        </div>
        <div className="flex items-center gap-2 text-xs">
          <dt className="text-muted-foreground">{t("pcOutcome.status")}</dt>
          <dd
            className={cn(
              "rounded-md px-2 py-0.5",
              failed
                ? "bg-destructive/10 text-destructive"
                : "bg-muted text-muted-foreground"
            )}
          >
            {t(failed ? "pcOutcome.failed" : "pcOutcome.unknown")}
          </dd>
        </div>
      </dl>
      {outcome.observations.length > 0 && (
        <details className="group/evidence">
          <summary className="flex w-fit cursor-pointer list-none items-center gap-1.5 rounded-sm text-xs font-medium text-muted-foreground hover:text-foreground">
            <ChevronRight
              className="size-3.5 transition-transform group-open/evidence:rotate-90"
              aria-hidden
            />
            {t("pcOutcome.observations")}
            <span className="tabular-nums">{outcome.observations.length}</span>
          </summary>
          <ul className="mt-3 ml-1.5 space-y-2 border-l pl-4 text-xs leading-relaxed text-muted-foreground">
            {outcome.observations.map((line, i) => (
              <li key={i} className="whitespace-pre-wrap">
                {typeof line === "string" ? line : line.text}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  )
}
