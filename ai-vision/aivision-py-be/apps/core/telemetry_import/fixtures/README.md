# Self-Hosted Langfuse v3 Historical Import Fixtures

This directory contains the reproducible synthetic Langfuse v3 sample dataset, expected ID/usage manifest generator, and pure-Python local Langfuse v3 read-only REST server used to validate RFC 0005 / issue #309.

## Included Scenarios

1. **Multi-turn high-token Session (`sess-high-token-01`)**: two turns spanning two adjacent windows (`trace-high-turn-1`, `trace-high-turn-2`) totaling 11,500 known tokens (`> 10,000`), with a root `ERROR` and a failing `TOOL` span (`tool_error`).
2. **Missing-usage Trace (`trace-missing-usage`)**: a `GENERATION` observation without `usageDetails` verifying unknown usage remains `null` rather than `0`.
3. **Boundary-crossing Trace (`trace-boundary-crossing`)**: trace timestamp inside `[window_from, window_to)` with a child observation starting after `window_to`, proving observations are fetched unclipped by `traceId`.
4. **Missing-parent Trace (`trace-missing-parent`)**: dangling `parentObservationId` mapped deterministically and classified as `missing_parent`.
5. **Zero-observation Trace (`trace-zero-observations`)**: classified as `trace_without_observations` only after the final page succeeds, emitting no synthetic root span.
6. **Degraded timing Trace (`trace-degraded-timing`)**: missing `endTime` (`end_time_missing`) and `endTime < startTime` (`end_time_before_start` + `end_time_clamped`).
7. **Billing metadata, long metadata, and media references (`trace-billing-and-media`)**: `aivisionBillingMode` / `aivisionBillingProvider` promotion through `normalize_langfuse_otlp_payload`, `>200`-character metadata preservation, legacy v3 trace-level I/O placement, and verbatim `@@@langfuseMedia:...@@@` retention.
8. **Two-project `session-1` isolation pair**: Project A (`proj-alpha-v3`, `session-1`, root error, 4,000 tokens) and Project B (`proj-beta-v3`, `session-1`, success, 7,000 tokens).
9. **Window-bounded Scores**: scores inside and outside the primary window, plus a score on an unimported trace, for `audit_left_behind`.

## CLI Usage

Run from `ai-vision/aivision-py-be`:

```bash
# Print deterministic expected mapped Trace/Span/Session IDs and token totals
uv run python -m apps.core.telemetry_import.fixtures.langfuse_v3_sample manifest \
  --origin https://langfuse.example.internal \
  --project-id proj-alpha-v3 \
  --agent-uuid 00000000-0000-4000-8000-000000000309

# Seed a real self-hosted Langfuse v3 instance and print its expected manifest
uv run python -m apps.core.telemetry_import.fixtures.langfuse_v3_sample seed \
  --host http://127.0.0.1:3000 \
  --public-key pk-lf-example \
  --secret-key sk-lf-example
```

## Live Collector and SigNoz validation

Run from `ai-vision/aivision-py-be` against a disposable Space and Agent with a working SigNoz trace data source. The harness serves synthetic Langfuse data locally. It creates real jobs and telemetry that remain on the target. Use an account with import management and trace read permissions. Supply the local account email as `--username`. Deployments with Bearer authentication can use `--auth-token "$JWT"` instead of the email and password pair. The bundled backend uses session cookies and CSRF.

Enable `AIVISION_TELEMETRY_IMPORT_ENABLED=true` with one backend replica, the embedded worker and a writable wake path. Configure `AIVISION_NATIVE_TRACE_HISTORY_START` at or before `2026-11-10T00:00:00Z`. Allow the advertised source on the backend, for example `AIVISION_TELEMETRY_IMPORT_ALLOWED_HOSTS=http://host.docker.internal`. The hostname must resolve from the backend container. A host-only rule accepts the ephemeral port. To restrict the rule to one port, include it and pass the matching `--port`. Restrict access to the fixture server to your test network.

