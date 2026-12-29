# OceanSeek storage and selected Trace read isolation, December 13, 2026

Keep the selected-body trial disabled by default. The tests demonstrate that slow large response writes can leave the common query budget available and that deduplication can reduce the physical size of a separate body representation. Keeping both copies increases storage. Full selected Span reads regressed in both new comparisons.

## Scope

This builds on the [range experiments](trace-body-oceanseek-20261213.md) and [selected Span service](trace-body-service-20261213.md) on local changes after AI Vision e990f5324fa6 and SigNoz bd2175aa49c6. Linux amd64, OceanSeek 4.6.3.1, loopback MySQL and a 16 MiB packet setting. The 10-Trace, 278-Span synthetic input had 297,833,903 normalized bytes across six source tables. Its SHA-256 is `f06006614dcf7829b9885168487f912a8b09227f36304915189db7dcfee261a0`. It includes a 128 MiB boundary Trace and a 156.02 MiB historical Trace. The historical seed used independent key writes. The slowest row took 20.095 s. This is offline setup.

Only the experimental switch `SIGNOZ_AIVISION_TRACE_BODY_TRIAL=1` selects the new behavior for a scoped single-Span lookup. No shared deployment settings or synchronous ingestion flags were changed. List and search continue using their existing projections. These comparisons hold the database engine fixed. The earlier arm64 seekdb deployment differed in CPU, memory and transport. There is no matched comparison establishing the incremental effect of an engine switch.

## Slow clients and isolation

Previously a large response could hold one of two shared query slots until the client accepted all bytes. Now a selected large request retains its large-body lease through the write, releasing its common query slot only when the serialized response starts writing headers or data. Deferred cleanup covers early exits. Limits remain two active large responses, reduced to one for new admissions under local publication pressure. This still allows two outstanding large responses in addition to other active queries. Memory use under sustained concurrency needs measurement.

The real SigNoz handlers used a Go HTTP recorder and a controlled pause at response write, with a real OceanSeek connection. They did not use a remote browser or simulate a slow TCP link. The following evidence covers the write phase. SQL, media handling and encoding still use shared slots. Two blocked clients on other routes, or two expensive operations before response write, can still exhaust capacity.

- Two large historical reads without prepared views held at write blocked the ordinary click with 429 on the original path. With the trial enabled, the ordinary request succeeded in 1.984 ms. A third large request received 429 in 5.839 ms. The prepared list returned three authorized rows. A literal search returned one match and one unsearched record. Both excluded two other-Agent records. An absent literal preserved the unsearched count. A large retry succeeded after release.
- An 8,388,609-byte field returned 413 in 4.957 ms with fewer than 512 response bytes. The adjacent request succeeded in 1.493 ms. This is one observation. The previous independent run took 205.867 ms to return 413.
- With two verified block responses held, ordinary reads took 1.716 and 1.731 ms, and the third large request received 429 in 5.995 and 5.921 ms. A separate publisher completed in 650 and 492 ms. During publication ordinary reads took 1.452 and 1.325 ms and the writer was still active when each read finished. A queued publisher also reduced admission while a single large response was held. This exercises per-Span publishing, not sustained OTLP ingestion.
- Replacing a payload with different content of identical length, using a different user stamp, deleting a source and removing a first block all caused refusal in the corresponding tests. Missing preparation can use the bounded authorized original. The tests distinguish a shared field window from two independent objects. A SQL deadline mock tests operational error propagation.

## Full Span timings

The selected historical Span has 12,585,499 bytes of canonical JSON. Two independent processes alternated 12 pairs each. Each sample includes handler work and response encoding into memory. Verification ran outside timing and compared the complete canonical Span and source revision. First observations followed the same order each time, original first, prepared after publication. The database cache was not reset.

| Process | First original / prepared, ms | Publication, ms | Original / trial median, ms | Change | Trial faster | Ordinary median off / on, ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 2334 / 4106 | 3508 | 213.61 / 234.87 | +10.0% | 6/12 | 2.23 / 2.27 |
| B | 2026 / 2072 | 719 | 189.61 / 203.83 | +7.5% | 5/12 | 2.13 / 2.19 |

