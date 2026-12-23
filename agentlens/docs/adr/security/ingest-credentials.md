---
object_key: security
topic: ingest-credentials
title: Security 诊断回写凭证
---

# Security 诊断回写凭证

## security-ingest-credentials@20260915-1750

**由 AI Vision 签发按任务 Scope 隔离的短期回写凭证**

```yaml
record_id: security/ingest-credentials@20260915-1750
decision_status: superseded
implementation_status: retired
proposed_at: 2026-09-15T17:50+08:00
decided_at: 2026-09-15T17:50+08:00
implemented_at: 2026-09-15T18:02+08:00
supersedes: []
related_records:
  - security/authorization-boundary@20260823-0234
  - security/service-authentication@20260823-0234
affected_objects: []
canonical_doc: docs/configuration.md
```

### 背景

现有 OTLP 回写的 X-Access 认证不能通过启用了 aivisionauth 的网关。用户已授权打通自动回写，
沿用平台签发空间凭证的方式，不要求用户手工管理 Key。

### 决策

- 配置凭证接口后，AgentLens 从自己保存的 Job 解析 Space、Agent，将 OTLP 批次按此 Scope 拆分。
- AgentLens 使用现有 `AGENTLENS_TOKEN` 调用 AI Vision 的内部签发接口。AI Vision 验证服务身份、
  Agent 归属及有效采集身份，签发短期 v2 ingest token；签名密钥只保留在控制面与网关。
- 凭证在内存中按 Scope 有界缓存，到期前重新获取；回写使用 Bearer 认证，失败不退回匿名请求。
- 记录与 TaskStats 使用相同回写通道。服务凭证、上报 Token 和诊断正文不进入回写错误日志。
- 未配置凭证接口的旧网关部署保留 X-Access 兼容路径。

### 保持不变

AI Vision 不访问诊断数据库或代转诊断正文；AgentLens 继续直接经 Antcollector 写入遥测存储。
Job、DiagnosisRecord、TaskStats 的字段、保存策略、执行 fence 和业务时间不变。

### 影响与风险

新凭证的获取依赖 AI Vision；已缓存凭证在有效期内可继续使用。Token 有效期限制身份撤销的生效窗口。
预共享服务密钥继续由部署配置保护。结果回写失败独立于已完成的 Task 计算状态，不伪造成功结果。

### 验证

覆盖未认证与越界签发、混合 Scope 批次拆分、凭证缓存和续期、回写失败；通过真实网关验证
诊断记录、统计及质量看板查询。

### 实施说明

已完成服务端签发、按 Scope 回写、缓存与续期，以及拒绝越界/失效凭证的测试。
本地真实整点任务已通过网关回写，SigNoz 中的两个空间归属正确，浏览器质量看板和 BadCase 列表均可读。

## security-ingest-credentials@20261221-1705

**由平台签发回写凭证并独立核验存储能力**

```yaml
record_id: security/ingest-credentials@20261221-1705
decision_status: superseded
implementation_status: retired
proposed_at: 2026-12-21T17:05+08:00
decided_at: 2026-12-21T17:05+08:00
implemented_at: 2026-12-21T17:05+08:00
supersedes:
  - security/ingest-credentials@20260915-1750
related_records:
  - security/authorization-boundary@20260823-0234
  - security/service-authentication@20260823-0234
  - dataset/diagnosis-input-purpose@20261221-1705
  - diagnosis-record/persistence-policy@20261221-1705
  - task-stats/persistence@20261221-1705
affected_objects: []
canonical_doc: docs/configuration.md
```

### 背景

只有可信发布者可以向结果表写入。服务名、span 名和客户端上传的属性均不能证明身份。

### 决策

- AgentLens 从已保存的 Job 解析 Space 和 Agent 并按范围拆分。以 `AGENTLENS_TOKEN` 请求 AI Vision 校验归属、主体及有效性，获取短期 v2 Bearer。凭证按范围在内存有界缓存，到期前重新获取，失败不退回匿名请求。签名密钥只留在平台和网关。
- 分表要求有效发布配置。网关剥离客户端身份并按可信凭证盖章，批处理前检查类型。SigNoz 对内部写入凭证、模式和每条发布身份与结构再次校验。普通凭证下的同形业务仍属于业务。旧库兼容原来的 X-Access 路径。
- 能力查询独用 `AIVISION_DIAGNOSIS_STORAGE_KEY`，不授予写入权。开启分表必须确认提供方与读取库的持久化模式及物理表。服务不可用或配置矛盾时停止启动。

### 保持不变

AI Vision 不访问遥测数据库或转发诊断正文。执行 fence、业务时间和明细策略不变。

### 影响与风险

已缓存凭证在有效期内可用。依赖服务不可用时需修复该服务，不能切换存储模式绕过校验。

### 备选方案

将发布权限寄托于 span 字段允许普通调用方污染结果。

### 验证

验证签发拒绝、批次拆分、续期、凭证缺失、错误模式、客户端伪造和真实网关回读。

### 实施说明

使用同一份启动配置解析存储角色。新库按部署选择启用，旧库不自动迁移。

## security-ingest-credentials@20261221-1802

**Verify one storage installation and require scoped publication**

```yaml
record_id: security/ingest-credentials@20261221-1802
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-12-21T18:02+08:00
decided_at: 2026-12-21T18:02+08:00
implemented_at: 2026-12-21T18:21+08:00
supersedes:
  - security/ingest-credentials@20261221-1705
related_records:
  - security/authorization-boundary@20260823-0234
  - security/service-authentication@20261020-1127
  - dataset/diagnosis-input-purpose@20261221-1802
  - diagnosis-record/persistence-policy@20261221-1802
  - task-stats/persistence@20261221-1802
affected_objects: []
canonical_doc: docs/configuration.md
```

### Background

Changing the configured mode or bypassing discovery can send results to the wrong database after an upgrade.

### Decision

- AgentLens verifies the authenticated internal SigNoz descriptor and the SQL marker for the same ready split installation. Verify the prefix, source and output destinations, schema version, installation ID and mixed-span locator table before accepting work. The dedicated discovery key grants no ingest access.
- Resolve the persisted Job's Space and Agent. Split OTLP batches by that scope. Use `AGENTLENS_TOKEN` to obtain a short-lived v2 Bearer token from AI Vision after validating ownership, identity and activity. Bound the in-memory token cache by scope and renew before expiry. Keep signing secrets on the platform and gateway. Require a configured scoped publisher, even when a worker has no work yet.
- The gateway strips caller-supplied identity, stamps verified credentials and checks types before batching. SigNoz verifies the internal credential, mode, identity and typed envelope per span. A business client cannot select diagnostic storage.

### Unchanged

Django does not access the telemetry database. Worker fencing, time semantics and result policies are unchanged.

### Impact and risks

A failed probe prevents startup. Old deployments require an offline migration before service replacement. A downgrade requires reconciliation of writes and withdrawals.

### Validation

Exercise absent credentials, failed discovery, reader identity mismatch, marker readiness, scoped batches and unavailable tables.

### Implementation notes

HTTP and local and remote workers share the verified storage descriptor.