For Docker Compose with seekdb or OceanBase CE, set the variables below to the published addresses and test credentials. The optional live probe uses the full Collector OTLP/HTTP traces URL and an ingest token for the same Agent, valid for the entire run. For the cancellation check, set `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, and `DB_PASSWORD` for the backend database. The defaults are `127.0.0.1:2881`, database `aivision`, user `root`, and an empty password. The check runs a scoped SELECT that returns whether the cancelled job's encrypted credentials field is empty. A user with read-only access to the two queried tables is sufficient.

```bash
uv run python -m apps.core.telemetry_import.fixtures.live_validation \
  --base-url http://127.0.0.1:5174 --space-uuid "$SPACE_UUID" --agent-uuid "$AGENT_UUID" \
  --username "$EMAIL" --password "$PASSWORD" \
  --bind-host 0.0.0.0 --advertise-host host.docker.internal \
  --otlp-url http://127.0.0.1:4318/v1/traces --ingest-token "$INGEST_TOKEN" \
  --live-rps 1 --scale 10 --out /tmp/telemetry-compose
```

For a source-built All-in-One image, run the harness within the container so the backend can reach the loopback fixture and the harness can reach the seekdb socket. Set `AIVISION_TELEMETRY_IMPORT_ALLOWED_HOSTS=http://127.0.0.1` in the deployment. The command below writes to the mounted data directory.

```bash
docker exec -w /opt/aivision/backend -e DB_HOST=/run/aivision/seekdb.sock \
  "$AIO_CONTAINER" .venv/bin/python -m apps.core.telemetry_import.fixtures.live_validation \
  --base-url http://127.0.0.1:5174 --space-uuid "$SPACE_UUID" --agent-uuid "$AGENT_UUID" \
  --username "$EMAIL" --password "$PASSWORD" \
  --out /data/telemetry-aio
```

- With a shared network namespace, omit both host flags and allow `http://127.0.0.1`. To include the live probe inside All-in-One, add `--otlp-url http://127.0.0.1:4318/v1/traces --ingest-token "$INGEST_TOKEN"`. Use the HTTPS application URL if the deployment uses Secure session cookies. A fresh source origin or Agent keeps the first run isolated. Reusing a fixed origin and Agent can make the initial job a replay.
- For Agent-specific routing, pass `--agent-product` and set `--agent-product-filter` to the SigNoz data source's configured filter for live spans. The Agent type and filter can differ.
- Each scale unit covers eight traces on November 10, 2026 UTC, including seven deliveries, 12 spans, 11,600 known tokens, one missing-usage generation, one zero-observation error and two eligible scores. Replay requires seven unchanged deliveries per unit. Increase `--timeout-seconds` for larger jobs.
- The separate control project delays observation requests by `--delay-seconds` (default 1). The `cancel` check exercises fetch-stage cancellation and verifies frozen progress, HTTP 409 on `resume` and `retry-failed`, and credential erasure in the database. In-flight write cancellation is covered by the [worker unit tests](../../tests/test_telemetry_import_worker.py). Use `--skip-control-checks` to omit the control jobs and database check.
- The command prints sanitized JSON and exits zero only if all enabled checks pass. `--out` adds `report.json` and `report.md`. With live probes, the report includes every accepted ID, send time, first observed latency and missing IDs after `--drain-seconds` (default 90). Polling resolution defaults to 0.5 seconds.

## RFC 0005 concurrent benchmark (Issue #313)

See the [December 23, 2026 validation report](../../../../../../docs/testing/telemetry-import-concurrent-20261223.md)
for the two-store results, frozen manifests, and release budgets.

Run the four acceptance stages independently on OceanBase CE and All-in-One
seekdb. Use a disposable Space and Agent on each stack. The tests submit real
jobs, write real telemetry, and run diagnosis. Capture a restorable deployment
snapshot before the pilot. In the deployment, enable the import feature, use a
supported worker mode, and persist a native history origin at or before
**December 15, 2026 UTC**. Use the production Agent and collector routing, and
make the fixture address reachable and allowlisted from the backend.

