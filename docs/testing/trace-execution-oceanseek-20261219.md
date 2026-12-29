# OceanSeek execution latency under concurrent Trace projection

## Decision

Keep Stage 20 isolated. In the final paired runs, pooling both windows per build reduced P99 for the first page by 15.5%, full raw detail by 22.2%, W1 by 11.5% and an entire projection batch by 32.3%. The first pair regressed on all four measures and the reverse pair improved on all four. This is evidence of a lower pooled tail under the tested load, with substantial run-to-run variance.

Two foreground requests still hit admission limits. One first page and one oversized field received HTTP 429. Oversized-field P99 increased from 53.64 to 94.21 ms even though P95 fell from 38.42 to 3.34 ms. Both builds returned 413 for 383 of 384 attempts. Keep the fast-failure and cross-Trace isolation goal open.

## Diagnosis

The first iteration reduced SQL round trips but regressed under sustained load. A separate 53-second sample in b2 found 15.45 seconds of aggregate execution for a column check repeated during dirty scans and batch publication. It evaluated a large disjunction of metadata predicates. Under the revised trial, the two final 53-second samples per build recorded 25.87 seconds on the baseline and 0.73 seconds on the revised path. Per-batch prepare calls decreased from 63 to 21 and execution calls from 40 to 33. The dirty SELECT itself still consumed more total execution time in the revised sample.

The raw-detail handler improved even though the mixed detail SQL group's sampled execution P99 moved from the [52, 53) ms bucket to [64, 65) ms. Full-detail driver P99 fell only from 97.63 to 94.57 ms. Its per-request residual P99 fell from 144.67 to 109.47 ms. This residual includes decoding, serialization and other work outside the timed driver and admission. The improvement cannot be attributed to SQL alone.

In c2, the highest W1 driver times overlapped with slow foreground, projection and historical requests. In second 184 their respective driver maxima were 299.6 ms for W1, 189.4 ms for list and 873.4 ms for a projection request. A historical block took 201.1 ms. These timings establish co-occurrence. They do not identify a particular internal stall. The revised historical reader completed seven blocks after its scheduled window with a 102 ms drain. All blocks verified.

Before expanding the trial, correlate the shared spikes with tenant CPU scheduling and remote I/O, separate the dirty query and primary-key checks from publication work, and repeat the overload test with staggered start times. Report missed offers and field rejection latency together with successful foreground requests. No rollout or service configuration change is part of this experiment.

## Change under test

[Stage 19](trace-scheduling-oceanseek-20261219.md) reduced admission waits but left the end of the latency distribution unresolved. Keep the same budgets, number of permits, transaction boundaries and existing default. To select this experiment on the isolated SQL build, set `SIGNOZ_AIVISION_TRACE_ADMISSION_TRIAL=3` at startup. To go back to Stage 19, use `2` and restart. Unset the variable to leave the trial. The experiment uses the existing dated body reader. It does not enable W1, ingestion synchronization, projector discovery or any deployment feature.

- Only the unfiltered first metadata page combines its generated-column checks and the four independent facet queries. Each facet keeps its original grouping, scope, byte order and 500-value rejection threshold. Search, filtered and later pages keep their query path.
- On full raw details, large JSON text can use direct decoding with number preservation. Only valid UTF-8 JSON from 1 through 16 MiB with at most 4,096 commas and no Unicode escapes qualifies. The standard decoder handles everything else, including malformed or trailing data. Preview, outline and the 8 MiB single-field cutoff are unchanged. The faster decoder does not impose a new maximum on a complete Trace.
- Only W1 can combine the retained-row checks for a single unseen key. Probe raw and accounting rows separately in one statement. Only a proven-empty, newly inserted Trace can derive both timestamp bounds from the exact inserted batch. Existing and replacement cases retain the ledger query. Regular OTLP Trace and log writes keep their original probes.
- In a multi-item publication chunk, reuse prepared statements within the transaction and clear dirty flags together for successful, revision-guarded keys only. Preserve maintenance and deletion fences, per-Trace locks, scope, CAS and commit semantics. Dirty scans and batch publication read seven metadata fields for the two statistics tables and compare the required definitions in Go. Check the receipt expression and exact primary keys as before. Carry no schema result between transactions.

## Protocol and evidence

