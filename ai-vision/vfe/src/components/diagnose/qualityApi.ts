import { api } from "@/lib/api"
import type { DiagnosisStatsResponse } from "./types"

// Keep aligned with AgentLens TASK_STATS_MAX_WINDOW.
export const QUALITY_STATS_MAX_RANGE_DAYS = 7

/** Format a timestamp as ISO-8601 with the browser's local timezone offset. */
export function formatDiagnosisTime(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  const pad = (part: number) => String(part).padStart(2, "0")
  const offsetMinutes = -date.getTimezoneOffset()
  const sign = offsetMinutes >= 0 ? "+" : "-"
  const absOffset = Math.abs(offsetMinutes)
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}${sign}${pad(Math.floor(absOffset / 60))}:${pad(absOffset % 60)}`
}

interface Envelope<T> {
  code: number
  message: string
  data: T
}

const base = (spaceId: string) => `/spaces/${spaceId}/diagnose`

/* ── 质量看板 ── */

export async function fetchDiagnosisStats(
  spaceId: string,
  params: {
    job_uuid: string
    task_uuid?: string
    agent_uuid?: string
    start_time?: string
    end_time?: string
    owner_id?: string
  },
  signal?: AbortSignal
): Promise<DiagnosisStatsResponse> {
  const qs = new URLSearchParams()
  qs.set("job_uuid", params.job_uuid)
  if (params.task_uuid) qs.set("task_uuid", params.task_uuid)
  if (params.agent_uuid) qs.set("agent_uuid", params.agent_uuid)
  if (params.start_time) qs.set("start_time", params.start_time)
  if (params.end_time) qs.set("end_time", params.end_time)
  if (params.owner_id) qs.set("owner_id", params.owner_id)
  const qstr = qs.toString()
  const res = await api.get<Envelope<DiagnosisStatsResponse>>(
    `${base(spaceId)}/stats${qstr ? `?${qstr}` : ""}`,
    { cache: "no-store", signal }
  )
  return res.data
}