Run the Python commands below from `ai-vision/aivision-py-be`. The examples use
Bash arrays. Export `BENCH_EMAIL`, `BENCH_PASSWORD`, and `BENCH_INGEST_TOKEN`
in the environment. The ingest token must authorize the collector for the same
Agent as the import. Alternatively, the Python driver accepts
`BENCH_AUTH_TOKEN` where Bearer authentication is available. The UI uses the
email/password account. Keep credentials out of evidence files and use a test
account.

```bash
benchmark=(uv run python -m apps.core.telemetry_import.fixtures.concurrent_benchmark)
target=(--base-url "$BASE_URL" --space-uuid "$SPACE_UUID" --agent-uuid "$AGENT_UUID")
fixture=(--bind-host 0.0.0.0 --advertise-host host.docker.internal --port 8363)
live=(--otlp-url "$OTLP_TRACES_URL" --live-rps 1 --probe-rps 1 --visibility-poll-seconds 0.25)
```

Add `--agent-product` to `target` when the Agent requires explicit product
routing. Add `--agent-product-filter` to `live` when SigNoz uses an
`ant.agent.product` resource filter. Use the actual configured filter value.

### Freeze a manifest offline

```bash
"${benchmark[@]}" manifest --origin http://host.docker.internal:8363 \
  --agent-uuid "$AGENT_UUID" --out /tmp/import-bench/frozen-manifest.json
```

The default anchor is `2026-12-15T00:00:00Z`, with a half-open 48-hour
window ending December 17, 2026 UTC. Use `--window-from` to freeze another
timezone-qualified anchor. Each scale unit has nine source Traces, eight
deliverable Traces, 14 spans, 16,900 known tokens, one absent usage total, one
zero-observation exception, and two eligible scores. The benchmark keeps the
original sample's eligible score cohort when widening the Trace window to
include the follow-up turn. The delayed-review score belongs to the original
fixture's out-of-window case. `--scale` defaults to 12. Unit zero preserves the
source IDs and contains the 11,500-token error Session and its newer successful
turn. The manifest hash describes the frozen JSON rows. Mapped IDs also depend
on the advertised origin, its port, the project, and the target Agent.

### Measure the concurrent run and the paired control

First run the pilot against the prepared snapshot. Pass an optional
`--evidence-json` with deployment revision, image and database versions, CPU
and RAM limits, and configured batch size and pace. Record the actual source
origin, readiness, and job pace from the written report.

```bash
"${benchmark[@]}" run "${target[@]}" "${fixture[@]}" "${live[@]}" \
  --storage-mode sql --out-dir /tmp/import-bench/concurrent
```

For a UI-driven concurrent run, install the frontend workspace dependencies as
usual and run `npx playwright install chromium` from `ai-vision/vfe`. Set
`UI_SCRIPT` to the absolute path of `scripts/telemetry-import-live-ui.mjs`
and export `BENCH_BASE_URL`, `BENCH_SPACE_UUID`, and `BENCH_AGENT_UUID`
for the same target. Use a fresh output directory for each hook.

```bash
"${benchmark[@]}" run "${target[@]}" "${fixture[@]}" "${live[@]}" \
  --storage-mode sql --out-dir /tmp/import-bench/concurrent-ui \
  --on-job-ready-cmd "node \"$UI_SCRIPT\" --out-dir /tmp/import-bench/ui" \
  --ui-result-json /tmp/import-bench/ui/ui-acceptance.json
```

