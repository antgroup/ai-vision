# OceanSeek Trace admission and background reads, December 19, 2026

## Scope

This experiment reuses the previous synthetic fixture documented in AI Vision `docs/testing/trace-body-oceanseek-mixed-20261214.md`. It evaluates first-attempt access to summary pages, projected literal search and scoped single-Span reads while another client retrieves a large Trace. No automatic client retries are involved. Keep both trials opt-in pending an end-to-end workload with realistic arrival rates.

The staged AI Vision checkout is based on e990f5324fa6. SigNoz is based on bd2175aa49c6 with prior uncommitted changes. Eleven selected SigNoz source hashes matched the previous experiment before the patch. The original and candidate binaries exercised the real Go handlers with test claims on Linux amd64. The same OceanSeek 4.6.3.1 USER tenant retained two 2.25 GiB tables, 54 foreground Spans and 1,957 prior writes. The seed rollup and signatures matched. The database had completed newer major compactions between experiments, so the comparison uses a new baseline on the same machine.

## Scheduling policy

Set `SIGNOZ_AIVISION_TRACE_ADMISSION_TRIAL=1` at process startup to opt in on a SQL-backed handler. Remove the switch and restart to restore fail-fast admission. The separate dated-body path uses `SIGNOZ_AIVISION_TRACE_BODY_TRIAL=dated` on both sides. It is required for the scoped single-Span size check in this experiment.

- Both versions share at most two simultaneous query permits per process. In the trial an interactive request can use either available permit. Literal page search and bulk reads each have one active permit. Bulk includes full Trace detail, multi-Span reads, list work and batch snapshots. Search and bulk work acquire their class permit before waiting for a shared slot. Blocked work holds no database connection.
- At most four interactive, two search and one bulk acquisition can wait concurrently. Each has a shared 150 ms time budget across both gates, shortened by the request deadline. A full queue or sustained saturation returns HTTP 429 and Retry-After of one second. The size gate returns 413 for a selected field over 8 MiB. The full raw Trace route has a separate contract.
- A successful metadata page, prepared page or scoped small detail can transfer to one of two writer permits after serialization if the entire encoded reply is at most 256 KiB. The transfer avoids holding a database-work permit during slow output. A larger response or exhausted writer capacity retains the original query permit. The large selected-body lease remains in force until output finishes. These bounds apply to one process. They do not cap heap use across all replicas.
- The separate experiment reader starts with one 1 MiB object every 31.25 ms. A slow read, dispatch delay or recent foreground latency above 50 ms or HTTP 429 increases the spacing. A foreground signal lasts 250 ms. After four healthy reads the controller reduces the spacing by half a nominal interval. It never bursts to repay delayed work. Both arms have a 34-second deadline for the 16-second offer. Late completions and unsent work are reported independently. This feedback loop is in the lab reader. There is no production cross-process pressure service.

## Method

The primary series had two matched control pairs (foreground and writer), four COLD pairs and four COLD pairs with a blocked client receiving a full 8,390,038-byte Trace. In the last case the client paused response output across the full foreground window after the large SQL read had completed. Each pair used the same object sequence. Each variant went first in half the pairs. Each COLD scenario covered 2,048 distinct historical objects per variant. One object comprises 16 ordered 64 KiB blocks. Each delivered object was checked against its stored ordered digest list. Both tables matched the original seed rollups.

Each 16-second window scheduled four list pages, three literal input searches, four small details, one over-budget detail and four OTLP writes per second. The fixture contains 25 visible Traces and excludes two Traces from a different Agent. Successful reads had to match the ordered first page, all six matches with one explicitly unsearched Trace, or the requested Trace and Span IDs. The writer verified the original probe field and two W1 ledgers using a separate connection. A final join checked uniqueness, normalized size agreement, acceptance, rejection and revision. Reads and writes used separate synthetic tables on the same tenant.

Six additional windows ran real full-Trace queries at one per second. Each second, 20 ms after scheduling a large read, the first list, search and small detail were scheduled together. The remaining foreground rates stayed the same. We toggled the trial on the same binary with fixed or dynamic pacing. The second round reversed the order. This intentionally synchronized test illustrates contention and cannot estimate its prevalence in production.

## Results

During the 1,150 ms controlled hold, a paused page and literal search held two query permits on the original build and zero on the candidate. With a paused page and a full raw Trace, the result was two and one respectively. In both cases the original returned 429 for both probes. The candidate returned the requested ordinary Span with 200 and refused the oversized field with 413 before releasing the blocked responses. Holding both query permits directly still returned 429 for both probes after about 150 ms per request. All cases ended with zero permits held.

