import { useState } from "react"
import { useTranslation } from "react-i18next"
import { ChevronDown, ChevronRight, Folder, FolderOpen } from "lucide-react"
import { cn } from "@/lib/utils"

import type { CategoryOption } from "./management"

export interface DirectoryFolder extends CategoryOption {
  count: number
  selected: boolean
  onSelect: () => void
  children?: DirectoryFolder[]
}

function FolderRow({
  folder,
  initialOpen = true,
}: {
  folder: DirectoryFolder
  initialOpen?: boolean
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(initialOpen)
  const hasChildren = Boolean(folder.children?.length)
  const Icon = hasChildren && open ? FolderOpen : Folder
  const Chevron = open ? ChevronDown : ChevronRight

  return (
    <li className="relative min-w-0">
      <div className="flex items-center gap-0.5 py-0.5">
        {hasChildren ? (
          <button
            type="button"
            aria-label={t(
              open
                ? "diagnose.diagnoser.collapseFolder"
                : "diagnose.diagnoser.expandFolder",
              { name: folder.label }
            )}
            aria-expanded={open}
            onClick={() => setOpen(!open)}
            className="grid size-6 shrink-0 place-items-center rounded-full text-muted-foreground hover:bg-muted hover:text-foreground"
          >
            <Chevron className="size-3.5" />
          </button>
        ) : (
          <span className="w-6 shrink-0" />
        )}
        <button
          type="button"
          aria-current={folder.selected || undefined}
          onClick={folder.onSelect}
          title={folder.label}
          className={cn(
            "flex min-w-0 flex-1 items-center gap-2 rounded-full px-2.5 py-1.5 text-left text-sm hover:bg-muted/60",
            folder.selected && "bg-muted font-medium"
          )}
        >
          <Icon className="size-4 shrink-0 text-muted-foreground" />
          <span className="truncate">{folder.label}</span>
          <span className="ml-auto pl-1 text-xs text-muted-foreground tabular-nums">
            {folder.count}
          </span>
        </button>
      </div>
      {hasChildren && open && (
        <ul className="ml-3 border-l border-border pl-1.5 [&>li]:before:absolute [&>li]:before:top-[1.125rem] [&>li]:before:-left-1.5 [&>li]:before:w-1.5 [&>li]:before:border-t [&>li]:before:border-border">
          {folder.children?.map((child) => (
            <FolderRow key={child.key} folder={child} />
          ))}
        </ul>
      )}
    </li>
  )
}

export function DiagnoserDirectory({
  root,
  visible,
}: {
  root: DirectoryFolder
  visible: boolean
}) {
  const { t } = useTranslation()
  const [initialOpen] = useState(
    () => window.matchMedia("(min-width: 1024px)").matches
  )
  const title = t("diagnose.diagnoser.directory")
  return (
    <nav
      id="diagnoser-directory"
      hidden={!visible}
      aria-label={title}
      className="min-w-0 self-start rounded-2xl border bg-card p-3 lg:sticky lg:top-3 lg:col-start-1 lg:row-span-2 lg:row-start-1"
    >
      <h2 className="mb-2 px-2 text-xs font-semibold text-muted-foreground">
        {title}
      </h2>
      <ul className="max-h-[45dvh] overflow-y-auto lg:max-h-[calc(100dvh-13rem)]">
        <FolderRow folder={root} initialOpen={initialOpen} />
      </ul>
    </nav>
  )
}
