# Trace isolation experiments on OceanSeek

An ordinary Trace can wait behind a retry even when the database has room for it. Conversely, sending more work can make a short path slower. These experiments inform the [Trace delivery RFC](../../rfcs/trace-capacity-feedback.md). **None of the three final comparisons passed every performance criterion.** Keep the current rollout unchanged.

The results below come from synthetic workloads on Linux amd64 with OceanSeek 4.6.3.1 and experimental changes. They describe different experiments. Compare arms within the same row or pair only. The published data supports an offline timing check. Repeating the live experiments requires the prototype sender, receiver and fixtures, which are outside this documentation change.

## From large reads to write isolation

### Original test database

The historical fixture had 10 Traces, 278 Spans and 297,833,903 normalized bytes. It included a 128 MiB boundary case and a 156.02 MiB older Trace seeded directly. This tests reading existing data, independent of admission limits for new writes.

* **Body reads.** In each mixed mode, 1,125 synchronized waves read two ordinary fields and two roughly 6 MiB fields. Each read timed the first 128 KiB or the entire field if smaller, including SQL acquisition, ownership and revision checks, deletion checks and first-page digest validation. Switching from direct columns to selective blocks with per-worker buffer reuse reduced large-field first-page P99 from 779.582 to 57.264 ms. Ordinary P95 fell from 55.538 to 28.235 ms, still above 22.940 ms without competing large reads. The 1 MiB split point was specific to this fixture.
* **Contention.** In a separate 1/2/4 CPU tenant comparison, the revised path rejected all 576 oversized field requests with the expected 413. First-page P99 moved from 28.22 to 27.74 ms at 1 CPU and from 29.98 to 30.91 ms at 2 CPUs. Literal search at 1 CPU went from 28.36 to 34.62 ms. At 4 CPUs the pooled first-page and write P99s improved, but the second pair reversed both gains. Test individual operations under contention before choosing resource limits.
* **Revocation.** Isolated source deletion preserved seven reference response digests for unaffected reads. Reader removal also used a separate Django test client with test memberships. SQL visibility checks cannot establish physical reclamation or safe restore from a backup.

### Rebuilt test database

After the first machine was retired, the rebuild matched **10,738 historical field checks**. The two 2,304 MiB block layouts matched stored digest summaries. The 16,380 single-Span write inputs were reconstructed deterministically because the original random inputs were unavailable. Projection checks used 384 sources across 12 Spaces. Historical ownership information was incomplete. Comparisons below use the rebuild throughout.

