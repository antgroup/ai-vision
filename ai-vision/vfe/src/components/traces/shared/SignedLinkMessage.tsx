import { useTranslation } from "react-i18next"

import { Button } from "@/components/ui/button"

export function SignedLinkMessage({
  title,
  message,
  onClose,
  onRetry,
}: {
  title: string
  message: string
  onClose?: () => void
  onRetry?: () => void
}) {
  const { t } = useTranslation()

  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-6">
      <div className="w-full max-w-xl rounded-lg border bg-card p-6 text-center shadow-sm">
        <h1 className="text-lg font-semibold text-foreground">{title}</h1>
        <p className="mt-2 text-sm text-muted-foreground">{message}</p>
        {onRetry || onClose ? (
          <div className="mt-4 flex flex-wrap justify-center gap-2">
            {onRetry ? (
              <Button onClick={onRetry}>{t("common.retry")}</Button>
            ) : null}
            {onClose ? (
              <Button variant="outline" onClick={onClose}>
                {t("common.close")}
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  )
}
