# Stage 28 — Antcollector send scheduling and OceanSeek backpressure

## Scope

The [Stage 27 concurrency trial](trace-concurrency-oceanseek-20261228.md) kept two ordinary W1 slots and one bulk slot. The sender equated two database slots with two outstanding HTTP exchanges. A 100 ms network round trip alone uses both permits at 20 requests per second. That leaves no time for storage or retries.

The receiver and sender still start with the previous deployment profile. The [optional send window](../../antcollector/README.md#optional-remote-w1-send-window) requires explicit activation on the trace exporter. Logs, metrics, other exporter IDs, storage limits, tables, routing, projection settings and write concurrency are unchanged. Do not enable a larger rollout on this evidence.

## Design

* A small request can ask the receiver for a service duration. Only an authenticated, successful ordinary request with one Span, a matching explicit length and no policy rejection qualifies. Service includes W1 admission and write time. The receiver owns classification. Timing can neither elevate a request nor acknowledge an item.
* An exporter can overlap up to four independent exchanges, bounded by the configured workers. Each request keeps its own delivery and retry identity. An old receiver, short path or silence restores conservative dispatch. Delayed retries and first attempts each track bulk work separately. At most one retry and one sender-classified bulk request run concurrently. The two constraints overlap when a bulk retry runs.
* The control signal is scoped to one exporter. It estimates path delay from exchange time less receiver service. Timer scheduling, proxy delay and server work outside the measurement are still in that estimate. There is no fleet-wide coordination.
* Measurements reflect a 20/s trial. The 75 ms freshness limit is 1.5 release intervals. The 100 ms slow-service threshold is the W1 admission wait. A 429 or transport failure immediately closes extra permits and starts a cooldown. A 503 retries the affected envelope without penalizing unrelated Traces. An explicit overload does not bypass the per-envelope Retry-After or retry deadline.
* At one second of fresh queue age, continuing admission requires two valid ordinary first-attempt confirmations within 500 ms, one within 250 ms. At two seconds the ordinary gate closes unconditionally. The bulk gate closes at one second. No waiting payload is moved outside the original admission budget. Rejected offers require upstream retries. An earlier asynchronous stage in a custom gateway can still hide backpressure.

## Protocol and acceptance

Use the isolated 1 CPU, 4 GiB OceanSeek 4.6.3.1 tenant on the Stage 23 rebuild. The original machine was reclaimed. The 2,496 ordered seeds have SHA-256 `7f4aa942b24c8f6f77514809e901f66043171205e037de1b03bae2c774d896e0`. The 2,408-Trace input has SHA-256 `34615acd189726b375d8a3e395174584904879046870d083ad712056d4ac5eb9`.

In every full window, schedule 2,400 ordinary Traces at 50 ms intervals and submit eight gated Traces with the first request. Cancel deletion preparation at second 90. The real exporter handles all retries. The Linux driver runs the production W1 handler and transaction code under a fixture identity. Each run includes nine competing singles, one 256-Span write, four projection jobs and 480 packing attempts. Only newly created per-run tables are cleared. Verify 3,298 stored Spans and corresponding unique receipts, 2,442 single-Span revisions unchanged, and 26 projections with 625 call records.

The fixed-delay tests run separate Linux processes on the same VM. Hold the database and W1 build fixed, switch the sender window off or on, and add 10 or 50 ms on each side of each HTTP exchange. These are software delays plus actual transfer, scheduling and service time. They model propagation only. The separate macOS-to-Linux path uses an SSH tunnel with no injected delay. Competition remains local to Linux in both topologies.

Count all ordinary HTTP attempts for 429s and all completed application logs for lock failures. Count each ordinary index once, on its first full 200 with zero OTLP rejections. Reject incomplete delivery, duplicate successful responses, upstream admission errors, ordinary retries or gate bypass. P99 is nearest rank from scheduled release to that success, including late acknowledgments. The prior stage specifies no absolute P99 threshold, so compare to the corresponding control. Queue time includes release jitter and encoding before first HTTP dispatch. Percentiles are computed independently.

The strict target is 2,400 ordinary confirmations by second 120. The last scheduled release is at 119.950 s. At 100 ms added RTT, even zero service leaves the last confirmation outside the window. The penultimate release also needs positive service time. Report the actual cutoff alongside the acknowledgment rate in (10, 110] seconds and backlog at each endpoint. Steady-state throughput alone cannot pass the strict cutoff.

## Failed iterations

A one-second cooldown after each slow success produced 91 refused offers and 2,309 final ordinary confirmations in the first 100 ms experiment. Retaining up to three permits for a slow success reduced refusals to 21 but produced two ordinary 429s, both retried successfully. The sender still launched work during a stall. These incomplete runs are excluded from latency acceptance. They motivated the freshness check, the tighter cap when service exceeds the admission wait and the bounded progress exception. Earlier 20 ms runs are retained separately in the evidence. One control lost approximately 17 seconds of SQL samples after an SSH disconnect.

## Paired results

Latency is in milliseconds. The first pair uses 100 ms added round-trip delay. The second pair repeats the 20 ms control after an audit interruption. Each pair uses a fixed sender schedule. The last pair uses a real tunnel with no artificial delay.

| Scenario | Window | ACKs by 120 s | Steady ACK/s | Backlog at 10 / 110 s | Pre-dispatch P99 | HTTP P99 | End-to-end P99 | Last ACK minus 120 s |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 ms | off | 1954 | 16.42 | 58 / 416 | 25794.654 | 141.625 | 25910.416 | +26015.489 |
| 100 ms | on | 2398 | 20.00 | 2 / 2 | 120.095 | 136.523 | 240.618 | +66.741 |
| 20 ms | off | 2400 | 20.00 | 0 / 0 | 151.742 | 106.799 | 246.056 | -16.148 |
| 20 ms | on | 2400 | 20.00 | 0 / 0 | 456.144 | 112.676 | 544.038 | -14.821 |
| Tunnel | off | 2399 | 20.00 | 1 / 1 | 515.577 | 105.960 | 615.530 | +16.474 |
| Tunnel | on | 2399 | 20.00 | 1 / 1 | 87.528 | 103.797 | 169.800 | +20.020 |

Each of the six runs confirmed all 2,400 ordinary Traces and eight gated Traces. There were no admission errors, ordinary 429s, ordinary 503s, ordinary retries, duplicate successes or application lock timeouts. The eight gated indices returned 503 before release, then each succeeded once. Every run matched the raw, revision, receipt and projection counts. The lock check covers handler errors, final outcomes and transaction probes. Rolling SQL audit samples had no nonzero result codes but did not cover every statement.

At 100 ms, the 446 outstanding items at cutoff fell to two in flight and zero waiting for dispatch. The strict cutoff remained open. The control used the first trial binary with the send window disabled. Later changes affect only the opt-in code path. The receiver and workload were fixed throughout.

With the real remote sender, pre-dispatch P99 fell from 515.577 to 87.528 ms while median exchange time stayed close to 67 ms. The last request was already on the wire at cutoff in both trials. Network conditions were uncontrolled. This observation is not a guarantee of improvement over arbitrary links.

The rebuilt inventory digest matched before and after the experiment. All 10,738 frozen historical fields matched. The rebuild still has incomplete legacy ownership information.

At 20 ms, **P99 regressed**. Both versions peaked at two requests in flight. The revised run experienced clustered slow responses during seconds 113–116. The earlier control with incomplete SQL coverage had a P99 of 74.925 ms, versus 246.056 ms in the repeated control. This spread rules out treating one pair as a stable estimate of receiver performance. No user-facing latency guarantee or larger rollout follows from these results.

## Controlled checks and remaining risk

The local checks below use the real sender against a controlled HTTP receiver on loopback. The two-slot test handler uses a 100 ms admission timeout. Its prescribed handler times incorporate observed work and wait, so it cannot recreate database contention exactly.

* At 100 ms added RTT, replay seven durations (75, 230, 274, 492, 394, 199 and 176 ms) on the corresponding indices in a 120-item subset. The intermediate sender hit a 429 on original index 2002 in every one of four alternating trials. The final sender saw none. Each delivered 480 unique successes. Pooled P99 rose from 1,040.275 to 1,062.146 ms. Avoiding overload can delay first attempts while a slow request drains. The final VM run peaked at 171 ms of native HTTP time, below the earlier 493 ms spike.
* At 20 ms, replay the same 160 service samples from indices 2220–2379 in both configurations. Four alternating pairs had no rejection or retry. Median per-run P99 was 740.713 ms off and 737.262 ms on. This comparison did not reproduce the full VM gap. It cannot isolate why storage slowed.
* Local checks include full Antcollector tests, the exporter race suite and vet, real gateway HTTP and gRPC backpressure, and receiver feedback and rejection tests. After both cold permits stalled, a waiting Trace reached the age gate. The next HTTP request got 503 with Retry-After 1, gRPC got Unavailable and accepted work drained.

Keep the send window disabled outside isolated validation. Next, correlate per-transaction wall time, admission, tenant scheduling and disk waits over repeated low-latency windows. Measure several senders together before increasing concurrency. Keep the original deadline counter and report in-flight work separately from unsent requests.
