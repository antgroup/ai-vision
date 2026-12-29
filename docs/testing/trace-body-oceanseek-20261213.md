# Large Trace body reads on OceanSeek, December 13, 2026

Keep the service path and ingestion flags unchanged. On this OceanSeek instance, the best candidate combined selective chunking with buffer reuse by one serial worker per large field. It improved the first read of large fields in each run. The ordinary read P95 still exceeded the ordinary-only control. Neither a fixed production threshold nor the cost of removing source columns can be inferred from this experiment.

## Workload and scope

This extends the [committed body comparison](trace-body-committed-20261212.md) using the same synthetic fixture and the working changes on AI Vision e990f5324fa6 and SigNoz bd2175aa49c6. Replaying the same content separates layout effects from changes in data. The SHA-256 of the fixture is `f06006614dcf7829b9885168487f912a8b09227f36304915189db7dcfee261a0`.

- Linux amd64, OceanSeek v4.6.3.1, MySQL protocol over loopback TCP. The deployed SYS unit had 1 CPU and 2 GiB. The server settings were 2 CPUs and 10 GiB. A new database and a user restricted to that database owned the tests.
- Six source tables held 10 Traces, 278 Spans and 297,833,903 normalized bytes. The 128 MiB boundary Trace has many smaller Spans. A 156.02 MiB historical Trace contains 13 large pairs. This historical dataset was seeded directly. Fresh ingestion was exercised separately.
- The source attributes and payload columns total 297,646,430 bytes. The selective variant stores 26 field references and 1,261 blocks for the 13 pairs with a field of at least 1 MiB. The remaining 530 fields stay direct. This pivot is specific to the fixture. Verified overlap would remove 81,791,489 logical bytes from a two-column representation. The experiment retained every source row, so it added storage.
- The earlier Linux arm64 seekdb run had four CPUs, 6 GiB and a Unix socket. The results below compare strategies on the same OceanSeek instance. No engine ranking, physical object placement or storage cost measurement follows from those environments.

## Synchronized reads

Times in milliseconds cover the first 128 KiB or the entire field when smaller, including SQL acquisition, source ownership and revision checks, deletion checks, read, rollback and first-page digest validation. No browser or application list request was timed.

Three independent processes each rotated five modes through five positions. Each block excluded three warmups and timed 75 synchronized waves. Each mode includes 1,125 waves and 2,250 ordinary reads. Mixed modes add 2,250 large reads. The two ordinary fields are 267 B and 916 B. The two large fields are approximately 6 MiB each and belong to different Spans of the same historical Trace. Only the large fields differ between the mixed strategies.

| Mode | Ordinary P95 | Ordinary P99 | Large P95 | Large P99 | Wave P95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordinary only | 22.940 | 57.102 | — | — | 23.249 |
| Original columns | 55.538 | 193.651 | 91.729 | 779.582 | 96.060 |
| Selective blocks | 46.926 | 93.360 | 49.731 | 95.216 | 54.690 |
| Serialize large reads before acquiring SQL | 47.711 | 92.053 | 67.392 | 133.163 | 78.111 |
| Selective blocks with per-worker reuse | 28.235 | 55.113 | 31.531 | 57.264 | 33.637 |

The original large-field P95 by run was 60.636, 55.581 and 219.037 ms. Reuse measured 23.311, 33.152 and 40.142 ms. The third run accounted for all 12 original-column waves above one second. Its slowest took 26.399 seconds. Both ordinary reads in that wave took about 1.304 seconds. The ordinary-only control also had one wave above one second. Reuse had none in this sample. The run includes a period of server variability. These timings cannot identify a cause for the stalls.

Across all waves, ordinary P95 with reuse remained 5.295 ms above the ordinary-only control. The P99 comparison alone would hide this. Reuse reduced Go heap allocations from 697,297 to 368,683 bytes per wave relative to selective blocks without reuse. Allocation deltas include harness activity.

## Paired checks and preparation cost

Each layout also ran three independent processes with 900 alternating pairs per process. The first-page P95 for 300 single-reader pairs on the large attributes field was 37.448 ms on the original and 20.936 ms on selective blocks. Payload was 37.528 and 24.540 ms respectively. These include SQL checks through rollback, excluding the final page hash. Ordinary pairs in the selective comparison use the same original path on both sides.

| Successful build time in seconds | First | Second | Third |
| --- | ---: | ---: | ---: |
| All pairs | 27.852 | 60.967 | 39.554 |
| Selective pairs | 23.752 | 23.994 | 40.923 |

The table excludes verification and one failed all-pairs attempt. The SQL data load also needed recovery.

1. The initial synthetic insert at row 264 exceeded the default 10-second SQL budget. The first 263 remained. The loader checked the prefix, allowed 60 seconds for individual historical seed statements and 90 seconds for offline column digest verification. The longest observed resumed row took 18.598 seconds. No global timeout was changed. This does not measure the OTLP handler.
2. One of four all-pairs attempts hit the 20-second per-Span deadline after 550 field references had committed. Both initial scratch table drops timed out. The source retained 278 Spans. Only the two identified test tables were reclaimed before retrying with the original per-item budget. This produced three complete runs. Both other strategies completed in three attempts each. No partial run was included in the percentiles.
3. The subsequent test harness visits the remaining items after a local failure, verifies other committed items and reports the combined errors before publishing statistics. Caller cancellation still stops work. Cleanup retries are bounded and scoped to randomly named test tables.

