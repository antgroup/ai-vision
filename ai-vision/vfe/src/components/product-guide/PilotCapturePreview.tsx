import { useId, useState } from "react"
import { ArrowRight, CheckCircle2, Eye, EyeOff, Info } from "lucide-react"
import { useTranslation } from "react-i18next"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  buildPilotCapturePreviewConfig,
  PILOT_CAPTURE_PREVIEW_CLIENT,
  projectSimulatedTask,
} from "./pilotCaptureFixture"

export function PilotCapturePreview({
  onOpenSetupWizard,
}: {
  onOpenSetupWizard?: () => void
}) {
  const { t } = useTranslation()
  const toggleId = useId()
  const [captureMessageContent, setCaptureMessageContent] = useState(false)

  const task = projectSimulatedTask(captureMessageContent)
  const config = buildPilotCapturePreviewConfig(captureMessageContent)
  const clientName = PILOT_CAPTURE_PREVIEW_CLIENT.displayName

  return (
    <div
      className="space-y-4"
      data-testid="pilot-capture-preview"
      data-capture-enabled={captureMessageContent ? "true" : "false"}
    >
      <div className="rounded-lg border bg-muted/40 p-3 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <Badge
            variant="secondary"
            data-testid="pilot-preview-simulated-badge"
          >
            {t("productGuide.demo.pilotCapture.simulatedBadge")}
          </Badge>
          <Badge variant="outline">{clientName}</Badge>
        </div>
        <p className="mt-2 text-xs leading-relaxed text-muted-foreground">
          {t("productGuide.demo.pilotCapture.simulatedNotice", {
            client: clientName,
          })}
        </p>
      </div>

      <label
        htmlFor={toggleId}
        className="flex cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm"
      >
        <input
          id={toggleId}
          type="checkbox"
          className="mt-0.5 size-4 shrink-0"
          checked={captureMessageContent}
          onChange={(event) => setCaptureMessageContent(event.target.checked)}
        />
        <span className="min-w-0 flex-1 space-y-1">
          <span className="flex flex-wrap items-center gap-2 font-medium">
            <span>{t("pilotOnboarding.codex.captureContent")}</span>
            <Badge
              variant={captureMessageContent ? "default" : "secondary"}
              data-testid="pilot-preview-state-badge"
            >
              {t(
                captureMessageContent
                  ? "productGuide.demo.pilotCapture.stateOn"
                  : "productGuide.demo.pilotCapture.stateOff"
              )}
            </Badge>
          </span>
          <span className="block text-xs leading-relaxed text-muted-foreground">
            {t("productGuide.demo.pilotCapture.toggleHelp")}
          </span>
        </span>
      </label>

      <section
        aria-label={t("productGuide.demo.pilotCapture.telemetryHeading")}
        className="space-y-3 rounded-lg border p-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-medium">
            {t("productGuide.demo.pilotCapture.telemetryHeading")}
          </h3>
          <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
            {captureMessageContent ? (
              <Eye className="size-3.5" aria-hidden="true" />
            ) : (
              <EyeOff className="size-3.5" aria-hidden="true" />
            )}
            {t(
              captureMessageContent
                ? "productGuide.demo.pilotCapture.fieldsIncluded"
                : "productGuide.demo.pilotCapture.fieldsMetadataOnly"
            )}
          </span>
        </div>

        <dl className="grid grid-cols-3 gap-2 rounded-md bg-muted/50 p-2.5 text-xs">
          <div>
            <dt className="text-muted-foreground">
              {t("productGuide.demo.pilotCapture.toolNameLabel")}
            </dt>
            <dd
              className="mt-0.5 font-mono font-medium"
              data-testid="pilot-preview-tool-name"
            >
              {task.toolName}
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">
              {t("productGuide.demo.pilotCapture.durationLabel")}
            </dt>
            <dd
              className="mt-0.5 font-mono font-medium"
              data-testid="pilot-preview-duration"
            >
              {task.durationMs} ms
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">
              {t("productGuide.demo.pilotCapture.statusLabel")}
            </dt>
            <dd
              className="mt-0.5 inline-flex items-center gap-1 font-medium text-emerald-600 dark:text-emerald-400"
              data-testid="pilot-preview-status"
            >
              <CheckCircle2 className="size-3.5" aria-hidden="true" />
              {t("productGuide.demo.pilotCapture.statusOk")}
            </dd>
          </div>
        </dl>

        <div className="grid gap-2.5 sm:grid-cols-2">
          <div
            className="rounded-md border p-2.5 text-xs"
            data-testid="pilot-preview-question"
          >
            <div className="font-medium text-muted-foreground">
              {t("productGuide.demo.pilotCapture.questionLabel")}
            </div>
            {task.question ? (
              <p className="mt-1 leading-relaxed text-foreground">
                {task.question}
              </p>
            ) : (
              <p className="mt-1 text-muted-foreground italic">
                {t("productGuide.demo.pilotCapture.omittedWhenOff")}
              </p>
            )}
          </div>
          <div
            className="rounded-md border p-2.5 text-xs"
            data-testid="pilot-preview-answer"
          >
            <div className="font-medium text-muted-foreground">
              {t("productGuide.demo.pilotCapture.answerLabel")}
            </div>
            {task.answer ? (
              <p className="mt-1 leading-relaxed text-foreground">
                {task.answer}
              </p>
            ) : (
              <p className="mt-1 text-muted-foreground italic">
                {t("productGuide.demo.pilotCapture.omittedWhenOff")}
              </p>
            )}
          </div>
          <div
            className="rounded-md border p-2.5 text-xs"
            data-testid="pilot-preview-tool-args"
          >
            <div className="font-medium text-muted-foreground">
              {t("productGuide.demo.pilotCapture.toolArgumentsLabel")}
            </div>
            {task.toolArguments ? (
              <pre className="mt-1 overflow-auto rounded bg-muted p-2 font-mono text-[11px] wrap-anywhere whitespace-pre-wrap">
                <code>{task.toolArguments}</code>
              </pre>
            ) : (
              <p className="mt-1 text-muted-foreground italic">
                {t("productGuide.demo.pilotCapture.omittedWhenOff")}
              </p>
            )}
          </div>
          <div
            className="rounded-md border p-2.5 text-xs"
            data-testid="pilot-preview-tool-result"
          >
            <div className="font-medium text-muted-foreground">
              {t("productGuide.demo.pilotCapture.toolResultLabel")}
            </div>
            {task.toolResult ? (
              <pre className="mt-1 overflow-auto rounded bg-muted p-2 font-mono text-[11px] wrap-anywhere whitespace-pre-wrap">
                <code>{task.toolResult}</code>
              </pre>
            ) : (
              <p className="mt-1 text-muted-foreground italic">
                {t("productGuide.demo.pilotCapture.omittedWhenOff")}
              </p>
            )}
          </div>
        </div>
      </section>

      <section
        aria-label={t("productGuide.demo.pilotCapture.configHeading")}
        className="space-y-3 rounded-lg border p-3"
      >
        <div>
          <h3 className="text-sm font-medium">
            {t("productGuide.demo.pilotCapture.configHeading")}
          </h3>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {t("productGuide.demo.pilotCapture.configDescription")}
          </p>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <div className="text-xs font-medium">
              {t("productGuide.demo.pilotCapture.clientConfigTitle", {
                client: clientName,
              })}
            </div>
            <pre
              className="overflow-auto rounded-md bg-muted p-2.5 font-mono text-[11px] wrap-anywhere whitespace-pre-wrap"
              data-testid="pilot-preview-client-config"
            >
              <code>{config.clientConfig}</code>
            </pre>
          </div>
          <div className="space-y-1">
            <div className="text-xs font-medium">
              {t("productGuide.demo.pilotCapture.otlpConfigTitle")}
            </div>
            <pre
              className="overflow-auto rounded-md bg-muted p-2.5 font-mono text-[11px] wrap-anywhere whitespace-pre-wrap"
              data-testid="pilot-preview-otlp-config"
            >
              <code>{config.otlpConfig}</code>
            </pre>
          </div>
        </div>
        <details className="text-xs">
          <summary className="w-fit cursor-pointer text-muted-foreground">
            {t("productGuide.demo.pilotCapture.fullConfigSummary")}
          </summary>
          <pre
            className="mt-2 max-h-56 overflow-auto rounded-md bg-muted p-2.5 font-mono text-[11px] wrap-anywhere whitespace-pre-wrap"
            data-testid="pilot-preview-full-config"
          >
            <code>{config.fullConfig}</code>
          </pre>
        </details>
      </section>

      <section
        aria-label={t("productGuide.demo.pilotCapture.verifyHeading")}
        className="space-y-2 rounded-lg border bg-muted/30 p-3 text-xs"
      >
        <div className="flex items-center gap-1.5 text-sm font-medium">
          <Info
            className="size-4 shrink-0 text-muted-foreground"
            aria-hidden="true"
          />
          <h3>{t("productGuide.demo.pilotCapture.verifyHeading")}</h3>
        </div>
        <p className="leading-relaxed text-muted-foreground">
          {t("productGuide.demo.pilotCapture.verifySteps", {
            client: clientName,
          })}
        </p>
        <p
          className="leading-relaxed font-medium text-foreground"
          data-testid="pilot-preview-caveat"
        >
          {t("productGuide.demo.pilotCapture.verifyCaveat")}
        </p>
        {onOpenSetupWizard && (
          <div className="pt-1">
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={onOpenSetupWizard}
              data-testid="pilot-preview-open-wizard"
            >
              {t("productGuide.demo.pilotCapture.openSetupWizard", {
                client: clientName,
              })}
              <ArrowRight className="size-3.5" aria-hidden="true" />
            </Button>
          </div>
        )}
      </section>
    </div>
  )
}
