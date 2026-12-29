# Trace body revocation, deletion and replay, 20 December 2026

**Keep the trial off by default.** Stage 22 exercised the [derived data lifecycle proposal](../adr/trace-data-flow/layered-capacity-isolation.md#1d-derived-data-lifecycle) against the retained synthetic [Stage 21 OceanSeek experiment](trace-isolation-oceanseek-20261220.md). The same seven response digests matched before and after isolated deletion. The separate local run below documents compatibility on seekdb.

## Retained OceanSeek results

The VM ran Linux amd64 and OceanSeek 4.6.3.1. The observer stayed at two CPUs. The USER tenant retained one CPU and 4 GiB of memory. The harness set admission mode 4 only in the test processes. The original control record had SHA-256 `30615a0ee0ed40ef90ea36bc2977e0ec8f1053fdc455803ee36311c03253213b`. The checks used the existing database and never reset the original samples.

| Check | Evidence |
| --- | --- |
| Preserved cohort | 54 foreground Spans and 16,380 rows in each of the raw, Trace W1 and Span W1 tables. Keys, timestamps, attributes and payloads were hashed in order, with W1 revision and normalized sizes where applicable. These digests and the inventory of 87 table names matched between the start and end of Stage 22. The historical block check compared the retained per-day counts and stored digest summaries. |
| Projection consistency | 384 original sources matched their W1 inputs. All 12 Spaces had 384 current projections, matching statistics receipts and zero dirty rows. All four projection-related tables had 4,608 rows. |
| Exact responses | The first and second page, literal hit and miss, ordinary Span, oversized field and full large Trace matched the Stage 21 SHA-256 values. The oversized field returned 413. The full large Trace returned 200 with 8,390,038 response bytes. These were in-process native HTTP handlers using OceanSeek. |
| Source withdrawal | The first two matching single-Span W1 records in Trace ID order were copied to a disposable prefix. Attributes and payloads matched the originals byte for byte. The 13,228-byte target lost its original row, both ledger rows, four views and two blocks. One marker remained. The sibling retained its rows and was readable in both layouts after finish. |
| Reader withdrawal | A local Django test client with real SQLite test memberships sent the same single and batch requests to the Linux native handler over SSH standard I/O. Endpoint configuration, transport and authenticated identities were supplied by the harness. Each of six allowed responses matched the Stage 21 ordinary Span digest. Four denied requests returned HTTP 400 with business code 3002 before dispatch. The continuing reader retained both paths. Attachment transport was exercised separately with a local fixture. |
| Independent fault tests | Separate test rows in the same tenant covered an uncommitted gate, cancellation, a cleanup conflict and retry, two revisions per layout, changed ownership, missing W1, linked evidence, identical IDs in another Space and queued publication. One of two mixed writes was rejected. Both stale jobs were refused. |

### Supplemental legacy replay on OceanSeek

The Stage 21 W1 samples are small. A second run on the same tenant used the frozen legacy set described below, loaded under a new temporary prefix. This run is separate from the Stage 21 comparison. All 10,738 input fields matched their fixture digests before and after the test. Only disposable copies of the target and its ordinary sibling received test ownership.

The target measured 163,601,471 normalized bytes (156.02 MiB). Both plain and daily layouts held **all 13 Spans**. Before deletion the reader validated all 14 Spans including the sibling in both layouts. The prepared gate refused 26 of 26 target reads and delayed publication. After finish the same 26 reads and delayed publication were refused again.

| Independent SQL readback | Target before | Target after | Sibling before | Sibling after |
| --- | ---: | ---: | ---: | ---: |
| Original Spans | 13 | 0 | 1 | 1 |
| Trace and Span W1 rows | 14 | 0 | 2 | 2 |
| Views across both layouts | 52 | 0 | 4 | 4 |
| Blocks across both layouts | 2,522 | 0 | 2 | 2 |
| Deletion markers | 0 | 1 | 0 | 0 |

After finish the ordinary sibling remained readable in both layouts. The six additional input tables and the isolated test prefixes were removed. All four original-cohort checks, before and after each experiment, produced the same verification file with SHA-256 `be8f0ff6a78a3abb98f19698028b217226f3c70781c0e029fb57bc67de5572ef`. This file covers the specified content digests, table names, quotas, counts, receipts and response digests.

## Scope and compatibility

The validation used modified working trees based on AI Vision `e990f5324fa6` and SigNoz `bd2175aa49c6`. The commits alone do not contain these changes.

- Reader revocation uses the existing platform membership and attachment policy. Repeat authorization on the next request. Retain service for the other authorized reader. Previously delivered bytes remain outside this guarantee.
- The optional SQL body layout records the reverse source key on each view and block, including the daily variant. Sharing is local to the two fields of one Span. The offline publication job pins the owner, source identity, epoch, W1 revision, row timestamp and both content digests. It acquires the Agent gates in order and the Trace lock, then checks current state before committing both fields together. Ingest and deletion use the same lock order.
- Reads check current ownership, deletion state and cross-Agent evidence links. Only proven absence permits a bounded original read in the same snapshot. A missing W1 ledger requires checking both layouts by source. A surviving orphan block, a partial layout or an interrupted lookup prevents fallback.
- A prepared deletion keeps its existing Agent-level gate. Other managed large-body reads in that Agent can be temporarily blocked. Commit purges all matching revisions and dates, including linked diagnostic copies. It reads back the remainder in the transaction. A conflict rolls the changes back and keeps the gate closed for retry. A replaced evidence Span keeps its new original. Finish releases the gate and retains the deletion marker.
- New test tables require lineage columns and indexes. Quarantine legacy hash-only tables before switching a lab. Rebuild only from authorized originals into an empty layout, then retire and account for legacy copies separately. Partial or incompatible tables may block reads and deletion. No online schema conversion, automatic writer enrollment or default change was introduced.

## Local results

The SQL target was a disposable Linux arm64 OceanBase seekdb 1.4.0.0 instance. Linux amd64 Go test executables ran in local containers. A separate macOS Go run exercised the HTTP handler, including pressure on the two large-read slots. The Python portion used Django, SQLite, authenticated test clients and real membership records. The provider and attachment transports were simulated.

| Check | Observed result |
| --- | --- |
| Reader withdrawal | Four Django tests, 19 requests. For single and batch reads the revoked reader received HTTP 400 with business code 3002. The saved attachment URL returned 404. The denied requests made zero downstream calls. The other reader kept HTTP 200. A role downgrade kept text, hid the reference and made the old link return 403. |
| Retained legacy data | The frozen synthetic set contains 10 Traces, 278 Spans and 297,833,903 normalized bytes. Its fixture SHA-256 is `f06006614dcf7829b9885168487f912a8b09227f36304915189db7dcfee261a0`. All ten ownership records are incomplete. Publication from the unmodified sample was refused. All 10,738 original fields matched on readback. |
| Isolated destructive case | Only a separate copy received test ownership. The target contained 13 original Spans totaling 163,601,471 normalized bytes. One Span was materialized in both layouts. An independent SQL connection observed 13 → 0 original rows, 4 → 0 views, 194 → 0 blocks and 0 → 1 marker. The normal sibling retained one original, four views and two blocks, and both layouts were readable after finish. |
| Replay and races | A mixed replay rejected one of two items. Replayed evidence and both queued jobs were refused. Another Space with identical IDs stayed readable. A publisher waited for an uncommitted deletion and rejected the committed gate. Cancellation allowed retry. A cleanup conflict rolled back, then retry succeeded. Same-size replacement at the same timestamp and W1 revision invalidated the old job. |
| Lost ledger | With a valid original and orphan blocks, the previous implementation returned the fallback signal. The new check refuses it. Hiding the last orphan in a transaction restored the bounded fallback signal. Rolling that transaction back allowed testing block-only cleanup. |
| Foreground | Recreated 54 Spans from the prior generator. The 25 visible Traces paged as 20 + 5. Search found six matches and explicitly skipped one. An 8 MiB + 1 byte field returned 413. The full large Trace returned 200. In the separate pressure test the third large request returned 429 while an ordinary read returned 200. |

Seven local foreground behavior checks passed. Four response digests initially matched the retained Stage 21 signatures. Enabling the generated coverage column in the isolated copy reconciled both search responses, bringing the match count to six. The only difference between ordinary Span results in two **local** copies was `source_row_revision`. The original OceanSeek rerun matched all seven prior digests without normalizing any fields. The local copy comparison alone cannot establish every field difference between engines.

## Repeat and qualify

- From the platform backend, run `python manage.py test apps.core.tests.test_native_trace_reader_revocation` with the project test settings.
- From the paired SigNoz source, run `go test -mod=readonly -count=1 ./pkg/ingest ./pkg/modules/aivision`. For SQL coverage use a disposable schema with the integration test DSN configured. Run `go test -mod=readonly -race -count=1 -v ./pkg/ingest -run '^(TestOceanBaseBodyLifecycle|TestOceanBaseBodyPublicationFence|TestBodyCleanupRequiresPairedLayouts|TestBodyFallbackRequiresAbsentPair)$'`. Inspect the results for skips. The retained fixture replay uses separate lab-only test overlays.
- Recheck the original OceanSeek version, tenant, 54 foreground rows, 16,380 rows per W1 ledger, 4,608 projection receipts and historical block set before and after the run. Compare all seven signatures on the same originals. Apply deletion only to disposable test copies. Repeat fault injection, cancellation, reader checks and replay without changing service or tenant settings.
- Row removal is a SQL observation. Disk reclamation, backup restore, external files, Fork databases, vector indexes, in-flight client buffering and independent end-to-end reader sessions remain unverified. These results establish no performance gain or rollout approval.