## Fidelity and failure isolation

Every complete primary run verified all 556 fields and seven fixture-only literal candidate searches. The full source column digests matched before and after testing. The candidate parser does not establish online search coverage, effective values after updates or end-user authorization.

The Linux in-process OTLP router used real SQL. Both protobuf and JSON batches preserved valid neighbors regardless of the position of an oversize Span. A cumulative 128 MiB rejection preserved the adjacent Trace. A shrinking replacement allowed a retry. In a two-request race for the last available capacity, exactly one conflicting Span was rejected and both adjacent Traces persisted. Twelve other tests exercised body selection, historical limits, ownership, deletion, corruption, UTF-8 boundaries and literal matching.

One process committed five test manifests with ten field views. A fresh process reconstructed and hashed five pinned fields. An intentionally redirected view returned zero bytes while an unrelated field remained readable. The mutation was rolled back. The reader still needs the original rows and W1 facts. This covers a reader process restart only. A separate run injected an expired item context and a stale revision. The remaining three items committed six views and the three selected fields passed verification.

## Source verification under load

The updated selective replay separately passed 556 field and seven search assertions. A subsequent whole-table ordered digest query exceeded its 90-second session timeout (4012). That query belonged to the offline verifier. The primary benchmark reads remained separate.

The revised verifier divides the frozen keys into non-overlapping ranges within one Trace. Each range has at most 16 Spans and approximately 8 MiB of logical input, with a single wider Span read alone. Counts and per-column SHA-256 values must match. All 38 ranges covered 278 consecutive rows on their first attempt under the 10-second server default. Their client calls totaled 5.661 seconds and the longest took 0.674 seconds, excluding offline digest comparison. The cache and system state changed between attempts. These two observations do not establish a speedup ratio. Concurrently changing data would require a pinned snapshot or an equivalent revision fence.

## Background publication and reader contention

Another process applied the selective layout with buffer reuse and a tighter budget. Four operations contended for three active SQL reader slots. The shared pool allowed all three slots to serve either class. The split pool reserved two for ordinary fields and one for large fields. Active publication had a separate writer slot. This test exercised writing a new pair of body views for another Span in the same historical Trace. It did not mutate the source or exercise concurrent OTLP ingestion.

Each of four rounds rotated all four combinations with three warmups and 32 measured waves per combination. There were 128 waves per combination, including 256 reads of each class. One new pair was published per writing block. The reader process verified all 16 newly published fields after eight commits.

| Background work | Reader slots | Ordinary P95 | Ordinary P99 | Large P95 | Large P99 |
| --- | --- | ---: | ---: | ---: | ---: |
| None | Shared | 38.086 | 85.982 | 49.052 | 88.955 |
| None | Split | 47.240 | 73.942 | 67.202 | 114.451 |
| Publish | Shared | 110.626 | 201.098 | 114.276 | 213.960 |
| Publish | Split | 82.064 | 94.826 | 110.994 | 159.399 |

Timings in milliseconds include queueing. The writer sometimes finished before the readers. Of waves in the writing blocks, 112 shared and 92 split waves started within the publication window measured at the client. In that subset, ordinary P95 changed from 113.002 to 83.916 ms and large P95 changed from 114.324 to 117.378 ms. Subsets have different sizes and the amount of server work may vary. A fixed split increased ordinary P95 without background writes. This small trial does not justify a static split or a production latency guarantee.

## Reproduction and next step

Build the Linux amd64 SigNoz package tests with Go 1.25.7 and the same working sources. Use an isolated disposable database with the pinned input and the matching replay scripts. Set `AIV_BODY_REPLAY_DIR` and `SIGNOZ_TEST_OCEANBASE_DSN` privately. Run `TestFrozenPackedReplay` with defaults for the selective comparison. Set exactly one of `AIV_BODY_PACK_ALL=1`, `AIV_BODY_BURSTS=1` or `AIV_BODY_POOL_TRIAL=1` for the other comparisons. For `TestFrozenBodyRestart`, supply one fresh `AIV_RESTART_ID` consisting of r9 and 12 lowercase hex digits. Set `AIV_RESTART_PHASE` to publish, recover and isolation in separate processes. Use the included evidence manifest to identify which build ran each test.

The final source check matched. The temporary user, database and test files were removed. The existing demo still held one row and all eight OceanSeek containers reported healthy.

Next compare workload-aware admission against shared and fixed partitions with identical active writers, repeated cold and warm cycles and application-level time to first usable result. Keep the foreground limited to summaries. Require full search authorization, revision and deletion evidence before allowing any secondary source to answer online queries. Storage tier placement requires separate observations tied to these objects.
