# OceanSeek tenant quotas and Trace isolation, 19–20 December 2026

**Keep the trial off by default.** This follows [the Stage 20 execution study](trace-execution-oceanseek-20261219.md). The comparison uses Linux amd64, OceanSeek 4.6.3.1 and the retained synthetic workload. A is the exact Stage 20 test executable in mode 3. B is the Stage 21 build in mode 4. Both use the dated body reader. All comparisons below run from A to B. Latencies are milliseconds.

Oversized-field rejection used one query instead of two. All 576 B attempts in the matrix returned the expected 413. Both projectors kept up with the full rate without retries in B. The 4 CPU sample improved all four main P99s in aggregate, but the first-page and W1 gains reversed in the second pair. At 2 CPUs, full detail and search regressed. At 1 CPU, literal search rose from 28.36 to 34.62 ms. A single fixed workload supplies no basis to prescribe 4 CPUs across deployments.

## What changed

- Opt in only with `SIGNOZ_AIVISION_TRACE_ADMISSION_TRIAL=4` on the native SQL backend. Restore `3` to repeat Stage 20, or unset to exit the trial, then restart the trial process. The setting leaves deployment, W1 enrollment, synchronous ingestion and projector discovery unchanged.
- A single scoped Span lookup uses all request predicates including binary identity checks. A single statement classifies size and returns the heavy fields only for direct reads. An oversized row yields HTTP 413. The large but permitted path repeats the scope and size checks in its read snapshot before reading any body. A blocked 413 writer releases the query permit before writing. Multi-Span, unscoped and full-detail routes keep their own semantics.
- Projection admission checks for queued foreground work before acquiring a read permit or starting a write. Handoffs of 1, 2 and 4 ms share the existing 500 ms deadline. When statistics are ready, probe the ordered source prefix with the same exclusions, cursor and lookahead. Only source flags that prove the entire prefix pending can bypass the joins. A clean or ambiguous row requires full reconciliation from the original cursor in the same transaction. No state is cached across transactions.
- The same USER tenant ran sequentially at fixed minimum and maximum quotas of 1, 2 and 4 CPUs. The observer and container both had a ceiling of 5 CPUs, with one CPU assigned to the system tenant and 4 GiB available to USER. The measured CPU is a scheduling quota. Physical affinity, concurrent noisy tenants and hard SQL group isolation were outside the experiment.

## Matched load

Each CPU level uses two 96-second pairs, AB then BA, in the order 1, 2, 4, 4, 2, 1. The second pair changes historical block offset and projection spaces for both builds. Each version contributes 192 seconds per CPU. The two eight-second pilots and the original-cap control are excluded from the main matrix.

Per second, offer four 20-row first pages, four single-Span reads, three literal searches, one oversized Span field, one full two-Span detail above 8 MiB, four new W1 writes, and 32 historical reads of 1 MiB each. Two real managed projectors each start 1.5 batches per second with eight Traces per batch. The workers share foreground admission and use loopback HTTP. The harness controls target selection, pacing and 429 retries. The foreground and ingest handlers run in process. All paths use the real database.

The 54 foreground rows, 384 original source IDs, 12 space copies and historical block set were retained. The same contents are reused across quotas. Source revisions are advanced between windows. W1 inserts use fresh keys of the same shape, so the ledger grows. The final three ledgers reconcile at 16,380 rows each from 10,940 before the pilots. Seven response digests, including page two and a miss, match the previous run. Both versions see empty dirty queues from the start cursor across all 12 spaces after the matrix and after the control. All 4,608 statistics receipts match their projections.

## Main measurements

End-to-end P99, with no averaging of percentiles.

| Tenant CPU | First page | Full detail | W1 | Projection batch | Small detail | Literal search | History block |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 28.22 → 27.74 | 128.94 → 128.83 | 25.19 → 26.00 | 391.56 → 354.65 | 2.80 → 3.11 | 28.36 → 34.62 | 27.15 → 26.34 |
| 2 | 29.98 → 30.91 | 140.17 → 149.17 | 54.92 → 41.19 | 448.01 → 409.21 | 4.32 → 6.78 | 30.77 → 33.92 | 30.89 → 30.31 |
| 4 | 28.04 → 27.51 | 134.46 → 127.55 | 26.41 → 23.94 | 381.41 → 365.26 | 5.26 → 3.24 | 29.89 → 27.13 | 26.88 → 26.97 |

