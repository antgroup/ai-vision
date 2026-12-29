# Trace queue latency and projection scheduling on OceanSeek

## Decision

Keep the scheduler opt-in. This follow-up to [the admission experiment](trace-admission-oceanseek-20261219.md) targets a user opening a small Span while another client reads a large Trace and a worker refreshes projections. Treat a fast disclosure of incomplete search coverage as part of correctness. Do not infer complete search from a successful response.

## Process-local controls

The staged SigNoz SQL handler reads `SIGNOZ_AIVISION_TRACE_ADMISSION_TRIAL` at startup. Value `1` selects the previous trial. Value `2` selects this experiment. Unset the flag and restart for the original fail-fast path. Both experiments set `SIGNOZ_AIVISION_TRACE_BODY_TRIAL=dated`. A request needs the scoped direct-read path (including agent equality and a single Span ID) for the point lookup policy. No data migration, service-wide default, ingest behavior, synchronization policy or tenant setting changes.

- All scheduled reads use the existing two query slots. Full detail and projector reads share one heavy-read permit. Each has a separate active limit of one. An active raw Trace or projection snapshot releases query capacity after its last database operation, before serialization. Each keeps its class permit until the response finishes. A slow raw client can therefore block another raw response without holding a query slot.
- With a heavy read active, list and literal reads yield for 1 ms inside the existing 150 ms admission budget. This gives simultaneous scoped clicks a chance at the other slot. The four-place interactive pending queue remains shared. There is no preemption or guaranteed priority if a search is already running. A direct lookup can still hit the ordinary admission deadline.
- A full raw download that already owns the bulk class can observe that a projector holds the heavy permit. Only in that case, its absolute admission deadline gains one more 150 ms interval. The caller's deadline still wins. The bulk class queue, ordinary details, previews, search and list keep their original admission budgets. No extra concurrent query is allowed.
- The projector's dirty scan, batch snapshot and prepared-list work share a read lane with two pending places. Single and batch publication and backfill use one active writer and one pending place. Admission on either projector lane has a 500 ms ceiling, subject to earlier request cancellation. Writers yield to active readers with steps of 1, 2, 4, 8 and 16 ms. They never acquire a shared read slot. A batch enters once, after decoding, before the first transaction. No waiting is introduced between committed chunks. Maintenance fences, scope checks, revision CAS, and per-Trace receipts remain in force. Small successful receipts use the existing bounded response handoff.
- The scheduled dirty scan checks the same four stored generated columns with one metadata query in its own transaction. It validates names, types, storage, and exact expressions independent of row order. A missing or incompatible definition preserves the original fallback. Inspection errors propagate. The proof is never cached across transactions.

This bounds local admission only. It cannot isolate database CPU, remote I/O, memory or independent processes. A large raw response still costs CPU and memory. Legacy snapshot, source-page and prepared-list publication paths have their previous admission behavior.

## Protocol

Run on the retained Linux amd64 OceanSeek 4.6.3.1 test tenant, with a shared cache and no cache flush. AI Vision and SigNoz use staged trees based on `e990f5324fa6` and `bd2175aa49c6` respectively. Both have local changes. The measurement overlay times handler admission on both builds. Total elapsed time also includes handler processing and response writing. Times outside admission include database work and application work.

Each comparison comprises four pairs of 16-second windows in AB, BA, BA, AB order. A is a fresh run of the previous admission policy. B uses the candidate. Each version receives the same 2,048 sequentially scheduled 1 MiB historical blocks, each individually verified. Each pair uses the same offset. W1 appends four synthetic records per second and checks both ledgers. Other requests start on the same schedule as the earlier live burst. Full Trace detail starts once per second. List, search, and scoped Span detail first arrive 20 ms later, at 4, 3, and 4 requests per second respectively. A separate oversized-field request runs once per second.

The 54 foreground Spans are unchanged. Foreground requests use real Go handlers with test claims and in-process response recorders. The Python ManagedProjector runs its actual projection batch method against a second handler in the same process using loopback HTTP. Both handlers share admission. Target discovery and the outer worker loop are replaced by a fixed target and paced driver. The retained synthetic writes are copied once into a separate table prefix, with the organization UUID normalized for the handler. Each window advances only those 384 test source revisions and marks them dirty. The driver schedules three batches of eight per second without catch-up, then waits up to 12 seconds. It counts bounded retries of HTTP 429 separately. Retries are a test-driver behavior. It checks unique receipts and joins published revisions back to sources. The existing ingest ledger, historical body tables and foreground records are never reset.

Percentiles use pooled nearest ranks. Ordinary reads combine the list, search and scoped detail requests. Batch time runs from the first dirty request through the publication response with millisecond-resolution starts. In-window publication uses the response completion timestamp. A window with 64 detail requests has a P99 equal to its maximum. The measured distributions describe this workload only.

