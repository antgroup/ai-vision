import { z } from "zod"
import type { EvidenceRow } from "./evidence"

export type Scope = "traces" | "spans" | "session"
export type Topic =
  | "latency"
  | "errors"
  | "tokens"
  | "sequence"
  | "overview"
  | "skills"
  | "media"
  | "compare"
  | "recovery"

// Only this application-owned query runs in AVA. Neither the model nor the
// question supplies code. References are local, one-based positions. Spans
// already follow nanosecond order, so keep their sequence through filtering.
const QUERY = `
const measured = stat.sortBy(data.filter(r => r.durationMs !== null), 'durationMs', 'desc');
const usage = stat.sortBy(data.filter(r => r.tokens !== null), 'tokens', 'desc');
const timed = data.filter(r => r.startMs !== null);
const skills = data.filter(r => r.skill);
const media = data.filter(r => r.media);
const okTimed = measured.filter(r => r.status === 'ok');
const errorTimed = measured.filter(r => r.status === 'error');
const firstError = timed.find(r => r.status === 'error');
const laterOk = firstError && timed.find(r => r.status === 'ok' && r.startMs > firstError.startMs);
// Reuse the full sorted lists. Limit citations only after selecting the population.
const metrics = (calls, durations, counts) => {
  const failed = calls.filter(r => r.status === 'error');
  const n = durations.length;
  return {
    total: calls.length,
    summary: {
      duration_p95_ms: n ? durations[n - Math.ceil(n * 0.95)].durationMs : null,
      duration_count: n,
      error_count: failed.length,
      status_count: calls.filter(r => r.status !== 'unknown').length,
      tokens_count: counts.length
    },
    meanMs: n ? stat.avg(durations, 'durationMs') : null,
    latency: durations.slice(0, 5).map(r => r.ref),
    tokens: counts.slice(0, 5).map(r => r.ref),
    errors: failed.slice(0, 5).map(r => r.ref)
  };
};
const forType = type => {
  const matches = r => r.callType === type;
  return metrics(data.filter(matches), measured.filter(matches), usage.filter(matches));
};
const overall = metrics(data, measured, usage);
const result = [{
  ...overall,
  summary: { ...overall.summary, skill_count: skills.length, media_count: media.length },
  byType: { tool: forType('tool'), model: forType('model') },
  unknownCallTypes: data.filter(r => r.callType === 'unknown').length,
  sequence: timed.slice(0, 5).map(r => r.ref),
  skills: skills.slice(0, 5).map(r => r.ref),
  media: media.slice(0, 5).map(r => r.ref),
  recovery: laterOk ? [firstError.ref, laterOk.ref] : [],
  compare: errorTimed.slice(0, 2).concat(okTimed.slice(0, 2)).map(r => r.ref),
  okMeasured: okTimed.length,
  errorMeasured: errorTimed.length,
  okMean: okTimed.length ? stat.avg(okTimed, 'durationMs') : null,
  errorMean: errorTimed.length ? stat.avg(errorTimed, 'durationMs') : null,
  timed: timed.length
}];`

const count = z.number().int().nonnegative()
const refs = z.array(z.number().int().positive()).max(5)
const metrics = z.object({
  total: count,
  summary: z.object({
    duration_p95_ms: z.number().nonnegative().nullable(),
    duration_count: count,
    error_count: count,
    status_count: count,
    tokens_count: count,
  }),
  meanMs: z.number().nonnegative().nullable(),
  latency: refs,
  tokens: refs,
  errors: refs,
})
const results = metrics.extend({
  summary: metrics.shape.summary.extend({
    skill_count: count,
    media_count: count,
  }),
  byType: z.object({ tool: metrics, model: metrics }),
  unknownCallTypes: count,
  sequence: refs,
  skills: refs,
  media: refs,
  compare: refs,
  recovery: refs,
  okMeasured: count,
  errorMeasured: count,
  okMean: z.number().nonnegative().nullable(),
  errorMean: z.number().nonnegative().nullable(),
  timed: count,
})

export type Analysis = z.infer<typeof results>
export type CallMetrics = z.infer<typeof metrics>

export async function analyze(rows: EvidenceRow[], signal: AbortSignal) {
  const { AVA } = await import("@antv/ava/browser")
  signal.throwIfAborted()
  const ava = new AVA({
    // AVA requires an LLM config even for direct queries. This path never
    // performs inference or receives model credentials.
    llm: { model: "local" },
    engine: { type: "javascript" },
  })
  try {
    const data = rows.map(
      ({ durationMs, tokens, status, startMs, skill, media, callType }, i) => ({
        ref: i + 1,
        callType: callType ?? "unknown",
        durationMs,
        tokens,
        status,
        startMs,
        skill: !!skill,
        media: !!media?.length,
      })
    )
    await ava.source({ type: "json", options: { data } })
    const response = await ava.query(QUERY, undefined, signal)
    return results.parse(response.data[0])
  } finally {
    await ava.dispose()
  }
}

const mediaPatterns = {
  image: /image|photo|图片|图像|照片|画像|写真/i,
  audio: /audio|音频|语音|音声/i,
  video: /video|视频|動画/i,
  document: /document|pdf|文档|文書/i,
}

export function requestedMedia(question: string) {
  return (Object.keys(mediaPatterns) as (keyof typeof mediaPatterns)[]).filter(
    (kind) => mediaPatterns[kind].test(question)
  )
}

export function requestedCallType(question: string) {
  const tool = /\btools?\b|工具|ツール/i.test(question)
  const model = /\b(?:llms?|models?)\b|模型|モデル/i.test(question)
  if (tool === model) return null
  return tool ? "tool" : "model"
}

