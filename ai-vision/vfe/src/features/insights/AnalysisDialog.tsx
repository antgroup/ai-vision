import { useState } from "react"
import { useMutation, useQuery } from "@tanstack/react-query"
import { FileChartColumn, LoaderCircle, Plus, Radio } from "lucide-react"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"

import { DialogContent } from "@/components/dialogs/DialogContent"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Textarea } from "@/components/ui/textarea"
import { listModelConnections } from "@/features/model-connections/api"
import { cn } from "@/lib/utils"
import { createInsight, type Config, type Scope } from "./api"
import {
  isCalendar,
  MODEL_BATCH_SIZE,
  periodDays,
  previewPeriod,
} from "./period"

const field =
  "mt-1.5 block w-full min-w-0 rounded-lg border border-input bg-background px-2.5 py-2 text-sm font-normal focus-visible:ring-2 focus-visible:ring-ring"
const intervals = [15, 60, 1440]
const windows = [1, 7, 14, 30]
const sampleSizes = [10, 20, 40, 50, 100, 500]

export function AnalysisDialog({
  scope,
  initial,
  close,
  created,
}: {
  scope: Scope
  initial: Partial<Config>
  close: () => void
  created: (id: string) => void
}) {
  const { t, i18n } = useTranslation()
  const [direction, setDirection] = useState(initial.direction ?? "negative")
  const template = (value: Config["direction"]) =>
    t(
      "insights." +
        (value === "negative"
          ? "failure"
          : value === "positive"
            ? "practice"
            : "usage")
    )
  const [question, setQuestion] = useState(
    initial.question ?? template(direction)
  )
  const [live, setLive] = useState(!!initial.interval_minutes)
  const [interval, setIntervalMinutes] = useState(
    initial.interval_minutes ?? 60
  )
  const [days, setDays] = useState(initial.days ?? 7)
  const [period, setPeriod] = useState<Config["period"]>(initial.period)
  const calendar = !live && isCalendar(period) ? period : undefined
  const preview = calendar && previewPeriod(calendar, i18n.language)
  const [manualLimit, setManualLimit] = useState(initial.sample_size)
  const limit =
    manualLimit ??
    (calendar === "yesterday" ? 100 : calendar === "previous_week" ? 500 : 20)
  // Copies can carry any API-supported size. Keep it selectable even after a preset change.
  const sizes =
    initial.sample_size && !sampleSizes.includes(initial.sample_size)
      ? [...sampleSizes, initial.sample_size].sort((a, b) => a - b)
      : sampleSizes
  const [errors, setErrors] = useState(initial.errors_only ?? false)
  // Consent applies to one report, including its scheduled batches, never to copies.
  const [recordExecution, setRecordExecution] = useState(false)
  const [investigate, setInvestigate] = useState(false)
  const review = direction !== "usage" && investigate
  const batches = Math.ceil(limit / MODEL_BATCH_SIZE)
  const maxRequests =
    batches * (direction === "usage" ? 1 : 2) + (review ? 3 : 0)
  const [model, setModel] = useState(initial.model_connection_uuid ?? "")
  const saved = initial.node_model_connections ?? {}
  const [judgment, setJudgment] = useState(
    saved.assess && saved.assess !== initial.model_connection_uuid
      ? saved.assess
      : ""
  )
  const [choosing, setChoosing] = useState(false)
  const [confirmed, setConfirmed] = useState(false)
  const models = useQuery({
    queryKey: ["insightModels", scope.user, scope.space],
    queryFn: () => listModelConnections(scope.space),
    gcTime: 0,
    retry: false,
  })
  const options =
    models.data?.items.filter(
      (m) => m.status === "available" && m.apiKeyConfigured
    ) ?? []
  // Pin the initial choice. A later refresh may reorder or remove connections.
  const firstModel = options[0]?.uuid
  if (!model && firstModel && initial.model_connection_uuid === undefined)
    setModel(firstModel)

  const available = (id: string) => options.some((m) => m.uuid === id)
  const canChoose = direction !== "usage" && options.length > 1
  const judge = direction !== "usage" && judgment !== model ? judgment : ""
  const showJudge = !!judge || (canChoose && choosing)
  const mainMissing = !!model && models.isSuccess && !available(model)
  const judgeMissing = !!judge && models.isSuccess && !available(judge)

  // Older reports could route every step independently. Never silently
  // replace a distinct connection that cannot be expressed with two models.
  const legacy = Object.entries(saved).filter(
    ([step, id]) =>
      id &&
      id !== initial.model_connection_uuid &&
      step !== "assess" &&
      step !== "review" &&
      (step !== "plan" || review)
  )
  // The API defaults review to the main model. The two-model form sends
  // evidence to the assessment model when one is selected.
  const previousReviewer =
    saved.review ??
    (initial.investigate ? initial.model_connection_uuid : undefined)
  const reviewer = judge || model
  const changedReviewer =
    review && previousReviewer && previousReviewer !== reviewer
      ? options.find((item) => item.uuid === reviewer)
      : undefined
  const needsConfirmation = legacy.length > 0 || !!changedReviewer
  const canRun =
    !!question.trim() &&
    available(model) &&
    models.isSuccess &&
    !models.isFetching &&
    !judgeMissing &&
    (!needsConfirmation || confirmed)
  const submit = useMutation({
    mutationFn: () =>
      createInsight(scope, {
        direction,
        question: question.trim(),
        model_connection_uuid: model,
        ...(judge
          ? {
              node_model_connections: {
                assess: judge,
                ...(review ? { review: judge } : {}),
              },
            }
          : {}),
        interval_minutes: live ? interval : null,
        days: calendar ? periodDays(calendar) : days,
        ...(calendar && preview
          ? { period: calendar, time_zone: preview.zone }
          : {}),
        sample_size: limit,
        errors_only: errors,
        record_execution: recordExecution,
        ...(review ? { investigate: true } : {}),
      }),
    onSuccess: (job) => created(job.uuid),
    retry: false,
  })

  function connectionField(isJudge: boolean) {
    const id = isJudge ? "insight-judge" : "insight-model"
    const value = isJudge ? judge : model
    const invalid = isJudge ? judgeMissing : mainMissing
    const choices = isJudge ? options.filter((m) => m.uuid !== model) : options
    return (
      <div className="min-w-0">
        <div className="flex min-h-6 flex-wrap items-center justify-between gap-x-2">
          <label htmlFor={id} className="font-medium">
            {t(isJudge ? "insights.judgment.title" : "insights.model")}
          </label>
          {(isJudge || (canChoose && !showJudge)) && (
            <button
              type="button"
              className="inline-flex min-h-6 items-center gap-1 rounded text-xs text-muted-foreground underline-offset-4 hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring"
              onClick={() => {
                if (isJudge) {
                  setJudgment("")
                  setConfirmed(false)
                }
                setChoosing(!isJudge)
              }}
            >
              {!isJudge && <Plus className="size-3.5" />}
              {t(
                isJudge ? "insights.judgment.reset" : "insights.judgment.choose"
              )}
            </button>
          )}
        </div>
        <select
          id={id}
          disabled={!choices.length}
          className={cn(field, invalid && "border-destructive")}
          value={value}
          aria-invalid={invalid}
          aria-describedby={
            invalid ? id + "-error" : isJudge ? "insight-judge-help" : undefined
          }
          onChange={(event) => {
            const next = event.target.value
            setConfirmed(false)
            if (isJudge) setJudgment(next)
            else {
              setModel(next)
              if (next === judgment) {
                setJudgment("")
                setChoosing(false)
              }
            }
          }}
        >
          {!available(value) && (
            <option value={value} disabled>
              {t(
                invalid
                  ? "insights.judgment.unavailable"
                  : models.isPending
                    ? "common.loading"
                    : isJudge
                      ? "insights.judgment.inherit"
                      : "insights.choose"
              )}
            </option>
          )}
          {choices.map((m) => (
            <option key={m.uuid} value={m.uuid}>
              {m.name} · {m.modelName}
            </option>
          ))}
        </select>
        {invalid && (
          <p
            id={id + "-error"}
            role="alert"
            className="mt-1 text-xs leading-relaxed text-destructive"
          >
            {t(
              isJudge
                ? "insights.judgment.replace"
                : "insights.judgment.replaceMain"
            )}
          </p>
        )}
      </div>
    )
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !submit.isPending) close()
      }}
    >
      <DialogContent size="detail" showCloseButton={!submit.isPending}>
        <DialogHeader>
          <DialogTitle>{t("insights.create")}</DialogTitle>
          <DialogDescription>
            {t(
              initial.model_connection_uuid
                ? "insights.newReport"
                : "insights.formIntro"
            )}
          </DialogDescription>
        </DialogHeader>
        <form
          className="grid min-w-0 gap-5"
          onSubmit={(e) => {
            e.preventDefault()
            if (canRun && !submit.isPending) submit.mutate()
          }}
        >
          <fieldset disabled={submit.isPending} className="grid min-w-0 gap-4">
            <fieldset className="min-w-0">
              <legend className="mb-1.5 font-medium">
                {t("insights.direction")}
              </legend>
              <div className="grid grid-cols-3 gap-1 rounded-xl bg-muted p-1">
                {(["negative", "positive", "usage"] as const).map((key) => (
                  <label
                    key={key}
                    className={cn(
                      "relative flex cursor-pointer items-center justify-center rounded-lg px-1 py-2 text-center text-sm font-medium focus-within:ring-2 focus-within:ring-ring",
                      key === direction
                        ? "bg-background shadow-sm"
                        : "text-muted-foreground hover:text-foreground"
                    )}
                  >
                    <input
                      type="radio"
                      className="absolute inset-0 size-full cursor-pointer opacity-0"
                      name="direction"
                      checked={key === direction}
                      onChange={() => {
                        if (
                          question === template(direction) ||
                          !question.trim()
                        )
                          setQuestion(template(key))
                        setDirection(key)
                        setInvestigate(false)
                        setConfirmed(false)
                      }}
                    />
                    {t("insights.directions." + key)}
                  </label>
                ))}
              </div>
            </fieldset>
            <div className="grid grid-cols-2 gap-2">
              {[false, true].map((continuous) => {
                const Icon = continuous ? Radio : FileChartColumn
                return (
                  <label
                    key={String(continuous)}
                    className={cn(
                      "flex cursor-pointer flex-col gap-1 rounded-xl border p-3 focus-within:ring-2 focus-within:ring-ring",
                      live === continuous
                        ? "border-foreground bg-muted/40"
                        : "hover:bg-muted/40"
                    )}
                  >
                    <span className="flex items-center gap-2 font-medium">
                      <Icon className="size-4 shrink-0" />
                      {t(continuous ? "insights.continuous" : "insights.batch")}
                      <input
                        type="radio"
                        className="ml-auto accent-primary"
                        name="mode"
                        checked={live === continuous}
                        onChange={() => {
                          setLive(continuous)
                          if (continuous) setPeriod("rolling")
                        }}
                      />
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {t(
                        continuous ? "insights.liveHelp" : "insights.batchHelp"
                      )}
                    </span>
                  </label>
                )
              })}
            </div>
            <label className="font-medium">
              {t("insights.question")}
              <Textarea
                required
                maxLength={500}
                className="mt-1.5 max-h-40 min-h-16 rounded-xl border-input bg-background font-normal"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder={template(direction)}
              />
            </label>
            <div
              className={cn(
                "grid min-w-0 grid-cols-2 gap-3",
                live && "sm:grid-cols-3"
              )}
            >
              <label className="min-w-0 font-medium">
                {t(live ? "insights.initialWindow" : "insights.window")}
                <select
                  className={field}
                  value={calendar ?? days}
                  onChange={(e) => {
                    const value = e.target.value
                    if (value === "yesterday" || value === "previous_week")
                      setPeriod(value)
                    else {
                      setPeriod("rolling")
                      setDays(Number(value))
                    }
                  }}
                >
                  {!live && (
                    <>
                      <option value="yesterday">
                        {t("insights.yesterday")}
                      </option>
                      <option value="previous_week">
                        {t("insights.previousWeek")}
                      </option>
                    </>
                  )}
                  {windows.map((n) => (
                    <option value={n} key={n}>
                      {t("insights.days", { count: n })}
                    </option>
                  ))}
                </select>
              </label>
              <label className="min-w-0 font-medium">
                {t("insights.size")}
                <select
                  className={field}
                  value={limit}
                  onChange={(e) => setManualLimit(Number(e.target.value))}
                >
                  {sizes.map((n) => (
                    <option value={n} key={n}>
                      {n}
                    </option>
                  ))}
                </select>
              </label>
              {live && (
                <label className="min-w-0 font-medium">
                  {t("insights.frequency")}
                  <select
                    className={field}
                    value={interval}
                    onChange={(e) => setIntervalMinutes(Number(e.target.value))}
                  >
                    {intervals.map((n) => (
                      <option value={n} key={n}>
                        {t("insights.every" + n)}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
            {preview && (
              <p
                className="-mt-2 text-sm text-muted-foreground"
                aria-live="polite"
              >
                {preview.label}
              </p>
            )}
            <label className="flex flex-wrap items-center gap-2">
              <input
                type="checkbox"
                checked={errors}
                onChange={(e) => setErrors(e.target.checked)}
                className="size-4 accent-primary"
              />
              {t("insights.errorsOnly")}
              {direction === "negative" && (
                <span className="text-xs text-muted-foreground">
                  {t("insights.errorFilterNote")}
                </span>
              )}
            </label>
            <div className="grid min-w-0 gap-2">
              <div
                className={cn(
                  "grid min-w-0 gap-3",
                  showJudge && "sm:grid-cols-2"
                )}
              >
                {connectionField(false)}
                {showJudge && connectionField(true)}
              </div>
              {showJudge && (
                <p
                  id="insight-judge-help"
                  className="text-xs leading-relaxed text-muted-foreground"
                >
                  {t("insights.judgment.help")}
                </p>
              )}
              {needsConfirmation && models.isSuccess && (
                <div className="space-y-2 rounded-lg border bg-muted/40 p-3">
                  <div
                    id="insight-legacy-models"
                    className="text-sm wrap-anywhere"
                  >
                    {legacy.length > 0 && (
                      <p>
                        {t(
                          legacy.some(([, id]) => !available(id))
                            ? "insights.judgment.legacyUnavailable"
                            : "insights.judgment.legacy"
                        )}
                      </p>
                    )}
                    {changedReviewer && (
                      <p>
                        {t("insights.judgment.reviewChange", {
                          name: changedReviewer.name,
                        })}
                      </p>
                    )}
                  </div>
                  <label className="flex items-center gap-2 font-medium">
                    <input
                      type="checkbox"
                      required
                      aria-describedby="insight-legacy-models"
                      checked={confirmed}
                      className="size-4 shrink-0 accent-primary"
                      onChange={(event) => setConfirmed(event.target.checked)}
                    />
                    {t("insights.judgment.confirm")}
                  </label>
                </div>
              )}
              {models.isError ? (
                <p role="alert">
                  {t("insights.modelsFailed")}{" "}
                  <Button
                    type="button"
                    variant="link"
                    size="sm"
                    onClick={() => void models.refetch()}
                  >
                    {t("common.retry")}
                  </Button>
                </p>
              ) : (
                !models.isPending &&
                !options.length && (
                  <p className="mt-2">
                    {t("insights.noModels")}{" "}
                    <Link
                      className="underline"
                      to={`/model-connections?spaceId=${encodeURIComponent(scope.space)}`}
                    >
                      {t("insights.manage")}
                    </Link>
                  </p>
                )
              )}
            </div>
            <div
              className={cn(
                "grid gap-3",
                direction !== "usage" && "md:grid-cols-2 md:gap-5"
              )}
            >
              {direction !== "usage" && (
                <div className="space-y-1">
                  <label className="flex cursor-pointer items-center gap-2 font-medium">
                    <input
                      type="checkbox"
                      className="size-4 shrink-0 accent-primary"
                      aria-describedby="insight-review-help"
                      checked={review}
                      onChange={(event) => {
                        setInvestigate(event.target.checked)
                        setConfirmed(false)
                      }}
                    />
                    {t("insights.review.title")}
                  </label>
                  <p
                    id="insight-review-help"
                    className="pl-6 text-xs leading-relaxed text-muted-foreground"
                  >
                    {t("insights.review.consent")}{" "}
                    {live && t("insights.review.recurring")}
                  </p>
                </div>
              )}
              <div className="space-y-1">
                <label className="flex cursor-pointer items-center gap-2 font-medium">
                  <input
                    type="checkbox"
                    className="size-4 shrink-0 accent-primary"
                    aria-describedby="insight-record-help"
                    checked={recordExecution}
                    onChange={(event) =>
                      setRecordExecution(event.target.checked)
                    }
                  />
                  {t("insights.runs.record")}
                </label>
                <p
                  id="insight-record-help"
                  className="pl-6 text-xs leading-relaxed text-muted-foreground"
                >
                  {t("insights.runs.recordHelp")}{" "}
                  {live && t("insights.runs.recordLive")}
                </p>
              </div>
            </div>
            <p className="text-xs leading-relaxed text-muted-foreground">
              <span className="font-medium text-foreground" aria-live="polite">
                {direction === "usage" ? (
                  t("insights.calls", {
                    calls: maxRequests,
                    size: MODEL_BATCH_SIZE,
                  })
                ) : (
                  <>
                    {t("insights.stageCalls", {
                      batches,
                      size: MODEL_BATCH_SIZE,
                    })}{" "}
                    {t(
                      review
                        ? "insights.review.calls"
                        : "insights.requestLimit",
                      {
                        calls: maxRequests,
                      }
                    )}
                  </>
                )}
              </span>{" "}
              {direction !== "usage" && <>{t("insights.reuseNote")} </>}
              {t("insights.notice", { limit })}{" "}
              {live && (
                <>
                  {t("insights.liveDelay")} {t("insights.billing")}
                </>
              )}
            </p>
          </fieldset>
          {submit.isError && (
            <p role="alert" className="text-destructive">
              {t("insights.createFailed")}
            </p>
          )}
          <DialogFooter>
            <Button
              disabled={submit.isPending}
              type="button"
              variant="outline"
              onClick={close}
            >
              {t("common.cancel")}
            </Button>
            <Button disabled={!canRun || submit.isPending} type="submit">
              {submit.isPending && <LoaderCircle className="animate-spin" />}
              {t("insights.run")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
