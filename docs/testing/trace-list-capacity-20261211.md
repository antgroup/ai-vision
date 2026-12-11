# Ordinary Trace list capacity recovery

This local source validation addresses [#299](https://github.com/antgroup/ai-vision/issues/299).
It uses synthetic data, not the reporter's deployment or private telemetry.

## Cause and previous fixes

The list fallback asks `/api/v1/ai-vision/traces/page` for complete Span contents
for the selected page. The storage endpoint limits the encoded response to
24 MiB. A single large Trace can exhaust that budget at both page sizes 20 and
5. The subsequent complete-window fallback can exceed its own response budget.
The frontend previously described all such failures as too many Traces, even
when message bytes were the limiting resource.

Related fixes are present in the tested baseline:

- [#173](https://github.com/antgroup/ai-vision/pull/173), merged as
  `24e04a8a37b8e7506d4930fd6b23f88402b9bd9a`, recovers Trace **details** through
  a bounded call tree and selected-Span reads.
- [#206](https://github.com/antgroup/ai-vision/pull/206), merged as
  `e6b80d14be5cf14ad147b5e29ddcc62b22cf7b84`, streams complete Traces for
  canonical **Session** recovery. Its 16 MiB record limit still requires a
  whole Trace to fit in one record.
- [#215](https://github.com/antgroup/ai-vision/pull/215), merged as
  `d70c82c2088dffbf6333bdb49b6edeca1038ee71`, splits explicitly selected
  **Session member** reads. Its documented `singleSnapshot=false` contract
  deliberately excludes generic Trace lists.

All three merge commits are ancestors of the AI Vision baseline. This is an
uncovered ordinary-list path, not evidence that those fixes were removed.
The reporter's exact deployed revision is unknown. Previous detail and Session
tests did not cover an ordinary list containing a single Trace of this size.

## Change

The companion SigNoz change adds `/api/v1/ai-vision/traces/read-model/recovery`.
It emits bounded individual Span records from the existing repeatable-read
recovery transaction. Django validates the final scope/count proof, computes
full-content predicates and canonical facts per Trace, then returns the ordered
page and matching facets. It reports `queryMode=streamed_trace_recovery`,
`queryContract=native-trace-recovery-v1`, and `singleSnapshot=true`.

Existing 16 MiB record, 64 MiB stream and cumulative request budgets remain.
Older data backends retain the original capacity response. Raw mode, diagnosis,
input evidence and Session member reads retain their existing contracts.
The generic capacity message now describes data volume rather than Trace count
in English, Simplified Chinese and Japanese.

## Tested sources and environment

- AI Vision baseline: `9be8608de4fa2a76814ae6a5aa4402926c0548ad`, plus this
  PR's backend, regression, locale, browser-test and documentation patch.
- SigNoz baseline: `541454b1892598a60fb468052d94271f2ff9b2f5`; tested companion
  commit: `d341ee54e7bc9fdeca886f9d3558bfb0e3d83da5` (recovery endpoint, main API
  registration, generated OpenAPI document and regression tests).
- macOS arm64, Python 3.12, local Go 1.25.7 toolchain, Chromium, and an isolated
  seekdb container from local image ID `39a950d4caf6`.
- The real-database test invokes production SigNoz handlers over HTTP and the
  actual Django provider/client. The test server supplies organization claims;
  production authentication and OTLP ingestion are not exercised by this test.

## Reproduction and results

The real SQL fixture contains 40 Traces, 1,261 Spans and five Sessions. Its
largest Trace contains 360 Spans and 23.55 MiB of encoded attributes, including
large input messages. Projections are unavailable. Both old page requests return
HTTP 413 on the same fixture.

| Page size | Before | After | Total Traces | List response bytes |
| --- | --- | --- | --- | --- |
| 20 | HTTP 413 | 20 rows, complete | 40 | 27,985 |
| 5 | HTTP 413 | 5 rows, complete | 40 | 7,569 |

Global Token ordering, Span-count filtering, task-user/environment facets and
truncated IO previews passed. These are functional checks; the one-off local
timings are not production latency measurements.

The new Django regression failed before the fix and passes afterward. The
targeted 209-test suite covers ordinary lists, Session recovery, pagination,
details, read models, byte budgets, selected reads and input evidence. New cases
reject incomplete streams, wrong counts/scope/time bounds, duplicate Spans,
reordered Traces, mixed Agent identity and records after completion. Unsupported
older servers preserve 3036; busy responses do not trigger recovery.

The complete SigNoz AI Vision module and main API package suites passed
(`go test ./pkg/modules/aivision ./pkg/apiserver/signozapiserver -count=1`).
`go run ./cmd/community generate openapi` completed and produced only the new
recovery route's document block. The route regression first failed with 404; the registered route rejects
unauthenticated GET with 401 and unsupported POST with 405. Tests without a
database DSN skip their real-SQL cases; the fixture above was run separately
with the isolated DSN.

Frontend fixture build, 16 localization tests, scoped ESLint/Prettier checks and
two Chromium scenarios passed (English at 1440 px, Chinese at 390 px). Browser
API responses are fixtures. The browser tests assert the capacity copy and
filter/sort recovery and save `trace-query-capacity-<locale>.png` screenshots.

## Stress results

The same isolated SeekDB fixture was queried through the Go HTTP handlers and
actual Django provider/client, using the existing two-slot admission limits.
Every successful application query asserted exact totals, row counts, the large
Trace's identity and Span count, truncated previews, complete/single-snapshot
metadata and matching task-user/environment facets. The workload alternated
page sizes 20 and 5 with a global Token sort plus Span-count predicate.

| Phase | Requests | Complete successes | Expected busy (3037) | Success P50 | Success P95 | Success max |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Sustained, two workers | 600 | 600 | 0 | 0.638 s | 0.687 s | 0.763 s |
| Application bursts, eight workers | 40 | 10 | 30 | 0.673 s | 0.717 s | 0.717 s |
| Storage bursts, eight workers | 24 | 6 | 18 | 0.223 s | 0.234 s | 0.234 s |
| After overload, two workers | 6 | 6 | 0 | 0.636 s | 0.654 s | 0.654 s |

The sustained phase took 191.316 seconds (3.136 successful queries/second).
The Python process's observed peak RSS was 198.8 MiB across all phases.
No unexpected errors or incomplete successful results occurred. The application
and storage bursts were separate: storage requests bypassed Django admission
to exercise SigNoz's slots directly. Busy requests were not retried. Each later
phase could still acquire slots; six final application queries all succeeded.
The server recorded 643 recovery HTTP requests including rejected storage bursts
and the three initial functional queries, confirming repeated source reads.

These are local source stress results on synthetic data, not a production SLO
or a proof about all long-running workloads. The full command completed in
209.049 seconds including fixture setup and cleanup. The
[raw stress log](evidence/trace-list-capacity-20261211/stress.log) records counts,
timings, response sizes and RSS; the short initial stress run also passed.

## Independent review

Two separate reviews checked the Python consumer and Go producer. No runtime
blockers remained. Review found that the new route's OpenAPI metadata still
advertised ordinary JSON; its raw NDJSON metadata and generated API document
were corrected before submission.

The Python review reran 66 recovery/pagination tests and compared 210 combinations
of filtering, sorting and pagination against `NativeTraceWindow`, including
full-content input search, task-user facets, tags, any-observation predicates,
empty pages and ascending/descending ordering. All responses matched.
The [comparison script](evidence/trace-list-capacity-20261211/recovery-differential.py)
and [result with reviewed source digests](evidence/trace-list-capacity-20261211/recovery-differential.log)
are retained. Run the script from `ai-vision/aivision-py-be` with `PYTHONPATH=.`,
`E2E_SMOKE=0` and `DJANGO_SETTINGS_MODULE=aivision_backend.settings`.

Eight Go failure probes checked count mismatch, SQL row errors, socket write
errors, canceled writes, canceled requests, encoded record overflow before and
after the first Span, and a slow HTTP reader. They returned no completion record
on failure, rolled back transactions and released admission. The unread 12 MiB
HTTP response exited at its one-second write deadline. These probes are retained
as `trace_recovery_failures_test.go` in the companion SigNoz change.

## Browser evidence

These screenshots show the shared Trace list's generic capacity message with
fixture API responses, not the real SQL stress fixture or original deployment.
The existing browser scenario uses a Langfuse-labelled Agent to exercise the
shared native Trace list. The query-capacity copy applies to OpenCode as well.

![English capacity message at 1440 px](evidence/trace-list-capacity-20261211/trace-query-capacity-en-US.png)

![Chinese capacity message at 390 px](evidence/trace-list-capacity-20261211/trace-query-capacity-zh-CN.png)

The [backend log](evidence/trace-list-capacity-20261211/backend-regression.log),
[SigNoz log](evidence/trace-list-capacity-20261211/signoz.log),
[browser log](evidence/trace-list-capacity-20261211/browser.log) and
[localization log](evidence/trace-list-capacity-20261211/i18n.log) record the local checks.

## Repeat and delivery limits

From the paired SigNoz checkout, use an isolated database and the changed Django
source/interpreter:

```sh
SIGNOZ_TEST_OCEANBASE_DSN='<isolated DSN>' \
SIGNOZ_TEST_AIVISION_BACKEND='<checkout>/ai-vision/aivision-py-be' \
SIGNOZ_TEST_NATIVE_PYTHON='<venv>/bin/python' \
SIGNOZ_TEST_TRACE_RECOVERY_STRESS=1 \
go test ./pkg/modules/aivision -run '^TestOceanBaseLargeTraceListRecovery$' -count=1 -v
```

Omit `SIGNOZ_TEST_TRACE_RECOVERY_STRESS` for the short functional reproduction.
The fixture creates and drops uniquely named tables. The existing SigNoz dependency
lock does **not** include the new endpoint: merge/publish the companion change
and update the verified lock before claiming a released deployment is fixed.
OceanBase CE, release images, hosted CI and the original deployment remain
unverified.