export function localTopic(question: string, scope: Scope): Topic | null {
  if (
    scope === "session" &&
    /重试|恢复|失败.{0,6}(后|下)|retry|retried|after (the )?(error|fail)|recover|失敗後|再試行/i.test(
      question
    )
  )
    return "recovery"
  if (
    /成功|success|succeeded|正常/i.test(question) &&
    /fail|error|失败|异常|错误|失敗|エラー/i.test(question)
  )
    return "compare"
  if (/skill|技能|スキル/i.test(question)) return "skills"
  if (
    requestedMedia(question).length ||
    /\bmedia\b|attachment|多媒体|附件|添付|メディア/i.test(question)
  )
    return "media"
  if (
    /error|fail|exception|错误|异常|失败|出错|报错|失敗|エラー|例外/i.test(
      question
    )
  )
    return "errors"
  if (/tokens?|令牌|トークン/i.test(question)) return "tokens"
  if (
    /slow|latency|duration|time taken|how long|p95|慢|耗时|时长|延迟|用时|遅|レイテンシ|所要時間/i.test(
      question
    )
  )
    return "latency"
  if (
    scope !== "traces" &&
    /order|sequence|trajectory|steps|timeline|顺序|步骤|过程|先后|时间线|轮次|流れ|順|経路/i.test(
      question
    )
  )
    return "sequence"
  if (
    /summary|summarize|overview|how many (calls|turns|traces|spans)|概览|总结|汇总|概况|多少(条|次|个|轮)|概要|要約/i.test(
      question
    )
  )
    return "overview"
  return null
}

export const MODEL_ROW_LIMIT = 100

/** Prefer extremes, failures and both ends of a long trajectory. Keep the
 * original reference numbers and order, even when some rows are omitted. */
export function modelRows(
  rows: EvidenceRow[],
  analysis: Analysis,
  question = "",
  previousRefs: number[] = [],
  scope?: Scope
) {
  const refs = new Map(rows.map((row, i) => [row.id, i + 1]))
  const priority = new Set([
    ...analysis.latency,
    ...analysis.tokens,
    ...analysis.errors,
    ...analysis.sequence,
    ...analysis.skills,
    ...analysis.media,
    ...analysis.compare,
    ...analysis.recovery,
    rows.length,
  ])
  if (rows.length > MODEL_ROW_LIMIT) {
    // Reserve each requested kind independently: five early images must not
    // exhaust the budget for the only audio clip in a later branch.
    for (const kind of requestedMedia(question)) {
      let matched = 0
      for (let i = 0; i < rows.length && matched < 5; i++) {
        if (!rows[i].media?.includes(kind)) continue
        priority.add(i + 1)
        matched++
      }
    }
    const type = requestedCallType(question)
    if (type) {
      const group = analysis.byType[type]
      for (const ref of group.errors) priority.add(ref)
      const topic = localTopic(question, scope ?? "spans")
      if (topic === "latency" || topic === "tokens") {
        for (const ref of group[topic]) priority.add(ref)
      }
    }
    const p95 = analysis.summary.duration_p95_ms
    if (p95 !== null) {
      const index = rows.findIndex((row) => row.durationMs === p95)
      if (index >= 0) priority.add(index + 1)
    }
    const anchors = new Set<number>()
    // Reserve references named by the user, even late in a long conversation.
    for (const match of question.matchAll(
      /\[(\d+)\]|第\s*(\d+)\s*轮|turn\s*#?(\d+)/gi
    )) {
      const ref = Number(match[1] ?? match[2] ?? match[3])
      if (ref > 0 && ref <= rows.length) {
        priority.add(ref)
        anchors.add(ref)
      }
      if (priority.size >= MODEL_ROW_LIMIT) break
    }
    // A follow-up may refer to a turn outside the initial sample.
    for (const ref of previousRefs) {
      if (priority.size >= MODEL_ROW_LIMIT) break
      if (rows[ref - 1]) {
        priority.add(ref)
        anchors.add(ref)
      }
    }
    // Retain actual neighbors of cited turns before filling the sample. Never
    // infer adjacency from the order of a sparse model response.
    if (scope === "session") {
      for (const ref of anchors) {
        for (const neighbor of [ref + 1, ref - 1]) {
          if (priority.size >= MODEL_ROW_LIMIT) break
          if (rows[neighbor - 1]) priority.add(neighbor)
        }
      }
    }
    // Keep the parent branch of sparse late evidence whenever space permits.
    for (const ref of priority) {
      if (priority.size >= MODEL_ROW_LIMIT) break
      const parent = rows[ref - 1]?.parentId
      if (parent && refs.has(parent)) priority.add(refs.get(parent)!)
    }
    for (let i = 0; i < rows.length && priority.size < MODEL_ROW_LIMIT; i++) {
      if (rows[i].status === "error") priority.add(i + 1)
    }
    for (let i = 1; priority.size < MODEL_ROW_LIMIT; i++) priority.add(i)
  }
  const bounded = (text: string) =>
    Array.from(text.slice(0, 240)).slice(0, 120).join("")
  return rows.flatMap((row, i) => {
    if (rows.length > MODEL_ROW_LIMIT && !priority.has(i + 1)) return []
    return [
      {
        ref: i + 1,
        name: bounded(row.name),
        parent_ref: row.parentId ? (refs.get(row.parentId) ?? null) : null,
        status: row.status,
        ...(row.callType ? { call_type: row.callType } : {}),
        duration_ms: row.durationMs,
        tokens: row.tokens,
        model: row.model ? bounded(row.model) : null,
        start_ms: row.startMs,
        ...(row.skill?.trim() ? { skill: bounded(row.skill.trim()) } : {}),
        ...(row.media?.length ? { media: row.media } : {}),
      },
    ]
  })
}
