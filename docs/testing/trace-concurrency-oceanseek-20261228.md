# Stage 27 — OceanSeek write concurrency, 28 December 2026

**Keep rollout unchanged.** Moving the maintenance lock to commit and executing transactions close to the database reduced the duration of the global critical section. With the real sender on the other host, ordinary 429s fell from three and two to zero in both paired windows. No lock timeout was observed in the valid workload. Both candidate windows confirmed 2,399 of 2,400 ordinary requests before cutoff and P99 regressed against each paired baseline. The strict 20/s and tail-latency goals remain open. Evaluate transport, queueing and server-side delays separately before treating this as a production sizing result.

## What changed

The [Stage 26 implementation](trace-maintenance-oceanseek-20261228.md) already has the SigNoz #40 changes, the paired raw/fact insert and batched projection work. This experiment uses that workspace on SigNoz `c4442615` and AI Vision `bba9a780`. It leaves the Stage 25 Antcollector scheduler intact. The only new service option is `SIGNOZ_AIVISION_TRACE_CONCURRENCY_TRIAL=1`. Leave it unset outside this experiment. No DDL, routing or default deployment was changed.

Two independent sessions on the test tenant showed that a second locking read of the same row using `LOCK IN SHARE MODE` waited and returned 1205. An update of a different row succeeded. `FOR SHARE` returned 1064. These intentional conflicts ran separately from the load test. They rule out relying on a concurrent shared read in this setup.

- W1 and single or batch projection publishers use READ COMMITTED. Eligible writers read maintenance state without an exclusive lock, perform the work, then issue `FOR UPDATE WAIT 1` immediately before commit. The supported schema, enabled state and generation must still match. A stale generation or failed locking read aborts the chunk. Control changes still take the exclusive row. The final validation and commit remain serialized.
- With deletion enabled, filter on the Agent gate, reserve sorted destination keys and re-read the gate. Deletion preparation reserves absent IDs. Publication still checks revision and scope per Trace. Legacy and special writers, including media and evidence, retain their original lock order.
- For packed receipts the destination lock serializes W1 changes. One statement reads both hot keys and all candidate pages from a single committed snapshot, even when the packer holds a bucket root. Splitting this read could lose a key during migration. Packers and other paths retain locking reads.
- Two process-local slots are reserved for ordinary single-Span requests. One additional slot handles more than 64 KiB, multiple Spans, large expanded rows or isolated evidence and media. Unknown lengths use two separate bounded lookahead slots. Switching class must succeed before mutation without a second wait. This trial exceeds the normal two-request concurrency policy. Explicit small lengths can still occupy the two ordinary slots while a client uploads slowly. No dedicated tenant or SQL connection pool is reserved for ordinary writes.

## Fixed workload

The original VM was reclaimed. All runs used the Stage 23 rebuild on OceanSeek 4.6.3.1 with one user tenant, 1 CPU and 4 GiB. The ordered sample comprises 2,496 of 16,380 rebuilt W1 rows. Its SHA-256 over IDs, timestamps and 6,144-byte probes is `7f4aa942b24c8f6f77514809e901f66043171205e037de1b03bae2c774d896e0`. The first 96 rows supply competing work and blocked IDs. Mixed runs use the same serialized 2,408-Span input with SHA-256 `34615acd189726b375d8a3e395174584904879046870d083ad712056d4ac5eb9`. A fixed synthetic organization UUID permits the authenticated publication handler to validate its scope. Each run creates and removes a separate 24-table test prefix.

The sender uses the real [bounded OTLP HTTP exporter](../../antcollector/exporter/boundedotlphttpexporter/isolation.go) from the vendored Antcollector module. W1, selective retry and retry isolation are on for both versions. Four queue workers, 10,000 queue positions, two in-flight W1 sends, at most one active retry, uncompressed protobuf, a 10-second HTTP timeout and deterministic one-to-eight second exponential backoff with a five-minute retry budget are fixed across arms. The first submission mixes one ordinary Trace and eight targets of a prepared deletion. The sender splits by Trace. Cancel the preparation after 90 seconds. Every successful HTTP response must have zero rejected Spans. The receiver runs production handlers inside a test process. The HTTP publication adapter injects fixed test claims. No full ingress, TLS frontend, user authentication or application UI was exercised.

Each window schedules 20 ordinary writes/s for 120 seconds. A concurrent packer runs every 250 ms. Competing work uses the same Agent and disjoint IDs. Send nine remote single-Span writes, one 256-Span write at second 10, a 600-call publication at second 42, then 4, 8 and 25 projections at seconds 74, 82 and 94. The control retains packing and omits the remote competition and blocked IDs. Set up and verification use a loopback-only SSH database tunnel outside the timed workload. In the remote SQL arm the competing writer and publisher also issue SQL through that tunnel during measurement. In the HTTP arm both transactions execute in the Linux process next to OceanSeek.

