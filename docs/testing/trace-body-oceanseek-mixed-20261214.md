# OceanSeek mixed traffic beyond local cache capacity, December 14, 2026

Keep the layered capacity proposal (AI Vision path relative to docs/testing, `../adr/trace-data-flow/layered-capacity-isolation.md`) opt-in. Date routing is useful for locating content. The placement decision depends on repeated access, the cost of a first read and the local space needed for interactive queries. In this trial, selecting COLD for infrequently reused content left a smaller local cache footprint with a measurable first-read and remote-I/O cost. The trial also exposed admission failures that storage placement alone cannot prevent.

## What ran

This extends the isolated body experiment (AI Vision path relative to docs/testing, `trace-body-oceanseek-20261213.md`) and slow response checks (AI Vision path relative to docs/testing, `trace-body-capacity-20261213.md`). It used the staged SigNoz tree based on bd2175aa49c6 and the AI Vision design checkout based on e990f5324fa6, both with prior local work. Test overlays exercised real server handlers on Linux amd64 against OceanSeek 4.6.3.1. No public endpoints, feature defaults, retention policies or live ingestion flags changed.

- The database container had 2 CPUs and 12 GiB. The resource specification was 1 CPU, 5 GiB memory, 2 GiB data disk and 4 GiB logs. The USER tenant reported 4 GiB of memory and 1 GiB of data disk in GV$OB_UNITS. GV$OB_LOCAL_CACHE reported 1,873,343,940 allocated bytes for ss_macro_cache. Treat these as separate observations. A configured unit size alone does not establish the effective cache budget.
- Two otherwise identical date-partitioned tables held 2.25 GiB each. Each table held 2,048 historical, 128 middle and 128 recent objects. Each object was 16 deterministic, incompressible 64 KiB blocks. The control used AUTO for all dates. The alternative assigned COLD, AUTO and HOT respectively. The routing predicate included the date in both arms. An atomic batch wrote the two copies and their signature. Every timed read verified order, length, each block digest and the ordered digest list.
- The stable run began after tenant major compaction completed, with 4,843,196,308 MAJOR bytes across 18 table and LOB tablets. The formal run comprised 20 measured windows of 16 seconds, excluding setup and inter-window checks. Four rounds each had a no-body arm, historical AUTO/COLD and recent AUTO/HOT. Each pair used identical object order, alternating which arm went first. The historical workload read 2,048 distinct objects once per arm. The recent workload reused 128 objects 16 times per arm. The middle partition was reserved for separate checks. Cross-period comparisons therefore mix cache policy and reuse frequency.
- Per second, the foreground offered four metadata pages, three literal searches, four ordinary details and one over-budget detail. The first page had 20 of 25 visible Traces. Setup also checked the second page of five, two excluded foreign Traces and a negative query. The literal matched six valid projections. An unavailable projection containing stale matching text had to be reported as one unsearched Trace. The limited field was 8,388,609 bytes, one byte over budget.
- The concurrent synthetic OTLP writer offered four distinct single-Span Traces per second. Each carried a 6 KiB probe field. An independent connection checked the raw row, exact field, Span ledger and Trace ledger after each acknowledgement. The foreground, writer and block reader used separate processes and tables in the same tenant. This measures shared database pressure. It excludes network RTT to the user, gateway, identity verification, browser rendering, queue-to-projection delay and search freshness for a new write.
- Background reads used ordered SQL and digest checks at 32 objects per second. Their timings exclude a full selected-Span response, source authorization, normalization and serialization. The service measurements use the HTTP handler through serialization with synthetic identity. A 413 counts as correct only for the explicitly oversized field. The reported latency percentiles exclude unexpected responses, which are counted separately.

## Stable-window results

P95 in milliseconds by arm, using nearest rank. The no-body arm retains foreground reads and the OTLP writer.

| Background | Page | Search | Small detail | Expected 413 | OTLP write | Body | HTTP 429 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| No body | 12.87 | 18.29 | 1.36 | 2.90 | 19.08 | — | 0 |
| Historical AUTO | 12.81 | 16.42 | 1.44 | 30.88 | 20.11 | 22.50 | 0 |
| Historical COLD | 13.63 | 16.46 | 1.36 | 14.49 | 22.71 | 23.05 | 4 |
| Recent AUTO | 45.36 | 40.58 | 5.32 | 4.17 | 32.19 | 5.82 | 1 |
| Recent HOT | 12.41 | 15.11 | 1.23 | 2.86 | 17.78 | 5.37 | 0 |

All 8,192 block reads and all 1,280 OTLP writes passed. All 1,280 list requests returned the expected IDs in order. Search returned the expected result and completeness marker 959 times out of 960. Ordinary details succeeded 1,278 times out of 1,280. The oversized detail returned 413 on 318 of 320 attempts. The five misses across search and both detail classes received 429. The 8 MiB field test covers a selected Span. The whole-Trace capacity case was tested separately in the prior stage.

