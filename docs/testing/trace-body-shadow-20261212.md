# Trace body storage experiment, December 12, 2026

Keep the existing online read path. The experiment below suggests a benefit for repeated range reads of some large fields. Tail latency remains inconsistent and building chunks during a request would be costly. The checkout includes local changes after AI Vision e990f532 and SigNoz bd2175aa4. The separate SigNoz checkout provides the operator command under `pkg/ingest/cmd/trace-body-check` and its guide in `pkg/ingest/TRACE_BODY_CHECK.md`.

## Workload and boundaries

The prepared local Linux arm64 container ran seekdb 1.4.0.0, SigNoz, Django and the web application with a four CPU and 6 GiB limit. Browser measurements used a host browser over loopback. W1 was enabled only in this isolated fixture. No sync ingestion rollout, external VM, OceanSeek instance or cold-cache test was involved.

The fixture contained 10 synthetic Traces, 278 Spans and 297,833,903 normalized bytes. One Trace reached exactly 128 MiB with 257 Spans. Another historical Trace held 163,601,471 normalized bytes across 13 Spans. The historical fixture was constructed in the database before offline reconciliation. The test did not send a 156 MiB ingest request.

- A growth attempt of one byte at the 128 MiB boundary and a growth attempt on the historical Trace each returned partial success with one rejection. The ordinary sibling was accepted in both cases. The two requests took 19 and 17 ms respectively. These are single observations.
- Both authenticated readers saw the same ten rows, eight with summaries and two with basic information only. A literal input search matched an ordinary sibling for each reader. The UI warned of partial coverage. Searching the two limited bodies remains unverified.
- First navigation to a visible ordinary row took 620 and 1,036 ms for the list, then 825 and 579 ms for the filtered view, one observation per reader and query. The measured sequential requests used the captured UI request and authenticated browser context. Each reader contributed 20 samples per query after two warmups. List P50/P95 was 175.054/182.112 ms. Filtered P50/P95 was 173.426/183.996 ms. The API timer ended after receiving the body, before parsing it.
- Matching the exact attributes region inside payload by byte length and SHA-256 found 148,719,055 overlapping bytes out of 297,646,430 combined column bytes. These synthetic fields include repeated filler. Logical overlap cannot predict compressed disk or object storage savings.

## Paired first-range comparison

Each field was verified end to end in three separate executions. An independent SHA-256 pins the original column across runs. Each execution discarded two warmup pairs and alternated the order of 50 measured pairs. Results below pool 150 pairs per field using nearest rank, in milliseconds. Build is the median of three split and insert timings. The read returns up to 128 KiB in these samples.

| Field and approximate size | Source P50 | Chunks P50 | Source P95 | Chunks P95 | Build |
| --- | ---: | ---: | ---: | ---: | ---: |
| attributes, 267 B | 0.139 | 0.129 | 0.297 | 0.222 | 2.577 |
| attributes, 256 KiB | 0.335 | 0.250 | 0.603 | 1.766 | 5.595 |
| attributes, 6 MiB | 1.010 | 0.335 | 2.083 | 2.638 | 136.452 |
| payload, 6 MiB | 1.029 | 0.331 | 2.275 | 1.102 | 97.126 |
| payload, 916 B | 0.128 | 0.101 | 0.255 | 0.226 | 3.854 |

Both paths run after common scope and version checks. The source uses a binary substring over the scoped row. The experimental path reads its own uncommitted writes from a one-component scratch table keyed by ordinal. It verifies each 64 KiB chunk and UTF-8 boundary. Chunk buffers are reused within a component. Separate pre-reuse measurements saw higher chunk P95 on both large samples, but source timings also varied between runs. This comparison cannot assign the change to buffer reuse alone.

The experiment never changes a service route. Build time, committed table layout, full application latency, network storage and concurrent writers must be measured separately. The standalone 8 MiB field budget belongs only to this checker. The mixed integration test verified that an oversized field, stale revision, bad field name and changed digest do not block a following valid item. Wrong-owner, deletion marker and active gate tests also passed.

## Next comparison

Replay only in a fresh synthetic environment. The storage fixture contains the 278 source rows, W1 facts and deletion metadata. The local round trip used six new tables, verified every selected column and all five pinned bodies, then removed the six tables. The fixture excludes accounts and projections. Recreate authenticated readers and rebuild projections separately for an application test. Verify the target database binding and identical payload digests before comparing engines.

Use matching resources and transport, measure committed multi-tenant reads, mixed ingestion, cold and warm execution, search coverage, timeout isolation and storage cost. Continue to report the first visible row separately from HTTP latency. Revisit a production switch only after the tail regressions are explained. See the [list capacity baseline](trace-list-capacity-20261211.md) and [filter follow-up](trace-list-filter-performance-20261212.md).
