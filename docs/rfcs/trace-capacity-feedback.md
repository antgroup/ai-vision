---
rfc: null
title: "Immutable Spans, per-Trace retries and backpressure"
kind: architecture
status: draft
implementation_status: not_started
created: "2026-12-29"
decision_record: null
---

# Immutable Spans, per-Trace retries and backpressure

**Proposed decision.** Once storage accepts a completed Span, ordinary ingestion must preserve that execution record. A Trace can grow as new Span IDs arrive. Replaying an accepted Span must have no additional effect. Treat each independently deliverable Trace as a unit of failure and bound waiting work from the collector to storage.

## Problem and goals

An Agent sends Traces A and B together. Deletion preparation temporarily blocks A. Storage commits a Span of B, but the response is lost. The sender retries both. B must remain available, consume capacity once and trigger projection work once. A must respect the deletion decision. Neither outcome requires changing a completed Span.

The earlier example used two different payloads for the same Span. It tested a compatibility risk in the [existing SigNoz upsert](https://github.com/ob-labs/signoz/blob/c4442615921c5a8e84ca1790d41193c46bcd0f88/pkg/ingest/mapper.go#L251-L261), which can overwrite the current row. A committed retry can also [advance the Trace revision](https://github.com/ob-labs/signoz/blob/c4442615921c5a8e84ca1790d41193c46bcd0f88/pkg/ingest/read_model.go#L87-L96) even when the payload is unchanged. This draft proposes a different rule for ordinary ingestion. Historical re-import has its own requirements below.

A similar dependency appears on reads when one old Trace needs more memory than a list or projection worker can use. The [existing list and Span checks](../testing/trace-isolation-20261215.md) cover selected read paths. [Issue #348](https://github.com/antgroup/ai-vision/issues/348) tracks more work on projections, dashboards and body access. This RFC asks what guarantees the **write, retry and admission paths** must provide so downstream components can rely on the accepted data.

The [layered capacity ADR](../adr/trace-data-flow/layered-capacity-isolation.md) remains proposed. The [current query contract](../../ai-vision/docs/traces/query-performance-contract.md) describes implemented behavior. The [OceanSeek experiments](../testing/trace-capacity/README.md) motivate this draft. No product default, schema, public deletion API or storage backend changes here.

## Proposal

### Preserve the first accepted Span

The [storage key](https://github.com/ob-labs/signoz/blob/c4442615921c5a8e84ca1790d41193c46bcd0f88/pkg/ingest/schema.go#L89-L90) is `(org_id, space_id, trace_id, span_id)`. Validate trusted scope, Agent ownership and deletion state **before** checking for a duplicate. Recheck at commit. A key match cannot authorize a writer or disclose another owner's data.

| Incoming record | Required outcome |
|---|---|
| New Span ID in an authorized Trace | Insert the accepted Span and its comparison evidence atomically with accounting and source revision. A parent can arrive after its children. |
| Same key and same canonical input | Acknowledge the duplicate. Keep the original value, revision and byte count. Do not write media again, increment usage or mark the projection dirty. |
| Same key and different canonical input | Preserve the original and report a terminal conflict for the incoming item. Continue independent work. Report a bounded reason without disclosing either payload. |
| Historical row whose input cannot be verified | Preserve it and surface a distinct verification failure. Never assume equality or silently replace it. Retry transient storage failures separately. |

Validate the entire bounded input before splitting. Collapse identical occurrences for persistence and account for each submitted occurrence. If one envelope contains conflicting values for a key, reject all its occurrences. Across concurrent envelopes, use an atomic insert-or-compare operation. Only the first valid commit wins. A contender must compare with the winner before reporting success. Compare existing keys before charging for growth, so an identical retry still works at the capacity limit.

The original Span is the input accepted after validation and required redaction. A Trace revision can advance for newly accepted Spans. Rebuilding search indexes, summaries or cost calculations must leave the original facts intact. Authorized deletion and privacy controls still apply.

### Separate the outcomes a caller can observe

| Situation | Proposed behavior |
|---|---|
| Invalid framing, failed authentication or an envelope that exceeds its own limit | Reject the request before any mutation. Do not try to recover individual records from an untrusted envelope. |
| Valid input, deterministic item failure | Reject just the offending item. Deliver independent work. A terminal OTLP partial success must report the actual rejected Span count. Never silently drop the item. |
| Temporary fence, overload or unknown commit outcome | Keep a retryable outcome and respect its deadline and retry guidance. Never represent an uncertain commit as permanent rejection or full success. |
| Provider cannot protect partial commits | Keep the request atomic or split it before dispatch. Either path still needs safe retries after an unknown outcome. Decline the stronger delivery mode if the provider cannot guarantee it. |
| Accepted data exceeds a read budget | Keep authorized metadata and unaffected items available. Label incomplete coverage. Exact totals and complete-evidence consumers must fail explicitly when required input is unavailable. |

Queue admission, durable commit and projection readiness are distinct states. An asynchronous gateway can acknowledge admission only. A future synchronous mode must wait for durable outcomes across all accepted items and propagate permanent rejection counts through HTTP and gRPC. Do not add selective retry semantics to a standard OTLP partial-success response. The sender needs its own delivery units or an explicitly negotiated internal protocol. For a mix of permanent and transient failures, keep a retryable response until all transient outcomes are resolved. Replaying the successes must be safe. This does not promise ordered or exactly-once delivery.

### Test a lost response without changing the Span

Assume B starts empty. Each row below is a separate delivery. The revision numbers count source changes in this example.

| Step | Expected result for B | B revision |
|---|---|---:|
| Prepare deletion of A. Deliver A and Span `s1` of B. Lose the response after B commits. | Store `s1` once. A stays fenced. | 1 |
| Restart the receiver and retry the original envelope. | Recognize `s1` as a duplicate. Only A still needs resolution. | 1 |
| Deliver a late Span `s2` of B. | Append `s2`. Keep `s1` intact. | 2 |
| Send different content under `s1`. | Reject the conflict. Both stored Spans remain unchanged. | 2 |
| Cancel preparation of A and retry the original envelope. | A can now proceed. Replaying `s1` has no effect on B. | 2 |

Fence deletion by Trace and ownership generation. Recheck before commit and projection publication, including work from stale workers. If deletion commits instead of being cancelled, check the deletion marker before admitting a stale retry. Revoke derived access before cleanup and reapply markers on restore. Define how long old deliveries can arrive and how to reject them after source expiry. A removed row alone cannot distinguish late delivery from a new key. [RFC 0004](0004-trace-deletion.md) distinguishes deletion of stored data from a request for an absent ID. A temporary reservation for a missing ID does not imply a permanent tombstone. A diagnosis that requires A+B can stay blocked while a diagnosis of B proceeds.

### Which receipts do we still need?

**Ordinary ingestion needs one durable comparison per retained identity.** Start with the accepted row or a versioned fingerprint stored alongside it. Evaluate reuse of the [W1 input digest](https://github.com/ob-labs/signoz/blob/cf2ade8844a852475583164d2983be8ebf79de6d/pkg/ingest/trace_w1_write.go#L546-L550). Compare the same canonical fields before media or display transformations, including trusted identity and execution content. Exclude transport framing, attempt numbers and transient delivery metadata. Document normalization across encodings and schema versions. If equivalence cannot be established, preserve the original.

A permanent history of submitted values would never change the decision for a retained immutable Span. An identical retry matches the retained fact. A different value conflicts even if it has been seen before. The [prototype receipts](https://github.com/ob-labs/signoz/blob/cf2ade8844a852475583164d2983be8ebf79de6d/pkg/ingest/TRACE_WRITE_ISOLATION.md#L135-L169) record digests and cannot reconstruct overwritten content. A sender can still need a durable acknowledgement. Retain a separate, time-bounded request receipt only where the caller needs the original outcome and the stored Span cannot establish it. Deletion markers must cover the replay and restore horizon independently of these receipts.

Keep legacy protection until every writer and recovery path is verified. The [existing ledger also covers logs](https://github.com/ob-labs/signoz/blob/cf2ade8844a852475583164d2983be8ebf79de6d/pkg/ingest/trace_retry.go#L15-L26), which use a different key. Evaluate that dependency separately. Do not drop tables, expire markers or disable protection on a shared deployment based on this draft.

### Handle historical re-import separately

[RFC 0005](0005-langfuse-history-migration.md#id-mapping) maps repeat imports from the same source namespace to stable destination IDs. The [current worker](../../ai-vision/aivision-py-be/apps/core/telemetry_import/worker.py#L994-L1004) stops a retry with `source_changed` when a frozen job's input changes. A [new import job](../../ai-vision/aivision-py-be/apps/core/tests/test_telemetry_import_reconciler_and_report.py#L306-L390) can encounter different source content under the same IDs.

Keep that case outside ordinary writes. An unchanged import can reuse verified data. For a changed import, require a separate authorized reconciliation decision. Preserve the original under its retention policy, record the source, job, actor and reason, and link a new revision or snapshot if approved. A retry of an older job must never move the selected revision backwards. Without that capability, report a conflict. No generic OTLP flag should grant correction rights. Decide import version selection, storage and audit retention separately before switching existing importers.

### Bound work at each layer

The values below are starting points from the proposed ADR for discussion. They use different units and need independent tests. A response limit cannot establish a storage limit.

| Boundary | Candidate limit | What to isolate |
|---|---|---|
| Intake and forwarding | 8 MiB each on wire and expanded, 4 MiB and 256 Spans per native export | Count while decoding, including unknown lengths. Pack complete records with their wrappers. |
| Accepted storage | 2 MiB canonical Span and 4 MiB normalized row, 128 MiB current normalized bytes and 100,000 Span IDs per Trace | Serialize admission under the source lock. Charge only newly accepted Span IDs. Keep existing oversized sources readable through bounded paths. |
| Projection | 128 MiB complete source, 192 MiB cumulative transfer per attempt | Defer one source revision with a reason. Continue unrelated work. Fence publication against revision changes. |
| Query | 1 MiB catalog or topology page, 128 KiB header, 2 MiB encoded content response | Load headers first and fetch exact fields on demand. Bind continuations to the actual authorized reader, scope and query or revision. |
| Browser | 8 MiB accounted per Trace, 24 MiB retained and reserved across views | Reserve before loading, check decoded bytes before parsing and cancel stale work. Keep the tree usable on a body error. |

An old 156 MiB Trace can exceed a new ingest budget. Its presence must not force the list to materialize its body. Search and summary consumers need a coverage signal when membership is unresolved. A missing projection cannot establish zero usage or a negative literal match.

### Keep retries and bulk work from filling the ordinary queue

Reserve independent capacity for first attempts, retries and bulk transactions. A waiting retry retains its byte budget, identity and deadline while releasing its worker. Apply admission limits before decoding or allocating more work. If progress stops, propagate refusal upstream within a bounded wait. Include every earlier queue when testing this guarantee.

For an ordinary arrival rate of 20 requests/s and 100 ms of propagation, two HTTP requests are already in flight before allowing for any storage time. Experiment with up to four independent HTTP exchanges while holding ordinary database concurrency at two. The receiver owns classification. Optional timing feedback from successful ordinary requests can guide dispatch. Missing or stale feedback restores conservative scheduling. On overload, reduce concurrency and honor retry delays. A per-Trace fence must not stop unrelated first attempts. A status code alone cannot distinguish a local fence from a service-wide outage.

## Alternatives and tradeoffs

* **Whole-request atomicity** keeps partial commits out of a legacy provider, but one fenced Trace can delay its siblings. A lost response after commit still requires idempotency.
* **Last arrival wins** can replace a fact after a delayed retry. Keeping a digest for every version suppresses some replays but cannot establish intent or reconstruct history. An explicit conflict preserves the fact at the cost of requiring separate correction workflows.
* **Larger queues or more database slots** can absorb bursts while increasing memory or contention. Measure time before dispatch, HTTP duration and receiver service separately.

## Impact and compatibility

This draft revises the changed-upsert assumption in the [proposed capacity ADR](../adr/trace-data-flow/layered-capacity-isolation.md). The [AI Vision](https://github.com/antgroup/ai-vision/pull/618) and [SigNoz](https://github.com/ob-labs/signoz/pull/41) prototypes still exercise replacement and optional receipt history. They do not implement the proposed immutability rules. An unprotected writer can still commit B, return a retryable error for A+B and later overwrite a value. This remains a rollout blocker.

Keep existing providers on their current protocol until both sides explicitly negotiate stronger acknowledgement semantics. Require a provider capability check and a writer inventory before cutover. Older gateways, direct writers, imports and recovery processes must not bypass conflict checks. Keep incompatible writers isolated. Rehearse rollback without reopening unconditional updates. Do not infer durable delivery from a queue ACK or from splitting in one exporter.

Test shared collector pipelines explicitly. In the prototype, enabling bounded writes can bypass Trace batching and change compression for other OTLP/HTTP Trace exporters in the process. Scope that behavior before rollout. Validate HTTP and gRPC, older receivers, custom queues, multiple exporters and unchanged log and metric routes. A packed receipt layout requires an exclusive new namespace and a compatible reader until migration and rollback are proven.

OceanSeek is one evaluation backend. Keep online metadata and revision checks transactional. Evaluate selective body blocks and time-based placement against ordinary reads under contention. Test database-local writes and revalidate the maintenance generation under lock before commit. A separate namespace alone gives no CPU reservation. Logical tables, forks of redacted test data and multimodal indexes remain separate investigations. Each would need independent authorization, deletion and restore tests before serving data. This proposal requires none of them.

## Validation and implementation scope

The draft has no accepted implementation. The [experiment report and offline replay](../testing/trace-capacity/README.md) cover an earlier prototype. Separate follow-ups can proceed in this order.

| Reviewable change | Acceptance check |
|---|---|
| Immutable writes | Run the five deliveries above without a multi-version ledger on an isolated candidate. Race equal and conflicting first writes. Check values, counts, bytes, revisions, media and projection work, including a full Trace and historical rows with missing evidence. |
| Recovery and compatibility | Test deletion commit, cancellation, replay after restore, stale writers and retention expiry. Verify both old and new protocols. Repeat the legacy overwrite case with its protections on and off in a disposable environment. |
| Historical import | Retry unchanged data, detect source drift in one job and submit changed data in a new job. Check authorization, original content, audit trail and delayed retries of the old job. |
| Receipt cost | Compare the retained-row design with the existing V1 and packed V2 ledgers under the same duplicate, conflict and background load. Measure durable effects, bytes including retained versions, write amplification, throughput and P99. Require equivalent safety before claiming savings. |
| Collector delivery and admission | Mix malformed envelopes, permanent item failures, temporary fences and overload. Inspect actual OTLP responses. Check byte reservations, drain, bounded refusal and retry deadlines. |
| Projection and read compatibility with [#348](https://github.com/antgroup/ai-vision/issues/348) | Mix an oversized historical source with ordinary Traces. Check confirmed rows, partial coverage, exact searches and two authorized readers. Reject swapped cursors and stale publications. |
| Scheduling and storage qualification | Repeat short and long paths in alternating order with multiple senders and sustained background work. Report P99 including late ACKs, pending work, 429s, lock waits, confirmed throughput and total retained bytes. |

No trial should expand on the current evidence. The 100 ms case improved sharply while the 20 ms case regressed. Resolve the short-path regression and agree on the treatment of requests still in flight at cutoff before changing performance criteria.

## Open questions and related records

Track this proposal in [the delivery RFC issue](https://github.com/antgroup/ai-vision/issues/615). Related discussions cover [capacity errors](https://github.com/antgroup/ai-vision/issues/585), [outline reuse](https://github.com/antgroup/ai-vision/issues/586) and [on-demand messages](https://github.com/antgroup/ai-vision/issues/587).

1. Which canonical fields and normalization version prove equality across writers, and how should historical rows without that evidence be reconciled?
2. What replay horizon must deletion and retention controls cover? Which legacy or log paths still need a separate ledger?
3. Should steady throughput and a bounded drain supplement the fixed cutoff? Which ordinary P99 tolerance is acceptable across repeated runs?
