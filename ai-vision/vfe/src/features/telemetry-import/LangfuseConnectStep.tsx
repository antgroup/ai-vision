import { useCallback, useEffect, useRef, useState } from "react"
import { useTranslation } from "react-i18next"

import { Button } from "@/components/ui/button"
import { ArrowRight, ChevronDown, CircleCheck } from "lucide-react"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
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
  name?: string
}

export function LangfuseConnectStep({
  spaceId,
  sources,
  rate,
  onRateChange,
  onTested,
  onNext,
}: {
  spaceId: string
  sources: ReusableDatasource[]
  rate: string
  onRateChange: (rate: string) => void
  onNext: () => void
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
  const [advancedOpen, setAdvancedOpen] = useState(false)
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
        onTested({ payload, project: id, name: result.projects[0].name })
      }
    } catch (error) {
      if (!controller.signal.aborted) setError(error)
    } finally {
      if (!controller.signal.aborted) setTesting(false)
    }
  }

  const result = connection?.result
  const parsedRate = Number(rate)
  const rateValid =
    rate.trim() !== "" && Number.isFinite(parsedRate) && parsedRate >= 0.1
  return (
    <div className="space-y-5">
      {sources.length > 0 && (
        <Tabs
          value={mode}
          onValueChange={(value) => {
            reset()
            setMode(value === "manual" ? "manual" : "reuse")
            setPublicKey("")
            setSecretKey("")
          }}
        >
          <TabsList aria-label={t("telemetryImport.connect.method")}>
            <TabsTrigger value="reuse">
              {t("telemetryImport.flow.reuse")}
            </TabsTrigger>
            <TabsTrigger value="manual">
              {t("telemetryImport.flow.manual")}
            </TabsTrigger>
          </TabsList>
        </Tabs>
      )}
      {mode === "reuse" ? (
        <Select
          value={String(sourceId)}
          onValueChange={(id) => {
            reset()
            setSourceId(Number(id))
          }}
        >
          <SelectTrigger
            className="w-full"
            aria-label={t("telemetryImport.connect.savedSource")}
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <>
              {sources.map((source) => (
                <SelectItem key={source.id} value={String(source.id)}>
                  <span className="truncate">
                    {source.name || "#" + source.id}
                    {source.host && (
                      <span className="ml-3 text-muted-foreground">
                        {source.host}
                      </span>
                    )}
                  </span>
                </SelectItem>
              ))}
            </>
          </SelectContent>
        </Select>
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

      {!!error && <ImportRequestError error={error} />}
      {result && (
        <div className="space-y-4" aria-live="polite">
          <details className="group">
            <summary className="flex w-fit cursor-pointer list-none items-center gap-1.5 text-sm [&::-webkit-details-marker]:hidden">
              <CircleCheck className="size-4 text-emerald-600 dark:text-emerald-400" />
              {t(
                result.projects.length
                  ? "telemetryImport.connect.connected"
                  : "telemetryImport.connect.noProjects"
              )}
              <span className="text-xs text-muted-foreground">
                {t("telemetryImport.connect.latencyValue", {
                  value: result.rtt_ms,
                })}
              </span>
              <ChevronDown className="size-3.5 group-open:rotate-180" />
            </summary>
            <div className="mt-2 rounded-xl bg-muted/50 p-3 text-xs">
              {" "}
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
            </div>
          </details>
          {result.projects.length > 0 && (
            <div className="grid gap-2">
              <label className="font-medium" htmlFor="langfuse-project">
                {t("telemetryImport.connect.project")}
              </label>
              <Select
                value={project}
                onValueChange={(id) => {
                  setProject(id)
                  onTested(
                    id && connection
                      ? {
                          payload: connection.payload,
                          project: id,
                          name: result.projects.find((p) => p.id === id)?.name,
                        }
                      : null
                  )
                }}
              >
                <SelectTrigger id="langfuse-project" className="w-full">
                  <SelectValue
                    placeholder={t("telemetryImport.connect.selectProject")}
                  />
                </SelectTrigger>
                <SelectContent>
                  {result.projects.map((p) => (
                    <SelectItem key={p.id} value={p.id}>
                      {p.name || p.id}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}
        </div>
      )}
      <div className="flex flex-wrap items-start justify-between gap-3 border-t pt-4">
        <details
          className="group min-w-0 text-sm"
          open={advancedOpen || !rateValid}
          onToggle={(event) => {
            const nextOpen = event.currentTarget.open
            if (!nextOpen && !rateValid) return
            setAdvancedOpen(nextOpen)
          }}
        >
          <summary
            onClick={(event) => {
              event.preventDefault()
              if (!rateValid) {
                setAdvancedOpen(true)
                return
              }
              setAdvancedOpen((open) => !open)
            }}
            className="flex h-9 w-fit cursor-pointer list-none items-center gap-1 text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden"
          >
            {t("telemetryImport.connect.advanced")}
            <ChevronDown className="size-3.5 group-open:rotate-180" />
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
              aria-invalid={!rateValid || undefined}
              aria-describedby={
                !rateValid ? "import-langfuse-rate-error" : undefined
              }
              onChange={(event) => {
                setAdvancedOpen(true)
                onRateChange(event.target.value)
              }}
            />
            {!rateValid && (
              <p
                id="import-langfuse-rate-error"
                role="alert"
                className="text-xs text-destructive"
              >
                {t("telemetryImport.issues.invalid_rate_limit")}
              </p>
            )}
          </div>
        </details>
        <div className="ml-auto flex flex-wrap justify-end gap-2">
          <Button
            variant={result?.projects.length ? "outline" : "default"}
            disabled={!canTest || testing}
            onClick={() => void testConnection()}
          >
            {t(
              testing
                ? "telemetryImport.connect.testing"
                : result?.projects.length
                  ? "telemetryImport.flow.retest"
                  : "telemetryImport.connect.test"
            )}
          </Button>
          {!!result?.projects.length && (
            <Button
              disabled={!project || !rateValid}
              onClick={() => {
                if (project && rateValid) onNext()
              }}
            >
              {t("telemetryImport.flow.next")}
              <ArrowRight data-icon="inline-end" />
            </Button>
          )}
        </div>
      </div>
    </div>
  )
}
