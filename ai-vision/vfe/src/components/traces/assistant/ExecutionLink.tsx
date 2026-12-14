import { useEffect, useState } from "react"
import { useTranslation } from "react-i18next"
import { Activity } from "lucide-react"
import { useExecutionPanel } from "./observability/panel"
import type { TraceReceipt } from "./execution"

export function ExecutionLink({ receipt }: { receipt: TraceReceipt }) {
  const { t } = useTranslation()
  const [recorded, setRecorded] = useState<boolean>()
  const panel = useExecutionPanel()
  useEffect(() => {
    let current = true
    void receipt.recorded.then((ok) => {
      if (current) setRecorded(ok)
    })
    return () => {
      current = false
    }
  }, [receipt])

  if (!panel || recorded === undefined) return null
  if (!recorded)
    return (
      <p className="text-xs text-muted-foreground" role="status">
        {t("assistantTraces.missed")}
      </p>
    )
  return (
    <button
      type="button"
      data-testid="assistant-view-trace"
      onClick={() => panel.open(receipt.traceId)}
      className="flex min-h-7 items-center gap-1 text-xs text-muted-foreground hover:text-foreground hover:underline"
    >
      <Activity className="size-3.5" aria-hidden="true" />
      {t("assistantTraces.openTrace")}
    </button>
  )
}
