import { useTranslation } from "react-i18next"
import { Badge } from "@/components/ui/badge"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
} from "@/components/ui/card"
import type { HistoryOrigin, ImportReadiness, MemoryHeadroom } from "./types"
import { ImportIssues } from "./feedback"

import { formatBytes, readinessBlockers } from "./readiness"

function MemoryUsage({ memory }: { memory: MemoryHeadroom }) {
  const { t, i18n } = useTranslation()
  if (memory.available_bytes === null || memory.limit_bytes === null) {
    return <>{t("telemetryImport.unknown")}</>
  }
  return t("telemetryImport.memoryAvailable", {
    available: formatBytes(memory.available_bytes, i18n.language),
    limit: formatBytes(memory.limit_bytes, i18n.language),
  })
}

export function HistoryOriginInfo({ history }: { history?: HistoryOrigin }) {
  const { t, i18n } = useTranslation()
  const number = Intl.NumberFormat(i18n.language)
  return (
    <div className="space-y-2 rounded-md border bg-muted/30 p-4 text-sm">
      <h3 className="font-medium">{t("telemetryImport.historyTitle")}</h3>
      {history && (
        <dl className="grid gap-2 sm:grid-cols-2">
          <div>
            <dt className="font-mono text-xs wrap-anywhere">
              AIVISION_NATIVE_TRACE_HISTORY_START
            </dt>
            <dd className="font-mono text-xs wrap-anywhere">
              {history.start ?? t("telemetryImport.unknown")}
            </dd>
          </div>
          <div>
            <dt>{t("telemetryImport.historyCapacity")}</dt>
            <dd>
              {t("telemetryImport.historyWindowCount", {
                required:
                  history.required_windows === null
                    ? t("telemetryImport.unknown")
                    : number.format(history.required_windows),
                max: number.format(history.max_windows),
              })}
            </dd>
          </div>
        </dl>
      )}
      <p className="text-muted-foreground">
        {t("telemetryImport.historyOperator")}
      </p>
      <p className="font-medium">{t("telemetryImport.historyIrreversible")}</p>
    </div>
  )
}

export function DeploymentReadiness({
  readiness,
  source,
}: {
  readiness: ImportReadiness
  source: string
}) {
  const { t, i18n } = useTranslation()
  const number = Intl.NumberFormat(i18n.language)
  const blockers = readinessBlockers(readiness, source)
  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-heading text-base font-medium">
            {t("telemetryImport.readiness.title")}
          </h2>
          <Badge variant={readiness.enabled ? "secondary" : "outline"}>
            {t(
              readiness.enabled
                ? "telemetryImport.readiness.enabled"
                : "telemetryImport.readiness.disabled"
            )}
          </Badge>
        </div>
        <CardDescription>
          {t("telemetryImport.readiness.description")}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <ImportIssues kind="blocking" keys={blockers} />
        <dl className="grid gap-4 text-sm sm:grid-cols-2">
          <div>
            <dt className="text-muted-foreground">
              {t("telemetryImport.readiness.sources")}
            </dt>
            <dd className="wrap-anywhere">
              {readiness.supported_sources.length
                ? readiness.supported_sources
                    .map(
                      (value) =>
                        `${value} (${readiness.supported_api_generations[value]?.join(", ") || "—"})`
                    )
                    .join(", ")
                : t("telemetryImport.unknown")}
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">
              {t("telemetryImport.readiness.worker")}
            </dt>
            <dd>
              {t("telemetryImport.readiness.workerValue", {
                mode: readiness.worker_mode,
                replicas: number.format(readiness.backend_replicas),
              })}
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">
              {t("telemetryImport.readiness.wakePath")}
            </dt>
            <dd className="wrap-anywhere">
              {t(
                readiness.wake_path_writable
                  ? "telemetryImport.readiness.writable"
                  : "telemetryImport.readiness.unwritable"
              )}
              {" · "}
              <code className="text-xs">{readiness.wake_path}</code>
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">
              {t("telemetryImport.readiness.memory")}
            </dt>
            <dd>
              <MemoryUsage memory={readiness.memory_headroom} />
            </dd>
          </div>
          <div className="sm:col-span-2">
            <dt className="text-muted-foreground">
              {t("telemetryImport.readiness.limits")}
            </dt>
            <dd>
              {t("telemetryImport.readiness.limitValue", {
                days: number.format(readiness.job_limits.max_window_days),
                traces: number.format(readiness.job_limits.max_traces),
                rps: number.format(readiness.job_limits.write_rate_limit_rps),
                jobs: number.format(readiness.job_limits.max_running),
              })}
            </dd>
          </div>
        </dl>
        {readiness.memory_headroom.pressure && (
          <ImportIssues kind="warning" keys={["memory_pressure"]} />
        )}
        <HistoryOriginInfo history={readiness.history_origin} />
      </CardContent>
    </Card>
  )
}
