import { useId } from "react"
import { useTranslation } from "react-i18next"

import { LabsMetricLabel } from "@/components/labs/shared/LabsMetricLabel"
import { cn } from "@/lib/utils"

import { formatFailureShare, type McpFailureRanking } from "./mcpFailureRanking"

const rowClass =
  "flex w-full min-w-0 flex-wrap items-center gap-x-3 gap-y-1 rounded-md px-2 py-1.5 text-left"

export function McpFailedCallsRanking({
  ranking,
  onOpenServer,
  isFetching,
}: {
  ranking: McpFailureRanking
  onOpenServer?: (serverId: string) => void
  isFetching?: boolean
}) {
  const { t } = useTranslation()
  const headingId = useId()
  const { totalKnownFailures: total, ranked, other, partial } = ranking

  function rowContent(
    label: string,
    errors: number,
    share: number,
    muted = false
  ) {
    return (
      <>
        <span
          title={label}
          className="min-w-0 flex-1 truncate font-medium sm:w-1/4 sm:flex-none"
        >
          {label}
        </span>
        <span
          aria-hidden="true"
          className="order-last h-1.5 w-full min-w-0 rounded-full bg-[var(--color-bg-hover)] sm:order-none sm:flex-1"
        >
          <span
            className={cn(
              "block h-full min-w-[2px] rounded-full bg-[var(--color-error)]",
              muted && "opacity-50"
            )}
            style={{ width: `${share * 100}%` }}
          />
        </span>
        <span className="shrink-0 text-right font-stats tabular-nums sm:min-w-32">
          {errors}/{total} · {formatFailureShare(share)}
        </span>
      </>
    )
  }

  return (
    <section
      data-mcp-failure-ranking
      aria-labelledby={headingId}
      aria-busy={isFetching || undefined}
      className="mt-2 min-w-0 rounded-xl border border-[var(--color-border)] bg-[var(--color-bg-page)] px-4 py-3 text-xs leading-5 text-[var(--color-text-secondary)]"
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <h2
          id={headingId}
          className="min-w-0 text-sm font-medium text-[var(--color-text-primary)]"
        >
          <LabsMetricLabel
            label={t("labs.mcp.overview.failureRanking.title")}
            help={t("labs.mcp.overview.failureRanking.help")}
          />
        </h2>
        {total > 0 ? (
          <span className="shrink-0 tabular-nums">
            {t("labs.mcp.overview.failureRanking.total", { count: total })}
          </span>
        ) : null}
      </div>
      {ranked.length ? (
        <ol className="-mx-2 mt-1">
          {ranked.map(({ serverId, errors, share }) => (
            <li key={serverId} data-mcp-failure-row={serverId}>
              <button
                type="button"
                aria-label={t(
                  "labs.mcp.overview.failureRanking.inspectServer",
                  {
                    server: serverId,
                    errors,
                    total,
                    share: formatFailureShare(share),
                  }
                )}
                onClick={() => onOpenServer?.(serverId)}
                className={`${rowClass} cursor-pointer text-[var(--color-text-primary)] hover:bg-[var(--color-bg-labs)] focus-visible:outline-2 focus-visible:outline-[var(--color-labs)]`}
              >
                {rowContent(serverId, errors, share)}
              </button>
            </li>
          ))}
          {other ? (
            <li data-mcp-failure-row="__other__" className={rowClass}>
              {rowContent(
                t("labs.mcp.overview.failureRanking.otherServices", {
                  count: other.serviceCount,
                }),
                other.errors,
                other.share,
                true
              )}
            </li>
          ) : null}
        </ol>
      ) : null}
      {total === 0 ? (
        <p className="mt-1">
          {t("labs.mcp.overview.failureRanking.noFailures")}
        </p>
      ) : null}
      {partial ? (
        <p role="status" className="mt-1">
          {t("labs.mcp.overview.failureRanking.partial")}
        </p>
      ) : null}
    </section>
  )
}
