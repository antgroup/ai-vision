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
## scheduler-task-recovery@20261231-1800

**Resume deterministic evaluations after Worker loss**

```yaml
record_id: scheduler/task-recovery@20261231-1800
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-12-31T18:00+08:00
decided_at: 2026-12-31T18:00+08:00
implemented_at: 2026-12-31T18:00+08:00
supersedes:
  - scheduler/task-recovery@20260823-0234
affected_objects:
  - task
  - task-runner
canonical_doc: docs/scheduling.md
```

### Background

Issue #672 requires a replacement Worker to reuse the completed prefix of a long deterministic evaluation.

### Decision

- Rescue and Worker startup recovery apply the same timeout, heartbeat, and attempt-limit rules. Below the limit, reset the Task to PENDING, clear the Worker and terminal stats, and preserve the schedule, frozen snapshot, and any checkpoint.
- At the attempt limit, recovery marks the Task FAILED and clears terminal stats. A Worker-finalized FAILED Task remains terminal.
- After admission, eligible Rules validate and resume from committed progress. Tasks without a checkpoint start from the first input. An invalid checkpoint fails under the current attempt's terminal fence.
- Worker terminal CAS removes the checkpoint. Periodic Task cleanup sweeps expired checkpoints and those left by terminal or deleted Tasks.

### Unchanged

Recovery remains non-preemptive. Only admission to RUNNING increments the attempt.

### Impact and risks

Replay can create multiple physical versions of a logical diagnosis record. The attempt-aware read path selects one logical record.

### Validation

Exercise Worker loss after sample 67 of 100, replacement admission, checkpoint expiry and terminal cleanup.

### Implementation notes

The ordered input, eligibility and retention contracts are documented in the scheduling guide.