| Paired group | Body P50 (ms) | Remote data macro delta (MiB) | Local cache at start (MiB) | Local cache at end (MiB) |
| --- | ---: | ---: | ---: | ---: |
| Historical AUTO | 16.78 | 7014.01 | 338.98 | 1085.28 |
| Historical COLD | 17.64 | 7569.83 | 350.27 | 0.75 |
| Recent AUTO | 2.53 | 3.38 | 17.35 | 128.23 |
| Recent HOT | 2.54 | 0.00 | 21.04 | 149.82 |

The historical COLD windows recorded about 7.9% more remote data than historical AUTO. Each delivered 2 GiB of payload. Tenant-wide DATA_MACRO counters can include read-ahead, metadata activity and concurrent work. The no-body windows recorded 2.63 MiB. The end-of-run cache snapshot includes both base and auxiliary tablets and may span multiple physical versions. It cannot predict long-term disk cost. The recent AUTO page P95 varied from 11.8 to 77.5 ms across four windows. Treat its slow windows as a contention signal. With a short test and shared caches, the results cannot establish a guaranteed HOT speedup.

## Failure isolation and recovery

Every 429 in the stable run coincided with two overlapping foreground reads in the same process, including a search rejected while a page and a small detail were active. Four rejections occurred in the first historical COLD window and one in the first recent AUTO window. In a separate four-window transition run during compaction, the no-body window also returned five 429 responses. Other Traces retained their content and ownership checks, but access was temporarily unavailable to some readers. A policy change alone cannot promise isolation from global overload.

A separate test paused a list response and a search response while both held the two shared admission slots. Ordinary and oversized details both initially returned 429 with Retry-After of one second. With a 160 ms hold, one retry produced 200 and 413. With a 1,150 ms hold, one retry still produced 429. Releasing both slots restored 200 and 413. The probe used a controlled response writer and a test client. Do not infer that all product callers automatically retry.

## Rate and recovery follow-up

Eight additional 16-second windows revisited the COLD partition after the stable run. Within each pair, the low-rate workload read a subset of the high-rate objects. Each rate ran first twice. The foreground kept the original schedule. The test client retried each 429 once after one second, independently of the initial schedule. These windows have different cache histories from the stable run. Each rate had 768 initial foreground reads and 256 writes.

| Target objects/s | Read / scheduled | Page P95 (ms) | Search P95 (ms) | Write P95 (ms) | First 429 | Recovered | Still limited |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 8 | 512 / 512 | 18.64 | 15.20 | 31.88 | 1 | 1 | 0 |
| 32 | 1,830 / 2,048 | 53.06 | 85.47 | 74.73 | 6 | 4 | 2 |

The first high-rate window accounted for all six high-rate rejections. The sequential reader stopped issuing work at 294 of 512 objects after eleven start delays over one second. Peak scheduling delay was 1.69 seconds. The 218 unsent objects contribute neither successes nor latency samples. All issued objects passed. All foreground requests and writes continued. One ordinary detail and one over-budget detail still received 429 after retry. At the low rate, the only 429 was for an over-budget detail and the retry returned 413. The small sample and ordering effects preclude a fixed safe rate. The next load test should bound backlog and test explicit admission for interactive reads.

The final independent join covered all 1,957 single-Span writes including preparation, transition windows, warm-up and both measured series. Every raw row matched both ledger levels. All Trace IDs were distinct, all revisions were one, byte counts agreed and rejected Spans totaled zero. A separate check verified 128 middle-partition objects per arm and confirmed unchanged seed counts and digest rollups.

## Placement decision

Keep ownership, summary and search metadata on the interactive path. Continue using AUTO as a control for body data. Evaluate HOT for repeatedly accessed content and COLD for infrequent content where local residency is expensive. Preserve explicit 413 handling, the shared concurrency ceiling and the limited-read contract. Separate admission for small interactive reads, fair scheduling or a bounded 429 retry merit evaluation before rollout. Measure cost in errors and recovery time as well as latency.

The dates represent fixed synthetic access patterns. A day-based cutoff requires an access-by-age histogram, reuse distribution, tenant-specific latency targets and an acceptable remote-read budget. Do not hard-code a seven-day or thirty-day cutoff from this run. Record those statistics across the existing test period and replay representative age distributions before switching defaults.

## Reproduction boundaries

The local experiment archive contains the Go test overlays, seed and read programs, run order, verification script, raw timings, counters and binary digests. Build for Linux amd64 with Go 1.25.7 and the matching local SigNoz changes. A base commit by itself is insufficient. The overlay exercises the dated body trial. The query fixture publishes projections explicitly. Its search checks literal input matches in those projections. The separate background reader runs the dated SQL against synthetic block tables. It bypasses HTTP admission and shares only database resources with the foreground.

For a fresh run, use an isolated tenant and schema and update the lab identity guards for that environment. Prepare the writer and foreground fixtures once. Verify both copies before compaction. Keep transition measurements separate. Record the completed major-compaction SCN and check the physical tablet mapping before running the paired schedule. Record the new SCN and experiment-specific expected counts in the verifier. Compare sent and offered work, capture retry outcomes per request, and check both ledgers after the final window. The evidence package excludes deployment credentials.
