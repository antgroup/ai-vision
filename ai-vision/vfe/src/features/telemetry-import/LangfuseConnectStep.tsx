import { useCallback, useEffect, useRef, useState } from "react"
import { useTranslation } from "react-i18next"

import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
} from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { telemetryImportApi } from "./api"
import { ImportRequestError } from "./feedback"
import type {
  ConnectionResult,
  ReusableDatasource,
  SourceConnection,
} from "./types"

export interface TestedSource {
  payload: SourceConnection
  project: string
}

export const importSelectClass =
  "h-9 w-full min-w-0 rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"

export function LangfuseConnectStep({
  spaceId,
  sources,
  rate,
  onRateChange,
  onTested,
}: {
  spaceId: string
  sources: ReusableDatasource[]
  rate: string
  onRateChange: (rate: string) => void
  onTested: (source: TestedSource | null) => void
}) {
  const { t, i18n } = useTranslation()
  const [preferredMode, setMode] = useState<"reuse" | "manual">()
  const [preferredSourceId, setSourceId] = useState<number>()
  const sourceId =
    sources.find((source) => source.id === preferredSourceId)?.id ??
    sources[0]?.id
  const mode = sourceId === undefined ? "manual" : (preferredMode ?? "reuse")
  const selection = mode === "reuse" ? sourceId : "manual"
  const [host, setHost] = useState("")
  const [publicKey, setPublicKey] = useState("")
  const [secretKey, setSecretKey] = useState("")
  const [connection, setConnection] = useState<{
    result: ConnectionResult
    payload: SourceConnection
  }>()
  const [project, setProject] = useState("")
  const [error, setError] = useState<unknown>()
  const [testing, setTesting] = useState(false)
  const request = useRef<AbortController | null>(null)

  useEffect(() => () => request.current?.abort(), [])

  const reset = useCallback(() => {
    request.current?.abort()
    request.current = null
    setTesting(false)
    setConnection(undefined)
    setProject("")
    setError(undefined)
    onTested(null)
  }, [onTested])

  const previousSelection = useRef(selection)
  useEffect(() => {
    if (previousSelection.current === selection) return
    previousSelection.current = selection
    reset()
  }, [reset, selection])

  const canTest =
    mode === "reuse"
      ? sourceId !== undefined
      : !!(host.trim() && publicKey && secretKey)
  const testConnection = async () => {
    reset()
    const controller = new AbortController()
    request.current = controller
    setTesting(true)
    const payload: SourceConnection =
      mode === "reuse"
        ? {
            source_type: "langfuse",
            use_space_datasource: true,
            source_datasource_id: sourceId,
          }
        : {
            source_type: "langfuse",
            host: host.trim(),
            public_key: publicKey,
            secret_key: secretKey,
          }
    try {
      const result = await telemetryImportApi.testConnection(
        spaceId,
        payload,
        controller.signal
      )
      if (controller.signal.aborted) return
      setConnection({ result, payload })
      if (result.projects.length === 1) {
        const id = result.projects[0].id
        setProject(id)
        onTested({ payload, project: id })
      }
    } catch (error) {
      if (!controller.signal.aborted) setError(error)
    } finally {
      if (!controller.signal.aborted) setTesting(false)
    }
  }

  const result = connection?.result
  return (
    <Card>
      <CardHeader>
        <h2 className="font-heading text-base font-medium">
          {t("telemetryImport.connect.title")}
        </h2>
        <CardDescription>
          {t("telemetryImport.connect.version")}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {sources.length > 0 && (
          <fieldset className="flex flex-wrap gap-x-6 gap-y-2">
            <legend className="mb-2 text-sm font-medium">
              {t("telemetryImport.connect.method")}
            </legend>
            {(["reuse", "manual"] as const).map((choice) => (
              <label key={choice} className="flex items-center gap-2 text-sm">
                <input
                  type="radio"
                  name="import-source-credentials"
                  checked={mode === choice}
                  onChange={() => {
                    reset()
                    setMode(choice)
                    setPublicKey("")
                    setSecretKey("")
                  }}
                />
                {t(`telemetryImport.connect.${choice}`)}
              </label>
            ))}
          </fieldset>
        )}
        {mode === "reuse" ? (
          <label className="grid max-w-lg gap-2 text-sm font-medium">
            {t("telemetryImport.connect.savedSource")}
            <select
              className={importSelectClass}
              value={sourceId ?? ""}
              onChange={(event) => {
                reset()
                setSourceId(Number(event.target.value))
              }}
            >
              {sources.map((source) => (
                <option key={source.id} value={source.id}>
                  {[
                    source.name || `#${source.id}`,
                    source.host,
                    source.is_default
                      ? t("telemetryImport.connect.defaultSource")
                      : "",
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-2 sm:col-span-2">
              <label
                className="block text-sm font-medium"
                htmlFor="import-langfuse-host"
              >
                {t("telemetryImport.connect.host")}
              </label>
              <Input
                id="import-langfuse-host"
                type="url"
                placeholder="https://langfuse.example"
                autoComplete="off"
                value={host}
                maxLength={512}
                onChange={(event) => {
                  reset()
                  setHost(event.target.value)
                }}
              />
            </div>
            <div className="space-y-2">
              <label
                className="block text-sm font-medium"
                htmlFor="import-langfuse-public"
              >
                {t("telemetryImport.connect.publicKey")}
              </label>
              <Input
                id="import-langfuse-public"
                autoComplete="off"
                value={publicKey}
                maxLength={512}
                onChange={(event) => {
                  reset()
                  setPublicKey(event.target.value)
                }}
              />
            </div>
            <div className="space-y-2">
              <label
                className="block text-sm font-medium"
                htmlFor="import-langfuse-secret"
              >
                {t("telemetryImport.connect.secretKey")}
              </label>
              <Input
                id="import-langfuse-secret"
                type="password"
                autoComplete="off"
                value={secretKey}
                maxLength={512}
                onChange={(event) => {
                  reset()
                  setSecretKey(event.target.value)
                }}
              />
            </div>
          </div>
        )}
        <details className="text-sm">
          <summary className="w-fit cursor-pointer">
            {t("telemetryImport.connect.advanced")}
          </summary>
          <div className="mt-2 max-w-xs space-y-2">
            <label
              className="block text-sm font-medium"
              htmlFor="import-langfuse-rate"
            >
              {t("telemetryImport.connect.rate")}
            </label>
            <Input
              id="import-langfuse-rate"
              type="number"
              step="any"
              min={0.1}
              value={rate}
              onChange={(event) => onRateChange(event.target.value)}
            />
          </div>
        </details>
        <Button
          type="button"
          variant="outline"
          disabled={!canTest || testing}
          onClick={() => void testConnection()}
        >
          {t(
            testing
              ? "telemetryImport.connect.testing"
              : "telemetryImport.connect.test"
          )}
        </Button>
        {!!error && <ImportRequestError error={error} />}
        {result && (
          <div
            className="space-y-3 rounded-md border bg-muted/30 p-4 text-sm"
            aria-live="polite"
          >
            <p className="font-medium">
              {t(
                result.projects.length
                  ? "telemetryImport.connect.connected"
                  : "telemetryImport.connect.noProjects"
              )}
            </p>
            <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              {(
                [
                  ["origin", result.canonical_origin],
                  ["generation", result.api_generation],
                  [
                    "scoresGeneration",
                    result.scores_api_generation ??
                      t("telemetryImport.unknown"),
                  ],
                  [
                    "latency",
                    t("telemetryImport.connect.latencyValue", {
                      value: Intl.NumberFormat(i18n.language, {
                        maximumFractionDigits: 2,
                      }).format(result.rtt_ms),
                    }),
                  ],
                ] as const
              ).map(([label, value]) => (
                <div className="wrap-anywhere" key={label}>
                  <dt className="text-muted-foreground">
                    {t(`telemetryImport.connect.${label}`)}
                  </dt>
                  <dd>{value}</dd>
                </div>
              ))}
            </dl>
            {result.projects.length > 0 && (
              <label className="grid max-w-lg gap-2 font-medium">
                {t("telemetryImport.connect.project")}
                <select
                  className={importSelectClass}
                  value={project}
                  onChange={(event) => {
                    const id = event.target.value
                    setProject(id)
                    onTested(
                      id && connection
                        ? { payload: connection.payload, project: id }
                        : null
                    )
                  }}
                >
                  {!project && (
                    <option value="">
                      {t("telemetryImport.connect.selectProject")}
                    </option>
                  )}
                  {result.projects.map((project) => (
                    <option key={project.id} value={project.id}>
                      {project.name || project.id}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  )
}
