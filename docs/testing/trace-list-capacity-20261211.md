# Paginated Trace summaries and bounded IO previews

Local source validation for [AI Vision #299](https://github.com/antgroup/ai-vision/issues/299), paired with [AI Vision #301](https://github.com/antgroup/ai-vision/pull/301) and [SigNoz #33](https://github.com/ob-labs/signoz/pull/33). Synthetic telemetry; the reporter's exact deployed revision and original environment remain unknown.

The [CI and filter-performance follow-up](trace-list-filter-performance-20261212.md) records the later CI fixes, metadata-filter regression, actual UI request shapes and final filter measurements. The measurements and screenshots on this page retain their original tested pair: AI Vision `33206e96de5da2bdc3cbe9cc9acbbc52a376f190` and SigNoz `b78edf1819f4c2ff73fe1ab587b64e461854f429`.

## Result and the pagination gap

Both ordinary paths now return a page of summaries and at most 1,024 Unicode characters per IO preview field. A ready canonical index serves the page directly. Its fallback prepares query-bound summaries in a background process and then reads the selected summary page. List rendering does not fetch full Trace details; opening a Trace uses the existing detail/selected-IO endpoints.

Previously, pagination limited the number of Traces but transferred all Span contents for those Traces. One 360-Span Trace with 23.55 MiB of encoded attributes exhausted the ordinary 24 MiB response even at page size 5; whole-window fallback compounded that problem. The initial patch in this PR split the window into Span records, but still transferred the raw window and retained aggregate/individual-record boundaries. That approach has been removed. Smaller page sizes now actually reduce foreground summary transfer.

| Scenario | Expected result |
| --- | --- |
| A ready 20-row page containing the 23.55 MiB Trace | Successful populated list and bounded previews; no capacity message |
| A cold query requiring full-content or boundary recovery | `3039` preparing; background work completes, then the same query returns a full page |
| A two-week window containing 2,142 selected Traces and 592.94 MiB physical source footprint | Successful summary pages despite exceeding the old 512 MiB whole-window boundary |
| Actual concurrent admission saturation | `3037` busy; complete successes or explicit rejection, then successful retry after load ends |
| A preparation/source/cache bound is exceeded | Explicit terminal failure, no partial/empty successful list |

The normal screenshot below is the repaired outcome. Preparation and protection screenshots are separately injected browser protocol cases, not evidence that the representative large Trace still fails.

## Previous fixes and coverage omission

These fixes are all ancestors of baseline `9be8608de4fa2a76814ae6a5aa4402926c0548ad`:

- [#173](https://github.com/antgroup/ai-vision/pull/173), merge `24e04a8a37b8e7506d4930fd6b23f88402b9bd9a`: oversized **Trace details**, through a bounded call tree and selected-Span reads.
- [#206](https://github.com/antgroup/ai-vision/pull/206), merge `e6b80d14be5cf14ad147b5e29ddcc62b22cf7b84`: canonical **Session** recovery using whole-Trace records, still requiring a Trace to fit one 16 MiB record.
- [#215](https://github.com/antgroup/ai-vision/pull/215), merge `d70c82c2088dffbf6333bdb49b6edeca1038ee71`: explicitly selected **Session members**, with `singleSnapshot=false`; generic ordinary lists were excluded deliberately.

Their coverage did not include ordinary list pagination over large content. This was a missing path and a remaining list design gap, not evidence that those fixes were removed. Session recovery is restored to its baseline implementation in this revision; the superseded generic Span-stream route is removed.

## Preparation and consistency

The preparation key binds organization, Space, optional physical owner/product and Agent, frozen time bounds, canonical/price context, normalized predicates, fields and ordering. It excludes page/limit, so paging reuses the prepared result. Optional-Agent requests retain whole-authorized-scope semantics. `3039` exposes frozen `data.from`/`data.to`; clients with omitted time bounds copy those into retries instead of creating a new moving-window task. `query_id` is diagnostic, not a public authorization bypass.

The managed background worker reuses a valid clean projection when it has sufficient content and is entirely inside the selected window. Otherwise it reads a complete Trace through existing bounded source pages, applies the selected Span time window and canonical full-content predicates, then discards original content after deriving the row. The input-tail test matches text beyond 20 MiB while returning only a 1,024-character preview. Standard Token/cost semantics, root selection, any-observation predicates, sort order and facets remain canonical.

SigNoz checks the complete candidate set, source revisions and maintenance generation when serving each page inside one repeatable-read transaction. Changed/new/deleted candidates refresh incrementally; unchanged prepared rows remain reusable. Lease/CAS checks reject stale workers and stale terminal failures. No partial cache is returned as success. Completed/expired jobs can be evicted to admit new queries; a prepare/page eviction race is retryable `3039`.

The standard backend launcher supervises the maintenance worker. A separately started source web server must run `python manage.py maintain_trace_read_model` with the same configuration. Without any routable enrolled Agent, existing authorization/routing rejects the request before a job can be created; the worker does not gain broader access.

## Exact quotas and protection boundaries

**1 MiB = 1,048,576 bytes.** These are source-code query protections, not ingestion/retention quotas, physical-disk quotas or hard RSS ceilings. All applicable limits must hold. The previous whole-window 512 MiB/16 MiB source limits and 64 MiB Span-stream body are no longer ordinary foreground fallback limits.

| Guard | Value | Boundary |
| --- | --- | --- |
| Returned page | 1–200 rows; API default 50, browser default 20 | Both ready and prepared ordinary lists |
| IO preview | 1,024 Unicode characters per serialized field | Display only; complete-content predicates execute before truncation |
| Prepared row | 64 KiB encoded publication envelope; 2,048-byte binary sort key | JSON escaping counts; arbitrary raw attributes and complete IO are excluded |
| Query specification | 64 KiB | Bound query registration; not a raw telemetry allowance |
| Prepared candidates | 50,000 physical candidate Traces per job | Authorized source timestamp overlap, before canonical Agent/content filtering |
| Prepared cache | 256 MiB encoded row envelopes per job; 8 cached jobs per organization/Space | Logical payload, not total disk size; completed/expired jobs may be evicted for a new query. Eight active preparations cause busy rejection |
| Preparation lifecycle | 15-minute idle expiry; 120-second worker lease | New row publication renews idle expiry. Expired unfinished results remain eligible for retry-tombstone retention for one hour unless evicted; cleanup runs on registration, not a timer; page reads do not extend a lease |
| Background batch | At most 25 candidates | Reusable content at most 2 MiB per projection and below 16 MiB per batch; otherwise use bounded per-Trace source reads |
| Background source | 2 MiB source page, 1,280 KiB fragment budget, 128 Spans/page; 128 MiB complete Trace; 32 MiB raw Span; 100,000 Spans/Trace | Existing source-reader protections; a single oversized Trace can still fail preparation. These are not whole-window byte caps |
| Prepared page | 16 MiB encoded response, including metadata/facets | A large facet set or bounded rows can still hit the limit; this producer terminal state maps to public HTTP 409 / `3040` (`preparation_page_payload_limit`), not direct `3036` |
| Django upstream JSON / request | Default 32 MiB per response / 64 MiB cumulative request | `AIVISION_TRACE_RESPONSE_MAX_BYTES` / `AIVISION_TRACE_REQUEST_MAX_BYTES`; `AIVISION_TRACE_PROJECTION_MAX_BYTES` defaults to 192 MiB per background source batch (one Trace here), counting decoded upstream JSON/base64/framing; resets between Traces and never overrides an existing HTTP budget |
| Foreground admission | Default 2 active queries per Python process (`AIVISION_TRACE_QUERY_CONCURRENCY`); fixed 2 participating reads per SigNoz process | Shared pools across requests/tenants, not cluster-wide quotas or requests per second; busy requests are rejected without queueing |
| Deadline / range | Default 30-second storage query; prepared fallback range `min(configured range, 31 days)` | Ready indexed pages retain the configured range (default 93 days). Client connection/read inactivity timeout is 30 seconds; preparation is multiple bounded requests, not one 30-second operation |

Page size reduces foreground row bytes. It does not remove background work needed for exact content filters/counts/facets. A 50,000-candidate ceiling does not promise all rows fit the 256 MiB logical cache. The 8-job bound is shared per organization/Space; physical disk includes schema/index overhead. An oversized single Trace can still exceed existing source-reader limits. Raising a Django environment budget does not raise fixed SigNoz limits.

| Public state | Browser behavior |
| --- | --- |
| `0`, `read_model` or `prepared_summary` | Render the verified page and previews; details load only on interaction |
| HTTP 503 / `3039`, `Retry-After: 2` | Show preparing, at most 15 retries after the initial attempt with the same frozen query, then manual Retry; not a strict 30-second total deadline |
| HTTP 409 / `3040` | Terminal preparation failure with a reason; no automatic retry |
| HTTP 413 / `3036` | Direct byte protection; no partial successful page or automatic retry |
| HTTP 429 / `3037`, `Retry-After: 1` | One ordinary retry, then generic load-error and manual Retry |
| `3035` | Invalid scope/revision/count/proof remains a visible error |

The CLI handles `3039` only for ordinary `traces/list`, preserving returned frozen time bounds for retries and subsequent pages/export. It is bounded by 61 attempts and a two-minute overall deadline; terminal errors and other endpoints do not enter this preparation retry loop.

## Real SQL fixture and pressure results

The fixture runs actual SigNoz production handlers over HTTP and the actual Python client/provider against local SeekDB 1.4.0.0. Source rows are inserted through SQL and organization claims are supplied by the test. Foreground and background Python processes are separate. Database container: 4 CPUs, 4 GiB; storage query deadline: 30 seconds; configured range: 31 days. No app/query byte quotas were raised.

To insert the single 20 MiB source value, the **isolated fixture database's** SQL write packet setting was raised from 16 MiB to 64 MiB. An initial fixture-wide product UPDATE hit SeekDB's unchanged 10-second SQL statement timeout; the fixture now inserts the correct dimension directly, without a whole-table rewrite. These setup changes are not evidence of production OTLP ingestion or production migration performance.

Data includes the original 40 Traces / 1,261 Spans / 5 Sessions, a 360-Span / 23.55 MiB Trace, a >20 MiB single-Span input with a unique tail match, a Trace crossing the selected boundary, another Agent in the same Space, and another Space. An additional 2,100 Traces each carry a 256 KiB input over 14 days. The selected wide query has **2,142 Traces**, the physical scope has **2,143 candidates**, and measured source footprint is **592.94 MiB** (selected source columns plus the existing per-Span allowance).

Measurements for that original pair are recorded in [the paired SQL/stress log](evidence/trace-summary-pagination-20261212/stress.log). The source identity is recorded by [SHA-256 manifest](evidence/trace-summary-pagination-20261212/source-manifest.json); it lists tested implementations, not generated docs or screenshots.

| Phase | Result | Transfer / time / memory |
| --- | --- | --- |
| Cold two-week preparation | 2,143 candidates published, no conflict/failure | 47.308 s; background peak RSS 192.1 MiB |
| Prepared page, 5 / 20 / 200 rows | Exact total 2,142 | Upstream 25,851 / 77,527 / 698,474 bytes; final JSON 16,307 / 59,613 / 584,980 bytes |
| Ready indexed page, 20 rows | Same total, IDs and facets | 84,742 upstream bytes; 58,750 final JSON bytes |
| Canonical background indexing | 2,143 published | 69.613 s; background peak RSS 275.0 MiB |
| Prepared fallback reusing clean projections | 2,143 published | 20.377 s; background peak RSS 68.8 MiB |
| Sustained two-worker mixed indexed/prepared reads | **600/600 successful** | 9.352 s total; P50 33.4 ms, P95 50.8 ms, max 100.9 ms |
| Eight-worker application bursts | 10 complete + 30 expected busy | 40 requests, no unexpected/partial successes |
| Eight-worker storage bursts | 6 complete + 18 expected busy | 24 requests, no unexpected/partial successes |
| After overload | **6/6 successful** | Slots reusable; no busy or unexpected error |
| Foreground process, entire test | **65.4 MiB peak RSS** | Zero raw page/window/recovery/detail calls |

Total final integration duration: 225.96 seconds (229.143 seconds for the Go package invocation). Background phases directly invoke the production batch functions in a tight loop; their timings exclude the standard managed worker's polling delay and competing routes.

Assertions cover disjoint second pages, limits 5/20/200, exact totals/facets, Token ordering and Span-count predicates, full-content tail matching, boundary root/Span selection, other-Agent/Space isolation, optional Agent, fixed default-window retry, and parity between indexed and prepared results. Foreground HTTP calls are restricted to `/read-model/page`, `/list-prepare` and `/list-page`; the test rejects any raw page/window/recovery/detail call. Every page checks preview length and absence of full IO/Span/payload fields.

These measurements are local observations, not production SLOs. Background RSS is reported separately from foreground RSS; moving source work out of request workers does not eliminate its cost.

## Review and other checks

- Django affected regression suite: **279 passed**, including new preparation, optional-Agent, frozen-window, eviction, source scope and CAS cases. [Log](evidence/trace-summary-pagination-20261212/backend.log).
- Independent consumer review reran **27 preparation tests** and checked canonical filtering/sorting, lifecycle and UI behavior. Independent producer review checked tenant isolation, candidate/revision/generation proof, limits and eviction. Findings concerning optional Agent, moving default windows, stale failure publication and completed-cache admission were fixed before final validation.
- SigNoz: **15 new prepared regressions** and all four affected packages pass. [Log](evidence/trace-summary-pagination-20261212/signoz.log). The opt-in SQL fixture was actually run separately; unit-package skips without a DSN do not count as SQL validation.
- Frontend: production and fixture builds, typecheck and scoped lint passed; **281 preview/evidence tests**, **255 filter tests**, **16 localization tests** passed. [Build](evidence/trace-summary-pagination-20261212/frontend-build.log), [evidence](evidence/trace-summary-pagination-20261212/frontend-evidence.log), [filters](evidence/trace-summary-pagination-20261212/frontend-filters.log).
- **7 Chromium scenarios passed**: normal captured result in English/Chinese; preparing-to-ready and on-demand detail in English/Chinese/Japanese; finite retry/terminal/manual retry; filter changes cancel old preparation retries. [Log](evidence/trace-summary-pagination-20261212/browser.log).
- CLI full-suite checks and final affected-package reruns passed; see the [CLI validation record](evidence/trace-summary-pagination-20261212/cli-validation.md). [Independent review findings and disposition](evidence/trace-summary-pagination-20261212/review.md), final diff and local-link checks are clean. No GitHub approval is inferred from local agent review.

## Browser evidence

### Normal successful large-Trace list

This is a replay of the real SQL → SigNoz → Django response for the one-minute slice: **42 total**, **20 rows**, the **360-Span first row**, and IO previews enabled. Browser authentication/configuration are fixtures. Synthetic text and usage-overlap badges belong to test data; they are not capacity failures.

![Successful summary list](evidence/trace-summary-pagination-20261212/recovered-list-en-US.png)

[Chinese successful list](evidence/trace-summary-pagination-20261212/recovered-list-zh-CN.png) · [20-row response](evidence/trace-summary-pagination-20261212/recovered-page-20.json) · [5-row response](evidence/trace-summary-pagination-20261212/recovered-page-5.json).

### Preparation, terminal and overload states

The following states are injected separately to test browser behavior. They are **not** screenshots of the representative large Trace failing. Browser assertions verify zero IO/detail calls before a row click and exactly one detail call followed by rendered detail after clicking.

![Preparing state, Chinese](evidence/trace-summary-pagination-20261212/summary-preparing-zh-CN.png)

[English preparing](evidence/trace-summary-pagination-20261212/summary-preparing-en-US.png) · [Japanese preparing](evidence/trace-summary-pagination-20261212/summary-preparing-ja-JP.png) · [Terminal preparation failure](evidence/trace-summary-pagination-20261212/summary-terminal-en-US.png) · [Byte protection](evidence/trace-summary-pagination-20261212/byte-capacity-en-US.png) · [Concurrent admission protection](evidence/trace-summary-pagination-20261212/concurrency-busy-en-US.png).

Actual admission rejection and recovery are established by the separate eight-worker SQL/HTTP stress. Actual byte/cache/source/lease rejection is covered by producer/consumer tests; injected browser errors alone do not establish server enforcement.

## Reproduction and delivery limits

From the paired SigNoz checkout, against an isolated database:

```sh
SIGNOZ_TEST_OCEANBASE_DSN='<isolated DSN>' \
SIGNOZ_TEST_AIVISION_BACKEND='<AI Vision checkout>/ai-vision/aivision-py-be' \
SIGNOZ_TEST_NATIVE_PYTHON='<venv>/bin/python' \
SIGNOZ_TEST_TRACE_LIST_STRESS=1 \
SIGNOZ_TEST_TRACE_LIST_CAPTURE='<AI Vision checkout>/docs/testing/evidence/trace-summary-pagination-20261212' \
go test ./pkg/modules/aivision -run '^TestOceanBasePreparedTraceList$' -count=1 -timeout 20m -v
```

Omit `SIGNOZ_TEST_TRACE_LIST_STRESS` for the short functional case. The fixture creates/drops unique tables. The capture option exports real bounded provider pages; no overlay helper or raw-data capture is needed. Build the frontend fixture and run `nativeTraceCapacityRecovery.spec.ts` and `nativeTracePreparation.spec.ts` for browser replay.

Both backends must be upgraded together; the current SigNoz artifact lock does not contain this prepared-list contract. Publish/validate that artifact and update the lock before deployment acceptance. Keep #299 open for delivery. Ordinary lists now reject explicit full-IO field selection and untyped dynamic fields/filter/sort with `3027`; use detail/IO endpoints or explicit raw mode respectively. External Langfuse, raw diagnostics, input evidence and selected Session members keep their existing contracts.

Production authentication, OTLP ingestion, the reporter's deployment, OceanBase CE, release images and hosted CI are not established by these local runs. Background cache schema/startup paths are tested, but a large production-history upgrade is not. Historical Span-stream evidence remains under `trace-list-capacity-20261211/` for the earlier commits only; it is superseded by this report's current summary-pagination evidence.
