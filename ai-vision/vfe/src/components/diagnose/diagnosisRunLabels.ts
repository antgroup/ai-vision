import { specialistLabels } from "./specialistLabels"
import type { TFunction } from "i18next"
import type { DiagnoserDTO, DiagnosisRunOption } from "./types"

export const coreVariantNames = new Map([
  ["task_completion.text_response", "文本回应检查"],
  ["task_completion.executed_artifact", "实际交付检查"],
  ["report_fidelity.observed_fact_comparison", "执行声明核对"],
  ["answer_grounding.provided_context", "资料支持检查"],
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
  return coreVariantNames.has(key) ? key : null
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
