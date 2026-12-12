# Trace list interaction and filter performance follow-up

The paired storage revision is [SigNoz b613d7fdf](https://github.com/ob-labs/signoz/commit/b613d7fdf047e49efe687c66c7b2bbdfbe2fa461). This follows [the previous 20-case run](trace-list-filter-performance-20261212.md) for [AI Vision #299](https://github.com/antgroup/ai-vision/issues/299). The [matching source contracts and limits](../deployment/en/trace-read-model.md#ordinary-list-limits-and-states) apply. The deployment image lock has not changed.

## What the user sees

[Normal list with 42 Traces, including a 360-Span first row](evidence/trace-list-ux-performance-20261212/recovered-list-en-US.png). The browser renders 20 summaries and bounded previews. The browser fixture replays the [previously captured paired response](evidence/trace-summary-pagination-20261212/recovered-page-20.json). The separate SQL test verifies the response contract with the new worker and storage code.

[Waiting during content search](evidence/trace-list-ux-performance-20261212/summary-long-search-zh-CN.png) and [390 px dark mode](evidence/trace-list-ux-performance-20261212/summary-waiting-dark-zh-CN.png). After the first preparation reply, the search dialog closes. Filters remain visible and editable. Stop waiting ends that page's polling. Manual retry retains the frozen window and filters. The shared server job can still serve another tab.

[Offline Trace](evidence/trace-list-ux-performance-20261212/trace-offline-en-US.png) and [offline Session](evidence/trace-list-ux-performance-20261212/session-offline-en-US.png). Disconnection shows a paused request. The tests stop, retry offline and reconnect, then verify a single resumed request per active view. Switching views detaches the previous query in both directions.

[Busy admission](evidence/trace-list-ux-performance-20261212/concurrency-busy-en-US.png), [byte limit](evidence/trace-list-ux-performance-20261212/byte-capacity-en-US.png) and [terminal preparation failure](evidence/trace-list-ux-performance-20261212/summary-terminal-en-US.png) are separate injected states. A query that is preparing never shows a partial page or a zero-result message. The browser makes at most 15 retries. The default delays add up to 122 seconds, plus request time and browser pauses. A three-hour rolling query recovered at virtual second 62 with 10 identical search requests across two automatic refresh ticks and zero extra IO/detail calls. This measures client behavior using a controlled clock.

## What changed in the query path

- Restored scalar scene equality now uses the index of all observation scenes. Conflicting predicates and possibly structured values use the original observation filter. A model predicate can reuse a confirmed single Span. Multiple Spans may have different models.
- The previous worker rejected complete legacy documents that omitted the incomplete-content marker. SigNoz now verifies original keys, source revision, scope, projection context, the complete time window and the content marker. It checks literal input and output keywords against complete lowercase text and returns a boolean with the metadata. A negative answer is as significant as a positive one. Partial content or insufficient evidence requires a source read. The worker still applies all other predicates.
- List pages and facet witnesses share a job across selected summary columns. Up to 25 candidates share a projection preflight, fetch and publication with revision checks. The worker renews the 120-second lease early during slow batches. A changed generation clears previous rows and leases even when the new candidate count exceeds 50,000. Nonmatching rows retain only progress and eligibility data after validation.
- After regular maintenance the managed worker uses the remaining discovery interval for extra full batches with round-robin scheduling and a per-route limit. Previously, 86 batches could incur 85 separate two-second waits. That 170-second figure is a calculation, separate from the measurements below.

## Paired measurements

The opt-in SigNoz test `TestOceanBasePreparedTraceList` ran with both `SIGNOZ_TEST_TRACE_LIST_STRESS=1` and `SIGNOZ_TEST_TRACE_LIST_FILTER_STRESS=1`. It starts real query handlers, uses the Python provider and controlled organization/route configuration, and inserts synthetic data directly into an isolated local seekdb. The fixture includes 593.24 MiB over 14 days plus the original minute, 2,143 physical candidates, 2,142 in the target Agent, a 360-Span Trace with 23.55 MiB of attributes and a separate root input above 20 MiB. Only the fixture's SQL write packet size was raised to 64 MiB. Product quotas were unchanged.

[Measured request counters and timings](evidence/trace-list-ux-performance-20261212/measurements.json) · [SHA-256 of changed source files relative to the prior PR heads](evidence/trace-list-ux-performance-20261212/sources.json) · [Browser results](evidence/trace-list-ux-performance-20261212/chromium.txt)

- All 20 cases, 2,400 warm page requests and 600 matched unfiltered controls passed. No warm request read raw sources. Peak upstream bytes for a measured filtered page were 81,509. The foreground process peaked at 74.4 MiB RSS.
- The restored scene combination returned 70 results in 59 ms. Input search found 300 matches beyond the previews in 6.85 seconds. Per keyword case, raw verification fell from 2,180 requests to 18 (one snapshot and 17 pages). The model filter still verified 80 source requests and returned 700 matches. Every prepared case used 86 publications instead of 2,143.
- A separate input **and** output search using the managed scheduler produced 27 matches and a usable page in 9.35 seconds. It completed 86 batches in five discovery cycles. The first 503 response only acknowledged work.
- Two concurrent workers completed 600/600 requests. Eight-way bursts through the application and storage admitted 16/64 combined and returned 48 expected busy responses. All six recovery reads succeeded. The 20-row wide prepared response read 78,770 upstream bytes and the 200-row page read 728,887. Full details remained outside the list request.
- The eight indexed adapter comparisons passed 800 alternating pairs with identical wire requests and results. Median within-pair latency deltas ranged from −0.16 to +0.55 ms.

### Checking a change in tail latency

The mixed two-worker P95 moved from 45.9 ms in the previous run to 59.6 ms in this one. To separate run-to-run variation from changes in the foreground code, an additional [warm comparison](evidence/trace-list-ux-performance-20261212/warm-comparison.json) alternated the Python `read_model` and `list_preparation` modules at `e990f532` and the current worktree. Both sides used the same current SigNoz service, the same prepared data source, the same provider and the same worker for warm-up. The extra run used a temporary test harness with the same SQL fixture. Ten alternating blocks of 60 requests per version covered mixed indexed and prepared reads at two workers. Seven queries each had 100 alternating pairs after warm-up. Assertions checked identical mixed-page data, facets and totals, expected filtered IDs and counts, and zero background requests during timing. This isolates the foreground change. It does not compare two complete deployments.

| Workload | Requests per version | P50 prior → current (ms) | P50 difference, ms (%) | P95 prior → current (ms) | P95 difference, ms (%) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Two-worker mixed lists | 600 | 35.42 → 36.92 | +1.50 (+4.2%) | 58.92 → 60.67 | +1.75 (+3.0%) |
| tags-odd-and-scene-batch | 100 | 31.36 → 31.93 | +0.57 (+1.8%) | 35.31 → 38.10 | +2.79 (+7.9%) |
| token-minimum-100-desc | 100 | 31.26 → 31.12 | -0.14 (-0.4%) | 34.65 → 35.41 | +0.75 (+2.2%) |
| ui-visible-combination | 100 | 32.34 → 32.62 | +0.28 (+0.9%) | 35.95 → 39.83 | +3.88 (+10.8%) |
| output-token-minimum-2 | 100 | 32.48 → 31.76 | -0.72 (-2.2%) | 35.60 → 35.97 | +0.37 (+1.0%) |
| input-tail-group-1 | 100 | 30.02 → 30.32 | +0.30 (+1.0%) | 37.38 → 39.57 | +2.19 (+5.9%) |
| any-observation-model-1 | 100 | 33.15 → 33.05 | -0.09 (-0.3%) | 47.93 → 44.88 | -3.04 (-6.3%) |
| content-no-hit | 100 | 34.03 → 35.07 | +1.04 (+3.1%) | 68.21 → 66.76 | -1.45 (-2.1%) |

The same-service mixed difference was +1.75 ms (+3.0%) at P95. The seven filter cases had median paired differences from −0.22 to +0.51 ms. Individual P95s varied in both directions, with the largest increase on the visible UI combination (+3.88 ms). The comparison does not establish a uniform improvement in warm latency. The gains are concentrated in preparation time and source traffic.

### Reading the results

Each cold time includes the first request. Where preparation is necessary it also includes starting a separate worker process, driving bounded batches to completion, and fetching the first usable page. The two columns compare one run each of the same deterministic fixture across revisions. They exclude scheduled poll intervals, and the previous helper explicitly requested the preview that the current UI receives automatically. System load varies across runs. Source counts are HTTP requests, including fragments, so they can exceed the number of Traces.

Warm queries use 30 measured requests after three warm-ups for each of pages 1 and 2 at limits 5 and 20. The probe checks exact Trace IDs, order, counts, complete facets, Agent window and preview bounds. For each first page of 20 it alternates filtered requests and unfiltered indexed controls on the same data. The P50 difference is relative to that control. Selectivity, response length, sorting and the prepared-page checks can all affect it. The P95 columns cover filtered requests. A separate comparison alternates only the old Python adapter at `9be8608d` against the new adapter using the same current service on the original eight indexed cases.

| Filter | Matches | Cold first usable page, prior → current (s) | Background source calls, prior → current | Warm P50, unfiltered → filtered (ms) | P50 difference, ms (%) | Warm P95, page 1 / 2 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `environment-staging` | 1050 | 0.058 → 0.055 | 0 → 0 | 28.2 → 27.6 | -0.6 (-2.2%) | 33.6 / 35.2 |
| `username-1` | 525 | 0.062 → 0.074 | 0 → 0 | 24.8 → 25.5 | +0.7 (+2.8%) | 32.4 / 28.5 |
| `tags-odd-and-scene-batch` | 1050 | 0.053 → 0.064 | 0 → 0 | 27.9 → 34.2 | +6.4 (+22.8%) | 51.7 / 55.8 |
| `error-duration-desc` | 280 | 0.043 → 0.055 | 0 → 0 | 30.3 → 25.2 | -5.1 (-16.9%) | 35.3 / 33.7 |
| `token-minimum-100-desc` | 105 | 0.068 → 0.202 | 0 → 0 | 30.7 → 28.8 | -1.9 (-6.2%) | 56.2 / 28.0 |
| `indexed-conjunction` | 280 | 0.073 → 0.063 | 0 → 0 | 28.7 → 30.8 | +2.1 (+7.4%) | 39.9 / 42.5 |
| `ui-env-user-filters` | 525 | 0.065 → 0.056 | 0 → 0 | 27.2 → 28.1 | +0.9 (+3.2%) | 30.7 / 41.3 |
| `ui-visible-combination` | 70 | 0.065 → 0.069 | 0 → 0 | 27.6 → 28.6 | +1.0 (+3.6%) | 34.9 / 33.5 |
| `restored-scene-filter` | 1050 | 46.491 → 0.100 | 2180 → 0 | 28.6 → 35.8 | +7.2 (+25.0%) | 45.7 / 53.2 |
| `restored-scene-full-combination` | 70 | 47.911 → 0.059 | 2180 → 0 | 27.6 → 27.8 | +0.2 (+0.8%) | 31.4 / 50.0 |
| `low-token-upper-bound-50` | 210 | 18.699 → 3.756 | 0 → 0 | 28.0 → 33.5 | +5.5 (+19.5%) | 43.6 / 48.7 |
| `name-like` | 525 | 18.401 → 3.895 | 0 → 0 | 26.8 → 38.7 | +11.9 (+44.3%) | 44.3 / 39.2 |
| `input-token-minimum-50` | 315 | 18.954 → 3.648 | 0 → 0 | 26.5 → 34.1 | +7.6 (+28.6%) | 39.7 / 40.5 |
| `output-token-minimum-2` | 525 | 19.403 → 3.711 | 0 → 0 | 27.9 → 42.1 | +14.2 (+51.0%) | 49.4 / 42.2 |
| `name-like-result-no-hit` | 0 | 18.282 → 3.403 | 0 → 0 | 26.4 → 24.5 | -1.9 (-7.3%) | 49.0 / 45.6 |
| `trace-id-keyword-name-order` | 1 | 23.521 → 3.338 | 0 → 0 | 26.1 → 25.4 | -0.7 (-2.7%) | 27.8 / 27.5 |
| `input-tail-group-1` | 300 | 53.983 → 6.847 | 2180 → 18 | 26.9 → 32.5 | +5.6 (+21.0%) | 37.2 / 50.8 |
| `output-special` | 191 | 54.069 → 6.077 | 2180 → 18 | 25.7 → 28.0 | +2.3 (+8.9%) | 33.0 / 35.2 |
| `any-observation-model-1` | 700 | 46.532 → 8.363 | 2180 → 80 | 28.1 → 42.7 | +14.6 (+52.0%) | 68.2 / 48.8 |
| `content-no-hit` | 0 | 54.372 → 6.130 | 2180 → 18 | 26.8 → 22.6 | -4.2 (-15.6%) | 42.0 / 25.4 |

## Additional checks

At `e3284b99`, local Chromium passed 77 cases using fixture responses, including both view-switch directions, a late Session failure, offline recovery, manual retry, tab changes, stop by keyboard and narrow dark layouts. The 72 focused component and state checks and 16 localization checks passed. Both builds, type and changed-file lint checks passed.

[Hosted browser shard 2](https://github.com/antgroup/ai-vision/actions/runs/48951359384/job/150561611652) exposed a timing race in the test. It advanced the clock after the request arrived but before the browser processed its 503 response. Delaying response 11 by 250 ms reproduced the missing twelfth request. The test now waits for response completion and observes registration of the next retry at the expected delay before advancing. Retry limits and application code are unchanged. The delayed fixture passed 15/15 checks across three workers, then the unmodified fixture passed 60/60 across four workers. The [repeated Chromium results](evidence/trace-list-ux-performance-20261212/clock-regression.txt) cover the updated test.

The Django suite on the isolated seekdb completed 2,259 tests with 20 skips before the structured-scene guard. The targeted suite including that guard passed all 115 tests. The paired SQL run uses the final guard. The four relevant Go packages and incremental lint checks passed. A dedicated Go regression exercises a generation change at 50,001 candidates followed by recovery below the limit. The large SQL fixture does not generate 50,001 Traces.

## Scope

The managed test exercises real preparation, projection maintenance and waiting with one fixed route, an empty price catalogue and a stop signal when storage confirms readiness. It measures through the next immediate provider read. Browser polling can add time before the result is displayed. The fixture does not measure multi-route production load, authentication, OTLP ingestion, historical migration, OceanBase CE, the original reporter environment or a released image.
