import { useId, useState } from "react"
import { useTranslation } from "react-i18next"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { TONE_TAG_CLASS } from "@/components/labs/shared/labsFormat"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { cn } from "@/lib/utils"
import { pilotPreview } from "./pilotPreview"

export function PilotCapturePreview({
  onBack,
  onSetup,
}: {
  onBack: () => void
  onSetup: () => void
}) {
  const { t } = useTranslation()
  const captureId = useId()
  const [capture, setCapture] = useState(false)
  const sample = pilotPreview(capture)
  return (
    <DialogContent size="form" className="gap-5">
      <DialogHeader>
        <DialogTitle>{t("productGuide.pilot.title")}</DialogTitle>
        <DialogDescription>
          {t("productGuide.pilot.simulated")}
        </DialogDescription>
      </DialogHeader>
      <div className="min-w-0 space-y-3 text-sm">
        <label
          htmlFor={captureId}
          className="flex cursor-pointer items-center gap-3 rounded-lg border p-3 font-medium transition-colors hover:bg-muted/50"
        >
          <Checkbox
            id={captureId}
            checked={capture}
            onCheckedChange={(checked) => setCapture(Boolean(checked))}
          />
          <span>{t("pilotOnboarding.codex.captureContent")}</span>
        </label>
        {sample ? (
          <div aria-live="polite" className="space-y-3">
            <dl className="divide-y rounded-lg border bg-muted/40 font-mono text-xs">
              <div className="flex items-center justify-between gap-3 px-3 py-2">
                <dt className="min-w-0 break-all text-foreground">
                  <span className="max-[430px]:block">agents.codex.</span>
                  captureMessageContent
                </dt>
                <dd
                  className={cn(
                    "inline-flex h-5 shrink-0 items-center rounded-[6px] px-2 font-medium",
                    sample.client
                      ? TONE_TAG_CLASS.success
                      : TONE_TAG_CLASS.default
                  )}
                >
                  {String(sample.client)}
                </dd>
              </div>
              <div className="flex items-center justify-between gap-3 px-3 py-2">
                <dt className="min-w-0 break-all text-foreground">
                  <span className="max-[430px]:block">otlpTrace.</span>
                  captureMessageContent
                </dt>
                <dd
                  className={cn(
                    "inline-flex h-5 shrink-0 items-center rounded-[6px] px-2 font-medium",
                    sample.exporter
                      ? TONE_TAG_CLASS.success
                      : TONE_TAG_CLASS.default
                  )}
                >
                  {String(sample.exporter)}
                </dd>
              </div>
            </dl>
            <div className="rounded-lg border bg-background">
              <div
                className={cn(
                  "flex flex-wrap items-center justify-between gap-2 px-3 py-2.5",
                  sample.content && "border-b"
                )}
              >
                <div className="flex items-center gap-2">
                  <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs font-medium">
                    {sample.tool}
                  </code>
                  <span className="text-xs text-muted-foreground tabular-nums">
                    {sample.durationMs} ms
                  </span>
                </div>
                <span
                  className={cn(
                    "inline-flex h-5 items-center rounded-[6px] px-2 text-xs font-medium",
                    TONE_TAG_CLASS.success
                  )}
                >
                  {sample.status}
                </span>
              </div>
              {sample.content && (
                <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2 p-3 text-xs break-words">
                  <dt className="text-muted-foreground">
                    {t("productGuide.pilot.question")}
                  </dt>
                  <dd>{t("productGuide.pilot.prompt")}</dd>
                  <dt className="text-muted-foreground">
                    {t("productGuide.pilot.arguments")}
                  </dt>
                  <dd>
                    <code className="rounded bg-muted px-1.5 py-0.5 font-mono">
                      {JSON.stringify(sample.content.arguments)}
                    </code>
                  </dd>
                  <dt className="text-muted-foreground">
                    {t("productGuide.pilot.result")}
                  </dt>
                  <dd>
                    <code className="rounded bg-muted px-1.5 py-0.5 font-mono">
                      {sample.content.result}
                    </code>
                  </dd>
                  <dt className="text-muted-foreground">
                    {t("productGuide.pilot.answer")}
                  </dt>
                  <dd>
                    {t("productGuide.pilot.reply", {
                      version: sample.content.result,
                    })}
                  </dd>
                </dl>
              )}
            </div>
          </div>
        ) : (
          <p role="alert" className="text-destructive">
            {t("productGuide.pilot.unavailable")}
          </p>
        )}
      </div>
      <p className="text-xs leading-relaxed text-muted-foreground">
        {t("productGuide.pilot.verify")}
      </p>
      <DialogFooter className="flex-row flex-wrap justify-end">
        <Button variant="outline" onClick={onBack}>
          {t("common.back")}
        </Button>
        <Button onClick={onSetup}>{t("productGuide.pilot.setup")}</Button>
      </DialogFooter>
    </DialogContent>
  )
}
