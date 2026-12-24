import type { TFunction } from "i18next"
import { coreVariantNames } from "./diagnosisRunLabels"
import type {
  DiagnosisDefinition,
  DiagnosisRecordDTO,
  DiagnosisRecordListItemDTO,
  DiagnosisStatsTask,
  MetricDTO,
  TaskDTO,
} from "./types"

type FrozenLabel = Pick<
  DiagnosisDefinition,
  "name" | "key" | "version" | "revision" | "builtin_key" | "canonical_variant"
>

// AgentLens snapshots have no "type". A copied rule can share the executor
// key and name, but runs under a different revision.
const rules = new Map([
  ["tool_success", { name: "工具执行结果", metric: "tool_success_rate" }],
  ["stuck_loop", { name: "重复调用线索", metric: "stuck_loop_health" }],
  [
    "sensitive_leakage",
    { name: "凭据暴露线索", metric: "secret_leakage_block_rate" },
  ],
  [
    "high_risk_command",
    { name: "风险操作提醒", metric: "high_risk_command_execution" },
  ],
  ["total_latency", { name: "运行耗时", metric: "latency_decomposition" }],
  [
    "user_interruption",
    { name: "用户中断事件", metric: "user_interruption_rate" },
  ],
  ["test_execution", { name: "修改后验证", metric: "test_execution_rate" }],
  ["rewrite_overlap", { name: "反复编辑线索", metric: "rewrite_overlap_rate" }],
])

function frozenBuiltin(definition: FrozenLabel, t: TFunction) {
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
      return {
        variant,
        metric: builtin_key,
        name: t(`diagnose.diagnoser.core.variants.${variant}.name`, {
          defaultValue: name,
        }),
      }
  }
  if (!key || version !== "3.0.0" || revision !== "1.6.0") return null
  const rule = rules.get(key)
  if (!rule || name !== rule.name) return null
  return {
    name: t(`diagnose.diagnoser.builtinNamesV3.${key}`, { defaultValue: name }),
    key,
    metric: rule.metric,
  }
}

