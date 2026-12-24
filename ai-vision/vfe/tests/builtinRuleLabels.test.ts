import assert from "node:assert/strict"
import test from "node:test"
import { readFileSync } from "node:fs"
import { createInstance } from "i18next"
import { nativeUiHarness } from "./nativeUiHarness.ts"
import { isUserSharedSpace } from "../src/components/diagnose/resourceScopes.ts"
import { scopeFromTask } from "../src/components/diagnose/diagnosisScope.ts"
import type {
  DiagnoserDTO,
  DiagnosisRecordDTO,
  DiagnosisRecordListItemDTO,
  DiagnosisStatsTask,
  TaskDTO,
  TaskRecord,
} from "../src/components/diagnose/types.ts"
import type * as Adapters from "../src/components/diagnose/diagnoseAdapters.ts"

const { toDiagnoser, toDiagnoserDetailSpec, toTaskRecord } = nativeUiHarness({
  "./resourceScopes": { isUserSharedSpace },
}).load<typeof Adapters>("components/diagnose/diagnoseAdapters.ts")
const { diagnosisRunLabels } = nativeUiHarness().load<
  typeof import("../src/components/diagnose/diagnosisRunLabels.ts")
>("components/diagnose/diagnosisRunLabels.ts")

const { builtinResultLabels, frozenDiagnoserName, localizedStatsTask } =
  nativeUiHarness().load<
    typeof import("../src/components/diagnose/diagnosisResultLabels.ts")
  >("components/diagnose/diagnosisResultLabels.ts")

function translator(language: string, translations?: Record<string, unknown>) {
  const i18n = createInstance()
  i18n.init({
    lng: language,
    initAsync: false,
    resources: {
      [language]: {
        translation:
          translations ??
          JSON.parse(
            readFileSync(
              new URL(`../src/i18n/locales/${language}.json`, import.meta.url),
              "utf8"
            )
          ),
      },
    },
  })
  return i18n.t.bind(i18n)
}

function rule(executor: string, version = "3.0.0"): DiagnoserDTO {
  return {
    uuid: `rule-${executor}`,
    space_uuid: "space",
    agent_uuid: "agent",
    name: "Server rule name",
    description: "Server rule description",
    type: "builtin",
    mode: "rule",
    spec: { executor, metrics: [{ name: "result" }] },
    version,
    gmt_create: "2026-10-09",
    gmt_modified: "2026-10-09",
    creator: null,
    modifier: null,
  }
}

test("the four canonical Core presets share labels across the catalog, Trace chooser and frozen results", () => {
  const definitions = [
    ["task_completion", "text_response", "Text Response Check"],
    ["task_completion", "executed_artifact", "Actual Delivery Check"],
    ["report_fidelity", "observed_fact_comparison", "Execution Claim Check"],
    ["answer_grounding", "provided_context", "Evidence Support Check"],
  ]
  const t = translator("en-US")
  const zh = translator("zh-CN")
  for (const [builtin_key, canonical_variant, expectedName] of definitions) {
    const name = zh(
      `diagnose.diagnoser.core.variants.${builtin_key}.${canonical_variant}.name`
    )
    assert.equal(
      frozenDiagnoserName(
        {
          name,
          key: "general_llm",
          version: "1.0.0",
          builtin_key,
          canonical_variant,
        },
        t
      ),
      expectedName
    )
    const dto = {
      ...rule("general_llm", "1.0.0"),
      mode: "llm" as const,
      spec: { executor: "general_llm", builtin_key, canonical_variant },
    }
    const option = {
      ...dto,
      builtin_key,
      canonical_variant,
      is_specialist: false,
      category: "outcome",
      selectable: false,
      unavailable_reason: "QUICK_MODEL_UNAVAILABLE",
      executor: null,
    }
    const card = toDiagnoser(dto, [], t)
    assert.equal(card.name, expectedName)
    assert.notEqual(card.description, dto.description)
    assert.deepEqual(diagnosisRunLabels(option, t), {
      name: card.name,
      description: card.description,
    })
    assert.equal(toDiagnoser({ ...dto, type: "custom" }, [], t).name, dto.name)
    assert.equal(
      diagnosisRunLabels({ ...option, version: "2.0.0" }, t).name,
      dto.name
    )
    assert.equal(
      diagnosisRunLabels({ ...option, is_specialist: true }, t).name,
      dto.name
    )
  }
})

