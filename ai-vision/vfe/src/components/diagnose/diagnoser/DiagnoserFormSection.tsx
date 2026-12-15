import { useTranslation } from "react-i18next"
import { Check, CircleHelp, TriangleAlert } from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip"

interface DiagnoserFormSectionProps {
  title: string
  help?: React.ReactNode
  headingExtra?: React.ReactNode
  actions?: React.ReactNode
  status?: string
  statusTone?: "success" | "warning"
  children?: React.ReactNode
}

/** Matches the demo's unnumbered section rhythm inside the diagnoser drawer. */
export function DiagnoserFormSection({
  title,
  help,
  headingExtra,
  actions,
  status,
  statusTone = "success",
  children,
}: DiagnoserFormSectionProps) {
  const { t } = useTranslation()
  const StatusIcon = statusTone === "warning" ? TriangleAlert : Check
  return (
    <section aria-label={title} className="flex min-w-0 flex-col gap-4">
      <div className="flex min-h-6 flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-0.5">
          <h3 className="text-sm font-medium text-foreground">{title}</h3>
          {help ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  className="size-4 p-0 text-muted-foreground hover:bg-transparent hover:text-foreground"
                  aria-label={t("diagnose.diagnoser.form.sectionHelp", {
                    title,
                  })}
                >
                  <CircleHelp className="size-3.5" />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="top" className="max-w-xs">
                {help}
              </TooltipContent>
            </Tooltip>
          ) : null}
          {headingExtra}
        </div>
        {actions}
        {status ? (
          <span
            role="status"
            className={`flex items-center gap-1 text-xs ${
              statusTone === "warning"
                ? "text-[var(--color-warning)]"
                : "text-[var(--color-success)]"
            }`}
          >
            <StatusIcon className="size-3.5 shrink-0" />
            {status}
          </span>
        ) : null}
      </div>
      {children && (
        <div className="flex min-w-0 flex-col gap-5">{children}</div>
      )}
    </section>
  )
}
