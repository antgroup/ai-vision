import { Info } from "lucide-react"
import { useTranslation } from "react-i18next"
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover"
import { MODEL_ROW_LIMIT } from "./analysis"

export function ModelDisclosure() {
  const { t } = useTranslation()
  return (
    <div className="flex flex-wrap items-baseline justify-center gap-x-2 text-xs text-muted-foreground">
      <span>{t("traceAssistant.compose.sent")}</span>
      <Popover>
        <PopoverTrigger className="inline-flex min-h-6 items-center gap-1 rounded-sm font-medium text-foreground hover:underline focus-visible:outline-2 focus-visible:outline-ring">
          <Info aria-hidden="true" className="size-3.5" />
          {t("traceAssistant.compose.details")}
        </PopoverTrigger>
        <PopoverContent
          side="top"
          align="end"
          className="max-h-[var(--radix-popover-content-available-height)] w-[min(22rem,calc(100vw-2rem))] gap-2 overflow-y-auto text-sm"
          aria-label={t("traceAssistant.compose.details")}
        >
          <p className="font-medium">{t("traceAssistant.compose.included")}</p>
          <p className="leading-relaxed text-muted-foreground">
            {t("traceAssistant.disclosure", { limit: MODEL_ROW_LIMIT })}
          </p>
          <p className="border-t pt-2 text-xs text-muted-foreground">
            {t("assistantTraces.notice")}
          </p>
        </PopoverContent>
      </Popover>
    </div>
  )
}
