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

## scheduler-task-recovery@20261231-1810

**Resolve accepted cancellation before retrying a lost Worker**

```yaml
record_id: scheduler/task-recovery@20261231-1810
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T18:10+08:00
decided_at: null
implemented_at: null
supersedes:
  - scheduler/task-recovery@20260823-0234
related_records:
  - task/lifecycle@20261231-1810
  - task/attempt-ownership@20261231-1810
affected_objects:
  - task
  - task-runner
canonical_doc: docs/scheduling.md
```

### Background

A dead Worker may have accepted or acknowledged cancellation without reaching cleanup.

### Decision

- Rescue checks dispatched timeouts and executing owners missing from the live heartbeat set.
  Startup recovers tasks assigned to the restarting Worker.
- Match the observed owner and attempt when rescuing an executing Task. Either cancellation
  phase ends in canceled regardless of attempt limit. Retain usage, clear resettable statistics
  and set the finish time. A stale scan must honor a request committed before its recovery write.
- For ordinary dispatched or running work preserve the scheduled time, clear old statistics
  and return to pending with no owner below the attempt limit. At the limit finish as failed.
  Only a successful start consumes an attempt. Terminal Tasks never enter recovery.

### Unchanged

Lease election, heartbeat thresholds, dispatch timeouts and the default two attempts remain.

### Impact and risks

Loss of heartbeat fences a Worker that may still have outstanding calls. Unconfirmed usage
can become known later. Upgrade recovery with the Worker pool before enabling cancellation.

### Validation

Cover dead-owner and startup recovery before and after acknowledgment, at and below the
attempt limit, followed by repeated rescue, dispatch, start and late completion.

### Implementation notes

The proposal shares the cancellation finish predicate with the Worker.
