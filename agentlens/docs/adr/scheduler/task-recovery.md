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

## scheduler-task-recovery@20261231-1838

**Recover abnormal Tasks by timeout, heartbeat and attempt limit, and never restart a canceled run**

```yaml
record_id: scheduler/task-recovery@20261231-1838
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T18:38+08:00
decided_at: null
implemented_at: null
supersedes:
  - scheduler/task-recovery@20260823-0234
related_records:
  - task/lifecycle@20261231-1838
affected_objects:
  - task
  - task-runner
canonical_doc: docs/scheduling.md
```

### Background

Lost dispatches, Worker crashes and restarts leave DISPATCHED, RUNNING and now CANCELING Tasks
behind. Recovery must be bounded and must not turn an accepted cancellation back into work.

### Decision

- RescueLoop detects DISPATCHED timeouts and RUNNING or CANCELING Tasks of dead Workers; a Worker
  also recovers its own leftovers at startup.
- Below the attempt limit a DISPATCHED/RUNNING Task keeps `scheduled_at`, clears worker and old OB
  Stats and returns to PENDING; at `MAX_TASK_ATTEMPTS` it clears Stats and becomes FAILED.
- A CANCELING Task of a dead or restarted Worker becomes CANCELED regardless of attempt, fenced on
  worker and status at startup, plus uuid and attempt for individual dead-worker updates. Startup
  handles CANCELING last to include cancellations accepted during recovery. Set `finished_at`,
  preserve usage and leave missing Worker acknowledgment times null. Never return it to PENDING.
- FAILED written by the Runner is not recovered automatically.

### Unchanged

Recovery of RUNNING restarts from the beginning without checkpoints. Stale attempts cannot publish
terminal statistics.

### Impact and risks

A resumed Worker stops dispatching when it sees recovery. Takeover preserves request counts and
known tokens. A late response can settle only a request registered by its worker and attempt,
even after another attempt finishes. It cannot reopen the Task or change its statistics.

### Validation

Dead-worker and startup recovery tests for CANCELING below and at the attempt limit, plus the
existing dispatch-timeout and attempt-limit tests.

### Implementation notes

The implementation is on the branch for issue #673 and awaits review of this record; update the
status fields when it is accepted and merged.
