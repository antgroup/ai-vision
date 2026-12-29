# Committed Trace body comparison, December 12, 2026

Keep the existing service path. Chunking only the largest pairs with per-reader buffer reuse improved the large-field P95. Ordinary reads still saw a P99 regression in mixed bursts. The result warrants further isolation work before any release or ingestion rollout.

## Scope

This extends the [single-transaction experiment](trace-body-shadow-20261212.md) on local changes after AI Vision e990f532 and SigNoz bd2175aa4. The Linux arm64 container ran seekdb 1.4.0.0 with four CPUs and 6 GiB. Its internal Docker network had no published ports. There was no external VM or OceanSeek measurement. The test reused the prior synthetic fixture with SHA-256 `f06006614dcf7829b9885168487f912a8b09227f36304915189db7dcfee261a0`.

The fixture has 10 Traces and 278 Spans, including the 128 MiB boundary and a 156.02 MiB historical Trace. The probe builds two field references per Span. It stores the attributes as a window into payload only when both boundary fragments match the mapper format and the exact candidate bytes have the same SHA-256 as the source column. Unknown layouts keep separate values. No fields are shared across Spans or owners.

The average or maximum Trace size alone cannot pick the layout. The 128 MiB Trace contains many smaller Spans. The historical row set has 13 large pairs. The 1 MiB threshold was selected to separate these specific cases. It is an experimental pivot, not a capacity policy.

| Strategy | Stored field references | Block data | Retained direct bytes | Overlap removed from the two-column model |
| --- | ---: | ---: | ---: | ---: |
| Original columns | 0 | 0 | 297,646,430 | 0 |
| All pairs | 556 | 148,927,375 | 0 | 148,719,055 |
| Pairs with either field at least 1 MiB | 26 | 81,801,223 | 134,053,718 | 81,791,489 |

The test keeps all source rows and adds temporary experiment tables. These counts exclude keys, digests, metadata, indexes, compression, redo and replicas. They cannot establish actual disk savings.

## Isolation and fidelity

Each Span commits independently. Verification opens a new database pool, checks the owner scope, current W1 revision, normalized length and deletion state, and matches the entire descriptor while looking up blocks. A checksum covers each 64 KiB block. Whole-field SHA-256 is checked after reassembly, including UTF-8 boundaries. All 556 fields matched their source bytes. Five representative fields also had independently frozen digests. The probe still uses in-memory references and the original rows for validation. Restart recovery, concurrent mutation, compaction and replacing the source remain untested.

The regression suite covers interrupted publication, changed mapper layouts, wrong owner, stale ledger, deletion markers, corrupt blocks and redirected references. A corrupt shared block invalidates both dependent fields in that Span. The unrelated Span remains readable. Separate regressions exercise the 8 MiB experimental field budget, stale selections and mixed successes.

## Concurrent first-range results

Each mode ran 1,125 synchronized waves over three process launches. Five rounds per launch rotate the mode order, excluding three warmups per mode and round. The control launches two ordinary reads. Mixed waves launch the same reads and two first-range reads of different approximately 6 MiB fields. Each operation starts at the same barrier and includes connection acquisition, transactional scope checks, up to 128 KiB of data, validation and transaction end. The next wave waits for all operations. Latencies use nearest rank over individual samples in milliseconds.

| Mixed strategy | Ordinary P95 | Ordinary P99 | Large P95 | Wave P95 | Go heap allocation per wave |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordinary only | 1.411 | 2.914 | — | 1.461 | 44,652 B |
| Original columns | 2.698 | 3.933 | 3.883 | 4.334 | 350,418 B |
| Chunked large pairs | 3.802 | 5.612 | 4.771 | 5.498 | 697,367 B |
| One large read at a time | 2.678 | 5.680 | 5.682 | 6.917 | 697,434 B |
| Reuse buffers per large-field reader | 2.709 | 5.577 | 3.429 | 4.046 | 368,725 B |

Allocation deltas cover the Go test process after warmup, including harness activity. Buffer reuse is scoped to a single field and a single serial worker. The output is separately owned. Serialization waits before acquiring a database connection and includes the wait in the reported timing. The higher ordinary P99 rules out a claim that large reads are cost-free to neighbors.

Separate alternating first-page samples compare raw and candidate within a process. The selective variant reads ordinary fields from the original column on both sides. Those pairs are a noise control. Mixed-worker pairs synchronize startup only. Use the synchronized waves above for interference, not the alternating timings. Neither measurement is a browser load test.

## Candidate search

An offline stream parser accepts only the fixture's flat string maps. It caps decoded keys and selected values at 64 KiB each. Unknown formats, duplicate target keys, invalid strings or missing evidence must remain unconfirmed. Seven assertions check literal input and output candidates, deduplication by Trace, normal neighbors and rejection of filler-only matches. In particular, 13 matching Spans of one historical Trace and one ordinary match produced two distinct candidates.

The online search contract additionally needs effective values across updates, root fallback, reader authorization, projection generation, revision consistency and source provenance. Do not mark coverage complete based on these candidates.

## Reproduction and next decision

Use the SigNoz ingest package tests and the matching local evidence bundle. The replay requires the isolated frozen fixture and explicit `AIV_BODY_REPLAY_DIR` and `SIGNOZ_TEST_OCEANBASE_DSN` settings. `TestFrozenPackedReplay` selects large pairs by default. Set `AIV_BODY_PACK_ALL=1` for the all-pairs comparison or `AIV_BODY_BURSTS=1` alone for synchronized waves. See the bundle's reproduction guide for the pinned input and scripts.

Before any rollout, compare concurrent writes with a bounded pool reserved for ordinary reads, measure cold and warm P99 and verify process restart, source mutation, deletion cleanup and authorization against a durable manifest. Repeat with an equivalent transport and resources on the second engine. Keep application first-usable timing and search correctness separate.
