import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import { createInstance } from "i18next"
import { convertUsdAmount } from "../src/features/model-pricing/currency.ts"
import type { NativeTraceMetricsResponse } from "../src/components/traces-otel/api.ts"
import {
  analyzeCosts,
  type CostAnalysis,
} from "../src/components/traces/assistant/costAnalysis.ts"
import {
  asksCost,
  costIntent,
} from "../src/components/traces/assistant/costIntent.ts"
import {
  parseCostIntent,
  type ChangeDirection,
  type CostBasis,
  type CostMeasure,
  type CostScope,
  type RankRequest,
  type UsageMode,
} from "../src/components/traces/assistant/costParser.ts"
import { answerCost } from "../src/components/traces/assistant/costQuestions.ts"
import type { AggregateReply } from "../src/components/traces/assistant/aggregateTypes.ts"

const range = { from: "1792108800000", to: "1792112400000" }
function usage(amount: string, calls: number, unknown = 0) {
  const costCoverage = {
    billableCalls: calls,
    knownCostCalls: calls - unknown,
    reportedCalls: calls - unknown,
    unknownCalls: unknown,
    unknownReasons: unknown ? { "missing_prices:private-rule": unknown } : {},
    manualCalls: 0,
    aliasCalls: 0,
    catalogCalls: 0,
    referenceCalls: 0,
    additive: true,
    currency: "USD",
    knownSubtotal: amount,
    referenceSubtotal: null,
  }
  return { costCoverage, cost: { total: unknown ? null : amount } }
}

function windowCosts(missing = false, model = "review-pro") {
  return analyzeCosts(
    {
      kind: "window",
      range,
      metrics: {
        agent_product: "Codex",
        async load(params) {
          const now = params.from === Number(range.from)
          const unknown = now && missing ? 2 : 0
          const data = {
            traceCount: 3,
            errorCount: 0,
            latencyMs: { count: 0, p95: null },
            meta: {
              ...params,
              filters: [],
              complete: true,
              timeBoundary: "fromInclusiveToExclusive",
            },
            coverage: { billableCalls: 7, knownUsageCalls: 7, knownTokens: 70 },
            usage: usage(
              now ? (unknown ? "50" : "52.88") : "51.44",
              7,
              unknown
            ),
            groups: [
              ...["14", "11", "10", "8", "7"].map((amount, i) => ({
                dimension: "model",
                value: "base-" + i,
                callCount: 1,
                usage: usage(amount, 1),
              })),
              {
                dimension: "model",
                value: model,
                callCount: 2,
                usage: usage(
                  now ? (unknown ? "0" : "2.88") : "1.44",
                  2,
                  unknown
                ),
              },
            ],
          } as NativeTraceMetricsResponse
          return { data }
        },
      },
    },
    new AbortController().signal,
    () => {}
  )
}

async function conversation(result: CostAnalysis, locale = "zh-CN") {
  const i18n = createInstance()
  const translation = JSON.parse(
    readFileSync(
      new URL("../src/i18n/locales/" + locale + ".json", import.meta.url),
      "utf8"
    )
  )
  await i18n.init({
    lng: locale,
    resources: { [locale]: { translation } },
    interpolation: { escapeValue: false },
  })
  const ask = (question: string, previous?: AggregateReply) =>
    answerCost(result, question, previous, i18n.t.bind(i18n), locale)
  return {
    ask,
    t: i18n.t.bind(i18n),
    prompt: translation.traceAssistant.costQA,
  }
}

test("Chinese measure words and quantities keep durations and token counts out of Cost", () => {
  for (const question of [
    "这次调用花了几个小时？",
    "这次调用花费了几个\n小时？",
    "这次调用花费了多少个\n输入 Token？",
    "这次调用花了几小时？余额扣了多少\nToken？",
    "这次调用花费了 2 个小时吗？",
    "这次调用花费了两个小时吗？",
    "这次调用花费了十几个小时吗？",
    "这次调用花费了半个小时吗？",
    "为什么花费了一个半小时？",
    "这次调用花费了 1.5 个小时吗？",
    "重试花费了好几个小时吗？",
    "这次调用花费了 2 个多小时吗？",
    "这次调用花费了两个多小时吗？",
    "这项任务花费了半天吗？",
    "这项任务花费了几个月时间？",
    "这项任务花费了一个半月吗？",
    "这项任务花费了三个多月吗？",
    "这次调用花了多少个 Token？",
    "这次调用花费了多少个输入 Token？",
    "这次调用花了多少个输出Token？",
    "这次调用花了多少枚令牌？",
    "这次调用花了多少个词元？",
    "这次调用花了上万个词元吗？",
    "这次调用花了几千个 Token？",
    "这次调用花费了两万个推理 Token 吗？",
    "这次调用花费了十几万个 Token 吗？",
    "这次调用花费了两万多个缓存 Token 吗？",
    "这次调用花费了 1,000 个输入 tokens 吗？",
    "这次调用花了几个小时，花了多少个输入 Token？",
    "支付接口为什么花费了两个小时？",
  ]) {
    assert.equal(asksCost(question), false, question)
  }
})

test("business names and fields do not turn Chinese measurements into bills", () => {
  for (const question of [
    "收费接口为什么报错了？",
    "调用收费接口花费了两个小时吗？",
    "收费模块花费了多少个输入 Token？",
    "调用收费服务花了几个小时？",
    "调用付款接口花了几个小时？",
    "查询账户余额花了多少个 Token？",
    "校验实付金额花费了两个小时吗？",
    "这次调用花了几个小时？账户余额扣了多少次？",
    "这次调用花了几个小时？余额扣了多少个 Token？",
    "校验订单金额花费了两个小时吗？",
    "计算订单总金额花了多少个 Token？",
    "为什么结算金额校验花了几个小时？",
    "这个矩阵有几元？",
    "这次调用花了几个小时，加载了几个模块？",
    "这次调用花了几个小时，解析了多少个元素？",
    "这次调用花了几个小时？余额扣了多少元素？",
    "这次调用花了几小时？解析了多少个二元组？",
    "这次调用花了几个小时训练二元分类模型？",
    "三元表达式解析花了多少个 Token？",
    "这次调用花了几小时？这个矩阵有几元？",
    "读取 4 块 GPU 花了几个小时？",
    "这次调用花了几小时？读取了两块磁盘？",
    "分成 10 块后花了多少个输入 Token？",
    "这次调用花了几个小时？文档一共切了多少块？",
    "这次调用花了多少块 GPU 的时间？",
    "这次调用花了几个小时？为什么没返回订单金额？",
    "这次调用花了几个小时？折扣 20% 的接口出错了吗？",
    "处理支付数据花了多少个 Token？",
    "订单金额数据解析花了几个小时？",
    "支付接口花费了两个小时，处理了多少个二元组？",
    "花了几小时？余额扣了多少输入和输出 Token？",
    "花了几小时？余额扣了多少个模型 Token？",
    "花了几小时？余额扣了多少总 Token？",
  ]) {
    assert.equal(asksCost(question), false, question)
  }
})

test("code references, business fields and non-monetary deductions stay ordinary", () => {
  for (const question of [
    "为什么模板里的 $1 没有替换？",
    "第一个参数是 $1 吗？",
    "这次替换用的是 $1 吗？",
    "根节点元信息是什么？",
    "根节点元信息为什么没返回？",
    "这次调用返回了几个钱包地址？",
    "这次调用处理了多少个钱包？",
    "为什么支付接口里的 $1 没有替换？",
    "支付接口里的 $1 占位符为什么没替换？",
    "扣除 $1 对应的字段后耗时变短了吗？",
    "这次调用花了几个小时，支付接口里的 $1 占位符为什么没替换？",
    "$1 为什么没有替换？",
    "为什么 awk 命令里的 $0 解析失败了？",
    "正则替换中的 $1 和 $2 为什么为空？",
    "这次调用花了几个小时调试 $1 参数？",
    "接口返回的折扣是多少？",
    "这个订单的折扣是 0.8 吗？",
    "折扣是几折？",
    "订单金额是 0 吗？",
    "接口返回的订单金额是多少？",
    "订单金额是多少个字段算出来的？",
    "这次调用扣减了多少库存？",
    "扣除几个字段后耗时变短了？",
    "过滤步骤扣除了多少重复结果？",
    "扣掉几个无效样本后准确率提高多少？",
    "为什么这次评分扣了多少？",
    "余额扣了多少个字符？",
    "从账户余额中实际扣了多少个 Token？",
    "余额扣了多少块 GPU 的配额？",
    "这次调用花了几个小时？余额扣了多少个商品？",
    "支付了几个接口才成功？",
    "扣除三元组后耗时变短了吗？",
    "扣除二元特征后准确率变高了吗？",
    "扣掉两块 GPU 后还能运行吗？",
    "两块 5GB 的缓存用了多少 Token？",
    "两块五号电池消耗了多少时间？",
    "花了几个小时？扣除了二元索引吗？",
    "这个算子是一元还是二元？",
    "一元二次方程解析花费了几秒？",
    "二元是对称的吗？",
    "这次调用花了多少 Token 2 次重试都失败了吗？",
    "这次调用花了多少 Token  2 次重试都失败了吗？",
  ]) {
    assert.equal(asksCost(question), false, question)
  }
})

test("a follow-up preserves a separate billing question or token count", () => {
  const debit = "这次调用花了几个小时？账户余额扣了多少"
  const total = "这次调用花了多少个 Token？总共花了多少"
  for (const separator of ["\n", "\r\n", " "]) {
    assert.equal(asksCost(debit + separator + "请给出明细"), true)
    assert.equal(asksCost(debit + separator + "Token 请给出明细"), false)
    assert.equal(asksCost(total + separator + "请给出明细"), true)
  }
})

test("English token units in Chinese balance questions remain measurements", () => {
  for (const unit of ["input tokens", "output tokens", "reasoning tokens"]) {
    const question = "这次调用花了几小时？余额扣了多少 " + unit
    assert.equal(asksCost(question + "？"), false, unit)
    assert.equal(asksCost(question + " 请给出明细"), false, unit)
  }
})

test("combined token counts with or without 和 stay distinct from payments", () => {
  for (const unit of ["输入输出 Token", "输入和输出 Token"]) {
    const debit = "这次调用花了几个小时？账户余额扣了多少" + unit + "？"
    assert.equal(asksCost(debit), false, debit)
    assert.equal(asksCost(debit + "实际付款是 20 元吗？"), true, unit)
    assert.equal(asksCost("这次调用花费了多少" + unit + "？"), false, unit)
    assert.equal(asksCost("这次调用花费了多少个" + unit + "？"), false, unit)
  }
})

test("balance deductions distinguish token counts from token fees", () => {
  for (const unit of [
    "输入输出 Token",
    "输入和输出 Token",
    "（输入输出 Token）",
  ]) {
    const count = "账户余额扣了多少" + unit
    assert.equal(asksCost(count + "？"), false, count)
    assert.equal(asksCost(count + " 请给出明细"), false, count)
    for (const fee of [
      "费",
      "费用",
      "的服务费",
      "的调用费",
      "使用费",
      "的钱",
      "的金额",
      "费 请给出明细",
    ]) {
      const question = count + " " + fee + "？"
      assert.equal(asksCost(question), true, question)
    }
  }
})

test("time spent and free quota after a token count are not charges", () => {
  for (const question of [
    "这次调用花了多少 Token 费了多久？",
    "这次调用花了多少输入输出 Token 费时这么久？",
    "账户余额扣了多少输入输出 Token 免费额度？",
  ]) {
    assert.equal(asksCost(question), false, question)
  }
})

test("parentheses around a currency keep amounts and billing questions local", () => {
  const duration = "这次调用花了几个小时？"
  for (const unit of ["元", "（元）"]) {
    assert.equal(asksCost(duration + "账户余额扣了多少" + unit + "？"), true)
    assert.equal(asksCost(duration + "总共花了多少" + unit + "？"), true)
    assert.equal(asksCost(duration + "总共花了 20" + unit + "吗？"), true)
  }
})

test("a line break ends a billing question unless the measurement continues", () => {
  for (const newline of ["\n", "\r\n"]) {
    const debit = "这次调用花了几个小时？账户余额扣了多少" + newline
    assert.equal(asksCost(debit + "Token？"), false)
    assert.equal(asksCost(debit + "个输入 Token？"), false)
    assert.equal(asksCost("这次调用花费了" + newline + "几个小时？"), false)
    assert.equal(asksCost(debit + "元？"), true)
  }
})

test("payment wording does not change the meaning of a monetary unit", () => {
  for (const verb of ["扣了", "扣除了", "扣掉了", "扣减了", "实际付款要"]) {
    for (const amount of ["20 元", "20 块", "两块五", "一元", "1 元"]) {
      const question = "这次调用花了几个小时，" + verb + amount + "吗？"
      assert.equal(asksCost(question), true, question)
    }
    assert.equal(asksCost(verb + "多少个 Token？"), false, verb)
  }
})

test("a balance deduction stays local across spellings and sentence endings", () => {
  for (const amount of ["1 元", "一元", "20 元", "20 块", "20 块钱"]) {
    for (const end of ["。", ".", "后还剩多少？", "就够了吗？", "算贵吗？"]) {
      const question = "这次调用花了几个小时，账户余额扣了" + amount + end
      assert.equal(asksCost(question), true, question)
    }
  }
})

test("a separate amount stays local with colloquial units and trailing qualifiers", () => {
  for (const charge of [
    "20 元够吗",
    "20 元算贵吗",
    "一共 20 元整",
    "一共 20 元不到",
    "一共 20 元以上",
    "一共 20 元上下",
    "超过 20 元就会报警吗",
    "一元够吗",
    "几元",
    "合计几元",
    "几块",
    "几块钱",
    "几块左右",
    "总共 20 块",
    "总共两块五吗",
    "总共两块半吗",
    "总共 20 块 5 吗",
    "扣了 5 毛吗",
    "余额扣了 20 块了吗",
    "余额扣了 20 块以上吗",
    "账户余额扣了两块五吗",
    "20 块是从账户余额扣的吗",
    "这 20 块是从账户余额扣的吗",
    "$20 是从账户余额扣的吗",
  ]) {
    for (const prefix of [
      "这次调用花了几个小时？",
      "这次调用花了多少个 Token，",
    ]) {
      const question = prefix + charge + "？"
      assert.equal(asksCost(question), true, question)
    }
  }
})

test("a charge in either clause stays local regardless of punctuation", () => {
  const duration = "这次调用花了几个小时"
  for (const separator of ["？", "，", "。", "?", ",", "：", " ", ""]) {
    for (const charge of [
      "账户余额扣了 20 元吗",
      "账户余额扣了20元吗",
      "实际付款是二十元吗",
      "从余额中扣除了 1,000.50 元吗",
      "账户余额扣了 20 多元吗",
      "实际付款金额是不是 20 元",
      "实际付款是多少",
      "账户余额扣了多少",
    ]) {
      for (const question of [
        duration + separator + charge + "？",
        charge + separator + duration + "？",
      ]) {
        assert.equal(asksCost(question), true, question)
      }
    }
  }
})

test("a confirmed or approximate amount stays local in either word order", () => {
  for (const charge of [
    "账户余额扣了 20多元吗",
    "账户余额扣了不到 20 元吗",
    "账户余额扣了近 20 元吗",
    "账户余额扣了不到 20 块吗",
    "账户余额扣的是不是 20 元",
    "实际付款是 20 块左右吗",
    "实付金额是否为 20 元",
    "账户余额扣了 20 块还是 30 块",
    "付了 20 元吗",
    "这条 Trace 花了 5 毛钱吗",
    "这条 Trace 花了点钱吗",
    "这条 Trace 花了两块五吗",
    "这条 Trace 花了两块半吗",
    "花了 20 多元吗",
    "20 元是从账户余额扣的吗",
  ]) {
    assert.equal(asksCost(charge + "？"), true, charge)
    const mixed = "这次调用花了多少个输入 Token，" + charge + "？"
    assert.equal(asksCost(mixed), true, mixed)
  }
})

test("cache token units have the same meaning with and without a measure word", () => {
  for (const label of ["缓存命中", "缓存读取", "缓存写入"]) {
    for (const quantity of ["多少", "多少个", "20 个"]) {
      const count = quantity + label + " Token"
      const question = "这次调用花了几小时？余额扣了" + count + "？"
      assert.equal(asksCost(question), false, question)
      assert.equal(asksCost("这次调用花费了" + count + "？"), false, count)
      assert.equal(
        asksCost(question + "实际付款是不是 20 元？"),
        true,
        question
      )
    }
  }
})

test("a payment does not depend on recognizing a nearby duration", () => {
  for (const question of [
    "账户余额扣了 20 元吗？",
    "实际付款是多少？",
    "这次调用花了几小时？实际付款是多少来着？",
    "这次调用花了几小时？实际付款是多少港币？",
    "这次调用花了几小时？账户余额扣了多少来着？",
    "这次调用失败了，账户余额扣了 20 元吗？",
    "这次调用花了很长时间，账户余额扣了 20 元吗？",
    "这次调用花了点时间，扣了 20 元吗？",
    "这次调用花了一整天，一共 20 元吗？",
    "这次调用花了几个小时？实际付款：¥20 吗？",
    "这次调用花了几个小时，余额扣费了吗？",
    "这次调用花了几个小时，还是花钱买了服务？",
    "这次调用花了几个小时？实际付款大约是多少？",
    "这次调用花了几个小时？账户余额总共扣掉了多少？",
    "这次调用花了几个小时？账户余额实际扣了多少？",
    "这次调用花了几个小时，从账户余额中实际扣了多少？",
    "这次调用花了几个小时？账户余额扣了钱吗？",
    "实际付款是多少,100次重试花了几小时？",
    "这次调用花了几个小时，请问收费多少才合理？",
    "这次调用花了几个小时，要支付多少才能完成？",
    "这次调用花了几个小时：请问金额是多少对吗？",
    "这次调用花了几个小时？实际付款是多少 RMB？",
    "这次调用花了几个小时？账户余额扣了 ¥20 吗？",
    "这次调用花了几个小时？账户余额扣了 $20 吗？",
    "这条 Trace 花了 ￥20 吗？",
    "这次调用花了这么多块吗？",
    "这次调用花了好多元吗？",
    "花了两块买了多少个 Token？",
  ]) {
    assert.equal(asksCost(question), true, question)
  }
})

test("the full unit distinguishes deductions in money from tokens and counts", () => {
  const prefix = "这次调用花了几小时？余额扣了"
  for (const quantity of [
    "多少 Token",
    "多少Token",
    "多少个 Token",
    "多少 个 输入 tokens",
    "多少 词元",
    "多少枚令牌",
    "20 个 Token",
    "多少 次",
    "多少积分",
    "多少 MB",
    "多少个配额",
    "多少条记录",
  ]) {
    const question = prefix + quantity + "？"
    assert.equal(asksCost(question), false, question)
    const mixed = question + "实际付款是多少？"
    assert.equal(asksCost(mixed), true, mixed)
  }
  assert.equal(asksCost(prefix + "多少 元？"), true)
  assert.equal(asksCost("这次调用花了几个小时，支付了多少个 Token？"), false)
  assert.equal(asksCost("这次调用花了几个小时余额扣了多少 Token？"), false)
})

