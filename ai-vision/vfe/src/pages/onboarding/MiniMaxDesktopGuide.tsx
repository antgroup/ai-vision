import { useState } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { writeClipboardText } from "@/lib/clipboard"

export interface MiniMaxDesktopGrant {
  base_url: string
  space_id: string
  agent_uuid: string
  installation_token: string
}

export function MiniMaxDesktopGuide({
  download,
  grant,
}: {
  download: { url: string; sha256: string }
  grant?: MiniMaxDesktopGrant
}) {
  const { t } = useTranslation()
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    if (!grant) return
    try {
      await writeClipboardText(JSON.stringify(grant))
      setCopied(true)
    } catch {
      toast.error(t("common.copyFailed"))
    }
  }
  return (
    <div className="space-y-3 text-sm">
      <p>{t("agentAccess.minimaxDesktop.requirements")}</p>
      {/^\/api\/public\/onboarding\/plugins\/minimax-code\/[\w.-]+\/aivision-minimax-[\w.-]+\.zip$/.test(
        download.url
      ) && (
        <a
          href={download.url}
          download
          className="font-medium text-primary underline underline-offset-4"
        >
          {t("agentAccess.minimaxDesktop.download")}
        </a>
      )}
      <p className="text-xs break-all text-muted-foreground">
        SHA-256 <code>{download.sha256}</code>
      </p>
      <p>{t("agentAccess.minimaxDesktop.install")}</p>
      <p>{t("agentAccess.minimaxDesktop.bind")}</p>
      {grant && (
        <Button type="button" variant="outline" onClick={copy}>
          {t(copied ? "common.copied" : "agentAccess.minimaxDesktop.copy")}
        </Button>
      )}
    </div>
  )
}
