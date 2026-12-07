import {
  useId,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react"
import { useTranslation } from "react-i18next"
import { type GroupImperativeHandle, type Layout } from "react-resizable-panels"
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
} from "@/components/ui/resizable"
import { cn } from "@/lib/utils"

type ViewMode = "tree" | "graph" | "timeline"
type SplitDrag = { pointerId: number; clientX: number; width?: number }
const DEFAULT_LEFT: Record<ViewMode, number> = {
  tree: 35,
  graph: 60,
  timeline: 55,
}
const storageKey = (view: ViewMode) => `aivision.trace.split.v1.${view}`
const narrowQuery = "(max-width: 1023px)"

function subscribe(onChange: () => void) {
  const media = window.matchMedia(narrowQuery)
  media.addEventListener("change", onChange)
  return () => media.removeEventListener("change", onChange)
}

function readLayout(
  view: ViewMode,
  navigationId: string,
  detailId: string
): Layout {
  let left = DEFAULT_LEFT[view]
  try {
    const saved = localStorage.getItem(storageKey(view))
    const value = saved?.trim() ? Number(saved) : NaN
    if (Number.isFinite(value) && value > 0 && value < 100) left = value
  } catch {
    // Layout remains usable when browser storage is unavailable.
  }
  return { [navigationId]: left, [detailId]: 100 - left }
}

function saveWidth(view: ViewMode, width: number) {
  try {
    localStorage.setItem(storageKey(view), String(width))
  } catch {
    // Resizing still works without persistence.
  }
}

