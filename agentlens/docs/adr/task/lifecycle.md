---
object_key: task
topic: lifecycle
title: Task 生命周期
---

# Task 生命周期

## task-lifecycle@20260823-0234

**Task 使用明确状态机和非抢占式执行**

```yaml
record_id: task/lifecycle@20260823-0234
decision_status: superseded
implementation_status: retired
proposed_at: 2026-08-23T02:34+08:00
decided_at: 2026-08-23T02:34+08:00
implemented_at: 2026-08-23T02:34+08:00
supersedes: []
affected_objects:
  - scheduler
  - task-runner
  - http-api
canonical_doc: docs/scheduling.md
```

### 背景

Task 在 Master 与 Worker 间异步流转，需要状态 CAS 防止重复派发和非法终态覆盖。

### 决策

- Task 状态按 PENDING、DISPATCHED、RUNNING 和 SUCCEEDED/FAILED/CANCELED 终态流转。
- 关键迁移使用期望状态 CAS；`DISPATCHED -> RUNNING` 时增加 attempt。
- PENDING 或 DISPATCHED 可取消，RUNNING 不接受取消且 Runner 不轮询控制状态。
- FAILED 不自动重试；再次执行由手动触发创建新 Task。

### 保持不变

Task 不保存 Job 配置快照，不支持断点续跑；Runner 启动时读取到的配置用于该 attempt。

### 影响与风险

RUNNING 非抢占保证执行路径简单，但 Rescue 后旧 attempt 可能继续自然运行。

### 验证

由 Task 路由、Store CAS、Runner 终态和并发状态测试验证。

### 实施说明

本记录已按当前代码、测试和 `docs/scheduling.md` 核对为已实施行为。

## task-lifecycle@20270101-0210

**Support cooperative cancellation of running evaluation tasks**

```yaml
record_id: task/lifecycle@20270101-0210
decision_status: accepted
implementation_status: implemented
proposed_at: 2027-01-01T02:10+08:00
decided_at: 2027-01-01T02:10+08:00
implemented_at: 2027-01-01T02:10+08:00
supersedes:
  - task/lifecycle@20260823-0234
related_records:
  - scheduler/task-recovery@20270101-0210
affected_objects:
  - scheduler
  - task-runner
  - http-api
  - task-stats
  - llm-judge
canonical_doc: docs/scheduling.md
```

### Background

Users could cancel `pending` and `dispatched` tasks, but once a task entered `running`, there was no
way to stop remaining samples or subsequent model attempts and retries.

### Decision

- Add transitional state `canceling` alongside `cancel_requested_at` (additive nullable column in
  migration `015`) to distinguish cancellation acceptance from final `canceled` completion.
- `POST /api/v1/task/{uuid}/cancel` atomically transitions `pending`/`dispatched -> canceled`
  immediately, transitions `running -> canceling` via CAS, returns idempotent `200` for already
  `canceling`/`canceled` tasks without mutating timestamps or duplicating messages, and returns
  `409 Conflict` for already `succeeded`/`failed` tasks.
- Workers observe cancellation cooperatively via process-local wakeup plus fresh committed DB checks
  before phases, batches, hydrations, samples, model attempts, retry backoffs, and secondary
  attribution calls. Once acknowledged, zero new samples and zero new model/retry attempts start.
- Already in-flight model calls drain cleanly within their HTTP timeout, preserve known request and
  token usage (distinguishing unknown `null` from explicit `0`), release executor/semaphore/writer
  resources, and finalize via `worker + attempt + canceling` CAS to `canceled` with
  `source_complete=false`.
- Terminal CAS fences (`running -> succeeded/failed` vs `running -> canceling -> canceled`) guarantee
  strictly one winning terminal state under concurrent completion or cancellation.
- Incomplete and `canceled` tasks are excluded from successful quality trends and aggregate
  pass-rate queries.

### Unchanged

Task execution snapshots remain immutable; failed and canceled tasks do not auto-retry; bounded
`schema_version=1` request ledgers retain their 30/3 caps and attempt ownership fences.

### Impact and risks

In-flight HTTP calls are drained cooperatively rather than killed mid-socket so provider responses
and known token usage are not lost and thread pools stay clean. Unbounded LLM tasks persist an O(1)
fixed-size `schema_version=2` usage summary in `judge_request_ledger` without fictitious caps.

### Validation

Verified with 100-sample slow-mock-model cancellation tests, retry-cutoff tests, permission tests,
idempotency and completion-race tests, dead-worker/restart recovery tests, `None`-vs-`0` usage tests,
quality-trend exclusion tests, and frontend execution-history tests.

### Implementation notes

Implemented across AgentLens domain/ORM/migration `015`, `TaskTable`, `LLMJudge`,
`LlmMetricExecutor`, `Runner`, `RescueLoop`, `DiagnosisStatsService`, task routes, and VFE
execution history and task detail views.