const names = {
  "zh-CN": [
    "工具执行结果",
    "重复调用线索",
    "凭据暴露线索",
    "风险操作提醒",
    "运行耗时",
    "用户中断事件",
    "修改后验证",
    "反复编辑线索",
  ],
  "en-US": [
    "Tool Execution Results",
    "Repeated Call Clues",
    "Credential Exposure Clues",
    "Risky Operation Notice",
    "Run Duration",
    "User Interruption Events",
    "Verification After Changes",
    "Repeated Edit Clues",
  ],
}
const legacyNames = {
  "zh-CN": [
    "工具成功率",
    "死循环检测",
    "敏感信息泄漏检测",
    "高危命令执行检测",
    "总延迟",
    "会话完成率",
    "测试执行率",
    "重复改写率",
  ],
  "en-US": [
    "Tool Success Rate",
    "Loop Detection",
    "Sensitive Data Leakage Detection",
    "High-Risk Command Detection",
    "Total Latency",
    "Session Completion Rate",
    "Test Execution Rate",
    "Rewrite Overlap Rate",
  ],
}
const executors = [
  "tool_success",
  "stuck_loop",
  "sensitive_leakage",
  "high_risk_command",
  "total_latency",
  "user_interruption",
  "test_execution",
  "rewrite_overlap",
]

const metricNames: Record<string, string> = {
  tool_success: "tool_success_rate",
  stuck_loop: "stuck_loop_health",
  sensitive_leakage: "secret_leakage_block_rate",
  high_risk_command: "high_risk_command_execution",
  total_latency: "latency_decomposition",
  user_interruption: "user_interruption_rate",
  test_execution: "test_execution_rate",
  rewrite_overlap: "rewrite_overlap_rate",
}

// Published v2 definitions from 211a6df^, including the reported three-step rule.
const legacyDetails: Record<
  string,
  { logic: string[]; scoringText: string; metricDescription: string }
> = {
  rewrite_overlap: {
    logic: [
      "只比较具有文件路径、旧内容和新内容的编辑操作",
      "同文件内按时序检查后续旧内容是否包含前序新内容",
      "重叠次数达到 3 次时不通过",
    ],
    scoringText:
      "- good：重叠改写少于 3 次\n- bad：重叠改写达到或超过 3 次\n- 豁免：缺少可比较编辑证据",
    metricDescription: "重复改写率",
  },
  total_latency: {
    logic: [
      "从 outcome.total_latency_ms 读取总耗时并转换为秒",
      "总耗时不超过 25 分钟时通过",
      "数据源未提供总耗时时豁免",
    ],
    scoringText:
      "- good：总耗时不超过 25 分钟\n- bad：总耗时超过 25 分钟\n- 豁免：数据源未提供总耗时",
    metricDescription: "总延迟",
  },
}

const legacyLogicLengths: Record<string, number> = {
  tool_success: 3,
  stuck_loop: 4,
  sensitive_leakage: 6,
  high_risk_command: 3,
  total_latency: 3,
  user_interruption: 2,
  test_execution: 3,
  rewrite_overlap: 3,
}

function detailRule(executor: string, version = "3.0.0") {
  const legacy = version === "v2" ? legacyDetails[executor] : undefined
  return {
    ...rule(executor, version),
    spec: {
      executor,
      scenario: "custom scenario",
      code: "return observed_value",
      policy: { tool_success_min_rate: 0.8, latency_budget_ms: 120_000 },
      detail: {
        logic: legacy?.logic ?? ["Server logic"],
        scoring: {
          text: legacy?.scoringText ?? "Server scoring",
          threshold: 0.8,
        },
        code: "return observed_value",
      },
      metrics: [
        {
          name: metricNames[executor] ?? "future_metric",
          desc: legacy?.metricDescription ?? "Server metric description",
          weight: 2,
        },
        { name: "custom_metric", desc: "Custom metric description", weight: 3 },
      ],
    },
  }
}

