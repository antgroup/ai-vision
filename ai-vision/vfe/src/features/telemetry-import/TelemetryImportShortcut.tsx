import { ArrowRight } from "lucide-react"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"

import { canManageTelemetryImport, telemetryImportPath } from "./navigation"

export function TelemetryImportShortcut({
  space,
  spaceId = space?.id,
}: {
  space?: { id: string; role: number; permissions: string[] } | null
  spaceId?: string
}) {
  const { t } = useTranslation()
  if (!spaceId || space?.id !== spaceId || !canManageTelemetryImport(space)) {
    return null
  }
  return (
    <Link
      className="inline-flex max-w-full items-center gap-2 text-sm font-medium text-primary underline-offset-4 hover:underline"
      to={telemetryImportPath(spaceId, { source: "langfuse" })}
    >
      {t("telemetryImport.shortcut")}
      <ArrowRight className="size-4 shrink-0" aria-hidden="true" />
    </Link>
  )
}

export function ExternalLangfuseNotice({
  space,
  spaceId,
}: Parameters<typeof TelemetryImportShortcut>[0]) {
  const { t } = useTranslation()
  return (
    <aside className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 rounded-md border bg-muted/30 px-3 py-2 text-sm text-muted-foreground">
      <p>{t("telemetryImport.externalNotice")}</p>
      <TelemetryImportShortcut space={space} spaceId={spaceId} />
    </aside>
  )
}
