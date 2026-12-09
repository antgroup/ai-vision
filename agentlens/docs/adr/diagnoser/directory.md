---
object_key: diagnoser
topic: directory
title: Directory paths and management status
---

# Directory paths and management status

## diagnoser-directory@20261208-1751

**Directory paths and management status**

```yaml
record_id: diagnoser/directory@20261208-1751
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-12-08T17:51+08:00
decided_at: 2026-12-08T17:51+08:00
implemented_at: 2026-12-08T17:51+08:00
supersedes: []
related_records: []
affected_objects: [http-api]
canonical_doc: docs/diagnoser/README.md
```

### Background

Operators organize diagnosers into product categories independently of the scoring dimensions and runtime scenarios used by existing jobs.

### Decision

A diagnoser can store one ordered category_path of one to eight nonblank names in its JSON spec. Each name is trimmed and may contain up to 80 characters. A folder selects its whole subtree. The status values are 调试中, 上线 and 下线. Creating a diagnoser in the editor or copying a rule starts it in 调试中.

### Unchanged

Jobs use their saved selections, scores and enablement settings. Ownership is enforced by the platform on every write.

### Impact and risks

Older clients may omit both fields. The directory falls back to the existing category or an uncategorized folder. A missing status is displayed as unknown.

### Validation

Check create, update, copy, scope changes and legacy reads. Exercise folder counts and combined filters in the browser.

### Implementation notes

The directory is derived from visible definitions. Category paths and status are excluded from execution snapshots.