The first four latency columns give P95 milliseconds. Background completions exclude work that finished after the window. The last column sums extra wall time beyond each window in seconds.

| Scenario | Policy | Normal reads OK | Page | Search | Small detail | Write | Body in window | Extra seconds |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| No background | Original | 352/352 | 12.85 | 15.42 | 1.39 | 22.12 | n/a | 0.00 |
| No background | Admission | 352/352 | 13.63 | 16.07 | 1.47 | 32.20 | n/a | 0.00 |
| COLD | Original | 704/704 | 14.20 | 20.80 | 4.08 | 23.86 | 2047/2048 | 0.01 |
| COLD | Admission and pacing | 704/704 | 25.50 | 21.16 | 1.36 | 34.42 | 1784/2048 | 10.83 |
| COLD and stalled raw reply | Original | 700/704 | 13.42 | 17.82 | 1.37 | 21.70 | 2048/2048 | 0.00 |
| COLD and stalled raw reply | Admission and pacing | 704/704 | 14.26 | 15.83 | 1.34 | 22.84 | 1874/2048 | 5.66 |
| COLD and synchronized reads | Original | 288/352 | 13.96 | 17.34 | 1.19 | 25.48 | 1024/1024 | 0.00 |
| COLD and synchronized reads | Admission only | 352/352 | 33.41 | 28.20 | 26.18 | 45.51 | 1024/1024 | 0.00 |
| COLD and synchronized reads | Admission and pacing | 352/352 | 24.11 | 30.20 | 24.50 | 21.25 | 924/1024 | 3.16 |

The synchronized run produced 64 initial rejections on the original configuration, including 16 list, 17 search and 31 ordinary detail calls. Both trial configurations completed all 352 ordinary calls in their respective groups. All 96 full raw requests passed. The original's small-detail P95 only covers the 97 requests it served. Both trials served 128. A comparison of successful-request latency alone omits that difference.

In the staggered COLD-only test, page P95 increased from 14.20 to 25.50 ms and writer P95 from 23.86 to 34.42 ms. Individual windows varied even with no background reader. The pacing trial delayed 438 of 4,096 objects beyond the staggered foreground windows and required a combined 16.50 extra seconds to finish. The corresponding fixed-rate count was one. The measured result supports admission isolation for these bursts. It does not establish that the additional pacing loop improves latency or throughput.

The admission-only synchronized windows recorded zero tenant remote data reads, compared with over 1 GiB per other variant. A separate follow-up primed the same 256 historical objects once and repeated the identical sequence twice per policy with the second run in reverse order. Each window lasted eight seconds.

| Warmed policy | Ordinary reads OK | Full raw OK | Page P95 (ms) | Search P95 (ms) | Small detail P95 (ms) | Body in window | Remote MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 144/176 | 16/16 | 13.84 | 15.07 | 2.28 | 512/512 | 0.00 |
| Admission only | 176/176 | 16/16 | 24.80 | 28.28 | 16.11 | 512/512 | 0.00 |
| Admission and pacing | 176/176 | 16/16 | 28.20 | 25.39 | 25.91 | 500/512 | 0.00 |

1,856 of 1,856 OTLP writes passed independent checks. 12,800 of 12,800 scheduled background objects passed independent checks. The final joined row count was 3,813, including the 1,957 pre-existing rows. The 256 priming objects are excluded.

## Decision

Keep the admission change available for the next controlled test. Over the matched 2,288 ordinary requests per policy, the original returned 100 HTTP 429 responses and the combined trial returned zero. This total includes intentionally synchronized bursts and cannot be used as a forecast of production failure rates. On the two synchronized series alone, enabling admission without changing the background rate served all 528 ordinary requests and completed all 1,536 planned background objects within the specified windows. The repeated warm comparison recorded no remote data reads in any arm. Keep dynamic pacing experimental until its delay and throughput costs are justified by measurable foreground improvements.

## Limits

Times include Go handler execution and serialization. Body reads use SQL plus signature validation. P95 uses nearest rank over expected responses only. A fast 429 is tracked separately. Results exclude browser rendering, gateway transit, live identity checks, projector freshness and a whole Trace over 128 MiB. Full Trace reads, scoped single-field oversize checks and total query saturation are distinct cases.

A bulk query and a search may both occupy the shared permits. A third request can still time out when neither permit is released within its budget. The opt-in trial does not change all legacy read endpoints. Additional coverage is needed for the prepared-page and background worker routes, multiple replicas and long-running traffic before deployment.
