import { useState } from "react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { updateDiagnoser } from "../diagnoseApi"
import type { DiagnoserDTO } from "../types"
import { ManagementFields } from "./ManagementFields"
import {
  categoryPath,
  changedSpecFields,
  managementStatus,
  type CategoryOption,
} from "./management"

export function DirectorySettings({
  target,
  options,
}: {
  target: DiagnoserDTO
  options: CategoryOption[]
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  // Compare against the values shown when editing began, even after a refetch.
  const [initial, setInitial] = useState<{
    category_path: string[]
    status: ReturnType<typeof managementStatus>
  } | null>(null)
  const [path, setPath] = useState(categoryPath(target.spec))
  const [status, setStatus] = useState(managementStatus(target.spec.status))
  const changes = changedSpecFields(initial ?? {}, {
    category_path: path,
    status,
  })
  const mutation = useMutation({
    mutationFn: () =>
      updateDiagnoser(
        target.space_uuid,
        target.uuid,
        { spec: changes },
        target.agent_uuid
      ),
    onSuccess: () => {
      setInitial(null)
      client.invalidateQueries({ queryKey: ["diagnosers"] })
    },
    onError: (error: Error) => toast.error(error.message),
  })
  if (!initial)
    return (
      <Button
        variant="outline"
        size="sm"
        className="mt-3"
        onClick={() => {
          const initialPath = categoryPath(target.spec)
          const initialStatus = managementStatus(target.spec.status)
          setInitial({ category_path: initialPath, status: initialStatus })
          setPath(initialPath)
          setStatus(initialStatus)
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
        categoryRequired={initial.category_path.length > 0}
      />
      <div className="flex gap-2">
        <Button
          size="sm"
          disabled={
            mutation.isPending ||
            !Object.keys(changes).length ||
            (!path.length && initial.category_path.length > 0) ||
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
          onClick={() => setInitial(null)}
        >
          {t("common.cancel")}
        </Button>
      </div>
    </div>
  )
}
