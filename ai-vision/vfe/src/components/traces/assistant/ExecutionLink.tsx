import { useEffect, useState } from "react"
import { useTranslation } from "react-i18next"
import { Activity, ThumbsDown, ThumbsUp } from "lucide-react"
import { Button } from "@/components/ui/button"
import { useExecutionPanel } from "./observability/panel"
import type { TraceReceipt } from "./execution"

export function ExecutionLink({
  receipt,
  rate = false,
}: {
  receipt: TraceReceipt
  rate?: boolean
}) {
  const { t } = useTranslation()
  const [recorded, setRecorded] = useState<boolean>()
  const panel = useExecutionPanel()
  const [pending, setPending] = useState(false)
  const [failed, setFailed] = useState(false)
  const { traceId } = receipt
  const helpful = panel?.ratings[traceId]

  useEffect(() => {
    let current = true
    void receipt.recorded.then((ok) => {
      if (current) setRecorded(ok)
    })
    return () => {
      current = false
    }
  }, [receipt])

  async function submit(value: boolean) {
    setPending(true)
    setFailed(false)
    try {
      await panel?.rate(traceId, helpful === value ? null : value)
    } catch {
      setFailed(true)
    } finally {
      setPending(false)
    }
  }

  if (!panel || recorded === undefined) return null
  if (!recorded)
    return (
      <p className="text-xs text-muted-foreground" role="status">
        {t("assistantTraces.missed")}
      </p>
    )
  return (
    <div className="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
      <button
        type="button"
        data-testid="assistant-view-trace"
        disabled={pending}
        onClick={() => panel.open(traceId)}
        className="mr-auto inline-flex min-h-7 items-center gap-1 hover:text-foreground hover:underline"
      >
        <Activity className="size-3.5" aria-hidden="true" />
        {t("assistantTraces.openTrace")}
      </button>
      {rate &&
        [true, false].map((value) => {
          const Icon = value ? ThumbsUp : ThumbsDown
          const label = t(
            value
              ? "traceAssistant.saved.helpful"
              : "traceAssistant.saved.unhelpful"
          )
          return (
            <Button
              key={String(value)}
              type="button"
              size="icon-xs"
              variant="ghost"
              aria-label={label}
              title={label}
              aria-pressed={value === helpful}
              data-testid={
                value
                  ? "assistant-answer-helpful"
                  : "assistant-answer-unhelpful"
              }
              className="aria-pressed:bg-accent aria-pressed:text-chart-1"
              disabled={pending}
              onClick={() => void submit(value)}
            >
              <Icon aria-hidden="true" />
            </Button>
          )
        })}
      {failed && (
        <span className="w-full text-destructive" role="alert">
          {t("traceAssistant.saved.failed")}
        </span>
      )}
    </div>
  )
}