Linux amd64, OceanSeek 4.6.3.1, existing single test tenant with a 1 CPU limit and 4 GiB of memory. No resource, cache, placement, schema or rollout changes to existing services. The lab added a separate synthetic projection prefix. The staged trees are based on SigNoz `bd2175aa49c6` and AI Vision `e990f5324fa6` with local changes. Linux binaries use test-only instrumentation around admission and the SQL driver. A subsequent test fixture adjustment for the new metadata result shape did not change the measured product code.

- A 192-second window schedules four 20-row first pages, four small details, three literal searches, one oversized-field request, one full detail and four W1 writes **per second**. Check ordered page IDs, six search matches with one explicitly uncovered Trace, the expected HTTP 413 for an 8 MiB + 1 byte field and a complete two-Span response larger than 8 MiB. The same original 54 foreground rows are retained. Seven reference responses are compared byte-for-byte by digest, including page two and the search miss.
- The history reader targets 32 one-MiB blocks per second over the same 2,048-block set and validates content and order. W1 appends new random IDs and payloads of the same size distribution to the existing ledger. Each successful write is checked with a separate autocommit connection outside the timed handler. Missed write slots count against the target and have no latency observation.
- Two independent managed projectors each schedule 1.5 batches per second with eight Traces per batch. Both start together. Each cycles through six spaces with separate cursors. Each space reproduces the same 384 retained source IDs and payloads with adjusted space labels. Re-arm only the lab revisions between windows. Verify unique receipts per space, source parity and statistics revisions. The harness supplies targets, paces batches, allows limited catch-up and retries only rejected HTTP 429 requests. Include retries and backoff in batch time.
- The foreground and W1 tests exercise real Go handlers with in-memory HTTP requests. The Python projection worker uses loopback HTTP and shares admission with foreground reads. The database and historical reader are real. Outer discovery, external network, full Django web deployment, browser rendering, cold starts, large dense JSON, 128 MiB full responses, ARM64 memory use and multi-replica behavior are outside this measurement.
- Use nearest-rank percentiles of pooled samples. Timed HTTP 429 responses stay in latency and count as failures. Report successful-only tail latency separately. Per-request driver totals include prepare, execute, fetch, commit and other timed driver work. Residual time is computed per request. No subtraction of percentiles. SQL audit samples are tenant-level record groups, including statement preparation, grouped every 16 seconds into 1 ms execution buckets. Rolling retention and late records can make them incomplete. Separate 53-second samples examine expensive metadata and write statements. They are diagnostics, not request timers.

## Paired results

Two runs used the same baseline code. The first trial reduced round trips and changed the raw decoder. In the repeated trial, statistics validation moved out of the large metadata predicate, the retained-row optimization was limited to W1 and the fast decoder was bounded. The first comparison used windows a1, b1, b2, a2. The repeat used a2, c2, c1, a3. The shared baseline a2 is counted once within each comparison. The two comparisons are not statistically independent.

Both comparisons use AB then BA, with two 192-second uninterrupted windows per arm. The history offset is identical within each pair. Test-only 8-second pilots are excluded. Each arm attempts 9,216 publications over the same 4,608 space/Trace keys and reads 12,288 MiB of historical blocks. Run order, cache occupancy and system load can all affect individual tails.

| End-to-end P99 (ms) | First baseline | First trial | Repeat baseline | Revised trial | Repeat change |
|---|---:|---:|---:|---:|---:|
| First page | 142.99 | 189.08 | 151.09 | 127.72 | -15.5% |
| Full raw Trace | 338.68 | 386.02 | 356.92 | 277.86 | -22.2% |
| W1 | 165.25 | 265.87 | 201.37 | 178.24 | -11.5% |
| Complete projection batch | 1,140.79 | 1,595.36 | 1,332.62 | 902.39 | -32.3% |
| Scoped detail | 46.39 | 86.60 | 74.71 | 55.38 | -25.9% |
| Literal search | 121.88 | 224.63 | 223.11 | 152.21 | -31.8% |
| Ordinary combined | 107.81 | 187.32 | 150.26 | 111.43 | -25.8% |
| Oversized field | 19.32 | 108.38 | 53.64 | 94.21 | +75.6% |
| Historical block | 86.03 | 99.09 | 90.32 | 84.06 | -6.9% |
| Dirty scan | 348.01 | 505.71 | 354.85 | 274.63 | -22.6% |
| Batch snapshot | 174.81 | 196.09 | 183.41 | 104.20 | -43.2% |
| Batch publish | 774.72 | 1,075.75 | 858.74 | 587.08 | -31.6% |

