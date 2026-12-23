# Concurrent telemetry import validation, 2026-12-23

The sustained multi-batch runs on All-in-One seekdb and OceanBase CE each
met all 13 release budgets for [Issue #313](https://github.com/antgroup/ai-vision/issues/313)
and the [RFC 0005 concurrent workload](../rfcs/0005-langfuse-history-migration.md#concurrent-workload).
All accepted live Traces became queryable. On both stores the browser opened a
verified historical Trace while later deliveries were pending and reopened it
from Results. Separate restart and replay runs reconciled against the frozen manifests.

## Scope, tested revision, and evidence separation

The scale-48 live runs tested application revision `98d2868faf741f9c07ab121687bf31d9d3b1d82a`.
The initial scale-12 pilots tested `5274b068e5bb4485935d8275d4530cd61fcb1f85`.
Both were manual local runs on macOS Apple Silicon `arm64` with a Docker Desktop
Linux VM configured for 10 CPUs and 7.75 GiB RAM. A synthetic Langfuse v3 fixture
ran on the host. The deployment used the live import worker, collector, storage,
native reads, Chromium UI, and AgentLens.

| Store | Database version | Deployment limits |
| --- | --- | --- |
| All-in-One seekdb | `5.7.25-OceanBase seekdb-v1.4.0.0` | Container capped at 2 CPUs and 6 GiB RAM |
| OceanBase CE | `5.7.25-OceanBase_CE-v4.3.5.6` | `mini` with `OB_MEMORY_LIMIT=6G` (aivision_unit: 3G RAM, MAX_CPU=4, MIN_CPU=2). Backend and data-backend each have 1536 MiB. |

| Component | Store | Sustained-run image reference and digest |
| --- | --- | --- |
| All-in-One | seekdb | `local/all-in-one:pr313-rev2` |
| Database | OceanBase CE | `ghcr.io/oceanbase/oceanbase-ce:4.3.5.6-106000012026040916` (`sha256:31086a6900c21c479c2bcd942b6a28c53b17a51f4e9b9eb8eafcc596adfcd2e3`) |
| Backend | Both | `local/backend:pr313-rev2` |
| Frontend | Both | `local/frontend:pr313-rev2` |
| Data backend | Both | `ghcr.io/antgroup/ai-vision/data-backend:latest` (`sha256:44f98a080392e076784cc2b01b85f0265a731be7273b9ae25edb018fc0bb3280`) |
| Diagnosis | Both | `ghcr.io/antgroup/ai-vision/diagnosis:latest` (`sha256:5bf00fe24061f4c64661cae37704996964e57b47e54fab25448cfc5058590c51`) |
| Ingest gateway | Both | `ghcr.io/antgroup/ai-vision/ingest-gateway:latest` (`sha256:fe93e5c83dcf2f3dbff64fff9ac463862eb79edaff159abca420d13afb0692e4`) |

Local builds are recorded by tag. The [pilot receipt](evidence/telemetry-import-concurrent-20261223/pilot-runs.json)
records its All-in-One image as `local/aiv-all-in-one:pr313-5274b068-arm64`,
assembled with base `aiv-all-in-one:0.6.1-daily.20261207-arm64`.
The [seekdb summary](evidence/telemetry-import-concurrent-20261223/aio-seekdb-summary.json) and
[OceanBase CE summary](evidence/telemetry-import-concurrent-20261223/oceanbase-ce-summary.json) contain the sustained-run receipts.

Django loopback unit tests cover the harness and importer separately from
the live measurements. Hosted CI results are outside the scope of these
receipts. Unverified scope includes Linux `amd64` hardware, multi-node
production clusters, external Langfuse v3 over a WAN, higher live and read
concurrency, and multi-hour backfills.

## Frozen sample and history-origin persistence

Both stores imported the frozen UTC interval [`2026-12-15T00:00:00Z`, `2026-12-17T00:00:00Z`),
within the previous week relative to December 23, 2026. At scale 48 the
manifests contain 432 source Traces, of which 384 are deliverable and 48 have
zero observations. The deliverable set has 672 Spans and 811,200 known tokens.
The sample includes 48 missing-usage Traces and 96 window-bounded Scores left
behind. Both stores use dataset SHA-256
`535b7c7da9cb052162b117aff2616e90e8f939503df161ffe06c6ffac3838d9f`.
Mapped IDs are scoped to the source origin and target Agent.
[Seekdb manifest](evidence/telemetry-import-concurrent-20261223/frozen-manifest-aio.json) · [OceanBase CE manifest](evidence/telemetry-import-concurrent-20261223/frozen-manifest-ob.json)

The two UTC day stages contain 576 and 96 Spans, respectively.
These totals use per-Trace counts from the manifest, grouped by
[the fixture's source Trace day](../../ai-vision/aivision-py-be/apps/core/telemetry_import/fixtures/langfuse_v3_sample.py).
Day 1 alone exceeds `max_batch_spans=500`, forcing an
intra-stage batch split under the configured `write_rate_limit_rps=2.0`.
When the first verified Trace rendered on each store, the first batch was
still verifying and 99 Traces remained `discovered`.

Both installations set `AIVISION_NATIVE_TRACE_HISTORY_START=2026-12-01T00:00:00Z`.
The Space-scoped `GET /api/v1/spaces/{space}/telemetry-imports/readiness`
returned the configured origin after the persistence checks.

| Store | Persistence check | Clean baseline between stages |
| --- | --- | --- |
| All-in-One seekdb | First boot persisted `TraceHistoryStart=2026-12-01T00:00:00Z` in `/data/settings.json`. Readiness returned the same origin after container recreation on the same volume without the environment variable. | Restored a tar snapshot of the full /data volume. |
| OceanBase CE | Set in Compose `.env`. Readiness returned the same origin after restarting `aivpr313ob-backend`. | Cleaned telemetry, projection, import, and diagnosis tables. Ran `ALTER SYSTEM MINOR FREEZE` and let storage settle on the initialized cluster. |

## Pilots, selected defaults, and release budgets

The [initial small-batch pilots](evidence/telemetry-import-concurrent-20261223/pilot-runs.json)
ran at scale 12 with 96 verified historical Traces and 12 zero-observation
Traces per store. They used the same deployment limits as the sustained runs.
The embedded worker ran on one backend replica. Readiness reported a per-job
source read pace of `rate_limit_rps=5.0` and a deployment write pace of
`write_rate_limit_rps=2.0`. Other settings were `max_running=1`,
`max_window_days=30`, `max_batch_bytes=4194304` (4 MiB), and `max_batch_spans=500`.

| Store | Pilot start → end (UTC) | During (s) | Live p95 (Δ), ms | Session p95 (Δ), ms | Detail p95 (Δ), ms | Visible / accepted | Drain (s) | First render (s) | At render |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| All-in-One seekdb | `2026-12-23T06:48:20.763465+00:00` → `2026-12-23T06:50:26.767981+00:00` | 29.306 | 1008.779 (+334.699) | 736.731 (+206.409) | 373.937 (+95.704) | 100/100 | 0.536 | 26.244 | `accepted_unverified` 8, `trace_without_observations` 12, `verified` 88 |
| OceanBase CE | `2026-12-23T07:45:15.467342+00:00` → `2026-12-23T07:47:30.760581+00:00` | 29.578 | 1007.785 (+184.477) | 793.773 (+131.07) | 383.055 (+49.222) | 100/100 | 0.804 | 26.167 | `accepted_unverified` 12, `trace_without_observations` 12, `verified` 84 |

The seekdb pilot recorded one Session filter error during import and the
OceanBase CE pilot recorded zero fixed-read errors during import. The pilot
receipts predate error categorization. All accepted live IDs became visible
without live send errors or timeouts. Both first renders occurred while later
deliveries were pending.

Retain the configured 2.0 rps write pace and batch limits for this
single-replica deployment. The sustained evidence covers 384 deliverable
Traces and 672 Spans across batches capped at 500 Spans.
Treat `max_traces=100000` as a defensive hard cap. End-to-end
capacity at that cap remains unverified.

Both sustained runs passed 13/13 [release budgets](evidence/telemetry-import-concurrent-20261223/release-budgets.json).
The revised first-open ceiling applies to the larger runs. Zero-valued
ceilings require a recorded count of zero.

| Release budget | Maximum | All-in-One seekdb | OceanBase CE |
| --- | --- | --- | --- |
| First verified Trace render (s) | 180.0 | 95.387 · Pass | 155.956 · Pass |
| Live visibility during p95 (ms) | 1500.0 | 906.153 · Pass | 1384.35 · Pass |
| Live visibility p95 increase (ms) | 500.0 | 252.94 · Pass | 467.918 · Pass |
| Session filter during p95 (ms) | 1000.0 | 516.968 · Pass | 791.563 · Pass |
| Session filter p95 increase (ms) | 350.0 | 107.375 · Pass | 98.94 · Pass |
| Trace detail during p95 (ms) | 600.0 | 297.846 · Pass | 490.445 · Pass |
| Trace detail p95 increase (ms) | 200.0 | 44.53 · Pass | 76.759 · Pass |
| `session_filter_during_errors` | 5 | 0 · Pass | 3 · Pass |
| `session_filter_during_timeouts` | 0 | 0 · Pass | 0 · Pass |
| `trace_detail_during_errors` | 2 | 0 · Pass | 1 · Pass |
| `trace_detail_during_timeouts` | 0 | 0 · Pass | 0 · Pass |
| Drain (s) | 10.0 | 0.806 · Pass | 1.099 · Pass |
| Missing live IDs | 0 | 0 · Pass | 0 · Pass |

## Measurement protocol

The driver pre-seeded a baseline Trace and checked it through both fixed probes
before warm-up. The producer sent unique Trace IDs at 1 rps.
The fixed Session filter and Trace detail probes each ran at 1 rps.
The visibility reader waited 0.25 s between sweeps and the job
poll interval was 0.5 s. Configured warm-up, before, and after windows
were 10 s, 30 s, and 30 s.
The request timeout was 10 s, the baseline deadline was
60 s, and the drain deadline was 120 s.

Elapsed timings use one monotonic clock. The during interval begins when the
UI command is invoked and ends when the benchmark observes terminal job state.
The browser starts timing at the actual Start click. The API observation of
first verification is recorded separately. Phase tables give successful sample
counts and nearest-rank p50, p95, and maximum. Deltas use the same run's before
p95. Warm-up has its own row and is outside the budgets. Visibility latency
belongs to the send phase, while poll attempts belong to their start phase.
Drain runs from the final accepted send to the last visibility confirmation
and can differ from the duration of the drain phase.

### Read admission and visibility polling

Every fixed-probe error in the sustained runs and matched no-import controls
was `http_429`. Both probes recorded zero HTTP 5xx, auth errors, connection
errors, and timeouts across the four runs. The trace-query
[admission limiter](../../ai-vision/aivision-py-be/apps/core/trace_query/memory_budget.py)
raises `3037` when query capacity is busy, and the
[trace handlers](../../ai-vision/aivision-py-be/apps/core/views/trace_handlers.py)
map it to HTTP 429. The [Compose default](../../deploy/docker/compose.yaml)
is `AIVISION_TRACE_QUERY_CONCURRENCY=2`. The fixed Session filter and Trace
detail requests can briefly overlap with the visibility reader. Its
0.25 s sweep wait corresponds to a nominal 4 polls per
second for a pending Trace before request time. This explains how read admission
can reject a request with or without an import. The receipts record HTTP
categories and omit the underlying response bodies.

| Store | Run | Session filter error_categories by phase | Trace detail error_categories by phase |
| --- | --- | --- | --- |
| All-in-One seekdb | Concurrent | `{}` | `{}` |
| All-in-One seekdb | Live-only control | during: `http_429` 4<br>after: `http_429` 1 | `{}` |
| OceanBase CE | Concurrent | during: `http_429` 3 | during: `http_429` 1 |
| OceanBase CE | Live-only control | during: `http_429` 5 | `{}` |

The visibility reader also encountered HTTP 404 while live Traces were not
yet queryable. One versus two misses adds a sweep wait and the time spent
serving the lookup, which can produce latency steps. The table pairs
attempt-phase counts with send-phase p95, so successful lookups in a phase
need not equal sends in that phase. These aggregates do not identify which
individual Traces needed each retry.

| Store | Run | Phase | Successful lookups | http_404 | http_429 | Live p95 (ms) |
| --- | --- | --- | --- | --- | --- | --- |
| All-in-One seekdb | Concurrent | before | 30 | 30 | 0 | 653.213 |
| All-in-One seekdb | Concurrent | during | 130 | 154 | 2 | 906.153 |
| All-in-One seekdb | Concurrent | after | 30 | 60 | 0 | 847.552 |
| All-in-One seekdb | Live-only control | before | 30 | 60 | 0 | 928.804 |
| All-in-One seekdb | Live-only control | during | 129 | 263 | 0 | 1446.852 |
| All-in-One seekdb | Live-only control | after | 30 | 61 | 0 | 1515.082 |
| OceanBase CE | Concurrent | before | 30 | 56 | 0 | 916.432 |
| OceanBase CE | Concurrent | during | 194 | 292 | 1 | 1384.35 |
| OceanBase CE | Concurrent | after | 30 | 47 | 0 | 1352.009 |
| OceanBase CE | Live-only control | before | 30 | 29 | 0 | 851.281 |
| OceanBase CE | Live-only control | during | 194 | 250 | 1 | 917.298 |
| OceanBase CE | Live-only control | after | 30 | 36 | 1 | 918.772 |

Seekdb's concurrent before phase had 30 misses for 30 successful lookups.
During import the miss mix moved toward the two-miss pattern. After import
there were 60 misses for 30 successes.
The seekdb control already showed that pattern before its control window.
OceanBase CE's concurrent before phase was close to two misses per success.
Its miss ratios then fell even as p95 increased, so retry cadence alone
cannot explain the latency increase. Its control started near one miss per
success, and its during and after p95s rose more modestly. The observed
latencies include scheduling and time spent handling the lookups.

## Store 1 — All-in-One seekdb

[Sustained concurrent and live-only control receipt](evidence/telemetry-import-concurrent-20261223/aio-seekdb-summary.json)

| Measurement | Evidence |
| --- | --- |
| Live visibility and reads | Concurrent before/during/after p95 in ms. Live visibility 653.213 / 906.153 / 847.552. Session filter 409.593 / 516.968 / 301.815. Trace detail 253.316 / 297.846 / 141.251. |
| Drain | 0.806 s from final accepted send to last visible ID. 200/200 visible with 0 missing. |
| Storage | Matched live-only control with `--minor-freeze`. Incremental occupied bytes 928,478 and incremental required bytes 50,331,648. |

### Phase windows and live reads

Job `31de6954-24a7-4eed-8604-e58ea5479647` reached `completed_with_errors` at
`2026-12-23T10:01:57.100689Z` with `trace_without_observations` 48, `verified` 384.
The API first observed a verified Trace at 92.5 s
while later deliveries were pending. The matched control used the same cadence
and a during window of 129.89 s versus
129.881 s for the import run.

Phase boundaries are UTC on December 23, 2026.

| Phase | Concurrent start → end | Concurrent s | Control start → end | Control s |
| --- | --- | --- | --- | --- |
| warmup | `09:59:07.341272` → `09:59:17.352727` | 10.012 | `10:03:23.953331` → `10:03:33.957106` | 10.004 |
| before | `09:59:17.352727` → `09:59:47.353563` | 30.001 | `10:03:33.957106` → `10:04:03.960466` | 30.004 |
| during | `09:59:47.353563` → `10:01:57.233508` | 129.881 | `10:04:03.960466` → `10:06:13.849867` | 129.89 |
| after | `10:01:57.233508` → `10:02:27.243318` | 30.01 | `10:06:13.849867` → `10:06:43.853120` | 30.003 |
| drain | `10:02:27.243318` → `10:02:27.243704` | 0.0 | `10:06:43.853120` → `10:06:44.013961` | 0.161 |

Latency cells give **n / p50 / p95 / max / Δp95**. Latencies and deltas are in milliseconds.

| Phase | Measurement | Concurrent | Live-only control |
| --- | --- | --- | --- |
| warmup | Live visibility | 11 / 640.355 / 653.543 / 653.543 / — | 11 / 900.459 / 918.853 / 918.853 / — |
| warmup | Session filter | 11 / 393.409 / 421.786 / 421.786 / — | 11 / 362.957 / 391.952 / 391.952 / — |
| warmup | Trace detail | 10 / 247.78 / 256.236 / 256.236 / — | 10 / 224.944 / 228.154 / 228.154 / — |
| before | Live visibility | 30 / 635.376 / 653.213 / 656.581 / — | 30 / 903.528 / 928.804 / 929.494 / — |
| before | Session filter | 30 / 387.786 / 409.593 / 416.444 / — | 30 / 365.947 / 389.745 / 393.937 / — |
| before | Trace detail | 31 / 246.589 / 253.316 / 262.698 / — | 30 / 221.608 / 242.489 / 243.747 / — |
| during | Live visibility | 129 / 660.731 / 906.153 / 1714.088 / +252.94 | 129 / 909.651 / 1446.852 / 1615.282 / +518.048 |
| during | Session filter | 129 / 412.831 / 516.968 / 1147.717 / +107.375 | 125 / 386.036 / 509.116 / 904.764 / +119.371 |
| during | Trace detail | 129 / 237.171 / 297.846 / 609.677 / +44.53 | 130 / 229.339 / 339.115 / 594.043 / +96.626 |
| after | Live visibility | 30 / 817.198 / 847.552 / 893.21 / +194.339 | 30 / 1059.424 / 1515.082 / 1538.546 / +586.278 |
| after | Session filter | 30 / 285.24 / 301.815 / 308.327 / -107.778 | 29 / 515.787 / 589.281 / 626.983 / +199.536 |
| after | Trace detail | 30 / 123.365 / 141.251 / 143.574 / -112.065 | 30 / 265.628 / 379.799 / 383.781 / +137.31 |
| drain | Live visibility | 0 / — / — / — / — | 0 / — / — / — / — |
| drain | Session filter | 0 / — / — / — / — | 1 / 533.102 / 533.102 / 533.102 / — |
| drain | Trace detail | 0 / — / — / — / — | 1 / 351.031 / 351.031 / 351.031 / — |

Error cells show **errors / timeouts**. The visibility columns include attempt-phase categories. Fixed-probe categories are listed above.

| Phase | Concurrent visibility polls | Concurrent Session · Detail | Control visibility polls | Control Session · Detail |
| --- | --- | --- | --- | --- |
| warmup | 9/0 (`http_404` 9) | 0/0 · 0/0 | 19/0 (`http_404` 19) | 0/0 · 0/0 |
| before | 30/0 (`http_404` 30) | 0/0 · 0/0 | 60/0 (`http_404` 60) | 0/0 · 0/0 |
| during | 156/0 (`http_404` 154, `http_429` 2) | 0/0 · 0/0 | 263/0 (`http_404` 263) | 4/0 · 0/0 |
| after | 60/0 (`http_404` 60) | 0/0 · 0/0 | 61/0 (`http_404` 61) | 1/0 · 0/0 |
| drain | 0/0 (—) | 0/0 · 0/0 | 0/0 (—) | 0/0 · 0/0 |

The concurrent run recorded 255 unsuccessful visibility queries
(`http_404` 253, `http_429` 2). The control recorded 403
(`http_404` 403, `http_429` 0)
and made 200/200 accepted Traces visible with 0 missing IDs.
Both runs recorded zero live send errors, send timeouts, and visibility poll timeouts.

### Settled storage

The paired runs used a minor freeze and a 10.0 s settle.
Incremental historical bytes subtract the control's raw change from the
concurrent raw change. Each method measures a separate quantity.

| Method | Concurrent raw Δ (B) | Control raw Δ (B) | Incremental historical (B) |
| --- | --- | --- | --- |
| `/data/seekdb` + `/data/signoz` on disk | 130,900,555 | 121,191,838 | 9,708,717 |
| `information_schema.TABLES` (data and indexes) | 0 | 0 | 0 |
| `DBA_OB_TABLE_SPACE_USAGE.OCCUPY_SIZE` (used) | 1,045,264 | 116,786 | 928,478 |
| `DBA_OB_TABLE_SPACE_USAGE.REQUIRED_SIZE` (allocated) | 73,400,320 | 23,068,672 | 50,331,648 |

The occupied delta of 928,478 B is about 0.89 MiB, or
1.35 KiB per verified Span (1.38 kB per Span in decimal units).
That ratio includes table, index, and import bookkeeping growth.
The required delta of 50,331,648 B (48 MiB) reflects 2 MiB extent
allocations. The per-table rows sum to 41,943,040 B net in `aivision`
and 8,388,608 B net in `agentlens`. The concurrent and control
runs allocated the same amount for `signoz.signoz_traces`, so its incremental
required bytes are zero. The on-disk method covers both data paths.

The import trace table records per-Trace delivery state. The SigNoz trace table holds trace data. The import job row and both lease indexes also contribute to the settled footprint. The JSON receipt includes the full per-table breakdown.

| Table or index | Incremental occupied (B) | Incremental required (B) |
| --- | --- | --- |
| `aivision.aivision_telemetry_import_trace` | 179,169 | 2,097,152 |
| `signoz.signoz_traces` | 158,586 | 0 |
| `aivision.aivision_telemetry_import_job` | 89,619 | 2,097,152 |
| `aivision.__idx_500409_idx_ti_job_state_lease` | 135,324 | 2,097,152 |
| `aivision.__idx_500409_aivision_telemetry_import_job_lease_expires_at_03d88af0` | 128,248 | 2,097,152 |

### Browser acceptance, restart, replay, and diagnosis

- **First open and Results reopen.** Chromium rendered the first verified
  historical Trace 95.387 s after **Start**.
  The job was `running` with `accepted_unverified` 206, `discovered` 99, `trace_without_observations` 42, `verified` 85.
  Later batches were pending. Reopening from Results passed and used the same target.

  `/trace?spaceId=0ffa42f4-5710-4405-984f-2f0300ad3490&agent=langfuse&agent_uuid=fdde0078-666f-47e9-ba54-21f9618ff997&source_system=signoz&traceId=ba74ff56a348e65ae17758dfc7e0b99d&trace_from=2026-12-15T08%3A00%3A00.000Z&trace_to=2026-12-15T08%3A00%3A04.001Z`

- **Restart and replay.** `docker restart aiv-pr313-aio` exited 0 while job
  `ae75b3fe-f8ff-41c1-851e-192106b65120` was `running` with
  `accepted_unverified` 291, `discovered` 99, `trace_without_observations` 42.
  The worker resumed and reached `completed_with_errors` in 186.477 s
  from start, with `trace_without_observations` 48, `verified` 384, 672
  verified Spans, 811,200 known tokens, and 96 Scores left behind.
  Replay job `3e3585ee-daf8-40f2-87ec-997ef08a3ea6` took 169.347 s and reported
  `already_present` 384, `trace_without_observations` 48, 0 newly verified Spans, and
  a null newly verified token total. Both reconciliations matched exact mapped
  Trace IDs, per-Trace Span IDs, Session IDs, and known usage. The
  48 missing-usage Traces retained null usage.
  Replay showed no duplicate Spans, invented usage, or growth in reconciled totals.

- **Session, diagnosis, and Trace Compare.** The native error Session
  `imp1-fd0a796ecd57bf4ad1747df106d6cda07f019710bbe0d89c7be938923d82bc48` contained 11,500 known tokens.
  AgentLens `Tool Execution Results` task `91669a434a524338a645d02635ce83db`
  identified `tool_error` Span `36ab377dfef39b4b`
  in Trace `ba74ff56a348e65ae17758dfc7e0b99d`. Trace Compare rendered that error run
  (6,200 known tokens, raw root `ERROR`) and the newer
  successful run `6e80ce7401c6c5c420abbbffc48f729e` (5,300 known tokens, raw
  root `UNSET`). The API diagnosis and browser assertions passed.

## Store 2 — OceanBase CE 4.3.5.6

[Sustained concurrent and live-only control receipt](evidence/telemetry-import-concurrent-20261223/oceanbase-ce-summary.json)

| Measurement | Evidence |
| --- | --- |
| Live visibility and reads | Concurrent before/during/after p95 in ms. Live visibility 916.432 / 1384.35 / 1352.009. Session filter 692.623 / 791.563 / 666.193. Trace detail 413.686 / 490.445 / 445.521. |
| Drain | 1.099 s from final accepted send to last visible ID. 265/265 visible with 0 missing. |
| Storage | Matched live-only control with `--minor-freeze`. Incremental occupied bytes 1,759,100 and incremental required bytes 1,957,888. |

### Phase windows and live reads

Job `fef9e8d5-302b-4253-afe3-aafcfa4cf355` reached `completed_with_errors` at
`2026-12-23T10:41:17.348191Z` with `trace_without_observations` 48, `verified` 384.
The API first observed a verified Trace at 153.435 s
while later deliveries were pending. The matched control used the same cadence
and a during window of 194.043 s versus
194.042 s for the import run.

Phase boundaries are UTC on December 23, 2026.

| Phase | Concurrent start → end | Concurrent s | Control start → end | Control s |
| --- | --- | --- | --- | --- |
| warmup | `10:37:23.802612` → `10:37:33.806867` | 10.004 | `10:42:34.272194` → `10:42:44.278386` | 10.005 |
| before | `10:37:33.806867` → `10:38:03.807430` | 30.001 | `10:42:44.278386` → `10:43:14.279133` | 30.0 |
| during | `10:38:03.807430` → `10:41:17.845089` | 194.042 | `10:43:14.279133` → `10:46:28.318841` | 194.043 |
| after | `10:41:17.845089` → `10:41:47.849491` | 30.005 | `10:46:28.318841` → `10:46:58.319538` | 30.001 |
| drain | `10:41:47.849491` → `10:41:48.898898` | 1.049 | `10:46:58.319538` → `10:46:59.173189` | 0.854 |

Latency cells give **n / p50 / p95 / max / Δp95**. Latencies and deltas are in milliseconds.

| Phase | Measurement | Concurrent | Live-only control |
| --- | --- | --- | --- |
| warmup | Live visibility | 10 / 817.895 / 874.089 / 874.089 / — | 11 / 813.45 / 829.195 / 829.195 / — |
| warmup | Session filter | 10 / 573.902 / 625.605 / 625.605 / — | 11 / 590.62 / 707.076 / 707.076 / — |
| warmup | Trace detail | 10 / 334.716 / 373.25 / 373.25 / — | 11 / 335.659 / 346.416 / 346.416 / — |
| before | Live visibility | 31 / 826.241 / 916.432 / 1055.961 / — | 30 / 704.535 / 851.281 / 857.763 / — |
| before | Session filter | 31 / 586.816 / 692.623 / 780.707 / — | 30 / 692.617 / 764.592 / 765.099 / — |
| before | Trace detail | 31 / 335.113 / 413.686 / 448.046 / — | 30 / 346.296 / 369.772 / 374.72 / — |
| during | Live visibility | 194 / 1073.508 / 1384.35 / 2204.582 / +467.918 | 194 / 885.505 / 917.298 / 947.363 / +66.017 |
| during | Session filter | 190 / 611.241 / 791.563 / 1275.781 / +98.94 | 189 / 657.928 / 715.533 / 782.954 / -49.059 |
| during | Trace detail | 193 / 331.71 / 490.445 / 845.209 / +76.759 | 194 / 363.595 / 387.149 / 394.935 / +17.377 |
| after | Live visibility | 30 / 1132.967 / 1352.009 / 1370.07 / +435.577 | 30 / 892.989 / 918.772 / 961.917 / +67.491 |
| after | Session filter | 30 / 564.178 / 666.193 / 1022.684 / -26.43 | 30 / 662.033 / 677.331 / 682.178 / -87.261 |
| after | Trace detail | 30 / 285.465 / 445.521 / 691.79 / +31.835 | 30 / 367.71 / 387.515 / 388.702 / +17.743 |
| drain | Live visibility | 0 / — / — / — / — | 0 / — / — / — / — |
| drain | Session filter | 1 / 558.329 / 558.329 / 558.329 / — | 0 / — / — / — / — |
| drain | Trace detail | 1 / 336.325 / 336.325 / 336.325 / — | 0 / — / — / — / — |

Error cells show **errors / timeouts**. The visibility columns include attempt-phase categories. Fixed-probe categories are listed above.

| Phase | Concurrent visibility polls | Concurrent Session · Detail | Control visibility polls | Control Session · Detail |
| --- | --- | --- | --- | --- |
| warmup | 18/0 (`http_404` 18) | 0/0 · 0/0 | 12/0 (`http_404` 12) | 0/0 · 0/0 |
| before | 56/0 (`http_404` 56) | 0/0 · 0/0 | 29/0 (`http_404` 29) | 0/0 · 0/0 |
| during | 293/0 (`http_404` 292, `http_429` 1) | 3/0 · 1/0 | 251/0 (`http_404` 250, `http_429` 1) | 5/0 · 0/0 |
| after | 47/0 (`http_404` 47) | 0/0 · 0/0 | 37/0 (`http_404` 36, `http_429` 1) | 0/0 · 0/0 |
| drain | 2/0 (`http_404` 2) | 0/0 · 0/0 | 2/0 (`http_404` 2) | 0/0 · 0/0 |

The concurrent run recorded 416 unsuccessful visibility queries
(`http_404` 415, `http_429` 1). The control recorded 331
(`http_404` 329, `http_429` 2)
and made 265/265 accepted Traces visible with 0 missing IDs.
Both runs recorded zero live send errors, send timeouts, and visibility poll timeouts.

### Settled storage

The paired runs used a minor freeze and a 10.0 s settle.
Incremental historical bytes subtract the control's raw change from the
concurrent raw change. Each method measures a separate quantity.

| Method | Concurrent raw Δ (B) | Control raw Δ (B) | Incremental historical (B) |
| --- | --- | --- | --- |
| `information_schema.TABLES` (data and indexes) | 0 | 0 | 0 |
| `DBA_OB_TABLE_SPACE_USAGE.OCCUPY_SIZE` (used) | 1,970,897 | 211,797 | 1,759,100 |
| `DBA_OB_TABLE_SPACE_USAGE.REQUIRED_SIZE` (allocated) | 2,117,632 | 159,744 | 1,957,888 |
| `DBA_OB_TABLET_REPLICAS` (required bytes) | 0 | 0 | 0 |

The occupied delta of 1,759,100 B is about 1.68 MiB, or
2.56 KiB per verified Span (2.62 kB per Span in decimal units).
That ratio includes table, index, and import bookkeeping growth.
The required delta is 1,957,888 B (about 1.87 MiB).
`information_schema.TABLES` reported zero change from lazy statistics.
`DBA_OB_TABLET_REPLICAS` also reported zero change. Its size counters can
lag until major compaction, beyond the minor freeze used here. The nonzero
table-space usage is the settled footprint measured in this run.

The import trace table records per-Trace delivery state. The SigNoz trace table holds trace data. The import job row and both lease indexes also contribute to the settled footprint. The JSON receipt includes the full per-table breakdown.

| Table or index | Incremental occupied (B) | Incremental required (B) |
| --- | --- | --- |
| `aivision.aivision_telemetry_import_trace` | 289,759 | 294,912 |
| `signoz.signoz_traces` | 340,264 | 344,064 |
| `aivision.aivision_telemetry_import_job` | 156,808 | 159,744 |
| `aivision.__idx_500400_idx_ti_job_state_lease` | 280,776 | 282,624 |
| `aivision.__idx_500400_aivision_telemetry_import_job_lease_expires_at_03d88af0` | 268,741 | 270,336 |

### Browser acceptance, restart, replay, and diagnosis

- **First open and Results reopen.** Chromium rendered the first verified
  historical Trace 155.956 s after **Start**.
  The job was `running` with `accepted_unverified` 198, `discovered` 99, `trace_without_observations` 42, `verified` 93.
  Later batches were pending. Reopening from Results passed and used the same target.

  `/trace?spaceId=55605676-b72e-420a-ad7a-8a888fc501ae&agent=langfuse&agent_uuid=1860bb09-085e-4578-bd4a-f805860dd147&source_system=signoz&traceId=32750c41a01c7aa208afdd2fd6b6195c&trace_from=2026-12-15T08%3A00%3A00.000Z&trace_to=2026-12-15T08%3A00%3A04.001Z`

- **Restart and replay.** `docker restart aivpr313ob-backend` exited 0 while job
  `e4e7cfb0-6099-4247-be00-04af976eafc0` was `running` with
  `accepted_unverified` 291, `discovered` 99, `trace_without_observations` 42.
  The worker resumed and reached `completed_with_errors` in 187.88 s
  from start, with `trace_without_observations` 48, `verified` 384, 672
  verified Spans, 811,200 known tokens, and 96 Scores left behind.
  Replay job `be98218c-55de-4c02-91a2-91bafd6d285c` took 127.753 s and reported
  `already_present` 384, `trace_without_observations` 48, 0 newly verified Spans, and
  a null newly verified token total. Both reconciliations matched exact mapped
  Trace IDs, per-Trace Span IDs, Session IDs, and known usage. The
  48 missing-usage Traces retained null usage.
  Replay showed no duplicate Spans, invented usage, or growth in reconciled totals.

- **Session, diagnosis, and Trace Compare.** The native error Session
  `imp1-f13d0dc98bfcf325772f5487301921e5ac561a1462fdb7a943b2dac7f8f84847` contained 11,500 known tokens.
  AgentLens `Tool Execution Results` task `cdf53a11d5c248b59e5e7b335b36a9ee`
  identified `tool_error` Span `a40f0b6e263a08bb`
  in Trace `32750c41a01c7aa208afdd2fd6b6195c`. Trace Compare rendered that error run
  (6,200 known tokens, raw root `ERROR`) and the newer
  successful run `490b1ef1b44b0b93a0fe514b9fbaa4f1` (5,300 known tokens, raw
  root `UNSET`). The API diagnosis and browser assertions passed.

## Reproduction

Use a disposable installation and the reset procedure above. Use Bash from the repository root. Install the VFE dependencies and Playwright Chromium as described in the [fixture guide](../../ai-vision/aivision-py-be/apps/core/telemetry_import/fixtures/README.md). Export `BENCH_EMAIL`, `BENCH_PASSWORD`, and `BENCH_INGEST_TOKEN` through the local environment. Configure `DB_HOST`, `DB_PORT`, `DB_USER`, and `DB_PASSWORD` for storage access. For seekdb, use the database socket path inside the All-in-One container. Set `BENCH_BASE_URL`, `BENCH_SPACE_UUID`, `BENCH_AGENT_UUID`, and `OTLP_TRACES_URL` for the selected installation. Use a fresh absolute output directory in `BENCH_OUT_DIR`. If needed, configure the optional AgentLens synchronization URL and `BENCH_AGENTLENS_TOKEN` as described in the fixture guide.

```bash
# Use aio-seekdb or oceanbase-ce.
STORE=${STORE:-aio-seekdb}
export BENCH_BASE_URL BENCH_SPACE_UUID BENCH_AGENT_UUID
case "$STORE" in
  aio-seekdb)
    fixture_port=18363
    restart_container=aiv-pr313-aio
    storage=(--storage-mode docker-seekdb --data-dir-container "$restart_container"
             --data-dir-paths /data/seekdb,/data/signoz --minor-freeze)
    ;;
  oceanbase-ce)
    fixture_port=18364
    restart_container=aivpr313ob-backend
    storage=(--storage-mode sql --minor-freeze)
    ;;
  *) exit 2 ;;
esac

repo_root=$(pwd)
evidence_dir="$repo_root/docs/testing/evidence/telemetry-import-concurrent-20261223"
ui_script="$repo_root/ai-vision/vfe/scripts/telemetry-import-live-ui.mjs"
mkdir -p "$BENCH_OUT_DIR"
cd "$repo_root/ai-vision/aivision-py-be" || exit

bench=(uv run python -m apps.core.telemetry_import.fixtures.concurrent_benchmark)
target=(--base-url "$BENCH_BASE_URL" --space-uuid "$BENCH_SPACE_UUID"
        --agent-uuid "$BENCH_AGENT_UUID" --agent-product langfuse)
window=(--window-from 2026-12-15T00:00:00Z --scale 48)
fixture=(--bind-host 0.0.0.0 --advertise-host host.docker.internal --port "$fixture_port")
load=(--otlp-url "$OTLP_TRACES_URL" --agent-product-filter langfuse
      --live-rps 1 --probe-rps 1 --visibility-poll-seconds 0.25 --job-poll-seconds 0.5
      --warmup-seconds 10 --before-seconds 30 --after-seconds 30
      --drain-seconds 120 --settle-seconds 10)
origin="http://host.docker.internal:$fixture_port"

"${bench[@]}" manifest "${window[@]}" --origin "$origin" \
  --agent-uuid "$BENCH_AGENT_UUID" --out "$BENCH_OUT_DIR/frozen-manifest.json"

"${bench[@]}" run "${target[@]}" "${window[@]}" "${fixture[@]}" "${load[@]}" "${storage[@]}" \
  --mode concurrent --out-dir "$BENCH_OUT_DIR/concurrent" \
  --on-job-ready-cmd "node \"$ui_script\" --out-dir \"$BENCH_OUT_DIR/ui\"" \
  --ui-result-json "$BENCH_OUT_DIR/ui/ui-acceptance.json"

# Restore the clean baseline before running the live-only control.
during_seconds=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["phases"]["during"]["duration_seconds"])' \
  < "$BENCH_OUT_DIR/concurrent/concurrent.json")
"${bench[@]}" run "${target[@]}" "${window[@]}" "${load[@]}" "${storage[@]}" \
  --mode live-only-control --origin "$origin" --control-during-seconds "$during_seconds" \
  --out-dir "$BENCH_OUT_DIR/control"

# Restore the clean baseline again before the restart and replay stage.
"${bench[@]}" restart-replay "${target[@]}" "${window[@]}" "${fixture[@]}" \
  --restart-cmd "docker restart $restart_container" --out-dir "$BENCH_OUT_DIR/restart"
"${bench[@]}" verify-diagnosis "${target[@]}" \
  --manifest-json "$BENCH_OUT_DIR/restart/manifest.json" --out-dir "$BENCH_OUT_DIR/diagnosis"

"${bench[@]}" summarize --concurrent-json "$BENCH_OUT_DIR/concurrent/concurrent.json" \
  --control-json "$BENCH_OUT_DIR/control/control.json" \
  --restart-replay-json "$BENCH_OUT_DIR/restart/restart-replay.json" \
  --diagnosis-json "$BENCH_OUT_DIR/diagnosis/diagnosis.json" \
  --ui-json "$BENCH_OUT_DIR/ui/ui-acceptance.json" \
  --budgets-json "$evidence_dir/release-budgets.json" --out-dir "$BENCH_OUT_DIR/summary"
```

Set the deployment limits above before running the scale-48 workload. Use `--evidence-json` on the concurrent run to attach the actual image references, database version, limits, and history-origin persistence record for the installation being tested. Keep each pilot and repeat in a separate output directory. The UI hook saves browser screenshots in its output directory. The checked-in evidence contains the redacted JSON receipts.
