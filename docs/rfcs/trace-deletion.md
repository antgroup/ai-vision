---
rfc: null
title: "Delete native traces through the public API"
kind: feature
status: draft
implementation_status: not_started
created: "2026-12-05"
decision_record: null
---

# Delete native traces through the public API

## Problem and goals

When an integrator deletes a conversation in its application, traces already sent to AI Vision can still be opened, and a Bad Case may contain a copy of the prompt. V1 lets the integrator delete explicit native Trace IDs using its existing collection credentials. A successful response means that new reads exclude the selected traces and their identifiable copies. Historical dashboard numbers may refresh later. [Issue #205](https://github.com/antgroup/ai-vision/issues/205)

## What other products provide

| Product | How a customer deletes traces | Effect and verification |
|---|---|---|
| Langfuse | The UI supports deleting one trace, a selection, or filtered results. The API accepts a single trace or `DELETE /api/public/traces` with `traceIds`. Its documented Session workflow collects the IDs and submits batches. | Observations and scores follow the trace. Dataset copies have their own lifecycle. Processing is asynchronous, usually within 15 minutes, and the customer can query again to check. Future traces in the same Session can still arrive. [Deletion guide](https://langfuse.com/docs/administration/data-deletion) · [API schema](https://github.com/langfuse/langfuse/blob/main/fern/apis/server/definition/trace.yml) |
| LangSmith | For specific traces, the documented path is `POST /api/v1/runs/delete` with up to 1,000 `trace_ids` and a `session_id`. That field identifies the **tracing project**. The UI also supports deleting a whole project. | Deletion includes feedback, aggregates and stats. The data-purging guide distinguishes visibility from physical processing, reports most deletes hardened within six hours, and recommends a follow-up query. [Manage a trace](https://docs.langchain.com/langsmith/manage-trace) · [Data purging](https://docs.langchain.com/langsmith/data-purging-compliance) |

Use the Langfuse batch request shape. AI Vision defines its own success and retry semantics. The only deletion selector in v1 is a list of native Trace IDs.

## Public contract

```http
DELETE /api/public/traces HTTP/1.1
Authorization: Basic <base64 of AgentUUID:SpaceKey>
Content-Type: application/json

{"traceIds":["11111111111111111111111111111111","22222222222222222222222222222222"]}
```

Use native Basic authentication. The secret identifies a Space and the username selects an active Agent. Deletion is disabled by default. A Space key administrator can grant it for a specific Agent on an existing key. Check the live key, grant and Agent on admission. Accept 1–1,000 entries and at most 64 KiB. Normalize nonzero 32-digit hexadecimal IDs to lowercase and deduplicate. Reject the whole request for an invalid member, selector or scope override. Apply rate and ID-volume limits per key and Space. [Public authentication](../../ai-vision/aivision-py-be/apps/core/views/langfuse_public.py) · [Space keys](../../ai-vision/aivision-py-be/apps/core/models/space_keys.py)

| Response | What the integrator can rely on |
|---|---|
| **200** with `{"message":"Trace deletion accepted"}` and `X-Request-ID` | New reads satisfy the visibility rules below. Any remaining physical cleanup is durable and retryable. Duplicates, missing IDs and IDs belonging to another owner have the same response. Repeating a batch is safe, including after a lost response. |
| **409** with `source_busy` and `Retry-After` | An admitted writer, diagnosis or another deletion has the Agent in use. This attempt recorded no deletion and made no data changes. Keep the IDs and retry the whole batch during a quiet period. |
| **503** | The service cannot confirm safe completion. Retrying the same IDs is safe. An interrupted operation may already have made progress. |
| **400**, **413**, **401**, **403**, **429** | Respectively, invalid batch, oversized body, invalid credentials, missing grant, or throttling. Throttled callers honor `Retry-After`. |

For a retiring conversation, stop reporting new turns and keep the reported IDs until deletion succeeds. If discovering IDs from a Session or paged Trace list, drain reporting and finish enumeration before deleting the first batch. A partial listing cannot establish complete membership. A different Trace ID subsequently reported for the same Session is new data. A surviving trace may independently contain earlier turns in its prompt.

## One deletion window per Agent

The server tries to take an exclusive window for the authenticated **organization, Space and Agent**. The opportunity to delete is determined where writes can still commit. The last span timestamp, a closed root span and an empty HTTP request queue cannot establish that a source is idle.

### Establish the write boundary

Use one durable gate per Agent across replicas. Enable it only for routes that preserve verified Agent identity through commit. SigNoz native writes check the gate and the scoped replay markers in the same transaction as the write. Include linked logs, direct media uploads and projection publication. Use the existing source-version checks for old projection work. Hold database locks only for short, local state changes and commits. The gateway batches telemetry and acknowledges queued work before the storage commit. A batch waiting in a queue can remain there while deletion runs. When it reaches storage, it must still pass the gate and replay checks. A response from the gateway or an SDK flush gives no proof of durability. [Gateway pipeline](../../antcollector/conf/antcollectorsignoz/gateway.yaml#L61-L105) · [Direct media upload](../../ai-vision/aivision-py-be/apps/core/views/trace_attachment.py#L88-L116)

Check the gate before queuing new traffic. For a closed Agent, return HTTP **503** with `Retry-After` through the OTLP and media proxies, or gRPC `UNAVAILABLE`. A request accepted just before the gate closes can still reach storage during deletion. Split mixed batches by trusted Agent scope before forwarding to storage. The exporter retries a blocked group independently within its existing retry budget. Measure retry exhaustion as well as window duration. Previously acknowledged buffered data can exhaust its retry budget. [Basic OTLP proxy](../../ai-vision/aivision-py-be/apps/core/views/langfuse_ingest.py#L1047-L1066)

For diagnosis, feedback, quick-run provisioning and repair, resolve the verified native source Agents before reading or copying source data. Hold admission for those Agents through the final durable publication, including terminal task statistics. A terminal task status can precede statistics publication, and SDK flush can leave evidence queued in the gateway. Enforce the source Agent and Trace checks at the final evidence sink for buffered exports. The Job's ingest credential and the evidence span's own ID identify the exporter and its record. Carry trusted source lineage separately. Recheck prepared or recovered quick-run receipts and pending index repairs before they publish IDs. Keep deletion disabled in scopes where a participating writer or legacy source cannot be verified. [Diagnosis export](../../agentlens/src/agentlens/service/ingest_exporter.py#L74-L104) · [Worker completion](../../agentlens/src/agentlens/kernel/worker/runner.py#L1146-L1165) · [Quick-run receipts](../../ai-vision/aivision-py-be/apps/core/services/diagnosis_quick_run.py) · [Index repair](../../ai-vision/aivision-py-be/apps/core/services/diagnosis_trace_index.py)

### Run and recover the deletion

1. **Admit and persist intent.** Atomically acquire the exclusive gate when there are no admitted writers or competing deletions and persist a recoverable command with the batch and resolved storage binding. If busy, return **409** without waiting for the Agent to drain. Persist the active command owner and a monotonically increasing token for gate ownership. Check the current authority at each cleanup commit, checkpoint and reopen. Before reclaiming a writer or taking over a deletion, confirm that the previous attempt has finished or that every affected store rejects its old write authority at commit. A heartbeat timeout can trigger recovery but cannot establish this condition by itself. Keep the feature disabled for paths whose commit boundary cannot be enforced.
2. **Verify ownership and prepare cleanup.** Capture affected Session IDs, verified evidence lineage and any affected persisted snapshot ranges while source rows still exist. Persist scoped replay markers and cleanup work before removing data. Audit the key ID and request ID without logging credentials, payloads or the submitted ID list. Each request ID tracks its whole batch internally. The SigNoz span key is `(org, Space, trace, span)`, and projection keys omit Agent. The first trusted write must atomically establish one owner per `(org, Space, trace)` and reject another Agent's writes, including with a different span ID or with projection tracking disabled. Erase only positively owned data. A marker for a missing or foreign ID applies only to the requesting Agent and cannot claim the shared key or invalidate another owner's snapshots. [Pinned SigNoz](../../deploy/config/release-dependencies.json) · [Schema](https://github.com/ob-labs/signoz/blob/4644aaa6cbccfc9c86ae73586ab57fd9d0816f5a/pkg/ingest/schema.go) · [Ingest transaction](https://github.com/ob-labs/signoz/blob/4644aaa6cbccfc9c86ae73586ab57fd9d0816f5a/pkg/ingest/ingest.go)
3. **Remove served content and reopen.** While writers are excluded, remove served source rows and withdraw affected copies and mixed snapshots. Complete visibility changes before releasing the gate and returning **200**. If the request times out after admission, the worker resumes from durable, idempotent checkpoints and the caller can retry the same batch. Record completion atomically with gate release. Recovery from a crash after closing the gate must find the command even if no rows were removed. A timed-out or superseded attempt cannot write or reopen after takeover.
4. **Handle replays and reclaim bytes.** After reopening, drop marked IDs at the sink and accept surviving entries. A retried derived job must check its source before publication. Keep scoped markers while replay or restore can reintroduce the data and reapply them before serving a restored store. Background cleanup can reclaim unreachable bytes and obsolete snapshots. Preserve shared media still reachable through independently authorized surviving references. Backups and prior downloads follow their own lifecycles.

## What users see after a 200

| Surface | Behavior on the next read |
|---|---|
| Trace and Session | Trace and Observation detail return the ordinary not-found response. Search, list rows and totals exclude deleted items. A surviving Session derives membership and previews from the remaining traces. Deleting its final trace removes the Session from lists and returns **404** on detail. Apply the same rule to shares, comparisons, new exports, downloads, and trace-linked logs or history, including legacy rows with error text. [Public reads](../../ai-vision/aivision-py-be/apps/core/trace_query/langfuse/native.py) · [Session aggregation](../../ai-vision/aivision-py-be/apps/core/trace_query/canonical_sessions.py) · [Share reads](../../ai-vision/aivision-py-be/apps/core/views/share.py) · [Legacy overview](../../ai-vision/aivision-py-be/apps/core/views/dashboard.py) |
| Dashboards | A previously computed summary can remain visible with its original “as of” time if it contains only numerical aggregates with safe dimensions such as time buckets. Samples, source labels, event details and drilldowns follow the content rules below. Independently reported metrics retain their own lifecycle. |
| Diagnosis and quick runs | Record the verified source organization, Space, Agent and canonical Trace ID on new diagnostic evidence and its retries. Use that lineage to remove linked Bad Cases, feedback versions and copied prompts. Withdraw access by direct URL, search, replay and attachment. Find exact selections in Django receipts (including unindexed receipts), AgentLens datasets and frozen tasks across users. Disable replay of an affected selection and remove its linked evidence. Preserve Job configuration, execution identity, status and times. Establish reliable ownership of legacy evidence before granting deletion for that scope. [Record store](../../agentlens/src/agentlens/service/diagnosis_record_store.py) · [Quick-run receipts](../../ai-vision/aivision-py-be/apps/core/models/diagnosis_quick_run.py) · [Index repair](../../ai-vision/aivision-py-be/apps/core/services/diagnosis_trace_index.py) |
| Quality Board and task detail | Retire an affected global or per-owner snapshot containing samples, labels or evidence and display “source data deleted.” If a legacy snapshot can only be associated with an affected task or window, withdraw the entire snapshot. A separable numeric-only task result may remain as a dated historical execution result. Saved Bad Cases omit skipped and passing inputs, so their count cannot reconstruct the original denominator. V1 can show a gap without introducing per-target accounting or rerunning a historical diagnosis. [Task statistics](../../agentlens/src/agentlens/service/task_stats_store.py) · [Quality reads](../../agentlens/src/agentlens/service/diagnosis_stats_service.py) · [Task detail counters](../../agentlens/src/agentlens/infra/ob/models.py) |

### Refresh dashboard results

Native dashboards normally aggregate on read. As part of the bounded SigNoz purge, remove or invalidate the affected Trace and Call contributions, summaries, and linked logs in the same storage boundary as the source change. The next successful uncached query aggregates surviving inputs through typed statistics, compact data or the bounded raw fallback. A numeric query may aggregate raw spans into a safe result. Reuse the existing page refresh flow. If retention or scan limits prevent a complete result, show an unavailable value. Persisted numerical dashboard snapshots that represent current totals may stay dated until their existing refresh path can repair them. If no such path exists, withdraw the affected snapshot and show a gap. [Trace read model](../deployment/en/trace-read-model.md#oceanbase-statistics-aggregation) · [Typed contributions](https://github.com/ob-labs/signoz/blob/4644aaa6cbccfc9c86ae73586ab57fd9d0816f5a/pkg/ingest/trace_statistics.go)

Allow stale reuse only for known aggregate query shapes with no identifying labels, examples or source links. On cache hits keep the time of the original computation, including when refresh fails. Framework event rows can carry input, output and IDs. Mixed panels and diagnosis results can contain copies too. For delete-enabled scopes, new content reads, including Space-wide views, must bypass completed caches and preexisting in-flight results unless they can prove those results are current. During refresh or on error, these views must not fall back to old content. Withdraw an affected persisted result as a unit if content and aggregates cannot be separated. [Framework queries](../../ai-vision/aivision-py-be/apps/core/query/framework.py#L227-L253) · [Dashboard cache](../../ai-vision/vfe/src/agents/lib/dashboardQueryAdapter.ts) · [Refresh rendering](../../ai-vision/vfe/src/agents/shared/hooks/useSectionQuery.ts)

## Tradeoffs and release checks

The Agent-wide window also delays unrelated writes for the **same** Agent while deletion runs. In return, cleanup operates on stable inputs, and the response can be verified with ordinary Trace and Session reads. Numerical dashboard refresh is independent of the deletion window. Already-delivered content on an open page refreshes on the next read.

Ship the coordinated native writer and recovery paths before granting deletion on a deployment. Keep committed markers effective across rollback. Validate the following on OceanBase and seekdb, including an upgrade with legacy rows:

| Scenario | Release criterion |
|---|---|
| Busy source and recovery | Hold previously acknowledged telemetry and an evidence export in queues, including a terminal diagnosis with statistics still pending. Race the gate with both, a direct attachment upload and a second delete. Verify 409 leaves the data intact, retry responses reach the proper hop, and another Agent’s entries in the same original batch can commit. Crash after gate admission and before the first removal. Resume, reject stale writers and workers, and verify late retry persists only live entries. |
| Integrator and isolation | Use real ingress and collection credentials. Exercise grant revocation, limits, absent IDs, a lost response and overlapping retries. Use colliding IDs across Agents and Spaces, including a missing-ID marker and a legacy ambiguous owner. Verify only the authorized owner's records can disappear. |
| Trace, Session and content | Delete the first trace from a two-trace Session, then the last one. Check rows, totals, previews and final 404. Warm caches and try old shares, attachments, feedback, cross-user quick runs and a late cache fill after success. Verify unreachable originals and diagnostic versions are reclaimed. |
| Dashboard and diagnosis history | Prewarm two dashboards, one with cached numbers and one with evidence, and let an old content query finish late. Delete the sole failed trace. Reopen or refresh both dashboards and Quality Board, including a failed refresh. Only the previously dated numerical summary can show the old count. Compare fresh typed, compact and raw results with survivors for a trace spanning two buckets. An unreconstructable legacy result shows a gap. |

Measure window duration on representative traces and at the batch limit before enabling v1. It determines how long other sessions on the same Agent may have to retry.