test("a separate payment or balance deduction keeps a Chinese measurement local", () => {
  for (const measurement of [
    "这次调用花了几个小时？",
    "这次调用花了多少个输入 Token？",
  ]) {
    assert.equal(asksCost(measurement), false, measurement)
    for (const payment of [
      "实际付款是多少？",
      "账户余额扣了多少？",
      "实付金额是多少？",
      "实际付款 是多少啊？",
      "实际支付金额是多少？",
      "从余额中扣除了多少？",
    ]) {
      assert.equal(asksCost(measurement + payment), true, measurement + payment)
      assert.equal(asksCost(payment + measurement), true, payment + measurement)
    }
  }
})

test("Chinese billing questions stay local even when another phrase measures time or tokens", () => {
  for (const question of [
    "这次调用花费天价吗？",
    "这次调用花了几个钱？",
    "这次调用花了多少个输入 Token，才花了几个钱？",
    "这次调用花了多少个输入 Token，总共花了多少美金？",
    "这次调用花了不少钱吗？",
    "这次调用花了 20 块吗？",
    "这条 Trace 花了五百元对吗？",
    "花了20元买了多少 Token？",
    "这次调用花了整整二十元吗？",
    "这条 Trace 花了 ￥20 元吗？",
    "这次调用花了几个小时？账户余额扣了 20 元对吗？",
    "过去几个小时总共花了多少？",
    "过去几个月的 Token 花费是多少？",
    "这条 Trace 的花费周期是什么？",
    "这次调用花了多少个 Token，折合多少钱？",
    "这次调用花了多少个词元，折合多少元？",
    "这次调用花了多少个词元，多少元？",
    "这次调用花了几个小时，扣了 20 元吗？",
    "折合多少元？这次调用花了多少个词元？",
    "这次调用花费了 2 个小时，费用是多少？",
    "这条 Trace 花费了 2 个小时，总共花了多少？",
    "这条 Trace 花费了两个小时，总花费是多少？",
    "总共花了多少？这条 Trace 花费了几个小时？",
    "这次调用花了多少个输入 Token，收费多少？",
    "这次调用花了多少个输入 Token，金额是多少？",
    "这次调用花了几个小时，金额是多少啊？",
    "这次调用花了几千个 Token，是否收费？",
    "这次调用花了多少个输入 Token，收费吗？",
    "这次调用花了上万个词元，收费多少？",
    "这次调用花了大约两千个词元，收费多少？",
    "这次调用花了 1.5k 个词元，收费多少？",
    "这条 Trace 花费了 2 个小时，how much did we spend?",
    "这次调用花费了半个小时，要支付多少？",
    "这次调用花了几千个 Token，怎么收费？",
    "这次调用花费了两个小时，耗资多少？",
  ]) {
    assert.equal(asksCost(question), true, question)
  }
})

test("changes compare full totals and a follow-up can address a growth driver outside the displayed top five", async () => {
  const result = await windowCosts()
  const { ask } = await conversation(result)
  assert.equal(result.totalRows, 6)
  assert.ok(!result.ranked.some((m) => m.label === "review-pro"))
  const total = ask("本期总费用是多少？")
  assert.equal(total.topic, "total")
  assert.match(total.text, /52\.88/)
  assert.deepEqual(
    total.chart?.rows.map((r) => r.value),
    [51.44, 52.88]
  )
  const delta = ask("比上个时段增加了多少？", total)
  assert.match(delta.text, /\+USD 1\.44/)
  const driver = ask("哪个模型贡献了最多增量？", delta)
  assert.equal(driver.model, "review-pro")
  assert.equal(driver.rankMode, "increase")
  assert.deepEqual(
    driver.comparison?.rows.map((r) => [
      r.label,
      r.baselineValue,
      r.currentValue,
    ]),
    [["review-pro", 1.44, 2.88]]
  )
  const prior = ask("它上个时段花了多少？", driver)
  assert.equal(prior.period, "previous")
  assert.match(prior.text, /review-pro.*USD 1\.44/)
  const saved = ask("如果本期减少它 20% 的用量，预计能节省多少？", prior)
  assert.match(saved.text, /review-pro.*USD 2\.88.*USD 0\.576/)
  assert.deepEqual(
    saved.chart?.rows.map((r) => r.value),
    [2.88, 2.304]
  )
})

test("suggestions resolve in all three languages and the model context survives a period change", async () => {
  const result = await windowCosts(),
    partial = await windowCosts(true)
  for (const locale of ["en-US", "ja-JP", "zh-CN"]) {
    const { ask, prompt } = await conversation(result, locale)
    for (const topic of ["total", "change", "drivers", "rank", "coverage"]) {
      const q = prompt["ask" + topic[0].toUpperCase() + topic.slice(1)]
      const reply = ask(q)
      assert.equal(reply.topic, topic, q)
      assert.ok(reply.supported, q)
      assert.ok(reply.chart || reply.comparison, q)
    }
    const driver = ask(prompt.askDrivers)
    const prior = ask(prompt.askPrevious, driver)
    assert.equal(prior.model, "review-pro", prompt.askPrevious)
    assert.equal(prior.period, "previous")
    assert.match(ask(prompt.askSavings, prior).text, /0\.288/)
    assert.equal(ask(prompt.askOverallSavings).topic, "savings")
    const gaps = (await conversation(partial, locale)).ask(prompt.askGaps)
    assert.equal(gaps.model, "review-pro", prompt.askGaps)
    assert.doesNotMatch(gaps.text, /private-rule/)
    assert.ok(gaps.supported)
  }
})

test("pricing gaps explain missing tariff conditions and invalid reported costs in each language", async () => {
  const partial = await windowCosts(true)
  partial.periods.at(-1)!.coverage.unknownReasons = {
    "tariff_condition_missing:private-rule": 1,
    invalid_reported_cost: 1,
  }
  for (const locale of ["en-US", "ja-JP", "zh-CN"]) {
    const { ask, prompt, t } = await conversation(partial, locale)
    const { text } = ask(prompt.askGaps)
    for (const code of ["tariff_condition_missing", "invalid_reported_cost"]) {
      assert.ok(text.includes(t("modelPricing.reasons." + code)), locale)
    }
    assert.doesNotMatch(text, /private-rule|modelPricing\.reasons\./)
  }
})

test("unpriced calls cannot become zero, a spend ranking, a savings claim or a comparable total", async () => {
  const { ask } = await conversation(await windowCosts(true))
  for (const q of [
    "总费用比上期变化了多少？",
    "哪个模型花费最多？",
    "用量减少 20% 能省多少？",
    "review-pro 费用？",
  ]) {
    const reply = ask(q)
    assert.equal(reply.supported, false, q)
    assert.doesNotMatch(reply.text, /USD 0\.00/)
    assert.ok(reply.chart?.rows.every((r) => r.display.includes("%")) ?? true)
  }
  const gaps = ask("哪些模型还没计价？")
  const overall = ask("本期总费用是多少？", gaps)
  const comparison = ask("比上个时段多花了多少？", overall)
  assert.equal(comparison.model, undefined)
  assert.match(comparison.text, /5\/7.*50\.00/)
  assert.match(ask("上个时段呢？", overall).text, /51\.44/)
  assert.match(ask("review-pro 上个时段的费用？").text, /1\.44/)
  assert.match(ask("base-0 花费多少？").text, /14\.00/)
  assert.equal(ask("最贵模型用量减少 20% 能省多少？").supported, false)
})

test("ambiguous inputs, dates outside the queried windows and invalid scenarios fail closed", async () => {
  const { ask } = await conversation(await windowCosts())
  for (const q of [
    "review-pro 和 base-1 花了多少？",
    "review-pro-plus 总费用？",
    "昨天费用是多少？",
    "当前页费用是多少？",
    "按小时看费用趋势",
    "用量减少 110% 能省多少？",
    "如果减少 10% 或 30% 能省多少？",
    "如果减少 -20% 呢？",
    "如果用量减少到 120% 能省多少？",
    "如果用量增加 1500% 呢？",
  ]) {
    const reply = ask(q)
    assert.equal(reply.supported, false, q)
    assert.equal(reply.chart, undefined)
  }
})

test("a scenario on the highest-cost model uses its measured spend and the selected display currency", async () => {
  const result = await windowCosts()
  const { ask, t } = await conversation(result, "en-US")
  const scenario = ask("最贵模型用量减少 20% 能省多少？")
  assert.equal(scenario.model, "base-0")
  assert.deepEqual(
    scenario.chart?.rows.map((r) => r.value),
    [14, 11.2]
  )
  const converted = answerCost(
    result,
    "How did total spend change?",
    undefined,
    t,
    "en-US",
    (amount) => convertUsdAmount(amount, "CNY", { CNY: "7" })
  )
  assert.match(converted.text, /CNY 10\.08/)
  assert.equal(converted.chart?.rows[0].display, "CNY 360.08")
})

test("trace and session answers cannot borrow a window or a model breakdown", async () => {
  const { costCoverage } = usage("0", 2)
  for (const kind of ["session", "trace"] as const) {
    const { ask } = await conversation(
      await analyzeCosts(
        { kind, evidence: { coverage: costCoverage, total: "0" } },
        new AbortController().signal,
        () => assert.fail()
      )
    )
    assert.match(ask("总费用是多少？").text, /USD 0\.00/)
    assert.match(ask("付款模块总共花了多少钱？").text, /USD 0\.00/)
    for (const question of [
      "账户余额扣了 20 元吗？",
      "实际付款是多少？",
      "20 元是从账户余额扣的吗？",
      "20 元是从账户余额扣的吧？",
      "20 元是从账户余额扣的么？",
      "这 20 块是从账户余额扣的吗？",
      "实际付款要 20 元吗？",
      "实际付款要 20 块吗？",
      "实际付款要 $20 吗？",
      "这 $20 是从账户余额扣的吗？",
      "20 元，是从账户余额扣的吗？",
      "这条 Trace 花了 20 元，是从账户余额扣的吗？",
      "实际付款，20 元吗？",
      "20 美元是从账户余额扣的吗？",
      "20（美元）是从账户余额扣的吗？",
      "这条 Trace 花了几个小时？账户余额扣了 20（美元）吗？",
      "这次调用花了几个小时？账户余额扣了 20（元）吗？",
      "这次调用花了几个小时？账户余额扣了 20（块）吗？",
      "实际付款是 20 美元吗？",
      "花了几个小时，20 元是从账户余额扣的吗？",
      "实际付款金额是不是 20 元？",
      "20 块是从账户余额扣的吗？",
      "账户余额扣了两块五吗？",
      "账户余额扣了 5 毛钱吗？",
      "订单金额是 0 元吗？",
      "为什么订单金额是 100 元？",
      "这次调用花了几个小时，实际付款是 RMB 20 吗？",
      ...["USD", "RMB", "CNY", "人民币"].flatMap((unit) => [
        `账户余额扣了 ${unit} 20 吗？`,
        `账户余额扣了 20 ${unit} 吗？`,
      ]),
    ]) {
      assert.equal(asksCost(question), true, question)
      assert.equal(ask(question).supported, false, question)
    }
    assert.equal(ask("上个时段呢？").supported, false)
    assert.equal(ask("哪个模型最贵？").supported, false)
  }
})

test("explicit calendar years and unsupported dimensions never inherit a model or chart", async () => {
  const { ask } = await conversation(await windowCosts(), "en-US")
  const rank = ask("Which model cost the most?")
  for (const q of [
    "2025年费用是多少？",
    "What was the cost in 2025?",
    "去年费用是多少？",
    "一昨年の費用は？",
    "Which call cost the most?",
    "Which trace cost the most?",
    "Which day had the most cost?",
    "哪次调用最贵？",
    "哪天费用最高？",
    "どの呼び出しの費用が最も高い？",
    "How many models were used?",
    "有几个模型？",
    "モデルは何種類？",
    "Which model had the most calls?",
    "Which model had the highest usage?",
    "Which model cost the most per request?",
    "Which cost the most?",
    "Which model?",
    "Which model cost the least?",
    "哪次模型调用最贵？",
  ]) {
    const reply = ask(q, rank)
    assert.equal(reply.supported, false, q)
    assert.equal(reply.chart, undefined, q)
  }
  assert.equal(ask("How much did we spend on all models?", rank).topic, "total")
  for (const q of [
    "Show spending by model",
    "各个模型花费多少？",
    "每个模型的费用？",
  ])
    assert.equal(ask(q).model, "base-0", q)
  for (const q of [
    "模型调用总费用是多少？",
    "How much did our model calls cost?",
    "モデル呼び出しの合計費用は？",
  ])
    assert.match(ask(q).text, /USD 52\.88/, q)
})

test("observed drops use the measured change even when the premise is wrong", async () => {
  const { ask } = await conversation(await windowCosts(), "en-US")
  for (const q of [
    "Why did total cost drop by 10%?",
    "Total spend decreased 10%?",
    "总费用为什么下降了10%？",
    "総費用はなぜ10％減少した？",
    "Why did we cut costs by 10%?",
  ]) {
    const reply = ask(q)
    assert.equal(reply.topic, "change", q)
    assert.match(reply.text, /\+USD 1\.44.*\+2\.80%/, q)
    assert.deepEqual(
      reply.chart?.rows.map((r) => r.value),
      [51.44, 52.88],
      q
    )
  }
  for (const q of [
    "What if usage drops by 10%?",
    "Cut usage by 10%",
    "用量减少 10% 能省多少？",
    "利用量を10％削減すると？",
  ]) {
    assert.equal(ask(q).topic, "savings", q)
  }
})

test("native amounts bypass USD conversion while comparisons require comparable totals", async () => {
  for (const unknown of [0, 1]) {
    const { costCoverage, cost } = usage("123", 2, unknown)
    const result = await analyzeCosts(
      {
        kind: "trace",
        evidence: {
          coverage: { ...costCoverage, currency: "JPY" },
          total: cost.total,
        },
      },
      new AbortController().signal,
      () => assert.fail()
    )
    const { ask, t } = await conversation(result, "en-US")
    const answer = answerCost(
      result,
      "How much did we spend in total?",
      undefined,
      t,
      "en-US",
      () => assert.fail("non-USD conversion")
    )
    assert.equal(answer.supported, !unknown)
    assert.match(answer.text, /JPY 123/)
    assert.doesNotMatch(answer.text, /USD/)
    assert.equal(answer.chart, undefined)
    assert.equal(ask("How much did this trace cost?").supported, !unknown)
    assert.equal(ask("How much did this session cost?").supported, false)
  }
  const mixed = await windowCosts()
  mixed.periods[1].coverage.currency = "JPY"
  const { ask } = await conversation(mixed)
  assert.match(ask("总费用是多少？").text, /JPY 52.88/)
  for (const q of ["费用变化多少？", "哪个模型最贵？"]) {
    assert.equal(ask(q).supported, false, q)
    assert.equal(ask(q).chart, undefined, q)
  }
})

test("explicit months, unrecognized model IDs and unsupported rankings cannot inherit a spend target", async () => {
  const result = await windowCosts()
  const { ask } = await conversation(result, "en-US")
  const prior = ask("Which model cost the most?")
  for (const q of [
    "How much did we spend in November?",
    "十一月的费用是多少？",
    "11月の費用は？",
    "过去24h的费用",
    "What did o3 cost?",
    "o3 上个时段花了多少钱？",
    "How did costs for review-pro and o3 change?",
  ]) {
    for (const context of [undefined, prior]) {
      const reply = ask(q, context)
      assert.equal(reply.supported, false, q)
      assert.equal(reply.chart, undefined, q)
      assert.equal(reply.comparison, undefined, q)
    }
  }
  assert.match(
    ask("How did total spend change by percentage?").text,
    /\+2\.80%/
  )
  assert.equal(
    ask("Which model had the largest cost increase?").model,
    "review-pro"
  )
  const known = await conversation(await windowCosts(false, "o3"), "en-US")
  assert.match(known.ask("What did o3 cost?", prior).text, /o3.*2\.88/)
})

test("only explicit usage scenarios produce estimates while ambiguous or contradictory prompts fail closed", async () => {
  const { ask } = await conversation(await windowCosts(), "en-US")
  for (const q of [
    "降到20%呢？",
    "如果用量为20%，费用是多少？",
    "用量减少 20 到 30% 能省多少？",
    "What if we don't reduce usage by 20%?",
    "What if prices drop by 20%?",
    "If we cut usage by 20% and double prices?",
    "How much could we save with 20% more usage?",
    "How much could we save without 20% less usage?",
    "How much could we save with 20% less usage fees?",
    "What if we reduce usage to 120%?",
    "What if we increase usage by 1500%?",
  ]) {
    const reply = ask(q)
    assert.equal(reply.supported, false, q)
    assert.equal(reply.chart, undefined, q)
  }
  for (const q of [
    "如果用量降低20%，能省多少？",
    "If we reduce usage by 20%, how much would we save?",
    "How much could we save with 20% less usage?",
    "利用量を20％削減すると？",
  ]) {
    const reply = ask(q)
    assert.equal(reply.supported, true, q)
    assert.deepEqual(
      reply.chart?.rows.map((row) => row.value),
      [52.88, 42.304],
      q
    )
  }
  for (const q of [
    "如果用量减少到 10% 能省多少？",
    "What if we reduce usage to 10%?",
    "利用量を10％に削減したら？",
  ]) {
    const reply = ask(q)
    assert.equal(reply.supported, true, q)
    assert.deepEqual(
      reply.chart?.rows.map((row) => row.value),
      [52.88, 5.288],
      q
    )
  }
  for (const q of [
    "如果用量降到20%，能省多少？",
    "What if we cut usage to 20%?",
    "利用量を20％に削減したら？",
  ]) {
    const reply = ask(q)
    assert.equal(reply.supported, true, q)
    assert.deepEqual(
      reply.chart?.rows.map((row) => row.value),
      [52.88, 10.576],
      q
    )
  }
  for (const q of [
    "如果用量上涨20%，费用是多少？",
    "What if usage rises by 20%?",
    "利用量が20％増加したら？",
  ]) {
    const reply = ask(q)
    assert.equal(reply.supported, true, q)
    assert.deepEqual(
      reply.chart?.rows.map((row) => row.value),
      [52.88, 63.456],
      q
    )
  }
})

test("resolve short IDs only within the requested period and distinguish unrecognized units", async () => {
  const result = await windowCosts(false, "vendorA/o3")
  const { ask } = await conversation(result)
  const current = ask("o3 花了多少？")
  assert.equal(current.model, "vendorA/o3")
  assert.match(current.text, /2\.88/)
  assert.equal(ask("它上个时段花了多少？", current).period, "previous")
  for (const q of ["vendorA/o3 花了多少时间？", "vendorA/o3 花了多少积分？"]) {
    assert.equal(ask(q).supported, false)
  }
  result.periods[0].models[0].label = "vendorB/o3"
  assert.equal(ask("What did o3 cost?").model, "vendorA/o3")
  const ambiguous = ask("o3 上个时段花了多少？", current)
  assert.equal(ambiguous.supported, false)
  assert.deepEqual(ambiguous.choices?.map((c) => c.label).sort(), [
    "vendorA/o3",
    "vendorB/o3",
  ])
  assert.equal(
    ask("vendorB/o3 上个时段花了多少？", current).model,
    "vendorB/o3"
  )
})

