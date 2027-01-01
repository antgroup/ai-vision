import type { ImportReadiness } from "./types"

export function readinessBlockers(readiness: ImportReadiness, source: string) {
  return [
    ...(!readiness.enabled ? ["telemetry_import_disabled"] : []),
    ...(!readiness.supported_sources.includes(source)
      ? ["unsupported_source_type"]
      : []),
    ...(!readiness.worker_mode_supported ? ["unsupported_worker_mode"] : []),
    ...(!readiness.single_replica_supported
      ? ["multiple_backend_replicas"]
      : []),
    ...(!readiness.wake_path_writable ? ["wake_path_unwritable"] : []),
    ...(!readiness.history_origin.valid
      ? [
          readiness.history_origin.error_key ??
            "history_window_settings_invalid",
        ]
      : []),
  ]
}

export function isValidImportRate(rate: string) {
  const parsed = Number(rate)
  return rate.trim() !== "" && Number.isFinite(parsed) && parsed >= 0.1
}

export function formatBytes(bytes: number, locale: string) {
  const unit =
    bytes >= 1024 ** 3
      ? "GiB"
      : bytes >= 1024 ** 2
        ? "MiB"
        : bytes >= 1024
          ? "KiB"
          : "B"
  const scale = { GiB: 1024 ** 3, MiB: 1024 ** 2, KiB: 1024, B: 1 }[unit]
  return `${Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(bytes / scale)} ${unit}`
}
