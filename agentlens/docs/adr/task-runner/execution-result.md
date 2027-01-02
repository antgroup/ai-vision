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

## task-runner-execution-result@20270101-0712

**Report running work separately from authoritative results**

```yaml
record_id: task-runner/execution-result@20270101-0712
decision_status: proposed
implementation_status: not_started
proposed_at: 2027-01-01T07:12+08:00
decided_at: null
implemented_at: null
supersedes:
  - task-runner/execution-result@20260823-0234
related_records:
  - task/attempt-ownership@20270101-0712
  - task-stats/aggregation-model@20261009-1800
affected_objects:
  - task
  - task-stats
canonical_doc: docs/architecture.md
```

### Background

Execution details currently stay still throughout a long evaluation. A slow source query and a blocked Judge look alike.

### Decision

Keep a small set of attempt-local counters and timers. At most once every two seconds a background reporter publishes one replaceable observation, including time still spent inside blocking operations. Count a sample after its checks and record handling finish. Count resolved checks and skipped checks separately. Derive recent throughput from a bounded window of sample completions. Attribute concurrent work inside each executor thread, independently of the sequential stage clock.

### Unchanged

Only the successful terminal CAS may publish final TaskStats. DiagnosisRecord writes, quality scores, examples, business time and Judge accounting retain their current contracts. A progress write never drives retries, ownership or scoring.

### Impact and risks

A slow or unavailable progress store can leave stale details. The UI flags outdated samples. Extra load scales with active attempts, independent of trace count. Limit the public evaluator breakdown and exclude all runtime inputs, outputs and model configuration.

### Alternatives

Deriving progress from saved records cannot represent skipped checks or runs that only save bad cases. Repeated full TaskStats writes risk presenting partial quality results.

### Validation

Run identical inputs with a blocked trace read and a blocked model separately. Check parallel evaluator time, pre-evaluation outcomes, expiry of the rolling window, failed publication, final scores and terminal cleanup.

### Implementation notes

Proposed change to the absence of running progress in the previous decision. Review the interval, overhead and display contract before rollout.
