---
object_key: diagnoser
topic: custom-prompt-stages
title: Custom LLM prompt stages
---

# Custom LLM prompt stages

## diagnoser-custom-prompt-stages@20261208-1751

**Custom LLM prompt stages**

```yaml
record_id: diagnoser/custom-prompt-stages@20261208-1751
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-12-08T17:51+08:00
decided_at: 2026-12-08T17:51+08:00
implemented_at: 2026-12-08T17:51+08:00
supersedes: []
related_records: []
affected_objects: [llm-judge, executor, task, http-api]
canonical_doc: docs/diagnoser/README.md
```

### Background

Custom diagnostics need separate reviewer instructions and trace material. Operators can request a cause for findings after the model has returned the metric verdicts.

### Decision

Use system_prompt for optional reviewer instructions and prompt for the user template. Append the platform metric output protocol to the system message. With classification_enabled, send one additional text request for the bad metrics to the same connection using classification_user_prompt and optional classification_system_prompt. Share the attempt hooks and record each status, classification and classification_reason under execution.evidence.classification.metrics keyed by metric name, preserving primary metric evidence.

### Unchanged

The primary judgement determines metric outcomes. Formal runs use their frozen configuration. Trial uses the same executor and output parser.

### Impact and risks

Attribution may consume one extra request. A refused budget, invalid result or unavailable model leaves the original verdict and reason intact. Durable accounting errors retain the existing execution failure semantics. Providers differ in logprobs support.

### Validation

Use a mock HTTP transport to exercise template rendering, Good and Bad verdicts, request limits, upstream errors and exact verdict-token probability. Verify snapshot restoration and API validation.

### Implementation notes

Custom LLM snapshots using system instructions, enabled attribution or explicit logprobs use revision 1.8.0. This revision also covers user prompts with padded placeholders because trimming can change both the rendered text and whether a model request is sent. Drain affected older tasks before upgrading. New workers reject incompatible snapshots during restoration. See the [upgrade instructions](../../scheduling.md#执行快照与发布兼容).

A single-metric response can expose the observed probability when its returned token bytes exactly match the verdict. Deploy compatible workers before authoring these options.