The endpoint timing is scheduled release to first successful response, including sender queueing and retries, using nearest-rank P99 over all ordinary IDs. Throughput counts only successful confirmations inside the 120-second window. Per-stage quantiles cannot be summed. The previous open-loop run with 593 ordinary 429 responses bypassed the sender's concurrency cap. It is excluded from this comparison. The historical test function name `TestBench26` is retained to share the workload generator.

## Linux sender with remote competition

| Version and competing client | In window | P50 ms | P95 ms | P99 ms | Before first send P99 ms | Over 100 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 26 remote SQL | 2400 | 16.228 | 6935.582 | 8638.483 | 8581.778 | 1006 |
| 27 remote SQL, first build | 2400 | 15.433 | 213.420 | 1907.546 | 1807.657 | 166 |
| 27 HTTP, first build | 2400 | 14.837 | 24.387 | 77.440 | 1.233 | 10 |
| 27 control, first build | 2400 | 14.474 | 16.440 | 52.659 | 1.225 | 3 |
| 27 remote SQL, final | 2400 | 15.097 | 19.830 | 66.205 | 1.205 | 8 |
| 27 HTTP, final | 2400 | 15.131 | 118.623 | 732.525 | 632.639 | 127 |
| 27 control, final | 2400 | 14.594 | 59.441 | 68.558 | 1.235 | 8 |

All seven windows delivered 20/s with zero normal retries, 429 or observed lock timeouts. The first build predates the separate unknown-length lookahead. Test bodies carry known lengths. The 100 ms column is descriptive. The 100 ms admission deadline does not impose a 100 ms end-to-end SLO. No new numerical P99 tolerance was set. The HTTP tail exceeded the concurrent packing control in both rounds. The worst final HTTP delay was 873.049 ms in second 6, before the large write. Packing took 216.982 ms at second 5. Several gate reads and commit intervals exceeded 50 ms around the same time. These events warrant investigation. They do not identify the underlying source of the slowdown.

| Observation in ms | 26 remote SQL | 27 remote SQL | 27 HTTP |
| --- | ---: | ---: | ---: |
| Pre-window SQL Ping median | 55.951 | 35.844 | 36.822 |
| 256-Span write critical section | 7290.201 | 69.642 | 3.314 |
| 600-call publication critical section | 2413.739 | 42.634 | 1.724 |
| 25-Trace publication critical section | 7240.779 | 80.286 | 1.539 |
| Linux single-Span locking query P99 | 1489.236 | 1.086 | 1.576 |
| Remote single write median | 1749.479 | 1741.456 | 61.886 |
| 256-Span remote elapsed | 7447.299 | 7258.897 | 2420.383 |
| 25-Trace remote elapsed | 7388.454 | 8808.708 | 341.035 |

Each heavy task has one observation per arm. The application critical section runs from successful maintenance-lock acquisition to transaction exit including the commit round trip. The single-Span measurement includes all Linux single writes which acquired the row. This population can include retries and remote HTTP singles. The timer for acquisition includes the locking query and network. Neither measure is an engine-only lock sleep time. The first baseline's audit samples had already expired. Other audit windows also had gaps. Compare application records first. The test order was fixed and the network varied. The colocated transaction path cut the measured critical sections and remote work duration, but the two rounds do not demonstrate a stable normal P99 improvement over the optimized SQL client.

## Cross-host sender control

In both rows, the same macOS Antcollector process build submitted all ordinary and gated Traces through a loopback SSH forward to Linux, alongside the same macOS competing requests. The receiver, publisher, packer and OceanSeek ran on Linux. The paired runs keep the transaction placement fixed. Two previous attempts to spawn the macOS sender from the Go test driver ended before any sender observations. They were excluded, as was the short smoke run. A Python supervisor launched the two processes independently with the same sender digest. It verified the serialized payload before releasing it to the exporter.

| Stage | In window | Confirmed/s | 429 | Normal retries | P50 ms | P95 ms | P99 ms | Pre-send P99 ms | Post-send P99 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 26 | 2399 | 19.9917 | 3 | 3 | 87.353 | 1281.482 | 1481.735 | 1372.316 | 219.165 |
| 27 | 2399 | 19.9917 | 0 | 0 | 77.149 | 2371.747 | 2722.822 | 2622.903 | 177.158 |

The baseline's ordinary 429 responses were at indices 222, 223 and 224. Every one was retried successfully. The last planned offer was at 119.950 s. The final normal responses relative to the 120 s cutoff were +57.536 ms and +13.680 ms. Do not round a late response into the window. Both versions eventually confirmed 2,400 distinct ordinary requests and all eight targets. The targets returned 503 on 112 and 112 attempts, respectively, then each succeeded once after cancellation.

