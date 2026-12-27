---
object_key: diagnoser
topic: management-edits
title: Editing and copying custom diagnosers
---

# Editing and copying custom diagnosers

## diagnoser-management-edits@20261209-1035

**Editing and copying custom diagnosers**

```yaml
record_id: diagnoser/management-edits@20261209-1035
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-12-09T10:35+08:00
decided_at: 2026-12-09T10:35+08:00
implemented_at: 2026-12-09T10:35+08:00
supersedes: []
related_records: []
affected_objects: [http-api]
canonical_doc: docs/diagnoser/README.md
```

### Background

Multiple editors can change different fields of one diagnoser. Persisting a complete form can overwrite newer changes.

### Decision

Custom LLM and Python Rule editors may rename a diagnoser by UUID. They send only changed metadata and top-level spec keys. AgentLens merges a partial spec while holding the diagnoser row lock and validates the combined definition before saving. The existing full-spec update remains available to older clients. Concurrent edits to the same key use the last successful write.

Copying opens a prefilled create form in the source scope. Saving creates a new UUID with its own configuration. Drafts start in debugging status. AI Vision omits actor fields on diagnoser writes.

### Unchanged

Managed rules retain their dedicated copy and threshold operations. Jobs and historical snapshots retain their references.

### Impact and risks

Deploy AgentLens before the platform and frontend. Duplicate names return a conflict without changing the source.

### Validation

Exercise disjoint updates, conflicts, null model options, legacy reads, optional API actor fields and independent draft creation.

### Implementation notes

Existing actor columns store user UUIDs. Direct AgentLens callers may supply these optional fields.
