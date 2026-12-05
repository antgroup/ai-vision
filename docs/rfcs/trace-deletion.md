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
| **409** with `source_busy` and `Retry-After` | A write, diagnosis or another deletion has the Agent in use. This attempt made no changes. Keep the IDs and retry the whole batch during a quiet period. |
| **503** | The service cannot confirm safe completion. Retrying the same IDs is safe. An interrupted operation may already have made progress. |
| **400**, **413**, **401**, **403**, **429** | Respectively, invalid batch, oversized body, invalid credentials, missing grant, or throttling. Throttled callers honor `Retry-After`. |

For a retiring conversation, stop reporting new turns and keep the reported IDs until deletion succeeds. If discovering IDs from a Session or paged Trace list, drain reporting and finish enumeration before deleting the first batch. A partial listing cannot establish complete membership. A different Trace ID subsequently reported for the same Session is new data. A surviving trace may independently contain earlier turns in its prompt.

## One deletion window per Agent

The server tries to take an exclusive window for the authenticated **organization, Space and Agent**. The opportunity to delete is determined where writes can still commit. The last span timestamp, a closed root span and an empty HTTP request queue cannot establish that a source is idle.

1. **Admit either writes or deletion.** Native ingestion and work that can publish identifiable copies register for the Agent from admission through their last durable write. Include buffered telemetry, diagnostic execution, feedback, quick-run provisioning, projection and index repair. Work spanning several Agents must register for every source Agent whose content it can publish. Acquire the deletion window atomically only when these writers are drained. If a component cannot establish this boundary, keep deletion disabled for that scope. During the window, new uploads receive a retryable **503** with `Retry-After` and new background work waits. Other Agents continue operating. A client with a continuously busy Agent may need to pause its producers and batch IDs during a maintenance period.
2. **Record intent and verify ownership.** Persist the window and batch, resolved storage binding, scoped replay markers and cleanup work before destructive changes. Capture affected Session IDs and every statistics bucket touched by the traces, calls and linked logs while the source rows still exist. Audit the key ID and request ID without logging credentials, payloads or the submitted ID list. Each successful request ID tracks its whole batch internally, including work shared with an earlier request. The SigNoz span key is `(org, Space, trace, span)`, and projection keys also omit Agent. The first trusted write must atomically establish one owner per `(org, Space, trace)` and reject another Agent's writes, even with a different span ID or projection tracking disabled. Erase only positively owned data. A marker for a missing or foreign ID applies only to the requesting Agent and never claims the shared key. Resolve ambiguous legacy ownership before enabling deletion in that scope. [Pinned SigNoz](../../deploy/config/release-dependencies.json) · [Schema](https://github.com/ob-labs/signoz/blob/4644aaa6cbccfc9c86ae73586ab57fd9d0816f5a/pkg/ingest/schema.go) · [Ingest transaction](https://github.com/ob-labs/signoz/blob/4644aaa6cbccfc9c86ae73586ab57fd9d0816f5a/pkg/ingest/ingest.go)
3. **Remove content and reopen.** While writers are excluded, remove served source rows and withdraw affected copies and mixed snapshots as specified below. Complete content invalidation before releasing the window and returning **200**. For delete-enabled scopes, bypass caches of identifiable content unless they can reliably invalidate old entries and prevent in-flight fills from serving them again. This includes client caches and views spanning multiple Agents. A crash leaves the window closed until a worker resumes the recorded batch from its last checkpoint. A timeout alone cannot reopen it.
4. **Handle replays and remaining cleanup.** After reopening, ingestion drops marked IDs and accepts surviving entries in the same upload. A retried derived job must check its source before it can publish. Keep the scoped markers for as long as a replay or restore can reintroduce the data. Reapply them before a restored store serves traffic. Background cleanup can reclaim unreachable bytes and obsolete snapshots and retry failed store operations. Preserve shared media still reachable through independently authorized surviving references. Backups and prior downloads follow their own lifecycles. [Collector](../../antcollector/README.md) · [Media access](../../ai-vision/aivision-py-be/apps/core/views/trace_attachment.py)

## What users see after a 200