Each process separately profiled 12 additional pairs with timers inside the read functions. The instrumented trial median was 22.73 / 23.10 ms for live source SHA-256 SQL, 22.79 / 19.85 ms to read, reconstruct and verify blocks, 4.47 / 4.57 ms to extract and verify the shared field and 42.70 / 85.47 ms to encode and copy the response. Hash SQL includes database work and round trips. These are component medians, not an additive breakdown.

A separate diagnostic build timed the remaining read work across 12 additional pairs. For the prepared path, medians in ms were 1.97 for the initial guarded lookup, 1.46 to begin the snapshot, 1.73 for the size check, 1.47 for metadata, 0.62 for rollback, 67.90 for JSON decoding, 21.11 for hash SQL, 21.29 for verified block reading and 89.14 for encoding and copying. Calculating the unassigned portion on each individual read before taking the median left 0.12 ms. These diagnostics suggest reducing the duplicate JSON work. They do not quantify the gain from a future change.

The five-Trace projection fixture recorded 20 pairs after two warmups. List medians were 19.12 / 19.01 ms and search medians were 25.70 / 24.51 ms. Both modes use the same query paths, so these measurements establish functional compatibility only. They cannot establish faster first browser load or full search coverage for oversized bodies.

## Physical space in shared SSTables

We matched each isolated table and its LOB auxiliaries to its tenant, log stream and Tablet. We queried [V$OB_SHARED_SSTABLES](https://docs.oceanbase.com/oceanseek/v-ob_shared_sstables) by exact identifiers and summed SIZE once per returned SSTable. We checked uncommitted flags and compared MINI_MERGE row totals with the input. The initial automatic flush covered only eight of thirteen direct rows and 679 of 1,261 blocks. The measurement below follows [targeted flushes](https://www.oceanbase.com/docs/common-oceanseek-1000000007253930) of the dedicated test Tablets. This measures physical bytes represented by the shared SSTables. It excludes logs, retained object versions, cache contents, object-store billing units and external lake exports.

| Body-only sample | Direct logical bytes | Block payload bytes | Direct shared bytes | Blocks plus views shared bytes | Reduction for replacement | Increase for coexistence |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 13 highly repetitive historical pairs | 163,592,712 | 81,801,223 | 742,352 | 471,763 | 36.45% | 63.55% |
| 8 synthetic JSON pairs with varying event values | 18,430,422 | 9,215,483 | 11,592,628 | 5,815,717 | 49.83% | 50.17% |

The control stores only an ID and both LONGTEXT fields. The candidate stores 64 KiB blocks with checksums and two references per pair. The first comparison uses the real trial publisher and authorized read-back, with both field digests checked against the isolated direct control. The direct sample had already consolidated into MINOR SSTables while the alternative still had MINI SSTables. A table-specific merge request did not establish a common major snapshot. Treat the first figure as a point-in-time observation. The second is a layout sensitivity test with separate deterministic JSON and matching MINI SSTables. It verifies both digests and all 144 blocks independently, without the production publisher. Both have substantial overlap by construction. Neither measures net disk reduction across all Traces.

## Decision and remaining work

The first 128 KiB comparison previously improved large-field P95 from 91.729 to 31.531 ms with selective blocks and buffer reuse. Preserve the bounded range experiment. For complete detail reads, prioritize avoiding duplicate decoding and serialization before further block tuning. Only use a precomputed digest when its validity can be tied to the current source revision including out-of-band changes. Retain authorization and deletion checks. Require a durable publisher, recovery and reclamation, a controlled full-size dataset and a matched engine comparison before enabling migration. The current experiment does not establish cold tiering, object-store cost savings or browser acceleration.

To replay, use the same frozen input and disposable database as the previous stage. Set `SIGNOZ_TEST_OCEANBASE_DSN` privately, `AIV_BODY_REPLAY_DIR` to the fixture directory and `AIV_BODY_SERVICE_TEST=1`. Run `TestOceanBaseBodyPairService`, `TestOceanBaseBodyListAndSearch` and `TestOceanBaseSpanBodyTrial`. Set `AIV_BODY_PROFILE=1` for the last test to record phase timings. The storage and deeper timing probes are separate offline Go build overlays included with the evidence. Production requests do not enable the timers.

The local tests and Go vet passed for the ingest and AI Vision module packages. Both end-of-run source checks matched the original fixture. The temporary database, account and directory were removed. The original demo still held one row and eight services reported healthy.