test("short names do not select prefixes and explicit targets override earlier turns", async () => {
  const result = await windowCosts(false, "vendorA/o3-mini")
  const { ask } = await conversation(result)
  const prior = ask("vendorA/o3-mini 花了多少钱？")
  assert.equal(ask("o3 花了多少？", prior).supported, false)
  result.periods[1].models[0].label = "vendorB/o3"
  result.periods[1].models[1].label = "o3"
  for (const q of ["o3 花了多少钱？", "What did o3 cost?", "o3 の費用は？"]) {
    assert.equal(ask(q, prior).model, "o3")
  }
})

async function multiModelWindow(options?: {
  currency?: string
  previousCurrency?: string
  previousAdditive?: boolean
}) {
  const cur = options?.currency ?? "USD"
  const prevCur = options?.previousCurrency ?? cur
  const prevAdditive = options?.previousAdditive ?? true
  const mkUsage = (
    amount: string,
    calls: number,
    currency: string,
    additive = true
  ) => {
    const u = usage(amount, calls)
    u.costCoverage.currency = currency
    u.costCoverage.additive = additive
    if (!additive) {
      u.costCoverage.knownSubtotal = null
      u.cost.total = null
    }
    return u
  }
  return analyzeCosts(
    {
      kind: "window",
      range,
      metrics: {
        agent_product: "Codex",
        async load(params) {
          const isCurrent = params.from === Number(range.from)
          const currency = isCurrent ? cur : prevCur
          const additive = isCurrent ? true : prevAdditive
          const rows = isCurrent
            ? [
                { value: "model-a", amount: "6", calls: 6 },
                { value: "model-b", amount: "100", calls: 10 },
                { value: "model-c", amount: "40", calls: 4 },
                { value: "model-d", amount: "50", calls: 5 }, // zero baseline
                { value: "model-s", amount: "60", calls: 6 },
              ]
            : [
                { value: "model-a", amount: "2", calls: 2 },
                { value: "model-b", amount: "80", calls: 8 },
                { value: "model-c", amount: "100", calls: 10 },
                { value: "model-s", amount: "60", calls: 6 },
              ]
          const totalCalls = rows.reduce((s, r) => s + r.calls, 0)
          const totalAmount = isCurrent ? "256" : "242"
          return {
            data: {
              traceCount: rows.length,
              errorCount: 0,
              latencyMs: { count: 0, p95: null },
              meta: {
                ...params,
                filters: [],
                complete: true,
                timeBoundary: "fromInclusiveToExclusive",
              },
              coverage: {
                billableCalls: totalCalls,
                knownUsageCalls: totalCalls,
                knownTokens: 100,
              },
              usage: mkUsage(totalAmount, totalCalls, currency, additive),
              groups: rows.map((row) => ({
                dimension: "model",
                value: row.value,
                callCount: row.calls,
                usage: mkUsage(row.amount, row.calls, currency, additive),
              })),
            } as NativeTraceMetricsResponse,
          }
        },
      },
    },
    new AbortController().signal,
    () => {}
  )
}

test("chat rankings compare increase, decrease, absolute movement, and growth rate with follow-up mode switching in all 3 locales", async () => {
  const result = await multiModelWindow()
  for (const [locale, queries] of [
    [
      "en-US",
      {
        movement: "Which model had the largest cost change?",
        growth: "Which model had the highest percentage increase in cost?",
        growthFollowUp: "What about by growth rate?",
        movementFollowUp: "What about by absolute movement?",
        decrease: "Which model had the largest cost decrease?",
        pctDecrease: "Which model had the largest percentage decrease in cost?",
      },
    ],
    [
      "zh-CN",
      {
        movement: "哪个模型费用变动最大？",
        growth: "哪个模型的费用增长率最高？",
        growthFollowUp: "按增长率呢？",
        movementFollowUp: "按绝对变动呢？",
        decrease: "哪个模型费用减少最多？",
        pctDecrease: "哪个模型费用降幅最大？",
      },
    ],
    [
      "ja-JP",
      {
        movement: "費用の絶対変動が最大のモデルは？",
        growth: "費用の増加率が最も高いモデルは？",
        growthFollowUp: "増加率では？",
        movementFollowUp: "絶対変動では？",
        decrease: "費用の減少額が最大のモデルは？",
        pctDecrease: "費用の減少率が最も大きいモデルは？",
      },
    ],
  ] as const) {
    const { ask } = await conversation(result, locale)

    // Absolute movement: model-c (−60) ranks above model-d (+50) and model-b (+20)
    const mov = ask(queries.movement)
    assert.equal(mov.supported, true, queries.movement)
    assert.equal(mov.rankMode, "movement", queries.movement)
    assert.equal(mov.model, "model-c", queries.movement)
    assert.match(mov.text, /−USD 60\.00/, queries.movement)
    assert.deepEqual(
      mov.comparison?.rows.map((r) => [r.label, r.deltaSign, r.growthDisplay]),
      [
        ["model-c", "−", "−60.00%"],
        ["model-d", "+", null],
        ["model-b", "+", "+25.00%"],
        ["model-a", "+", "+200.00%"],
      ],
      queries.movement
    )

    // Growth rate: model-a ($2 -> $6, +200%) beats model-b ($80 -> $100, +25%),
    // and zero-baseline model-d is excluded with an explicit note.
    const gr = ask(queries.growth)
    assert.equal(gr.supported, true, queries.growth)
    assert.equal(gr.rankMode, "growth", queries.growth)
    assert.equal(gr.model, "model-a", queries.growth)
    assert.match(gr.text, /\+200\.00%/, queries.growth)
    assert.match(gr.text, /model-d/, queries.growth)
    assert.ok(gr.comparison?.note?.includes("model-d"), queries.growth)
    assert.ok(
      !gr.comparison?.rows.some((r) => r.label === "model-d"),
      queries.growth
    )

    // Follow-up mode switch from movement -> growth -> movement
    const switchedGrowth = ask(queries.growthFollowUp, mov)
    assert.equal(switchedGrowth.supported, true, queries.growthFollowUp)
    assert.equal(switchedGrowth.rankMode, "growth", queries.growthFollowUp)
    assert.equal(switchedGrowth.model, "model-a", queries.growthFollowUp)

    const switchedMov = ask(queries.movementFollowUp, switchedGrowth)
    assert.equal(switchedMov.supported, true, queries.movementFollowUp)
    assert.equal(switchedMov.rankMode, "movement", queries.movementFollowUp)
    assert.equal(switchedMov.model, "model-c", queries.movementFollowUp)

    // Decrease (monetary) and percentage decrease
    const dec = ask(queries.decrease)
    assert.equal(dec.supported, true, queries.decrease)
    assert.equal(dec.rankMode, "decrease", queries.decrease)
    assert.equal(dec.model, "model-c", queries.decrease)

    const pctDec = ask(queries.pctDecrease)
    assert.equal(pctDec.supported, true, queries.pctDecrease)
    assert.equal(pctDec.rankMode, "growth", queries.pctDecrease)
    assert.equal(pctDec.model, "model-c", queries.pctDecrease)
    assert.match(pctDec.text, /−60\.00%/, queries.pctDecrease)
  }
})

test("usage scenarios distinguish reduce by, reduce to, increase by (>100%), 0%/100% bounds, and zero baselines", async () => {
  const result = await multiModelWindow()
  const { ask } = await conversation(result, "en-US")
  const base = ask("How much did model-s cost?")
  assert.equal(base.model, "model-s")
  assert.match(base.text, /USD 60\.00/)

  const by20 = ask("What if we reduce its usage by 20%?", base)
  assert.equal(by20.supported, true)
  assert.match(by20.text, /USD 60\.00.*USD 12\.00.*USD 48\.00/)
  assert.deepEqual(
    by20.chart?.rows.map((r) => r.value),
    [60, 48]
  )

  const to20 = ask("What if we reduce its usage to 20%?", base)
  assert.equal(to20.supported, true)
  assert.match(to20.text, /USD 60\.00.*USD 12\.00.*USD 48\.00/)
  assert.deepEqual(
    to20.chart?.rows.map((r) => r.value),
    [60, 12]
  )

  const up20 = ask("What if we increase its usage by 20%?", base)
  assert.equal(up20.supported, true)
  assert.match(up20.text, /USD 60\.00.*USD 72\.00.*USD 12\.00/)
  assert.deepEqual(
    up20.chart?.rows.map((r) => r.value),
    [60, 72]
  )

  const up150 = ask("What if we increase its usage by 150%?", base)
  assert.equal(up150.supported, true)
  assert.match(up150.text, /USD 60\.00.*USD 150\.00.*USD 90\.00/)
  assert.deepEqual(
    up150.chart?.rows.map((r) => r.value),
    [60, 150]
  )

  const to0 = ask("What if we reduce its usage to 0%?", base)
  assert.equal(to0.supported, true)
  assert.match(to0.text, /zero usage.*USD 0\.00/i)
  assert.deepEqual(
    to0.chart?.rows.map((r) => r.value),
    [60, 0]
  )

  const to100 = ask("What if we reduce its usage to 100%?", base)
  assert.equal(to100.supported, true)
  assert.match(to100.text, /unchanged.*USD 60\.00/i)
  assert.deepEqual(
    to100.chart?.rows.map((r) => r.value),
    [60, 60]
  )

  // Follow-up scenario switch keeps the model target
  const followTo = ask("What about reducing to 50%?", by20)
  assert.equal(followTo.supported, true)
  assert.equal(followTo.model, "model-s")
  assert.deepEqual(
    followTo.chart?.rows.map((r) => r.value),
    [60, 30]
  )

  // Zero observed baseline explains zero explicitly (distinct from missing pricing)
  const { costCoverage } = usage("0", 2)
  const zeroTrace = await analyzeCosts(
    { kind: "trace", evidence: { coverage: costCoverage, total: "0" } },
    new AbortController().signal,
    () => assert.fail()
  )
  const zeroAsk = (await conversation(zeroTrace, "en-US")).ask
  const zeroScenario = zeroAsk("What if we increase usage by 150%?")
  assert.equal(zeroScenario.supported, true)
  assert.equal(zeroScenario.chart, undefined)
  assert.match(zeroScenario.text, /USD 0\.00.*not missing pricing/i)

  // Routing stays local for usage scenarios across all 3 locales
  for (const q of [
    "What if we increase usage by 150%?",
    "What if we reduce usage to 20%?",
    "如果用量上涨 20% 呢？",
    "如果用量降到 20% 呢？",
    "利用量が 20% 増加したら？",
    "利用量を 20% に削減したら？",
  ]) {
    assert.equal(asksCost(q), true, q)
  }
})

test("guardrails catch previous-period overlap, mixed currencies, and allow single native non-USD comparisons", async () => {
  const prevOverlap = await multiModelWindow({ previousAdditive: false })
  const overlapAsk = (await conversation(prevOverlap, "en-US")).ask
  for (const q of [
    "How did total spend change?",
    "Which model had the largest cost change?",
    "Which model had the highest spend growth rate?",
  ]) {
    const reply = overlapAsk(q)
    assert.equal(reply.supported, false, q)
    assert.match(reply.text, /overlap/i, q)
    assert.equal(reply.chart, undefined, q)
    assert.equal(reply.comparison, undefined, q)
  }

  const mixed = await multiModelWindow({
    currency: "JPY",
    previousCurrency: "USD",
  })
  const mixedAsk = (await conversation(mixed, "en-US")).ask
  for (const q of [
    "How did total spend change?",
    "Which model had the largest cost change?",
    "Which model had the highest spend growth rate?",
  ]) {
    const reply = mixedAsk(q)
    assert.equal(reply.supported, false, q)
    assert.match(reply.text, /JPY.*USD/, q)
    assert.equal(reply.chart, undefined, q)
    assert.equal(reply.comparison, undefined, q)
  }

  // Single native currency (JPY) works without calling USD converter
  const pureJpy = await multiModelWindow({ currency: "JPY" })
  const { t } = await conversation(pureJpy, "en-US")
  const askJpy = (q: string) =>
    answerCost(pureJpy, q, undefined, t, "en-US", () =>
      assert.fail("non-USD comparison must not call USD converter")
    )
  const jpyMove = askJpy("Which model had the largest cost change?")
  assert.equal(jpyMove.supported, true)
  assert.equal(jpyMove.model, "model-c")
  assert.match(jpyMove.text, /−JPY 60/)
  assert.equal(jpyMove.comparison?.unit, "JPY")
  const jpyScenario = askJpy("What if we increase model-s usage by 150%?")
  assert.equal(jpyScenario.supported, true)
  assert.match(jpyScenario.text, /JPY 60.*JPY 150/)
})

type CustomRow = {
  value: string
  amount: string
  calls: number
  unknown?: number
}

async function customWindow(
  previousRows: CustomRow[],
  currentRows: CustomRow[]
) {
  const buildUsage = (rows: CustomRow[]) => {
    const totalCalls = rows.reduce((s, r) => s + r.calls, 0)
    const totalUnknown = rows.reduce((s, r) => s + (r.unknown ?? 0), 0)
    const knownSum = rows
      .filter((r) => !(r.unknown && r.unknown === r.calls))
      .reduce((s, r) => s + Number(r.amount), 0)
      .toString()
    return {
      totalCalls,
      usage: usage(knownSum, totalCalls, totalUnknown),
    }
  }
  return analyzeCosts(
    {
      kind: "window",
      range,
      metrics: {
        agent_product: "Codex",
        async load(params) {
          const isCurrent = params.from === Number(range.from)
          const rows = isCurrent ? currentRows : previousRows
          const summary = buildUsage(rows)
          return {
            data: {
              traceCount: rows.length,
              errorCount: 0,
              latencyMs: { count: 0, p95: null },
              meta: {
                ...params,
                filters: [],
                complete: true,
                timeBoundary: "fromInclusiveToExclusive",
              },
              coverage: {
                billableCalls: summary.totalCalls,
                knownUsageCalls: summary.totalCalls,
                knownTokens: summary.totalCalls * 10,
              },
              usage: summary.usage,
              groups: rows.map((row) => ({
                dimension: "model",
                value: row.value,
                callCount: row.calls,
                usage: usage(row.amount, row.calls, row.unknown ?? 0),
              })),
            } as NativeTraceMetricsResponse,
          }
        },
      },
    },
    new AbortController().signal,
    () => {}
  )
}

test("Chinese signed growth answers describe negative, flat, and positive costs neutrally", async () => {
  const previous = [
    { value: "gpt-4o", amount: "10", calls: 1 },
    { value: "claude-sonnet", amount: "10", calls: 1 },
  ]
  for (const [current, expectedPercent, expectedDelta, expectedAfter] of [
    ["8", "−20.00%", "−USD 2.00", "USD 8.00"],
    ["10", "0.00%", "USD 0.00", "USD 10.00"],
    ["12", "+20.00%", "+USD 2.00", "USD 12.00"],
  ] as const) {
    const result = await customWindow(previous, [
      { value: "gpt-4o", amount: current, calls: 1 },
      { value: "claude-sonnet", amount: "5", calls: 1 },
    ])
    const { ask } = await conversation(result)
    const movement = ask("哪个模型费用变动最大？")
    const reply = ask("按增长率排序呢？", movement)
    assert.equal(reply.supported, true)
    assert.equal(reply.rankMode, "growth")
    assert.equal(reply.rankDirection, "signed")
    assert.equal(reply.model, "gpt-4o")
    assert.ok(reply.text.includes(expectedPercent), reply.text)
    assert.ok(
      reply.text.includes(`从 USD 10.00 变为 ${expectedAfter}`),
      reply.text
    )
    assert.ok(reply.text.includes(expectedDelta), reply.text)
    assert.deepEqual(
      reply.comparison?.rows.map((row) => [row.label, row.growthDisplay]),
      [
        ["gpt-4o", expectedPercent],
        ["claude-sonnet", "−50.00%"],
      ]
    )
  }
})

test("Finding 1: an absent model in an incomplete period never borrows period-wide coverage or another model's subtotal in either period order", async () => {
  const partialRows: CustomRow[] = [
    { value: "other-1", amount: "40", calls: 1 },
    { value: "private-2", amount: "0", calls: 1, unknown: 1 },
  ]
  const classicOnly: CustomRow[] = [
    { value: "classic-1", amount: "100", calls: 1 },
  ]

  // Order A: classic-1 present in previous, absent in incomplete current
  const missingInCurrent = await customWindow(classicOnly, partialRows)
  for (const [locale, question, allLabel, periodLabel] of [
    ["en-US", "How did classic-1 spend change?", "All models", "Current"],
    ["zh-CN", "classic-1 费用变化了多少？", "全部模型", "当前"],
    ["ja-JP", "classic-1 の費用はどう変化しましたか？", "全モデル", "現在"],
  ] as const) {
    const { ask } = await conversation(missingInCurrent, locale)
    const reply = ask(question)
    assert.equal(reply.supported, false, `${locale}: ${question}`)
    assert.match(reply.text, /classic-1/, `${locale}: names requested model`)
    assert.ok(
      reply.text.includes(`${periodLabel} · ${allLabel}`),
      `${locale}: labels period-wide coverage as ${periodLabel} · ${allLabel}, got: ${reply.text}`
    )
    assert.ok(
      !reply.text.includes(`${periodLabel} · classic-1`),
      `${locale}: must never attribute period-wide subtotal/coverage to classic-1, got: ${reply.text}`
    )
  }

  // Order B (reverse): classic-1 absent in incomplete previous, present in current
  const missingInPrevious = await customWindow(partialRows, classicOnly)
  for (const [locale, question, allLabel, periodLabel] of [
    ["en-US", "How did classic-1 spend change?", "All models", "Previous"],
    ["zh-CN", "classic-1 费用变化了多少？", "全部模型", "上一时段"],
    ["ja-JP", "classic-1 の費用はどう変化しましたか？", "全モデル", "前期間"],
  ] as const) {
    const { ask } = await conversation(missingInPrevious, locale)
    const reply = ask(question)
    assert.equal(reply.supported, false, `${locale}: ${question}`)
    assert.match(reply.text, /classic-1/, `${locale}: names requested model`)
    assert.ok(
      reply.text.includes(`${periodLabel} · ${allLabel}`),
      `${locale}: labels period-wide coverage as ${periodLabel} · ${allLabel}, got: ${reply.text}`
    )
    assert.ok(
      !reply.text.includes(`${periodLabel} · classic-1`),
      `${locale}: must never attribute period-wide subtotal/coverage to classic-1, got: ${reply.text}`
    )
  }

  // Contrast: when classic-1 itself has complete pricing in both periods despite
  // another unpriced model in current, classic-1 still compares cleanly.
  const classicComplete = await customWindow(classicOnly, [
    { value: "classic-1", amount: "50", calls: 1 },
    { value: "private-2", amount: "0", calls: 1, unknown: 1 },
  ])
  const okReply = (await conversation(classicComplete, "en-US")).ask(
    "How did classic-1 spend change?"
  )
  assert.equal(okReply.supported, true)
  assert.match(okReply.text, /USD 100\.00.*USD 50\.00.*−USD 50\.00.*−50\.00%/)
})

