---
object_key: task-stats
topic: persistence
title: Task Stats 持久化
---

# Task Stats 持久化

## task-stats-persistence@20260823-0234

**只持久化赢得终态 fence 的完整统计快照**

```yaml
record_id: task-stats/persistence@20260823-0234
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-08-23T02:34+08:00
decided_at: 2026-08-23T02:34+08:00
implemented_at: 2026-08-23T02:34+08:00
supersedes: []
affected_objects:
  - task
  - task-runner
canonical_doc: docs/architecture.md
```

### 背景

并发 attempt 都可能完成，若全部发布统计会造成同一 Task 重复计数。

### 决策

- RUNNING 期间统计只存在 Runner 内存，不周期写入。
- 成功或失败终态 CAS 在 OceanBase Task 行写入完整 Stats。
- 只有该 CAS 成功的 attempt 通过采集网关向旧版遥测存储上报 `name=task_stats` 的快照。
- 窗口解析前失败仍可写 OB 失败终态，但不伪造业务时间或向旧版遥测存储上报快照。

### 保持不变

DiagnosisRecord 的异步写入与 TaskStats 权威发布使用不同策略。

### 影响与风险

stale attempt 不发布统计，保证统一分析每个逻辑 Task 只有权威快照。

### 验证

由 Runner terminal fence、窗口失败、Antcollector 和 stale attempt 测试验证。

### 实施说明

本记录已按当前代码、测试和 `docs/architecture.md` 核对为已实施行为。

## task-stats-persistence@20261231-2010

**Keep recovery state separate from published TaskStats**

```yaml
record_id: task-stats/persistence@20261231-2010
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T20:10+08:00
decided_at: null
implemented_at: null
supersedes:
  - task-stats/persistence@20260823-0234
related_records:
  - task/checkpoint@20261231-1829
affected_objects:
  - task
  - task-runner
canonical_doc: docs/architecture.md
```

### Background

A replacement Worker needs the counters and example selection for the completed prefix.
Publishing partial TaskStats would count the same work again at completion.

### Decision

- Runners accumulate statistics in memory. Eligible deterministic evaluations also save private
  accumulator state in the Task checkpoint after each ten completed inputs.
- A replacement restores that state only after validation. The checkpoint is never a source for
  Task GET/List or analytics and is cleared on terminal transitions.
- The successful or failed terminal CAS writes complete stats to the Task row. Only its winner
  publishes the terminal `task_stats` snapshot. Failure before resolving the window may be
  recorded on the Task without inventing a business time or publishing telemetry.

### Unchanged

Record selection, metric counting, retention and the published TaskStats format stay unchanged.

### Impact and risks

A failed checkpoint can increase replay work. A stale attempt cannot publish a second snapshot.

### Validation

Compare terminal counts and accumulated examples after recovery with an uninterrupted run.
Exercise stale attempts, rejected checkpoints and terminal clearing.

### Implementation notes

Proposed with #672. The recovery state uses the nullable column added by migration 015.
