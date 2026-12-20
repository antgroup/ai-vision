import { useEffect, useState, type RefObject } from "react"
import { ArrowDownToLine } from "lucide-react"
import { useTranslation } from "react-i18next"
import { Button } from "@/components/ui/button"

export function JumpToBottom({
  viewport,
  input,
}: {
  viewport: RefObject<HTMLDivElement | null>
  input: RefObject<HTMLTextAreaElement | null>
}) {
  const { t } = useTranslation()
  const [visible, setVisible] = useState(false)

  useEffect(() => {
    const pane = viewport.current
    const turn = pane?.querySelector('[role="log"]')?.lastElementChild
    if (!pane || !turn) return
    const update = () => {
      const height = pane.clientHeight
      // Count the latest answer only. A long history of short turns should
      // not add a control to the header.
      setVisible(
        height > 0 &&
          turn.clientHeight > 2 * height &&
          pane.scrollHeight - pane.scrollTop - height > 1
      )
    }
    const observer = new ResizeObserver(update)
    observer.observe(pane)
    observer.observe(turn)
    pane.addEventListener("scroll", update)
    return () => {
      observer.disconnect()
      pane.removeEventListener("scroll", update)
    }
  }, [viewport])

  if (!visible) return null
  const label = t("traceAssistant.jumpToBottom")
  return (
    <Button
      type="button"
      size="xs"
      variant="outline"
      aria-label={label}
      title={label}
      onClick={(event) => {
        const pane = viewport.current
        pane?.scrollTo({ top: pane.scrollHeight })
        // The button disappears. Preserve keyboard focus without opening
        // the software keyboard on a tap.
        if (event.detail === 0) input.current?.focus({ preventScroll: true })
      }}
    >
      <ArrowDownToLine />
      <span className="hidden @lg/header:inline">{label}</span>
    </Button>
  )
}