test("Finding 2: unified usage-scenario parser keeps EN/ZH/JA phrasings aligned between asksCost routing and local Cost answers", async () => {
  const { costCoverage } = usage("1.25", 1)
  const trace = await analyzeCosts(
    { kind: "trace", evidence: { coverage: costCoverage, total: "1.25" } },
    new AbortController().signal,
    () => assert.fail("trace analysis must stay local")
  )
  const en = await conversation(trace, "en-US")
  const zh = await conversation(trace, "zh-CN")
  const ja = await conversation(trace, "ja-JP")

  for (const [conv, q, expectedAfter] of [
    [en, "If usage rises by 20%, how much will we pay?", 1.5],
    [en, "If usage goes up by 20%, how much will we pay?", 1.5],
    [en, "If usage goes down by 20%, how much will we pay?", 1.0],
    [en, "If usage goes down to 20%, how much will we pay?", 0.25],
    [zh, "把用量降到基线的 20%，费用是多少？", 0.25],
    [zh, "如果用量降到 20%，费用是多少？", 0.25],
    [zh, "如果把用量降到基线的 20% 呢？", 0.25],
    [zh, "把用量降到基线的 20% 呢？", 0.25],
    [zh, "如果将用量缩减至基线的 20% 呢？", 0.25],
    [zh, "如果用量涨 20%，费用是多少？", 1.5],
    [zh, "用量涨 20% 要花多少钱？", 1.5],
    [zh, "如果用量涨 20% 呢？", 1.5],
    [ja, "利用量をベースラインの 20% に削減したら？", 0.25],
    [ja, "利用量をベースラインの 20% まで下げたら？", 0.25],
    [ja, "利用量が 20% 増えたらいくらになりますか？", 1.5],
  ] as const) {
    assert.equal(asksCost(q), true, `asksCost must stay local: ${q}`)
    const reply = conv.ask(q)
    assert.equal(reply.supported, true, q)
    assert.equal(reply.topic, "savings", q)
    assert.deepEqual(
      reply.chart?.rows.map((r) => r.value),
      [1.25, expectedAfter],
      q
    )
  }

  // Model-ID-bearing scenario questions also stay local before resolveModel()
  assert.equal(asksCost("What if we increase gpt-4o usage by 20%?"), true)
  assert.equal(asksCost("如果把 o3 的用量降到基线的 20% 呢？"), true)

  // Non-cost questions remain outside Cost routing
  for (const q of [
    "If the tool fails, what happens?",
    "如果这个工具失败了会怎样？",
    "Which model had the highest usage?",
    "Please check if model-c usage increased by 20%.",
  ]) {
    assert.equal(asksCost(q), false, q)
  }
})

test("Finding 3: combined ranking + usage scenario resolves the requested ranking criterion before scaling, and clarifies ties or ambiguity", async () => {
  const result = await customWindow(
    [
      { value: "model-a", amount: "2", calls: 2 },
      { value: "model-b", amount: "80", calls: 8 },
      { value: "model-c", amount: "100", calls: 10 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "10", calls: 1 },
    ],
    [
      { value: "model-a", amount: "6", calls: 6 },
      { value: "model-b", amount: "100", calls: 10 },
      { value: "model-c", amount: "40", calls: 4 },
      { value: "model-d", amount: "50", calls: 5 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "10", calls: 1 },
    ]
  )
  const en = await conversation(result, "en-US")
  const zh = await conversation(result, "zh-CN")
  const ja = await conversation(result, "ja-JP")

  // One-turn highest growth percentage picks model-a (USD 6 -> USD 7.20), not model-b
  for (const q of [
    "What if we increase usage by 20% for the model with the highest spend growth percentage?",
    "What if we increase usage by 20% for the model with the highest spend growth rate?",
    "What if we increase usage of the model with the highest spend growth percentage by 20%?",
    "What if we increase usage by 20% for the fastest-growing model?",
    "What if we increase usage by 20% for the model whose spend grew fastest?",
  ]) {
    assert.equal(asksCost(q), true, q)
    const reply = en.ask(q)
    assert.equal(reply.supported, true, q)
    assert.equal(reply.topic, "savings", q)
    assert.equal(reply.model, "model-a", q)
    assert.deepEqual(
      reply.chart?.rows.map((r) => r.value),
      [6, 7.2],
      q
    )
  }

  // Two-turn flow matches one-turn flow
  const turn1 = en.ask("Which model had the highest spend growth percentage?")
  assert.equal(turn1.model, "model-a")
  const turn2 = en.ask("What if we increase its usage by 20%?", turn1)
  assert.equal(turn2.supported, true)
  assert.equal(turn2.model, "model-a")
  assert.deepEqual(
    turn2.chart?.rows.map((r) => r.value),
    [6, 7.2]
  )

  // Reduce usage on growth winner also works without conflicting with "growth"
  const cutGrowth = en.ask(
    "What if we reduce usage by 20% for the model with the highest spend growth percentage?"
  )
  assert.equal(cutGrowth.supported, true)
  assert.equal(cutGrowth.model, "model-a")
  assert.deepEqual(
    cutGrowth.chart?.rows.map((r) => r.value),
    [6, 4.8]
  )

  // Explicit highest current spend remains on model-b (USD 100 -> USD 120)
  for (const q of [
    "What if we increase usage by 20% for the most expensive model?",
    "What if we increase usage by 20% for the model with the highest spend?",
  ]) {
    const reply = en.ask(q)
    assert.equal(reply.supported, true, q)
    assert.equal(reply.model, "model-b", q)
    assert.deepEqual(
      reply.chart?.rows.map((r) => r.value),
      [100, 120],
      q
    )
  }

  // Other ranking criteria in one turn (including past-tense relative clauses)
  for (const q of [
    "What if we increase usage by 20% for the model with the largest cost increase?",
    "What if we increase usage by 20% for the model whose spend grew the most?",
  ]) {
    const onIncrease = en.ask(q)
    assert.equal(onIncrease.supported, true, q)
    assert.equal(onIncrease.model, "model-d", q)
    assert.deepEqual(
      onIncrease.chart?.rows.map((r) => r.value),
      [50, 60],
      q
    )
  }

  const cutMostIncreased = en.ask(
    "If we cut usage by 20% for the model whose spend increased the most, how much would we save?"
  )
  assert.equal(cutMostIncreased.supported, true)
  assert.equal(cutMostIncreased.model, "model-d")
  assert.deepEqual(
    cutMostIncreased.chart?.rows.map((r) => r.value),
    [50, 40]
  )

  const onMostDecreased = en.ask(
    "What if we increase usage by 20% for the model whose cost decreased the most?"
  )
  assert.equal(onMostDecreased.supported, true)
  assert.equal(onMostDecreased.model, "model-c")
  assert.deepEqual(
    onMostDecreased.chart?.rows.map((r) => r.value),
    [40, 48]
  )

  const onMovement = en.ask(
    "What if we increase usage by 20% for the model with the largest spending change?"
  )
  assert.equal(onMovement.model, "model-c")
  assert.deepEqual(
    onMovement.chart?.rows.map((r) => r.value),
    [40, 48]
  )

  const onPctDec = en.ask(
    "What if we cut usage by 20% for the model with the largest percentage decrease in cost?"
  )
  assert.equal(onPctDec.model, "model-c")
  assert.deepEqual(
    onPctDec.chart?.rows.map((r) => r.value),
    [40, 32]
  )

  // ZH and JA combined one-turn prompts
  const zhGrowth = zh.ask("如果费用增长率最高的模型用量增加 20%，费用是多少？")
  assert.equal(zhGrowth.supported, true)
  assert.equal(zhGrowth.model, "model-a")
  assert.deepEqual(
    zhGrowth.chart?.rows.map((r) => r.value),
    [6, 7.2]
  )
  const jaGrowth = ja.ask(
    "費用の増加率が最も高いモデルの利用量を 20% 増加すると？"
  )
  assert.equal(jaGrowth.supported, true)
  assert.equal(jaGrowth.model, "model-a")
  assert.deepEqual(
    jaGrowth.chart?.rows.map((r) => r.value),
    [6, 7.2]
  )
  const jaExpensive = ja.ask("費用が最も高いモデルの利用量を 20% 削減すると？")
  assert.equal(jaExpensive.supported, true)
  assert.equal(jaExpensive.model, "model-b")
  assert.deepEqual(
    jaExpensive.chart?.rows.map((r) => r.value),
    [100, 80]
  )

  // Ambiguous combined target fails closed
  for (const q of [
    "What if we increase usage by 20% for the most expensive and fastest-growing model?",
    "What if we increase usage by 20% for the top model?",
  ]) {
    const reply = en.ask(q)
    assert.equal(reply.supported, false, q)
    assert.equal(reply.chart, undefined, q)
  }

  // Exact primary-metric tie asks for clarification with selectable choices
  const tiedWindow = await customWindow(
    [
      { value: "model-a", amount: "2", calls: 2 },
      { value: "model-x", amount: "5", calls: 5 },
    ],
    [
      { value: "model-a", amount: "6", calls: 6 },
      { value: "model-x", amount: "15", calls: 15 },
    ]
  )
  const tiedConv = await conversation(tiedWindow, "en-US")
  const tiedReply = tiedConv.ask(
    "What if we increase usage by 20% for the model with the highest spend growth percentage?"
  )
  assert.equal(tiedReply.supported, false)
  assert.deepEqual(tiedReply.choices?.map((c) => c.label).sort(), [
    "model-a",
    "model-x",
  ])
  const chosenA = tiedReply.choices!.find((c) => c.label === "model-a")!
  const resolvedA = tiedConv.ask(chosenA.question)
  assert.equal(resolvedA.supported, true)
  assert.equal(resolvedA.model, "model-a")
  assert.deepEqual(
    resolvedA.chart?.rows.map((r) => r.value),
    [6, 7.2]
  )

  // All-zero-baseline window fails closed for growth-rate target
  const zeroBase = await customWindow(
    [],
    [{ value: "model-d", amount: "50", calls: 5 }]
  )
  const zeroReply = (await conversation(zeroBase, "en-US")).ask(
    "What if we increase usage by 20% for the model with the highest spend growth percentage?"
  )
  assert.equal(zeroReply.supported, false)
  assert.match(zeroReply.text, /zero previous baseline.*model-d/i)
})

test("Finding 4: historical usage premise checks report measured cost changes instead of projecting forecasts (EN/ZH/JA)", async () => {
  const result = await multiModelWindow()
  for (const [locale, question, unverifiedRe] of [
    [
      "en-US",
      "Please check if model-c usage is increased by 20%. What was the actual cost change?",
      /cannot be verified from cost totals alone/i,
    ],
    [
      "en-US",
      "If model-c usage increased by 20%, what was the actual cost change?",
      /cannot be verified from cost totals alone/i,
    ],
    [
      "en-US",
      "Verify whether model-c usage rose by 20%. How did its cost actually change?",
      /cannot be verified from cost totals alone/i,
    ],
    [
      "zh-CN",
      "请检查 model-c 的用量是否增加了 20%，实际费用变化是多少？",
      /无法核实所述的用量变化/,
    ],
    [
      "ja-JP",
      "model-c の利用量が 20% 増加したか確認してください。実際の費用変化は？",
      /利用量の変化を確認できません/,
    ],
  ] as const) {
    assert.equal(asksCost(question), true, question)
    const { ask } = await conversation(result, locale)
    const reply = ask(question)
    assert.equal(reply.supported, true, question)
    assert.equal(reply.topic, "change", question)
    assert.equal(reply.model, "model-c", question)
    assert.match(reply.text, /USD 100\.00.*USD 40\.00.*−USD 60\.00/, question)
    assert.match(reply.text, /−60\.00%/, question)
    assert.match(reply.text, unverifiedRe, question)
    assert.doesNotMatch(reply.text, /USD 48\.00/, question)
    assert.deepEqual(
      reply.chart?.rows.map((r) => r.value),
      [100, 40],
      question
    )
  }

  // Explicit hypothetical scenarios still produce the USD 48 projection
  const en = await conversation(result, "en-US")
  for (const q of [
    "What if we increase model-c usage by 20%?",
    "If model-c usage is increased by 20%, what would it cost?",
  ]) {
    const forecast = en.ask(q)
    assert.equal(forecast.supported, true, q)
    assert.equal(forecast.topic, "savings", q)
    assert.equal(forecast.model, "model-c", q)
    assert.deepEqual(
      forecast.chart?.rows.map((r) => r.value),
      [40, 48],
      q
    )
  }
})

test("Finding 5: undirected change rankings select absolute movement across EN/ZH/JA while explicit increase/decrease stay directional", async () => {
  const result = await multiModelWindow()
  const en = await conversation(result, "en-US")
  const zh = await conversation(result, "zh-CN")
  const ja = await conversation(result, "ja-JP")

  for (const [conv, q] of [
    [en, "Which model had the largest spending change?"],
    [en, "Which model had the largest cost change?"],
    [en, "Which model had the biggest change in spend?"],
    [en, "Which model had the largest spend difference?"],
    [zh, "哪个模型花费变化最大？"],
    [zh, "哪个模型支出变动最大？"],
    [zh, "哪个模型费用差额最大？"],
    [ja, "どのモデルの費用変化が最も大きい？"],
    [ja, "コストの変動が一番大きいモデルは？"],
    [ja, "費用の差額が最大のモデルは？"],
  ] as const) {
    const reply = conv.ask(q)
    assert.equal(reply.supported, true, q)
    assert.equal(reply.rankMode, "movement", q)
    assert.equal(reply.model, "model-c", q)
    assert.match(reply.text, /−USD 60\.00/, q)
    assert.deepEqual(
      reply.comparison?.rows.slice(0, 2).map((r) => r.label),
      ["model-c", "model-d"],
      q
    )
  }

  const inc = en.ask("Which model had the largest spending increase?")
  assert.equal(inc.rankMode, "increase")
  assert.equal(inc.model, "model-d")

  const dec = en.ask("Which model had the largest spending decrease?")
  assert.equal(dec.rankMode, "decrease")
  assert.equal(dec.model, "model-c")
})

test("Finding 6: directional growth rankings expose rankDirection and distinct titles even with >5 comparable models", async () => {
  const sixComparable = await customWindow(
    [
      { value: "model-g", amount: "1", calls: 1 },
      { value: "model-a", amount: "2", calls: 2 },
      { value: "model-e", amount: "10", calls: 1 },
      { value: "model-b", amount: "80", calls: 8 },
      { value: "model-f", amount: "50", calls: 5 },
      { value: "model-c", amount: "100", calls: 10 },
    ],
    [
      { value: "model-g", amount: "4", calls: 4 }, // +300%
      { value: "model-a", amount: "6", calls: 6 }, // +200%
      { value: "model-e", amount: "20", calls: 2 }, // +100%
      { value: "model-b", amount: "100", calls: 10 }, // +25%
      { value: "model-f", amount: "50", calls: 5 }, // 0%
      { value: "model-c", amount: "40", calls: 4 }, // -60% (6th in signed order!)
      { value: "model-d", amount: "50", calls: 5 }, // zero baseline
    ]
  )
  const en = await conversation(sixComparable, "en-US")

  const pctDec = en.ask(
    "Which model had the largest percentage decrease in cost?"
  )
  assert.equal(pctDec.supported, true)
  assert.equal(pctDec.rankMode, "growth")
  assert.equal(pctDec.rankDirection, "decrease")
  assert.equal(pctDec.model, "model-c")
  assert.equal(pctDec.comparison?.title, "Model spend · Percentage decrease")
  assert.deepEqual(
    pctDec.comparison?.rows.map((r) => r.label),
    ["model-c"]
  )

  const pctChange = en.ask(
    "Which model had the largest percentage change in spending?"
  )
  assert.equal(pctChange.supported, true)
  assert.equal(pctChange.rankMode, "growth")
  assert.equal(pctChange.rankDirection, "absolute")
  assert.equal(pctChange.model, "model-g")
  assert.equal(pctChange.comparison?.title, "Model spend · Percentage change")

  const pctInc = en.ask("Which model had the highest spend growth rate?")
  assert.equal(pctInc.rankMode, "growth")
  assert.equal(pctInc.rankDirection, "increase")
  assert.equal(pctInc.comparison?.title, "Model spend · Growth rate")

  const signedSwitch = en.ask("What about by growth rate?", pctDec)
  assert.equal(signedSwitch.rankMode, "growth")
  assert.equal(signedSwitch.rankDirection, "signed")
})

test("Finding 7: empty directional growth results report no matching comparable model and list zero-baseline exclusions separately", async () => {
  // 5 comparable models flat or up (model-c prev changed from 100 to 20) + 1 zero-baseline model-d
  const noDecreases = await customWindow(
    [
      { value: "model-a", amount: "2", calls: 2 },
      { value: "model-b", amount: "80", calls: 8 },
      { value: "model-c", amount: "20", calls: 2 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "10", calls: 1 },
    ],
    [
      { value: "model-a", amount: "6", calls: 6 },
      { value: "model-b", amount: "100", calls: 10 },
      { value: "model-c", amount: "40", calls: 4 },
      { value: "model-d", amount: "50", calls: 5 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "10", calls: 1 },
    ]
  )
  for (const [locale, question, matchRe, wrongAllZeroRe] of [
    [
      "en-US",
      "Which model had the largest percentage decrease in cost?",
      /No comparable model had a percentage spend decrease.*Excluded from growth rate.*model-d/i,
      /every model had a zero previous baseline/i,
    ],
    [
      "zh-CN",
      "哪个模型费用降幅最大？",
      /没有可比模型的费用较上期出现百分比下降.*未计入增长率排行.*model-d/,
      /基线费用均为零/,
    ],
    [
      "ja-JP",
      "費用の減少率が最も大きいモデルは？",
      /減少した比較可能なモデルはありません.*除外.*model-d/,
      /前期ベースラインがゼロのため増加率を計算できません/,
    ],
  ] as const) {
    const reply = (await conversation(noDecreases, locale)).ask(question)
    assert.equal(reply.supported, true, locale)
    assert.equal(reply.rankMode, "growth", locale)
    assert.equal(reply.rankDirection, "decrease", locale)
    assert.match(reply.text, matchRe, locale)
    assert.doesNotMatch(reply.text, wrongAllZeroRe, locale)
  }

  // Inverse: all 5 comparable models decreased + 1 zero-baseline model-d
  const noIncreases = await customWindow(
    [
      { value: "model-a", amount: "6", calls: 6 },
      { value: "model-b", amount: "100", calls: 10 },
      { value: "model-c", amount: "100", calls: 10 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "20", calls: 2 },
    ],
    [
      { value: "model-a", amount: "2", calls: 2 },
      { value: "model-b", amount: "80", calls: 8 },
      { value: "model-c", amount: "40", calls: 4 },
      { value: "model-d", amount: "50", calls: 5 },
      { value: "model-s", amount: "50", calls: 5 },
      { value: "model-e", amount: "10", calls: 1 },
    ]
  )
  const incReply = (await conversation(noIncreases, "en-US")).ask(
    "Which model had the highest percentage increase in cost?"
  )
  assert.equal(incReply.supported, true)
  assert.equal(incReply.rankMode, "growth")
  assert.equal(incReply.rankDirection, "increase")
  assert.match(
    incReply.text,
    /No comparable model had a percentage spend increase.*Excluded from growth rate.*model-d/i
  )
  assert.doesNotMatch(
    incReply.text,
    /every model had a zero previous baseline/i
  )

  // Genuinely all zero baselines still uses noGrowthBaseline
  const allZero = await customWindow(
    [],
    [{ value: "model-d", amount: "50", calls: 5 }]
  )
  const allZeroReply = (await conversation(allZero, "en-US")).ask(
    "Which model had the largest percentage decrease in cost?"
  )
  assert.equal(allZeroReply.supported, true)
  assert.equal(allZeroReply.rankMode, "growth")
  assert.equal(allZeroReply.rankDirection, "decrease")
  assert.match(
    allZeroReply.text,
    /every model had a zero previous baseline.*model-d/i
  )
})

