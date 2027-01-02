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

## task-lifecycle@20270101-0647

**Tie recovery state to the lifetime of a nonterminal Task**

```yaml
record_id: task/lifecycle@20270101-0647
decision_status: proposed
implementation_status: not_started
proposed_at: 2027-01-01T06:47+08:00
decided_at: null
implemented_at: null
supersedes:
  - task/lifecycle@20260823-0234
related_records:
  - task/execution-snapshot@20261103-1505
  - scheduler/task-recovery@20270101-0647
  - task/attempt-ownership@20270101-0647
affected_objects:
  - task-runner
  - scheduler
  - task-stats
canonical_doc: docs/scheduling.md
```

### Background

A rescue must retain eligible progress without exposing partial results as a terminal evaluation.

### Decision

Use expected-state transitions among PENDING, DISPATCHED and RUNNING. Increment the attempt only at start. Use the frozen configuration when present, with the existing legacy fallback. Retain checkpoint state during recovery to PENDING. Pending and dispatched tasks can be cancelled. Running tasks cannot. Clear the checkpoint in the winning SUCCEEDED, FAILED or CANCELED transition and when retiring source material. A manual rerun creates a new task without inherited progress.

### Unchanged

FAILED is terminal. Record and task history obey the existing retention rules.

### Impact and risks

Checkpoint lifetime follows the recoverable task. A shorter telemetry lifetime can make its progress unusable.

### Alternatives

A separate retention service could race task recovery and extend the lifetime of private evidence.

### Validation

Check cancellation, startup recovery, exhausted attempts, failed validation, final success and independent fresh runs.

### Implementation notes

Add a nullable, deferred JSON column without changing the public Task model.
