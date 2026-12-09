import { useState } from "react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { updateDiagnoser } from "../diagnoseApi"
import type { DiagnoserDTO } from "../types"
import { ManagementFields } from "./ManagementFields"
import { categoryPath, managementStatus } from "./management"

export function DirectorySettings({
  target,
  options,
}: {
  target: DiagnoserDTO
  options: string[][]
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [editing, setEditing] = useState(false)
  const [path, setPath] = useState(categoryPath(target.spec))
  const [status, setStatus] = useState(managementStatus(target.spec.status))
  const mutation = useMutation({
    mutationFn: () =>
      updateDiagnoser(
        target.space_uuid,
        target.uuid,
        {
          spec: {
            category_path: path.map((part) => part.trim()),
            ...(status === "unknown" ? {} : { status }),
          },
        },
        target.agent_uuid
      ),
    onSuccess: () => {
      setEditing(false)
      client.invalidateQueries({ queryKey: ["diagnosers"] })
    },
    onError: (error: Error) => toast.error(error.message),
  })
  if (!editing)
    return (
      <Button
        variant="outline"
        size="sm"
        className="mt-3"
        onClick={() => {
          setPath(categoryPath(target.spec))
          setStatus(managementStatus(target.spec.status))
          setEditing(true)
        }}
      >
        {t("diagnose.diagnoser.management.editDirectory")}
      </Button>
    )
  return (
    <div className="mt-3 grid gap-2 rounded-xl border p-3">
      <ManagementFields
        path={path}
        onPath={setPath}
        status={status}
        onStatus={setStatus}
        options={options}
      />
      <div className="flex gap-2">
        <Button
          size="sm"
          disabled={
            mutation.isPending ||
            !path.length ||
            !path.every((part) => part.trim())
          }
          onClick={() => mutation.mutate()}
        >
          {t("common.save")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={mutation.isPending}
          onClick={() => setEditing(false)}
        >
          {t("common.cancel")}
        </Button>
      </div>
    </div>
  )
}
