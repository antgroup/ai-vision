import { useState } from "react"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import { formatDuration } from "@/lib/formatters"
import {
  PILOT_CAPTURE_PREVIEW_CLIENT,
  pilotCapturePreviewConfig,
  pilotCapturePreviewFields,
  type PilotPreviewFieldKey,
} from "@/pages/onboarding/pilotCapturePreview"
import { DemoDataBadge } from "./DemoControls"

const codeStyle =
  "overflow-auto rounded-md bg-muted p-3 font-mono text-xs wrap-anywhere whitespace-pre-wrap"

export function PilotCapturePreview({
  setupHref,
  onOpenSetup,
}: {
  setupHref: string
  onOpenSetup: () => void
}) {
  const { t } = useTranslation()
  const [captureEnabled, setCaptureEnabled] = useState(false)
  const { name: client, agentId } = PILOT_CAPTURE_PREVIEW_CLIENT
  const config = pilotCapturePreviewConfig(agentId, captureEnabled)
  const { recorded, omitted } = pilotCapturePreviewFields(
    config.captureMessageContent
  )
  const labels: Record<PilotPreviewFieldKey, string> = {
    toolName: t("pilotCapturePreview.fields.toolName"),
    duration: t("pilotCapturePreview.fields.duration"),
    status: t("pilotCapturePreview.fields.status"),
    question: t("pilotCapturePreview.fields.question"),
    answer: t("pilotCapturePreview.fields.answer"),
    toolArguments: t("pilotCapturePreview.fields.toolArguments"),
    toolResult: t("pilotCapturePreview.fields.toolResult"),
  }

  return (
    <div data-testid="pilot-capture-preview" className="space-y-4 text-sm">
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <DemoDataBadge />
        {t("pilotCapturePreview.simulatedNotice")}
      </div>
      <label className="flex cursor-pointer items-start gap-2 rounded-lg border p-3">
        <input
          autoFocus
          type="checkbox"
          data-testid="pilot-capture-toggle"
          className="mt-0.5 size-4 shrink-0 accent-primary"
          checked={captureEnabled}
          onChange={(event) => setCaptureEnabled(event.target.checked)}
        />
        <span>
          <span className="block font-medium">
            {t("pilotOnboarding.codex.captureContent")}
          </span>
          <span className="block text-xs text-muted-foreground">
            {t("pilotCapturePreview.toggleHelp")}
          </span>
        </span>
      </label>
      <section className="space-y-2" data-testid="pilot-capture-task">
        <h3 className="flex flex-wrap items-center justify-between gap-2 font-medium">
          {t("pilotCapturePreview.taskTitle")}
          <span aria-live="polite" className="text-xs text-muted-foreground">
            {config.captureMessageContent
              ? t("pilotCapturePreview.stateOn")
              : t("pilotCapturePreview.stateOff")}
          </span>
        </h3>
        <dl className="divide-y rounded-lg border px-3 text-xs wrap-anywhere">
          {[...recorded, ...omitted].map((field) => (
            <div
              key={field.key}
              className="grid gap-1 py-2 sm:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)] sm:gap-3"
            >
              <dt className="grid gap-0.5 font-medium sm:grid-cols-[7rem_1fr]">
                {labels[field.key]}
                <code className="font-normal text-muted-foreground">
                  {field.source}
                </code>
              </dt>
              <dd>
                {field.key === "duration" ? (
                  formatDuration(field.durationMs)
                ) : "value" in field ? (
                  <code>{field.value}</code>
                ) : (
                  <span className="text-muted-foreground">
                    {t("pilotCapturePreview.notCollected")}
                  </span>
                )}
              </dd>
            </div>
          ))}
        </dl>
        {!config.captureMessageContent && (
          <p className="text-xs text-muted-foreground">
            {t("pilotCapturePreview.offMetadataNote")}
          </p>
        )}
      </section>
      <div className="grid gap-3 sm:grid-cols-2">
        <section className="grid min-w-0 grid-rows-[auto_1fr] gap-2">
          <h3 className="font-medium">
            {t("pilotCapturePreview.clientConfigTitle", { client })}
          </h3>
          <pre className={codeStyle} data-testid="pilot-capture-client-config">
            <code>{config.clientJson}</code>
          </pre>
        </section>
        <section className="grid min-w-0 grid-rows-[auto_1fr] gap-2">
          <h3 className="font-medium">
            {t("pilotCapturePreview.otlpConfigTitle")}
          </h3>
          <pre className={codeStyle} data-testid="pilot-capture-otlp-config">
            <code>{config.otlpJson}</code>
          </pre>
        </section>
      </div>
      <details className="space-y-2">
        <summary className="cursor-pointer font-medium">
          {t("pilotCapturePreview.fullConfigSummary")}
        </summary>
        <p className="text-xs text-muted-foreground">
          {t("pilotCapturePreview.placeholderNote")}
        </p>
        <pre className={codeStyle}>
          <code>{config.fullJson}</code>
        </pre>
      </details>
      <section
        className="space-y-2 border-t pt-4"
        data-testid="pilot-capture-verification"
      >
        <h3 className="font-medium">{t("pilotCapturePreview.verifyTitle")}</h3>
        <ol className="list-decimal space-y-1 ps-5">
          <li>{t("pilotCapturePreview.verifyStep1", { client })}</li>
          <li>{t("pilotCapturePreview.verifyStep2", { client })}</li>
          <li>{t("pilotCapturePreview.verifyStep3")}</li>
        </ol>
        <p className="text-xs text-muted-foreground">
          {t("pilotCapturePreview.limitationProof")}
        </p>
        <p className="text-xs text-muted-foreground">
          {t("pilotCapturePreview.limitationHistory")}
        </p>
      </section>
      <Link
        className="inline-block font-medium text-primary underline underline-offset-4"
        data-testid="pilot-capture-open-wizard"
        to={setupHref}
        onClick={onOpenSetup}
      >
        {t("pilotCapturePreview.openWizard", { client })}
      </Link>
    </div>
  )
}
