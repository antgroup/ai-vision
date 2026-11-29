import { useTranslation } from "react-i18next"
import { Link2 } from "lucide-react"

import { formatShareExpiration } from "./shared/shareExpiration"

interface ShareBannerProps {
  sharerName: string
  createdAt: string
  expiresAt?: string | null
}

export function ShareBanner({
  sharerName,
  createdAt,
  expiresAt,
}: ShareBannerProps) {
  const { t, i18n } = useTranslation()
  const expiration = formatShareExpiration(expiresAt, i18n.resolvedLanguage)

  const formattedDate = (() => {
    try {
      return new Date(createdAt).toLocaleString(i18n?.resolvedLanguage)
    } catch {
      return createdAt
    }
  })()

  return (
    <div className="flex shrink-0 items-center gap-2 border-b bg-muted/50 px-4 py-2 text-xs text-muted-foreground">
      <Link2 className="size-3.5 shrink-0" />
      <span>
        {t("share.banner", { name: sharerName, time: formattedDate })}
        {expiration && <> · {t("share.expiresAt", { time: expiration })}</>}
      </span>
    </div>
  )
}