Counts and container throttling. Ordinary reads combine page, small detail and literal search. Projection retries are separate from foreground HTTP 429 responses. Each version offers 4,608 publications and 6,144 MiB of historical reads per CPU.

| CPU | Ordinary OK | Full OK | W1 OK | Projected by deadline | Published | Retries | History MiB | Throttled periods |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 2112/2112 → 2112/2112 | 192/192 → 192/192 | 768/768 → 768/768 | 4608 → 4608 | 4608 → 4608 | 0 → 0 | 6144 → 6144 | 5/2044 → 0/2044 |
| 2 | 2112/2112 → 2112/2112 | 192/192 → 192/192 | 768/768 → 768/768 | 4608 → 4608 | 4608 → 4608 | 7 → 0 | 6144 → 6144 | 35/2046 → 32/2047 |
| 4 | 2112/2112 → 2112/2112 | 192/192 → 192/192 | 768/768 → 768/768 | 4608 → 4608 | 4608 → 4608 | 2 → 0 | 6144 → 6144 | 3/2048 → 3/2044 |

### Fast rejection

The limit sample uses a single 8 MiB + 1 byte field. A verified 413 requires two driver queries in A and one in B. A 429 counts as a failure and is excluded from the 413 latency distribution. No additional full-Trace size cap was introduced.

| CPU | Valid 413 | P50 | P95 | P99 | Max | Over 5 ms | Over 10 ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 192/192 → 192/192 | 2.61 → 1.21 | 3.49 → 1.38 | 5.77 → 1.57 | 8.78 → 2.38 | 3 → 0 | 0 → 0 |
| 2 | 192/192 → 192/192 | 2.56 → 1.21 | 3.31 → 1.48 | 9.65 → 3.26 | 9.87 → 8.33 | 3 → 1 | 0 → 0 |
| 4 | 192/192 → 192/192 | 2.53 → 1.23 | 3.06 → 1.51 | 3.52 → 3.19 | 33.67 → 3.97 | 1 → 0 | 1 → 0 |

After restoring the original node settings, a separate read-only test held two 413 writers at the HTTP status boundary. It used both modes of the candidate with real SQL and simulated transport backpressure. Across eight repetitions per mode, mode 3 held both reader permits. The independent small detail returned 429 in 150.30–150.39 ms. Mode 4 held zero permits and returned the expected Trace and Span with 200 in 0.51–0.92 ms. Once released, all subsequent small reads returned 200 and the permits and body leases drained.

### Database and projection work

Driver P99 includes preparation, execution, result transfer, row reads and transaction calls. It excludes application processing and admission. SQL audit records are grouped into 1 ms buckets every 16 seconds. The rolling audit can omit late or evicted statements and mixes statement preparation with execution.

| Tenant CPU | Page | Full detail | W1 | Batch | Dirty scan | Only 413 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 9.42 → 11.63 | 23.41 → 22.23 | 24.13 → 24.91 | 155.21 → 133.83 | 48.02 → 34.28 | 5.38 → 1.20 |
| 2 | 16.02 → 15.65 | 27.44 → 58.64 | 53.61 → 39.89 | 282.36 → 221.25 | 69.24 → 48.03 | 9.28 → 2.87 |
| 4 | 10.05 → 9.83 | 26.13 → 21.72 | 25.21 → 22.81 | 149.38 → 143.15 | 45.77 → 33.56 | 3.17 → 2.87 |

Projection HTTP P99, slow batch count and maximum post-window drain time. A batch includes retry backoff. Driver aggregates for batches only include successful recorded SQL attempts.

| Tenant CPU | Dirty scan | Snapshot | Publish | Batch >500 ms | Max drain |
| --- | --- | --- | --- | --- | --- |
| 1 | 155.20 → 134.65 | 54.00 → 40.70 | 224.05 → 209.38 | 1 → 0 | 0.00 → 0.00 |
| 2 | 172.26 → 147.43 | 58.00 → 46.24 | 261.92 → 249.11 | 4 → 3 | 0.00 → 0.00 |
| 4 | 154.30 → 131.55 | 51.98 → 40.08 | 218.81 → 228.08 | 0 → 0 | 0.00 → 0.00 |

