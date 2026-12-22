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
