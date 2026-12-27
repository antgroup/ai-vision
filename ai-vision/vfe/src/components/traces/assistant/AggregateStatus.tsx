import { useTranslation } from "react-i18next"
import {
  ChartColumn,
  CircleAlert,
  Coins,
  Inbox,
  RefreshCw,
  RotateCw,
} from "lucide-react"
import { Button } from "@/components/ui/button"
import { Empty, EmptyHeader, EmptyMedia } from "@/components/ui/empty"
import type { TraceReceipt } from "./execution"
import { ExecutionLink } from "./ExecutionLink"

// Share the same layout while loading the panel code and the actual data.
export function AggregateStatus({
  scope,
  state = "loading",
  onRetry,
  receipt,
}: {
  scope: "cost" | "window"
  state?: "loading" | "empty" | "error" | "refreshed"
  onRetry?: () => void
  receipt?: TraceReceipt
}) {
  const { t } = useTranslation()
  const loading = state === "loading"
  const failed = state === "error"
  const Icon = failed
    ? CircleAlert
    : state === "empty"
      ? Inbox
      : state === "refreshed"
        ? RefreshCw
        : scope === "cost"
          ? Coins
          : ChartColumn
  const message =
    state === "refreshed"
      ? "aggregate.refreshed"
      : scope === "window" && failed
        ? "window.unavailable"
        : scope + "." + state
  return (
    <Empty
      className={
        state === "empty"
          ? "gap-3 bg-muted/30 p-6"
          : "mx-auto min-h-full max-w-xl gap-3 px-4 py-8"
      }
    >
      <EmptyHeader className="gap-3">
        <EmptyMedia
          className={
            failed
              ? "rounded-full bg-destructive/10 p-3 text-destructive"
              : "relative rounded-full bg-chart-1/10 p-3 text-chart-1"
          }
        >
          <Icon aria-hidden="true" className="size-5" />
          {loading && (
            <span
              aria-hidden="true"
              className="absolute -inset-1 rounded-full border-2 border-chart-1/10 border-t-chart-1 motion-safe:animate-spin"
            />
          )}
        </EmptyMedia>
        <p
          role={failed ? "alert" : "status"}
          className="text-sm leading-relaxed font-medium"
        >
          {t("traceAssistant." + message)}
        </p>
      </EmptyHeader>
      {loading && (
        <p className="text-xs text-muted-foreground">
          {t("traceAssistant.aggregate.local")}
        </p>
      )}
      {onRetry && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid={scope + "-retry"}
          onClick={onRetry}
        >
          <RotateCw aria-hidden="true" />
          {t("common.retry")}
        </Button>
      )}
      {receipt && <ExecutionLink receipt={receipt} />}
    </Empty>
  )
}
