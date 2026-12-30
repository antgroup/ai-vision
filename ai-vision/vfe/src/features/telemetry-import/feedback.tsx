import { useTranslation } from "react-i18next"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { TriangleAlert } from "lucide-react"
import {
  normalizeTelemetryImportErrorKey,
  parseTelemetryImportError,
} from "./api"
import { importErrorKeys, importWarningKeys } from "./types"

export function ImportIssues({
  keys,
  kind,
}: {
  keys: string[]
  kind: "blocking" | "warning"
}) {
  const { t } = useTranslation()
  if (!keys.length) return null
  const normalized = [...new Set(keys.map(normalizeTelemetryImportErrorKey))]
  return (
    <Alert variant={kind === "blocking" ? "destructive" : "default"}>
      <TriangleAlert aria-hidden="true" />
      <AlertTitle>{t(`telemetryImport.${kind}`)}</AlertTitle>
      <AlertDescription>
        <ul className="list-disc space-y-1 ps-4">
          {normalized.map((key) => {
            const known =
              kind === "blocking"
                ? importErrorKeys.some((value) => value === key)
                : importWarningKeys.some((value) => value === key)
            return (
              <li key={key ?? ""}>
                {known
                  ? t(`telemetryImport.issues.${key}`)
                  : key
                    ? t("telemetryImport.issues.unknownCode", { code: key })
                    : t("telemetryImport.requestFailed")}
              </li>
            )
          })}
        </ul>
      </AlertDescription>
    </Alert>
  )
}

export function ImportRequestError({ error }: { error: unknown }) {
  const { key, blockers } = parseTelemetryImportError(error)
  const hasPreflightDetails =
    key === "telemetry_import_preflight_blocked" && blockers.length > 0
  const keys = key && !hasPreflightDetails ? [key, ...blockers] : blockers
  return <ImportIssues kind="blocking" keys={keys.length ? keys : [""]} />
}