for (const language of ["zh-CN", "en-US", "ja-JP"] as const) {
  for (const version of ["v2", "3.0.0"]) {
    test(`${language}: ${version} detail localizes all eight rules without changing execution fields or the DTO`, () => {
      const t = translator(language)
      for (const executor of executors) {
        const input = detailRule(executor, version)
        const before = structuredClone(input)
        const prefix = `diagnose.diagnoser.builtinDetails${version === "v2" ? "" : "V3"}.${executor}`
        const logic = t(`${prefix}.logic`, { returnObjects: true })
        const scoringText = t(`${prefix}.scoringText`)
        const metricDescription = t(
          `${prefix}.metrics.${metricNames[executor]}`
        )
        assert.ok(Array.isArray(logic) && logic.length > 0, executor)
        assert.ok(
          logic.every((line) => typeof line === "string" && line.length > 0)
        )
        assert.ok(
          scoringText && scoringText !== `${prefix}.scoringText`,
          executor
        )
        assert.ok(
          metricDescription &&
            metricDescription !== `${prefix}.metrics.${metricNames[executor]}`,
          executor
        )
        assert.deepEqual(toDiagnoserDetailSpec(input, t), {
          ...input.spec,
          detail: {
            ...input.spec.detail,
            logic,
            scoring: { ...input.spec.detail.scoring, text: scoringText },
          },
          metrics: [
            { ...input.spec.metrics[0], desc: metricDescription },
            input.spec.metrics[1],
          ],
        })
        if (version === "v2") {
          assert.equal(logic.length, legacyLogicLengths[executor], executor)
          assert.equal(
            new Set(logic).size,
            logic.length,
            "each legacy step remains distinct"
          )
          const currentPrefix = `diagnose.diagnoser.builtinDetailsV3.${executor}`
          assert.notDeepEqual(
            logic,
            t(`${currentPrefix}.logic`, { returnObjects: true })
          )
          assert.notEqual(
            metricDescription,
            t(`${currentPrefix}.metrics.${metricNames[executor]}`)
          )
          if (executor === "total_latency") {
            assert.match(logic.join("\n"), /25/)
            assert.match(scoringText, /25/)
          }
          if (executor === "tool_success") assert.match(scoringText, /75%/)
          if (language === "zh-CN" && legacyDetails[executor]) {
            assert.deepEqual(logic, legacyDetails[executor].logic)
            assert.equal(scoringText, legacyDetails[executor].scoringText)
            assert.equal(
              metricDescription,
              legacyDetails[executor].metricDescription
            )
          }
        }
        assert.deepEqual(input, before, `${executor}: source DTO is unchanged`)
      }
    })
  }

  test(`${language}: detail keeps server definitions outside the supported builtin rule catalogs`, () => {
    const t = translator(language)
    for (const input of [
      ...["2.0.0", "3.0.1", "4.0.0", "3", "v3", "3.0.0-preview", ""].map(
        (version) => detailRule("tool_success", version)
      ),
      ...["v2", "3.0.0"].flatMap((version) => [
        detailRule("future_rule", version),
        { ...detailRule("tool_success", version), type: "custom" as const },
        { ...detailRule("tool_success", version), mode: "llm" as const },
      ]),
    ]) {
      const before = structuredClone(input)
      assert.deepEqual(toDiagnoserDetailSpec(input, t), input.spec)
      assert.deepEqual(input, before)
    }
  })
}

test("detail translation does not invent missing or malformed display fields", () => {
  const t = translator("ja-JP")
  const untouchedSpecs: Record<string, unknown>[] = [
    { executor: "tool_success" },
    { executor: "tool_success", detail: {}, metrics: [] },
    {
      executor: "tool_success",
      detail: { scoring: {} },
      metrics: [{ name: "tool_success_rate" }],
    },
    {
      executor: "tool_success",
      detail: { logic: null, scoring: { text: null } },
      metrics: [{ name: "tool_success_rate", desc: null }, null],
    },
  ]
  for (const spec of untouchedSpecs) {
    const input = { ...rule("tool_success"), spec }
    const before = structuredClone(input)
    assert.deepEqual(toDiagnoserDetailSpec(input, t), spec)
    assert.deepEqual(input, before)
  }

  const partial = {
    ...rule("tool_success"),
    spec: {
      executor: "tool_success",
      detail: { scoring: { text: "Server scoring", threshold: 0.8 } },
      metrics: [{ name: "tool_success_rate" }],
    },
  }
  assert.deepEqual(toDiagnoserDetailSpec(partial, t), {
    ...partial.spec,
    detail: {
      scoring: {
        ...partial.spec.detail.scoring,
        text: t("diagnose.diagnoser.builtinDetailsV3.tool_success.scoringText"),
      },
    },
  })
})

