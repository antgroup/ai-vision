# Concurrent telemetry import validation, 2026-12-23

The selected-default runs on All-in-One seekdb and OceanBase CE each met all nine release budgets for [Issue #313](https://github.com/antgroup/ai-vision/issues/313) and the [RFC 0005 concurrent workload](../rfcs/0005-langfuse-history-migration.md#concurrent-workload). All accepted live Traces became queryable. In both browser runs, the first verified historical Trace rendered while later batches were pending and reopened from Results after completion. The separate restart and replay checks reconciled against the frozen manifests.

## Scope, tested revision, and evidence separation

The application revision was `5274b068e5bb4485935d8275d4530cd61fcb1f85`, which contains the changes for #309, #310, #311, and #312. The measured runs were manual and local on macOS Apple Silicon `arm64`, with a Docker Desktop Linux VM configured for 10 CPUs and 7.75 GiB RAM. The test source was a synthetic Langfuse v3 fixture served from the host to the containers. The deployment used its live import worker, collector, storage, native reads, Chromium UI, and AgentLens.

| Store | Database version | Deployment limits |
| --- | --- | --- |
| All-in-One seekdb | `5.7.25-OceanBase seekdb-v1.4.0.0` | All-in-One container capped at 2 CPUs and 6 GiB RAM |
| OceanBase CE | `5.7.25-OceanBase_CE-v4.3.5.6` | `mini`, `OB_MEMORY_LIMIT=6G`. The `aivision_unit` has 3 GiB RAM, `MAX_CPU=4`, and `MIN_CPU=2`. The backend and data-backend each have 1536 MiB. |

| Component | Store | Recorded image reference and digest |
| --- | --- | --- |
| All-in-One | seekdb | `local/aiv-all-in-one:pr313-5274b068-arm64` |
| Database | OceanBase CE | `ghcr.io/oceanbase/oceanbase-ce:4.3.5.6-106000012026040916` (`sha256:31086a6900c21c479c2bcd942b6a28c53b17a4e9b9eb8eafcc596adfcd2e3`) |
| Backend | Both | `local/backend:pr313-5274b068` |
| Frontend | Both | `local/frontend:pr313-5274b068` |
| Data backend | Both | `ghcr.io/antgroup/ai-vision/data-backend:latest` (`sha256:44f98a0803923d74b06265a731be7273b9ae25edb018fc0bb3280`) |
| Diagnosis | Both | `ghcr.io/antgroup/ai-vision/diagnosis:latest` (`sha256:5bf00fe24061f4c64661cae37704996964e57b47e54fab25448cfc5058590c51`) |
| Ingest gateway | Both | `ghcr.io/antgroup/ai-vision/ingest-gateway:latest` (`sha256:fe93e5c83dcf2f3dbff64fff9ac463862eb79edaff159abca420d13afb0692e4`) |

The seekdb pilot records the All-in-One build as assembled from `aiv-all-in-one:0.6.1-daily.20261207-arm64` with the tested backend, frontend, supervisor, and pinned companion images. The JSON has tags only for local builds. The OceanBase CE database and data-backend digest strings are incomplete in the evidence and are reproduced as recorded.

The [seekdb summary](evidence/telemetry-import-concurrent-20261223/aio-seekdb-summary.json) and [OceanBase CE summary](evidence/telemetry-import-concurrent-20261223/oceanbase-ce-summary.json) are the redacted live-run records. The local Django `manage.py test` suites exercise the importer, worker, and benchmark against loopback fixtures. Their verification is separate from the live measurements. Hosted CI is pending the PR push. The evidence excludes Linux `amd64` hardware, multi-node production clusters, external Langfuse v3 over a WAN, concurrency above 1 rps of live ingestion plus 1 rps per read probe, and sustained multi-hour backfills.

## Frozen sample and history-origin persistence

The frozen UTC window is `[2026-12-15T00:00:00Z, 2026-12-17T00:00:00Z)`, within the previous week relative to December 23, 2026. At scale 12, it contains 108 source Traces, 96 deliverable Traces, 168 Spans, and 202,800 known tokens. Usage is absent on 12 Traces, 12 Traces have zero observations, and 24 window-bounded Scores are left behind. Both stores use dataset SHA-256 `87d65de0d6decdd9f8c4c6cdb3c99144868c1821260f60a7a65cf8487a393af9`. The mapped identifiers are scoped to each source origin and target Agent. [Seekdb manifest](evidence/telemetry-import-concurrent-20261223/frozen-manifest-aio.json) · [OceanBase CE manifest](evidence/telemetry-import-concurrent-20261223/frozen-manifest-ob.json)

Both installations configured `AIVISION_NATIVE_TRACE_HISTORY_START=2026-12-01T00:00:00Z`. The readiness check is the Space-scoped `GET /api/v1/spaces/{space}/telemetry-imports/readiness`.

| Store | Persistence check | Clean baseline between stages |
| --- | --- | --- |
| All-in-One seekdb | Set at first boot and persisted as `TraceHistoryStart=2026-12-01T00:00:00Z` in `/data/settings.json`. Stopped and removed the container, recreated it on the same volume without passing the environment variable, and verified the origin through readiness. | Restored a tar snapshot of the full `/data` volume. |
| OceanBase CE | Set in the Compose `.env`, restarted `aivpr313ob-backend`, and verified the configured origin through readiness. | Cleaned telemetry, projection, import, and diagnosis tables, then ran `ALTER SYSTEM MINOR FREEZE` and let storage settle. The initialized cluster was reused. |

## Pilots, selected defaults, and release budgets

The [pilot runs](evidence/telemetry-import-concurrent-20261223/pilot-runs.json) used the same deployment limits on both stores. The deployment write limit was `write_rate_limit_rps=2.0`, with `max_running=1`, `max_traces=100000`, `max_window_days=30`, `max_batch_bytes=4194304` (4 MiB), and `max_batch_spans=500`. Readiness reported one backend replica, the embedded worker, and a per-job `rate_limit_rps=5.0` separately from the deployment write limit.

| Store | Pilot start → end (UTC) | During (s) | Live p95 (Δ), ms | Session p95 (Δ), ms | Detail p95 (Δ), ms | Live visible / accepted | Drain (s) | First render (s) | At first render |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| All-in-One seekdb | `2026-12-23T06:48:20.763465+00:00` → `2026-12-23T06:50:26.767981+00:00` | 29.306 | 1008.779 (+334.699) | 736.731 (+206.409) | 373.937 (+95.704) | 100/100 | 0.536 | 26.244 | 88 verified, 8 accepted unverified |
| OceanBase CE | `2026-12-23T07:45:15.467342+00:00` → `2026-12-23T07:47:30.760581+00:00` | 29.578 | 1007.785 (+184.477) | 793.773 (+131.07) | 383.055 (+49.222) | 100/100 | 0.804 | 26.167 | 84 verified, 12 accepted unverified |

The seekdb pilot recorded one Session filter error during import. The OceanBase CE pilot recorded zero fixed-read errors during import. Both had zero live send errors, zero timeouts, and zero missing live IDs.

The pilot results supported retaining the existing pace and limits. During-import p95 increases on all three measurements stayed below the selected delta ceilings, every accepted live Trace became visible, drain stayed below one second, and the first verified historical Trace rendered while the job was still running with later batches pending. The selected-default repeats were evaluated independently using the [release budgets](evidence/telemetry-import-concurrent-20261223/release-budgets.json).

| Release budget | Maximum | All-in-One seekdb | OceanBase CE |
| --- | --- | --- | --- |
| First verified Trace render (s) | 35.0 | 25.626 · Pass | 25.771 · Pass |
| Live visibility during p95 (ms) | 1500.0 | 923.22 · Pass | 886.154 · Pass |
| Live visibility p95 increase (ms) | 500.0 | 268.212 · Pass | 213.944 · Pass |
| Session filter during p95 (ms) | 1000.0 | 638.564 · Pass | 809.077 · Pass |
| Session filter p95 increase (ms) | 350.0 | 219.501 · Pass | 100.47 · Pass |
| Trace detail during p95 (ms) | 600.0 | 395.626 · Pass | 418.559 · Pass |
| Trace detail p95 increase (ms) | 200.0 | 133.175 · Pass | 74.936 · Pass |
| Drain (s) | 10.0 | 0.955 · Pass | 0.683 · Pass |
| Missing live IDs | 0 | 0 · Pass | 0 · Pass |

## Measurement protocol

The driver pre-seeded a baseline Trace and waited for both the fixed Session filter and the fixed Trace detail query to return it. The live producer sent unique Trace IDs at 1 rps. Each read probe ran at 1 rps, with live visibility polled every 0.25 s and job state every 0.5 s. The intended warm-up, before, and after windows were 10 s, 30 s, and 30 s. The request timeout was 10 s, the baseline readiness deadline was 60 s, and the drain deadline was 120 s.

The benchmark uses a single monotonic clock for elapsed timings. The during interval begins when the UI command is invoked and ends when the benchmark sees the terminal job state. The browser's Start-to-render measurement begins at the actual click. API time to first verified Trace is recorded separately. Each phase cell shows the number of successful samples and nearest-rank p50, p95, and maximum. Deltas are each run's change from its own before p95. Warm-up is excluded from the budget evaluation. A visibility sample belongs to its send phase even when it becomes queryable later. The drain budget measures elapsed time from the last send to the last visibility confirmation. The observed drain phase starts when the producer is stopped, so its duration can differ.

Errors and timeouts are counted separately. Live send errors and visibility polling errors have separate counters from the fixed read probes. The live polling error counters retain unsuccessful lookup attempts, including lookups made before visibility. Accepted and visible counts and missing IDs show the final live outcome.

## Store 1 — All-in-One seekdb

[Selected-default measurements and acceptance receipt](evidence/telemetry-import-concurrent-20261223/aio-seekdb-summary.json)

| Measurement | Evidence |
| --- | --- |
| Live visibility and reads | Concurrent before/during/after p95 in ms. Live visibility 655.008 / 923.22 / 933.172. Session filter 419.063 / 638.564 / 421.177. Trace detail 262.451 / 395.626 / 258.247. |
| Drain | 0.955 s from final send to last visible ID. 100/100 visible, 0 missing. |
| Storage | Matched live-only control with `--minor-freeze`. Incremental occupied bytes 254,152. Incremental required bytes 44,040,192. |

### Phase windows and live reads

The job reached `completed_with_errors` at `2026-12-23T07:04:37.884659Z` with `trace_without_observations` 12, `verified` 96. The API first observed a verified Trace at 23.407 s with later deliveries pending. The live-only control used the same configured cadence and matched the during duration (29.545 s concurrent, 29.555 s control).

All phase boundaries below are UTC on December 23, 2026.

| Phase | Concurrent start → end | Concurrent s | Control start → end | Control s |
| --- | --- | --- | --- | --- |
| warmup | `07:03:28.749450` → `07:03:38.755850` | 10.006 | `07:06:03.432844` → `07:06:13.445404` | 10.013 |
| before | `07:03:38.755850` → `07:04:08.756512` | 30.001 | `07:06:13.445404` → `07:06:43.458620` | 30.0 |
| during | `07:04:08.756512` → `07:04:38.301194` | 29.545 | `07:06:43.458620` → `07:07:13.021436` | 29.555 |
| after | `07:04:38.301194` → `07:05:08.308932` | 30.008 | `07:07:13.021436` → `07:07:43.028140` | 30.005 |
| drain | `07:05:08.308932` → `07:05:08.706102` | 0.397 | `07:07:43.028140` → `07:07:43.423586` | 0.395 |

Latency cells show **n / p50 / p95 / max / Δp95** in milliseconds, except for the sample count.

| Phase | Measurement | Concurrent | Live-only control |
| --- | --- | --- | --- |
| warmup | Live visibility | 11 / 640.262 / 728.581 / 728.581 / — | 11 / 897.732 / 930.911 / 930.911 / — |
| warmup | Session filter | 10 / 388.0 / 412.349 / 412.349 / — | 11 / 367.053 / 392.52 / 392.52 / — |
| warmup | Trace detail | 11 / 249.806 / 254.479 / 254.479 / — | 11 / 225.188 / 244.647 / 244.647 / — |
| before | Live visibility | 30 / 636.817 / 655.008 / 685.992 / — | 30 / 907.118 / 933.12 / 936.955 / — |
| before | Session filter | 31 / 384.765 / 419.063 / 422.83 / — | 30 / 369.254 / 391.278 / 399.456 / — |
| before | Trace detail | 30 / 245.181 / 262.451 / 265.919 / — | 30 / 226.343 / 236.496 / 256.295 / — |
| during | Live visibility | 29 / 815.747 / 923.22 / 942.428 / +268.212 | 29 / 904.588 / 928.563 / 935.375 / -4.557 |
| during | Session filter | 29 / 436.018 / 638.564 / 706.121 / +219.501 | 29 / 385.12 / 401.131 / 403.5 / +9.853 |
| during | Trace detail | 28 / 243.566 / 395.626 / 405.448 / +133.175 | 29 / 227.922 / 238.613 / 243.418 / +2.117 |
| after | Live visibility | 30 / 908.574 / 933.172 / 955.194 / +278.164 | 30 / 901.161 / 928.173 / 959.323 / -4.947 |
| after | Session filter | 30 / 399.46 / 421.177 / 526.931 / +2.114 | 30 / 383.561 / 405.57 / 417.24 / +14.292 |
| after | Trace detail | 30 / 236.715 / 258.247 / 269.691 / -4.204 | 30 / 228.378 / 243.249 / 244.275 / +6.753 |
| drain | Live visibility | 0 / — / — / — / — | 0 / — / — / — / — |
| drain | Session filter | 0 / — / — / — / — | 0 / — / — / — / — |
| drain | Trace detail | 0 / — / — / — / — | 0 / — / — / — / — |

Each counter cell shows **errors / timeouts**. Visibility polling counters use the phase when the poll started.

| Phase | Concurrent visibility poll · Session · Detail | Control visibility poll · Session · Detail |
| --- | --- | --- |
| warmup | 10/0 · 0/0 · 0/0 | 19/0 · 0/0 · 0/0 |
| before | 30/0 · 0/0 · 0/0 | 60/0 · 0/0 · 0/0 |
| during | 41/0 · 0/0 · 1/0 | 60/0 · 0/0 · 0/0 |
| after | 58/0 · 0/0 · 0/0 | 60/0 · 0/0 · 0/0 |
| drain | 2/0 · 0/0 · 0/0 | 2/0 · 0/0 · 0/0 |

The concurrent run recorded one Trace detail error during import.

Concurrent sends recorded 0 errors and 0 timeouts. Visibility polling recorded 141 errors and 0 timeouts. The control made 100/100 accepted Traces visible with 0 missing IDs, 0 send errors, 0 send timeouts, 201 visibility poll errors, and 0 visibility poll timeouts.

### Settled storage

Both runs requested a minor freeze and used a 10.0 s settle. Incremental historical bytes are the concurrent raw delta minus the matched control raw delta. These methods measure different storage quantities and are reported independently.

| Method | Concurrent raw Δ, bytes | Control raw Δ, bytes | Incremental historical bytes |
| --- | --- | --- | --- |
| On disk, `/data/seekdb` + `/data/signoz` | 116,283,022 | 109,749,476 | 6,533,546 |
| `information_schema.TABLES` (data and indexes) | 88,080,384 | 0 | 88,080,384 |
| `DBA_OB_TABLE_SPACE_USAGE.OCCUPY_SIZE` (used) | 321,468 | 67,316 | 254,152 |
| `DBA_OB_TABLE_SPACE_USAGE.REQUIRED_SIZE` (allocated) | 44,040,192 | 0 | 44,040,192 |

The occupied-byte delta is the used-byte measure. The required-byte delta reflects allocation, and the on-disk delta covers both data paths. The table-space evidence includes index and derived tables.

Selected per-table incremental bytes are shown below. The JSON receipt includes the full breakdown.

| Table | Occupied bytes | Required bytes |
| --- | --- | --- |
| `signoz.signoz_traces` | 50,147 | 0 |
| `signoz.signoz_trace_sources` | 2,982 | 0 |
| `signoz.signoz_trace_delete_ownership` | 4,150 | 0 |
| `signoz.__idx_500080_idx_span_start` | 4,778 | 0 |
| `aivision.aivision_telemetry_import_trace` | 48,827 | 2,097,152 |

### Browser acceptance, restart, replay, and diagnosis

- **First open and Results reopen.** Chromium rendered the first historical Trace 25.626 s after **Start**. The job was `running` with `discovered` 12, `trace_without_observations` 12, `verified` 84. Later batches were pending. Reopening from Results after completion passed and used the same target.

  `/trace?spaceId=f37f6626-e7df-4b8d-9eab-dab0ec916dac&agent=langfuse&agent_uuid=8f11ed7b-5982-4550-a287-04602d2b8529&source_system=signoz&traceId=6797344018a2701e2c671910f8f19fb3&trace_from=2026-12-15T08%3A00%3A00.000Z&trace_to=2026-12-15T08%3A00%3A04.001Z`

- **Restart and replay.** `docker restart aiv-pr313-aio` exited 0 while the job was `running` with `accepted_unverified` 84, `discovered` 12, `trace_without_observations` 12. The worker resumed. The start-to-terminal elapsed time was 41.29 s, and the job finished with `trace_without_observations` 12, `verified` 96, 168 verified Spans, 202,800 known tokens, and 24 Scores left behind. The new replay job took 22.729 s and reported `already_present` 96, `trace_without_observations` 12, 0 newly verified Spans, and a null newly verified token total. Both checks returned no reconciliation differences for exact mapped Trace IDs, per-Trace Span IDs, Session IDs, and known usage. The 12 missing-usage Traces retained null usage. Replay showed no duplicate Spans, invented usage, or growth in the reconciled totals.

- **Session, diagnosis, and Trace Compare.** The native error Session `imp1-6fb2c371bff834befdd204e69ca4c4e3b899e893d827a480824b30a61ee79d39` contained 11,500 known tokens. AgentLens `Tool Execution Results` identified `tool_error` Span `0c215cf5c26916c4` in Trace `6797344018a2701e2c671910f8f19fb3`. Trace Compare rendered that error run (6,200 known tokens, raw root `ERROR`) and the newer successful run `ae2b2c7995fd7d369308b70f3354c0b1` (5,300 known tokens, raw root `UNSET`). The API diagnosis and browser assertions passed.

## Store 2 — OceanBase CE 4.3.5.6

[Selected-default measurements and acceptance receipt](evidence/telemetry-import-concurrent-20261223/oceanbase-ce-summary.json)

| Measurement | Evidence |
| --- | --- |
| Live visibility and reads | Concurrent before/during/after p95 in ms. Live visibility 672.21 / 886.154 / 693.624. Session filter 708.607 / 809.077 / 734.674. Trace detail 343.623 / 418.559 / 363.487. |
| Drain | 0.683 s from final send to last visible ID. 100/100 visible, 0 missing. |
| Storage | Matched live-only control with `--minor-freeze`. Incremental occupied bytes 436,868. Incremental required bytes 528,384. |

### Phase windows and live reads

The job reached `completed_with_errors` at `2026-12-23T07:48:59.022834Z` with `trace_without_observations` 12, `verified` 96. The API first observed a verified Trace at 22.41 s with later deliveries pending. The live-only control used the same configured cadence and matched the during duration (29.469 s concurrent, 29.472 s control).

All phase boundaries below are UTC on December 23, 2026.

| Phase | Concurrent start → end | Concurrent s | Control start → end | Control s |
| --- | --- | --- | --- | --- |
| warmup | `07:47:49.911718` → `07:47:59.913982` | 10.002 | `07:50:08.987492` → `07:50:18.992530` | 10.005 |
| before | `07:47:59.913982` → `07:48:29.917841` | 30.004 | `07:50:18.992530` → `07:50:48.993217` | 30.001 |
| during | `07:48:29.917841` → `07:48:59.386988` | 29.469 | `07:50:48.993217` → `07:51:18.465345` | 29.472 |
| after | `07:48:59.386988` → `07:49:29.388270` | 30.001 | `07:51:18.465345` → `07:51:48.471092` | 30.006 |
| drain | `07:49:29.388270` → `07:49:29.603901` | 0.216 | `07:51:48.471092` → `07:51:48.670421` | 0.199 |

Latency cells show **n / p50 / p95 / max / Δp95** in milliseconds, except for the sample count.

| Phase | Measurement | Concurrent | Live-only control |
| --- | --- | --- | --- |
| warmup | Live visibility | 11 / 609.339 / 657.34 / 657.34 / — | 10 / 623.565 / 805.449 / 805.449 / — |
| warmup | Session filter | 11 / 641.961 / 664.866 / 664.866 / — | 10 / 647.259 / 674.492 / 674.492 / — |
| warmup | Trace detail | 10 / 317.462 / 334.709 / 334.709 / — | 10 / 326.234 / 345.663 / 345.663 / — |
| before | Live visibility | 29 / 633.337 / 672.21 / 688.433 / — | 31 / 637.642 / 679.675 / 680.601 / — |
| before | Session filter | 29 / 669.614 / 708.607 / 720.679 / — | 30 / 671.41 / 716.046 / 720.111 / — |
| before | Trace detail | 30 / 330.101 / 343.623 / 346.001 / — | 31 / 333.703 / 351.826 / 363.786 / — |
| during | Live visibility | 30 / 681.1 / 886.154 / 1067.76 / +213.944 | 29 / 654.861 / 679.17 / 680.159 / -0.505 |
| during | Session filter | 29 / 722.787 / 809.077 / 835.514 / +100.47 | 29 / 692.592 / 723.529 / 726.416 / +7.483 |
| during | Trace detail | 30 / 343.355 / 418.559 / 818.372 / +74.936 | 29 / 334.641 / 352.178 / 357.319 / +0.352 |
| after | Live visibility | 30 / 665.836 / 693.624 / 696.071 / +21.414 | 30 / 663.129 / 701.451 / 713.965 / +21.776 |
| after | Session filter | 30 / 712.807 / 734.674 / 742.132 / +26.067 | 30 / 707.737 / 747.111 / 751.199 / +31.065 |
| after | Trace detail | 30 / 345.381 / 363.487 / 367.156 / +19.864 | 30 / 337.687 / 368.637 / 378.784 / +16.811 |
| drain | Live visibility | 0 / — / — / — / — | 0 / — / — / — / — |
| drain | Session filter | 0 / — / — / — / — | 0 / — / — / — / — |
| drain | Trace detail | 0 / — / — / — / — | 0 / — / — / — / — |

Each counter cell shows **errors / timeouts**. Visibility polling counters use the phase when the poll started.

| Phase | Concurrent visibility poll · Session · Detail | Control visibility poll · Session · Detail |
| --- | --- | --- |
| warmup | 4/0 · 0/0 · 0/0 | 3/0 · 0/0 · 0/0 |
| before | 3/0 · 0/0 · 0/0 | 4/0 · 1/0 · 0/0 |
| during | 3/0 · 1/0 · 0/0 | 0/0 · 0/0 · 0/0 |
| after | 0/0 · 0/0 · 0/0 | 0/0 · 0/0 · 0/0 |
| drain | 0/0 · 0/0 · 0/0 | 0/0 · 0/0 · 0/0 |

The concurrent run recorded one Session filter error during import. The control also recorded one Session filter error before its during window.

Concurrent sends recorded 0 errors and 0 timeouts. Visibility polling recorded 10 errors and 0 timeouts. The control made 100/100 accepted Traces visible with 0 missing IDs, 0 send errors, 0 send timeouts, 7 visibility poll errors, and 0 visibility poll timeouts.

### Settled storage

Both runs requested a minor freeze and used a 10.0 s settle. Incremental historical bytes are the concurrent raw delta minus the matched control raw delta. These methods measure different storage quantities and are reported independently.

| Method | Concurrent raw Δ, bytes | Control raw Δ, bytes | Incremental historical bytes |
| --- | --- | --- | --- |
| `information_schema.TABLES` (data and indexes) | 0 | 301,989,888 | -301,989,888 |
| `DBA_OB_TABLE_SPACE_USAGE.OCCUPY_SIZE` (used) | 521,077 | 84,209 | 436,868 |
| `DBA_OB_TABLE_SPACE_USAGE.REQUIRED_SIZE` (allocated) | 589,824 | 61,440 | 528,384 |
| `DBA_OB_TABLET_REPLICAS` (allocated replica bytes) | 0 | 0 | 0 |

`information_schema.TABLES` exposes lazily refreshed statistics. Its negative subtraction is retained as observed. The replica view reported zero change under minor freeze. Refreshing replica-size statistics requires major compaction, which this run did not exercise. Use the table-space view for this run's settled used and allocated bytes.

Selected per-table incremental bytes are shown below. The JSON receipt includes the full breakdown.

| Table | Occupied bytes | Required bytes |
| --- | --- | --- |
| `signoz.signoz_traces` | 88,283 | 86,016 |
| `signoz.signoz_trace_sources` | 4,468 | 4,096 |
| `signoz.signoz_trace_delete_ownership` | 7,367 | 8,192 |
| `signoz.__idx_500080_idx_span_start` | 8,340 | 8,192 |
| `aivision.aivision_telemetry_import_trace` | 65,106 | 61,440 |

### Browser acceptance, restart, replay, and diagnosis

- **First open and Results reopen.** Chromium rendered the first historical Trace 25.771 s after **Start**. The job was `running` with `discovered` 12, `trace_without_observations` 12, `verified` 84. Later batches were pending. Reopening from Results after completion passed and used the same target.

  `/trace?spaceId=fc9a0833-9449-4ab7-93d5-d82102cf2479&agent=langfuse&agent_uuid=1d888045-1e34-491f-ba9a-f516f73ddd71&source_system=signoz&traceId=5e0fe65659b217d4f463dac1205e163b&trace_from=2026-12-15T08%3A00%3A00.000Z&trace_to=2026-12-15T08%3A00%3A04.001Z`

- **Restart and replay.** `docker restart aivpr313ob-backend` exited 0 while the job was `running` with `accepted_unverified` 84, `discovered` 12, `trace_without_observations` 12. The worker resumed. The start-to-terminal elapsed time was 31.57 s, and the job finished with `trace_without_observations` 12, `verified` 96, 168 verified Spans, 202,800 known tokens, and 24 Scores left behind. The new replay job took 22.583 s and reported `already_present` 96, `trace_without_observations` 12, 0 newly verified Spans, and a null newly verified token total. Both checks returned no reconciliation differences for exact mapped Trace IDs, per-Trace Span IDs, Session IDs, and known usage. The 12 missing-usage Traces retained null usage. Replay showed no duplicate Spans, invented usage, or growth in the reconciled totals.

- **Session, diagnosis, and Trace Compare.** The native error Session `imp1-408546ffd9dd7e9c1029e0c3419c4f50e13b5766d134876251a68b749e632f2a` contained 11,500 known tokens. AgentLens `Tool Execution Results` identified `tool_error` Span `10d66192ecbc543b` in Trace `5e0fe65659b217d4f463dac1205e163b`. Trace Compare rendered that error run (6,200 known tokens, raw root `ERROR`) and the newer successful run `13d8b73c0b3d8edc904b47a80b42fb25` (5,300 known tokens, raw root `UNSET`). The API diagnosis and browser assertions passed.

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
window=(--window-from 2026-12-15T00:00:00Z --scale 12)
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

Set the deployment limits listed above before running the pilot and selected-default repeat. The commands above reproduce the selected-default workload. Use `--evidence-json` on the concurrent run to attach the actual image references, database version, limits, and history-origin persistence record for the installation being tested. Keep each pilot and repeat in a separate output directory. The UI hook saves browser screenshots in its output directory. The checked-in evidence contains the redacted JSON receipts.
