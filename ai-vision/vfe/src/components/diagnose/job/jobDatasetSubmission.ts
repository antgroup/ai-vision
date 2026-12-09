import { ApiBusinessError } from "@/lib/api"

import {
  createDataset,
  listDatasets,
  updateDataset,
  updateJobConfiguration,
  type DatasetScanChanges,
} from "../jobApi"
import type { DatasetDTO } from "../types"
import {
  type DatasetTemplate,
  getDatasetLimit,
  getDatasetTimeOffset,
  getDatasetTimeRange,
  getDatasetWhere,
  normalizeTraceDuration,
  scheduleToCron,
  type JobFormData,
} from "./jobFormModel"

export async function prepareDatasetForCreate({
  spaceId,
  agentUuid,
  form,
  defaultDatasetTemplate,
  usedDatasetUuids,
}: {
  spaceId: string
  agentUuid: string
  form: JobFormData
  defaultDatasetTemplate: DatasetTemplate | null
  usedDatasetUuids: readonly string[]
}): Promise<DatasetDTO> {
  if (!defaultDatasetTemplate) throw new Error("无法解析 Dataset 默认参数")
  const spec = buildDatasetSpec(defaultDatasetTemplate.spec, form)
  const name = buildDatasetName(form.name)
  const payload = {
    name,
    description: form.description.trim() || undefined,
    type: defaultDatasetTemplate.type,
    spec,
  }
  try {
    return await createDataset(spaceId, agentUuid, payload)
  } catch (error) {
    if (!isDatasetNameConflict(error)) throw error

    // A previous Job validation failure may have already created this form's
    // task-only Dataset. Reuse only an orphan so an existing Job cannot have
    // its scan configuration changed by a conflicting create attempt.
    const { items } = await listDatasets(spaceId, agentUuid)
    const existing = items.find((dataset) => dataset.name === name)
    if (!existing || usedDatasetUuids.includes(existing.uuid)) throw error

    return await updateDataset(spaceId, existing.uuid, {
      description: payload.description,
      spec,
    })
  }
}

export function saveEditedJob(
  spaceId: string,
  jobUuid: string,
  form: JobFormData,
  originalDataset: DatasetDTO
) {
  const changes: DatasetScanChanges = {}
  if (form.maxTraceCount !== getDatasetLimit(originalDataset))
    changes.limit = form.maxTraceCount
  if (form.timeRange !== getDatasetTimeRange(originalDataset))
    changes.time_range = normalizeTraceDuration(form.timeRange)
  if (form.timeOffset !== getDatasetTimeOffset(originalDataset))
    changes.time_offset = normalizeTraceDuration(form.timeOffset)
  if (form.whereFilter.trim() !== getDatasetWhere(originalDataset).trim())
    changes.where = form.whereFilter.trim()
  return updateJobConfiguration(spaceId, jobUuid, {
    name: form.name.trim(),
    description: form.description.trim(),
    status: form.status,
    trigger_type: form.triggerType,
    schedule_cron:
      form.triggerType === "schedule" && !form.preservedCron
        ? scheduleToCron(form.frequency, form.firstExecutionTime)
        : undefined,
    dataset_uuid: originalDataset.uuid,
    dataset_query: changes,
    diagnoser_uuids: form.diagnoserUuids,
    spec: { save_badcase_only: form.saveBadcaseOnly },
  })
}

function buildDatasetSpec(
  baseSpec: Record<string, unknown>,
  form: JobFormData
): Record<string, unknown> {
  const spec = { ...baseSpec }
  const baseQuery = isRecord(baseSpec.query) ? baseSpec.query : {}
  const query = { ...baseQuery }
  query.limit = form.maxTraceCount
  query.time_range = form.timeRange
  query.time_offset = form.timeOffset
  query.where = form.whereFilter.trim()
  spec.query = query

  return spec
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value)
}

function buildDatasetName(jobName: string): string {
  const base = jobName.trim() || "diagnose-task"
  const suffix = "-任务专用"
  return `${base.slice(0, 64 - suffix.length)}${suffix}`
}

function isDatasetNameConflict(error: unknown): boolean {
  return error instanceof ApiBusinessError && error.statusCode === 409
}