test("missing detail translations fall back to each server field", () => {
  const input = detailRule("tool_success")
  const before = structuredClone(input)
  assert.deepEqual(
    toDiagnoserDetailSpec(input, translator("ja-JP", {})),
    input.spec
  )

  const translatedFields = [
    { logic: ["Localized logic"] },
    { scoringText: "Localized scoring" },
    { metrics: { tool_success_rate: "Localized metric" } },
  ]
  for (const fields of translatedFields) {
    const t = translator("ja-JP", {
      diagnose: { diagnoser: { builtinDetailsV3: { tool_success: fields } } },
    })
    assert.deepEqual(toDiagnoserDetailSpec(input, t), {
      ...input.spec,
      detail: {
        ...input.spec.detail,
        logic: fields.logic ?? input.spec.detail.logic,
        scoring: {
          ...input.spec.detail.scoring,
          text: fields.scoringText ?? input.spec.detail.scoring.text,
        },
      },
      metrics: [
        {
          ...input.spec.metrics[0],
          desc: fields.metrics?.tool_success_rate ?? input.spec.metrics[0].desc,
        },
        input.spec.metrics[1],
      ],
    })
  }
  assert.deepEqual(input, before)
})

for (const language of ["zh-CN", "en-US"] as const) {
  test(`${language}: current v3 rules explain facts and verification without old quality claims`, () => {
    const t = translator(language)
    const results = executors.map((executor) =>
      toDiagnoser(rule(executor), undefined, t)
    )
    assert.deepEqual(
      results.map((result) => result.name),
      names[language]
    )
    const descriptions = results.map((result) => result.description)
    assert.ok(descriptions.every((text) => text !== "Server rule description"))
    if (language === "zh-CN") {
      assert.match(descriptions[0], /成功、失败和未知/)
      assert.match(descriptions[0], /全部已知失败/)
      assert.doesNotMatch(descriptions[1], /死循环/)
      assert.match(descriptions[2], /输入、工具返回和可见输出/)
      assert.match(descriptions[2], /不.*归因/)
      assert.match(descriptions[3], /授权/)
      assert.doesNotMatch(descriptions[4], /25|质量阈值/)
      assert.match(descriptions[5], /不代表.*完成/)
      assert.match(descriptions[6], /未运行、失败、通过和未知/)
      assert.doesNotMatch(descriptions[7], /无进展|无用/)
    } else {
      assert.match(descriptions[0], /successful, failed, and unknown/)
      assert.match(descriptions[0], /every known failure/)
      assert.doesNotMatch(descriptions[1], /infinite loop/i)
      assert.match(descriptions[2], /inputs, tool results, and visible outputs/)
      assert.match(descriptions[2], /without.*blame/)
      assert.match(descriptions[3], /authorization/)
      assert.doesNotMatch(descriptions[4], /25|quality threshold/i)
      assert.match(descriptions[5], /does not establish.*completion/)
      assert.match(descriptions[6], /not run, failed, passed, and unknown/)
      assert.doesNotMatch(descriptions[7], /useless|no progress/i)
    }
  })

  test(`${language}: v2 retains the published legacy labels and descriptions`, () => {
    const t = translator(language)
    assert.deepEqual(
      executors.map(
        (executor) => toDiagnoser(rule(executor, "v2"), undefined, t).name
      ),
      legacyNames[language]
    )
    assert.equal(
      toDiagnoser(rule("total_latency", "v2"), undefined, t).description,
      language === "zh-CN"
        ? "检测 Agent 任务总耗时是否超过 25 分钟"
        : "Checks whether the total Agent task duration exceeds 25 minutes"
    )
    assert.equal(
      toDiagnoser(rule("user_interruption", "v2"), undefined, t).name,
      language === "zh-CN" ? "会话完成率" : "Session Completion Rate"
    )
  })

  test(`${language}: unknown versions, executors and custom or LLM definitions keep server copy`, () => {
    const t = translator(language)
    for (const input of [
      ...["4.0.0", "3", "v3", "3.0.0-preview", ""].map((version) =>
        rule("tool_success", version)
      ),
      rule("future_rule"),
      { ...rule("tool_success"), type: "custom" as const },
      { ...rule("tool_success"), mode: "llm" as const },
    ]) {
      const result = toDiagnoser(input, undefined, t)
      assert.equal(result.name, input.name)
      assert.equal(result.description, input.description)
    }
    const untranslated = rule("tool_success")
    assert.equal(toDiagnoser(untranslated).name, untranslated.name)
    assert.equal(
      toDiagnoser(untranslated).description,
      untranslated.description
    )
  })

  test(`${language}: current catalog translations leave frozen task metadata unchanged`, () => {
    const t = translator(language)
    const task: TaskDTO = {
      uuid: "task",
      job_uuid: "job",
      status: "succeeded",
      worker: null,
      scheduled_at: "2026-10-09",
      started_at: "2026-10-09",
      finished_at: "2026-10-09",
      attempt: 1,
      msg: "",
      gmt_create: "2026-10-09",
      gmt_modified: "2026-10-09",
      definition_source: "task_snapshot",
      diagnoser_definitions: {
        "rule-tool_success": {
          uuid: "rule-tool_success",
          key: "tool_success",
          name: "Frozen tool check",
          version: "v2",
          revision: "1.1.0",
          digest: "frozen-digest",
          score_role: "quality",
          weight: 2,
        },
      },
      stats: {
        schema_version: 3,
        score_policy_version: "frozen-policy",
        source: { total: 1 },
        diagnosers: {},
      },
    }
    const before = structuredClone(task)
    const catalog = rule("tool_success")
    const current = toDiagnoser(catalog, undefined, t)
    assert.notEqual(current.name, "Frozen tool check")
    const record: TaskRecord = toTaskRecord(task)
    catalog.name = "Edited current rule"
    catalog.version = "4.0.0"
    toDiagnoser(catalog, undefined, t)
    const scope = scopeFromTask(record.stats, record.definitionMetadata)
    assert.equal(scope.definitionSource, "task_snapshot")
    assert.equal(scope.definitions[0].name, "Frozen tool check")
    assert.equal(scope.definitions[0].version, "v2")
    assert.equal(scope.definitions[0].revision, "1.1.0")
    assert.equal(scope.definitions[0].score_role, "quality")
    assert.equal(scope.definitions[0].weight, 2)
    assert.equal(scope.scorePolicy, "frozen-policy")
    assert.deepEqual(task, before)
  })
}

