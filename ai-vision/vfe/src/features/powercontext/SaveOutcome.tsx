import { useState } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import { useSpace } from "@/contexts/SpaceContext"
import { ApiBusinessError } from "@/lib/api"
import {
  Dialog,
  DialogTitle,
  DialogHeader,
  DialogDescription,
} from "@/components/ui/dialog"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { Button } from "@/components/ui/button"
import { integrationPath, outcomeAction, type Preview } from "./api"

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
  const [open, setOpen] = useState(false)
  if (
    currentSpace?.id !== space ||
    !currentSpace.permissions?.includes("telemetry.trace.read_sensitive")
  )
    return null
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
        {t("pcOutcome.save")}
      </Button>
      {open && (
        <PreviewDialog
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

function PreviewDialog({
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
  const preview = useQuery({
    queryKey: ["powercontext-preview", path],
    queryFn: () => outcomeAction<Preview>(path, "preview", {}),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  })
  const submit = useMutation({
    mutationFn: (source_id: string) =>
      outcomeAction<{ source_id: string; scope_id: string }>(path, "submit", {
        source_id,
      }),
    onSettled: () =>
      qc.invalidateQueries({ queryKey: ["powercontext-binding", space] }),
  })
  const data = preview.data
  return (
    <DialogContent size="form" className="max-h-[85vh] overflow-y-auto">
      <DialogHeader>
        <DialogTitle>
          {t(submit.isSuccess ? "pcOutcome.submitted" : "pcOutcome.preview")}
        </DialogTitle>
        <DialogDescription>
          {data?.agent ?? t("pcOutcome.save")}
        </DialogDescription>
      </DialogHeader>
      {preview.isLoading && <p role="status">{t("pcOutcome.loading")}</p>}
      {preview.error && (
        <div role="alert">
          {preview.error.message}{" "}
          {preview.error instanceof ApiBusinessError &&
            preview.error.statusCode === 409 &&
            currentSpace?.permissions.includes("space.settings.manage") && (
              <Link
                className="underline"
                to={`/powercontext?spaceId=${space}&agent_uuid=${agent}`}
              >
                {t("pcOutcome.settings")}
              </Link>
            )}
        </div>
      )}
      {submit.isSuccess ? (
        <dl className="space-y-2 text-sm">
          <dt>Scope ID</dt>
          <dd className="font-mono break-all">{submit.data.scope_id}</dd>
          <dt>Source ID</dt>
          <dd className="font-mono break-all">{submit.data.source_id}</dd>
        </dl>
      ) : (
        data && (
          <>
            <dl className="space-y-3 text-sm">
              <dt className="font-medium">{t("pcOutcome.target")}</dt>
              <dd className="break-all">
                {data.server} ·{" "}
                {data.scope?.id ??
                  t("pcOutcome.autoTarget", { agent: data.agent })}
              </dd>
              <dt className="font-medium">{t("pcOutcome.question")}</dt>
              <dd className="break-words whitespace-pre-wrap">
                {data.outcome.objective}
              </dd>
              <dt className="font-medium">{t("pcOutcome.reply")}</dt>
              <dd className="break-words whitespace-pre-wrap">
                {data.outcome.summary}
              </dd>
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
                    <li className="break-words whitespace-pre-wrap" key={i}>
                      {item.text}
                    </li>
                  ))}
                </ul>
              </dd>
            </dl>
            {submit.error && <p role="alert">{submit.error.message}</p>}
            <div className="flex justify-end gap-2">
              {submit.isError && (
                <Button
                  variant="outline"
                  onClick={() => {
                    submit.reset()
                    void preview.refetch()
                  }}
                >
                  {t("pcOutcome.reload")}
                </Button>
              )}
              <Button
                disabled={submit.isPending || preview.isFetching}
                onClick={() => submit.mutate(data.source_id)}
              >
                {t("pcOutcome.confirm")}
              </Button>
            </div>
          </>
        )
      )}
    </DialogContent>
  )
}
