# Selected Span reads on OceanSeek, December 13, 2026

Keep the read trial off by default. It returns a verified full Span and limits failures to the selected request in the cases below. Two isolated repeats disagreed on the direction of the latency change. Neither supports enabling the trial for production or removing original columns.

## What changed

This follows the [128 KiB range comparison](trace-body-oceanseek-20261213.md) on local changes based on AI Vision e990f5324fa6 and SigNoz bd2175aa49c6. The measurement now ends after the SigNoz HTTP handler serializes a complete selected Span. The application contracts for list, search, outline, preview and multi-ID reads stay unchanged.

- `SIGNOZ_AIVISION_TRACE_BODY_TRIAL=1` at module creation enables the trial for a SQL-backed request with one Span ID, one Trace ID, a Space and an equality filter on the Agent resource attribute. The tested request was `POST /api/v1/ai-vision/spans/batch?media_view=1`. The switch does not require the media flag. The existing authorization, native filters and downstream response handling still apply.
- An ordinary click uses a guarded query. After a miss, a repeatable-read snapshot rechecks the filters and measures the selected row. The per-field limit is 8 MiB for attributes and payload, with a separate 16 MiB estimated source limit including metadata allowance. Oversize returns 413 before body transfer. The trial starts at 1 MiB for either field. These are experimental read thresholds.
- For large fields the handler checks the ledger, scope stamps, deletion state, ownership, current lengths and source hashes. The two views may share an object. The reader verifies 64 KiB blocks in order, their digests and the two final field hashes. A missing preparation can use the authorized original in the same snapshot. Incomplete views, invalid blocks or conflicting ownership cannot trigger a raw retry. Operational errors propagate separately from missing data.
- Up to two large reads can hold leases through response serialization. Local W1 admission or an active trial publisher reduces new admissions to one. Existing leases finish. A busy request receives 429 with a one-second retry hint. This signal is process-local. The existing two global query slots are still shared before classification. Two slow clients can occupy both. This test establishes behavior with one held response and one queued publisher.
- Only the isolated test creates and publishes the two trial tables. No online DDL, durable publisher, source reclamation or garbage collection was enabled. The checks still hash live source columns on each large click. Legacy installations with a pinned organization and no explicit organization stamp need independent compatibility tests. A missing authorization fact can cause a refusal. The experiment cannot establish physical lake placement or storage savings.

## Linux amd64 VM

OceanSeek v4.6.3.1 over loopback TCP, 16 MiB packet setting. A disposable database replayed the same six-table synthetic fixture with SHA-256 `f06006614dcf7829b9885168487f912a8b09227f36304915189db7dcfee261a0`. There were 10 Traces, 278 Spans and 297,833,903 normalized bytes. An initial seed statement hit the 60 s query deadline. Loading by missing key and checking every field digest recovered the fixture. This was offline setup. It does not establish online ingestion throughput.

### Full selected Span

The selected historical Trace is 156.02 MiB. The tested Span serializes to 12,585,499 canonical JSON bytes. Each result was checked against the original including its source revision. Each process measured 12 alternating off/on pairs per size with a Go HTTP recorder and real SQL. Times include handler execution and serialization. They exclude client network transfer, browser rendering and the verification decoder. First observations followed a fixed order with no cache reset. They are separate from the sample medians.

| Process | First original / prepared (ms) | Publish one pair (ms) | Large median off / on (ms) | Change | Faster pairs | Ordinary median off / on (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Initial | 2386 / 2828 | 3748 | 349.87 / 186.36 | −46.7% | 8/12 | 2.4205 / 2.4250 |
| Error handling revision | 2562 / 1396 | 6377 | 465.85 / 391.66 | −15.9% | 5/12 | 2.64 / 2.52 |
| Isolated A | 2613 / 3519 | 4482 | 220.58 / 251.80 | +14.2% | 6/12 | 2.04 / 2.32 |
| Isolated B | 1858 / 2556 | 1278 | 221.46 / 204.69 | −7.6% | 7/12 | 2.03 / 2.16 |

An upload overlapped the second run. Its worst prepared read took 8.125 s. No cause was established. The next two processes ran serially without other test work or transfers. Their worst prepared reads took 1.242 s and 0.605 s. The first prepared read was slower in both. The initial binary predates the SQL error mapping fix. The two repeats used the same service code as the final test build.

With a held response and a real publisher waiting for its reserved connection, the two isolated repeats rejected the next large read in 5.398 and 5.571 ms. The ordinary read returned 200 in 1.615 and 1.316 ms. A retry after release matched the full original. Removing the first block returned a bounded 404 for the affected request and preserved the adjacent record. The deliberate queue tests concurrency. Sustained write load remains unmeasured.

### List, search and ingestion

A separate five-Trace fixture contained three authorized records and two from a different Agent. The unavailable record contained a stale search literal and an 8,388,609-byte attributes field. The first harness omitted the query executor during the detail click. That run failed. The corrected harness constructed the complete module and handlers. A single click returned 413 in 205.867 ms with a response under 512 bytes. The adjacent click returned 200 in 6.237 ms. The list still showed three authorized records. One literal produced one hit and one unsearched record. An absent literal retained that unsearched record.

After two warmups, 20 alternating pairs on prepared projections yielded list medians of 19.97 / 19.16 ms and search medians of 26.00 / 25.51 ms for off / on. The trial does not accelerate these queries. This comparison checks their behavior and timing while the switch is enabled.

Separate SQL-backed tests exercised W1 OTLP input, shared and independent field layouts, a different user stamp, same-length source replacement and deletion markers. SQL mocks covered deadlines, incomplete blocks and checksum mismatch. Native preview, exact time filtering, prepared manifest handling and recovery windows also passed on the initial build.

## Local browser

The browser ran against the first trial build on an isolated Linux arm64 seekdb 1.4.0.0 container with 4 CPUs and 6 GiB, the existing Django application and the earlier frontend build. W1 operated only on synthetic data. A three-item input rejected one excessive item while retaining the ordinary records on replay. Two authenticated readers each saw ten rows, including the 128 MiB and 156.02 MiB basic-information rows. Expanding the historical row made no Trace request. An input search matched the ordinary sibling and both readers opened its detail. The UI reported incomplete coverage. These screenshots do not establish that the oversized bodies are searchable or that the browser used OceanSeek.

| Time to visible result (ms) | Reader A first | Reader B first | Six repeated navigations, nearest-rank P50 |
| --- | ---: | ---: | ---: |
| List | 1028 | 802 | 718 |
| Literal search | 403 | 496 | 578 |
| Ordinary sibling detail | 277 | 214 | 208 |

## Reproduction and decision

Use a disposable database with the verified frozen input. Build the Linux amd64 package tests with Go 1.25.7. Supply `SIGNOZ_TEST_OCEANBASE_DSN` privately and set `AIV_BODY_REPLAY_DIR` to the frozen fixture directory and `AIV_BODY_SERVICE_TEST=1`. Run `TestOceanBaseSpanBodyTrial`, `TestOceanBaseBodyListAndSearch` and `TestOceanBaseBodyPairService` serially. The first two tests instantiate both switch settings. Check source digests again before discarding the database. All four final digest checks matched the initial source check. The temporary database, account and directory were removed. The original demo retained one row and all eight OceanSeek services were healthy.

Next measure per-step SQL time, source hashing, block transfer and JSON serialization on identical snapshots. Test an ingest-bound digest only if out-of-band edits invalidate it. Exercise two slow clients and active writers against reserved ordinary capacity before considering rollout. Leave synchronous ingestion and the default read path unchanged.