In baseline / candidate order, measured critical sections in ms were 612.553 / 3.367 for the 256-Span write, 271.675 / 1.964 for the 600-call publication and 116.524 / 1.589 for the 25-Trace publication. Both runs used a single SSH connection with multiple forwarded channels. The large request and ordinary requests share the transport. No controlled bandwidth, network jitter profile or production gateway fleet was tested. One-second tenant counters covered this pair. They cannot be used to attribute the earlier Linux sender spikes to CPU throttling.

### Separate SSH connections

Repeat on unchanged binaries with the same sender, retry settings, traffic schedule and endpoints. The sender now has a dedicated SSH connection. Competitors still share the physical network and receiver with it.

| Stage | In window | Confirmed/s | 429 | Normal retries | P50 ms | P95 ms | P99 ms | Pre-send P99 ms | Post-send P99 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 26 | 2399 | 19.9917 | 2 | 2 | 67.353 | 223.275 | 346.378 | 255.78 | 137.002 |
| 27 | 2399 | 19.9917 | 0 | 0 | 266.114 | 3200.266 | 3413.315 | 3313.52 | 218.134 |

The last ordinary confirmations relative to cutoff were +16.718 ms and +8.048 ms. The 256-Span write held the maintenance row for 423.162 and 3.442 ms. The 600-call publication took 288.205 and 107.294 ms after acquisition. In the candidate this followed a 90.375 ms validation query. A late lock can still be held through a slow commit. The comparison has one sample window per version and connection arrangement. Variation across these runs cannot establish a transport-independent P99 guarantee.

### Where the delay accumulated

At each scheduled offer, count ordinary IDs already due that had yet to reach the first HTTP attempt. The peak rose from 31 to 56 with shared transport and from 8 to 69 with separate connections. These counts include scheduling delays upstream of the queue. The candidate maxima occurred at 12.05 s and 58.75 s. Both HTTP slots were occupied for 73.454 and 93.662 seconds of the two candidate windows, respectively, counting both first attempts and retries. With two active sends, sustaining 20/s allows at most 100 ms of mean service time per ordinary attempt before retries consume any capacity. Isolate sender scheduling from network variability at fixed latency in the next test and measure receiver concurrency by traffic class.

## Correctness and remaining gates

Each valid mixed window completed four publications, all nine competing single writes and the 256-Span batch. Readback matched the raw rows, W1 facts, accepted Span total and distinct receipts at 3,298. The 2,444 W1 Trace ledger rows matched source counts. All 2,442 single-Span ledger rows retained write revision one. The final 625 statistics rows matched the expected Span IDs, revision and generation receipts and projection contexts, with zero dirty entries. Each control had 3,025 rows and distinct receipts. All 5,280 scheduled packing calls across the eleven valid windows succeeded.

Local macOS regression for the SigNoz ingest and AI Vision store packages passed 496 top-level tests and skipped 67 environment-dependent cases. Eight focused tests passed three runs under the race detector. Both packages passed go vet. Six separate Linux tests exercised OceanSeek with the trial enabled.

- `TestOceanBaseOptimisticWriteFence` held an uncommitted projection, admitted sibling writes, reserved an absent deletion target, canceled deletion, suspended the generation, rejected commit and verified rollback.
- `TestOceanBaseW1BulkIsolation` saturated the bulk slot while leaving room for a normal write. A deliberate bulk 429 left no receipt. Retrying the mixed request preserved the ordinary version.
- `TestOceanBaseW1ReceiptSnapshot` kept bucket roots locked, replayed packed history without reversing a correction and delivered a new Trace exactly once.
- `TestOceanBaseW1BatchRollbackAndReplay` exercised a fact insert failure and retry.
- `TestOceanBaseTraceDeletionWriterIsolation` checked overlapping and disjoint reservations and prevented a released writer from reactivating.
- `TestOceanBasePreparedTraceProjectionIsolation` verified a blocked target and a publishable sibling with scheduling on and off, followed by successful publication of both after cancellation.

The rebuilt inventory covered 93 tables. The ordered fingerprint matched Stage 26 and all 10,738 checked historical fields from 10 Traces and 278 Spans matched. Historical ownership remains incomplete. This verifies the retained fixtures, without establishing equivalence to the retired original database.

Before changing defaults, test sustained sender queue occupancy with less transport jitter, independent gateways, restart during publication, and conflicting same-Trace writes across old and new lock orders. Correlate each stall with the receiver, scheduler, tenant and transport on a common timeline. Observe memory and shared SQL pool saturation. Do not widen admission merely to hide queueing.
