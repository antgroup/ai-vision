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

## scheduler-task-recovery@20261231-2100

**Resume deterministic evaluations from a committed checkpoint within the existing recovery limits**

```yaml
record_id: scheduler/task-recovery@20261231-2100
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T21:00+08:00
decided_at: null
implemented_at: null
supersedes:
  - scheduler/task-recovery@20260823-0234
related_records:
  - task-runner/evaluation-checkpoint@20261231-2100
affected_objects:
  - task
  - task-runner
canonical_doc: docs/scheduling.md
```

### Background

The accepted recovery contract restarts every rescued Task from its first input and stores no
checkpoint. A Worker lost near the end of a long evaluation repeats all completed work.

### Decision

- RescueLoop detects dispatch timeouts and running Tasks of dead Workers. A starting Worker also
  recovers the Tasks it left behind.
- Below the attempt limit, recovery keeps `scheduled_at` and the evaluation checkpoint, clears the
  Worker and OceanBase Stats, and returns the Task to PENDING.
- At `MAX_TASK_ATTEMPTS`, recovery clears Stats and the checkpoint and marks the Task FAILED. The default
  still allows two started executions, and a resumed execution consumes one.
- A Task the Runner marked FAILED does not enter automatic recovery.
- Whether an execution can resume, and from where, is decided by the Runner that starts it.

### Unchanged

Recovery thresholds, attempt accounting, leader fencing, and non-preemption of the earlier Worker.
Tasks without a usable checkpoint restart from the first input.

### Impact and risks

Finite attempts still prevent endless retries. Old and replacement Workers can briefly write physical
records in parallel; terminal and checkpoint fences and latest-attempt reads resolve them.

### Validation

Dispatch timeout, dead Worker, startup recovery, attempt limit, and stale Runner tests, plus recovery of
an interrupted 100-sample evaluation.

### Implementation notes

The accompanying implementation awaits maintainer review of this record. Status changes follow that
decision.
