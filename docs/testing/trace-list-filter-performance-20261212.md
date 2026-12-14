# Trace list CI and filter performance follow-up

Follow-up for [AI Vision #301](https://github.com/antgroup/ai-vision/pull/301) and [SigNoz #33](https://github.com/ob-labs/signoz/pull/33), addressing [#299](https://github.com/antgroup/ai-vision/issues/299). The [summary-pagination report](trace-list-capacity-20261211.md) records the original reproduction, previous fixes' coverage omission, successful UI evidence, exact quotas and deployment boundaries.

## CI failures and fixes

The first full Django matrix exposed invalid `purpose=[]` / `{}` reaching summary-path selection before parameter validation. Validate parameters first so malformed requests retain the public error contract. Existing facet, diagnosis-reference and OpenAPI fixtures also needed to exercise the new summary path or explicitly select their intended raw reference. These were corrected without relaxing production limits or removing the assertions about results and authorization.

The SigNoz lint gate found new untyped errors, unchecked rollback results and a constant test-helper argument. The follow-up uses the repository's typed invalid-input errors, records intentionally ignored deferred cleanup errors, removes the unused argument and verifies HTTP 400 classification. The lint baseline and lint configuration were not relaxed.

Local evidence:

- [104 affected Django tests passed](evidence/trace-list-filter-performance-20261212/ci-targeted.log).
- [Full Django suite against real SeekDB: 2,243 tests, 20 skipped, successful](evidence/trace-list-filter-performance-20261212/backend-seekdb-full.log). The separate SQLite attempt was unsuitable for this suite and is not passing evidence.
- [All four affected SigNoz packages passed](evidence/trace-list-filter-performance-20261212/signoz-go-tests.log). Opt-in SQL tests skipped without a DSN do not establish database validation; the paired SQL run is separate.
- [Pinned golangci-lint 2.13.2 comparison](evidence/trace-list-filter-performance-20261212/signoz-lint-comparison.json): zero new findings in the four-package Darwin/ARM64 scope. This does not substitute for the hosted Linux lint gate.
- [Eight Chromium scenarios passed](evidence/trace-list-filter-performance-20261212/browser.log). The added interaction case preserves Agent/time/filter scope on page two, resets to page one after a filter change, discards a late old response and makes zero full-detail/IO reads while listing. Responses are fixtures; this is interaction evidence, not database performance evidence.

The [fixed-head production review](evidence/trace-list-filter-performance-20261212/review.md) found no demonstrated blockers. Hosted CI and the final-head reaffirmation are recorded in the two PR descriptions. Local checks above and the SQL benchmark below are separate evidence. Committed logs normalize indentation and trailing whitespace for repository formatting; test output and measurements are retained.

## Filter regression found during review

Prepared-query content detection searched the serialized filter JSON for words such as `input`, `output` and `result`, and treated every keyword as content search. That selected the full content projection for Token fields, metadata values containing those words, and Trace-ID searches. A large Trace with incomplete cached content would then require raw source reads even though its metadata was sufficient.

The fix checks exact predicate field names and the keyword's search type. The [red regression](evidence/trace-list-filter-performance-20261212/content-classification-red.log) reproduces selection of `content_json_v1` for an `input_tokens` predicate; the [green regression](evidence/trace-list-filter-performance-20261212/content-classification-green.log) verifies metadata reuse even with `_contentComplete=false`. Actual content searches retain full-content evaluation before preview truncation. Any-observation predicates still require raw observations when summaries cannot establish their semantics.

## Measurement method and limits

The opt-in fixture uses real SeekDB SQL, production SigNoz HTTP handlers and the actual Django provider. It supplies test organization claims and inserts synthetic telemetry through SQL; it does not exercise production authentication or OTLP ingestion. The isolated database has 4 CPUs / 4 GiB container resources, a 30-second storage-query deadline, and unchanged application/query byte limits. Only its SQL write-packet limit is 64 MiB to insert the >20 MiB source value.

The two-week window contains 2,142 selected Traces and 2,143 physical candidates, including a 360-Span / 23.55 MiB Trace and a single input larger than 20 MiB. The 2,100 additional Traces each contain a 256 KiB input, with independently generated environment, user, scene, tag, status, duration, Token, model and content-match cohorts. The source footprint is 593.24 MiB; the extra cohort attributes account for the difference from the earlier 592.94 MiB fixture.

Each of 20 filter cases checks exact ordered IDs, total counts, all four facets, bounded previews, and absence of complete IO/Span bodies. Each page/limit combination (pages 1 and 2; limits 5 and 20) has three warm-ups and 30 measured public queries. Request counters prove that warm reads do not invoke workers or raw-source endpoints. Clean, fully contained metadata-only preparations must also make zero raw-source calls. Foreground read-model requests must explicitly send `metadata_only=true`.

For the eight directly supported indexed cases, 100 alternating baseline/current adapter pairs follow three warm-ups. The baseline is **only** `read_model.py` from AI Vision `9be8608de4fa2a76814ae6a5aa4402926c0548ad`; both adapters use the **same current SigNoz service**, prices, fields, scope and frozen window. The test verifies identical wire requests, rows, ordering, totals and facets. It reports absolute P50/P95 and the median within-pair difference. This is not an old-deployment end-to-end comparison. Current public-provider latency is measured separately, including current parameter validation and result checks.

The matrix includes the actual page request shape: typed environment/user/status/duration/Span-count/Token predicates plus top-level tags. Scene is hidden from the current picker, but restored URL/state can still carry its any-observation predicate; those cases are explicitly measured as prepared queries, not advertised as direct indexed reads.

Cold first-response latency, background preparation completion and warm pages are separate measurements. Background timing directly drives bounded worker batches, excluding managed-worker polling delay and competing routes. Exact counts/facets/revision checks still scan bounded metadata; prepared requests check the candidate set during registration and page serving. These costs grow with candidate count. No constant-time lookup or physical-index-use claim is made for every predicate.

An [initial harness run](evidence/trace-list-filter-performance-20261212/initial-harness-validation.log) stopped after its six indexed cases because the test requested `total_tokens >= 50`, which violates the existing public minimum of 100. The final matrix uses the supported `total_tokens < 50` predicate and independently validates all 20 cases before SQL execution. The incomplete attempt is not a passing run or a production failure; its 30-pair timings are not the final comparison. [Canonical fixture validation](evidence/trace-list-filter-performance-20261212/filter-canonical-validation.log).

## Final 20-case results

Tested production pair: AI Vision `8fa87f49a0276f10cbee4401c8b1de5010186335` and SigNoz `bd2175aa49c654fb8eb24ec8af47b4793d6fc894`. [Source manifest](evidence/trace-list-filter-performance-20261212/source-manifest.json), [complete SQL log](evidence/trace-list-filter-performance-20261212/stress.log), [machine-readable metrics](evidence/trace-list-filter-performance-20261212/metrics.json).

**20/20 cases and 2,400/2,400 measured public queries passed**. All warm cases made zero worker/source calls. The six metadata-only prepared cases also made zero raw-source calls during cold preparation. Content and any-observation cases still verify sources during background preparation and reuse the result for warm queries; this cost is not eliminated by pagination.

| Filter | Path | Matches | Cold preparation (s) | Warm 20-row P95, page 1 / 2 (ms) | Cold raw-source requests |
| --- | --- | ---: | ---: | ---: | ---: |
| `environment-staging` | read_model | 1050 | 0.000 | 29.93 / 23.82 | 0 |
| `username-1` | read_model | 525 | 0.000 | 49.91 / 61.63 | 0 |
| `tags-odd-and-scene-batch` | read_model | 1050 | 0.000 | 36.47 / 36.91 | 0 |
| `error-duration-desc` | read_model | 280 | 0.000 | 24.02 / 27.50 | 0 |
| `token-minimum-100-desc` | read_model | 105 | 0.000 | 38.92 / 38.63 | 0 |
| `indexed-conjunction` | read_model | 280 | 0.000 | 43.69 / 37.70 | 0 |
| `ui-env-user-filters` | read_model | 525 | 0.000 | 36.37 / 35.21 | 0 |
| `ui-visible-combination` | read_model | 70 | 0.000 | 33.62 / 36.27 | 0 |
| `restored-scene-filter` | prepared_summary | 1050 | 46.423 | 35.98 / 34.94 | 2180 |
| `restored-scene-full-combination` | prepared_summary | 70 | 47.826 | 27.56 / 26.00 | 2180 |
| `low-token-upper-bound-50` | prepared_summary | 210 | 18.655 | 33.26 / 39.97 | 0 |
| `name-like` | prepared_summary | 525 | 18.351 | 40.07 / 41.62 | 0 |
| `input-token-minimum-50` | prepared_summary | 315 | 18.896 | 35.94 / 35.15 | 0 |
| `output-token-minimum-2` | prepared_summary | 525 | 19.357 | 54.52 / 41.99 | 0 |
| `name-like-result-no-hit` | prepared_summary | 0 | 18.184 | 35.24 / 25.67 | 0 |
| `trace-id-keyword-name-order` | prepared_summary | 1 | 23.418 | 26.64 / 44.42 | 0 |
| `input-tail-group-1` | prepared_summary | 300 | 53.868 | 48.57 / 49.55 | 2180 |
| `output-special` | prepared_summary | 191 | 53.964 | 35.27 / 35.07 | 2180 |
| `any-observation-model-1` | prepared_summary | 700 | 46.443 | 39.59 / 40.29 | 2180 |
| `content-no-hit` | prepared_summary | 0 | 54.288 | 22.98 / 22.62 | 2180 |

A/B adapter comparison (100 alternating pairs per row; same current storage):

| Filter | Baseline P95 (ms) | Current P95 (ms) | Median paired current − baseline (ms) |
| --- | ---: | ---: | ---: |
| `environment-staging` | 27.14 | 28.57 | 0.70 |
| `username-1` | 55.18 | 51.50 | 0.34 |
| `tags-odd-and-scene-batch` | 35.33 | 34.97 | 0.32 |
| `error-duration-desc` | 27.01 | 23.98 | 0.16 |
| `token-minimum-100-desc` | 36.32 | 41.85 | 0.42 |
| `indexed-conjunction` | 37.83 | 37.09 | -0.02 |
| `ui-env-user-filters` | 34.17 | 34.77 | 0.20 |
| `ui-visible-combination` | 35.73 | 35.29 | 0.21 |

Across all measured 5/20-row filter pages, upstream transfer was at most **81,509 bytes**. Foreground peak RSS for the entire run was **74.7 MiB**. Indexed baseline/current requests and returned rows/facets/counts are identical; the comparison does not assert uniform P95 improvement or a production latency SLO.

The repeated pressure phase passed **600/600** two-worker queries, P95 **45.90 ms**. Eight-worker bursts produced **16 complete successes + 48 expected busy responses**; recovery passed **6/6**. No foreground raw-source/detail route was used.

An earlier separate run of the original 16 cases also passed (1,920 public queries; 662.14 seconds for the integration). Its [confirmation log](evidence/trace-list-filter-performance-20261212/filter-16-confirmation.log) is retained with its original source identity. The final run adds the four actual UI/request-restoration cases; it supersedes that run for the table above.

## Reproduction

From the companion SigNoz checkout, with an isolated database and the paired AI Vision checkout:

```sh
SIGNOZ_TEST_OCEANBASE_DSN='<isolated DSN>' \
SIGNOZ_TEST_AIVISION_BACKEND='<AI Vision checkout>/ai-vision/aivision-py-be' \
SIGNOZ_TEST_NATIVE_PYTHON='<venv>/bin/python' \
SIGNOZ_TEST_TRACE_LIST_STRESS=1 \
SIGNOZ_TEST_TRACE_LIST_FILTER_STRESS=1 \
go test ./pkg/modules/aivision -run '^TestOceanBasePreparedTraceList$' -count=1 -timeout 20m -v
```

The fixture creates and drops unique tables. It also reruns the large-Trace, wide-window, concurrent admission and recovery checks before the filter matrix. No release artifact, deployment lock, production-history migration or reporter environment is validated by this source test. Both matching backends and the background worker remain required for delivery.
