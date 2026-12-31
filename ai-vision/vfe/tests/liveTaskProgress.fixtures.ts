import type { TaskDTO, TaskProgress } from "../src/components/diagnose/types"

export const fixtureTime = "2026-12-01T10:00:00Z"
const startedAt = "2026-12-01T09:59:15Z"

export function liveTask(
  slow: "retrieval" | "judge"
): TaskDTO & { progress: TaskProgress } {
  const slowJudge = slow === "judge"
  const judge = {
    diagnoser_uuid: "judge-1",
    name: "Answer grounding",
    mode: "llm",
  }
  return {
    uuid: "task-live-evaluation",
    job_uuid: "job-live-evaluation",
    status: "running",
    worker: "demo-worker",
    scheduled_at: startedAt,
    started_at: startedAt,
    finished_at: null,
    gmt_create: startedAt,
    gmt_modified: startedAt,
    attempt: 2,
    msg: "",
    stats: null,
    progress: {
      attempt: 2,
      updated_at: fixtureTime,
      elapsed_ms: 45_000,
      samples: { completed: 40, total: 100 },
      checks: { completed: slowJudge ? 122 : 120, total: 300 },
      recent_throughput: {
        samples_per_sec: 1.2,
        checks_per_sec: 3.6,
        window_seconds: 30,
      },
      current_stage: slowJudge ? "evaluation" : "hydration",
      stages: {
        trace_retrieval: slowJudge
          ? { wall_ms: 770, phase1_ms: 330, hydrate_ms: 440, batch_count: 5 }
          : {
              wall_ms: 31_200,
              phase1_ms: 21_700,
              hydrate_ms: 9_500,
              batch_count: 5,
            },
        evaluators: [
          {
            ...judge,
            completed_checks: 40,
            total_checks: 100,
            wall_ms: slowJudge ? 36_000 : 3_100,
            cumulative_work_ms: slowJudge ? 34_000 : 3_100,
            avg_ms: slowJudge ? 850 : 78,
            p95_ms: slowJudge ? 1_190 : 111,
          },
          {
            diagnoser_uuid: "judge-2",
            name: "Report fidelity",
            mode: "llm",
            completed_checks: slowJudge ? 41 : 40,
            total_checks: 100,
            wall_ms: 2_050,
            cumulative_work_ms: 2_050,
            avg_ms: 50,
            p95_ms: 92,
          },
          {
            diagnoser_uuid: "rule-1",
            name: "Tool success rate",
            mode: "rule",
            completed_checks: slowJudge ? 41 : 40,
            total_checks: 100,
            wall_ms: 307,
            cumulative_work_ms: 307,
            avg_ms: 8,
            p95_ms: 13,
          },
        ],
        omitted_evaluators: 0,
      },
      bottleneck: slowJudge
        ? { kind: "evaluator", ...judge }
        : { kind: "trace_retrieval" },
    },
  }
}
