---
object_key: trace-data-flow
title: Trace Data Flow Decision Archive
scope: Cross-component Trace admission, accepted storage, derived views, retrieval, presentation and resource-failure isolation
---

# Trace Data Flow Decision Archive

This object owns the capacity and failure-isolation contract from the collection boundary to the browser. Collector, native ingest/storage, platform queries and all Trace consumers implement coordinated parts of the same contract. AgentLens retains ownership of diagnosis-specific interpretation and task outcomes.

## Current decision index

| Topic | Target decision | Implementation |
|---|---|---|
| [layered-capacity-isolation](layered-capacity-isolation.md) | `proposed` trace-data-flow/layered-capacity-isolation@20261220-1921 | `not_started` for this complete proposal. Individual implementation evidence remains separate. |

## Related decisions and contracts

- [AgentLens Trace Retrieval archive](../../../agentlens/docs/adr/trace-retrieval/README.md): diagnostic candidate and exact-source responsibilities remain separate.
- [Implemented native query contract](../../../ai-vision/docs/traces/query-performance-contract.md).
- [Repository contribution and review requirements](../../../CONTRIBUTING.md).

## Implementation evidence

The [Stage 22 lifecycle results](../../testing/trace-derived-oceanseek-20261220.md) cover reader revocation, SQL cleanup and replay on the retained OceanSeek tenant, plus local compatibility tests. These checks leave rollout and proposal status unchanged.

The [Stage 23 isolation results](../../testing/trace-deletion-isolation-oceanseek-20261228.md) compare same-Agent reads and publications during deletion on a rebuilt OceanSeek cohort. The report separates historical evidence from the new comparison and records the remaining retry and diagnosis boundaries.

The [Stage 24 retry and diagnosis results](../../testing/trace-retry-and-diagnosis-oceanseek-20261228.md) cover the same rebuilt cohort, independent OTLP retries, transactional version receipts and scoped diagnosis admission. The isolated comparison leaves production flags unchanged.

The [Stage 25 receipt and retry results](../../testing/trace-receipts-and-retry-oceanseek-20261228.md) compare normal completion latency during sustained retries, bounded concurrent packing and transient versus compacted OceanSeek storage on the same rebuild. Both new options remain off by default.

The [Stage 26 maintenance contention results](../../testing/trace-maintenance-oceanseek-20261228.md) compare cross-host W1 writes and projection publication on the same rebuild. Batching reduced lock timeouts, but ordinary requests still faced admission failures. The rollout remains unchanged.

The [Stage 27 write concurrency results](../../testing/trace-concurrency-oceanseek-20261228.md) separate the effects of shortening the maintenance lock, executing transactions near OceanSeek and placing the real OTLP sender on a remote host. Normal confirmation latency still varies across windows. The concurrency trial remains off by default.

The [Stage 28 sender results](../../testing/trace-send-window-oceanseek-20261228.md) distinguish HTTP pipeline capacity from receiver concurrency, including fixed-delay replay, recovery under backpressure and strict confirmation deadlines. The send window is opt-in.

## Design review

The [current proposal](layered-capacity-isolation.md#1d-derived-data-lifecycle) covers withdrawal, deletion and replay of derived data. Its [optional consumers](layered-capacity-isolation.md#1e-optional-oceanseek-consumers-and-decision-gates) require separate qualification. The [previous OceanSeek proposal](layered-capacity-isolation-20261212-1929.md) is preserved with SHA-256 `3e80806e36369d7ee9173f7386602a4338595518408c91a19ee6bdf1a9283cc1`. Human decision acceptance and implementation validation remain separate.

The [OceanBase revision](layered-capacity-isolation-20261107-2203.md) preserves the previous repository file byte for byte. Its SHA-256 is `bf5c2e20cfe3b192775fc06f3e9bfc8a6cd3d65a768681c135f9fce085ab0575`, which differs from the digest in the [historical review](reviews/layered-capacity-isolation-oceanbase-20261107.md). That review cannot attest to the exact archived bytes or the new proposal.

The [research-integrated revision](layered-capacity-isolation-20261107-2148.md) and its [review](reviews/layered-capacity-isolation-research-20261107.md) remain historical. The [original complete proposal](layered-capacity-isolation-20261107-1540.md) and its [original review](reviews/layered-capacity-isolation-20261107.md) remain historical.

[November comparative gap and risk assessment](reviews/langfuse-langsmith-gap-20261107.md) distinguishes merged main, local capacity work and the revised delivery packages. The [original risk assessment](reviews/implementation-gap-and-risk-20261107.md) remains historical.

[Langfuse/LangSmith research](research/langfuse-langsmith-large-traces-20261107.md) records official sources, fixed snapshots and evidence limits; it does not establish equivalent runtime guarantees or validate the proposed numerical policy.

[OceanBase execution profile](research/oceanbase-execution-profile-20261107.md) selects transactional/indexed foundations and names optional, version-qualified storage, snapshot and resource-governance paths.
