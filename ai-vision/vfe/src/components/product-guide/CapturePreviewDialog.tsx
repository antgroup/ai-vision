import { useState } from "react"
import { useTranslation } from "react-i18next"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { DialogContent } from "@/components/dialogs/DialogContent"
import {
  Dialog,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { capturePreview } from "./capturePreview"

export function CapturePreviewDialog({
  onBack,
  onClose,
  onSetup,
}: {
  onBack: () => void
  onClose: () => void
  onSetup: () => void
}) {
  const { t } = useTranslation()
  const key = "productGuide.capturePreview."
  const [enabled, setEnabled] = useState(false)
  const preview = capturePreview(enabled)
  const task = preview?.task
  const content = task?.content
  const fields = [
    ["tool", task?.tool],
    ["duration", `${task?.durationMs} ms`],
    ["status", task?.status],
    ...(content
      ? [
          ["question", t(key + "exampleQuestion")],
          [
            "answer",
            t(key + "exampleAnswer", {
              temperature: content.result.temperatureC,
            }),
          ],
          ["arguments", JSON.stringify(content.arguments)],
          ["result", JSON.stringify(content.result)],
        ]
      : []),
  ]

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        size="detail"
        className="grid-rows-[auto_minmax(0,1fr)_auto] overflow-hidden [@media(max-height:420px)]:grid-rows-[auto_auto_auto] [@media(max-height:420px)]:overflow-y-auto"
      >
        <DialogHeader className="pr-10">
          <DialogTitle>{t(key + "title")}</DialogTitle>
          <DialogDescription>{t(key + "description")}</DialogDescription>
        </DialogHeader>
        <div className="min-h-0 space-y-4 overflow-y-auto overscroll-contain p-1">
          <label className="flex cursor-pointer items-center gap-2 text-sm font-medium">
            <Checkbox
              checked={enabled}
              onCheckedChange={(checked) => setEnabled(checked === true)}
            />
            {t(key + "capture")}
          </label>
          {preview ? (
            <div aria-live="polite" className="space-y-4">
              <section className="rounded-lg border p-4">
                <h3 className="mb-3 text-sm font-medium">{t(key + "task")}</h3>
                <dl className="grid grid-cols-[minmax(0,1fr)_minmax(0,3fr)] gap-x-3 gap-y-2 text-sm">
                  {fields.map(([label, value]) => (
                    <div key={label} className="contents">
                      <dt className="wrap-anywhere text-muted-foreground">
                        {t(key + label)}
                      </dt>
                      <dd className="wrap-anywhere">{value}</dd>
                    </div>
                  ))}
                </dl>
              </section>
              <section className="rounded-lg bg-muted/50 p-4">
                <h3 className="mb-3 text-sm font-medium">
                  {t(key + "settings")}
                </h3>
                <dl className="space-y-2 font-mono text-xs">
                  {Object.entries(preview.policies).map(([path, value]) => (
                    <div
                      key={path}
                      className="flex items-start justify-between gap-4"
                    >
                      <dt className="wrap-anywhere">{path}</dt>
                      <dd className="font-semibold text-primary">
                        {String(value)}
                      </dd>
                    </div>
                  ))}
                </dl>
              </section>
            </div>
          ) : (
            <p role="alert">{t(key + "error")}</p>
          )}
          <p className="text-sm leading-relaxed text-muted-foreground">
            {t(key + "verify")}
          </p>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onBack}>
            {t(key + "back")}
          </Button>
          <Button onClick={onSetup}>{t(key + "setup")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
