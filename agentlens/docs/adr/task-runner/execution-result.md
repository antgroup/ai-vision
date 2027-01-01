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

**Confirm selected records before committing each Rule batch**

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
  - task/evaluation-checkpoint@20261231-1826
  - task/attempt-ownership@20261231-2225
  - task-runner/execution-pipeline@20261231-2225
  - task-stats/persistence@20261231-2225
  - diagnosis-record/persistence-policy@20260823-0234
affected_objects:
  - task
  - diagnosis-record
  - task-stats
canonical_doc: docs/architecture.md
```

### Background

An asynchronous enqueue can succeed even when a record never reaches telemetry.
Skipping that target on recovery would leave a permanent gap in an otherwise successful run.

### Decision

- Accumulate every completed check in memory before applying the Job's detail policy.
  Ordinary runs enqueue selected DiagnosisRecords asynchronously. Eligible Rule windows
  start with any verified counters and saved-record count, then buffer selected records
  for one group of up to ten targets at a time.
- For eligible windows, verify ownership before exporting a nonempty group. Flush the
  OTLP writer and confirm every expected record UUID in the current organization, Space,
  Job, Task and attempt. A flush failure, read error or visibility timeout fails the run.
  A group with zero selected records needs no telemetry round trip.
- Commit each complete group under the attempt fence, including groups with skips,
  failures, pre-evaluation finals or filtered results. Confirm any records in a short
  tail before success. Only full groups advance the checkpoint.
- On success, `saved_records=<N>` counts selected details across the logical run,
  including the reused prefix. It can differ from the number of targets and from the
  number of physical telemetry rows.
- Write SUCCEEDED or FAILED and the accumulated OceanBase stats together under the
  Worker, attempt and RUNNING CAS. Only the winner may report global and applicable
  owner TaskStats from those same facts once business time is known.

### Unchanged

RUNNING Tasks expose no checkpoint progress. Analytics use terminal TaskStats.
The Job's sparse save policy and record retention remain independent of the batch size.

### Impact and risks

Records can become visible before the terminal state. A crash after export can leave
an uncommitted tail. Replaying it reuses the logical record UUIDs, and readers select
the highest attempt and latest period.

### Validation

Compare dense, BAD-only and empty groups with uninterrupted runs. Exercise multiple
records per target, partial visibility despite a successful flush, an interrupted commit,
a short tail, stale completion and terminal publication failure.

### Implementation notes

`DiagnosisRecordStore.write_checkpoint_batch` confirms visibility. The Runner advances
the checkpoint only after confirmation and uses the existing terminal publication path.
