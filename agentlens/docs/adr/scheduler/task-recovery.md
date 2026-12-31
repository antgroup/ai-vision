---
object_key: scheduler
topic: task-recovery
title: Scheduler 任务恢复
---

# Scheduler 任务恢复

## scheduler-task-recovery@20260823-0234

**按超时、心跳和 attempt 上限恢复异常 Task**

```yaml
record_id: scheduler/task-recovery@20260823-0234
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-08-23T02:34+08:00
decided_at: 2026-08-23T02:34+08:00
implemented_at: 2026-08-23T02:34+08:00
supersedes: []
affected_objects:
  - task
  - task-runner
canonical_doc: docs/scheduling.md
```

### 背景

派发请求丢失、Worker 崩溃或进程重启会留下 DISPATCHED/RUNNING Task，需要有限恢复而不能无限重跑。

### 决策

- DISPATCHED 超时和死 Worker 的 RUNNING Task由 RescueLoop 检测；Worker 启动时也恢复属于自己的遗留任务。
- attempt 未达上限时保留 `scheduled_at`、清理 worker 与旧 OB Stats并回退 PENDING。
- 达到 `MAX_TASK_ATTEMPTS` 时清理旧 Stats并直接 FAILED；默认最多开始两次实际执行。
- Runner 主动写出的 FAILED 不进入自动恢复。

### 保持不变

恢复从头执行，不保存检查点，也不主动终止可能仍存活的旧 attempt。

### 影响与风险

有限 attempt 防止永久重试；非抢占会产生短期并行物理写入，由终态和读取 fence 收口。

### 验证

由 Dispatch timeout、dead worker、startup recovery、attempt 边界和 stale Runner 测试验证。

### 实施说明

本记录已按当前代码、测试和 `docs/scheduling.md` 核对为已实施行为。

## scheduler-task-recovery@20261231-2225

**Preserve committed Rule batches when reassigning a recoverable Task**

```yaml
record_id: scheduler/task-recovery@20261231-2225
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T22:25+08:00
decided_at: null
implemented_at: null
supersedes:
  - scheduler/task-recovery@20260823-0234
related_records:
  - task/evaluation-checkpoint@20261231-1826
  - task/lifecycle@20261231-2225
  - task/attempt-ownership@20261231-2225
affected_objects:
  - task
  - task-runner
canonical_doc: docs/scheduling.md#deterministic-rule-checkpoints
```

### Background

A lost dispatch, expired heartbeat or Worker restart can leave a Task assigned to an
unavailable Worker. A long evaluation may already have committed several batches.

### Decision

- The Master's RescueLoop checks dispatch timeouts and RUNNING Tasks assigned to Workers
  with expired heartbeats. A starting Worker also recovers its own DISPATCHED and RUNNING
  Tasks. Match the current assignment and attempt when rescuing a dead Worker.
- Below `MAX_TASK_ATTEMPTS`, return the Task to PENDING. Clear the Worker and old Task
  stats. Preserve the Task identity, `scheduled_at`, frozen snapshot, Judge ledger and any
  committed checkpoint. Only a successful DISPATCHED → RUNNING claim consumes an attempt.
- The replacement starts at the first target when there is no checkpoint. This includes
  explicit selections of 1–10 Traces. A retained checkpoint permits resuming an eligible
  Rule window only after the Worker verifies the prefix and the entire input. Failed
  verification fails the Task. A fully committed selection still needs terminal publication.
- At the limit (two starts by default), mark the stranded Task FAILED, record its finish
  time and clear both stats and checkpoint. A terminal failure, including a failure written
  by the Runner, requires a new trigger to run again.

### Unchanged

Recovery is non-preemptive. Dispatch capacity, Master election and telemetry retention
follow their existing contracts.

### Impact and risks

The previous Worker may still be running. Attempt checks protect durable progress and
terminal state even when a replacement uses the same Worker ID.

### Validation

Exercise dispatch timeout, heartbeat expiry and restart on both sides of the attempt limit.
Interrupt after target 67 of 100, preserve 60 through reassignment and resume at 61.
Verify that repeated dispatch timeouts before a start consume no attempts.

### Implementation notes

`RescueLoop` and `TaskTable.reset_orphaned_by_worker` apply the retry budget. The Worker
validates the saved state after claiming the new attempt.