test("audit regressions: change nouns, ambiguous rankings, billing pay routing, actual-wording forecasts, and EN/ZH/JA scenario forms", async () => {
  const result = await multiModelWindow()
  const en = await conversation(result, "en-US")
  const zh = await conversation(result, "zh-CN")
  const ja = await conversation(result, "ja-JP")

  // P1 #1: valid change nouns stay disjoint from currentSpendPattern
  for (const q of [
    "Which model had the largest cost decline?",
    "Which model had the largest cost reduction?",
  ]) {
    const reply = en.ask(q)
    assert.equal(reply.supported, true, q)
    assert.equal(reply.rankMode, "decrease", q)
    assert.equal(reply.model, "model-c", q)
  }
  const deltaRank = en.ask("Which model had the largest cost delta?")
  assert.equal(deltaRank.supported, true)
  assert.equal(deltaRank.rankMode, "movement")
  assert.equal(deltaRank.model, "model-c")

  const declineScenario = en.ask(
    "What if we increase usage by 20% for the model with the biggest cost decline?"
  )
  assert.equal(declineScenario.supported, true)
  assert.equal(declineScenario.model, "model-c")
  assert.deepEqual(
    declineScenario.chart?.rows.map((r) => r.value),
    [40, 48]
  )

  // P1 #1: genuinely ambiguous rankings ask for clarification instead of defaulting to increase
  for (const [conv, q] of [
    [en, "Which model had the largest cost increase or decrease?"],
    [zh, "哪个模型的费用增加还是减少最多？"],
    [ja, "費用の増加または減少が最も大きいモデルは？"],
    [en, "Which model is the most expensive and fastest-growing?"],
  ] as const) {
    const reply = conv.ask(q)
    assert.equal(reply.supported, false, q)
    assert.equal(reply.rankMode, undefined, q)
    assert.equal(reply.comparison, undefined, q)
    assert.ok((reply.choices?.length ?? 0) >= 2, `choices expected for: ${q}`)
    // Clicking a clarification choice resolves cleanly
    const resolved = conv.ask(reply.choices![0].question, undefined)
    assert.equal(resolved.supported, true, `choice failed for: ${q}`)
  }

  // P1 #2: English billing "pay" questions & non-% pay usage scenarios stay local
  assert.equal(asksCost("How much did we pay?"), true)
  const paid = en.ask("How much did we pay?")
  assert.equal(paid.supported, true)
  assert.equal(paid.topic, "total")
  assert.match(paid.text, /USD 256\.00/)

  for (const q of [
    "If we double usage, how much will we pay?",
    "How much would we pay if we cut usage in half?",
    "What will we pay if we double usage?",
  ]) {
    assert.equal(asksCost(q), true, `must stay local: ${q}`)
    const reply = en.ask(q)
    assert.equal(reply.supported, false, q)
    assert.equal(reply.chart, undefined, q)
  }
  // Non-cost pay/payment phrases remain outside Cost
  for (const q of [
    "Why did the payment API fail?",
    "Inspect the JSON payload",
    "Pay attention to the error span",
    "How much time did we spend?",
  ]) {
    assert.equal(asksCost(q), false, q)
  }

  // P1 #3: hypothetical forecasts mentioning "actual"/"observed"/"实际"/"実際" still forecast
  for (const [conv, q] of [
    [en, "If we reduce model-s usage by 20%, what would the actual cost be?"],
    [en, "What if we reduce usage by 20% from observed spend for model-s?"],
    [zh, "如果把 model-s 用量减少 20%，实际费用会是多少？"],
    [ja, "model-s の利用量を 20% 削減すると、実際の費用はいくらになりますか？"],
  ] as const) {
    assert.equal(asksCost(q), true, q)
    const reply = conv.ask(q)
    assert.equal(reply.supported, true, q)
    assert.equal(reply.topic, "savings", q)
    assert.equal(reply.model, "model-s", q)
    assert.deepEqual(
      reply.chart?.rows.map((r) => r.value),
      [60, 48],
      q
    )
  }

  // P2 #4: Chinese historical premise check using 降到 20% reports measured change
  const zhCheckDropTo = zh.ask(
    "请检查 model-c 用量是否降到 20%，实际费用变化是多少？"
  )
  assert.equal(zhCheckDropTo.supported, true)
  assert.equal(zhCheckDropTo.topic, "change")
  assert.equal(zhCheckDropTo.model, "model-c")
  assert.match(zhCheckDropTo.text, /−USD 60\.00.*−60\.00%/)
  assert.match(zhCheckDropTo.text, /无法核实所述的用量变化/)
  // Bare ungrounded 降到20%呢？ still fails closed
  assert.equal(zh.ask("降到20%呢？").supported, false)

  // P2 #5: "usage of <ranked model> by 20%" with target-clause increase/drop verbs
  const ofIncrease = en.ask(
    "What if we increase usage of the model with the largest cost increase by 20%?"
  )
  assert.equal(ofIncrease.supported, true)
  assert.equal(ofIncrease.model, "model-d")
  assert.deepEqual(
    ofIncrease.chart?.rows.map((r) => r.value),
    [50, 60]
  )
  const ofDrop = en.ask(
    "What if we reduce usage of the model with the largest cost drop by 20%?"
  )
  assert.equal(ofDrop.supported, true)
  assert.equal(ofDrop.model, "model-c")
  assert.deepEqual(
    ofDrop.chart?.rows.map((r) => r.value),
    [40, 32]
  )

  // P2 #6: Natural JA/ZH/EN scenario phrasings (including JA i18n wording)
  for (const [conv, q, expectedModel, expectedAfter] of [
    [ja, "利用量をベースラインの20%にすると費用はいくら？", undefined, 51.2],
    [
      ja,
      "利用量をベースラインの 20% にした場合の推定費用は？",
      undefined,
      51.2,
    ],
    [ja, "利用量を今の20%まで減らすとコストは？", undefined, 51.2],
    [zh, "如果把 model-s 用量降为 20%，费用是多少？", "model-s", 12],
    [en, "If we scale usage up by 150%, what will we pay?", undefined, 640],
    [en, "What if we scale usage down by 20%?", undefined, 204.8],
  ] as const) {
    assert.equal(asksCost(q), true, `asksCost: ${q}`)
    const reply = conv.ask(q)
    assert.equal(reply.supported, true, q)
    assert.equal(reply.topic, "savings", q)
    if (expectedModel) assert.equal(reply.model, expectedModel, q)
    assert.equal(reply.chart?.rows[1].value, expectedAfter, q)
  }
})

test("round-2 Finding 2 (table-driven): single authoritative billing route handles active/passive verbs locally with debit distinction and keeps non-billing controls out", async () => {
  const { costCoverage } = usage("1.25", 1)
  const trace = await analyzeCosts(
    { kind: "trace", evidence: { coverage: costCoverage, total: "1.25" } },
    new AbortController().signal,
    () => assert.fail("trace analysis must stay local")
  )
  const win = await multiModelWindow()
  const traceConvs = {
    "en-US": await conversation(trace, "en-US"),
    "zh-CN": await conversation(trace, "zh-CN"),
    "ja-JP": await conversation(trace, "ja-JP"),
  }
  const winEn = await conversation(win, "en-US")

  type BillingCase = {
    locale: "en-US" | "zh-CN" | "ja-JP"
    question: string
    expectedRoute: "cost" | "payment" | "measurement" | "unknown"
    expectedRoutesToCost: boolean
    expectedChargeNote: boolean
    expectedScope: CostScope
    expectedMeasure: CostMeasure
    expectedBasis: CostBasis
    expectedSupported: boolean
    expectAmount?: boolean
    expectDebitDistinction?: boolean
  }

  const billingTable: BillingCase[] = [
    // Paired active & passive charge/bill/pay wordings (EN/ZH/JA)
    {
      locale: "en-US",
      question: "How much did they charge us?",
      expectedRoute: "cost",
      expectedRoutesToCost: true,
      expectedChargeNote: true,
      expectedScope: "implicit",
      expectedMeasure: "total_spend",
      expectedBasis: "monetary",
      expectedSupported: true,
      expectAmount: true,
      expectDebitDistinction: true,
    },
    {
      locale: "en-US",
      question: "How much were we charged?",
      expectedRoute: "cost",
      expectedRoutesToCost: true,
      expectedChargeNote: true,
      expectedScope: "implicit",
      expectedMeasure: "total_spend",
      expectedBasis: "monetary",
      expectedSupported: true,
      expectAmount: true,
      expectDebitDistinction: true,
    },
    {
      locale: "en-US",
      question: "How much are we being charged?",
      expectedRoute: "cost",
      expectedRoutesToCost: true,
      expectedChargeNote: true,
      expectedScope: "implicit",
      expectedMeasure: "total_spend",
      expectedBasis: "monetary",
      expectedSupported: true,
      expectAmount: true,
      expectDebitDistinction: true,
    },
    {
      locale: "en-US",
      question: "How much have we been charged?",
      expectedRoute: "cost",
      expectedRoutesToCost: true,
      expectedChargeNote: true,
      expectedScope: "implicit",
      expectedMeasure: "total_spend",
      expectedBasis: "monetary",
      expectedSupported: true,
      expectAmount: true,
      expectDebitDistinction: true,
    },
    {
      locale: "en-US",
      question: "How much were we billed?",
      expectedRoute: "cost",
      expectedRoutesToCost: true,
      expectedChargeNote: true,
      expectedScope: "implicit",
      expectedMeasure: "total_spend",
      expectedBasis: "monetary",
      expectedSupported: true,
      expectAmount: true,
      expectDebitDistinction: true,
    },
    {
      locale: "en-US",
      question: "What was the total bill?",
      expectedRoute: "cost",
      expectedRoutesToCost: true,
      expectedChargeNote: true,
      expectedScope: "all_models",
      expectedMeasure: "total_spend",
      expectedBasis: "monetary",
      expectedSupported: true,
      expectAmount: true,
      expectDebitDistinction: true,
    },
    {
      locale: "en-US",
      question: "How much did we pay?",
      expectedRoute: "cost",
      expectedRoutesToCost: true,
      expectedChargeNote: true,
      expectedScope: "implicit",
      expectedMeasure: "total_spend",
      expectedBasis: "monetary",
      expectedSupported: true,
      expectAmount: true,
      expectDebitDistinction: true,
    },
    {
      locale: "en-US",
      question: "How much have we paid?",
      expectedRoute: "cost",
      expectedRoutesToCost: true,
      expectedChargeNote: true,
      expectedScope: "implicit",
      expectedMeasure: "total_spend",
      expectedBasis: "monetary",
      expectedSupported: true,
      expectAmount: true,
      expectDebitDistinction: true,
    },
    {
      locale: "zh-CN",
      question: "这条轨迹账单是多少？",
      expectedRoute: "cost",
      expectedRoutesToCost: true,
      expectedChargeNote: true,
      expectedScope: "implicit",
      expectedMeasure: "total_spend",
      expectedBasis: "monetary",
      expectedSupported: true,
      expectAmount: true,
      expectDebitDistinction: true,
    },
    {
      locale: "ja-JP",
      question: "いくら請求されましたか？",
      expectedRoute: "cost",
      expectedRoutesToCost: true,
      expectedChargeNote: true,
      expectedScope: "implicit",
      expectedMeasure: "total_spend",
      expectedBasis: "monetary",
      expectedSupported: true,
      expectAmount: true,
      expectDebitDistinction: true,
    },
    // Recorded trace spend without charge/bill wording
    {
      locale: "en-US",
      question: "How much did this trace cost?",
      expectedRoute: "cost",
      expectedRoutesToCost: true,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "total_spend",
      expectedBasis: "monetary",
      expectedSupported: true,
      expectAmount: true,
      expectDebitDistinction: false,
    },
    // Explicit account-debit verification still refuses without fabricating a payment
    {
      locale: "zh-CN",
      question: "实际付款是多少？",
      expectedRoute: "payment",
      expectedRoutesToCost: true,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "none",
      expectedBasis: "none",
      expectedSupported: false,
      expectAmount: false,
      expectDebitDistinction: true,
    },
    {
      locale: "zh-CN",
      question: "账户余额扣了 20 元吗？",
      expectedRoute: "payment",
      expectedRoutesToCost: true,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "none",
      expectedBasis: "none",
      expectedSupported: false,
      expectAmount: false,
      expectDebitDistinction: true,
    },
    // Non-billing controls must stay out of Cost in BOTH Q&A routing and answerCost
    {
      locale: "en-US",
      question: "Why did the payment API fail?",
      expectedRoute: "unknown",
      expectedRoutesToCost: false,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "none",
      expectedBasis: "none",
      expectedSupported: false,
    },
    {
      locale: "en-US",
      question: "Is the battery charged?",
      expectedRoute: "unknown",
      expectedRoutesToCost: false,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "none",
      expectedBasis: "none",
      expectedSupported: false,
    },
    {
      locale: "en-US",
      question: "Why is the battery charging slowly?",
      expectedRoute: "unknown",
      expectedRoutesToCost: false,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "none",
      expectedBasis: "none",
      expectedSupported: false,
    },
    {
      locale: "en-US",
      question: "Who is in charge of this service?",
      expectedRoute: "unknown",
      expectedRoutesToCost: false,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "none",
      expectedBasis: "none",
      expectedSupported: false,
    },
    {
      locale: "en-US",
      question: "Inspect the JSON payload",
      expectedRoute: "unknown",
      expectedRoutesToCost: false,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "none",
      expectedBasis: "none",
      expectedSupported: false,
    },
    {
      locale: "en-US",
      question: "What did we pay attention to?",
      expectedRoute: "unknown",
      expectedRoutesToCost: false,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "none",
      expectedBasis: "none",
      expectedSupported: false,
    },
    {
      locale: "en-US",
      question: "How much time did we spend?",
      expectedRoute: "measurement",
      expectedRoutesToCost: false,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "none",
      expectedBasis: "none",
      expectedSupported: false,
    },
    {
      locale: "en-US",
      question: "How many tokens were spent?",
      expectedRoute: "measurement",
      expectedRoutesToCost: false,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "none",
      expectedBasis: "none",
      expectedSupported: false,
    },
    {
      locale: "en-US",
      question: "Why did the billing API fail?",
      expectedRoute: "unknown",
      expectedRoutesToCost: false,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "none",
      expectedBasis: "none",
      expectedSupported: false,
    },
    {
      locale: "ja-JP",
      question: "支払いAPIがエラーになった",
      expectedRoute: "unknown",
      expectedRoutesToCost: false,
      expectedChargeNote: false,
      expectedScope: "implicit",
      expectedMeasure: "none",
      expectedBasis: "none",
      expectedSupported: false,
    },
  ]

  for (const row of billingTable) {
    const parsed = parseCostIntent(row.question, { allowModelTokens: true })
    assert.equal(parsed.billingRoute, row.expectedRoute, row.question)
    assert.equal(parsed.routesToCost, row.expectedRoutesToCost, row.question)
    assert.equal(parsed.asksBillingCharge, row.expectedChargeNote, row.question)
    assert.equal(parsed.scope, row.expectedScope, row.question)
    assert.equal(parsed.measure, row.expectedMeasure, row.question)
    assert.equal(parsed.direction, "none", row.question)
    assert.equal(parsed.basis, row.expectedBasis, row.question)
    assert.equal(parsed.usageMode, "none", row.question)
    assert.equal(parsed.ranking, null, row.question)

    assert.equal(costIntent(row.question), row.expectedRoute, row.question)
    assert.equal(asksCost(row.question), row.expectedRoutesToCost, row.question)

    const conv = traceConvs[row.locale]
    const reply = conv.ask(row.question)
    assert.equal(reply.supported, row.expectedSupported, row.question)
    if (row.expectAmount) {
      assert.equal(reply.topic, "total", row.question)
      assert.match(reply.text, /USD 1\.25/, row.question)
    } else if (row.expectAmount === false) {
      assert.doesNotMatch(reply.text, /1\.25/, row.question)
    }
    if (row.expectDebitDistinction) {
      assert.ok(
        reply.text.includes(conv.prompt.payment),
        `expected debit distinction in: ${reply.text}`
      )
    } else if (row.expectDebitDistinction === false) {
      assert.ok(
        !reply.text.includes(conv.prompt.payment),
        `unexpected debit distinction in: ${reply.text}`
      )
    }
    if (!row.expectedRoutesToCost) {
      assert.equal(
        winEn.ask(row.question).supported,
        false,
        `window Cost must also reject non-billing control: ${row.question}`
      )
    }
  }
})

