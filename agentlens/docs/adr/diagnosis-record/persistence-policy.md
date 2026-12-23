---
object_key: diagnosis-record
topic: persistence-policy
title: Diagnosis Record 保存策略
---

# Diagnosis Record 保存策略

## diagnosis-record-persistence-policy@20260823-0234

**按 Job 策略稀疏保存 evaluate 明细**

```yaml
record_id: diagnosis-record/persistence-policy@20260823-0234
decision_status: superseded
implementation_status: retired
proposed_at: 2026-08-23T02:34+08:00
decided_at: 2026-08-23T02:34+08:00
implemented_at: 2026-08-23T02:34+08:00
supersedes: []
affected_objects:
  - job
  - task-runner
  - task-stats
canonical_doc: docs/architecture.md
```

### 背景

完整质量统计需要覆盖所有目标，但逐目标保存全部明细会带来较高存储和查询成本。

### 决策

- pre-evaluate final 的 GOOD、BAD、FAILED 始终只进入 TaskStats，不保存 DiagnosisRecord。
- `evaluate()` 结果先累计统计，再按 Job `spec.save_badcase_only` 选择明细。
- 缺省只保存 BAD；显式为 false 时保存 evaluate 的 GOOD、BAD、FAILED。
- 记录以固定 span name 上报，经采集网关仅写入旧版遥测存储。

### 保持不变

TaskStats 始终保留完整诊断计数；保存策略不改变分母、分数或 Executor 结果。

### 影响与风险

列表不是完整样本集，调用方必须使用 TaskStats 计算质量；策略变化只影响后续记录。

### 验证

由 Runner pre/evaluate 分支、Job spec、saved_records 和 Antcollector 上报测试验证。

### 实施说明

本记录已按当前代码、测试和 `docs/architecture.md` 核对为已实施行为。

## diagnosis-record-persistence-policy@20261221-1705

**按 Job 策略保存明细并从核验的结果表回读**

```yaml
record_id: diagnosis-record/persistence-policy@20261221-1705
decision_status: superseded
implementation_status: retired
proposed_at: 2026-12-21T17:05+08:00
decided_at: 2026-12-21T17:05+08:00
implemented_at: 2026-12-21T17:05+08:00
supersedes:
  - diagnosis-record/persistence-policy@20260823-0234
related_records:
  - dataset/diagnosis-input-purpose@20261221-1705
  - task-stats/persistence@20261221-1705
  - security/ingest-credentials@20261221-1705
affected_objects:
  - job
  - task-runner
  - task-stats
canonical_doc: docs/architecture.md
```

### 背景

诊断结果进入原始业务表后会再次成为诊断输入。

### 决策

- pre-evaluate 直接给出的 GOOD、BAD、FAILED 只计入统计。evaluate 完成后先计入完整统计，按 Job 的 `save_badcase_only` 保存。默认只保存 BAD，显式关闭时保存 GOOD、BAD、FAILED。
- 通过网关发布独立根 span `diagnosis_record`。旧库仍走业务表，已核验的分表库从独立结果表读取明细、反馈、历史和删除关联。来源校验始终指向原始业务。
- 反馈保持逻辑 UUID 并新增物理版本。沿用 attempt 与时间选择，回读成功后才确认反馈。

### 保持不变

明细策略不改变分数、分母或执行结果。策略调整只影响后续记录。

### 影响与风险

投递成功不证明可见性。禁止找不到结果时去另一张表查找。

### 备选方案

按名称标记或在列表中隐藏均不能隔离后续执行的输入。

### 验证

验证稀疏策略、保留全部、不同 attempt、反馈确认、授权与证据撤回。

### 实施说明

使用同一份启动配置解析存储角色。新库按部署选择启用，旧库不自动迁移。

## diagnosis-record-persistence-policy@20261221-1802

**Preserve verified historical versions in the dedicated result table**

```yaml
record_id: diagnosis-record/persistence-policy@20261221-1802
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-12-21T18:02+08:00
decided_at: 2026-12-21T18:02+08:00
implemented_at: 2026-12-21T18:21+08:00
supersedes:
  - diagnosis-record/persistence-policy@20261221-1705
related_records:
  - dataset/diagnosis-input-purpose@20261221-1802
  - task-stats/persistence@20261221-1802
  - security/ingest-credentials@20261221-1802
affected_objects:
  - job
  - task-runner
  - task-stats
canonical_doc: docs/architecture.md
```

### Background

Old output versions remain necessary for feedback, issue lists and diagnosis history after an upgrade.

### Decision

- Count terminal pre-evaluation GOOD, BAD and FAILED outcomes in statistics only. After evaluation count every outcome and apply the Job's `save_badcase_only` policy. The default persists BAD details. Disabling the filter also persists GOOD and FAILED details.
- Publish each stored record as an independent `diagnosis_record` root span through the authenticated gateway. Read details, feedback, history and evidence withdrawal associations solely from the verified result table. Authorize original sources through the business table.
- Preserve retained physical versions across migration. Feedback creates a new physical version of the same record UUID. Preserve attempt and time ordering and confirm feedback only after successful readback.

### Unchanged

Detail retention policy cannot change historical scores, sample denominators or execution results.

### Impact and risks

Transport success does not establish visibility. Falling back to the business table can revive stale results.

### Validation

Compare sparse and complete retention, feedback, latest attempts, historical visibility and withdrawal behavior.

### Implementation notes

Record stores resolve the same result destination as the worker and history APIs.
