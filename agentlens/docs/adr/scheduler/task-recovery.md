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
decision_status: superseded
implementation_status: retired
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

## scheduler-task-recovery@20270101-0210

**Converge orphaned canceling tasks to canceled without restarting**

```yaml
record_id: scheduler/task-recovery@20270101-0210
decision_status: accepted
implementation_status: implemented
proposed_at: 2027-01-01T02:10+08:00
decided_at: 2027-01-01T02:10+08:00
implemented_at: 2027-01-01T02:10+08:00
supersedes:
  - scheduler/task-recovery@20260823-0234
related_records:
  - task/lifecycle@20270101-0210
affected_objects:
  - task
  - task-runner
canonical_doc: docs/scheduling.md
```

### Background

With cooperative cancellation introducing `canceling`, a worker crash or restart while a task is in
`canceling` must never requeue the task back to `pending` or fail it with attempt-limit errors.

### Decision

- `RescueLoop` and worker startup recovery (`reset_orphaned_by_worker`) continue rescuing
  `dispatched` timeouts and dead-worker `running` tasks within `MAX_TASK_ATTEMPTS`.
- Dead-worker or worker-restart recovery on `canceling` tasks atomically transitions
  `canceling -> canceled` with `finished_at` set, preserving `cancel_requested_at` and any durable
  request ledger, and never resets the task to `pending` or restarts execution.
- Dead-worker `running` recovery guards `WHERE status = 'running'` so a concurrent
  `running -> canceling` transition cannot be overwritten into `pending` or `failed`.

### Unchanged

`dispatched` and `running` attempt-limit recovery, `attempt` incrementing on `dispatched -> running`,
and non-retry of explicit `failed`/`canceled` terminal tasks remain unchanged.

### Impact and risks

If a worker dies mid-cancellation, the task converges to `canceled` on the next rescue tick or
worker restart without re-invoking model calls or leaking active capacity indefinitely.

### Validation

Verified with dead-worker rescue tests, worker-restart orphan tests, and concurrent cancel/rescue
CAS tests.

### Implementation notes

Implemented in `RescueLoop._rescue_running_dead_worker` and `TaskTable.reset_orphaned_by_worker`.