| Repeat window | Page P99 | Raw P99 | W1 P99 | Batch P99 | Publications in window | Final publications | Projection retries |
|---|---:|---:|---:|---:|---:|---:|---:|
| a2 | 152.38 | 347.70 | 179.99 | 1,190.66 | 4608 | 4608 | 24 |
| c2 | 162.67 | 379.31 | 203.35 | 1,198.99 | 4608 | 4608 | 12 |
| c1 | 71.00 | 268.46 | 109.41 | 772.72 | 4608 | 4608 | 6 |
| a3 | 151.09 | 373.10 | 213.22 | 1,496.24 | 4608 | 4608 | 21 |

| Repeat path | Expected / offered A | Expected / offered B | A P95 | B P95 | A driver P99 | B driver P99 |
|---|---:|---:|---:|---:|---:|---:|
| First page | 1,531/1,536 | 1,535/1,536 | 61.86 | 60.74 | 100.75 | 89.07 |
| Full raw Trace | 383/384 | 384/384 | 259.79 | 163.79 | 97.63 | 94.57 |
| W1 | 1,532/1,536 | 1,536/1,536 | 83.84 | 71.43 | 199.62 | 176.93 |
| Complete projection batch | 1,152/1,152 | 1,152/1,152 | 788.60 | 498.59 | 915.38 | 652.78 |
| Scoped detail | 1,532/1,536 | 1,536/1,536 | 44.87 | 33.80 | 45.69 | 53.53 |
| Literal search | 1,150/1,152 | 1,152/1,152 | 74.74 | 66.39 | 173.59 | 113.68 |
| Ordinary combined | 4,213/4,224 | 4,223/4,224 | 59.56 | 54.21 | 99.32 | 79.06 |
| Oversized field | 383/384 | 383/384 | 38.42 | 3.34 | 39.12 | 69.71 |
| Historical block | 12,288/12,288 | 12,288/12,288 | 57.58 | 30.56 | n/a | n/a |
| Dirty scan | 1,152/1,153 | 1,152/1,153 | 289.03 | 170.88 | 297.78 | 195.15 |
| Batch snapshot | 1,152/1,152 | 1,152/1,152 | 130.77 | 62.53 | 68.50 | 53.54 |
| Batch publish | 1,152/1,196 | 1,152/1,169 | 502.86 | 349.71 | 570.31 | 400.99 |

In the repeat, foreground HTTP 429 responses changed from 13 to 2. Missed W1 slots changed from 4 to 0. Projection HTTP retries changed from 45 to 18. Both versions finished every projection inside the scheduled windows. Historical blocks completed in-window changed from 12,288 to 12,281. The batch publish row counts all HTTP attempts. Each completed batch contributes one latency sample. All timed samples use milliseconds unless otherwise specified.

| Expected results only | A P99 | B P99 | A mean queries | B mean queries |
|---|---:|---:|---:|---:|
| First page | 145.10 | 124.24 | 12.00 | 8.00 |
| Full raw Trace | 356.92 | 277.86 | 1.00 | 1.00 |
| W1 | 201.37 | 178.24 | 15.00 | 8.00 |
| Complete projection batch | 1,332.62 | 902.39 | 26.00 | 26.00 |

### Database timing

| Two 53-second samples per version | A records | B records | A execution (s) | B execution (s) | Change |
|---|---:|---:|---:|---:|---:|
| Statistics column definitions | 842 | 896 | 25.87 | 0.73 | -97.2% |
| Primary key validation | 844 | 896 | 8.05 | 6.86 | -14.8% |
| Dirty query | 422 | 448 | 3.59 | 4.21 | +17.3% |
| Projection upsert | 3374 | 2019 | 15.55 | 14.92 | -4.0% |
| Clear dirty | 3370 | 448 | 0.52 | 0.14 | -72.7% |
| Historical reads | 2249 | 2405 | 49.19 | 45.58 | -7.3% |

The server samples cover overlapping statements, including prepare records. Sums represent statement time and can overlap in wall time. They cannot establish CPU usage. Neither this comparison nor the wider audit proves that every database operation became faster. The trace-detail SQL itself is unchanged. Full-response decoding time contributes to handler latency.

### Integrity

After the last window, both builds produced the same seven response digests and each scanned all 12 targets from empty cursors with no work remaining. The original 384 source rows, 4,608 projection receipts, historical checksums and 10,940 W1 ledger rows reconciled. This includes earlier runs and pilots. Both local Go packages passed and the focused race checks passed three times.
