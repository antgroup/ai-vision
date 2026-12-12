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
decision_status: superseded
implementation_status: retired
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

## diagnoser-directory@20261209-1543

**Use the category string for the diagnoser directory**

```yaml
record_id: diagnoser/directory@20261209-1543
decision_status: superseded
implementation_status: retired
proposed_at: 2026-12-09T15:43+08:00
decided_at: 2026-12-09T15:43+08:00
implemented_at: 2026-12-09T15:43+08:00
supersedes: [diagnoser/directory@20261208-1751]
related_records: []
affected_objects: [http-api]
canonical_doc: docs/diagnoser/README.md
```

### Background

The directory editor and AgentLens clients need one representation for user-selected categories.

### Decision

Creating, copying or moving a diagnoser in the editor writes its path to `spec.category` with a slash between levels. The editor supports up to eight levels of up to 80 characters each. A folder includes all descendants. Old arrays in `category_path` take precedence for existing rows and older clients. A new category write removes the old array. Other edits preserve it. The management statuses remain 调试中, 上线 and 下线. Newly created diagnosers and copies start in 调试中 by default.

### Unchanged

Ownership and execution permissions remain in force. Management status does not control execution. Frozen task snapshots and the four supported scoring codes retain their existing semantics.

### Impact and risks

There is no bulk migration. Older frontends may display a slash-separated string as a single folder. Future task snapshots map unrecognized directory names to the existing outcome dimension. They do not infer a dimension from the first folder name.

### Validation

Exercise mixed-format directory counts and subtree selection, legacy edits, copies and managed definition updates. Verify that an independent status update survives a category move.

### Implementation notes

Keep the array reader for older data and callers. Missing categories and statuses remain visible as uncategorized and unknown.

## diagnoser-directory@20261210-1120

**Preserve scoring categories when editing directories**

```yaml
record_id: diagnoser/directory@20261210-1120
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-12-10T11:20+08:00
decided_at: 2026-12-10T11:20+08:00
implemented_at: 2026-12-10T11:20+08:00
supersedes: [diagnoser/directory@20261209-1543]
related_records: []
affected_objects: [http-api]
canonical_doc: docs/diagnoser/README.md
```

### Background

Writing a folder path into the scoring category changed the dimension in subsequent task snapshots. Joining path elements with slashes also split names containing literal slashes when the copy was reopened.

### Decision

Editors write directories as ordered `category_path` arrays. Copies retain both the scoring category and the individual folder names. The service merges directory edits with the current definition under its update lock.

### Unchanged

The existing scoring fallback, management statuses, scope checks and frozen snapshots retain their semantics.

### Impact and risks

Older rows remain readable through the legacy string. A legacy client can replace a directory by explicitly changing the string without supplying an array. Sending an unchanged string preserves the stored path. Existing slash-delimited values cannot reliably identify a former scoring dimension.

### Validation

Check future snapshots after a move, copying folder names containing slashes, legacy full updates and concurrent directory and status edits. Validate both directory representations against the eight-level and 80-character limits.

### Implementation notes

The directory tree prefers the array and falls back to splitting the legacy string. No database migration is required.