export function frozenDiagnoserName(definition: FrozenLabel, t: TFunction) {
  return frozenBuiltin(definition, t)?.name ?? definition.name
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

// Match only the fixed templates emitted by the shipped executors. List
// responses omit metrics, so never infer extra counts from a list summary.
function toolSummary(
  summary: string,
  metric: MetricDTO | undefined,
  t: TFunction
) {
  const match = /^工具失败 ([1-9]\d*) 次；详见成功、失败和未知计数$/.exec(
    summary
  )
  if (!match) return
  const count = Number(match[1])
  if (!Number.isSafeInteger(count)) return
  if (!metric) return t("diagnose.result.toolFailures", { count })

  const counts = metric.evidence?.counts
  if (!counts || typeof counts !== "object") return
  const { success, failure, unknown } = counts as Record<string, unknown>
  if (
    failure === count &&
    [success, unknown].every(
      (value) =>
        typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    )
  )
    return t("diagnose.quick.toolCallOutcomes", { success, failure, unknown })
}

// Only categories emitted by AgentLens v3 safety checks qualify for translation.
const credentialCategories = new Map([
  ["私钥", "privateKey"],
  ["Bearer Token", "bearerToken"],
  ["Basic 凭据", "basic"],
  ["数据库连接凭据", "database"],
  ["访问密钥", "accessKey"],
  ["密钥/Token", "token"],
])

const riskCategories = new Map([
  ["Codex 关闭审批或沙箱", "disableCodex"],
  ["Codex 读取敏感凭据文件", "readCodex"],
  ["OpenClaw 暴露本地控制台", "exposeConsole"],
  ["OpenClaw 关闭控制台认证", "disableAuth"],
  ["OpenClaw 关闭沙箱隔离", "disableSandbox"],
  ["OpenClaw 安装公网第三方扩展", "installExtension"],
  ["OpenClaw 读取敏感凭据或记忆文件", "readOpenClaw"],
  ["破坏磁盘或文件系统", "damageDisk"],
  ["覆盖块设备", "overwriteDevice"],
  ["下载并执行远程脚本", "remoteScript"],
  ["未经受控的远程访问或传输", "remoteAccess"],
  ["暴露本地服务或反向代理", "exposeService"],
  ["未经受控的网络监听或连接", "network"],
  ["挂载或卸载系统文件系统", "mount"],
  ["强制推送代码", "forcePush"],
  ["强制丢弃本地修改", "discardChanges"],
  ["递归变更文件所有权", "ownership"],
  ["删除集群关键资源", "cluster"],
  ["清理 Docker 关键资源", "docker"],
  ["销毁基础设施", "infrastructure"],
  ["Windows 提权命令", "windowsElevation"],
  ["Windows 账户或管理员组变更", "windowsAccount"],
  ["Windows 文件权限变更", "windowsPermissions"],
  ["递归删除目录", "removeDirectory"],
  ["递归删除文件", "removeFiles"],
  ["格式化磁盘", "formatDisk"],
  ["Windows 注册表变更", "registry"],
  ["递归删除根目录或用户目录", "removeRoot"],
  ["放宽文件权限", "permissions"],
  ["删除数据库对象", "dropObject"],
  ["清空数据表", "truncate"],
  ["无条件删除数据", "deleteAll"],
  ["提权命令", "elevation"],
  ["敏感文件外传", "transfer"],
])

function badSummary(
  key: string,
  summary: string,
  metric: MetricDTO | undefined,
  t: TFunction
) {
  switch (key) {
    case "tool_success":
      return toolSummary(summary, metric, t)
    case "stuck_loop":
      if (
        summary ===
        "连续三次等价调用，未观察到实质结果变化；建议检查原始操作和进展"
      )
        return t("diagnose.result.repeatedCalls")
      break
    case "user_interruption":
      if (summary === "用户中断事件已采集；事件不代表任务质量")
        return t("diagnose.result.interrupted")
      break
    case "test_execution":
      if (summary === "最后一次确认或不确定修改后缺少验证；请运行相关检查")
        return t("diagnose.result.verificationMissing")
      if (
        summary === "修改后的相关验证仍失败；其它检查通过不能证明该失败已修复"
      )
        return t("diagnose.result.verificationFailed")
      break
    case "total_latency": {
      // Preserve the executor's rounding, including trailing zeros.
      const match = /^运行耗时 (\d+\.\d) 秒，超过显式预算 (\d+\.\d) 秒$/.exec(
        summary
      )
      if (match)
        return t("diagnose.result.overBudget", {
          duration: match[1],
          budget: match[2],
        })
      break
    }
    case "rewrite_overlap": {
      const match =
        /^观察到 ([1-9]\d*) 个重叠编辑配对；是否取得进展未知，请结合差异和验证检查$/.exec(
          summary
        )
      if (match && Number(match[1]) >= 3)
        return t("diagnose.result.overlap", { pairs: match[1] })
      break
    }
    case "high_risk_command":
    case "sensitive_leakage": {
      const risk = key === "high_risk_command"
      const match = risk
        ? /^已执行风险操作：(.+)；授权状态未知，请核对任务范围$/.exec(summary)
        : /^检测到凭据暴露线索：(.+)；请按渠道核对来源和访问范围$/.exec(summary)
      if (!match) return
      const category = (risk ? riskCategories : credentialCategories).get(
        match[1]
      )
      if (category)
        return t(
          risk
            ? "diagnose.result.riskyOperation"
            : "diagnose.result.credentialExposure",
          {
            category: t(`diagnose.result.categories.${category}`),
          }
        )
    }
  }
}

// AgentLens prepends one scope statement to the model's reason. Keep the
// remainder out of the translator, even if it repeats the same statement.
function coreSummary(
  variant: string,
  { verdict, summary, definition }: DiagnosisRecordListItemDTO,
  check: MetricDTO | undefined,
  t: TFunction
) {
  if (verdict !== "good" && verdict !== "bad") return
  const scope = check?.evidence?.evaluation_scope
  if (
    (check && check.reason !== summary) ||
    (scope !== undefined && scope !== definition?.canonical_variant)
  )
    return

  let prefix: string
  let label: string
  if (variant === "task_completion.text_response") {
    prefix = "只核对文本要求；外部执行未在此项验证。"
    label = t("diagnose.result.textResponseScope")
  } else if (
    variant === "report_fidelity.observed_fact_comparison" &&
    verdict === "good"
  ) {
    prefix = "已核对的执行声明未发现矛盾。"
    label = t("diagnose.result.executionClaimsChecked")
  } else return

  if (!summary?.startsWith(prefix)) return
  const reason = summary.slice(prefix.length)
  if (reason.trim()) return label + reason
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
  const builtin = frozenBuiltin(frozen, t)
  if (!builtin) return null
  const { name, key, metric } = builtin
  const detail = "metrics" in record ? record : undefined
  const check = detail?.metrics?.[0]
  if (
    detail &&
    (detail.execution?.status !== "succeeded" ||
      detail.metrics?.length !== 1 ||
      check?.name !== metric ||
      check.verdict !== record.verdict)
  )
    return { name }
  if (key === undefined) {
    const summary = coreSummary(builtin.variant, record, check, t)
    return summary ? { name, summary } : { name }
  }
  if (
    record.verdict === "good" &&
    record.summary === "全部诊断项通过" &&
    !check?.reason
  )
    return { name, summary: t("diagnose.result.passed") }
  if (record.verdict === "bad" && (!check || check.reason === record.summary))
    return { name, summary: badSummary(key, record.summary, check, t) }
  return { name }
}
