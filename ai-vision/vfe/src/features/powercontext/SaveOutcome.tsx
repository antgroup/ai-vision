import { useState } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import { isServiceIdentityAgent, useAgent } from "@/contexts/AgentContext"
import { useSpace } from "@/contexts/SpaceContext"
import { powerContextUrl } from "@/labs/memory/memoryNavigation"
import { ApiBusinessError } from "@/lib/api"
import {
  Dialog,
  DialogClose,
  DialogTrigger,
  DialogFooter,
  DialogTitle,
  DialogHeader,
  DialogDescription,
} from "@/components/ui/dialog"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import {
  integrationPath,
  createAgentScope,
  outcomeAction,
  saveBinding,
  type Preview,
} from "./api"

function writeDialogProps(pending: boolean) {
  function preventDismiss(event: Event) {
    if (pending) event.preventDefault()
  }
  return {
    showCloseButton: !pending,
    onEscapeKeyDown: preventDismiss,
    onInteractOutside: preventDismiss,
  }
}

export function SaveOutcome({
  space,
  agent,
  trace,
}: {
  space: string
  agent: string
  trace: string
}) {
  const { t } = useTranslation()
  const { currentSpace } = useSpace()
  const { agents, agentTypes } = useAgent()
  const [open, setOpen] = useState(false)
  const reportingAgent = agents.find((item) => item.uuid === agent)
  if (
    currentSpace?.id !== space ||
    (reportingAgent && isServiceIdentityAgent(reportingAgent, agentTypes)) ||
    !currentSpace.permissions?.includes("telemetry.trace.read_sensitive")
  )
    return null
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm">
          {t("pcOutcome.save")}
        </Button>
      </DialogTrigger>
      {open && (
        <SaveDialog
          key={JSON.stringify([space, agent, trace])}
          path={
            integrationPath(space, agent) +
            "/traces/" +
            encodeURIComponent(trace)
          }
          space={space}
          agent={agent}
        />
      )}
    </Dialog>
  )
}

