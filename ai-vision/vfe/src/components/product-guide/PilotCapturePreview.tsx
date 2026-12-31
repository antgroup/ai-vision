import { useState } from "react"
import { ArrowRight, EyeOff, X } from "lucide-react"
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
import { codexCapturePreview, codexTask } from "./pilotCaptureExample"

export function PilotCapturePreview({
  spaceId,
  onBack,
  onClose,
}: {
  spaceId: string
  onBack: () => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  const [capture, setCapture] = useState(false)
  const preview = codexCapturePreview(capture)
  const setup = new URLSearchParams({ spaceId, tab: "market", pilot: "codex" })
  const metadata = [
    [t("traceLabels.tool"), codexTask.tool],
    [t("traceLabels.duration"), codexTask.duration],
    [t("productGuide.demo.pilot.status"), codexTask.status],
  ]
  const content = [
    [
      t("productGuide.demo.pilot.question"),
      t("productGuide.demo.pilot.sampleQuestion"),
    ],
    [
      t("productGuide.demo.pilot.answer"),
      t("productGuide.demo.pilot.sampleAnswer", { version: codexTask.result }),
    ],
    [
      t("productGuide.demo.pilot.arguments"),
      <code key="arguments">{JSON.stringify(codexTask.arguments)}</code>,
    ],
    [
      t("productGuide.demo.pilot.result"),
      <code key="result">{codexTask.result}</code>,
    ],
  ] as const

  return (
    <>
      <DialogHeader>
        <div className="flex items-start justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <DialogTitle className="leading-snug text-balance">
              {t("productGuide.demo.pilot.title")}
            </DialogTitle>
            <Badge variant="secondary">
              {t("productGuide.demo.pilot.simulated")}
            </Badge>
          </div>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={t("common.close")}
            onClick={onClose}
          >
            <X aria-hidden="true" />
          </Button>
        </div>
        <DialogDescription>
          {t("productGuide.demo.pilot.description")}
        </DialogDescription>
      </DialogHeader>
      <div className="min-h-0 min-w-0 space-y-4 overflow-y-auto overscroll-contain p-1">
        <label className="flex cursor-pointer items-center justify-between gap-3 font-medium">
          {t("pilotOnboarding.codex.captureContent")}
          <input
            type="checkbox"
            role="switch"
            autoFocus
            checked={capture}
            onChange={(event) => setCapture(event.target.checked)}
            className="h-5 w-9 shrink-0 cursor-pointer appearance-none rounded-full bg-muted-foreground/50 p-0.5 transition-colors after:block after:size-4 after:rounded-full after:bg-background after:shadow-sm after:transition-transform checked:bg-primary checked:after:translate-x-4 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
          />
        </label>
        <div className="divide-y rounded-lg border" aria-live="polite">
          <dl className="flex flex-wrap justify-between gap-3 p-3">
            {metadata.map(([label, value]) => (
              <div key={label}>
                <dt className="text-xs text-muted-foreground">{label}</dt>
                <dd className="mt-1 font-mono">{value}</dd>
              </div>
            ))}
          </dl>
          <div className="grid items-center p-3 sm:min-h-32">
            {capture ? (
              <dl className="grid gap-3 wrap-anywhere sm:grid-cols-2">
                {content.map(([label, value]) => (
                  <div key={label}>
                    <dt className="text-xs text-muted-foreground">{label}</dt>
                    <dd>{value}</dd>
                  </div>
                ))}
              </dl>
            ) : (
              <p className="flex flex-col items-center gap-2 text-center text-balance text-muted-foreground">
                <EyeOff className="size-5" aria-hidden="true" />
                {t("productGuide.demo.pilot.omitted")}
              </p>
            )}
          </div>
        </div>
        {preview ? (
          <div className="space-y-2 rounded-lg bg-muted/60 p-3">
            <dl className="space-y-2 font-mono text-xs">
              {Object.entries(preview.settings).map(([section, value]) => (
                <div
                  key={section}
                  className="flex items-center justify-between gap-3"
                >
                  <dt className="wrap-anywhere">
                    {section}.<wbr />
                    captureMessageContent
                  </dt>
                  <dd className="font-semibold">{String(value)}</dd>
                </div>
              ))}
            </dl>
            <details>
              <summary className="w-fit cursor-pointer text-xs font-medium">
                {t("productGuide.demo.pilot.configuration")}
              </summary>
              <pre className="mt-2 text-xs leading-4 wrap-anywhere whitespace-pre-wrap">
                <code>{preview.json}</code>
              </pre>
            </details>
          </div>
        ) : (
          <p role="alert">{t("productGuide.demo.pilot.unavailable")}</p>
        )}
        <section className="space-y-1">
          <h3 className="font-medium">
            {t("pilotOnboarding.codex.verifyTitle")}
          </h3>
          <p>{t("productGuide.demo.pilot.verify")}</p>
          <p className="text-muted-foreground">
            {t("productGuide.demo.pilot.limit")}
          </p>
        </section>
      </div>
      <DialogFooter className="flex-wrap">
        <Button variant="outline" onClick={onBack}>
          {t("common.back")}
        </Button>
        <Button asChild className="h-auto min-h-9 whitespace-normal">
          <Link to={`/access?${setup}`} onClick={onClose}>
            {t("productGuide.demo.pilot.setup")}
            <ArrowRight aria-hidden="true" />
          </Link>
        </Button>
      </DialogFooter>
    </>
  )
}
