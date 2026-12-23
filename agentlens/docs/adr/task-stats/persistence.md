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
decision_status: superseded
implementation_status: retired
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

## task-stats-persistence@20261221-1705

**按终态 fence 发布快照，区分结果表与业务窗口**

```yaml
record_id: task-stats/persistence@20261221-1705
decision_status: superseded
implementation_status: retired
proposed_at: 2026-12-21T17:05+08:00
decided_at: 2026-12-21T17:05+08:00
implemented_at: 2026-12-21T17:05+08:00
supersedes:
  - task-stats/persistence@20260823-0234
related_records:
  - dataset/diagnosis-input-purpose@20261221-1705
  - diagnosis-record/persistence-policy@20261221-1705
  - security/ingest-credentials@20261221-1705
affected_objects:
  - task
  - task-runner
canonical_doc: docs/architecture.md
```

### 背景

诊断统计有独立的报告时间和来源窗口。切换结果表时必须保留签名证据所指的业务表。

### 决策

- RUNNING 统计留在 Runner 内存。成功或失败的终态 CAS 把完整统计写入 Task，只有获胜 attempt 可以发布。未解析出窗口时仍可提交失败终态，但不伪造业务时间和快照。
- 以独立根 span `task_stats` 经网关发布全局及适用的个人快照。按核验的结果表、attempt、上报时间和既有成功及周期规则读取。旧库仍从业务表读取。
- 原生窗口核验、样本来源查询、签名和原始 Trace 跳转只用业务表与原始授权过滤器。个人范围缺失时不得使用全局统计替代。

### 保持不变

稀疏明细不参与分母计算。窗口、跳过、失败和无分数的语义保持不变。

### 影响与风险

结果表替代来源表会使样本定位或签名失效。回写失败不能改变已提交终态。

### 备选方案

由明细汇总会丢失没有保存的结果。

### 验证

验证过期 attempt、手动与定时窗口、个人与全局快照、样本签名和跨范围访问。

### 实施说明

使用同一份启动配置解析存储角色。新库按部署选择启用，旧库不自动迁移。

## task-stats-persistence@20261221-1802

**Retain terminal snapshots and business source identities across migration**

```yaml
record_id: task-stats/persistence@20261221-1802
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-12-21T18:02+08:00
decided_at: 2026-12-21T18:02+08:00
implemented_at: 2026-12-21T18:21+08:00
supersedes:
  - task-stats/persistence@20261221-1705
related_records:
  - dataset/diagnosis-input-purpose@20261221-1802
  - diagnosis-record/persistence-policy@20261221-1802
  - security/ingest-credentials@20261221-1802
affected_objects:
  - task
  - task-runner
canonical_doc: docs/architecture.md
```

### Background

Result storage moves independently of the historical source identities embedded in quality evidence.

### Decision

- The runner keeps running statistics in memory. A terminal compare-and-set stores complete statistics on the Task. Only the winning attempt can publish. Failure without a resolved window may finalize without inventing business time or a snapshot.
- Publish global and eligible owner snapshots as independent `task_stats` roots through the gateway. Read retained versions solely from the verified result table. Preserve attempt, report-time, success and business-period selection. Migration must keep original scores, unavailable values and per-owner scopes.
- Use the original business table and authorized filters for window checks, sample references, signatures and trace navigation. A missing owner view cannot use global values.

### Unchanged

Submission failures cannot undo committed task state. Sparse details do not determine coverage, skips or scores.

### Impact and risks

Using a result destination as the signed source would make existing evidence unverifiable.

### Validation

Check attempts, manual and scheduled windows, owner isolation, unavailable scores, signed examples and source authorization.

### Implementation notes

The result table and source table are passed independently to TaskStatsStore.