function SaveDialog({
  path,
  space,
  agent,
}: {
  path: string
  space: string
  agent: string
}) {
  const { t } = useTranslation()
  const { currentSpace } = useSpace()
  const qc = useQueryClient()
  const canBind =
    currentSpace?.permissions.includes("space.settings.manage") ?? false
  const preview = useQuery({
    queryKey: ["powercontext-preview", path],
    queryFn: () => outcomeAction<Preview>(path, "preview", {}),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  const data = preview.data
  const [targetChanged, setTargetChanged] = useState(false)
  const submit = useMutation({
    mutationFn: (sourceId: string) =>
      outcomeAction<{ source_id: string; scope_id: string }>(path, "submit", {
        source_id: sourceId,
      }),
  })
  const busy = submit.isPending || preview.fetchStatus !== "idle"
  const status =
    submit.error && "statusCode" in submit.error
      ? submit.error.statusCode
      : undefined
  const needsRefresh = status === 409 || status === 403 || status === 422
  const stale =
    status === 409 &&
    !(submit.error instanceof ApiBusinessError && submit.error.data)

  async function refreshPreview() {
    const refreshed = await preview.refetch()
    if (!refreshed.isSuccess) return
    setTargetChanged(
      !!refreshed.data.scope &&
        (refreshed.data.server !== data?.server ||
          refreshed.data.scope.id !== data?.scope?.id)
    )
    submit.reset()
  }

  if (data && !data.scope && !preview.isError) {
    return (
      <FirstBindingDialog
        agent={data.agent}
        server={data.server}
        canBind={canBind}
        onReload={() => void preview.refetch()}
        onBind={async (scopeId) => {
          const bindingPath = integrationPath(space, agent) + "/binding"
          if (scopeId === null) {
            await createAgentScope(bindingPath, data.revision)
          } else {
            await saveBinding(bindingPath, {
              server: data.server,
              scope_id: scopeId,
              revision: data.revision,
            })
          }
          void qc.invalidateQueries({
            queryKey: ["powercontext-binding", space],
          })
          await preview.refetch()
        }}
      />
    )
  }
  return (
    <DialogContent
      size={data ? "detail" : "form"}
      {...writeDialogProps(submit.isPending)}
      className="flex flex-col gap-4 [overflow-wrap:anywhere]"
    >
      <DialogHeader className="shrink-0 pr-10">
        <DialogTitle>
          {t(
            submit.isSuccess
              ? "pcOutcome.submitted"
              : data
                ? "pcOutcome.preview"
                : "pcOutcome.save"
          )}
        </DialogTitle>
        <DialogDescription className="truncate">
          {data?.agent ??
            (preview.isLoading
              ? t("pcOutcome.loading")
              : t("pcOutcome.settings"))}
        </DialogDescription>
      </DialogHeader>
      {preview.error && (
        <div role="alert">
          {preview.error.message}{" "}
          {preview.error instanceof ApiBusinessError &&
            preview.error.statusCode === 409 &&
            canBind && (
              <Link
                className="underline"
                to={powerContextUrl(
                  new URLSearchParams({
                    spaceId: space,
                    agent_uuid: agent,
                  }).toString()
                )}
              >
                {t("pcOutcome.settings")}
              </Link>
            )}
        </div>
      )}
      {preview.isError && !data?.scope && (
        <DialogFooter>
          <Button disabled={busy} onClick={() => void preview.refetch()}>
            {t("pcOutcome.reload")}
          </Button>
        </DialogFooter>
      )}
      {submit.isSuccess ? (
        <dl className="space-y-2 text-sm">
          <dt>Scope ID</dt>
          <dd className="font-mono break-all">{submit.data.scope_id}</dd>
          <dt>Source ID</dt>
          <dd className="font-mono break-all">{submit.data.source_id}</dd>
        </dl>
      ) : (
        data?.scope && (
          <>
            <dl
              key={data.source_id}
              className="min-h-0 space-y-3 overflow-y-auto overscroll-contain text-sm"
            >
              <dt className="font-medium">
                {targetChanged && (
                  <p role="status" className="mb-3 rounded-lg bg-muted p-3">
                    {t("pcOutcome.targetChanged")}
                  </p>
                )}
                {t("pcOutcome.target")}
              </dt>
              <dd className="break-all">
                {data.server} · {data.scope.id}
              </dd>
              <dt className="font-medium">{t("pcOutcome.question")}</dt>
              <dd className="whitespace-pre-wrap">{data.outcome.objective}</dd>
              <dt className="font-medium">{t("pcOutcome.reply")}</dt>
              <dd className="whitespace-pre-wrap">{data.outcome.summary}</dd>
              <dt className="font-medium">{t("pcOutcome.status")}</dt>
              <dd>
                {t(
                  data.outcome.status === "failed"
                    ? "pcOutcome.failed"
                    : "pcOutcome.unknown"
                )}
              </dd>
              <dt className="font-medium">{t("pcOutcome.observations")}</dt>
              <dd>
                <ul className="space-y-2">
                  {data.outcome.observations.map((item, i) => (
                    <li className="whitespace-pre-wrap" key={i}>
                      {item.text}
                    </li>
                  ))}
                </ul>
              </dd>
            </dl>
            {submit.error && !preview.error && (
              <p role="alert" className="text-sm text-destructive">
                {stale ? t("pcOutcome.previewStale") : submit.error.message}
              </p>
            )}
            <DialogFooter className="shrink-0 flex-row flex-wrap justify-end border-t pt-4">
              <DialogClose asChild>
                <Button variant="outline" disabled={submit.isPending}>
                  {t("common.cancel")}
                </Button>
              </DialogClose>
              {(submit.isError || preview.isError) && (
                <Button
                  variant="outline"
                  disabled={busy}
                  onClick={refreshPreview}
                >
                  {t("pcOutcome.reload")}
                </Button>
              )}
              <Button
                disabled={busy || preview.isError || needsRefresh}
                onClick={() => submit.mutate(data.source_id)}
              >
                {t("pcOutcome.confirm")}
              </Button>
            </DialogFooter>
          </>
        )
      )}
    </DialogContent>
  )
}

function FirstBindingDialog({
  agent,
  server,
  canBind,
  onBind,
  onReload,
}: {
  agent: string
  server: string
  canBind: boolean
  onBind: (scopeId: string | null) => Promise<void>
  onReload: () => void
}) {
  const { t } = useTranslation()
  const [existing, setExisting] = useState(false)
  const [scopeId, setScopeId] = useState("")
  const binding = useMutation({ mutationFn: onBind })
  const busy = binding.isPending
  const ready = !busy && (!existing || (canBind && !!scopeId.trim()))
  return (
    <DialogContent
      size="form"
      {...writeDialogProps(busy)}
      className="flex flex-col [overflow-wrap:anywhere]"
    >
      <DialogHeader className="shrink-0 pr-10">
        <DialogTitle>{t("pcOutcome.firstBinding")}</DialogTitle>
        <DialogDescription>
          {t("pcOutcome.firstBindingHint", { agent })}
        </DialogDescription>
      </DialogHeader>
      <form
        className="flex min-h-0 flex-col gap-5"
        onSubmit={(event) => {
          event.preventDefault()
          if (ready) binding.mutate(existing ? scopeId.trim() : null)
        }}
      >
        <div className="min-h-0 space-y-3 overflow-y-auto overscroll-contain p-1">
          <p className="text-sm text-muted-foreground">
            PowerContext Server · {server}
          </p>
          <fieldset disabled={busy} className="min-w-0 space-y-3">
            <legend className="sr-only">{t("pcOutcome.target")}</legend>
            {[false, true].map((useExisting) => {
              const title = t(
                useExisting
                  ? "pcOutcome.existingScope"
                  : "pcOutcome.createScope"
              )
              return (
                <label
                  key={title}
                  className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 transition-colors hover:bg-muted/40 has-checked:border-foreground/40 has-checked:bg-muted/60 has-disabled:cursor-not-allowed"
                >
                  <input
                    type="radio"
                    name="pc-scope"
                    aria-label={title}
                    className="mt-0.5 size-4 shrink-0 accent-foreground"
                    checked={existing === useExisting}
                    disabled={useExisting && !canBind}
                    onChange={() => {
                      binding.reset()
                      setExisting(useExisting)
                    }}
                  />
                  <span className="grid gap-1">
                    <span className="font-medium">{title}</span>
                    <span className="text-xs leading-relaxed text-muted-foreground">
                      {useExisting
                        ? t(
                            canBind
                              ? "pcOutcome.scopeHint"
                              : "pcOutcome.bindingAdmin"
                          )
                        : t("pcOutcome.autoTarget", { agent })}
                    </span>
                  </span>
                </label>
              )
            })}
          </fieldset>
          {existing && (
            <label className="grid gap-2">
              Scope ID
              <Input
                value={scopeId}
                autoComplete="off"
                spellCheck={false}
                required
                placeholder={t("pcOutcome.scopePlaceholder")}
                disabled={busy}
                onChange={(event) => {
                  binding.reset()
                  setScopeId(event.target.value)
                }}
              />
            </label>
          )}
          {binding.error && (
            <p role="alert" className="text-sm text-destructive">
              {binding.error.message}
            </p>
          )}
        </div>
        <DialogFooter className="shrink-0 flex-row flex-wrap justify-end">
          <DialogClose asChild>
            <Button type="button" variant="outline" disabled={busy}>
              {t("common.cancel")}
            </Button>
          </DialogClose>
          {binding.error instanceof ApiBusinessError &&
            binding.error.statusCode === 409 && (
              <Button
                type="button"
                variant="outline"
                onClick={() => {
                  binding.reset()
                  onReload()
                }}
              >
                {t("pcOutcome.reload")}
              </Button>
            )}
          <Button type="submit" disabled={!ready}>
            {t(busy ? "pcOutcome.binding" : "pcOutcome.bindAndPreview")}
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  )
}
