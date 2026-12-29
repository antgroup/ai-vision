# Stage 26 — OceanSeek Trace maintenance contention, 2026-12-28

Keep the trial isolated. Batching fixed two 30-second failures and improved normal throughput in this run. A remote writer still stalled local ingestion long enough to reject 593 of 2,400 first attempts. This fails the normal-Trace isolation goal.

## Versions and write invariants

The baseline is the [Stage 25 workspace](trace-receipts-and-retry-oceanseek-20261228.md) on SigNoz `c4442615`. The middle arm integrates [SigNoz #40 at 5077b2a](https://github.com/ob-labs/signoz/pull/40) with the existing transaction writer. It batches legacy writes, source reservations and invalidations, checks retained keys together and bounds call statistics inserts. The last arm adds two changes.

- New W1 Spans use matched, plain multi-row inserts in the raw and fact tables. Split a run of inserts at 64 rows, about 1 MiB of combined arguments, or the next replacement. An individually admitted larger row runs alone. Replacements still require one affected row per table. The existing transaction includes both tables, the ledger, version claims and source tracking. A statement split adds no commit boundary.
- Batch publication locks Agents and Trace keys in sorted order. It reads revision floors with ownership and checks markers against the full key using the database collation. A missing permission fails closed. Permissions belong to the current transaction, prefix, organization, Space, Agent and Trace. Generation, per-Trace source revision and scope checks still run. Single-item publication outside the batch keeps its original checks. SQL failure rolls back the current chunk.

SQL mock counts for 256 small new Spans fall from 512 raw and fact inserts to 8. For 25 publishable Traces under one Agent with deletion coordination active, reservation plus eligibility falls from 154 SQL calls to 5. Neither count includes the rest of the transaction.

## Cross-host test

The Linux VM ran OceanSeek 4.6.3.1 with an isolated tenant and an ordinary SigNoz W1 writer. A second process on macOS arm64 used a loopback-only SSH tunnel for the database connection. All competing transactions in an arm shared the same maintenance row, Agent, Space and isolated table prefix. Go 1.25.7 test overlays recorded timings around production operations. The remote process attached the W1 handler to the initialized schema and used the publication store directly.

Each arm read the same sorted 2,496-row subset of the 16,380 rebuilt W1 rows. The ordered ID, timestamp and probe digest was `7f4aa942b24c8f6f77514809e901f66043171205e037de1b03bae2c774d896e0`. The first 96 rows supplied the competing workloads. Normal writes used the remaining rows with 6,144-byte probes. Large input reused one probe with distinct Span IDs. The statistics fixture used 600 small distinct Spans and generated call metadata. The corpus was rebuilt from the retained fixtures after the original VM was reclaimed.

The Linux writer scheduled 20 single-Span W1 requests per second for 120 seconds. A packer attempted 480 receipt transactions. At seconds 10, 42, 74, 82 and 94 the remote process wrote 256 Spans, published one Trace with 600 calls, then published 4, 8 and 25 Traces with one call each. Nine other single-Span requests came from the remote process, starting at second 2. Each process kept its own W1 admission limit. Both used the same retry receipt, packing and deletion settings. No sender retry queue, public gateway or product UI participated.

| Cross-host arm | Normal 200 / 429 / 503 | Successes/s | Success P99 ms | Maintenance request P99 ms | Normal 1205 | All observed 1205 |
|---|---:|---:|---:|---:|---:|---:|
| Stage 25 | 515 / 1,871 / 14 | 4.292 | 3,688.545 | 9,940.495 | 14 | 19 |
| Stage 25 + #40 | 1,029 / 1,363 / 8 | 8.575 | 1,440.803 | 7,072.498 | 8 | 12 |
| Stage 26 | 1,807 / 593 / 0 | 15.058 | 1,309.206 | 1,294.578 | 0 | 0 |

Success latency uses nearest rank from planned dispatch to full W1 acknowledgement. All normal successes completed within the window. Over 1% failed in every arm, so an all-request P99 time to success cannot be reported. A 429 exhausted the 100 ms admission wait before a transaction. The normal 503 counts matched observed maintenance lock timeouts. Other 1205 errors came from the cross-host single-Span writer (3, 2, 0) and packer (2, 2, 0). No 1213 was observed. The 256-Span failures below had their own 30-second deadlines.

| Arm | Median DB ping ms | W1 256 s | 600 calls s | 4 Traces s | 8 Traces s | 25 Traces s |
|---|---:|---:|---:|---:|---:|---:|
| Stage 25 | 34.438 | 29.917, 503 | 29.871, timeout | 3.724 | 6.387 | 17.536 |
| Stage 25 + #40 | 34.652 | 29.897, 503 | 2.477 | 3.505 | 7.113 | 17.924 |
| Stage 26 | 31.901 | 6.554 | 2.294 | 1.853 | 2.583 | 6.745 |

Each large task ran once per cross-host arm. These intervals run from successful maintenance lock return to client transaction exit. They include network and commit or rollback. A canceled client cannot prove the server's exact unlock time. Lock request time includes the locking SELECT and round trip, including timeouts. SQL audit had no statement text and a rolling retention window. The sampled database return codes corroborate errors at the window level only. Neither audit totals nor client timers isolate server lock sleep. The order was fixed and RTT varied.

The candidate's two Linux W1 slots were simultaneously waiting on maintenance requests lasting at least one second throughout 587 of 593 rejected admission intervals. The first remote single-Span write alone coincided with 23 rejections before the large writer started. Its nine successful transactions had a median critical section of 1.300 seconds. The normal writer spent 1.701 ms and 0.692 ms at P99 in Agent gate locking and receipt page reads respectively after acquiring the maintenance row. Shorter per-Trace statements still serialize unrelated writers behind the shared row.

## Linux co-located control

A second experiment ran both jobs in one process alongside OceanSeek, first Stage 26, then Stage 25. Each arm used the same first 1,296 fixture rows. Over 60 seconds, 1,200 single-Span attempts competed with 240 packing attempts, ten 256-Span writes and 40 publications cycling through the four shapes. Both arms completed all 50 heavy tasks. There were no observed 1205, 1213 or 503 errors.

| Linux arm | Normal 200 / 429 | Successes/s | Success P99 ms | Maintenance request P99 ms | Maximum 256-Span critical section ms |
|---|---:|---:|---:|---:|---:|
| Stage 25 | 939 / 261 | 15.650 | 709.964 | 694.395 | 2,992.371 |
| Stage 26 | 1,133 / 67 | 18.883 | 338.656 | 304.607 | 464.340 |

The two Linux arms use the same schedule. They share admission slots within a process and run heavy jobs more frequently than the cross-host arms. Comparing the two experiments directly would confound topology with arrival pattern. The local result still misses the 20/s target.

## Correctness and operational boundary

Reconciliation checked raw and fact counts, ledger Span totals and source counts against acknowledged inputs. The three arms had 1,146, 1,661 and 2,697 matching raw and fact rows. Committed publications were checked against generation, revision, projection context, statistics receipt, dirty state and the original Span IDs. The baseline retained 25 statistics rows after its timeout. Both later versions retained 625. The real-engine tests also injected a unique-key failure into the second W1 fact statement and exercised rollback, retry and replay after replacement. Marker lookup matched single locked reads under binary and case-insensitive collations with driver interpolation both disabled and enabled.

The maintenance lifecycle test exercised suspend and resume. The prepared-deletion test blocked its target while the same Agent's sibling published, with scheduling enabled and disabled. Canceling allowed both to publish. All fixture prefixes were removed. The 93-table inventory and the ordered rebuilt data checks matched the pre-run and Stage 25 manifests. All 10,738 historical fields across ten Traces and 278 Spans matched. Legacy ownership remains incomplete.

Do not raise W1 concurrency or extend timeouts as a substitute for isolation. First test keeping transaction execution close to OceanSeek with remote requests crossing a service boundary. Then evaluate a shared read fence for ordinary work with exclusive maintenance transitions, retaining the generation check and sorted deletion locks. Test concurrent suspension, restart, deletion, partial publication, receipt replay and cross-Agent contention before any rollout. Recheck end-to-end completion through the real sender with retries enabled.