## First comparison

With scheduling alone, ordinary detail admission P99 fell from 80.430 to 0.033 ms. Only 1,456 of 1,536 publications finished within their windows, compared with 1,464 for A. The longest extra drain grew from 990 to 1,929 ms. That result justified reducing the number of metadata lookups before repeating the complete comparison.

## Second comparison

Combining the four column checks with scheduling yielded 1,480 in-window publications against 1,416 on the corresponding baseline. All ordinary reads passed. One of 64 full raw requests returned 429 after 150.245 ms. The dirty scan had started 24 ms before that request and took 195.872 ms. Replaying that overlap in a regression test led to the separate deadline policy for full raw downloads only.

## Final comparison

All latency columns are in milliseconds.

| Request | A P95 | B P95 | A P99 | B P99 | A expected / total | B expected / total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Scoped detail | 44.29 | 5.98 | 59.56 | 56.17 | 256 / 256 | 256 / 256 |
| First page | 45.29 | 30.11 | 64.16 | 69.23 | 256 / 256 | 256 / 256 |
| Literal search | 49.67 | 31.77 | 119.03 | 64.69 | 192 / 192 | 192 / 192 |
| All ordinary | 45.73 | 29.73 | 63.67 | 61.37 | 704 / 704 | 704 / 704 |
| Full Trace | 172.09 | 184.28 | 193.43 | 212.97 | 64 / 64 | 64 / 64 |
| Field over 8 MiB | 3.65 | 18.93 | 49.24 | 20.46 | 64 / 64 | 64 / 64 |
| History block | 26.64 | 25.11 | 69.58 | 65.25 | 2048 / 2048 | 2048 / 2048 |
| W1 | 40.85 | 44.26 | 74.57 | 88.79 | 256 / 256 | 256 / 256 |
| Dirty scan | 115.00 | 152.26 | 165.74 | 172.00 | 192 / 192 | 192 / 192 |
| Batch snapshot | 87.75 | 91.05 | 135.79 | 103.75 | 192 / 192 | 192 / 192 |
| Batch publish | 251.90 | 254.14 | 375.43 | 348.89 | 192 / 192 | 192 / 192 |
| Projection batch | 373.90 | 362.81 | 503.70 | 518.57 | 192 / 192 | 192 / 192 |

Scoped detail admission P99 changed from 58.729 to 0.031 ms. Ordinary admission P99 changed from 51.074 to 19.471 ms. Search checked all six expected IDs in order and verified that one Trace remained explicitly unsearched. A field of 8 MiB plus one byte must return HTTP 413.

With A, 1,496 publications finished inside the windows. With B, 1,496 finished inside. Each completed 1,536 publications across the four repetitions of the same 384 distinct Traces. Maximum extra drain time was 443.6 ms with A and 385.3 ms with B. Neither run required a retry.

| Pair | A ordinary P95 | B ordinary P95 | A detail wait P99 | B detail wait P99 | A published in window | B published in window |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| AB | 42.26 | 56.17 | 45.288 | 0.027 | 376 | 368 |
| BA | 49.96 | 28.31 | 62.930 | 20.421 | 368 | 376 |
| BA | 44.29 | 27.44 | 61.424 | 0.032 | 376 | 376 |
| AB | 51.15 | 28.83 | 57.959 | 0.031 | 376 | 376 |

The full raw request rejected during the second series did not recur. Both versions returned the expected result for all ordinary requests. Scoped detail admission improved in every pair. Ordinary P95 improved in three pairs, with a regression in the first. The first page, raw downloads, W1 writes and complete projection batches had higher P99 with the candidate. The oversized-field path had higher P95. Both versions published the same number of records inside the windows. Total extra projection drain across all windows changed from 982 to 994 ms. All 2,048 historical blocks were verified on both versions, with four finishing outside the candidate's windows. Independent scans from an empty cursor on both versions found zero remaining items, with statistics and supplement support acknowledged.

The final comparison supports a reduction in admission delay. The three comparisons also show substantial run-to-run variation. These measurements do not establish higher sustained projection throughput, or a latency win from the metadata change in isolation. Before broadening the trial, trace the first-page and dirty-scan database work separately and check a longer, staggered workload with multiple active projector targets.

## Verification boundary

The two Go packages passed local tests, including focused race runs. The Linux run exercised dirty scans, batch snapshots, projection construction, transactional publication, W1, historical body reads, and handlers. It did not exercise dashboard rendering, a full Django deployment, route discovery, multi-replica contention, a cold database, ongoing schema upgrades, or a sustained production backlog. No release or rollout is implied.