The driver passes the ready Job ID, manifest path, origin, window bounds, and
expected UI result path to the hook. The `during` phase begins at invocation
and includes browser startup and sign-in. The separate Chromium clock starts
at the actual Start click and stops when a verified Trace renders a manifest
span. The script records a Job API snapshot immediately after render to
confirm later batches were still pending. It waits for completion, reopens the
same Trace from Results, verifies the native high-token Session, follows the
diagnosis finding to the expected tool span, and opens both runs in Compare.
The benchmark releases the UI post-checks after the settled storage snapshot
so diagnosis writes are outside the storage comparison. The default UI checks require the `Tool Execution Results` Rule to be
selectable on the target Agent. Screenshots and `ui-acceptance.json` are
written under the UI output directory.

To invoke the UI script directly from `ai-vision/vfe` with a ready job and
reachable fixture source:

```bash
node scripts/telemetry-import-live-ui.mjs \
  --base-url "$BASE_URL" --space-uuid "$SPACE_UUID" --agent-uuid "$AGENT_UUID" \
  --job-uuid "$BENCH_JOB_UUID" --manifest-json "$BENCH_MANIFEST_PATH" \
  --out-dir /tmp/import-bench/ui
```

The script also accepts `--email` and `--password`. Use
`--start-job=false` to attach to an externally started job and
`--run-post-checks=false` to measure only the first open and wait for
completion. When attaching, first-open timing is null because the browser
did not observe Start. Keep the fixture and deployment running until the job
ends.

For the live-only control, restore the original deployment snapshot first.
Use the same Agent, routes, database, warm-up and measurement settings. Obtain
`DURING_SECONDS` from `phases.during.duration_seconds` in the concurrent
report. Use the same scale and anchor on the control to preserve the workload
identity in the reports.

```bash
"${benchmark[@]}" run "${target[@]}" "${live[@]}" --mode live-only-control \
  --control-during-seconds "$DURING_SECONDS" \
  --storage-mode sql --out-dir /tmp/import-bench/control
```

Both modes require a seeded Trace to be queryable by both the fixed Session
filter and native Trace detail before warm-up. The default warm-up is 10
seconds, with 30 seconds before and after the import. Each read client has its
own authenticated session. The send, query, and phase times use one monotonic
clock. An operation belongs to the phase in which it starts. Visibility latency
belongs to the phase of the send, including successful reads during drain. The
report also counts visibility poll attempts by their own start phases. Probe and
visibility poll-attempt rows include `error_categories`. Live visibility totals include
`send_error_categories` and `poll_error_categories`, attributed to the send
phase. Categories use fixed labels such as `http_403`, `connection_error`, and
`invalid_json` and omit response bodies and credentials. Timeouts have separate
counters. Warm-up results have a separate row. Use `--baseline-timeout-seconds`
to set the seed deadline, `--drain-seconds` to set the final visibility deadline
(120 seconds by default), and `--settle-seconds` to set the wait before the final
storage snapshot (10 seconds by default).

For seekdb or OceanBase, add `--minor-freeze` to both paired runs when
using `--storage-mode sql` or `docker-seekdb`. The driver issues
`ALTER SYSTEM MINOR FREEZE` in autocommit mode and waits
`--settle-seconds` before each storage snapshot so recent writes can appear
in SSTable byte totals. The report records whether the freeze was requested
and whether it succeeded for each snapshot. If the storage account lacks
privileges or the server rejects the statement, the benchmark still records
both snapshots.

SQL mode uses `DB_HOST` (hostname or Unix socket), `DB_PORT`, `DB_USER`,
and `DB_PASSWORD` for the storage account. It records all visible tables in
the `signoz`, `aivision`, and `agentlens` schemas, including separate data
and index bytes from `information_schema.TABLES`. Where the deployment
exposes tablet sizes, it separately records allocated replica bytes by table,
the view used, and tables without matching rows. Tablet values include all
reported replicas and remain a separate measure from table statistics. If the
replica views are unavailable but the virtual table manager is readable, its
reported object sizes are recorded as a separate storage method.