test("round-2 Findings 3, 4, 5 (table-driven): orthogonal scope, measure, direction, basis, and usageMode across EN/ZH/JA", async () => {
  const sixModels = await customWindow(
    [
      { value: "model-a", amount: "2", calls: 2 },
      { value: "model-b", amount: "80", calls: 8 },
      { value: "model-c", amount: "100", calls: 10 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "10", calls: 1 },
    ],
    [
      { value: "model-a", amount: "6", calls: 6 },
      { value: "model-b", amount: "100", calls: 10 },
      { value: "model-c", amount: "40", calls: 4 },
      { value: "model-d", amount: "50", calls: 5 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "10", calls: 1 },
    ]
  )
  const convs = {
    "en-US": await conversation(sixModels, "en-US"),
    "zh-CN": await conversation(sixModels, "zh-CN"),
    "ja-JP": await conversation(sixModels, "ja-JP"),
  }

  type StructuredCase = {
    label: string
    locale: "en-US" | "zh-CN" | "ja-JP"
    question: string
    expected: {
      routesToCost: boolean
      scope: CostScope
      measure: CostMeasure
      direction: ChangeDirection
      basis: CostBasis
      usageMode: UsageMode
      ranking: RankRequest | null
      supported: boolean
      topic?: string
      model?: string
      rankMode?: string
      rankDirection?: string
      chartValues?: number[]
      textMatch?: RegExp
      textNotMatch?: RegExp
    }
  }

  const cases: StructuredCase[] = [
    // === Finding 3: "total" / "总" / "合計" as measure modifier vs all-models scope ===
    {
      label: "F3 EN ranked growth with 'total'",
      locale: "en-US",
      question:
        "What if we increase usage by 20% for the model with the highest total spend growth percentage?",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "usage_scenario",
        direction: "increase",
        basis: "percentage",
        usageMode: "hypothetical",
        ranking: { mode: "growth", growthDirection: "increase" },
        supported: true,
        topic: "savings",
        model: "model-a",
        chartValues: [6, 7.2],
        textMatch: /USD 7\.20/,
      },
    },
    {
      label: "F3 EN ranked growth without 'total'",
      locale: "en-US",
      question:
        "What if we increase usage by 20% for the model with the highest spend growth percentage?",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "usage_scenario",
        direction: "increase",
        basis: "percentage",
        usageMode: "hypothetical",
        ranking: { mode: "growth", growthDirection: "increase" },
        supported: true,
        topic: "savings",
        model: "model-a",
        chartValues: [6, 7.2],
        textMatch: /USD 7\.20/,
      },
    },
    {
      label: "F3 EN ranked current spend with 'total'",
      locale: "en-US",
      question:
        "What if we increase usage by 20% for the model with the highest total spend?",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "usage_scenario",
        direction: "none",
        basis: "monetary",
        usageMode: "hypothetical",
        ranking: { mode: "current" },
        supported: true,
        topic: "savings",
        model: "model-b",
        chartValues: [100, 120],
        textMatch: /USD 120\.00/,
      },
    },
    {
      label: "F3 ZH ranked growth with 总费用",
      locale: "zh-CN",
      question: "如果总费用增长率最高的模型用量增加 20%，费用是多少？",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "usage_scenario",
        direction: "increase",
        basis: "percentage",
        usageMode: "hypothetical",
        ranking: { mode: "growth", growthDirection: "increase" },
        supported: true,
        topic: "savings",
        model: "model-a",
        chartValues: [6, 7.2],
        textMatch: /USD 7\.20/,
      },
    },
    {
      label: "F3 JA ranked growth with 合計費用",
      locale: "ja-JP",
      question: "合計費用の増加率が最も高いモデルの利用量を 20% 増加すると？",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "usage_scenario",
        direction: "increase",
        basis: "percentage",
        usageMode: "hypothetical",
        ranking: { mode: "growth", growthDirection: "increase" },
        supported: true,
        topic: "savings",
        model: "model-a",
        chartValues: [6, 7.2],
        textMatch: /USD 7\.20/,
      },
    },
    {
      label: "F3 EN explicit overall usage -> all models",
      locale: "en-US",
      question: "What if we increase overall usage by 20%?",
      expected: {
        routesToCost: true,
        scope: "all_models",
        measure: "usage_scenario",
        direction: "none",
        basis: "monetary",
        usageMode: "hypothetical",
        ranking: null,
        supported: true,
        topic: "savings",
        model: undefined,
        chartValues: [266, 319.2],
        textMatch: /USD 319\.20/,
      },
    },
    {
      label: "F3 EN explicit total usage across all models -> all models",
      locale: "en-US",
      question: "What if we increase total usage across all models by 20%?",
      expected: {
        routesToCost: true,
        scope: "all_models",
        measure: "usage_scenario",
        direction: "none",
        basis: "monetary",
        usageMode: "hypothetical",
        ranking: null,
        supported: true,
        topic: "savings",
        model: undefined,
        chartValues: [266, 319.2],
        textMatch: /USD 319\.20/,
      },
    },
    {
      label: "F3 ZH explicit all models usage -> all models",
      locale: "zh-CN",
      question: "如果全部模型的总用量增加 20%，费用是多少？",
      expected: {
        routesToCost: true,
        scope: "all_models",
        measure: "usage_scenario",
        direction: "none",
        basis: "monetary",
        usageMode: "hypothetical",
        ranking: null,
        supported: true,
        topic: "savings",
        model: undefined,
        chartValues: [266, 319.2],
        textMatch: /USD 319\.20/,
      },
    },
    {
      label: "F3 JA explicit all models usage -> all models",
      locale: "ja-JP",
      question: "全モデルの利用量を 20% 増加すると？",
      expected: {
        routesToCost: true,
        scope: "all_models",
        measure: "usage_scenario",
        direction: "none",
        basis: "monetary",
        usageMode: "hypothetical",
        ranking: null,
        supported: true,
        topic: "savings",
        model: undefined,
        chartValues: [266, 319.2],
        textMatch: /USD 319\.20/,
      },
    },
    {
      label: "F3 contradictory overall + named model asks clarification",
      locale: "en-US",
      question: "What if we increase overall usage by 20% for model-a?",
      expected: {
        routesToCost: true,
        scope: "ambiguous",
        measure: "usage_scenario",
        direction: "none",
        basis: "monetary",
        usageMode: "hypothetical",
        ranking: null,
        supported: false,
      },
    },
    {
      label:
        "F3 contradictory across all models + named model asks clarification",
      locale: "en-US",
      question:
        "What if we increase usage across all models by 20% for model-a?",
      expected: {
        routesToCost: true,
        scope: "ambiguous",
        measure: "usage_scenario",
        direction: "none",
        basis: "monetary",
        usageMode: "hypothetical",
        ranking: null,
        supported: false,
      },
    },

    // === Finding 4: Observed change with 'total' / 总 / 合計 vs future forecast ===
    {
      label: "F4 EN observed premise without 'total'",
      locale: "en-US",
      question:
        "We saw model-c usage rise by 20%. What is the actual cost change?",
      expected: {
        routesToCost: true,
        scope: "named_model",
        measure: "spend_change",
        direction: "undirected",
        basis: "monetary",
        usageMode: "observed_premise",
        ranking: null,
        supported: true,
        topic: "change",
        model: "model-c",
        chartValues: [100, 40],
        textMatch:
          /USD 100\.00.*USD 40\.00.*−USD 60\.00.*−60\.00%.*cannot be verified from cost totals alone/i,
        textNotMatch: /USD 48\.00/,
      },
    },
    {
      label: "F4 EN observed premise with 'total'",
      locale: "en-US",
      question:
        "We saw model-c usage rise by 20%. What is the actual total cost change?",
      expected: {
        routesToCost: true,
        scope: "named_model",
        measure: "spend_change",
        direction: "undirected",
        basis: "monetary",
        usageMode: "observed_premise",
        ranking: null,
        supported: true,
        topic: "change",
        model: "model-c",
        chartValues: [100, 40],
        textMatch:
          /USD 100\.00.*USD 40\.00.*−USD 60\.00.*−60\.00%.*cannot be verified from cost totals alone/i,
        textNotMatch: /USD 48\.00/,
      },
    },
    {
      label: "F4 EN Observed 20% usage growth + total spend change",
      locale: "en-US",
      question:
        "Observed 20% usage growth on model-c; what was total spend change?",
      expected: {
        routesToCost: true,
        scope: "named_model",
        measure: "spend_change",
        direction: "undirected",
        basis: "monetary",
        usageMode: "observed_premise",
        ranking: null,
        supported: true,
        topic: "change",
        model: "model-c",
        chartValues: [100, 40],
        textMatch:
          /USD 100\.00.*USD 40\.00.*−USD 60\.00.*−60\.00%.*cannot be verified from cost totals alone/i,
        textNotMatch: /USD 48\.00/,
      },
    },
    {
      label: "F4 ZH observed premise with 实际总费用变化",
      locale: "zh-CN",
      question: "我们看到 model-c 用量上涨了 20%，实际总费用变化是多少？",
      expected: {
        routesToCost: true,
        scope: "named_model",
        measure: "spend_change",
        direction: "undirected",
        basis: "monetary",
        usageMode: "observed_premise",
        ranking: null,
        supported: true,
        topic: "change",
        model: "model-c",
        chartValues: [100, 40],
        textMatch:
          /USD 100\.00.*USD 40\.00.*−USD 60\.00.*−60\.00%.*无法核实所述的用量变化/,
        textNotMatch: /USD 48\.00/,
      },
    },
    {
      label: "F4 JA observed premise with 実際の合計費用の変化",
      locale: "ja-JP",
      question:
        "model-c の利用量が 20% 増えたのを見ました。実際の合計費用の変化は？",
      expected: {
        routesToCost: true,
        scope: "named_model",
        measure: "spend_change",
        direction: "undirected",
        basis: "monetary",
        usageMode: "observed_premise",
        ranking: null,
        supported: true,
        topic: "change",
        model: "model-c",
        chartValues: [100, 40],
        textMatch:
          /USD 100\.00.*USD 40\.00.*−USD 60\.00.*−60\.00%.*利用量の変化を確認できません/,
        textNotMatch: /USD 48\.00/,
      },
    },
    {
      label: "F4 EN future hypothetical increase still forecasts USD 48",
      locale: "en-US",
      question: "What if model-c usage increases by 20%?",
      expected: {
        routesToCost: true,
        scope: "named_model",
        measure: "usage_scenario",
        direction: "none",
        basis: "monetary",
        usageMode: "hypothetical",
        ranking: null,
        supported: true,
        topic: "savings",
        model: "model-c",
        chartValues: [40, 48],
        textMatch: /USD 48\.00/,
      },
    },
    {
      label:
        "F4 EN future conditional with 'actual total cost' still forecasts",
      locale: "en-US",
      question:
        "If we reduce model-s usage by 20%, what would the actual total cost be?",
      expected: {
        routesToCost: true,
        scope: "named_model",
        measure: "usage_scenario",
        direction: "none",
        basis: "monetary",
        usageMode: "hypothetical",
        ranking: null,
        supported: true,
        topic: "savings",
        model: "model-s",
        chartValues: [60, 48],
        textMatch: /USD 48\.00/,
      },
    },

    // === Finding 5: Orthogonal direction × basis ('absolute' & 'negative percentage change') ===
    {
      label: "F5 EN largest cost increase",
      locale: "en-US",
      question: "Which model had the largest cost increase?",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "spend_change",
        direction: "increase",
        basis: "monetary",
        usageMode: "none",
        ranking: { mode: "increase" },
        supported: true,
        topic: "drivers",
        model: "model-d",
        rankMode: "increase",
        textMatch: /model-d.*USD 50\.00/,
      },
    },
    {
      label: "F5 EN largest absolute cost increase",
      locale: "en-US",
      question: "Which model had the largest absolute cost increase?",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "spend_change",
        direction: "increase",
        basis: "monetary",
        usageMode: "none",
        ranking: { mode: "increase" },
        supported: true,
        topic: "drivers",
        model: "model-d",
        rankMode: "increase",
        textMatch: /model-d.*USD 50\.00/,
      },
    },
    {
      label: "F5 EN +20% on largest absolute cost increase -> model-d USD 60",
      locale: "en-US",
      question:
        "What if we increase usage by 20% for the model with the largest absolute cost increase?",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "usage_scenario",
        direction: "increase",
        basis: "monetary",
        usageMode: "hypothetical",
        ranking: { mode: "increase" },
        supported: true,
        topic: "savings",
        model: "model-d",
        chartValues: [50, 60],
        textMatch: /model-d.*USD 60\.00/,
      },
    },
    {
      label: "F5 EN largest absolute cost decrease -> model-c",
      locale: "en-US",
      question: "Which model had the largest absolute cost decrease?",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "spend_change",
        direction: "decrease",
        basis: "monetary",
        usageMode: "none",
        ranking: { mode: "decrease" },
        supported: true,
        topic: "drivers",
        model: "model-c",
        rankMode: "decrease",
        textMatch: /model-c.*USD 60\.00/,
      },
    },
    {
      label: "F5 EN largest absolute cost change -> movement model-c",
      locale: "en-US",
      question: "Which model had the largest absolute cost change?",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "spend_change",
        direction: "undirected",
        basis: "monetary",
        usageMode: "none",
        ranking: { mode: "movement" },
        supported: true,
        topic: "drivers",
        model: "model-c",
        rankMode: "movement",
        textMatch: /model-c.*−USD 60\.00/,
      },
    },
    {
      label: "F5 EN largest negative percentage change in spending -> model-c",
      locale: "en-US",
      question:
        "Which model had the largest negative percentage change in spending?",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "spend_change",
        direction: "decrease",
        basis: "percentage",
        usageMode: "none",
        ranking: { mode: "growth", growthDirection: "decrease" },
        supported: true,
        topic: "drivers",
        model: "model-c",
        rankMode: "growth",
        rankDirection: "decrease",
        textMatch: /model-c.*−60\.00%/,
      },
    },
    {
      label: "F5 EN largest positive percentage change in spending -> model-a",
      locale: "en-US",
      question:
        "Which model had the largest positive percentage change in spending?",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "spend_change",
        direction: "increase",
        basis: "percentage",
        usageMode: "none",
        ranking: { mode: "growth", growthDirection: "increase" },
        supported: true,
        topic: "drivers",
        model: "model-a",
        rankMode: "growth",
        rankDirection: "increase",
        textMatch: /model-a.*\+200\.00%/,
      },
    },
    {
      label:
        "F5 EN +20% on largest negative percentage change -> model-c USD 48",
      locale: "en-US",
      question:
        "What if we increase usage by 20% for the model with the largest negative percentage change in spending?",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "usage_scenario",
        direction: "decrease",
        basis: "percentage",
        usageMode: "hypothetical",
        ranking: { mode: "growth", growthDirection: "decrease" },
        supported: true,
        topic: "savings",
        model: "model-c",
        chartValues: [40, 48],
        textMatch: /model-c.*USD 48\.00/,
      },
    },
    {
      label: "F5 ZH 绝对费用增量最大 -> model-d",
      locale: "zh-CN",
      question: "哪个模型绝对费用增量最大？",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "spend_change",
        direction: "increase",
        basis: "monetary",
        usageMode: "none",
        ranking: { mode: "increase" },
        supported: true,
        topic: "drivers",
        model: "model-d",
        rankMode: "increase",
        textMatch: /model-d.*USD 50\.00/,
      },
    },
    {
      label: "F5 ZH 费用绝对增长最多 -> model-d",
      locale: "zh-CN",
      question: "哪个模型费用绝对增长最多？",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "spend_change",
        direction: "increase",
        basis: "monetary",
        usageMode: "none",
        ranking: { mode: "increase" },
        supported: true,
        topic: "drivers",
        model: "model-d",
        rankMode: "increase",
        textMatch: /model-d.*USD 50\.00/,
      },
    },
    {
      label: "F5 ZH 费用负变化率最大 -> model-c",
      locale: "zh-CN",
      question: "哪个模型费用负变化率最大？",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "spend_change",
        direction: "decrease",
        basis: "percentage",
        usageMode: "none",
        ranking: { mode: "growth", growthDirection: "decrease" },
        supported: true,
        topic: "drivers",
        model: "model-c",
        rankMode: "growth",
        rankDirection: "decrease",
        textMatch: /model-c.*−60\.00%/,
      },
    },
    {
      label: "F5 ZH 费用负增长率最大 -> model-c",
      locale: "zh-CN",
      question: "哪个模型费用负增长率最大？",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "spend_change",
        direction: "decrease",
        basis: "percentage",
        usageMode: "none",
        ranking: { mode: "growth", growthDirection: "decrease" },
        supported: true,
        topic: "drivers",
        model: "model-c",
        rankMode: "growth",
        rankDirection: "decrease",
        textMatch: /model-c.*−60\.00%/,
      },
    },
    {
      label: "F5 JA 絶対増加額が最大のモデル -> model-d",
      locale: "ja-JP",
      question: "絶対増加額が最大のモデルは？",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "spend_change",
        direction: "increase",
        basis: "monetary",
        usageMode: "none",
        ranking: { mode: "increase" },
        supported: true,
        topic: "drivers",
        model: "model-d",
        rankMode: "increase",
        textMatch: /model-d.*USD 50\.00/,
      },
    },
    {
      label: "F5 JA 費用のマイナスの変化率が最も大きいモデル -> model-c",
      locale: "ja-JP",
      question: "費用のマイナスの変化率が最も大きいモデルは？",
      expected: {
        routesToCost: true,
        scope: "ranked_model",
        measure: "spend_change",
        direction: "decrease",
        basis: "percentage",
        usageMode: "none",
        ranking: { mode: "growth", growthDirection: "decrease" },
        supported: true,
        topic: "drivers",
        model: "model-c",
        rankMode: "growth",
        rankDirection: "decrease",
        textMatch: /model-c.*−60\.00%/,
      },
    },
  ]

  for (const { label, locale, question, expected } of cases) {
    const parsed = parseCostIntent(question, { allowModelTokens: true })
    assert.equal(parsed.routesToCost, expected.routesToCost, label)
    assert.equal(parsed.scope, expected.scope, label)
    assert.equal(parsed.measure, expected.measure, label)
    assert.equal(parsed.direction, expected.direction, label)
    assert.equal(parsed.basis, expected.basis, label)
    assert.equal(parsed.usageMode, expected.usageMode, label)
    assert.deepEqual(parsed.ranking, expected.ranking, label)
    assert.equal(asksCost(question), expected.routesToCost, label)

    const reply = convs[locale].ask(question)
    assert.equal(reply.supported, expected.supported, label)
    if (expected.topic !== undefined)
      assert.equal(reply.topic, expected.topic, label)
    if ("model" in expected) assert.equal(reply.model, expected.model, label)
    if (expected.rankMode !== undefined)
      assert.equal(reply.rankMode, expected.rankMode, label)
    if (expected.rankDirection !== undefined)
      assert.equal(reply.rankDirection, expected.rankDirection, label)
    if (expected.chartValues !== undefined) {
      assert.deepEqual(
        reply.chart?.rows.map((r) => r.value),
        expected.chartValues,
        label
      )
    }
    if (expected.textMatch) assert.match(reply.text, expected.textMatch, label)
    if (expected.textNotMatch)
      assert.doesNotMatch(reply.text, expected.textNotMatch, label)
  }

  // Two-turn Finding 3 parity & explicit all-models override after a single-model turn
  const en = convs["en-US"]
  const growthTurn = en.ask(
    "Which model had the highest total spend growth percentage?"
  )
  assert.equal(growthTurn.supported, true)
  assert.equal(growthTurn.model, "model-a")
  assert.equal(growthTurn.rankMode, "growth")
  assert.equal(growthTurn.rankDirection, "increase")

  const followSingle = en.ask(
    "What if we increase its usage by 20%?",
    growthTurn
  )
  assert.equal(followSingle.supported, true)
  assert.equal(followSingle.model, "model-a")
  assert.deepEqual(
    followSingle.chart?.rows.map((r) => r.value),
    [6, 7.2]
  )

  const overrideOverall = en.ask(
    "What if we increase overall usage by 20%?",
    growthTurn
  )
  assert.equal(overrideOverall.supported, true)
  assert.equal(overrideOverall.model, undefined)
  assert.deepEqual(
    overrideOverall.chart?.rows.map((r) => r.value),
    [266, 319.2]
  )

  const overrideAll = en.ask(
    "What if we increase total usage across all models by 20%?",
    growthTurn
  )
  assert.equal(overrideAll.supported, true)
  assert.equal(overrideAll.model, undefined)
  assert.deepEqual(
    overrideAll.chart?.rows.map((r) => r.value),
    [266, 319.2]
  )

  const allSpendAfterSingle = en.ask(
    "How much did we spend on all models?",
    growthTurn
  )
  assert.equal(allSpendAfterSingle.supported, true)
  assert.equal(allSpendAfterSingle.model, undefined)
  assert.match(allSpendAfterSingle.text, /USD 266\.00/)
})