/** Keep both panes mounted during resizing so selection, scroll and graph zoom survive. */
export function TraceDetailLayout({
  viewMode,
  callListOpen,
  filtersExpanded,
  hasContentIndex,
  navigation,
  children,
}: {
  viewMode: ViewMode
  callListOpen: boolean
  filtersExpanded: boolean
  hasContentIndex: boolean
  navigation: ReactNode
  children: ReactNode
}) {
  const { t } = useTranslation()
  const narrow = useSyncExternalStore(
    subscribe,
    () => window.matchMedia(narrowQuery).matches,
    () => false
  )
  const id = useId()
  const navigationId = `${id}-navigation`
  const detailId = `${id}-detail`
  const group = useRef<GroupImperativeHandle>(null)
  const element = useRef<HTMLDivElement>(null)
  const activeDrag = useRef<SplitDrag | null>(null)
  const keyboard = useRef(false)
  const [initialLayout] = useState(() =>
    readLayout(viewMode, navigationId, detailId)
  )

  useLayoutEffect(() => {
    activeDrag.current = null
    keyboard.current = false
    const restore = () => {
      const left = callListOpen ? (filtersExpanded ? 45 : 35) : 0
      group.current?.setLayout(
        narrow
          ? { [navigationId]: left, [detailId]: 100 - left }
          : readLayout(viewMode, navigationId, detailId)
      )
    }
    restore()
    // The panel group's ResizeObserver refreshes its pixel constraints during
    // this same delivery. Apply the preference after both observers have run.
    let frame = 0
    let pending = false
    const schedule = () => {
      pending = true
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => {
        if (activeDrag.current || keyboard.current) return
        pending = false
        restore()
      })
    }
    const finishPointer = (event: PointerEvent) => {
      const drag = activeDrag.current
      if (!drag || drag.pointerId !== event.pointerId) return
      if (event.type === "pointerup" && drag.width !== undefined)
        saveWidth(viewMode, drag.width)
      activeDrag.current = null
      if (pending) schedule()
    }
    // Compare the same movement across the panel library's document handler.
    const beforeMove = new WeakMap<PointerEvent, number>()
    const startMove = (event: PointerEvent) => {
      const drag = activeDrag.current
      if (!drag || drag.pointerId !== event.pointerId) return
      if (!event.buttons) return finishPointer(event)
      if (drag.clientX === event.clientX) return
      drag.clientX = event.clientX
      const width = group.current?.getLayout()[navigationId]
      if (width !== undefined) beforeMove.set(event, width)
    }
    const finishMove = (event: PointerEvent) => {
      const drag = activeDrag.current
      const before = beforeMove.get(event)
      if (!drag || drag.pointerId !== event.pointerId || before === undefined)
        return
      const after = group.current?.getLayout()[navigationId]
      if (after !== undefined && after !== before) drag.width = after
    }
    const finishKey = () => {
      if (!keyboard.current) return
      keyboard.current = false
      if (pending) schedule()
    }
    const observer = new ResizeObserver(schedule)
    if (element.current) observer.observe(element.current)
    window.addEventListener("pointermove", startMove, true)
    window.addEventListener("pointermove", finishMove)
    window.addEventListener("pointerup", finishPointer, true)
    window.addEventListener("pointercancel", finishPointer, true)
    window.addEventListener("keydown", finishKey)
    return () => {
      observer.disconnect()
      cancelAnimationFrame(frame)
      window.removeEventListener("pointermove", startMove, true)
      window.removeEventListener("pointermove", finishMove)
      window.removeEventListener("pointerup", finishPointer, true)
      window.removeEventListener("pointercancel", finishPointer, true)
      window.removeEventListener("keydown", finishKey)
    }
  }, [viewMode, narrow, callListOpen, filtersExpanded, navigationId, detailId])

  return (
    <ResizablePanelGroup
      groupRef={group}
      elementRef={element}
      defaultLayout={initialLayout}
      orientation={narrow ? "vertical" : "horizontal"}
      disabled={narrow}
      onLayoutChanged={(layout) => {
        if (keyboard.current) saveWidth(viewMode, layout[navigationId])
      }}
      resizeTargetMinimumSize={{ fine: 8, coarse: 24 }}
      className={cn(
        "min-h-0 min-w-0 flex-1 max-lg:touch-auto!",
        // Reserve room for span rows after the controls and content tags,
        // while keeping the detail visible in a short window.
        callListOpen && [
          filtersExpanded &&
            "max-lg:[&>[data-trace-detail-pane=navigation]]:min-h-[min(22rem,45dvh,50%)]!",
          !filtersExpanded &&
            (hasContentIndex
              ? "max-lg:[&>[data-trace-detail-pane=navigation]]:min-h-[min(20rem,45dvh,55%)]!"
              : "max-lg:[&>[data-trace-detail-pane=navigation]]:min-h-[min(16rem,35dvh,50%)]!"),
        ]
      )}
      data-trace-detail-split="true"
    >
      <ResizablePanel
        id={navigationId}
        data-trace-detail-pane="navigation"
        minSize={narrow ? "0%" : "320px"}
        className="h-full min-h-0 min-w-0 overflow-hidden"
      >
        {navigation}
      </ResizablePanel>
      <ResizableHandle
        aria-label={t("traceDetail.resizePanes")}
        title={t("traceDetail.resizePanesHint")}
        data-trace-detail-resize="true"
        className={
          narrow
            ? "hidden"
            : "w-2 bg-muted/40 transition-colors hover:bg-primary/20 focus-visible:bg-primary/20"
        }
        withHandle
        disableDoubleClick
        onPointerDownCapture={(event) => {
          if (
            narrow ||
            activeDrag.current ||
            !event.isPrimary ||
            event.button !== 0
          )
            return
          activeDrag.current = {
            pointerId: event.pointerId,
            clientX: event.clientX,
          }
        }}
        onKeyDownCapture={(event) => {
          if (
            !narrow &&
            ["ArrowLeft", "ArrowRight", "Home", "End", "Enter"].includes(
              event.key
            )
          ) {
            keyboard.current = true
          }
        }}
        onDoubleClick={() => {
          // The default can be clamped to the current width. Reset the
          // preference even if setLayout does not emit a change.
          activeDrag.current = null
          keyboard.current = false
          try {
            localStorage.removeItem(storageKey(viewMode))
          } catch {
            // Apply the default even when browser storage is unavailable.
          }
          const left = DEFAULT_LEFT[viewMode]
          group.current?.setLayout({
            [navigationId]: left,
            [detailId]: 100 - left,
          })
        }}
      />
      <ResizablePanel
        id={detailId}
        data-trace-detail-pane="detail"
        minSize={narrow ? "0%" : "400px"}
        className="h-full min-h-0 min-w-0 overflow-hidden border-l"
      >
        {children}
      </ResizablePanel>
    </ResizablePanelGroup>
  )
}
