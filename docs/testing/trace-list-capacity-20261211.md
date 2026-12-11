# Ordinary Trace list capacity recovery

This local source validation addresses [#299](https://github.com/antgroup/ai-vision/issues/299).
It uses synthetic data, not the reporter's deployment or private telemetry.

## What succeeds and what remains protected

| Scenario | Final API outcome | Expected visible result |
| --- | --- | --- |
| The 40-Trace fixture, including the 360-Span / 23.55 MiB Trace | Success after automatic Span-stream recovery | A populated list, 40 total Traces, and input/output previews; no capacity error |
| A query that still exceeds a record, stream or cumulative byte budget | HTTP 413 / 3036 | The capacity message asks the user to shorten the time range |
| More concurrent queries than the admitted slots | HTTP 429 / 3037, `Retry-After: 1` | After one automatic retry, the existing load-error message and Retry button; retry succeeds once capacity is available |

The first row is the behavior fixed by this change. The two error states below
are deliberately injected browser protection cases, not the outcome of querying
the repaired 23.55 MiB fixture. Byte capacity and concurrent admission are
different protections; the 8-worker stress results exercise the latter.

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

## Exact quotas and protection boundaries

These values describe the tested source combination, not an inspected production
configuration. **1 MiB = 1,048,576 bytes.** All applicable checks must pass;
count limits are ceilings, not a promise that those counts fit the byte budgets.
This fix changes the framing and recovery path, not the quota values.

| Layer / unit | Limit | What is counted and where it applies |
| --- | --- | --- |
| SigNoz ordinary page/window JSON | **24 MiB** per response | Encoded page plus facets/envelope, or the ordinary complete-window response; this is the old path that the fixture exceeds |
| SigNoz source preflight | **50,000 Traces**, **500,000 Spans**, **512 MiB** source footprint per selected window; **16 MiB** source footprint per Span | All candidate rows in the physical scope, before canonical Agent/content filtering and pagination; fixed code limits |
| SigNoz recovery record | **16 MiB** per encoded NDJSON record, **including newline** | One complete Span plus its record wrapper; JSON escaping and framing count, so a source Span below 16 MiB can still exceed the encoded limit |
| SigNoz recovery stream | **64 MiB** response body | Span records plus completion/framing; **35 bytes** are reserved for a terminal capacity-error record, leaving **67,108,829 bytes** for normal records including completion; fixed code limit |
| Django recovery decoder | **16 MiB** per JSON line excluding newline; **64 MiB** per decoded stream including delimiters | Hard-coded checks on HTTP body bytes after content decompression, before JSON parsing; the producer's newline-inclusive record cap is stricter |
| Django cumulative request budget | **64 MiB** by default | `AIVISION_TRACE_REQUEST_MAX_BYTES=67108864`; metered decoded upstream body chunks across reads/fallbacks in the same request/budget scope. Recovery gets only the remainder, not a fresh 64 MiB |
| Django ordinary JSON response decoder | **32 MiB** by default | `AIVISION_TRACE_RESPONSE_MAX_BYTES=33554432` per upstream JSON response. Successful NDJSON recovery uses its own stream limits instead; it still shares the cumulative request budget |
| Django count/identity validation | **100,000 Spans per Trace**; **50,000 Traces / 500,000 Spans per stream** | Independent consumer guards, checked before filtering other Agents; an over-limit/malformed stream is rejected as invalid contract (`3035`), not accepted as a partial result |
| Django admission | **2 active queries per Python process** by default | `AIVISION_TRACE_QUERY_CONCURRENCY=2`; shared process pool, not per user/Space. The HTTP slot remains held through rendering and response close |
| SigNoz admission | **2 participating native queries per SigNoz process** | Fixed shared pool across participating endpoints/tenants, not two extra recovery slots; immediate busy rejection, no admission queue |
| SigNoz deadline / time range | **30 seconds** by default; effective range **min(configured range, 31 days)** | `telemetrystore.oceanbase.query_timeout` and `max_query_range`; range configuration defaults to 93 days but this path also enforces a hard 31-day validator. An earlier parent deadline/cancellation wins |
| Django recovery HTTP timeout | **30 seconds** for connection/read inactivity | Not a 30-second wall-clock deadline for the entire multi-attempt application query |
| Public list page | **1–200 rows**, API default **50**, browser default **20** | Page size limits the returned page, not the recovery source window |
| List IO preview | **1,024 Unicode characters** per serialized IO preview field | Display truncation only; full-content predicates run before raw observations are discarded. Stored telemetry is not truncated |

**Source bytes are not message bytes.** The SQL source-footprint estimate sums
`OCTET_LENGTH` for 16 selected variable-width columns (including attributes,
resources, events, links and payload), plus **6,144 bytes per Span** of framing
and scope allowance. The 512 MiB source ceiling is not a 512 MiB transport
allowance. Likewise, the fixture's 23.55 MiB measures encoded attributes; it is
not the size of a single Span record or the final browser list response.

**The whole candidate window consumes the recovery budget.** Its physical scope
is organization, Space, optional collector user, configured product and frozen
time range. Canonical Agent identity and list predicates are applied afterward.
The recovery request contains no page/limit or content predicates, so reducing
page size from 20 to 5, or narrowing only a displayed-content filter, does not
necessarily reduce recovery bytes. A smaller time range can reduce the source
window. All scope and Agent checks remain enforced before publishing results.

**The first exhausted guard wins.** For example, if earlier metered reads have
consumed 20 MiB of Django's 64 MiB request budget, recovery has at most 44 MiB
remaining even though its individual stream cap is 64 MiB. An already exhausted
request budget disables recovery. Byte checks happen as chunks/records are read;
they are not exact socket-byte or allocation limits. Raising a configurable
Django budget does not change SigNoz's fixed source/record/stream limits.

**Concurrency is not QPS or a cluster quota.** The standard launcher uses one
Gunicorn worker with four threads, sharing its two application admission slots.
Additional Python workers/replicas each have their own pool; SigNoz replicas
also have independent pools. The two layers do not add up to four guaranteed
end-to-end queries. Neither layer provides per-user fairness or a global queue.

**Failures never become truncated success.** Before streaming, storage capacity
failure returns HTTP 413. Once headers/body have started, the storage HTTP status
remains 200 and capacity exhaustion emits an NDJSON error record without
completion; Django discards the entire stream and returns HTTP 413 / 3036.
Normal EOF without completion, mismatched scope/counts or invalid identities
fails validation (`3035`, currently HTTP 400). An explicit capacity-error record
maps to `3036`; transport failures follow the existing transport-error path.
Admission rejection returns HTTP 429 / 3037 with
`Retry-After: 1`. Cancellation/deadline failures close the stream and release
transactions/admission; they are not successful pages or guaranteed 3036 errors.

These are read/transport/concurrency guardrails, not ingestion or retention
quotas. There is no corresponding hard **process RSS** or **final Django response
size** cap in this recovery implementation. Python still regroups one whole
Trace, retains canonical rows (which may include full canonical IO/attributes
until final page projection) and allocates parsed objects. The measured
198.8 MiB peak RSS is not a configured memory ceiling. Database work, proxies,
deployment memory and deadlines can reject a query that is below the byte caps.
The separate 192 MiB background-projection budget does not raise this ordinary
HTTP query budget.
The functional/stress fixture used a **60-second server timeout** and
**48-hour configured range**, with a **one-minute data window**; these test values
are not the production defaults or a test of the 31-day boundary.

Source references: [source footprint](https://github.com/ob-labs/signoz/blob/d341ee54e7bc9fdeca886f9d3558bfb0e3d83da5/pkg/modules/aivision/trace_transport.go#L11),
[stream and preflight](https://github.com/ob-labs/signoz/blob/d341ee54e7bc9fdeca886f9d3558bfb0e3d83da5/pkg/modules/aivision/session_recovery.go#L16),
[storage slots](https://github.com/ob-labs/signoz/blob/d341ee54e7bc9fdeca886f9d3558bfb0e3d83da5/pkg/modules/aivision/trace_page.go#L720),
[server defaults](https://github.com/ob-labs/signoz/blob/d341ee54e7bc9fdeca886f9d3558bfb0e3d83da5/pkg/telemetrystore/config.go#L79),
[hard range validator](https://github.com/ob-labs/signoz/blob/d341ee54e7bc9fdeca886f9d3558bfb0e3d83da5/pkg/modules/aivision/native.go#L892),
[Django budgets](../../ai-vision/aivision-py-be/apps/core/trace_query/memory_budget.py),
[decoder/proof validation](../../ai-vision/aivision-py-be/apps/core/trace_query/signoz/session_recovery.py),
and [per-Trace regrouping](../../ai-vision/aivision-py-be/apps/core/trace_query/signoz/trace_recovery.py).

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

### A. Normal result: the large Trace is visible

The frontend renders a captured response from the real SeekDB fixture through
the SigNoz HTTP handlers and Django provider. The response was replayed for
these browser screenshots; browser authentication/configuration remain fixtures.
This is not a browser connected to the original deployment.

The UI shows **40 total Traces**, the first row has **360 Spans**, and
**Show inputs and outputs is enabled**. The response contains 20 rows and the
test verifies `complete=true`, `singleSnapshot=true`,
`queryMode=streamed_trace_recovery` and a truncated input preview. The synthetic
message text and usage-overlap badges come from the fixture.

![Recovered OpenCode list, English](evidence/trace-list-capacity-20261211/recovered-list-en-US.png)

![Recovered OpenCode list, Chinese](evidence/trace-list-capacity-20261211/recovered-list-zh-CN.png)

The [captured 20-row response](evidence/trace-list-capacity-20261211/recovered-page-20.json)
and [five-row response](evidence/trace-list-capacity-20261211/recovered-page-5.json)
are unmodified provider results using the frontend's list fields plus
`ioPreview`. The earlier response-size measurements used the smaller field
selection in the functional/stress test. See the
[capture log](evidence/trace-list-capacity-20261211/capture.log).

### B. Byte-budget protection: HTTP 413 / 3036

This negative browser case injects HTTP 413 / 3036. It demonstrates the message
when recovery cannot fit within the remaining limits, such as an individually
oversized Span or an exhausted total byte budget. It does **not** show the
normal large-Trace fixture failing. The page uses time ordering, shows no
partial rows and does not automatically retry. The Go/Python regressions test
the actual record and cumulative-byte rejection separately.

![Injected byte-capacity protection, English](evidence/trace-list-capacity-20261211/byte-capacity-en-US.png)

[Chinese byte-capacity screenshot](evidence/trace-list-capacity-20261211/byte-capacity-zh-CN.png).

### C. Concurrent admission: HTTP 429 / 3037

This negative browser case injects HTTP 429 / 3037 with `Retry-After: 1`.
After one automatic retry, the current UI displays its generic load-error
message and a **Retry** button; it does not have dedicated busy wording.
The test then restores the successful captured response, clicks **Retry** and
verifies that all 20 rows, including the 360-Span Trace, reappear. The real
8-worker stress test separately verifies server-side rejection and slot reuse.

![Injected concurrent admission protection, English](evidence/trace-list-capacity-20261211/concurrency-busy-en-US.png)

[Chinese concurrent-admission screenshot](evidence/trace-list-capacity-20261211/concurrency-busy-zh-CN.png).

Both English and Chinese browser sequences passed; the
[state-test log](evidence/trace-list-capacity-20261211/browser-states.log) records
the run of `nativeTraceCapacityRecovery.spec.ts`. The earlier generic-copy
screenshots remain as historical fixture evidence, not the primary fix result.

### Capture and replay

The [capture helper](evidence/trace-list-capacity-20261211/capture-recovery.py)
creates a temporary Go test overlay, adding only response export to the real SQL
fixture. It leaves the SigNoz checkout unchanged:

```sh
python3 docs/testing/evidence/trace-list-capacity-20261211/capture-recovery.py \
  '<SigNoz checkout>' '<temporary output directory>'
```

Pass the resulting `overlay.json` via `go test -overlay ...` to the short
functional command below. Copy the exported JSON into this evidence directory,
then run `nativeTraceCapacityRecovery.spec.ts` against the fixture frontend build.
The recorded successful responses do not contain the raw 23.55 MiB telemetry.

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