test("round-2 audit regressions (table-driven): hypotheticals with 'change', ZH/JA total usage scope, non-cost controls/pronouns, CJK billing, model-ID masking, and ZH neg/pos %", async () => {
  const { costCoverage } = usage("1.25", 1)
  const trace = await analyzeCosts(
    { kind: "trace", evidence: { coverage: costCoverage, total: "1.25" } },
    new AbortController().signal,
    () => assert.fail("trace analysis must stay local")
  )
  const sixModels = await customWindow(
    [
      { value: "model-a", amount: "2", calls: 2 },
      { value: "model-b", amount: "80", calls: 8 },
      { value: "model-c", amount: "100", calls: 10 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "10", calls: 1 },
    ],
    [
      { value: "model-a", amount: "6", calls: 6 },
      { value: "model-b", amount: "100", calls: 10 },
      { value: "model-c", amount: "40", calls: 4 },
      { value: "model-d", amount: "50", calls: 5 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "10", calls: 1 },
    ]
  )
  const specialModels = await customWindow(
    [
      { value: "qwen-max", amount: "5", calls: 1 },
      { value: "qwen2.5-max", amount: "10", calls: 2 },
      { value: "3.5-turbo", amount: "15", calls: 3 },
      { value: "model-growth", amount: "20", calls: 2 },
      { value: "model-missing", amount: "25", calls: 2 },
      { value: "model-previous", amount: "10", calls: 1 },
    ],
    [
      { value: "qwen-max", amount: "10", calls: 1 },
      { value: "qwen2.5-max", amount: "20", calls: 2 },
      { value: "3.5-turbo", amount: "30", calls: 3 },
      { value: "model-growth", amount: "40", calls: 4 },
      { value: "model-missing", amount: "50", calls: 5 },
      { value: "model-previous", amount: "60", calls: 6 },
    ]
  )
  const traceConvs = {
    "en-US": await conversation(trace, "en-US"),
    "zh-CN": await conversation(trace, "zh-CN"),
    "ja-JP": await conversation(trace, "ja-JP"),
  }
  const winConvs = {
    "en-US": await conversation(sixModels, "en-US"),
    "zh-CN": await conversation(sixModels, "zh-CN"),
    "ja-JP": await conversation(sixModels, "ja-JP"),
  }
  const specEn = await conversation(specialModels, "en-US")

  // 1. Explicit hypotheticals asking about "cost change" / "actual cost change" still forecast
  for (const [locale, question, expectedModel, expectedAfter] of [
    [
      "en-US",
      "What if model-c usage increases by 20%? What is the total cost change?",
      "model-c",
      48,
    ],
    [
      "en-US",
      "If we increase model-c usage by 20%, what is the cost change?",
      "model-c",
      48,
    ],
    [
      "en-US",
      "If we increase model-c usage by 20%, what is the cost increase?",
      "model-c",
      48,
    ],
    [
      "en-US",
      "Suppose model-c usage rises by 20%. What is the total cost difference?",
      "model-c",
      48,
    ],
    [
      "en-US",
      "What if we increase usage by 20% for the model with the largest actual cost change?",
      "model-c",
      48,
    ],
    [
      "en-US",
      "What if we increase usage by 20% for the model with the largest observed cost increase?",
      "model-d",
      60,
    ],
    [
      "zh-CN",
      "如果把 model-c 用量提高 20%，实际总费用变化是多少？",
      "model-c",
      48,
    ],
    [
      "ja-JP",
      "もし model-c の利用量を 20% 増やす場合、実際の合計費用の変化は？",
      "model-c",
      48,
    ],
  ] as const) {
    const parsed = parseCostIntent(question, { allowModelTokens: true })
    assert.equal(parsed.usageMode, "hypothetical", question)
    assert.equal(parsed.measure, "usage_scenario", question)
    assert.equal(asksCost(question), true, question)
    const reply = winConvs[locale].ask(question)
    assert.equal(reply.supported, true, question)
    assert.equal(reply.topic, "savings", question)
    assert.equal(reply.model, expectedModel, question)
    assert.equal(reply.chart?.rows[1].value, expectedAfter, question)
  }

  // Inverse observed premises (ZH post-percent 了 and JA polite past しました)
  for (const [locale, question] of [
    ["zh-CN", "model-c 用量上涨 20% 了，总费用变化是多少？"],
    [
      "ja-JP",
      "model-c の利用量が 20% 増加しました。合計費用はどう変わりましたか？",
    ],
  ] as const) {
    const parsed = parseCostIntent(question, { allowModelTokens: true })
    assert.equal(parsed.usageMode, "observed_premise", question)
    assert.equal(parsed.measure, "spend_change", question)
    assert.equal(parsed.scope, "named_model", question)
    const reply = winConvs[locale].ask(question)
    assert.equal(reply.supported, true, question)
    assert.equal(reply.topic, "change", question)
    assert.equal(reply.model, "model-c", question)
    assert.deepEqual(
      reply.chart?.rows.map((r) => r.value),
      [100, 40],
      question
    )
    assert.doesNotMatch(reply.text, /USD 48\.00/, question)
  }

  // 2. ZH/JA 总用量 / 総利用量 preserve all_models scope (no previous-model inheritance)
  //    and 整体用量 / 全体の利用量 + named model fail closed as ambiguous
  const prevModelA = winConvs["en-US"].ask("How much did model-a cost?")
  for (const [locale, question] of [
    ["zh-CN", "把总用量提高 20% 会花多少钱？"],
    ["zh-CN", "如果把总用量提高 20%，费用是多少？"],
    ["ja-JP", "総利用量を 20% 増やすと費用はいくら？"],
  ] as const) {
    const parsed = parseCostIntent(question, { allowModelTokens: true })
    assert.equal(parsed.scope, "all_models", question)
    assert.equal(parsed.overallScope, true, question)
    const reply = winConvs[locale].ask(question, prevModelA)
    assert.equal(reply.supported, true, question)
    assert.equal(reply.model, undefined, question)
    assert.deepEqual(
      reply.chart?.rows.map((r) => r.value),
      [266, 319.2],
      question
    )
  }
  for (const [locale, question] of [
    ["zh-CN", "把整体用量提高 20%，针对 model-a"],
    ["ja-JP", "全体の利用量を 20% 増やすと model-a の費用はいくら？"],
  ] as const) {
    const parsed = parseCostIntent(question, { allowModelTokens: true })
    assert.equal(parsed.scope, "ambiguous", question)
    const reply = winConvs[locale].ask(question)
    assert.equal(reply.supported, false, question)
  }

  // 3a. Non-cost pronoun/operational/idiom controls stay out in BOTH Q&A and Cost
  for (const question of [
    "What did it return?",
    "Did it succeed?",
    "How much memory did it use?",
    "How much was it?",
    "Why did the billing error happen?",
    "Why did the charge fail?",
    "Did the charge succeed?",
    "Is the phone charged?",
    "What is the bill of materials?",
    "課金APIが失敗した",
  ]) {
    assert.equal(asksCost(question), false, `asksCost false: ${question}`)
    assert.equal(
      traceConvs["en-US"].ask(question).supported,
      false,
      `trace unsupported: ${question}`
    )
    assert.equal(
      winConvs["en-US"].ask(question).supported,
      false,
      `window unsupported: ${question}`
    )
    assert.equal(
      winConvs["en-US"].ask(question, prevModelA).supported,
      false,
      `window with previous unsupported: ${question}`
    )
  }

  // 3b. Active & passive CJK billing asks route locally with debit distinction
  for (const [locale, question] of [
    ["zh-CN", "一共被收了多少？"],
    ["zh-CN", "被收了多少？"],
    ["zh-CN", "他们收了我们多少钱？"],
    ["ja-JP", "請求はいくらですか？"],
    ["ja-JP", "いくら課金されましたか？"],
    ["ja-JP", "どのくらい支払いましたか？"],
  ] as const) {
    const parsed = parseCostIntent(question, { allowModelTokens: true })
    assert.equal(parsed.routesToCost, true, question)
    assert.equal(parsed.asksBillingCharge, true, question)
    assert.equal(asksCost(question), true, question)
    const conv = traceConvs[locale]
    const reply = conv.ask(question)
    assert.equal(reply.supported, true, question)
    assert.equal(reply.topic, "total", question)
    assert.match(reply.text, /USD 1\.25/, question)
    assert.ok(
      reply.text.includes(conv.prompt.payment),
      `debit note missing for ${question}: ${reply.text}`
    )
  }

  // 4. Uppercase, digit-leading, and keyword-bearing model IDs resolve cleanly
  for (const [question, expectedModel, expectedAfter] of [
    ["What if we increase QWEN-MAX usage by 20%?", "qwen-max", 12],
    ["What if we increase QWEN2.5-MAX usage by 20%?", "qwen2.5-max", 24],
    ["What if we increase 3.5-turbo usage by 20%?", "3.5-turbo", 36],
  ] as const) {
    assert.equal(asksCost(question), true, question)
    const reply = specEn.ask(question)
    assert.equal(reply.supported, true, question)
    assert.equal(reply.topic, "savings", question)
    assert.equal(reply.model, expectedModel, question)
    assert.equal(reply.chart?.rows[1].value, expectedAfter, question)
  }
  for (const [question, expectedModel, expectedAmount] of [
    ["How much did model-growth cost?", "model-growth", /USD 40\.00/],
    ["How much did model-missing cost?", "model-missing", /USD 50\.00/],
    ["How much did model-previous cost?", "model-previous", /USD 60\.00/],
  ] as const) {
    const reply = specEn.ask(question)
    assert.equal(reply.supported, true, question)
    assert.equal(reply.topic, "total", question)
    assert.equal(reply.model, expectedModel, question)
    assert.equal(reply.period, "current", question)
    assert.match(reply.text, expectedAmount, question)
  }

  // 5. ZH 负百分比变化 / 正百分比变化 keep direction orthogonal from percentage basis
  for (const [question, expectedDir, expectedGrowthDir, expectedModel] of [
    ["哪个模型花费的负百分比变化最大？", "decrease", "decrease", "model-c"],
    ["哪个模型花费的正百分比变化最大？", "increase", "increase", "model-a"],
  ] as const) {
    const parsed = parseCostIntent(question, { allowModelTokens: true })
    assert.equal(parsed.routesToCost, true, question)
    assert.equal(parsed.direction, expectedDir, question)
    assert.equal(parsed.basis, "percentage", question)
    assert.deepEqual(
      parsed.ranking,
      { mode: "growth", growthDirection: expectedGrowthDir },
      question
    )
    const reply = winConvs["zh-CN"].ask(question)
    assert.equal(reply.supported, true, question)
    assert.equal(reply.model, expectedModel, question)
    assert.equal(reply.rankMode, "growth", question)
    assert.equal(reply.rankDirection, expectedGrowthDir, question)
  }
})

