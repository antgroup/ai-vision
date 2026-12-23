---
object_key: scheduler
topic: upgrade-probe
title: Upgrade probe
---

# Upgrade probe

## scheduler-upgrade-probe@20261221-1802

**Run the upgrade probe without joining the worker pool**

```yaml
record_id: scheduler/upgrade-probe@20261221-1802
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-12-21T18:02+08:00
decided_at: 2026-12-21T18:02+08:00
implemented_at: 2026-12-21T18:21+08:00
supersedes: []
related_records:
  - scheduler/leader-election@20260823-0234
  - scheduler/task-dispatch@20260909-1639
  - scheduler/task-recovery@20260823-0234
  - security/service-authentication@20261020-1127
  - security/ingest-credentials@20261221-1802
affected_objects:
  - http-api
canonical_doc: docs/configuration.md
```

### Background

The staged deployment must verify persistence before admitting traffic. A normal AgentLens process starts scheduling and recovery immediately.

### Decision

With `AIVISION_DIAGNOSIS_MAINTENANCE=true`, run startup storage verification and expose only the existing liveness, readiness and authenticated configuration endpoints. Do not start the runtime, recover tasks, acquire leadership, accept execution or start workers. Replace this process with a normal instance to reopen service.

### Unchanged

Probe authentication and normal worker startup behavior remain unchanged.

### Impact and risks

This process cannot fence other replicas. The upgrade controller must keep all old workers stopped throughout verification.

### Validation

Assert successful probes, hidden business and execution routes and no runtime startup.

### Implementation notes

The FastAPI factory returns the probe-only application before registering business routes.
