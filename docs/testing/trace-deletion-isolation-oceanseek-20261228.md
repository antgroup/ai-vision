# Per-Trace deletion isolation on OceanSeek, 28 December 2026

**Keep the rollout unchanged.** In the rebuilt cohort, a second Trace of the same Agent remained readable while the first Trace was prepared for deletion and while the committed command awaited finish. The target and its linked evidence stayed fenced. This exercise covers the [derived data lifecycle](../adr/trace-data-flow/layered-capacity-isolation.md#1d-derived-data-lifecycle) on an isolated Linux amd64 VM.

## Reproduction boundary

The [Stage 22 report](trace-derived-oceanseek-20261220.md) is the evidence from the previous tenant. It checked the sibling before deletion and after finish. It did not measure the same-Agent sibling inside the prepared window. The previous VM was unavailable for this run. All Stage 23 comparisons used a new installation of OceanSeek 4.6.3.1 with two observer CPUs, one USER tenant CPU and 4 GiB of USER memory.

The platform checkout used develop at `bba9a780`. The local data-plane candidate integrated the earlier work with SigNoz main at `c4442615`. The release dependency remained pinned to `a7bddc84`. Build the comparison programs from the integrated data plane before and after the scope change. Run both on isolated copies of the same inputs, verifying attributes and payloads against the source rows. Generate new test-only ownership identities for the copies. Never upgrade the historical ownership records to make them deletable.

| Input | Provenance and check |
| --- | --- |
| Historical boundary cases | Rebuilt from the retained fixture. All 10,738 field checks passed for 10 Traces, 278 Spans and 297,833,903 normalized bytes. The fixture SHA-256 was `f06006614dcf7829b9885168487f912a8b09227f36304915189db7dcfee261a0`. |
| Foreground and blocks | The 54 raw Span input digest matched the archive. The two 2,304 MiB layouts matched the archived daily counts and stored digest summaries. The summary check does not recompute every block from the physical storage. |
| W1 | 16,380 unique Traces with one accepted Span and 13,228 normalized bytes each. The original random inputs were unavailable. Fixed IDs, probe data and timestamps make this reconstruction repeatable. |
| Background projections | 384 sources and 12 Spaces with 384 projections each. Native publication with synthetic envelopes verified all 4,608 revisions and statistics receipts with zero dirty rows. This run did not replay the historical Python worker. |

The before and after snapshots matched across the rebuilt input digests, coverage, projection receipts, historical summaries and inventory of 93 tables. The archived inventory had 87 tables. Checks on the new database measure behavior under reconstruction. They cannot establish an in-place upgrade or historical performance.

## What changed

The Agent row still serializes command transitions. For scoped operations the active request identifies a bounded, canonical set of up to 1,000 Trace IDs in the same organization, Space and Agent. Use all requested IDs, including those missing at begin. Only looking at resolved sources would allow a racing insert to invalidate the selection. Reads use the same snapshot. Writers check the command under the existing locks before taking sorted Trace locks. A missing or malformed command keeps access closed. No new table, backfill or deployment switch is required.

The checks cover W1 writes and rejection counters, legacy writes, projection admission, original fallback, body reads, queued publications and source references on diagnostic evidence. The Collector probes authenticated Trace IDs with a shared timeout. The storage transaction makes the authoritative decision. An older unscoped caller still encounters the conservative gate.

| Assertion | Before | After |
| --- | --- | --- |
| Sibling body reads with a 156.02 MiB deletion target | 0/2 prepared and 0/2 committed | 2/2 in each phase |
| Sibling body reads with a 13,228-byte deletion target | 0/2 prepared and 0/2 committed | 2/2 in each phase |
| Sibling source resolution and projection eligibility | 0/4 each | 4/4 each |
| Large target during prepare | 26/26 reads denied | 26/26 reads denied |
| Queued stale publication and target projection | Denied | Denied |

Each pair covers the plain and daily layouts. After deleting the large copy, the SQL check found zero raw rows, W1 entries, views or blocks for the target and one deletion marker. Before deletion the two layouts held 52 views and 2,522 blocks in total. Sibling counts remained unchanged. These assertions cover logical deletion only.

With scheduled publication both on and off, a mixed projection transaction rejected the target and published its sibling. Cancellation restored target publication. Separate cases verified rollback, stale jobs, W1 counters, cross-Agent evidence, media, ownership changes and identical IDs in another Space. The Collector probe returned 409 for the target and 200 for a disjoint or mixed envelope in the HTTP handler tests. Collector routing was tested locally, separately from the VM data-plane handlers.

The first page, next page, search hit, search miss, ordinary Span, oversized field and full large Trace produced identical SHA-256 values on both sides of the new comparison. The oversized field returned HTTP 413 and the other six returned 200. Five current responses matched the old archive. Running the recovered Stage 22 sources against the new database matched six historical responses, with the ordinary Span differing. Comparing both source versions on the new database isolated changed leaf fields to `status.message` and `source_row_revision` on the two detail paths. Revision values are local to the database.

## Limits

- A transient gate can still return HTTP 503 with a retry hint for a mixed OTLP delivery after healthy rows have committed. The retry operates on the envelope. The legacy upsert path can repeat projection work or resend older Span values. A permanently rejected item and a retryable delivery must remain distinguishable.
- An atomic multi-source resolution still fails if any required source is busy. Unscoped writer admission, AgentLens activity and deletion coordination retain their broader fences. Independent reads and publications do not imply unrestricted diagnosis concurrency.
- This is a correctness comparison. There is no P99 claim, production rollout, new synchronous ingestion trial, backup erasure proof or external object reclamation result.
