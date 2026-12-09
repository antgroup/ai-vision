import { useState } from "react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { updateDiagnoser } from "../diagnoserApi"
import { builtinRuleSource } from "../builtinDiagnoserPolicy"
import type { DiagnoserDTO } from "../types"
import { ManagementStatusSelect } from "./ManagementFields"
import { managementStatus } from "./management"

export function DiagnoserStatusDialog({
  target,
  name,
  onClose,
}: {
  target: DiagnoserDTO
  name: string
  onClose: () => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const original = managementStatus(target.spec.status)
  const [status, setStatus] = useState(original)
  const save = useMutation({
    mutationFn: () =>
      updateDiagnoser(
        target.space_uuid,
        target.uuid,
        target.type === "custom" && !builtinRuleSource(target.spec)
          ? { spec_patch: { status } }
          : { spec: { status } },
        target.agent_uuid
      ),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: ["diagnosers", target.space_uuid, target.agent_uuid],
      })
    },
  })
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !save.isPending) onClose()
      }}
    >
      <DialogContent size="compact">
        <DialogHeader>
          <DialogTitle className="break-words">
            {t("diagnose.diagnoser.management.changeStatusTitle", { name })}
          </DialogTitle>
          <DialogDescription>
            {t("diagnose.diagnoser.management.statusHelp")}
          </DialogDescription>
        </DialogHeader>
        <ManagementStatusSelect
          status={status}
          onStatus={setStatus}
          disabled={save.isPending}
        />
        {save.isError && (
          <p role="alert" className="text-sm text-destructive">
            {save.error.message}
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" disabled={save.isPending} onClick={onClose}>
            {t("common.cancel")}
          </Button>
          <Button
            disabled={
              save.isPending || status === original || status === "unknown"
            }
            onClick={() => save.mutate(undefined, { onSuccess: onClose })}
          >
            {t("common.save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
