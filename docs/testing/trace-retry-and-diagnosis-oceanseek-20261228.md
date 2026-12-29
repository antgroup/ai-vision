# OTLP replay and diagnosis isolation on OceanSeek, 28 December 2026

**Keep the rollout unchanged.** An independent Trace can finish during a sibling's deletion window. A duplicate of a version already committed by the protected receiver does not rewrite its replacement. The trial covers the [derived data lifecycle](../adr/trace-data-flow/layered-capacity-isolation.md#1d-derived-data-lifecycle) and [native diagnosis admission](../../agentlens/docs/adr/task/native-trace-admission.md).

## Baseline and inputs

The baseline is the integrated [Stage 23 implementation](trace-deletion-isolation-oceanseek-20261228.md) on AI Vision develop `bba9a780` and SigNoz main `c4442615`. Both sides ran on the same isolated Linux amd64 VM with OceanSeek 4.6.3.1, a one-CPU USER tenant and 4 GiB of tenant memory. These are the Stage 23 **rebuilt** inputs. No comparison used the retired original VM. The before and after inventory reports for 93 tables had the same file SHA-256, `75d3baf75951a7c188c22e0358a65a833a75cba9b4141047c15d73f190fb2f23`. The historical fixture matched on all 10,738 fields. The SigNoz release pin, production services, synchronous collection setting and rollout scope did not change.

Read 211 rows for the legacy path and the first 60 of those rows for W1, ordered by Trace ID from the 16,380-row W1 cohort. Reconstruct OTLP records with the same Trace and Span IDs, timestamps and probe data. Use new disposable table prefixes and verify the stored attributes and payloads against the source rows. The two input sets overlap. Separate two-record Collector probes use synthetic A and B, including explicit log UIDs. The paired diagnosis test takes two rows from the rebuilt cohort and checks both raw payloads before starting the control API.

## Delivery results

Seed A, prepare its deletion, deliver a mixed envelope twice and confirm both HTTP 503 responses have retry guidance. Write a newer version of B, cancel the deletion, then deliver both the old envelope and B alone. Inspect the raw value and source revision after each delivery.

| Check | Stage 23 | Stage 24 |
| --- | --- | --- |
| Legacy sibling payloads matching on first delivery | 210/210 | 210/210 |
| Legacy sibling revisions advanced by the duplicate | 210/210 | 0/210 |
| Legacy B revisions in delivery order | 1, 2, 3, 4, 5 | 1, 1, 2, 2, 2 |
| W1 sibling payloads matching on first delivery | 59/59 | 59/59 |
| W1 B revisions in delivery order | 1, 1, 2, 3, 3 | 1, 1, 2, 2, 2 |
| Final B after old versions returned | Old on both paths | New on both paths |
| Final Trace counts, legacy and W1 | 211 and 60 | 211 and 60 |

The actual Collector exporter queue sent OTLP protobuf over loopback HTTP to the matching SigNoz handler. The handler wrote B's newer value and cancelled A's fence between deliveries. It forwarded the storage response to the exporter. For legacy Traces, W1 and logs, the old queue delivered A+B twice. The candidate delivered B once with 200 and retried A alone after its 503. B kept its new value in all three cases. The relative order of the first two calls depends on queue consumers.

The receiver also checks mixed old and fresh Spans inside one Trace, shared log keys in both orders, untrusted media restoration metadata, rollback, concurrent copies, deletion markers and replay after an acknowledged write. A shared log UID uses the same physical key even with different timestamps. Its blocked versions wait together while another log key proceeds. W1 may return 429 at admission. The concurrency check drains all senders, honors retry guidance, resubmits throttled copies and repeats the acknowledged write. One source revision is expected. A separate deterministic test filled both admission slots. The first request returned 429 with a one-second retry delay and zero receipts. The retry and a repeat both returned 200 with one receipt and one source revision.

## Diagnosis results

The paired test used actual SigNoz HTTP handlers, AgentLens source resolution, command validation, writer acquisition and the publication guard inside an OceanSeek transaction. A deletion requested A and an absent ID. Only A had a retained source. The candidate verified the full requested set. The table shows admission followed by the AgentLens publication decision, checked independently.

| Requested diagnosis during preparation | Stage 23 | Stage 24 |
| --- | --- | --- |
| B only, same Agent | 409 / busy | 200 / open |
| A only | 409 / busy | 409 / busy |
| A and B together | 409 / busy | 409 / busy |
| Unknown selection | 409 / busy | 409 / busy |
| A after cancellation | Open | Open |

Separate OceanSeek checks cover writer-first ordering, prepared and committed commands, missing IDs, replay of released reservations, overlapping concurrent admission, upgrade of legacy writer rows and stale writer revocation. The AgentLens order-inversion test uses a fixture resolver and real database transactions. These tests exercise the publication guard without a model invocation. Django quick runs, pending history and background repair use local tests with simulated dependencies. With 100 pending A receipts, receipt 101 for B can progress. A comparison stays atomic. Rebinding a comparison removes inherited source references from the nested snapshot without changing the previous task.

## Cutover and limits

- The [gateway](../../antcollector/README.md#optional-trace-retry-isolation) and matching receiver support `SIGNOZ_AIVISION_TRACE_RETRY_ENABLED=true`. It defaults to off and is separate from W1. Drain older requests and enable the receiver first. The gateway still acknowledges queue admission asynchronously. A saturated queue or blocked consumers can delay independent Traces.
- SigNoz stores one signal and 32-byte fingerprint per distinct accepted version in `otlp_applied_versions`. It inserts these keys in the write transaction. There is no automatic expiry or historical backfill. Measure growth, deletion policy and retention before expanding the trial. A producer cannot use an identical historical version as a new correction without adding version information. There is no ordering guarantee for unseen versions, unstable identities or writes outside this path.
- Apply the nullable SigNoz writer scope and [AgentLens migration 015](../../agentlens/obschema/migrations/versions/015_trace_deletion_range.py) before relying on narrow admission. Unknown, dynamic, cross-Agent or otherwise unverifiable selection keeps a broader fence. Older readers can continue to serialize work. Drain active reservations before any schema rollback.
- The foreground checks compare the first and next page, search hit and miss, small Span, oversized field and full large Trace. All seven response digests matched. Only the oversized field returned 413. This exercise establishes behavior on this cohort. It does not qualify sustained throughput, tail latency, an entire deployed platform or an end-to-end diagnosis job.
