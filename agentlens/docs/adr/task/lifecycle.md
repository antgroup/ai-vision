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
decision_status: accepted
implementation_status: implemented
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

## task-lifecycle@20261231-2225

**Keep recovery state on the same Task across attempts**

```yaml
record_id: task/lifecycle@20261231-2225
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T22:25+08:00
decided_at: null
implemented_at: null
supersedes:
  - task/lifecycle@20260823-0234
related_records:
  - task/evaluation-checkpoint@20261231-1826
  - task/execution-snapshot@20261103-1505
  - task/attempt-ownership@20261231-2225
  - scheduler/task-recovery@20261231-2225
affected_objects:
  - scheduler
  - task-runner
canonical_doc: docs/scheduling.md
```

### Background

A Task can outlive its Worker. Reusing a committed batch requires a stable execution
definition and an explicit lifetime for the recovery state.

### Decision

- Create a PENDING Task for each manual or scheduled execution. Use compare-and-set
  (CAS) transitions to assign it as DISPATCHED and let the assigned Worker claim it as
  RUNNING. Increment the attempt only on that claim.
- Bind all attempts to the same Task, Job, schedule and frozen execution snapshot.
  Legacy Tasks without a snapshot resolve the current definitions at each start and
  replay in full.
- A deferred dispatch or a retryable rescue returns the Task to PENDING with its
  private checkpoint, if any. A busy source can also defer execution to PENDING.
  Only an eligible deterministic Rule window can reuse a verified prefix. Explicit
  selections of 1–10 Traces always restart from the first Trace so the successful attempt
  owns the evidence used by Trace history.
- Accept cancellation only from PENDING or DISPATCHED. RUNNING execution is
  non-preemptive. Checks at publication boundaries enforce ownership.
- The current Runner ends a RUNNING Task as SUCCEEDED or FAILED. Recovery at the attempt
  limit ends it as FAILED. All terminal transitions, including CANCELED, clear the
  checkpoint. Source withdrawal also clears it. Deleting the Task removes its checkpoint
  with the row. A new trigger after failure creates a new Task with its own attempt budget
  and no inherited progress.

### Unchanged

The public Task states and transitions stay the same. Task GET and List expose
terminal statistics only.

### Impact and risks

The previous Worker may finish work already in flight. A new attempt must verify the
saved state before using it, even if the Worker ID matches.

### Validation

Cover duplicate claims, recovery, cancellation before execution and after rescue, attempt
exhaustion, source withdrawal and terminal cleanup. Compare explicit Trace history after
a restart with an uninterrupted run.

### Implementation notes

The nullable `evaluation_checkpoint` column is separate from `execution_snapshot` and
`stats`. Existing rows start with an empty checkpoint.
