---
object_key: task
topic: native-trace-admission
title: Native Trace admission during diagnosis
---

# Native Trace admission during diagnosis

## task-native-trace-admission@20261228-0106

**Serialize overlapping diagnosis writes and deletion without blocking independent selections.**

```yaml
record_id: task/native-trace-admission@20261228-0106
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-12-28T01:06+08:00
decided_at: 2026-12-28T01:06+08:00
implemented_at: 2026-12-28T01:07+08:00
supersedes: []
related_records:
  - task/execution-snapshot@20261103-1505
affected_objects:
  - task-runner
  - diagnosis-record
canonical_doc: docs/api.md
```

### Background

A writer for Trace B and a deletion for Trace A used to reject one another even when
the same Agent owned both independent selections. A comparison can also depend on an
earlier Trace that does not appear in the current selection.

### Decision

Use the existing Space membership lock and durable activity leases. Bind a bounded
selection to the activity in a separate table. Only complete, exact writer selections
may narrow the lock. Verify live source incarnations after joining the gate and before
using them. Include both sides of a comparison. A deletion uses the full requested
ID set confirmed by the paired SigNoz command, including IDs absent at preparation.
Allow writer and deletion in either order only when the scopes are disjoint.

### Unchanged

The platform still authorizes requests. The source of truth for ownership and
incarnations remains SigNoz. Publication checks the same transaction fences. Two
deletion commands for one Agent still serialize.

### Impact and risks

Missing tables, legacy activities, unverifiable bindings and dynamic selections
retain the original exclusion. Apply migration 015 before enabling scoped writers.
Roll back binaries first, drain active commands and writers, then remove the optional
table. A lost scope can temporarily reduce concurrency.

### Alternatives

A digest of an entire manifest cannot prove two selections disjoint. In-memory
membership cannot protect another replica or survive a worker restart.

### Validation

Exercise both admission orders, stale writer revocation, replay, concurrent workers,
comparison overlap, missing scopes, legacy schema and mismatched source identities.

### Implementation notes

The optional scope table stores only canonical Trace IDs and a binding digest.
No source content or task payload is copied. Activity cleanup removes the binding.
