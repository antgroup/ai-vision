# Trace retry isolation and exact receipt storage on OceanSeek, 28 December 2026

**Keep rollout unchanged.** On the [Stage 24](trace-retry-and-diagnosis-oceanseek-20261228.md) rebuilt cohort, delayed deliveries had previously held all four sending workers. With the new [Collector scheduler](../../antcollector/README.md#optional-nonblocking-retry-scheduling), 2,400 of 2,400 normal requests completed during the two pressure windows. P99 under pressure fell from 63.11 s to 310.07 ms. The elevated quiet tail and the synchronous eight-slot reserve require further testing. These observations do not establish equivalence at saturation, under multiple gateways or over a full retention cycle.

## Reproduction

Use the same dedicated Linux VM with OceanSeek 4.6.3.1, a 1 CPU / 4 GiB tenant and fresh disposable prefixes. The pinned synthetic W1 table contains 16,380 identities. Confirm source attributes, timestamps and payloads by joining the written rows to the original Trace and Span IDs. Verify both revision counters stay at one and exactly one successful response per record has no partial rejection. The original Stage 21 database was not available. The 93-table rebuild inventory and verification summary must match before and after the experiment.

Use the actual bounded Collector exporter with the matching SigNoz HTTP handler over loopback. Configure four consumers, 10,000 queue slots, uncompressed OTLP protobuf and deterministic 1 s initial backoff doubling to 8 s with a five-minute retry budget. These are controlled test timings. Enable the existing W1 and Trace retry profiles on both sides. For the candidate, additionally set `SIGNOZ_AIVISION_TRACE_RETRY_ISOLATION_ENABLED=true` on the gateway and `SIGNOZ_AIVISION_TRACE_RECEIPT_PACK_ENABLED=true` on the receiver. The W1 queue caps active sends at two to match the receiver, including at most one retry. The receiver retains the 100 ms admission deadline.

Use 24 separate warmup requests per arm. Replay four one-minute windows in quiet, pressure, pressure, quiet order with 20 scheduled normal requests per second. Prepare a deletion fence in every window. In pressure windows add eight blocked IDs to the first request, then add one every two seconds. Cancel the fence at 60 seconds and drain the remaining deliveries. Pack the candidate's completed receipts between windows. All four input hashes match across versions. Each implementation ultimately wrote 4,970 records including warmups and blocked records.

## Normal Trace results

| Profile | On time / sent | On time per second | P99 ms | Normal retries | Blocked retry responses |
|---|---:|---:|---:|---:|---:|
| Stage 24 quiet | 2,400/2,400 | 20.00 | 62.992 | 0 | 0 |
| Stage 24 pressure | 0/2,400 | 0.00 | 63,106.964 | 0 | 82 |
| Stage 25 quiet | 2,400/2,400 | 20.00 | 719.996 | 0 | 0 |
| Stage 25 pressure | 2,400/2,400 | 20.00 | 310.067 | 0 | 528 |
| Stage 25 continuous pressure and packing | 3,600/3,600 | 20.00 | 60.373 | 0 | 1,434 |
| Stage 25 eight slots, packing without retries | 1,200/1,200 | 20.00 | 66.656 | 0 | 0 |
| Stage 25 seven occupied slots of eight | 1,200/1,200 | 20.00 | 97.816 | 0 | 70 |

Per-window P99 in milliseconds, in quiet / pressure / pressure / quiet order, was 47.139 / 62666.327 / 63532.851 / 65.888 on Stage 24 and 832.473 / 271.013 / 363.680 / 34.186 on Stage 25. The first Stage 25 quiet run had 51 normal requests over 100 ms concentrated in seconds 53 through 56, with no 429. Its pooled quiet tail is elevated. No sample was removed. The difference between pressure and quiet groups cannot establish a causal latency improvement from adding retries.

The second pressure window had 51 latencies over 100 ms concentrated in seconds 43 to 46. Scheduled release to first HTTP send had a 290.634 ms P99 and the HTTP leg a 106.520 ms P99. These are independent percentiles. The database audit counters for this lab show 29 SQL calls above 50 ms during 05:50:26–29 local time. This overlaps the slow interval but does not identify a particular statement or prove the source of the spike. No ordinary request was retried. The two pressure windows generated 528 retryable responses for blocked records versus 82 before isolation. Budget for that extra work.

Measure from scheduled release to the successful OTLP response, including queueing, backoff and completion after the gate opens. Use nearest rank on the pooled normal observations. Count throughput only for responses received before that window ends. The offered rate bounds the reported throughput. A zero in the Stage 24 pressure row means all normal responses completed after release. The first scheduler prototype recovered throughput but recorded 27 normal HTTP 429 responses and a 1,928.957 ms P99 in one window. Matching W1 admission capacity addressed that source of excess concurrency.

The additional 180-second run inserted 97 blocked records. A single maintenance loop ran every 250 ms from exporter startup through drain and moved 3,150 receipts in 751 attempts, with 0 lock timeouts or deadlocks and a slowest transaction of 37.295 ms. In the separate eight-slot run, wait for seven initial refusals and keep those requests in backoff. The last slot can borrow a worker for one synchronous attempt. The time to establish that condition is included in the first normal latency. The paired eight-slot control uses the same normal IDs and packing period. The difference in P99 was +31.160 ms. With the reserve active, scheduled release to first HTTP send alone had a 47.934 ms P99. The probe uses a single producer, so synchronous work can delay its next scheduled offer. A full budget or no free worker still returns backpressure. Accepted work stays in memory and can be lost on process failure.

## Storage accounting

For each of 16,380 W1 records, reconstruct the original normalized fingerprint and compare it with the stored one. Add three synthetic name changes per record. Feed the same 65,520 distinct versions into the V1 and V2 receipt paths. Neither layout stores Trace content. V2 moves at most 128 versions per transaction, checks exact page bytes before deleting hot keys, and retains the full fingerprint. Validate the offline command in two consecutive four-bucket runs, then complete the remaining buckets. The final build matches the first physical-measurement build byte for byte across all 65,520 V1 rows and 1,141 V2 rows. Both stores recognized all 65,520 versions. Separate HTTP replay tests verify legacy Spans, W1 and logs retain the replacement at revision two. Two concurrent packers compete with a stale delivery. Truncating the affected page in a disposable fixture yields HTTP 503 with retry guidance. Repairing it restores replay suppression.

| Receipt measurement | V1 | V2 |
|---|---:|---:|
| Rows after packing, including fixed roots | 65,520 | 1,141 |
| Logical column bytes | 2,162,160 | 2,074,083 |
| Initial MINI bytes | 2,800,535 | 6,010,665 |
| MAJOR bytes | 2,387,231 | 2,093,060 |
| Visible SSTable bytes immediately after merge | 5,187,766 | 8,103,725 |
| Visible SSTable bytes at final observation | 5,187,766 | 8,103,725 |

Read tenant-local tablet mappings through `DBA_OB_TABLE_LOCATIONS` and sizes through `V$OB_SHARED_SSTABLES` for each exact tenant, log stream and tablet. Confirm the same completed major freeze, stable samples, no uncommitted data and per-table merge row counts. The 12.3% reduction applies to the compacted MAJOR layer. Inserts, page updates and hot-key removals inflate transient space. Visible sizes include retained versions. They cannot measure reclaimed capacity or billed object storage. Do not schedule a tenant freeze as part of normal maintenance.

## Release gates

- Keep both new flags off outside disposable trials. V2 requires a new exclusive prefix. Stop the maintenance job to pause packing. Keep the compatible reader and writer on any prefix that has V2 pages. Do not downgrade the table or expire fingerprints.
- Verify enough space for overlapping generations, the time until old files disappear, multiple full merge cycles and a larger version history. Version count still grows. A production conversion needs a separately verified backfill and cutover.
- Repeat at higher rates and with multiple exporters, other replica counts, mixed query traffic and receiver restarts. A shared receiver can still return 429. Hard saturation can return HTTP 503 or gRPC Unavailable. An upstream retry of a partially admitted batch can resend accepted records. Preserve normalized identities and both sides' retry settings.
- The VM comparison exercises the real exporter and ingest handler with an isolated database. Full gateway startup and backpressure were tested locally. This run did not benchmark production network transport, UI reads, object-store billing or application-wide peak throughput.
