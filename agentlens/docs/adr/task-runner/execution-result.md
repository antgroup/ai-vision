---
object_key: task-runner
topic: execution-result
title: Task Runner 执行结果
---

# Task Runner 执行结果

## task-runner-execution-result@20260823-0234

**终态 CAS 成功后才发布权威执行结果**

```yaml
record_id: task-runner/execution-result@20260823-0234
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-08-23T02:34+08:00
decided_at: 2026-08-23T02:34+08:00
implemented_at: 2026-08-23T02:34+08:00
supersedes: []
affected_objects:
  - task
  - diagnosis-record
  - task-stats
canonical_doc: docs/architecture.md
```

### 背景

记录、OB Stats、旧版遥测存储中的 TaskStats 和 Task 终态分属不同存储，需要明确何时结果成为权威。

### 决策

- Runner 全程在内存累计 TaskStats，并异步上报按策略选中的 DiagnosisRecord。
- 成功或失败通过带 worker、attempt 和 RUNNING fence 的 CAS 写 Task 终态及完整 OB Stats。
- 仅 CAS 成功后上报全局终态 TaskStats；需要 owner 快照时从同一内存事实派生并上报。
- Task message 使用 `saved_records=<N>` 表达已入队明细数，不把它当作完整诊断数量。

### 保持不变

RUNNING Task 不展示持续进度；分析接口不从 DiagnosisRecord 反推完整统计。

### 影响与风险

外部明细可能先于终态可见，且 stale attempt 明细可能存在；权威 TaskStats 由终态 fence 保证。

### 验证

由 Runner 成功、失败、stale attempt、上报失败和 saved_records 测试验证。

### 实施说明

本记录已按当前代码、测试和 `docs/architecture.md` 核对为已实施行为。

## task-runner-execution-result@20261231-2225

**Show running progress and publish authoritative results only after terminal CAS**

```yaml
record_id: task-runner/execution-result@20261231-2225
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T22:25+08:00
decided_at: null
implemented_at: null
supersedes:
  - task-runner/execution-result@20260823-0234
related_records:
  - task/live-progress@20261231-1820
affected_objects:
  - task
  - diagnosis-record
  - task-stats
canonical_doc: docs/architecture.md
```

### Background

Long evaluations can spend minutes reading Traces or waiting for a judge. Operators
need to see where time goes while the Task is running. A rescued attempt can keep
executing, and the records selected for storage can cover only a subset of the work.

### Decision

- Accumulate TaskStats in Runner memory throughout the attempt. After accounting for
  each result, asynchronously enqueue the DiagnosisRecords selected by the Job policy.
  The Task message `saved_records=<N>` counts records queued for delivery.
- Allow execution details to show [live progress](../task/live-progress.md#task-live-progress20261231-1820)
  for the current `RUNNING` attempt. Publish operational counters and timings separately
  from TaskStats. A missed update only delays visibility.
- On success or failure, use a compare-and-set (CAS) guarded by the claimed worker,
  attempt and `RUNNING` status to commit the terminal state and full accumulated
  statistics together in OceanBase. Clear running progress in the same transition.
- Only the CAS winner may report terminal TaskStats to telemetry. Derive global and
  applicable owner snapshots from the same in-memory facts. If the data window could
  not be resolved, record the failure in OceanBase and skip telemetry publication.

### Unchanged

Analysis APIs obtain complete statistics exclusively from terminal TaskStats. Only
successful snapshots contribute to quality scores. DiagnosisRecords remain a sparse
source of individual results. Progress is read-only and supplies no recovery input.
The Job's record policy and the attempt ownership rules continue to apply.

### Impact and risks

Records can appear before completion and can come from an older attempt. Observations
can be stale or absent. Fence progress writes by attempt and reject late terminal
writes even when the replacement worker reuses the same ID.

### Validation

Compare terminal statistics with and without progress publication, including failed
updates. Exercise success, failure before window resolution, sparse record delivery,
owner snapshots and rescue with late progress and terminal writes.

### Implementation notes

The Runner's observer uses a separate transaction for progress. Older Tasks and
workers can omit the snapshot. Rolling back the observer leaves terminal publication
and historical results intact.
