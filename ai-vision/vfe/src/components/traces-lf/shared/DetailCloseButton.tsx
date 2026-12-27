import { X } from "lucide-react"
import { useTranslation } from "react-i18next"
import { Button } from "@/components/ui/button"

// The sheet focuses this button before the toolbar loads. A tooltip would
// consume the first Escape instead of letting it dismiss the sheet.
export function DetailCloseButton({
  onClose,
  size = "icon",
}: {
  onClose: () => void
  size?: "icon" | "icon-sm"
}) {
  const { t } = useTranslation()
  return (
    <Button
      type="button"
      variant="ghost"
      size={size}
      aria-label={t("common.close")}
      onClick={onClose}
    >
      <X className="size-4" />
    </Button>
  )
}
