import { useTranslation } from "react-i18next"

import { cn } from "@/lib/utils"
import { mcpFailures } from "./mcpFailures"
import type { McpOverview, McpServer } from "./types"

export function McpFailureBreakdown({
  servers,
  overview,
  truncated,
  onOpen,
}: {
  servers: McpServer[]
  overview: McpOverview
  truncated: boolean
  onOpen: (serverId: string) => void
}) {
  const { t, i18n } = useTranslation()
  const { rows, total, partial } = mcpFailures(servers, overview, truncated)
  if (!total && !partial) return null
  const lang = i18n.resolvedLanguage
  const share = new Intl.NumberFormat(lang, {
    style: "percent",
    maximumSignificantDigits: 4,
  })
  const title = t("labs.mcp.overview.failedCalls")
  return (
    <section
      aria-label={title}
      className="flex flex-col gap-3 rounded-xl border border-border bg-[var(--color-bg-page)] px-4 py-3 sm:flex-row sm:items-center sm:gap-6"
    >
      <div className="flex shrink-0 flex-wrap items-baseline gap-2 sm:border-r sm:border-border sm:pr-6">
        <h2 className="text-xs leading-5 font-medium text-[var(--color-text-description)]">
          {title}
        </h2>
        {total > 0 && (
          <span className="font-stats text-lg leading-6 font-semibold text-[var(--color-error)]">
            {total.toLocaleString(lang)}
          </span>
        )}
        {partial && (
          <span className="inline-flex h-5 items-center rounded-[6px] bg-[var(--color-bg-hover)] px-1.5 text-xs text-[var(--color-text-description)]">
            {t("labs.mcp.overview.partial")}
          </span>
        )}
      </div>
      {rows.length > 0 && (
        <ol
          className={cn(
            "grid min-w-0 flex-1 gap-x-6 gap-y-3",
            rows.length === 2 && "sm:grid-cols-2",
            rows.length === 3 && "md:grid-cols-3",
            rows.length === 4 && "sm:grid-cols-2 lg:grid-cols-4"
          )}
        >
          {rows.map(({ serverId, count }) => (
            <li
              key={serverId === null ? "other" : "server:" + serverId}
              className="min-w-0 space-y-1.5"
            >
              <div className="flex items-baseline gap-2 text-xs leading-5">
                {serverId === null ? (
                  <span className="truncate font-medium text-[var(--color-text-secondary)]">
                    {t("labs.mcp.overview.other")}
                  </span>
                ) : (
                  <button
                    type="button"
                    title={serverId}
                    onClick={() => onOpen(serverId)}
                    className="min-w-0 cursor-pointer truncate rounded font-medium text-[var(--color-labs)] underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-[var(--color-labs)]"
                  >
                    {serverId}
                  </button>
                )}
                <span className="ml-auto font-stats font-semibold text-[var(--color-text-primary)]">
                  {count.toLocaleString(lang)}
                </span>
                <span className="font-stats text-[var(--color-text-description)]">
                  {share.format(count / total)}
                </span>
              </div>
              <div
                aria-hidden="true"
                className="h-1.5 overflow-hidden rounded-full bg-muted"
              >
                <div
                  className={cn(
                    "h-full min-w-px rounded-full",
                    serverId === null
                      ? "bg-muted-foreground/60"
                      : "bg-[var(--color-error)]/80"
                  )}
                  style={{ width: `${(count / total) * 100}%` }}
                />
              </div>
            </li>
          ))}
        </ol>
      )}
    </section>
  )
}
