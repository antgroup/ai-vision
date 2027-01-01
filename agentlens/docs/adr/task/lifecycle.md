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

## task-lifecycle@20261231-1810

**Accept cooperative cancellation from execution history**

```yaml
record_id: task/lifecycle@20261231-1810
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T18:10+08:00
decided_at: null
implemented_at: null
supersedes:
  - task/lifecycle@20260823-0234
related_records:
  - task/attempt-ownership@20261231-1810
  - scheduler/task-dispatch@20261231-2227
  - scheduler/task-recovery@20261231-1810
  - task-runner/execution-pipeline@20261231-1810
affected_objects:
  - scheduler
  - task-runner
  - http-api
canonical_doc: docs/scheduling.md
```

### Background

A mistaken selection can keep consuming model requests for an entire window. The user needs
a durable receipt before the Worker finishes the calls it has already admitted.

### Decision

- Dispatch moves pending to dispatched. Only the assigned Worker starts a dispatched Task,
  increments its attempt and enters running. Completion and failure require that running owner.
- The existing cancel command serializes with start, completion and recovery on the Task row.
  Pending and dispatched stop immediately. Running enters `cancel_requested`. The owner
  acknowledges with `canceling` while it drains. Both phases occupy capacity and keep the Job active.
- Return HTTP 202 with the current active cancellation phase or HTTP 200 with `canceled`.
  Repeat requests return the current cancellation state. An earlier success or failure wins
  and returns a conflict. Neither cancellation phase permits success, failure or redispatch.
- Only the owner after cleanup or recovery of a lost owner may finalize the request as
  `canceled`. At a terminal boundary the owner may acknowledge and finish together.
  No canceled Task publishes a quality snapshot. Failed and canceled Tasks stay terminal.
  A later manual run creates a new Task.

### Unchanged

Django checks Job management permission, the Task's Space and managed-run restrictions.
Existing snapshot, schedule identity and terminal retention policies apply.

### Impact and risks

The new values fit the current status column. Upgrade readers and drain older Workers before
allowing running cancellation. Before rollback stop new requests and drain both phases with
compatible Workers and recovery. Old readers cannot decode active cancellation phases.

### Alternatives

Immediately marking a live Worker canceled would release its slot before cleanup and hide
in-flight work. An in-process flag alone would lose accepted requests on restart.

### Validation

Exercise the history action and task list/detail APIs, role and Space boundaries, repeated
POSTs, both completion orderings, owner loss and the last sample.

### Implementation notes

Proposed for [issue #673](https://github.com/antgroup/ai-vision/issues/673). The accompanying
implementation is for review. Adoption and deployment are pending.
