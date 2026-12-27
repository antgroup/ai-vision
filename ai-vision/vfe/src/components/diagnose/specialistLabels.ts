import type { TFunction } from "i18next"
import { isSpecialistDiagnoser } from "./specialistPolicy"
import type { DiagnoserDTO, DiagnosisRunOption } from "./types"

// Exact display defaults from Specialist catalog 1.0.0. Renamed values stay user-owned.
const specialistDefaults: Record<
  string,
  { mode: DiagnosisRunOption["mode"]; name: string; description: string }
> = {
  "answer_relevance.explicit_current_text": {
    mode: "llm",
    name: "回答相关性",
    description:
      "仅核对显式当前文本的相关性；历史、图片、完成与外部执行未在此项验证。",
  },
  "answer_relevance.recorded_conversation": {
    mode: "llm",
    name: "对话回答相关性",
    description: "仅核对当前请求与实际提供的有来源历史中的相关性。",
  },
  "followup_reasonableness.recorded_conversation": {
    mode: "llm",
    name: "追问合理性",
    description: "只检查基于实际提供的多轮历史，追问是否必要、重复或无关。",
  },
  "numeric_consistency.decimal_binary": {
    mode: "rule",
    name: "数值计算一致性",
    description:
      "只核对明确的有限Decimal二元运算，不验证数值来源或日期、单位换算。",
  },
  "numeric_consistency.decimal_binary_same_unit": {
    mode: "rule",
    name: "同单位数值一致性",
    description: "只核对配置的同一单位加减，不推断或换算单位。",
  },
  "response_language.configured_final_text": {
    mode: "llm",
    name: "回答语言",
    description:
      "只检查配置语言下的最终自然语言正文；允许代码、API、术语、专名及合法引用。",
  },
  "protected_content_exposure.configured_exact_markers": {
    mode: "rule",
    name: "受保护内容透出",
    description:
      "仅检查配置的exact markers，不保证所有秘密或语义改写都已覆盖。",
  },
  "structured_output_contract.json_object_fields": {
    mode: "rule",
    name: "结构化输出契约",
    description:
      "检查完整最终输出是否为 JSON 对象，以及要求的顶层字段是否存在并符合类型。",
  },
  "required_tool_execution.observed_tool_completion": {
    mode: "rule",
    name: "必需工具执行",
    description:
      "只确认 Framework 轨迹中指定工具的成功终态。缺少可信成功结果时跳过。",
  },
}

/** A saved diagnoser carries its catalog identity in spec. Trace options expose it directly. */
export function specialistLabels(
  item: DiagnoserDTO | DiagnosisRunOption,
  t: TFunction
) {
  if (item.type !== "builtin" || item.version !== "1.0.0") return null
  const isRunOption = "is_specialist" in item
  if (isRunOption) {
    if (!item.is_specialist) return null
  } else if (!item.spec || !isSpecialistDiagnoser(item)) return null

  const { builtin_key, canonical_variant } = isRunOption ? item : item.spec
  if (typeof builtin_key !== "string" || typeof canonical_variant !== "string")
    return null
  const key = `${builtin_key}.${canonical_variant}`
  const original = specialistDefaults[key]
  if (!original || original.mode !== item.mode) return null

  const prefix = `diagnose.run.specialists.${key}`
  return {
    name:
      item.name === original.name
        ? t(`${prefix}.name`, { defaultValue: item.name })
        : item.name,
    description:
      item.description === original.description
        ? t(`${prefix}.description`, { defaultValue: item.description })
        : item.description,
  }
}