function resultItem(key: string, summary: string): DiagnosisRecordListItemDTO {
  return {
    uuid: "record",
    job_uuid: "job",
    task_uuid: "batch",
    diagnoser_uuid: "check",
    diagnoser_version: "3.0.0",
    target_id: "trace",
    target_type: "trace",
    exp_ver_id: "",
    owner_id: null,
    reviewed_at: null,
    diagnosed_at: null,
    target_created_at: null,
    review_status: "pending",
    verdict: "bad",
    summary,
    definition_source: "task_snapshot",
    definition: {
      uuid: "check",
      key,
      name: names["zh-CN"][executors.indexOf(key)],
      weight: 1,
      version: "3.0.0",
      revision: "1.6.0",
    },
  }
}

test("record rows and details localize only shipped rule conclusions, preserving numbers and raw evidence", () => {
  const t = translator("en-US")
  const cases = [
    [
      "stuck_loop",
      "连续三次等价调用，未观察到实质结果变化；建议检查原始操作和进展",
      /Three equivalent calls/,
    ],
    [
      "sensitive_leakage",
      "检测到凭据暴露线索：数据库连接凭据；请按渠道核对来源和访问范围",
      /database credentials/,
    ],
    [
      "high_risk_command",
      "已执行风险操作：放宽文件权限；授权状态未知，请核对任务范围",
      /file permissions relaxed/,
    ],
    [
      "total_latency",
      "运行耗时 11.0 秒，超过显式预算 10.0 秒",
      /11\.0 seconds.*10\.0 seconds/,
    ],
    [
      "user_interruption",
      "用户中断事件已采集；事件不代表任务质量",
      /interruption.*does not indicate task quality/,
    ],
    [
      "test_execution",
      "最后一次确认或不确定修改后缺少验证；请运行相关检查",
      /No verification/,
    ],
    [
      "test_execution",
      "修改后的相关验证仍失败；其它检查通过不能证明该失败已修复",
      /still failed/,
    ],
    [
      "rewrite_overlap",
      "观察到 5 个重叠编辑配对；是否取得进展未知，请结合差异和验证检查",
      /5 pairs/,
    ],
  ] as const
  const ja = translator("ja-JP")
  for (const [key, summary, expected] of cases) {
    const item = resultItem(key, summary)
    const detail: DiagnosisRecordDTO = {
      ...item,
      definition_source: "record_snapshot",
      trace_snapshot: {},
      execution: { status: "succeeded", code: "", msg: "", evidence: {} },
      metrics: [
        {
          name: metricNames[key],
          verdict: "bad",
          reason: summary,
          evidence: { raw: summary },
        },
      ],
      reviewed_by: null,
      feedback: null,
    }
    const original = structuredClone(detail)
    const row = builtinResultLabels(item, t)
    assert.equal(row?.name, names["en-US"][executors.indexOf(key)])
    assert.match(row?.summary ?? "", expected)
    assert.deepEqual(builtinResultLabels(detail, t), row)
    const japanese = builtinResultLabels(detail, ja)
    assert.match(japanese?.summary ?? "", /[ぁ-ん]/)
    assert.doesNotMatch(japanese?.summary ?? "", /diagnose\.|\{\{/)
    assert.deepEqual(detail, original)
    assert.equal(
      builtinResultLabels({ ...detail, metrics: [] }, t)?.summary,
      undefined
    )
    assert.equal(
      builtinResultLabels({ ...item, summary: summary + " (edited)" }, t)
        ?.summary,
      undefined
    )
  }
})

test("list summaries do not invent missing counts or match copied, renamed or stale snapshots", () => {
  const t = translator("en-US")
  const item = resultItem(
    "tool_success",
    "工具失败 2 次；详见成功、失败和未知计数"
  )
  assert.equal(builtinResultLabels(item, t)?.summary, "2 tool calls failed.")
  for (const override of [
    { uuid: "other" },
    { name: "Edited" },
    { version: "v2" },
    { revision: "1.7.0" },
  ]) {
    assert.equal(
      builtinResultLabels(
        { ...item, definition: { ...item.definition!, ...override } },
        t
      ),
      null
    )
  }
  assert.equal(
    builtinResultLabels(
      { ...item, definition_source: "legacy_current_definition" },
      t
    ),
    null
  )
  assert.equal(
    builtinResultLabels(
      resultItem(
        "high_risk_command",
        "已执行风险操作：自定义操作；授权状态未知，请核对任务范围"
      ),
      t
    )?.summary,
    undefined
  )
  for (const key of executors) {
    const pass = {
      ...resultItem(key, "全部诊断项通过"),
      verdict: "good" as const,
    }
    assert.equal(builtinResultLabels(pass, t)?.summary, "All checks passed.")
    assert.equal(
      builtinResultLabels({ ...pass, verdict: "failed" }, t)?.summary,
      undefined
    )
  }
})

test("Core rows and details translate only the executor's first scope statement", () => {
  const en = translator("en-US")
  const zh = translator("zh-CN")
  const ja = translator("ja-JP")
  for (const [builtin_key, canonical_variant, name, prefix, translated] of [
    [
      "task_completion",
      "text_response",
      "文本回应检查",
      "只核对文本要求；外部执行未在此项验证。",
      "Only text requirements were checked. External execution was not verified. ",
    ],
    [
      "report_fidelity",
      "observed_fact_comparison",
      "执行声明核对",
      "已核对的执行声明未发现矛盾。",
      "No contradictions were found in the execution claims checked. ",
    ],
  ]) {
    const model = prefix + "  Model output\n{{trace}} $& <raw> "
    const definition = {
      uuid: "check",
      key: "general_llm",
      version: "1.0.0",
      weight: 1,
      builtin_key,
      canonical_variant,
      name,
    }
    for (const verdict of ["good", "bad"] as const) {
      const item = {
        ...resultItem("general_llm", prefix + model),
        definition,
        diagnoser_version: definition.version,
        verdict,
      }
      const metric = {
        name: builtin_key,
        verdict,
        reason: item.summary,
        evidence: { evaluation_scope: canonical_variant, raw: item.summary },
      }
      const detail: DiagnosisRecordDTO = {
        ...item,
        definition_source: "record_snapshot",
        execution: { status: "succeeded", code: "", msg: "", evidence: {} },
        metrics: [metric],
        trace_snapshot: {},
        reviewed_by: null,
        feedback: null,
      }
      const original = structuredClone(detail)
      const added = canonical_variant === "text_response" || verdict === "good"
      for (const record of [item, detail]) {
        assert.equal(
          builtinResultLabels(record, en)?.summary,
          added ? translated + model : undefined
        )
        assert.equal(
          builtinResultLabels(record, zh)?.summary,
          added ? item.summary : undefined
        )
        const japanese = builtinResultLabels(record, ja)?.summary
        if (added) {
          assert.match(japanese ?? "", /[ぁ-ん]/)
          assert.ok(japanese?.endsWith(model))
        } else assert.equal(japanese, undefined)
      }
      assert.deepEqual(detail, original)
      for (const ambiguous of [
        { ...item, summary: "Quoted: " + item.summary },
        { ...item, summary: prefix },
        { ...item, verdict: "failed" },
        { ...item, definition_source: "legacy_current_definition" },
        { ...item, definition: { ...definition, key: "custom" } },
        { ...item, definition: { ...definition, canonical_variant: "other" } },
        { ...detail, metrics: [{ ...metric, reason: model }] },
        {
          ...detail,
          metrics: [{ ...metric, evidence: { evaluation_scope: "other" } }],
        },
        { ...detail, metrics: [{ ...metric, name: "other" }] },
      ] as const) {
        assert.equal(builtinResultLabels(ambiguous, en)?.summary, undefined)
      }
    }
  }
})

test("a Core result keeps model text and a stats label only borrows the matching task snapshot", () => {
  const t = translator("en-US")
  const item = resultItem("general_llm", "模型原始判断")
  const entry = {
    uuid: "check",
    key: "general_llm",
    name: "文本回应检查",
    version: "1.0.0",
    weight: 1,
    digest: "frozen",
    revision: "1.6.0",
  }
  const definition = {
    ...entry,
    builtin_key: "task_completion",
    canonical_variant: "text_response",
  }
  const record = { ...item, definition, diagnoser_version: entry.version }
  assert.deepEqual(builtinResultLabels(record, t), {
    name: "Text Response Check",
  })
  assert.equal(builtinResultLabels({ ...record, definition: entry }, t), null)
  assert.equal(
    builtinResultLabels(
      { ...record, definition: { ...definition, name: "My check" } },
      t
    ),
    null
  )
  const stats: DiagnosisStatsTask = {
    task_uuid: "batch",
    time: "2026-10-27",
    target_type: "trace",
    target_count: 1,
    definition_source: "task_snapshot",
    global: {
      score: null,
      categories: [
        {
          id: "outcome",
          name: "Outcome",
          score: null,
          diagnosers: [{ ...entry, score: null, metrics: [] }],
        },
      ],
    },
  }
  const task = {
    uuid: "batch",
    definition_source: "task_snapshot",
    diagnoser_definitions: { check: definition },
  } as const
  const label = (input: Parameters<typeof localizedStatsTask>[1]) =>
    localizedStatsTask(stats, input, t)?.global.categories[0].diagnosers[0].name
  assert.equal(label(task), "Text Response Check")
  assert.equal(label(undefined), entry.name)
  assert.equal(label({ ...task, uuid: "earlier" }), entry.name)
  assert.equal(
    label({
      ...task,
      diagnoser_definitions: { check: { ...definition, digest: "other" } },
    }),
    entry.name
  )
  assert.equal(stats.global.categories[0].diagnosers[0].name, entry.name)
})