| Experiment | Observation | Review implication |
|---|---|---|
| Prepare deletion of A while reading B under the same Agent | With the 156.02 MiB target, B succeeded on 0/2 layouts before and 2/2 after narrowing the gate, both during preparation and after commit pending cleanup. A remained blocked on 26/26 prepared reads. | Include absent IDs, cancellation, publication races and linked evidence in the gate tests. |
| Admit a diagnosis request for B while A is fenced | B alone moved from 409 to 200. A alone, A+B and an unknown selection still returned 409. | Keep atomic selections explicit when the caller requires complete evidence. |
| Replay A+B around a replacement of B in the mutable prototype | For the bounded writer, B revisions changed from `1,1,2,3,3` to `1,1,2,2,2` with receipt protection. The newer value survived. | This checks legacy replay protection. Under immutable ingestion the replacement itself would conflict. |
| Release workers while retries sleep | Across two 60 s pressure windows, on-time ordinary ACKs rose from 0/2,400 to 2,400/2,400. P99 fell from 63,106.964 to 310.067 ms. Quiet-window P99 rose from 62.992 to 719.996 ms. | Measure the quiet control as well as recovery. |
| Pack receipts for 65,520 synthetic versions | Rows fell from 65,520 to 1,141. Compacted MAJOR bytes fell from 2,387,231 to 2,093,060. Visible SSTable bytes **including retained versions rose** from 5,187,766 to 8,103,725. | Count the overlap through multiple merge cycles. Physical savings and billed cost remain unknown. |
| Batch writes and projection coordination | Across successive 120 s arms, ordinary lock timeouts fell from 14 to 8 with adaptations of [SigNoz #40](https://github.com/ob-labs/signoz/pull/40), then to 0 with paired raw/fact inserts and batched coordination. Ordinary 429 counts were 1,871, 1,363 and 593 out of 2,400. | Batching alone left ordinary work exposed to contention. |

The later receiver trial moved maintenance validation to the end of the transaction, used a generation check under lock, separated large work and ran SQL close to the database. Two cross-host candidate windows each confirmed 2,399/2,400 ordinary requests by cutoff with zero ordinary 429s, but P99 rose against each control. This motivated measuring the time before dispatch separately.

### What the receipt experiment establishes

The [storage experiment](https://github.com/antgroup/ai-vision/blob/4b74897eb06435a028549e93357e4aa714374b46/docs/testing/trace-receipts-and-retry-oceanseek-20261228.md#L33-L46) generated three synthetic name changes for each of 16,380 original Spans. Both layouts retained all 65,520 fingerprints. Packing changed how many rows held those fingerprints. Neither layout preserved the original content of an overwritten Span.

Under the [proposed immutable rule](../../rfcs/trace-capacity-feedback.md#preserve-the-first-accepted-span), delivering each original first and each change in a later request would yield 16,380 accepted Spans and 49,140 conflicts. A retained Span could supply the comparison directly or carry a single fingerprint. This is an expected outcome, **not a measured storage saving**. Compare the two ledgers with this simpler design under equal load and recovery conditions before changing a deployment.

## Sender comparison on the rebuild

The final trials used worktrees based on AI Vision `bba9a780` and SigNoz `c4442615`, with additional prototype patches. Those commits alone do not reproduce the experiment. Both arms used the same experimental receiver, receipt protection, per-Trace retry scheduling, two ordinary write slots and one bulk slot. The sender changed from two outstanding ordinary HTTP exchanges to a feedback-controlled ceiling of four. The first 100 ms control used an earlier sender build with the window disabled. Subsequent changes were confined to the opt-in path.

1. On a 1 CPU, 4 GiB tenant, take the same 2,496 ordered seeds for each run. Schedule 2,400 ordinary single-Span Traces, one every 50 ms starting at time zero. Add eight Traces under deletion preparation at the start. Cancel preparation at 90 s. Use the actual Antcollector exporter and a Linux harness running the native HTTP handler and transactions with a fixture identity.
2. Compete with nine other single writes, one 256-Span write, four projection jobs and 480 receipt packing attempts. Each run has isolated tables. For fixed delay, run separate processes on the same VM with 10 or 50 ms added on **each** side of an HTTP exchange. For the tunnel, send from macOS to Linux over SSH with uncontrolled network delay. The fixed delay is additional propagation time.
3. Count the first HTTP 200 with zero rejected Spans for each ordinary index. Require no missing or duplicate successes, admission errors, ordinary retries, 429s, 503s or observed lock timeouts. Check the final rows, receipts and revisions independently. Include late ACKs in latency.
4. Test three performance conditions separately. All 2,400 ordinary ACKs must arrive by 120 s. The steady rate in (10 s, 110 s] must reach 20/s without backlog growth. End-to-end P99 must be no worse than the matching control. These are experimental criteria.

| Path | Window | ACKs by 120 s | Steady ACK/s | Pending at 10 / 110 s | Pre-dispatch P99 ms | HTTP P99 ms | End-to-end P99 ms | Last ACK vs 120 s, ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 100 ms | off | 1,954 | 16.42 | 58 / 416 | 25,794.654 | 141.625 | 25,910.416 | +26,015.489 |
| 100 ms | on | 2,398 | 20.00 | 2 / 2 | 120.095 | 136.523 | 240.618 | +66.741 |
| 20 ms | off | 2,400 | 20.00 | 0 / 0 | 151.742 | 106.799 | 246.056 | −16.148 |
| 20 ms | on | 2,400 | 20.00 | 0 / 0 | 456.144 | 112.676 | 544.038 | −14.821 |
| Tunnel | off | 2,399 | 20.00 | 1 / 1 | 515.577 | 105.960 | 615.530 | +16.474 |
| Tunnel | on | 2,399 | 20.00 | 1 / 1 | 87.528 | 103.797 | 169.800 | +20.020 |

Pre-dispatch includes release jitter, encoding and queueing. Each percentile is computed independently. Each run eventually confirmed all 2,400 ordinary and eight gated Traces. Only gated work received 503s (112 per run). The ordinary integrity checks passed. Readback found 3,298 stored Spans and 3,298 unique receipts, 2,442 unchanged single-Span revisions and 26 projections with 625 call records per run. Application logs and transaction probes showed no lock timeouts. Rolling SQL audit samples did not cover every statement.

**Limitations.** At 100 ms, two final ACKs were in flight at cutoff. With releases at 119.900 and 119.950 s, 100 ms added delay and positive service time, 2,398 is the most this schedule can confirm by 120 s. Neither item was waiting for dispatch. At 20 ms both arms peaked at two concurrent ordinary exchanges. The candidate saw slow responses clustered in seconds 113–116. A previous control measured 74.925 ms P99 with incomplete SQL audit coverage. The cause of the regression is open. Earlier 100 ms candidates refused 91 and 21 ordinary offers respectively, and the latter also saw two ordinary 429s. Those incomplete runs are excluded from the final pairs. Repeat with alternating order, an identical binary, longer windows and multiple sender processes before interpreting these observations as a general improvement.

## Recalculate the ordinary ACK results

[The CSV](ack-latency-us.csv) contains 14,400 relative durations in microseconds. Each row covers one second of scheduled releases. Column `at_050ms`, for example, measures elapsed time from that second plus 50 ms to a successful ACK. The table excludes payloads, identities and wall-clock timestamps. It supports the timing calculations below. Pre-dispatch, HTTP, rejection and database checks above come from separate measurements.

Run from the repository root with Python 3. The output columns are path, window, ACKs by cutoff, steady ACK/s, pending at 10 and 110 s, nearest-rank P99 in ms and last ACK relative to cutoff in ms.

```bash
python3 - <<'PY'
import csv
from collections import defaultdict
from math import ceil

runs = defaultdict(list)
with open("docs/testing/trace-capacity/ack-latency-us.csv", newline="") as f:
    rows = csv.reader(f)
    next(rows)
    for path, window, second, *samples in rows:
        times = runs[path, window]
        assert len(samples) == 20 and len(times) == int(second) * 20
        times.extend(map(int, samples))

assert len(runs) == 6
for key, times in runs.items():
    assert len(times) == 2400 and min(times) >= 0
    acks = [i * 50_000 + us for i, us in enumerate(times)]
    cutoff = sum(t <= 120_000_000 for t in acks)
    rate = sum(10_000_000 < t <= 110_000_000 for t in acks) / 100
    pending = [sum(t > s * 1_000_000 for t in acks[:20*s]) for s in (10, 110)]
    p99 = sorted(times)[ceil(len(times) * 0.99) - 1] / 1000
    print(*key, cutoff, f"{rate:.2f}", *pending, f"{p99:.3f}",
          f"{(max(acks) - 120_000_000) / 1000:+.3f}")
PY
```
