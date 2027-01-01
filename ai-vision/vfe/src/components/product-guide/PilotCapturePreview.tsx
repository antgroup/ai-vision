import { useEffect, useMemo, useRef } from "react"
import { Eye, EyeOff, Info } from "lucide-react"
import { useTranslation } from "react-i18next"
import { Badge } from "@/components/ui/badge"
import {
  buildPilotCapturePreviewConfig,
  PILOT_PREVIEW_CLIENT_ID,
  visiblePilotTaskFields,
} from "./pilotCaptureFixture"

export function PilotCapturePreview({
  captureContent,
  onCaptureContentChange,
}: {
  captureContent: boolean
  onCaptureContentChange: (enabled: boolean) => void
}) {
  const { t } = useTranslation()
  const rootRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    rootRef.current?.scrollIntoView({ block: "start", behavior: "instant" })
  }, [])
  const fields = useMemo(
    () => visiblePilotTaskFields(captureContent),
    [captureContent]
  )
  const configText = useMemo(
    () => buildPilotCapturePreviewConfig(captureContent),
    [captureContent]
  )

  return (
    <div
      ref={rootRef}
      data-testid="pilot-capture-preview"
      className="mt-3 space-y-3 rounded-lg border bg-muted/20 p-3 text-sm"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="secondary" data-testid="pilot-capture-simulated">
            {t("productGuide.demo.pilotCapture.simulatedBadge")}
          </Badge>
          <span className="text-xs text-muted-foreground">
            {t("productGuide.demo.pilotCapture.clientLabel")}
          </span>
        </div>
        <label className="flex cursor-pointer items-center gap-2 rounded-md border bg-background px-2.5 py-1.5 text-xs font-medium">
          <input
            type="checkbox"
            data-testid="pilot-capture-toggle"
            className="size-4 shrink-0"
            checked={captureContent}
            onChange={(event) => onCaptureContentChange(event.target.checked)}
          />
          {captureContent ? (
            <Eye className="size-3.5 text-primary" aria-hidden="true" />
          ) : (
            <EyeOff
              className="size-3.5 text-muted-foreground"
              aria-hidden="true"
            />
          )}
          <span>{t("productGuide.demo.pilotCapture.toggleLabel")}</span>
        </label>
      </div>

      <p className="text-xs text-muted-foreground">
        {t("productGuide.demo.pilotCapture.readOnlyNotice")}
      </p>

      <div className="grid gap-3 lg:grid-cols-2">
        <section
          data-testid="pilot-capture-telemetry"
          className="space-y-2 rounded-md border bg-background p-3"
        >
          <h4 className="text-xs font-semibold">
            {t("productGuide.demo.pilotCapture.telemetryTitle")}
          </h4>
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 text-xs">
            <dt className="text-muted-foreground">
              {t("productGuide.demo.pilotCapture.fields.toolName")}
            </dt>
            <dd className="font-mono">{fields.toolName}</dd>
            <dt className="text-muted-foreground">
              {t("productGuide.demo.pilotCapture.fields.duration")}
            </dt>
            <dd className="tabular-nums">{fields.duration}</dd>
            <dt className="text-muted-foreground">
              {t("productGuide.demo.pilotCapture.fields.status")}
            </dt>
            <dd className="uppercase">{fields.status}</dd>
          </dl>

          {captureContent ? (
            <div
              data-testid="pilot-capture-content-fields"
              className="space-y-2 border-t pt-2 text-xs"
            >
              <div>
                <p className="font-medium text-muted-foreground">
                  {t("productGuide.demo.pilotCapture.fields.question")}
                </p>
                <p className="mt-0.5">{fields.question}</p>
              </div>
              <div>
                <p className="font-medium text-muted-foreground">
                  {t("productGuide.demo.pilotCapture.fields.answer")}
                </p>
                <p className="mt-0.5">{fields.answer}</p>
              </div>
              <div>
                <p className="font-medium text-muted-foreground">
                  {t("productGuide.demo.pilotCapture.fields.arguments")}
                </p>
                <pre className="mt-0.5 overflow-x-auto rounded bg-muted p-2 font-mono text-[11px]">
                  {JSON.stringify(fields.arguments, null, 2)}
                </pre>
              </div>
              <div>
                <p className="font-medium text-muted-foreground">
                  {t("productGuide.demo.pilotCapture.fields.result")}
                </p>
                <pre className="mt-0.5 overflow-x-auto rounded bg-muted p-2 font-mono text-[11px]">
                  {JSON.stringify(fields.result, null, 2)}
                </pre>
              </div>
            </div>
          ) : (
            <p
              data-testid="pilot-capture-omitted"
              className="border-t pt-2 text-xs text-muted-foreground"
            >
              {t("productGuide.demo.pilotCapture.omittedHint")}
            </p>
          )}
        </section>

        <section
          data-testid="pilot-capture-config"
          className="space-y-2 rounded-md border bg-background p-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h4 className="text-xs font-semibold">
              {t("productGuide.demo.pilotCapture.configTitle")}
            </h4>
            <div className="flex flex-wrap gap-1.5 text-[11px]">
              <code
                data-testid="pilot-flag-agent"
                className="rounded bg-muted px-1.5 py-0.5"
              >
                agents.{PILOT_PREVIEW_CLIENT_ID}.captureMessageContent:{" "}
                {String(captureContent)}
              </code>
              <code
                data-testid="pilot-flag-otlp"
                className="rounded bg-muted px-1.5 py-0.5"
              >
                otlpTrace.captureMessageContent: {String(captureContent)}
              </code>
            </div>
          </div>
          <pre
            data-testid="pilot-capture-config-json"
            className="max-h-60 overflow-auto rounded bg-muted p-2 font-mono text-[11px] leading-relaxed"
          >
            {configText}
          </pre>
        </section>
      </div>

      <div
        data-testid="pilot-capture-verify"
        className="flex items-start gap-2 rounded-md border bg-background p-2.5 text-xs text-muted-foreground"
      >
        <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
        <div className="space-y-1">
          <p className="font-medium text-foreground">
            {t("productGuide.demo.pilotCapture.verifyTitle")}
          </p>
          <p>{t("productGuide.demo.pilotCapture.verifySteps")}</p>
          <p>{t("productGuide.demo.pilotCapture.caveat")}</p>
        </div>
      </div>
    </div>
  )
}