| Surface | Behavior on the next read |
|---|---|
| Trace and Session | Trace and Observation detail return the ordinary not-found response. Search, list rows and totals exclude deleted items. A surviving Session derives membership and previews from the remaining traces. Deleting its final trace removes the Session from lists and returns **404** on detail. Apply the same rule to shares, comparisons, new exports, downloads, and trace-linked logs or history, including legacy rows with error text. [Public reads](../../ai-vision/aivision-py-be/apps/core/trace_query/langfuse/native.py) · [Session aggregation](../../ai-vision/aivision-py-be/apps/core/trace_query/canonical_sessions.py) · [Share reads](../../ai-vision/aivision-py-be/apps/core/views/share.py) · [Legacy overview](../../ai-vision/aivision-py-be/apps/core/views/dashboard.py) |
| Dashboards | A numeric summary such as counts, error rate, P95, tokens or cost may show its last computed value with an “as of” time. At the next regular refresh of an affected bucket, recompute it from surviving inputs. If history is insufficient, show an unavailable value. For example, a panel may show 1 error in 3 traces until refresh, then 0 in 2. Text, user IDs, sample IDs, source-derived labels and drilldowns are content. If a stored panel mixes numbers with such evidence, withdraw the affected panel as a unit. Independently reported metrics retain their own lifecycle. [Statistics](https://github.com/ob-labs/signoz/blob/4644aaa6cbccfc9c86ae73586ab57fd9d0816f5a/pkg/ingest/trace_statistics.go) · [Dashboard cache](../../ai-vision/vfe/src/agents/lib/dashboardQueryAdapter.ts) |
| Diagnosis and quick runs | Record the verified source organization, Space, Agent and canonical Trace ID on new diagnostic evidence and its retries. Use that lineage to remove linked Bad Cases, feedback versions and copied prompts. Withdraw access by direct URL, search, replay and attachment. Find exact selections in Django receipts (including unindexed receipts), AgentLens datasets and frozen tasks across users. Disable replay of an affected selection and remove its linked evidence. Preserve Job configuration, execution identity, status and times. Establish reliable ownership of legacy evidence before granting deletion for that scope. [Record store](../../agentlens/src/agentlens/service/diagnosis_record_store.py) · [Quick-run receipts](../../ai-vision/aivision-py-be/apps/core/models/diagnosis_quick_run.py) · [Index repair](../../ai-vision/aivision-py-be/apps/core/services/diagnosis_trace_index.py) |
| Quality Board and task detail | Retire an affected global or per-owner snapshot containing samples, labels or evidence and display “source data deleted.” If a legacy snapshot can only be associated with an affected task or window, withdraw the entire snapshot. A separable numeric-only task result may remain as a dated historical execution result. Saved Bad Cases omit skipped and passing inputs, so their count cannot reconstruct the original denominator. V1 can show a gap without introducing per-target accounting or rerunning a historical diagnosis. [Task statistics](../../agentlens/src/agentlens/service/task_stats_store.py) · [Quality reads](../../agentlens/src/agentlens/service/diagnosis_stats_service.py) · [Task detail counters](../../agentlens/src/agentlens/infra/ob/models.py) |

## Tradeoffs and release checks

The Agent-wide window also delays unrelated writes for the **same** Agent while deletion runs. In return, cleanup operates on stable inputs, and the response can be verified with ordinary Trace and Session reads. Numerical dashboard refresh is independent of the deletion window. Already-delivered content on an open page refreshes on the next read.

Ship the coordinated native writer and recovery paths before granting deletion on a deployment. Keep committed markers effective across rollback. Validate the following on OceanBase and seekdb, including an upgrade with legacy rows:

| Scenario | Release criterion |
|---|---|
| Busy source and recovery | Race deletion with first ingest, buffered writes, multi-Agent diagnosis and another delete. Verify the documented retry behavior. Verify a busy batch changes nothing, another Agent can write, a crash resumes safely, and a late mixed batch restores only its live entries. |
| Integrator and isolation | Use real ingress and collection credentials. Exercise grant revocation, limits, absent IDs, a lost response and overlapping retries. Use colliding IDs across Agents and Spaces, including a missing-ID marker and a legacy ambiguous owner. Verify only the authorized owner's records can disappear. |
| Trace, Session and content | Delete the first trace from a two-trace Session, then the last one. Check rows, totals, previews and final 404. Warm caches and try old shares, attachments, feedback, cross-user quick runs and a late cache fill after success. Verify unreachable originals and diagnostic versions are reclaimed. |
| Dashboard and diagnosis history | Delete the sole failed trace. Immediately reopen a dashboard and a mixed Quality Board snapshot. Only the dated numerical summary can still show the old count. Run the normal refresh and compare every affected bucket with surviving inputs, including a trace spanning two buckets. An unreconstructable legacy result shows a gap. |

Measure window duration on representative traces and at the batch limit before enabling v1. It determines how long other sessions on the same Agent may have to retry.
