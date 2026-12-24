import { useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import { AlertDialogContent } from "@/components/dialogs/AlertDialogContent"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { mergePilotConfig, PilotMergeError, pilotSummary } from "./pilotMerge"
import type { PilotGuidePlatform } from "./pilotSetup"
import { useOnboardingCopy } from "./useOnboarding"

function preview(
  source: string,
  config: string,
  replace: boolean,
  http: boolean,
  captureEdited: boolean,
  selectedClient?: string
) {
  try {
    return {
      result: mergePilotConfig(
        source,
        config,
        replace,
        http,
        captureEdited,
        selectedClient
      ),
    }
  } catch (failure) {
    return {
      error: failure instanceof PilotMergeError ? failure.message : "invalid",
      affectedApp: failure instanceof PilotMergeError ? failure.app : undefined,
    }
  }
}

export function PilotLocalMerge({
  config,
  platform,
  appId,
  selectedClient,
  http,
  captureEdited,
  onSourceChange,
  children,
}: {
  config: string | null
  platform: PilotGuidePlatform
  appId: string
  selectedClient?: string
  http: boolean
  captureEdited: boolean
  onSourceChange: (text: string) => void
  children: (output: string | null, hasInput: boolean) => React.ReactNode
}) {
  const { t } = useTranslation()
  const { copy, copiedLabel, copyErrorLabel } = useOnboardingCopy()
  const input = useRef<HTMLInputElement>(null)
  const version = useRef(0)
  const [source, setSource] = useState("")
  const [pasting, setPasting] = useState(false)
  const [filename, setFilename] = useState("")
  const [reading, setReading] = useState(false)
  const [failed, setFailed] = useState(false)
  const [replace, setReplace] = useState(false)
  const path =
    platform === "windows"
      ? String.raw`%USERPROFILE%\.loongsuite-pilot\config.json`
      : "~/.loongsuite-pilot/config.json"
  const { result, error, affectedApp } =
    source.trim() && config
      ? preview(source, config, replace, http, captureEdited, selectedClient)
      : {}
  const hasInput = reading || failed || Boolean(source.trim())
  const output = hasInput ? (result?.output ?? null) : config
  const summary = output
    ? pilotSummary(source, output, appId, result?.kept ?? [])
    : null
  function change(text: string, name = "") {
    version.current++
    setReading(false)
    setReplace(false)
    setFailed(false)
    setFilename(name)
    setSource(text)
    onSourceChange(text)
  }
  async function select(file: File) {
    change("")
    setReading(true)
    const current = version.current
    try {
      const text = await file.text()
      if (current === version.current) {
        change(text, file.name)
        setPasting(false)
        if (!text.trim()) setFailed(true)
      }
    } catch {
      if (current === version.current) {
        setReading(false)
        setFailed(true)
      }
    }
  }
  return (
    <section className="space-y-3 rounded-md border p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{t("pilotMerge.existing")}</span>
        <input
          hidden
          type="file"
          ref={input}
          onChange={(event) => {
            const file = event.target.files?.[0]
            event.target.value = ""
            if (file) void select(file)
          }}
        />
        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={() => input.current?.click()}
        >
          {t("pilotMerge.choose")}
        </Button>
        {!filename && !source && (
          <Button
            type="button"
            size="sm"
            variant="outline"
            aria-expanded={pasting}
            onClick={() => setPasting(!pasting)}
          >
            {t(pasting ? "common.cancel" : "pilotMerge.pasteAction")}
          </Button>
        )}
        {filename && <span className="wrap-anywhere">{filename}</span>}
        {(source || failed) && (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={() => {
              change("")
              setPasting(false)
            }}
          >
            {t("pilotMerge.clear")}
          </Button>
        )}
      </div>
      {pasting && !filename && (
        <Textarea
          autoFocus
          className="max-h-40 font-mono text-xs"
          aria-label={t("pilotMerge.paste")}
          placeholder={t("pilotMerge.paste")}
          value={source}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => change(event.target.value)}
        />
      )}
      <p className="text-xs text-muted-foreground">{t("pilotMerge.help")}</p>
      {!source && (
        <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer">{t("pilotMerge.find")}</summary>
          <div className="flex flex-wrap items-center gap-2">
            <code className="wrap-anywhere select-all">{path}</code>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => void copy("path", path)}
            >
              {t(
                copiedLabel === "path" ? "common.copied" : "pilotMerge.copyPath"
              )}
            </Button>
          </div>
          {t(`pilotMerge.locate.${platform}`)}
        </details>
      )}
      {failed && <p role="alert">{t("pilotMerge.access")}</p>}
      {error === "project" ? (
        <AlertDialog>
          <AlertDialogTrigger asChild>
            <Button type="button" variant="outline">
              {t("pilotMerge.project", { app: appId })} ·{" "}
              {t("pilotMerge.replace")}
            </Button>
          </AlertDialogTrigger>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>
                {t("pilotMerge.project", { app: appId })}
              </AlertDialogTitle>
              <AlertDialogDescription>
                {t("pilotMerge.switch")}
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>{t("common.cancel")}</AlertDialogCancel>
              <AlertDialogAction onClick={() => setReplace(true)}>
                {t("pilotMerge.replace")}
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      ) : (
        error && (
          <p role="alert" className="text-destructive">
            {affectedApp && <strong>{affectedApp}: </strong>}
            {t(`pilotMerge.${error}`)}
          </p>
        )
      )}
      {result && !result.changed && <p role="status">{t("pilotMerge.same")}</p>}
      {summary && (
        <div
          role="status"
          data-testid="pilot-summary"
          className="space-y-1 border-t pt-3 text-sm wrap-anywhere"
        >
          <h5 className="font-medium">{t("pilotMerge.result")}</h5>
          {summary.changes.map(({ label, action, moved }, index) => {
            const app = label ?? t("pilotMerge.other")
            return (
              <p key={index}>
                {t(`pilotMerge.${action}`, { app })}
                {moved && ` ${t("pilotMerge.moved", { app })}`}
              </p>
            )
          })}
          {summary.reporting !== undefined && (
            <p>
              {t(
                summary.reporting
                  ? "pilotMerge.reportOn"
                  : "pilotMerge.reportOff"
              )}
            </p>
          )}
          <p className="text-xs text-muted-foreground">
            {t("pilotMerge.protect")}
          </p>
        </div>
      )}
      <div className="border-t pt-3">{children(output, hasInput)}</div>
      {result?.changed && (
        <p className="text-muted-foreground">{t("pilotMerge.save")}</p>
      )}
      {copyErrorLabel && <p role="alert">{t("common.copyFailed")}</p>}
    </section>
  )
}
