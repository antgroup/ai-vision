# Trace list review and validation

The [review of AI Vision #301](https://github.com/antgroup/ai-vision/pull/301#pullrequestreview-6324351356) covers [issue #299](https://github.com/antgroup/ai-vision/issues/299) and [SigNoz #33](https://github.com/ob-labs/signoz/pull/33). This run used [SigNoz 08aedf431](https://github.com/ob-labs/signoz/commit/08aedf4318728ca8f39e06098e531e95721ef5d1). The [previous measurements](trace-list-ux-performance-20261212.md) describe the pair before this review. The [limits and operating instructions](../deployment/en/trace-read-model.md#ordinary-list-limits-and-states) apply to the updated pair.

## What changed and how it was checked

| Review | Regression and result |
| --- | --- |
| [Worker progress](https://github.com/antgroup/ai-vision/pull/301#discussion_r4908034718) | With a single worker, no more polls for A and a source moving from revision 3 to 4, the old selector reclaimed A ahead of B in three reproductions. The new selector considers both arrival time and the last lease. It reconciles stale work under the maintenance lock. The tests cover a stale snapshot, a rejected current publication and an earlier published row changing before the final batch. B finishes before A expires. A completes with revision 4, stale publications are rejected, and a refresh alone does not extend the idle deadline. A fourth case gives a waiting large job its turn ahead of a newly arrived short job. |
| [Agent identity](https://github.com/antgroup/ai-vision/pull/301#discussion_r4908034734) | Missing, blank and mixed Agent IDs on selected Spans now fail scoped preparation. The snapshot and preparation paths share the same check. One known foreign Agent is excluded. Spans outside the window and unscoped queries retain their previous behavior. Earlier prepared exclusions cannot be reused under the new query key. |
| [First Trace](https://github.com/antgroup/ai-vision/pull/301#discussion_r4908034745) | Mounted Hermes and Memory components used the real API client with simulated responses. Both kept the returned bounds through preparation, a busy response without bounds, and manual recovery after 15 polls or an 11-second server minimum. Empty success resumed rolling detection and found new data. Late responses from a previous Space or Agent were ignored. A terminal failure stopped polling. |
| [Mixed retry sequence](https://github.com/antgroup/ai-vision/pull/301#discussion_r4908034749) | Chromium confirmed that 3039 → 3037 → success recovers on the same request. The second 3037 stops the fetch. A busy retry inserted among 15 preparation polls did not shorten or restart the preparation budget. |
| [Range](https://github.com/antgroup/ai-vision/pull/301#discussion_r4908034756) | Exactly 31 days can register. One more millisecond returns 400/3041 before registration. Unrelated upstream 400s retain their original handling. A 32-day indexed query succeeds. The browser kept the filter editable and offered range guidance in three languages. Removing the keyword restored the original 32-day page. |
| [Oversized nonmatch](https://github.com/antgroup/ai-vision/pull/301#discussion_r4908034759) | A confirmed miss with 360 large tags previously exceeded the 64 KiB envelope. With the storage capability enabled, it publishes only identity, revision, eligibility and match status. The matched case and the old storage path still enforce the row limit. A SQL case verified one eligible Trace and zero matches. |
| [External API](https://github.com/antgroup/ai-vision/pull/301#discussion_r4908034764) | The [guide](../../ai-vision/docs/openapi/query/3_traces.md) and [OpenAPI operation](../../ai-vision/docs/openapi/query/openapi-external.yaml) document pending, busy, terminal and range responses. A local check exercised the view and native provider with authentication, routing and storage stubbed. Replaying the returned millisecond bounds registered the identical query. |

## Browser evidence

[Normal summary page](evidence/trace-list-ux-performance-20261212/recovered-list-en-US.png) · [Pending with active filters](evidence/trace-list-ux-performance-20261212/summary-long-search-zh-CN.png) · [Preparation range guidance](evidence/trace-list-review-20261214/summary-range-zh-CN.png) · [Busy admission](evidence/trace-list-ux-performance-20261212/concurrency-busy-en-US.png)

The browser used response fixtures. The first, second and fourth captures were byte-identical to the earlier evidence and are linked in place. The range case injects a 3041 for the keyword search only. The normal page succeeds before and after that search.

### Returning from Trace to a saved time window

[Browser shard 2](https://github.com/antgroup/ai-vision/actions/runs/49210952513/job/151393432150) on `3b5fadc5` restored the custom pricing URL but still displayed “This month” after Back. The existing test passed 30 times locally before the fix. A controlled React and JSDOM reproduction skipped the intermediate preset render and left the button showing that preset while the query had already returned to the saved bounds. The shared time control now derives its label directly from the query window. The same controlled reproduction and 30 repeats of the unchanged Back test passed. The [restored window](evidence/trace-list-review-20261214/restored-time-en-US.png) shows the fixture's October 1–2 UTC bounds in the local UTC+8 browser.

## Paired filter measurements

The opt-in SigNoz test `TestOceanBasePreparedTraceList` ran with `SIGNOZ_TEST_TRACE_LIST_STRESS=1` and `SIGNOZ_TEST_TRACE_LIST_FILTER_STRESS=1` against isolated seekdb, real Go handlers and Python provider and worker processes. The 593.24 MiB synthetic fixture spans 14 days plus a minute, with 2,143 physical candidates, 2,142 target Traces, a 360-Span Trace with 23.55 MiB of attributes and a separate root input above 20 MiB. Only the isolated SQL write packet was raised to 64 MiB. Application quotas were unchanged.

[Request counts and timings](evidence/trace-list-review-20261214/measurements.json) · [Previous run](evidence/trace-list-ux-performance-20261212/measurements.json)

First usable time includes the first request and any directly driven preparation through a complete page. Each cold result is a single observation on the same fixture in separate runs. Timings exclude browser polling. The warm columns compare 30 unfiltered and 30 filtered requests per case on the current pair. The last column uses page 1 at 20 rows per page.

| Filter | Matches | First usable, previous → current (s) | Worker source calls | Warm P50, unfiltered → filtered (ms) | Difference (ms, %) | Filtered P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `environment-staging` | 1050 | 0.055 → 0.067 | 0 | 27.9 → 29.0 | +1.1 (+4.0%) | 33.8 |
| `username-1` | 525 | 0.074 → 0.068 | 0 | 30.1 → 34.6 | +4.5 (+15.0%) | 40.0 |
| `tags-odd-and-scene-batch` | 1050 | 0.064 → 0.056 | 0 | 29.5 → 36.4 | +6.9 (+23.3%) | 42.9 |
| `error-duration-desc` | 280 | 0.055 → 0.051 | 0 | 28.3 → 26.2 | -2.1 (-7.4%) | 30.9 |
| `token-minimum-100-desc` | 105 | 0.202 → 0.097 | 0 | 28.1 → 33.7 | +5.6 (+20.1%) | 39.6 |
| `indexed-conjunction` | 280 | 0.063 → 0.071 | 0 | 27.9 → 36.0 | +8.1 (+28.8%) | 41.5 |
| `ui-env-user-filters` | 525 | 0.056 → 0.056 | 0 | 28.6 → 33.4 | +4.9 (+17.0%) | 35.1 |
| `ui-visible-combination` | 70 | 0.069 → 0.073 | 0 | 28.4 → 35.2 | +6.7 (+23.6%) | 46.8 |
| `restored-scene-filter` | 1050 | 0.100 → 0.057 | 0 | 28.7 → 38.1 | +9.4 (+32.8%) | 49.1 |
| `restored-scene-full-combination` | 70 | 0.059 → 0.105 | 0 | 28.1 → 33.7 | +5.6 (+19.8%) | 45.8 |
| `low-token-upper-bound-50` | 210 | 3.756 → 5.772 | 0 | 28.9 → 49.6 | +20.6 (+71.4%) | 59.0 |
| `name-like` | 525 | 3.895 → 5.702 | 0 | 29.7 → 58.0 | +28.3 (+95.3%) | 66.1 |
| `input-token-minimum-50` | 315 | 3.648 → 5.519 | 0 | 29.4 → 48.7 | +19.2 (+65.4%) | 55.5 |
| `output-token-minimum-2` | 525 | 3.711 → 5.597 | 0 | 27.4 → 48.5 | +21.1 (+77.0%) | 68.8 |
| `name-like-result-no-hit` | 0 | 3.403 → 5.944 | 0 | 30.3 → 36.5 | +6.2 (+20.4%) | 73.3 |
| `trace-id-keyword-name-order` | 1 | 3.338 → 5.504 | 0 | 28.7 → 38.0 | +9.3 (+32.3%) | 52.3 |
| `input-tail-group-1` | 300 | 6.847 → 8.537 | 18 | 29.2 → 45.8 | +16.6 (+56.7%) | 55.1 |
| `output-special` | 191 | 6.077 → 7.421 | 18 | 29.3 → 44.7 | +15.4 (+52.4%) | 50.9 |
| `any-observation-model-1` | 700 | 8.363 → 9.761 | 80 | 29.1 → 63.0 | +33.9 (+116.4%) | 95.3 |
| `content-no-hit` | 0 | 6.130 → 8.198 | 18 | 30.0 → 31.2 | +1.3 (+4.2%) | 38.5 |

All 20 filters matched their expected IDs, order, counts and facets. There were 2,400 measured warm filtered pages, 600 unfiltered control requests and 800 alternating pairs for the indexed adapter check. Warm page reads required no background source requests. The largest upstream response measured for a filtered page was 81,509 bytes. Across the 20 cases the median difference between filtered and unfiltered P50 was +7.46 ms. The model predicate had the highest difference at +33.9 ms. A filter can still cost more than an unfiltered page.

The managed input-and-output search produced 27 matches in 9.86 seconds through the next immediate provider read, with 86 batches in five discovery cycles. Two foreground workers completed 600/600 mixed requests. P95 was 77.9 ms versus 59.6 ms in the December 12 run. The two eight-way burst tests admitted 16 of 64 requests and returned 48 expected busy responses. All six follow-up requests succeeded.

## Investigating the cold timing difference

Several cold results were slower than the separate December 12 run. For example, name matching moved from 3.90 to 5.70 seconds. The following two checks separate the added SQL cost from variation between runs.

- A temporary Go probe alternated the old pending selection and the new bounded revision check on 2,143 candidates with 0, 1,050 and 2,100 rows already prepared. Over 192 pairs the mean was 0.736 → 0.873 ms and P95 was 1.062 → 1.500 ms. After collecting table statistics, 192 more pairs gave 0.710 → 0.813 ms and P95 of 1.041 → 1.098 ms. Both plans limited the pending index to 25 entries and used source primary key lookups. These are SQL and result-read timings. The plans do not measure actual physical rows read.
- A [same-database comparison](evidence/trace-list-review-20261214/paired.json) used a temporary Go test overlay with the preparation methods from [SigNoz b613d7fdf](https://github.com/ob-labs/signoz/commit/b613d7fdf047e49efe687c66c7b2bbdfbe2fa461) and the current tree. It alternated the corresponding Python preparation and snapshot modules from [AI Vision 70188ee8](https://github.com/antgroup/ai-vision/commit/70188ee8ba57683780954ce8c5d3eb56d10fa752) and the current tree. Both used the same HTTP handler, indexed projections and source fixture. The comparison used direct loopback HTTP after a local proxy disconnected during an initial attempt. The interrupted attempt is excluded. Each version had its own preparation key. Four cold pairs per filter alternated which version went first, advancing the upper bound by one millisecond per pair without changing membership. Each pair then ran 25 alternating warm reads per version. Assertions checked IDs, counts, ordering, facets and bounded previews.

| Filter | First usable median, before → after (s) | Warm P50 (ms) | Warm P95 (ms) |
| --- | ---: | ---: | ---: |
| `name-like` | 3.87 → 4.20 (+0.32 s, +8.3%) | 33.38 → 33.97 (+0.59 ms, +1.8%) | 44.41 → 47.32 (+2.91 ms, +6.6%) |
| `input-tail-group-1` | 5.40 → 5.05 (-0.35 s, -6.5%) | 26.11 → 26.39 (+0.27 ms, +1.0%) | 31.70 → 30.50 (-1.20 ms, -3.8%) |
| `any-observation-model-1` | 6.08 → 5.62 (-0.46 s, -7.5%) | 35.13 → 38.01 (+2.88 ms, +8.2%) | 49.90 → 52.37 (+2.47 ms, +5.0%) |

Name matching had the largest cold increase in the same-database check (+0.32 s). Two of four name pairs were faster and two slower, with one 7.00 s observation on the updated version. Input and model medians improved. Warm P50 rose by 0.27–2.88 ms across these three cases. The added batch check runs during preparation only. The small cold sample and separate mixed-load observations leave uncertainty about latency under sustained load. The measurements do not establish a production latency guarantee.

## Verification scope

- Django ran 2,268 tests on the isolated seekdb, including 20 skips and zero failures. The targeted SQLite set passed 164 tests. The CLI preparation tests passed in both query and CLI packages.
- Chromium passed 82 cases across preparation, capacity recovery, environment filtering, token sorting and auto-refresh on `3b5fadc5`. After the time control fix, all 130 cases in those suites plus model pricing passed. The component suites for first-Trace detection used simulated HTTP responses. Focused filter, evidence and localization tests passed.
- Go package tests for `./pkg/modules/aivision` and `./pkg/ingest` and incremental lint passed. The separate `TestOceanBasePreparedTraceListWorkerRecovery` calls the Go storage methods against real seekdb with controlled source revisions. The Python worker tests verify that stale input and rejected publications do not advance local progress.
- These source checks used direct synthetic inserts, controlled organization claims, one route and an empty price catalogue. They do not cover production authentication, OTLP ingestion, historical migration, OceanBase CE, the reporter's original deployment, mixed-version worker pools or a published image.