test("round-3 polish (table-driven): costing/unpriced parity, second-conditional scenarios, dollar direction, billing guards, ZH debit parity, and percentage clarification choices", async () => {
  const { costCoverage } = usage("1.25", 1)
  const trace = await analyzeCosts(
    { kind: "trace", evidence: { coverage: costCoverage, total: "1.25" } },
    new AbortController().signal,
    () => assert.fail("trace analysis must stay local")
  )
  const { costCoverage: partialTraceCoverage } = usage("0", 1, 1)
  const partialTrace = await analyzeCosts(
    {
      kind: "trace",
      evidence: { coverage: partialTraceCoverage, total: null },
    },
    new AbortController().signal,
    () => assert.fail("trace analysis must stay local")
  )
  const sixModels = await customWindow(
    [
      { value: "model-a", amount: "2", calls: 2 },
      { value: "model-b", amount: "80", calls: 8 },
      { value: "model-c", amount: "100", calls: 10 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "10", calls: 1 },
    ],
    [
      { value: "model-a", amount: "6", calls: 6 },
      { value: "model-b", amount: "100", calls: 10 },
      { value: "model-c", amount: "40", calls: 4 },
      { value: "model-d", amount: "50", calls: 5 },
      { value: "model-s", amount: "60", calls: 6 },
      { value: "model-e", amount: "10", calls: 1 },
    ]
  )
  const partialWindow = await customWindow(
    [{ value: "model-a", amount: "10", calls: 1 }],
    [
      { value: "model-a", amount: "10", calls: 1 },
      { value: "private-gap", amount: "0", calls: 2, unknown: 2 },
    ]
  )
  // Asymmetric window where model-d (+80) has larger magnitude than model-c (-60)
  const asymmetricWindow = await customWindow(
    [
      { value: "model-a", amount: "10", calls: 1 },
      { value: "model-c", amount: "100", calls: 10 },
    ],
    [
      { value: "model-a", amount: "20", calls: 2 },
      { value: "model-c", amount: "40", calls: 4 },
      { value: "model-d", amount: "80", calls: 8 },
    ]
  )

  const traceConvs = {
    "en-US": await conversation(trace, "en-US"),
    "zh-CN": await conversation(trace, "zh-CN"),
    "ja-JP": await conversation(trace, "ja-JP"),
  }
  const partialTraceEn = await conversation(partialTrace, "en-US")
  const winConvs = {
    "en-US": await conversation(sixModels, "en-US"),
    "zh-CN": await conversation(sixModels, "zh-CN"),
    "ja-JP": await conversation(sixModels, "ja-JP"),
  }
  const partialWinConvs = {
    "en-US": await conversation(partialWindow, "en-US"),
    "zh-CN": await conversation(partialWindow, "zh-CN"),
    "ja-JP": await conversation(partialWindow, "ja-JP"),
  }
  const asymConvs = {
    "en-US": await conversation(asymmetricWindow, "en-US"),
    "zh-CN": await conversation(asymmetricWindow, "zh-CN"),
    "ja-JP": await conversation(asymmetricWindow, "ja-JP"),
  }

  // 1a. P1: "costing" stays local (asksCost: true) and answers total spend
  for (const row of [
    {
      target: "trace" as const,
      question: "How much is this trace costing us?",
      expectedModel: undefined,
      expectedAmount: /USD 1\.25/,
    },
    {
      target: "trace" as const,
      question: "What is this trace costing us?",
      expectedModel: undefined,
      expectedAmount: /USD 1\.25/,
    },
    {
      target: "window" as const,
      question: "How much is model-a costing?",
      expectedModel: "model-a",
      expectedAmount: /USD 6\.00/,
    },
    {
      target: "window" as const,
      question: "What is model-c costing us?",
      expectedModel: "model-c",
      expectedAmount: /USD 40\.00/,
    },
  ]) {
    const parsed = parseCostIntent(row.question, { allowModelTokens: true })
    assert.equal(parsed.billingRoute, "cost", row.question)
    assert.equal(parsed.routesToCost, true, row.question)
    assert.equal(parsed.asksBillingCharge, false, row.question)
    assert.equal(parsed.measure, "total_spend", row.question)
    assert.equal(asksCost(row.question), true, row.question)

    const conv =
      row.target === "trace" ? traceConvs["en-US"] : winConvs["en-US"]
    const reply = conv.ask(row.question)
    assert.equal(reply.supported, true, row.question)
    assert.equal(reply.topic, "total", row.question)
    assert.equal(reply.model, row.expectedModel, row.question)
    assert.match(reply.text, row.expectedAmount, row.question)
  }

  // 1b. P1: unpriced / not priced / un-priced / missing pricing keep Q&A and Cost aligned
  for (const row of [
    {
      locale: "en-US" as const,
      question: "Which models are not priced?",
      windowOnly: true,
    },
    {
      locale: "en-US" as const,
      question: "Which models are un-priced?",
      windowOnly: true,
    },
    {
      locale: "en-US" as const,
      question: "Which models are unpriced?",
      windowOnly: true,
    },
    {
      locale: "en-US" as const,
      question: "Which models have missing pricing?",
      windowOnly: true,
    },
    {
      locale: "en-US" as const,
      question: "Are any models not priced?",
      windowOnly: true,
    },
    {
      locale: "en-US" as const,
      question: "Which models aren't priced?",
      windowOnly: true,
    },
    {
      locale: "en-US" as const,
      question: "Which model isn't priced?",
      windowOnly: true,
    },
    {
      locale: "en-US" as const,
      question: "Which models are not yet priced?",
      windowOnly: true,
    },
    {
      locale: "en-US" as const,
      question: "What is not priced?",
      windowOnly: false,
    },
    {
      locale: "zh-CN" as const,
      question: "哪些模型还没计价？",
      windowOnly: true,
    },
    {
      locale: "zh-CN" as const,
      question: "哪些模型没有定价？",
      windowOnly: true,
    },
    {
      locale: "ja-JP" as const,
      question: "価格が未設定のモデルは？",
      windowOnly: true,
    },
    {
      locale: "ja-JP" as const,
      question: "未計上のモデルは？",
      windowOnly: true,
    },
  ]) {
    const parsed = parseCostIntent(row.question, { allowModelTokens: true })
    assert.equal(parsed.routesToCost, true, row.question)
    assert.equal(parsed.gaps, true, row.question)
    assert.equal(parsed.measure, "gaps", row.question)
    assert.equal(asksCost(row.question), true, row.question)

    const winReply = partialWinConvs[row.locale].ask(row.question)
    assert.equal(winReply.supported, true, row.question)
    assert.equal(winReply.topic, "gaps", row.question)
    assert.match(winReply.text, /private-gap/, row.question)

    if (!row.windowOnly) {
      const traceReply = partialTraceEn.ask(row.question)
      assert.equal(traceReply.supported, true, `trace: ${row.question}`)
      assert.equal(traceReply.topic, "gaps", `trace: ${row.question}`)
    }
  }
  for (const nonCost of [
    "Which models have unknown errors?",
    "What is missing from the trace?",
    "Why is the config missing?",
    "Is this tool reasonably priced?",
    "Why did the monetary validation fail in span 4?",
    "They charged ahead with the fallback tool",
    "The worker charged forward after timeout",
    "哪些模型有未知错误？",
    "网关收了多少条请求？",
    "被收了多少条请求？",
    "タイムアウトが未設定のモデルは？",
  ]) {
    assert.equal(asksCost(nonCost), false, `non-cost: ${nonCost}`)
  }

  // 2a. P2: Second-conditional / past-subjunctive hypothetical usage scenarios
  for (const row of [
    {
      question:
        "If model-c usage increased by 20%, what would the total cost be?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 48],
      amountRe: /USD 48\.00/,
    },
    {
      question: "Suppose model-c usage dropped by 20%; what would it cost?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 32],
      amountRe: /USD 32\.00/,
    },
    {
      question: "What if we reduced model-c usage by 20%?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 32],
      amountRe: /USD 32\.00/,
    },
    {
      question: "What if we increased model-c usage by 20%?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 48],
      amountRe: /USD 48\.00/,
    },
    {
      question: "If usage rose by 20%, how much would we pay?",
      scope: "implicit" as CostScope,
      model: undefined,
      chartValues: [266, 319.2],
      amountRe: /USD 319\.20/,
    },
    {
      question: "What if we reduced usage to 20% of baseline?",
      scope: "implicit" as CostScope,
      model: undefined,
      chartValues: [266, 53.2],
      amountRe: /USD 53\.20/,
    },
    {
      question: "If model-c usage increased by 20%?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 48],
      amountRe: /USD 48\.00/,
    },
    {
      question: "What if we trimmed model-c usage by 20%?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 32],
      amountRe: /USD 32\.00/,
    },
    {
      question: "What if we lowered model-c usage by 20%?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 32],
      amountRe: /USD 32\.00/,
    },
    {
      question: "What if we decreased model-c usage by 20%?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 32],
      amountRe: /USD 32\.00/,
    },
    {
      question: "What if we scaled down model-c usage by 20%?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 32],
      amountRe: /USD 32\.00/,
    },
    {
      question: "What if we scaled model-c usage down by 20%?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 32],
      amountRe: /USD 32\.00/,
    },
    {
      question: "If model-c usage fell by 20%, what would it cost?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 32],
      amountRe: /USD 32\.00/,
    },
    {
      question: "If model-c usage shrank by 20%, what would it cost?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 32],
      amountRe: /USD 32\.00/,
    },
    {
      question: "If model-c usage went down by 20%, what would it cost?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 32],
      amountRe: /USD 32\.00/,
    },
    {
      question: "What if we raised model-c usage by 20%?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 48],
      amountRe: /USD 48\.00/,
    },
    {
      question: "What if we boosted model-c usage by 20%?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 48],
      amountRe: /USD 48\.00/,
    },
    {
      question: "What if we scaled up model-c usage by 20%?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 48],
      amountRe: /USD 48\.00/,
    },
    {
      question: "If model-c usage grew by 20%, what would it cost?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 48],
      amountRe: /USD 48\.00/,
    },
    {
      question: "If model-c usage went up by 20%, what would it cost?",
      scope: "named_model" as CostScope,
      model: "model-c" as string | undefined,
      chartValues: [40, 48],
      amountRe: /USD 48\.00/,
    },
  ]) {
    const parsed = parseCostIntent(row.question, { allowModelTokens: true })
    assert.equal(parsed.routesToCost, true, row.question)
    assert.equal(parsed.usageMode, "hypothetical", row.question)
    assert.equal(parsed.measure, "usage_scenario", row.question)
    assert.equal(parsed.scope, row.scope, row.question)
    assert.equal(asksCost(row.question), true, row.question)

    const reply = winConvs["en-US"].ask(row.question)
    assert.equal(reply.supported, true, row.question)
    assert.equal(reply.topic, "savings", row.question)
    assert.equal(reply.model, row.model, row.question)
    assert.deepEqual(
      reply.chart?.rows.map((r) => r.value),
      row.chartValues,
      row.question
    )
    assert.match(reply.text, row.amountRe, row.question)
  }

  // Non-% past-subjunctive hypotheticals stay local and fail closed cleanly
  for (const q of [
    "If model-c usage doubled, what would it cost?",
    "If we halved model-c usage, what would it cost?",
  ]) {
    const parsed = parseCostIntent(q, { allowModelTokens: true })
    assert.equal(parsed.routesToCost, true, q)
    assert.equal(parsed.usageMode, "hypothetical", q)
    assert.equal(asksCost(q), true, q)
    const reply = winConvs["en-US"].ask(q)
    assert.equal(reply.supported, false, q)
    assert.equal(reply.chart, undefined, q)
  }

  // 2b. CRITICAL GUARD: Finding 4 observed declarative premises stay observed (EN/ZH/JA)
  for (const [locale, question, unverifiedRe] of [
    [
      "en-US",
      "We saw model-c usage rise by 20%. What is the actual cost change?",
      /cannot be verified from cost totals alone/i,
    ],
    [
      "en-US",
      "We observed model-c usage rising by 20%. What was the actual total spend change?",
      /cannot be verified from cost totals alone/i,
    ],
    [
      "en-US",
      "Model-c usage grew by 20%; how did its total cost actually change?",
      /cannot be verified from cost totals alone/i,
    ],
    [
      "en-US",
      "Model-c usage increased by 20%; what was the actual spend change?",
      /cannot be verified from cost totals alone/i,
    ],
    [
      "en-US",
      "If model-c usage increased by 20%, what was the actual cost change?",
      /cannot be verified from cost totals alone/i,
    ],
    [
      "zh-CN",
      "我们观察到 model-c 用量上涨了 20%，实际总费用变化是多少？",
      /无法核实所述的用量变化/,
    ],
    [
      "zh-CN",
      "model-c 用量增长了 20%，实际总费用变化是多少？",
      /无法核实所述的用量变化/,
    ],
    [
      "ja-JP",
      "model-c の利用量が 20% 増えたのを観測しました。実際の合計費用の変化は？",
      /利用量の変化を確認できません/,
    ],
    [
      "ja-JP",
      "model-c の利用量が 20% 増加しました。実際の費用変化は？",
      /利用量の変化を確認できません/,
    ],
  ] as const) {
    const parsed = parseCostIntent(question, { allowModelTokens: true })
    assert.equal(parsed.routesToCost, true, question)
    assert.equal(parsed.usageMode, "observed_premise", question)
    assert.equal(parsed.measure, "spend_change", question)
    assert.equal(parsed.scope, "named_model", question)
    assert.equal(asksCost(question), true, question)

    const reply = winConvs[locale].ask(question)
    assert.equal(reply.supported, true, question)
    assert.equal(reply.topic, "change", question)
    assert.equal(reply.model, "model-c", question)
    assert.deepEqual(
      reply.chart?.rows.map((r) => r.value),
      [100, 40],
      question
    )
    assert.match(reply.text, unverifiedRe, question)
    assert.doesNotMatch(reply.text, /USD 48\.00/, question)
  }

  // 2c. CRITICAL GUARD: Hypotheticals containing past-tense relative clauses
  const prevModelA = winConvs["en-US"].ask("How much did model-a cost?")
  for (const row of [
    {
      question:
        "If the model whose spend dropped the most reduces usage by 10%, what would it cost?",
      expectedModel: "model-c",
      chartValues: [40, 36],
    },
    {
      question:
        "If the model whose spend dropped the most reduced usage by 10%, what would it cost?",
      expectedModel: "model-c",
      chartValues: [40, 36],
    },
    {
      question:
        "If the model whose spend increased the most reduces usage by 10%, what would it cost?",
      expectedModel: "model-d",
      chartValues: [50, 45],
    },
    {
      question:
        "If the model whose spend dropped the most reduces its usage by 10%?",
      expectedModel: "model-c",
      chartValues: [40, 36],
    },
  ]) {
    const parsed = parseCostIntent(row.question, { allowModelTokens: true })
    assert.equal(parsed.routesToCost, true, row.question)
    assert.equal(parsed.usageMode, "hypothetical", row.question)
    assert.equal(parsed.scope, "ranked_model", row.question)

    const reply = winConvs["en-US"].ask(row.question, prevModelA)
    assert.equal(reply.supported, true, row.question)
    assert.equal(reply.topic, "savings", row.question)
    assert.equal(reply.model, row.expectedModel, row.question)
    assert.deepEqual(
      reply.chart?.rows.map((r) => r.value),
      row.chartValues,
      row.question
    )
  }
  const twoPctRel =
    "If the model whose spend dropped 20% reduces usage by 10%, what would it cost?"
  const parsedTwoPct = parseCostIntent(twoPctRel, { allowModelTokens: true })
  assert.equal(parsedTwoPct.routesToCost, true, twoPctRel)
  assert.equal(parsedTwoPct.usageMode, "hypothetical", twoPctRel)
  assert.equal(winConvs["en-US"].ask(twoPctRel).supported, false, twoPctRel)

  // 3. P2: Finding 5 negative/positive dollar & monetary change direction
  for (const row of [
    {
      locale: "en-US" as const,
      question: "Which model had the largest negative dollar change?",
      direction: "decrease" as ChangeDirection,
      rankMode: "decrease" as const,
      model: "model-c",
      amountRe: /model-c.*USD 60\.00/,
    },
    {
      locale: "en-US" as const,
      question: "Which model had the largest positive dollar change?",
      direction: "increase" as ChangeDirection,
      rankMode: "increase" as const,
      model: "model-d",
      amountRe: /model-d.*USD 80\.00/,
    },
    {
      locale: "en-US" as const,
      question: "Which model had the largest negative monetary change?",
      direction: "decrease" as ChangeDirection,
      rankMode: "decrease" as const,
      model: "model-c",
      amountRe: /model-c.*USD 60\.00/,
    },
    {
      locale: "en-US" as const,
      question: "Which model had the largest positive USD change?",
      direction: "increase" as ChangeDirection,
      rankMode: "increase" as const,
      model: "model-d",
      amountRe: /model-d.*USD 80\.00/,
    },
    {
      locale: "en-US" as const,
      question: "Which model had the largest negative EUR change?",
      direction: "decrease" as ChangeDirection,
      rankMode: "decrease" as const,
      model: "model-c",
      amountRe: /model-c.*USD 60\.00/,
    },
    {
      locale: "zh-CN" as const,
      question: "哪个模型负美元变化最大？",
      direction: "decrease" as ChangeDirection,
      rankMode: "decrease" as const,
      model: "model-c",
      amountRe: /model-c.*USD 60\.00/,
    },
    {
      locale: "zh-CN" as const,
      question: "哪个模型正费用变化最大？",
      direction: "increase" as ChangeDirection,
      rankMode: "increase" as const,
      model: "model-d",
      amountRe: /model-d.*USD 80\.00/,
    },
    {
      locale: "ja-JP" as const,
      question: "マイナスの費用変化が最大のモデルは？",
      direction: "decrease" as ChangeDirection,
      rankMode: "decrease" as const,
      model: "model-c",
      amountRe: /model-c.*USD 60\.00/,
    },
    {
      locale: "ja-JP" as const,
      question: "プラスの費用変化が最大のモデルは？",
      direction: "increase" as ChangeDirection,
      rankMode: "increase" as const,
      model: "model-d",
      amountRe: /model-d.*USD 80\.00/,
    },
  ]) {
    const parsed = parseCostIntent(row.question, { allowModelTokens: true })
    assert.equal(parsed.routesToCost, true, row.question)
    assert.equal(parsed.direction, row.direction, row.question)
    assert.equal(parsed.basis, "monetary", row.question)
    assert.deepEqual(parsed.ranking, { mode: row.rankMode }, row.question)
    assert.equal(asksCost(row.question), true, row.question)

    const reply = asymConvs[row.locale].ask(row.question)
    assert.equal(reply.supported, true, row.question)
    assert.equal(reply.rankMode, row.rankMode, row.question)
    assert.equal(reply.model, row.model, row.question)
    assert.match(reply.text, row.amountRe, row.question)
  }

  // 4a. P2: Finding 2 false-positive controls stay outside Cost
  for (const question of [
    "Why did billing fail?",
    "Why did the billing check fail?",
    "Why did payment fail?",
    "billing service failed",
    "billing is failing",
    "Is this free of charge?",
    "the endpoint is free of charge",
    "扣费接口为什么报错了？",
  ]) {
    const parsed = parseCostIntent(question, { allowModelTokens: true })
    assert.equal(parsed.billingRoute, "unknown", question)
    assert.equal(parsed.routesToCost, false, question)
    assert.equal(parsed.asksBillingCharge, false, question)
    assert.equal(asksCost(question), false, question)

    const traceReply = traceConvs["en-US"].ask(question)
    assert.equal(traceReply.supported, false, `trace: ${question}`)
    assert.doesNotMatch(traceReply.text, /1\.25/, `trace amount: ${question}`)
    assert.equal(
      winConvs["en-US"].ask(question, prevModelA).supported,
      false,
      `window: ${question}`
    )
  }

  // 4b. P2: ZH debit disclaimer & Finding 2B trace-debit parity
  for (const row of [
    {
      question: "这条轨迹扣了多少费？",
      expectedRoute: "payment" as const,
      expectedSupported: false,
    },
    {
      question: "这条轨迹扣了多少费?",
      expectedRoute: "payment" as const,
      expectedSupported: false,
    },
    {
      question: "扣了多少费？",
      expectedRoute: "payment" as const,
      expectedSupported: false,
    },
    {
      question: "扣了多少费用？",
      expectedRoute: "payment" as const,
      expectedSupported: false,
    },
    {
      question: "被扣了多少费用？",
      expectedRoute: "payment" as const,
      expectedSupported: false,
    },
    {
      question: "收了多少费用？",
      expectedRoute: "cost" as const,
      expectedSupported: true,
    },
    {
      question: "收了多少费？",
      expectedRoute: "cost" as const,
      expectedSupported: true,
    },
    {
      question: "扣费多少？",
      expectedRoute: "payment" as const,
      expectedSupported: false,
    },
    {
      question: "扣了多少钱？",
      expectedRoute: "payment" as const,
      expectedSupported: false,
    },
  ]) {
    const parsed = parseCostIntent(row.question, { allowModelTokens: true })
    assert.equal(parsed.billingRoute, row.expectedRoute, row.question)
    assert.equal(parsed.routesToCost, true, row.question)
    assert.equal(parsed.asksBillingCharge, true, row.question)
    assert.equal(asksCost(row.question), true, row.question)

    for (const locale of ["zh-CN", "en-US"] as const) {
      const reply = traceConvs[locale].ask(row.question)
      assert.equal(reply.supported, row.expectedSupported, row.question)
      assert.ok(
        reply.text.includes(traceConvs[locale].prompt.payment),
        `debit disclaimer missing (${locale}) for ${row.question}: ${reply.text}`
      )
      if (row.expectedSupported) {
        assert.match(reply.text, /USD 1\.25/, row.question)
      } else {
        assert.doesNotMatch(reply.text, /1\.25/, row.question)
      }
    }
  }

  // 4c. Finding 2A: time/rate/target prepositions after "charged" preserve billing evidence
  for (const row of [
    {
      question: "How much were we charged at the end of this run?",
      traceSupported: true,
      traceAmountRe: /USD 1\.25/,
      windowSupported: true,
      windowAmountRe: /USD 266\.00/,
    },
    {
      question: "Were we charged at all?",
      traceSupported: true,
      traceAmountRe: /USD 1\.25/,
      windowSupported: true,
      windowAmountRe: /USD 266\.00/,
    },
    {
      question: "How much were we charged at $0.01 per token?",
      traceSupported: false,
      windowSupported: false,
    },
    {
      question: "How much was charged into our monthly quota?",
      traceSupported: false,
      windowSupported: false,
    },
    {
      question: "How much were we charged yesterday?",
      traceSupported: false,
      windowSupported: false,
    },
  ]) {
    const parsed = parseCostIntent(row.question, { allowModelTokens: true })
    assert.equal(parsed.billingRoute, "cost", row.question)
    assert.equal(parsed.routesToCost, true, row.question)
    assert.equal(parsed.asksBillingCharge, true, row.question)
    assert.equal(asksCost(row.question), true, row.question)

    const traceReply = traceConvs["en-US"].ask(row.question)
    assert.equal(traceReply.supported, row.traceSupported, row.question)
    assert.ok(
      traceReply.text.includes(traceConvs["en-US"].prompt.payment),
      `trace debit notice missing for ${row.question}: ${traceReply.text}`
    )
    if (row.traceAmountRe) {
      assert.match(traceReply.text, row.traceAmountRe, row.question)
    }

    const winReply = winConvs["en-US"].ask(row.question)
    assert.equal(winReply.supported, row.windowSupported, row.question)
    assert.ok(
      winReply.text.includes(winConvs["en-US"].prompt.payment),
      `window debit notice missing for ${row.question}: ${winReply.text}`
    )
    if (row.windowAmountRe) {
      assert.match(winReply.text, row.windowAmountRe, row.question)
    }
  }

  // 4d. Turn-1 "it" with explicit ranked target resolves ranked model instead of refusing
  const rankedItTurn1Question =
    "If we increase usage by 20% for the model with the highest total spend growth percentage, what will it cost?"
  for (const prev of [undefined, prevModelA]) {
    const reply = winConvs["en-US"].ask(rankedItTurn1Question, prev)
    assert.equal(reply.supported, true, rankedItTurn1Question)
    assert.equal(reply.topic, "savings", rankedItTurn1Question)
    assert.equal(reply.model, "model-a", rankedItTurn1Question)
    assert.deepEqual(
      reply.chart?.rows.map((r) => r.value),
      [6, 7.2],
      rankedItTurn1Question
    )
    assert.match(reply.text, /USD 7\.20/, rankedItTurn1Question)
  }
  assert.equal(
    winConvs["en-US"].ask("What if we increase its usage by 20%?", undefined)
      .supported,
    false
  )

  // 5. P2: Ambiguous percentage ranking offers percentage choices, not monetary choices
  for (const row of [
    {
      locale: "en-US" as const,
      question: "Which model had the largest percentage increase or decrease?",
      expectedLabels: [
        "Percentage increase",
        "Percentage decrease",
        "Percentage change",
      ],
    },
    {
      locale: "zh-CN" as const,
      question: "哪个模型的费用百分比增长还是下降最多？",
      expectedLabels: ["百分比增长", "百分比下降", "百分比变化"],
    },
    {
      locale: "ja-JP" as const,
      question: "費用の増加率または減少率が最も大きいモデルは？",
      expectedLabels: ["増加率", "減少率", "変化率"],
    },
  ]) {
    const parsed = parseCostIntent(row.question, { allowModelTokens: true })
    assert.equal(parsed.ambiguousRanking, true, row.question)
    assert.equal(parsed.hasRelative, true, row.question)
    assert.equal(parsed.hasCurrentSpend, false, row.question)
    assert.equal(parsed.basis, "percentage", row.question)

    const conv = winConvs[row.locale]
    const reply = conv.ask(row.question)
    assert.equal(reply.supported, false, row.question)
    assert.deepEqual(
      reply.choices?.map((c) => c.label),
      row.expectedLabels,
      row.question
    )

    const expectedDirections = [
      { dir: "increase", model: "model-a" },
      { dir: "decrease", model: "model-c" },
      { dir: "absolute", model: "model-a" },
    ] as const
    for (let i = 0; i < expectedDirections.length; i++) {
      const choice = reply.choices![i]
      const resolved = conv.ask(choice.question, undefined)
      assert.equal(resolved.supported, true, `${row.locale}: ${choice.label}`)
      assert.equal(
        resolved.rankMode,
        "growth",
        `${row.locale}: ${choice.label}`
      )
      assert.equal(
        resolved.rankDirection,
        expectedDirections[i].dir,
        `${row.locale}: ${choice.label}`
      )
      assert.equal(
        resolved.model,
        expectedDirections[i].model,
        `${row.locale}: ${choice.label}`
      )
    }
  }
  const monetaryAmbiguous = winConvs["en-US"].ask(
    "Which model had the largest cost increase or decrease?"
  )
  assert.deepEqual(
    monetaryAmbiguous.choices?.map((c) => c.label),
    ["Increase", "Decrease", "Absolute movement"]
  )

  // 6. P3: Shared nonModelHyphenated keeps "all-models" from failing as an unknown model ID
  const allModelsHyphen = winConvs["en-US"].ask(
    "How much did we spend on all-models?"
  )
  assert.equal(allModelsHyphen.supported, true)
  assert.equal(allModelsHyphen.topic, "total")
  assert.match(allModelsHyphen.text, /USD 266\.00/)
})
