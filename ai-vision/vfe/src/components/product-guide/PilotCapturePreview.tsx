import { useId, useState } from "react"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { formatDuration } from "@/lib/formatters"
import {
  capturePreviewClient,
  capturePreviewSettings,
  simulatedTask,
} from "./pilotCaptureFixture"

function SettingPreview({ title, value }: { title: string; value: object }) {
  const titleId = useId()
  return (
    <div role="group" aria-labelledby={titleId} className="min-w-0">
      <p id={titleId} className="mb-1 text-xs text-muted-foreground">
        {title}
      </p>
      <pre className="rounded-md border bg-muted p-3 text-xs wrap-anywhere whitespace-pre-wrap text-muted-foreground">
        <code>
          {JSON.stringify(value, null, 2)
            .split("\n")
            .map((line) =>
              line.includes('"captureMessageContent"') ? (
                <strong key={line} className="text-foreground">
                  {line + "\n"}
                </strong>
              ) : (
                line + "\n"
              )
            )}
        </code>
      </pre>
    </div>
  )
}

/** Local comparison only. The capture choice stays in this component's state. */
export function PilotCapturePreview({
  spaceId,
  onBack,
  onOpenSetup,
}: {
  spaceId: string
  onBack: () => void
  onOpenSetup: () => void
}) {
  const { t } = useTranslation()
  const copy = (key: string) =>
    t(`productGuide.demo.capturePreview.${key}`, {
      client: capturePreviewClient.name,
    })
  const [capture, setCapture] = useState(false)
  const reportedId = useId()
  const settings = capturePreviewSettings(capture)
  const fields = [
    ["tool", simulatedTask.tool],
    ["duration", formatDuration(simulatedTask.durationMs)],
    ["status", simulatedTask.status],
    ...(capture
      ? [
          ["question", copy("exampleQuestion")],
          ["answer", copy("exampleAnswer")],
          ["arguments", JSON.stringify(simulatedTask.arguments)],
          ["result", simulatedTask.result],
        ]
      : []),
  ]
  const setup = new URLSearchParams({
    spaceId,
    tab: "market",
    pilot: capturePreviewClient.id,
  })

  return (
    <>
      <DialogHeader>
        <div className="flex flex-wrap items-center gap-2">
          <DialogTitle>{copy("title")}</DialogTitle>
          <Badge variant="secondary">{copy("simulated")}</Badge>
        </div>
        <DialogDescription>{copy("description")}</DialogDescription>
      </DialogHeader>
      <div className="min-h-0 space-y-4 overflow-y-auto overscroll-contain p-1">
        <div className="space-y-1">
          <label className="flex w-fit items-center gap-2 font-medium">
            <input
              type="checkbox"
              autoFocus
              className="size-4 shrink-0"
              aria-describedby={reportedId}
              checked={capture}
              onChange={(event) => setCapture(event.target.checked)}
            />
            {t("pilotOnboarding.codex.captureContent")}
          </label>
          <p id={reportedId} role="status" className="text-muted-foreground">
            {copy(capture ? "reportedOn" : "reportedOff")}
          </p>
        </div>
        <section className="space-y-2">
          <h3 className="font-medium">{copy("task")}</h3>
          <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-1 rounded-md border p-3">
            {fields.map(([field, value]) => (
              <div key={field} className="contents">
                <dt className="text-muted-foreground">
                  {copy(`fields.${field}`)}
                </dt>
                <dd className="wrap-anywhere">{value}</dd>
              </div>
            ))}
          </dl>
        </section>
        <section className="space-y-2">
          <h3 className="font-medium">{copy("settings")}</h3>
          <div className="grid items-start gap-3 sm:grid-cols-[5fr_7fr]">
            <SettingPreview
              title={copy("clientSetting")}
              value={settings.client}
            />
            <SettingPreview title={copy("otlpSetting")} value={settings.otlp} />
          </div>
          <p className="text-xs text-muted-foreground">
            {copy("settingsHelp")}
          </p>
        </section>
        <section className="space-y-1">
          <h3 className="font-medium">{copy("verifyTitle")}</h3>
          <p>{copy("verify")}</p>
          <p className="text-muted-foreground">{copy("limits")}</p>
        </section>
      </div>
      <DialogFooter className="flex-row flex-wrap justify-end">
        <Button variant="outline" onClick={onBack}>
          {t("common.back")}
        </Button>
        <Button asChild>
          <Link to={`/access?${setup}`} onClick={onOpenSetup}>
            {copy("setup")}
          </Link>
        </Button>
      </DialogFooter>
    </>
  )
}