For All-in-One, either run the Python driver where the seekdb socket is
reachable and select `--storage-mode sql`, or run it on the Docker host and
set `--storage-mode docker-seekdb --data-dir-container "$AIO_CONTAINER"`.
Docker mode runs `/usr/local/bin/python3` with the container's installed
PyMySQL and passes the connection settings and query as JSON over standard
input. For a container that ships the mysql CLI, set
`BENCH_DOCKER_SQL_CLIENT=mysql` to use it instead. Set `DB_HOST` to the
actual socket inside the container, for example `/run/aivision/seekdb.sock`.
To add settled apparent file sizes from
`du -sb`, use `--data-dir-container "$AIO_CONTAINER"
--data-dir-paths /data/seekdb,/data/signoz` with the actual disjoint paths.
Use the same storage methods for both paired runs. The reports preserve both
raw snapshots and each raw delta. An absent tablet view is recorded as
unavailable, and a missing storage method produces no matched subtraction.

### Restart, replay, and diagnosis

Restore the clean deployment snapshot again before this stage. Restart the
backend/worker container that owns the running import. The driver preserves
the fixture origin across both jobs. It calls the restart command with
literal arguments, waits for `/api/v1/ready`, then observes automatic resume.
It reconciles every delivered Trace against the report, the ID audit, the
verified journal, and native detail. A fresh replay must report the same IDs
as already present, verify zero new writes, and read back exact Span ID lists,
Session IDs, and token totals.

```bash
"${benchmark[@]}" restart-replay "${target[@]}" "${fixture[@]}" \
  --restart-cmd "docker restart $BACKEND_CONTAINER" \
  --out-dir /tmp/import-bench/restart
"${benchmark[@]}" verify-diagnosis "${target[@]}" \
  --manifest-json /tmp/import-bench/restart/manifest.json \
  --out-dir /tmp/import-bench/diagnosis
```

If the built-in Tool Execution Results Rule is missing, pass
`--agentlens-url "$AGENTLENS_URL"` and export `BENCH_AGENTLENS_TOKEN`.
The driver synchronizes the common Rules directly on the target scope. The
specialist sync endpoint manages separately configured specialists, and the
Core preset sync endpoint installs LLM presets. The newer Langfuse
`DEFAULT` root is emitted with raw OTLP `UNSET`; the expected successful
case permits that raw value and records it beside the comparison outcome.

### Summarize release acceptance

After the pilots set the numeric limits for each store. Example budget input
using illustrative values:

```json
{
  "first_open_ui_seconds": 15,
  "live_visibility_during_p95_ms": 3000,
  "live_visibility_delta_p95_ms": 1000,
  "session_filter_during_p95_ms": 400,
  "session_filter_delta_p95_ms": 150,
  "trace_detail_during_p95_ms": 250,
  "trace_detail_delta_p95_ms": 100,
  "session_filter_during_errors": 0,
  "session_filter_during_timeouts": 0,
  "trace_detail_during_errors": 0,
  "trace_detail_during_timeouts": 0,
  "drain_seconds": 15,
  "missing_live_ids": 0
}
```

```bash
"${benchmark[@]}" summarize \
  --concurrent-json /tmp/import-bench/concurrent-ui/concurrent.json \
  --control-json /tmp/import-bench/control/control.json \
  --restart-replay-json /tmp/import-bench/restart/restart-replay.json \
  --diagnosis-json /tmp/import-bench/diagnosis/diagnosis.json \
  --ui-json /tmp/import-bench/ui/ui-acceptance.json \
  --budgets-json /tmp/import-bench/budgets.json --out-dir /tmp/import-bench/summary
```

The summary writes `summary.json` and `summary.md` using the RFC's live
visibility and reads, drain, and storage rows. Explicit limits with absent or
over-budget evidence are marked unmet and return a nonzero exit code. With a
budget file omitted, only the mandatory zero-missing-IDs limit is evaluated.
The four probe error and timeout keys set nonnegative integer ceilings for
the concurrent run's `during` phase. A ceiling of zero requires a recorded
count of zero. The supplied control is checked for matching timing and load settings.
Restoring the same storage starting state remains an operator step.
