import { specialistLabels } from "./specialistLabels"
import type { TFunction } from "i18next"
import type {
  DiagnoserDTO,
  DiagnosisRecordDTO,
  DiagnosisRunOption,
} from "./types"

// A copy can share the tool_success key. AgentLens runs copies under a
// different executor revision, so only recognize the shipped v3 snapshot.
export function builtinToolResultLabels(
  record: DiagnosisRecordDTO,
  t: TFunction
) {
  const frozen = record.definition
  if (
    (record.definition_source !== "task_snapshot" &&
      record.definition_source !== "record_snapshot") ||
    frozen?.key !== "tool_success" ||
    frozen.uuid !== record.diagnoser_uuid ||
    frozen.version !== "3.0.0" ||
    record.diagnoser_version !== frozen.version ||
    frozen.revision !== "1.6.0" ||
    frozen.name !== "工具执行结果"
  )
    return null

  const name = t("diagnose.diagnoser.builtinNamesV3.tool_success")
  const metric = record.metrics[0]
  const counts = metric?.evidence?.counts
  if (
    record.execution.status !== "succeeded" ||
    record.verdict !== "bad" ||
    record.metrics.length !== 1 ||
    metric.name !== "tool_success_rate" ||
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

const coreVariants = new Set([
  "task_completion.text_response",
  "task_completion.executed_artifact",
  "report_fidelity.observed_fact_comparison",
  "answer_grounding.provided_context",
])

function coreVariant(identity: {
  type: string
  mode: string
  version: string
  builtin_key: unknown
  canonical_variant: unknown
}): string | null {
  const { type, mode, version, builtin_key, canonical_variant } = identity
  if (
    type !== "builtin" ||
    mode !== "llm" ||
    version !== "1.0.0" ||
    typeof builtin_key !== "string" ||
    typeof canonical_variant !== "string"
  ) {
    return null
  }
  const key = `${builtin_key}.${canonical_variant}`
  return coreVariants.has(key) ? key : null
}

export function savedCoreVariant(dto: DiagnoserDTO): string | null {
  return coreVariant({
    type: dto.type,
    mode: dto.mode,
    version: dto.version,
    builtin_key: dto.spec.builtin_key,
    canonical_variant: dto.spec.canonical_variant,
  })
}

export function coreDiagnoserLabels(
  variant: string,
  original: { name: string; description: string },
  t: TFunction
) {
  const key = `diagnose.diagnoser.core.variants.${variant}`
  return {
    name: t(`${key}.name`, { defaultValue: original.name }),
    description: t(`${key}.description`, {
      defaultValue: original.description,
    }),
  }
}

/** Localize known catalog labels only; custom and frozen result names stay intact. */
export function diagnosisRunLabels(item: DiagnosisRunOption, t: TFunction) {
  const core = item.is_specialist ? null : coreVariant(item)
  if (core) return coreDiagnoserLabels(core, item, t)

  const suffix =
    item.version === "3.0.0" ? "V3" : item.version === "v2" ? "" : null
  if (
    item.type === "builtin" &&
    item.mode === "rule" &&
    item.executor &&
    suffix !== null &&
    !item.is_specialist
  ) {
    return {
      name: t(`diagnose.diagnoser.builtinNames${suffix}.${item.executor}`, {
        defaultValue: item.name,
      }),
      description: t(
        `diagnose.diagnoser.builtinDescriptions${suffix}.${item.executor}`,
        { defaultValue: item.description }
      ),
    }
  }
  return (
    specialistLabels(item, t) ?? {
      name: item.name,
      description: item.description,
    }
  )
}
