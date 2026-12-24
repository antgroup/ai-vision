import type { TFunction } from "i18next"
import { coreVariantNames } from "./diagnosisRunLabels"
import type {
  DiagnosisDefinition,
  DiagnosisRecordDTO,
  DiagnosisRecordListItemDTO,
  DiagnosisStatsTask,
  TaskDTO,
} from "./types"

type FrozenLabel = Pick<
  DiagnosisDefinition,
  "name" | "key" | "version" | "revision" | "builtin_key" | "canonical_variant"
>

// AgentLens snapshots have no "type". A copied rule can share the executor
// key and name, but runs under a different revision.
const ruleNames = new Map([
  ["tool_success", "工具执行结果"],
  ["stuck_loop", "重复调用线索"],
  ["sensitive_leakage", "凭据暴露线索"],
  ["high_risk_command", "风险操作提醒"],
  ["total_latency", "运行耗时"],
  ["user_interruption", "用户中断事件"],
  ["test_execution", "修改后验证"],
  ["rewrite_overlap", "反复编辑线索"],
])

function frozenBuiltinName(definition: FrozenLabel, t: TFunction) {
  const { name, key, version, revision, builtin_key, canonical_variant } =
    definition
  if (
    key === "general_llm" &&
    version === "1.0.0" &&
    typeof builtin_key === "string" &&
    typeof canonical_variant === "string"
  ) {
    const variant = `${builtin_key}.${canonical_variant}`
    if (coreVariantNames.get(variant) === name)
      return t(`diagnose.diagnoser.core.variants.${variant}.name`, {
        defaultValue: name,
      })
  }
  if (
    key &&
    version === "3.0.0" &&
    revision === "1.6.0" &&
    ruleNames.get(key) === name
  )
    return t(`diagnose.diagnoser.builtinNamesV3.${key}`, { defaultValue: name })
}

export function frozenDiagnoserName(definition: FrozenLabel, t: TFunction) {
  return frozenBuiltinName(definition, t) ?? definition.name
}

// Stats omit the LLM variant. Only use metadata for the same batch and
// snapshot digest, never a different point on the trend chart.
export function localizedStatsTask(
  stats: DiagnosisStatsTask | undefined,
  task:
    | Pick<TaskDTO, "uuid" | "definition_source" | "diagnoser_definitions">
    | undefined,
  t: TFunction
) {
  if (stats?.definition_source !== "task_snapshot") return stats
  const definitions =
    task?.uuid === stats.task_uuid && task.definition_source === "task_snapshot"
      ? task.diagnoser_definitions
      : undefined
  const categories = stats.global.categories.map((category) => ({
    ...category,
    diagnosers: category.diagnosers.map((item) => {
      const frozen = definitions?.[item.uuid]
      const label =
        frozen &&
        item.digest &&
        frozen.digest === item.digest &&
        frozen.uuid === item.uuid &&
        frozen.name === item.name &&
        frozen.key === item.key &&
        frozen.version === item.version &&
        frozen.revision === item.revision
          ? frozen
          : item
      return { ...item, name: frozenDiagnoserName(label, t) }
    }),
  }))
  return { ...stats, global: { ...stats.global, categories } }
}

export function builtinResultLabels(
  record: DiagnosisRecordDTO | DiagnosisRecordListItemDTO,
  t: TFunction
) {
  const frozen = record.definition
  if (
    (record.definition_source !== "task_snapshot" &&
      record.definition_source !== "record_snapshot") ||
    !frozen ||
    frozen.uuid !== record.diagnoser_uuid ||
    frozen.version !== record.diagnoser_version
  )
    return null
  const name = frozenBuiltinName(frozen, t)
  if (!name) return null

  // Only a full tool result has the evidence needed for localized counts.
  // All other findings use the stored summary verbatim.
  if (frozen.key !== "tool_success" || !("metrics" in record)) return { name }
  const metric = record.metrics?.[0]
  const counts = metric?.evidence?.counts
  if (
    record.execution?.status !== "succeeded" ||
    record.verdict !== "bad" ||
    record.metrics?.length !== 1 ||
    metric?.name !== "tool_success_rate" ||
    metric.verdict !== "bad" ||
    !counts ||
    typeof counts !== "object"
  )
    return { name }

  const { success, failure, unknown } = counts as Record<string, unknown>
  if (
    ![success, failure, unknown].every(
      (value) =>
        typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ) ||
    failure === 0 ||
    record.summary !== metric.reason ||
    record.summary !== `工具失败 ${failure} 次；详见成功、失败和未知计数`
  )
    return { name }

  return {
    name,
    summary: t("diagnose.quick.toolCallOutcomes", {
      success,
      failure,
      unknown,
    }),
  }
}