The empty-sweep control used ABBA and BAAB order with 144 read-only requests per mode after recovery. Query counts were 9 → 10. HTTP P50 was 53.69 → 56.78 and P95 was 192.18 → 288.44 ms. The ABBA round had P95 of 59.25 → 99.22 ms. In BAAB, P95 was 309.93 → 301.93 ms. The additional probe was consistent while the size and direction of the tail change varied. Measure sparse, steady-state backlogs before considering a default.

In the projection-read audit group, cumulative sampled execution fell from 5.83 to 1.71 seconds at 1 CPU, 6.17 to 1.72 at 2 CPUs and 5.86 to 1.46 at 4 CPUs. This group also covers projection reads outside the dirty scan. Its P99 execution bucket fell from 14–15, 15–16 and 13–14 ms respectively to 1–2 ms at all quotas. Each interval is lower-inclusive and upper-exclusive. These are statement totals and sampled distributions, with no direct conversion to tenant CPU time.

At 2 CPUs the full-detail driver P99 went from 27.4 to 58.6 ms. Both 96-second pairs showed higher full-detail P99, including the reversed pair. The worst 16-second first-page P99 grew from 64.13 to 83.84 ms, and W1 grew from 118.32 to 131.89 ms despite lower pooled W1 P99. At 1 CPU the search wait P99 rose from 12.7 to 15.9 ms while driver P99 was close to 18 ms in both arms. The independent percentile components do not add up to a request.

## Node capacity control

Fix the tenant at 1 CPU. Compare the first AB pair with a later AB pair after restoring the original 2 CPU observer and container. Each row is one 96-second window. Throttling counts include preflight and drain. They measure periods with any container throttling. Node and container capacity changed together, and the pairs were separated in time.

| Node CPU | Mode | Throttled periods | % | FG 429 | W1 missed | First page | Full detail | W1 | Batch | Only 413 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2 | 3 | 177/1023 | 17.30 | 0 | 0 | 79.85 | 128.40 | 60.31 | 678.02 | 11.22 |
| 2 | 4 | 195/1022 | 19.08 | 0 | 0 | 87.00 | 129.01 | 64.70 | 537.45 | 1.49 |
| 5 | 3 | 0/1022 | 0.00 | 0 | 0 | 28.22 | 125.98 | 24.73 | 388.19 | 8.78 |
| 5 | 4 | 0/1022 | 0.00 | 0 | 0 | 34.10 | 128.85 | 22.96 | 360.19 | 1.49 |

With the 1 CPU tenant held constant, mode 4 first-page P99 measured 87.00 ms at the original cap and 34.10 ms in its matched 5 CPU window. W1 P99 was 64.70 and 22.96 ms respectively. The original 2 CPU cap still exposed regressions relative to mode 3 for both first page and W1. The reduced 413 P99 survived the tight cap.

A host-side sampler read cgroup counters every 25 ms for the reversed 2 CPU and 1 CPU pairs and the original-cap control. It grouped successful requests by their starting second. In the original-cap mode 4 sample, 80 of 96 seconds recorded container throttling. All six first pages above 50 ms, all 13 W1 writes above 50 ms and all six batches above 500 ms started in those seconds. Overlap is descriptive. Many requests shared the same seconds, boundary samples lagged by up to 25.30 ms, and no per-query CPU attribution was available.

Retain the early 413 release. Evaluate the projector admission change separately from the source scan. Test skipping the extra source probe for an initial empty-cursor sweep, including sparse and mixed queues with context changes. Repeat full-detail and W1 measurements with randomized timing, independent node and tenant quotas, and concurrent tenants before widening the trial.

## Verification boundary

The lab used local changes on SigNoz `bd2175aa49c6` and AI Vision `e990f5324fa6`. Test-only overlays record admission and SQL timings. A later blocked-client regression adds only test code. The package suites and focused race tests ran locally. Linux verifies the database paths, response proofs and projection equivalence, including dirty and clean fallback pages. Resource checks cover Docker, cgroup, observer capacity, unit configuration, unit allocation and tenant CPU counters before and after each window. The final readback restored the observer and container to 2 CPUs and USER to 1 CPU.

Use nearest ranks for pooled P99. With 192 full or oversized reads, P99 is the second-largest duration. A 96-sample split or a 16-second bin uses the maximum for these paths. Timed 429 responses stay in endpoint distributions. Missed offers stay in denominators and have no latency. Load windows are separate, with no claims about long-term durability, multi-node scaling, 128 MiB responses, full web deployment or a production rollout.
