---
rfc: null
title: "Import historical traces from external Langfuse deployments"
kind: feature
status: draft
implementation_status: not_started
created: "2026-12-09"
decision_record: null
---

# Import historical traces from external Langfuse deployments

This proposal is a draft for discussion in [#265](https://github.com/antgroup/ai-vision/issues/265). Maintainers assign the RFC number. Nothing described here is implemented. Every check in [Validation and implementation scope](#validation-and-implementation-scope) is planned, not executed.

## Problem and goals

### Current state

A Space can attach an existing Langfuse deployment as a read-only `DataSource` with `source_system="langfuse"`. Trace lists, sessions, sharing and dashboards work against it. AgentLens diagnosis reads only `type="signoz"` datasets from AI Vision's own OceanBase / seekdb store. Traces left in external Langfuse therefore cannot be diagnosed, used in regression jobs, or compared in native Trace Compare against new traces. [Architecture overview](../../ai-vision/docs/architecture-overview.md) · [README](../../README.md#langfuse-integration)

New traffic can already move to AI Vision without code changes. The Langfuse SDK sends OTLP to `POST /api/public/otel/v1/traces` using `public_key=AgentUUID` and `secret_key=SpaceKey`. For older data the README only says "Plan any historical data migration separately". The platform has no guidance or tool for that.

### Who is affected

- **Regression and baselines.** A team that has moved production traffic wants AgentLens to diagnose the previous 30–90 days, or to compare a new Agent version with historical traces.
- **Retiring Langfuse.** A self-hosted Langfuse v3 cluster runs ClickHouse, PostgreSQL, Redis, object storage, and web and worker containers. The team cannot shut it down while it still holds the only copy of its history.
- **Split Spaces.** An early Space that wrote to external Langfuse and later switched to native storage has its history split across two sources.

### Goals

1. **One place in the product.** An *Import from Langfuse* page under **Space settings** (`/settings/langfuse-import`, with shortcut links from Langfuse onboarding and external Langfuse views) covers the whole task: cutover guidance, connection test, target checks, the import itself, progress and the report. Users do not need to find a separate runbook or install a separate tool.
2. Import a **closed** time window from Langfuse Cloud or self-hosted Langfuse v3 / v4+ into one AI Vision Agent. Use only Langfuse public APIs. The import survives backend restarts and is safe to repeat.
3. Imported traces read like traces that the Langfuse SDK sends live. They pass the same normalization, usage and cost rules and become eligible for AgentLens. They differ only in explicit import provenance.
4. Follow [CONSTITUTION §1.5](../../ai-vision/agent-plugins/CONSTITUTION.md) (missing is acceptable, fabrication is not) and §1.8 (prefer source timestamps and label degraded ones). Every import ends with a report that a user can audit.

### Non-goals

- Live or incremental synchronization, sync-on-read, or dual writes.
- Long-running work inside web request threads.
- Reading Langfuse ClickHouse or PostgreSQL tables directly.
- **Langfuse scores** (user feedback, evaluator results). AI Vision has no storage or semantic contract for them, and defining one is a separate RFC. Importing scores is outside this proposal. The report counts the scores attached to imported traces, so users can see what was left behind.
- Prompts, datasets, experiments, evaluators, score configs, custom model definitions, users, organizations and projects.
- Filtering by environment, trace name or tag. V1 imports every trace in the window.
- Any change to the read-only `source_system="langfuse"` provider.
- A standalone command-line migrator. See [Command line](#command-line).

## Facts the design depends on

The design relies on the behavior below. Each item was checked against `develop` (`4834afff`) and `main` (`cfc67ed6`, v0.7.0) and against Langfuse's published documentation on 2026-12-09.

| Area | Fact | Consequence for the design |
|---|---|---|
| Backend processes | Production runs `serve_with_projector`. It supervises gunicorn (one worker, four threads, 240 s timeout) together with long-running management commands such as `maintain_trace_read_model` and `recover_native_trace_deletions`, as well as ephemeral one-shot children such as `sync_model_pricing`. If a core child exits, the supervisor stops all of them for a supervised restart. [serve_with_projector.py](../../ai-vision/aivision-py-be/apps/core/management/commands/serve_with_projector.py) · [recover_native_trace_deletions.py](../../ai-vision/aivision-py-be/apps/core/management/commands/recover_native_trace_deletions.py) | The import runs in a management command (`run_langfuse_imports`), never in gunicorn threads: either as an idle-exiting ephemeral child in `embedded` mode or in an opt-in container reusing the backend image in `external` mode. One bad import or clean idle exit must never restart `gunicorn`. |
| Backend resource envelope | The default `backend` container has `mem_limit: 2G` shared across `gunicorn`, `maintain_trace_read_model`, and `recover_native_trace_deletions`. `signoz` also defaults to `mem_limit: 2G`, and `antcollector` runs a 512 MiB `memory_limiter`. Native queries enforce per-process admission (`AIVISION_TRACE_QUERY_CONCURRENCY=2`) and a 64 MiB per-request byte budget. [compose.yaml](../../deploy/docker/compose.yaml) · [gateway.yaml](../../antcollector/conf/antcollectorsignoz/gateway.yaml) · [memory_budget.py](../../ai-vision/aivision-py-be/apps/core/trace_query/memory_budget.py) | Running imports inside the same 2 GiB `backend` cgroup risks OOM or CPU contention with live traffic, and even an isolated import container shares `antcollector`, `signoz`, OceanBase/seekdb and projection maintenance. Support on-demand `external` worker containers (same image, separate cgroup, scaled 0→1→0) plus idle-exiting `embedded` workers, strict low concurrency and batch caps with 429/503/3037 backoff in Phase 2A (adding optional AIMD/cgroup auto-pause only if Phase 2A/2B All-in-One measurements show live-traffic degradation), and upfront readiness/sizing checks. |
| Server-side ingest precedent | The onboarding demo already writes Langfuse-shaped OTLP from the server. It calls `normalize_langfuse_otlp_payload(..., agent=agent)`, mints an ingest token with `key_id="onboarding-demo"`, calls `forward_otlp_traces` to the collector, checks `partial_success.rejected_spans`, and allows time for storage to settle. [onboarding_demo.py](../../ai-vision/aivision-py-be/apps/core/views/onboarding_demo.py) | The import worker reuses exactly these functions. Imported spans pass the same normalization, collector authentication and `spaceauth` stamping as live SDK traffic, and they do not consume gunicorn threads. |
| Ingest identity | The collector verifies the token's HMAC offline and stamps its claims, including `kid`, as trusted attributes. [ingest_token.py](../../ai-vision/aivision-py-be/apps/core/services/ingest_token.py) · [spaceauth processor](../../antcollector/processor/spaceauthprocessor/processor.go) | A per-job `key_id` (`langfuse-import:<job-uuid>`) records which import wrote each span, without a SpaceKey. |
| Ingress limits | `LangfuseOtelTraceView` and the collector's HTTP receiver accept up to 64 MiB. The view returns 503 when the Agent's SigNoz DataSource or `agent_product_filter` is missing. [langfuse_ingest.py](../../ai-vision/aivision-py-be/apps/core/views/langfuse_ingest.py) · [gateway.yaml](../../antcollector/conf/antcollectorsignoz/gateway.yaml) | Pre-flight checks the same DataSource condition before the import starts. Batches stay far below the limits. |
| Normalization | Explicit attributes win, and derived ones are recorded in `aivision.normalization.sources`. `session.id` becomes `gen_ai.conversation.id`. `user.id` is kept as `langfuse.user.id` before the collector strips untrusted identity. Usage is derived from `langfuse.observation.usage_details`. Client `aivision.otlp.*` provenance is removed and restamped from the OTLP scope. | The import emits the same raw `langfuse.*` attributes as the SDK and none of the derived `gen_ai.*` fields. |
| Metadata typing | Read-side metadata in `observations.py` is JSON-decoded when `langfuse_metadata_is_json()` is not `False`, whereas write-side `_normalize_billing_metadata()` in `langfuse_ingest.py` decodes only when it returns `True`. Today `langfuse_metadata_is_json()` recognizes only `scope.name == "langfuse-sdk"`. [sdk_metadata.py](../../ai-vision/aivision-py-be/apps/core/trace_query/semantics/sdk_metadata.py) · [observations.py](../../ai-vision/aivision-py-be/apps/core/trace_query/semantics/observations.py) · [langfuse_ingest.py](../../ai-vision/aivision-py-be/apps/core/views/langfuse_ingest.py) | Register `aivision-langfuse-import` in `sdk_metadata.py` to return `True`, and JSON-encode every metadata value on import so both write-side billing metadata promotion and read-side decoding recover exact types. |
| Trace assembly | The native read model accepts several parentless observations, explicit roots (`langfuse.internal.as_root` / `is_app_root`), orphans and cycles. It resolves trace-level fields from `langfuse.trace.*` attributes when present and otherwise falls back to the selected root observation. It rejects a trace with no observations. [observations.py](../../ai-vision/aivision-py-be/apps/core/trace_query/semantics/observations.py) | The import adds no synthetic root span. On legacy v3 sources, zero-observation traces are listed in the report and not written; on v4+/Cloud observations-first sources, they have no observation rows and are not discoverable. |
| Usage and cost | Langfuse flat buckets are exclusive. Missing usage stays null. A reported `langfuse.observation.cost_details` wins over pricing. Otherwise `AIVISION_MODEL_PRICES` applies at the observation's start time. Duplicate span IDs are counted once. [NATIVE_V1.md](../../ai-vision/aivision-py-be/apps/core/trace_query/langfuse/NATIVE_V1.md) | Copy `usageDetails` and `costDetails` verbatim. Never zero-fill them or run a tokenizer. |
| History origin | Native Langfuse public API reads (`NativeLangfuseService`) start at the deployment-wide `AIVISION_NATIVE_TRACE_HISTORY_START` and read forward in 31-day windows up to `AIVISION_NATIVE_TRACE_MAX_WINDOWS` (default 120). Data before the origin is stored but not returned by those reads, and exceeding the window cap fails with code `3038`. The origin must move earlier **before** older data is imported, and must never move later — so moving it back for one Space permanently widens the scan horizon (~12 extra 31-day windows per year) for **all** Spaces on that deployment. In All-in-One, `deploy/all-in-one/main.go` currently persists `TraceHistoryStart` in `/data/settings.json` and overrides the env var. Unbounded v1 reads fail explicitly beyond 10,000 unique traces. [NATIVE_V1.md](../../ai-vision/aivision-py-be/apps/core/trace_query/langfuse/NATIVE_V1.md) · [settings.py](../../ai-vision/aivision-py-be/aivision_backend/settings.py) · [all-in-one main.go](../../deploy/all-in-one/main.go) | Pre-flight checks both `history_start <= From` and `ceil((now + future_skew - history_start) / 31d) <= max_windows`, and explicitly warns operators about the permanent cross-Space scan impact before backdating. All-in-One is updated so an earlier `AIVISION_NATIVE_TRACE_HISTORY_START` env var advances the persisted origin safely (never later). |
| Storage idempotency and deletion | SigNoz keys spans by `(org, Space, trace, span)`, and a repeated write upserts the same row. Trace deletion ([RFC 0004](0004-trace-deletion.md)) leaves replay markers that discard later writes for deleted IDs, and `spaceauth`'s deletion gate returns gRPC `Unavailable` (HTTP 503 without `Retry-After`) while deletion runs. The gateway acknowledges before storage commits. [trace_deletion_gate.go](../../antcollector/processor/spaceauthprocessor/trace_deletion_gate.go) | Re-sending identical spans converges on the same rows. Resume needs no storage-side dedup table. The writer backs off on 503 even when `Retry-After` is absent. A trace deleted in AI Vision stays deleted after a retry and does not trip verification failure circuit breakers. Success is confirmed by reading data back. |
| Media storage | SigNoz extracts explicitly typed inline media in the same transaction that ingests the trace. The trace field keeps only an attachment reference. Limits: 16 MiB per file, a **100 MiB active attachment quota per Space**, and binaries **retained for 30 days**. Over-budget or unparsable media is shown as an error descriptor and the original field is kept. Unextracted inline data URIs in the frontend viewer are capped at 4 MiB. External URLs are not downloaded. The trace viewer shows `@@@langfuseMedia:…@@@` as an unresolved external reference. [Langfuse plugin README](../../ai-vision/agent-plugins/langfuse/README.md) · [traceMediaProjection.ts](../../ai-vision/vfe/src/components/traces/shared/traceMediaProjection.ts) | Media can be imported through ordinary ingest, with no separate upload call. The quota, 30-day retention and 4 MiB inline viewer cap mean media import must be opt-in, budgeted and verified against SigNoz's extractor for each block shape. See [Media](#media). |
| Stored secrets | Upstream credentials are stored as `*_ciphertext` fields encrypted with the existing `credential_service` (Fernet / MultiFernet). Spaces with a read-only external Langfuse `DataSource` already hold its host and read keys server-side. [credential_service.py](../../ai-vision/aivision-py-be/apps/core/services/credential_service.py) · [observation models](../../ai-vision/aivision-py-be/apps/core/models/observation.py) | Langfuse source keys use the same encryption mechanism and are erased when the import is closed. The UI can optionally reuse an attached Space external Langfuse `DataSource` without exposing secrets to the browser. |
| Protobuf | The backend already depends on `opentelemetry-exporter-otlp`, which provides `opentelemetry-proto`, and the ingest view parses OTLP with those classes. [pyproject.toml](../../ai-vision/aivision-py-be/pyproject.toml) | No new dependency and no hand-written encoder. |
| Permissions and Agent scope | Space RBAC separates `Admin` (`role=1`), `Developer` (`role=2`), and `Viewer` (`role=3`). High-impact Space-wide capabilities (`SPACE_SETTINGS_MANAGE`, `SPACE_KEY_MANAGE`, `LEGACY_LANGFUSE_KEY_MANAGE`, `MODEL_PRICING_MANAGE`) belong exclusively to `ADMIN_PERMISSIONS`. In Personal Spaces (`space.type == 1`), the owner is already `role=1` (Admin) and retains all non-member-management Admin permissions, while sensitive trace access also requires `agent.observation_subject_binding.user_id == request.user.pk`. `active_ingest_agents` includes `status=1` (active) and `status=2` (pending first trace). [permissions/constants.py](../../ai-vision/aivision-py-be/apps/core/permissions/constants.py) · [permissions/space.py](../../ai-vision/aivision-py-be/apps/core/permissions/space.py) · [trace_attachment.py](../../ai-vision/aivision-py-be/apps/core/views/trace_attachment.py) · [agent_installation.py](../../ai-vision/aivision-py-be/apps/core/services/agent_installation.py) | Because historical import writes large volumes into Space storage, shares Space attachment quota, initiates outbound requests, and can reuse Space external Langfuse `DataSource` credentials, restrict the entire feature to Space **Admins** (`role=1`) via a dedicated Admin-only permission (`TELEMETRY_HISTORY_IMPORT_MANAGE` in `ADMIN_PERMISSIONS`), plus Agent owner matching in Personal Spaces. Personal Space owners remain eligible automatically; Developers and Viewers get HTTP 403. Imports accept `status in (1, 2)` Agents and promote `status=2 -> 1` after the first verified batch. Worker verification uses internal `(space, agent)` scope (`user=None`) inside `query_memory_scope` so creator role changes do not break running jobs. |
| Outbound address guard | The backend has no shared guard for server-side requests to user-supplied URLs. | The import defines one. See [Security](#security). |
| Langfuse server vs API versions | Langfuse server generations (`v3` vs `v4+` / Cloud) expose different REST API endpoint versions per resource: **Observations** (`GET /api/public/observations` on v3 vs `GET /api/public/v2/observations` on v4+/Cloud), **Traces** (`GET /api/public/traces` on v3; deprecated in v4 observations-first), and **Scores** (`GET /api/public/scores` or `/api/public/v2/scores` on v3 vs `GET /api/public/v3/scores` on v4+/Cloud). | Probe resource endpoints independently during connection test and record the detected observations generation (`v2` / `legacy`) and scores API version (`v3` / `v2` / `v1` / `none`) on the job. |
| Langfuse v2 observations and v4 model | `GET /api/public/v2/observations` (Langfuse v4+ and Cloud) follows an observations-first model: `fromStartTime` / `toStartTime` (`>=` / `<`) and `limit` (default 50, maximum 1000), cursor in `meta.cursor` (pages may be empty while a cursor exists), ordered newest-first. `fields` groups are `core,basic,time,io,metadata,model,usage,prompt,metrics,trace_context`. `trace_context` exposes `tags`, `release` and `traceName`; `basic` exposes `userId`, `sessionId`, `version`, `environment` and `isRootObservation`. Trace-level `input`/`output`/`metadata` live on the root observation rather than a separate trace row, and zero-observation traces have no rows. Metadata values are truncated to 200 characters unless named in `expandMetadata`. [Observations API](https://langfuse.com/docs/api-and-data-platform/features/observations-api) | Paginate until `meta.cursor` is null, proactively cache recurring long metadata keys per job for `expandMetadata` (avoiding 2x re-fetch amplification), discover traces from observations, and rely on root-observation IO/metadata (matching `observations.py`'s root fallback). Mark `trace_without_observations` as not applicable on v2 sources. |
| Langfuse v3 legacy API | Self-hosted v3 has no v2 observations endpoint. Langfuse's migration guide uses `GET /api/public/traces` (page/limit, `fromTimestamp` / `toTimestamp`, returning trace-level IO/metadata) and `GET /api/public/observations` (page/limit, `traceId`). [Data migration cookbook](https://langfuse.com/guides/cookbook/example_data_migration) | A legacy extractor sits behind the same interface, capturing separate trace-level IO/metadata and reporting zero-observation traces. |
| Langfuse Scores API | Langfuse v4+ / Cloud replaces legacy score endpoints with `GET /api/public/v3/scores` (`fromTimestamp` / `toTimestamp`, cursor pagination, `limit <= 100`). Self-hosted v3 serves `GET /api/public/v2/scores` (or `/api/public/scores`). | Count scores left behind via a bounded time-window scan against Scores v3 (or v2/v1 on legacy) matched per page via batched DB lookups against `LangfuseImportTrace` (never an in-memory set of all imported trace IDs), rather than per-trace queries or `v2/observations`. If unavailable, report `null` instead of fabricating `0`. |
| Langfuse limits | Cloud caps request and response bodies at 5 MB. The General public API allows 30 / 100 / 1,000 requests per minute for Hobby / Core / Pro and Enterprise, shared across the organization. Self-hosted instances have no platform cap. [API limits](https://langfuse.com/faq/all/api-limits) | The user picks the deployment type and the page sets the request rate from it. The worker shrinks page sizes for large I/O. |
| Langfuse media | Token format: `@@@langfuseMedia:type={MIME}\|id={mediaId}\|source={source}@@@`. `GET /api/public/media/{mediaId}` returns `contentType`, `contentLength`, `url` and `urlExpiry`. The SDK replaces a data URI value with the token, and SDK helpers resolve tokens back to data URIs. [Multi-modality](https://langfuse.com/docs/observability/features/multi-modality) · [media API definition](https://github.com/langfuse/langfuse/blob/main/fern/apis/server/definition/media.yml) | Restoring the data URI in place restores the value the SDK originally saw. |
| Langfuse's own migration | Langfuse migrates between projects by re-ingesting over OTLP, the only ingest path that keeps original timestamps. It reuses a valid non-zero hex ID and otherwise truncates SHA-256 of the source ID. [Data migration cookbook](https://langfuse.com/guides/cookbook/example_data_migration) | Adopt the same transport idea and ID rule. |

## Proposal

### Summary

| Capability | Today | Proposed |
|---|---|---|
| External Langfuse `DataSource` | Read-only, not usable by AgentLens | Unchanged, and still used during the cutover window |
| Cutover guidance | One README sentence | Built into the import page. The README and docs site link to the page. |
| Historical import | None | *Import from Langfuse* page, import job API, and an on-demand backend worker (`embedded` ephemeral or `external` isolated container) |
| Langfuse media | Not transferred | Kept as references by default. Opt-in budgeted media import in Phase 4. |
| Scores | Not transferred | Not transferred, counted via bounded Scores API scan in the report, left to a separate RFC |

### User experience

The primary entry lives under **Space settings** (Admin-only, alongside Space-level Observation/Langfuse source details and API keys) and opens `/settings/langfuse-import`. For natural cutover discovery, `/access/langfuse-onboarding` links to it for Space Admins after the first trace is verified, and so does the notice shown for a Space with an external Langfuse source. The page is a five-step wizard. The import list on the same page shows earlier and running imports.

**1. Before you start.** Historical migration is infrequent and disabled by default at two layers so idle deployments incur zero extra requests or background resources:

- **Deployment switch (`AIVISION_LANGFUSE_IMPORT_ENABLED`, default `false`).** Operators explicitly opt in before the backend accepts import jobs or runs the worker.
- **Page on-demand switch (default off).** Opening `/settings/langfuse-import` renders only static cutover guidance and two choices, issuing **zero** backend readiness or trace probes on mount:
  - *No import needed.* If the old data will expire in Langfuse soon, keep the external Langfuse source attached as read-only until it does, then remove it. The page ends here with no backend calls.
  - *Enable migration & check environment.* When the user manually flips the switch on to start a migration, the page calls `GET …/langfuse-imports/readiness` and reveals the **Deployment readiness card** (whether `AIVISION_LANGFUSE_IMPORT_ENABLED` is enabled, active worker mode `embedded` or `external`, external worker heartbeat status or `embedded` wake-path writability, current container memory headroom, and `AIVISION_NATIVE_TRACE_HISTORY_START`).
    - If `AIVISION_LANGFUSE_IMPORT_ENABLED=false`, the card states clearly that migration is turned off at the deployment level and shows what the operator must enable.
    - If `external` mode is configured and no worker heartbeat has been seen in the last 60 seconds, Step 1 displays an upfront blocking banner with copyable operator commands (`docker compose --profile langfuse-import up -d` or `kubectl scale deployment/langfuse-importer --replicas=1`) and recommended sizing (`1 GiB RAM / 0.5 CPU`, stopped or scaled back to `0` after the migration completes), so users do not fill out later steps only to stall at launch.
    - If `embedded` mode is active, Step 1 states clearly that imports run inside the single-replica backend container (recommended for All-in-One or small/medium off-peak runs), warns if the wake-file directory is not writable, and links to `external` worker documentation for large or multi-replica deployments.
    - Once ready, Step 1 guides the user to send new traffic to AI Vision first (link to Langfuse onboarding) and, for the selected Agent, shows the time of its earliest native trace as the suggested end of the closed import window.

A separate collapsed/tabbed *View existing & running imports* control on the page lets returning users load `GET …/langfuse-imports` on click to check or resume an in-flight job without triggering new-import readiness probes. Turning the Step 1 switch back off only hides the wizard and stops readiness checks; stopping an active job always uses explicit **Pause** or **Cancel**.

**2. Connect Langfuse.** If the Space already has an enabled external `source_system="langfuse"` `DataSource`, the page offers a one-click option to reuse its stored connection server-side (the secret key is never returned to the browser). Otherwise the user enters the Langfuse host, public key and secret key manually. In either case, the user chooses the deployment type (Cloud Hobby, Cloud Core, Cloud Pro / Enterprise, or self-hosted). The deployment type sets the default request rate, and an advanced field can change it. **Test connection** checks four things without storing new keys:

- the address passes the [outbound guard](#security);
- the keys work, by calling `GET /api/public/projects` (it shows the project name);
- which API generation is available, by probing `GET /api/public/v2/observations?limit=1` (v2 or legacy) and checking Scores API availability (`v3` / `v2` / `v1`);
- the round-trip time.

Errors are shown separately: unreachable, blocked address, invalid keys, or unsupported version.

**3. Choose what to import.** The user picks the target Agent and the time range. Only `active_ingest_agents` (`status in (1, 2)`) with an enabled SigNoz DataSource are offered (and in Personal Spaces, only Agents owned by the caller). **Check** runs automatically and can be rerun:

| Check | Result |
|---|---|
| Agent is active or pending (`status in (1, 2)`), owned by the caller in Personal Spaces, and has an enabled SigNoz DataSource with `agent_product_filter` | Blocking |
| `AIVISION_NATIVE_TRACE_HISTORY_START` is set, earlier than *Now*, not later than *From*, and `ceil((now + future_skew - history_start) / 31d) <= AIVISION_NATIVE_TRACE_MAX_WINDOWS` | Blocking. The page shows the current values, explains what the deployment operator must adjust (env var + restart on Compose/K8s, or env/state update on All-in-One) before retrying, and explicitly warns that moving `AIVISION_NATIVE_TRACE_HISTORY_START` earlier is **deployment-wide and irreversible**: it permanently adds ~12 extra 31-day scan windows per year for Native Langfuse API reads across **all** Spaces (and consumes `AIVISION_NATIVE_TRACE_MAX_WINDOWS` headroom globally), while time-bounded UI views remain unaffected. Operators are advised to set the origin close to the earliest window actually needed rather than over-backdating. |
| *To* is at least one hour in the past (lets Langfuse's asynchronous ingestion settle) | Blocking |
| Another active import targets the same Space | Blocking |
| In `external` worker mode, at least one import worker has reported a heartbeat within the last 60 seconds; in `embedded` worker mode, the configured wake-file directory is writable | Blocking (`IMPORT_WORKER_OFFLINE` in `external` mode, showing the operator start command and recommended `1 GiB RAM / 0.5 CPU` sizing; `WAKE_PATH_UNWRITABLE` in `embedded` mode, showing the configured directory to make writable or mount as `emptyDir`). |
| Estimated traces, duration at the chosen rate, and approximate raw data volume, from stratified multi-point sampling (3–5 evenly spaced probe slices across *[From, To]* so skewed windows do not read as empty) | Information (reminds operators to check OceanBase / seekdb free disk space for the estimated volume) |
| Estimated traces exceed 100,000 (or exceed the recommended single-job volume for `embedded` / All-in-One mode) | Warning: recommends running a **1-day pilot window** first to verify real memory, latency and mapping on this deployment, then splitting the full range into smaller sequential windows (for example, by week or month) |
| Elevated current memory or load pressure (`embedded` cgroup memory above 65%, free memory headroom below 256 MiB in `embedded` / 128 MiB in `external`, or active query/ingest contention) | Warning: notes that the deployment is currently under load and recommends running during off-peak hours, lowering the write rate, or using an `external` worker container |
| Estimated native traces in the Space after import exceed 10,000 | Warning: unbounded list reads will fail, so use time-bounded views |
| Media references found in the sample | Information, and explains the media option |
| The range overlaps a completed import from the same Langfuse project into this Agent | Warning: repeated traces are overwritten, not duplicated |

**4. Import.** **Start** queues the job. The progress view shows the stages done, traces imported and failed, the current request rate (including an indicator when backoff is active) and an estimate of time remaining. **Pause**, **Resume** and **Cancel** are available. Leaving the page does not stop the import, and a backend restart resumes it.

**5. Report.** The report shows totals, verification results, issues grouped by category with non-success source trace IDs, and the count of media references and scores left behind (`null` with reason if the Scores API was unavailable; `trace_without_observations` marked `not_applicable` on v2/v4+ sources). It can be downloaded as a compact JSON file (never bloated with all succeeded trace IDs). While `LangfuseImportTrace` rows are retained (until 30 days after close), the page also offers a separate streaming download of imported native trace IDs for audit or [RFC 0004](0004-trace-deletion.md) batch deletion. **Retry failed** re-queues only the failed traces. **Close** finishes the job and erases the stored Langfuse keys (and, in `external` mode, reminds the operator to stop or scale the `langfuse-importer` container back to `0` when no more imports are planned). A job that is not closed is closed automatically seven days after it reaches a terminal state. The report also links directly to creating an AgentLens diagnosis job on the imported range and to Space settings for detaching the old read-only Langfuse source when ready.

The docs site keeps a short page that explains when to import and links to this page. It does not duplicate the procedure.

### Architecture

```text
Browser ──► Django API: readiness / test / create / check / start / pause / resume / cancel / retry / close / status / report / imported-trace-ids
                │ writes job rows (keys encrypted)
                ▼
        OceanBase: import job · stages · trace journal · worker heartbeat
                ▲ lease, heartbeat, checkpoint
                │
  run_langfuse_imports  (embedded ephemeral child OR external opt-in container)
     ├─► Langfuse public API            (GET only, rate-limited)
     ├─► normalize_langfuse_otlp_payload → ingest token → collector  (bounded batch + paced write + 429/503 backoff)
     └─► native trace read service      (bounded verification)
```

**Data model** (new tables in `apps.core`, following backend conventions: `aivision_` table prefix, `db_constraint=False` on all ForeignKeys, `gmt_create` / `gmt_modified` / `gmt_deleted` timestamps, and OceanBase `sqlmigrate_oceanbase` compatibility):

- `LangfuseImportJob` (`aivision_langfuse_import_job`): UUID, Space, target Agent, creator, credential source (`manual` or `space_datasource` reference), source host, Langfuse project ID and name, API generation (`v2` / `legacy`), scores API generation (`v3` / `v2` / `v1` / `none`), encrypted public and secret keys (`*_ciphertext`), `from` / `to`, rate, media mode and budget, `mapping_version`, `id_scheme`, state, lease owner and expiry, heartbeat, counters, report summary JSON, last error, `finished_at` / `closed_at` timestamps.
- `LangfuseImportStage` (`aivision_langfuse_import_stage`): one row per discovery stage. It stores the range, state, current cursor or page, and counts.
- `LangfuseImportTrace` (`aivision_langfuse_import_trace`): job, source trace ID, mapped trace ID, stage, span count, payload digest, state, error category, attempts. It is unique on `(job, source trace ID)`, indexed on `(job, state)` for retry, verification and cursor-streamed ID export lookups. During the job it also serves batched per-page lookups for `scores_left_behind` counting (keeping worker memory constant). To prevent unbounded table growth on million-trace jobs, `LangfuseImportTrace` rows are pruned 30 days after the job is `closed` (the compact report summary and non-success source IDs remain on the job row).
- `LangfuseImportWorkerHeartbeat` (`aivision_langfuse_import_worker`): worker ID, mode (`embedded` / `external`), host/pod name, last heartbeat timestamp, active job UUID, memory utilization. Refreshed every 15–30 seconds by running workers so readiness and pre-flight checks can confirm `external` worker liveness without container-orchestrator privileges.

**API contract and state machine** under Space-scoped v1 routes (`/api/v1/spaces/<space_id>/langfuse-imports/…`), returning the standard `{code, message, data}` JSON envelope (except `GET …/imported-trace-ids`, which streams `application/x-ndjson` on HTTP 200 and returns the standard JSON envelope on errors):

| Endpoint | Purpose |
|---|---|
| `GET …/langfuse-imports/readiness` | Return `enabled`, worker mode, external worker liveness (`worker_online`) or `embedded` wake-path writability (`wake_path_writable`), current memory headroom, and `AIVISION_NATIVE_TRACE_HISTORY_START` status |
| `POST …/langfuse-imports/test-connection` | Stateless connection test (manual keys or `use_space_datasource=true`); never stores new keys |
| `GET …/langfuse-imports` | List imports in the Space (most recent first) |
| `POST …/langfuse-imports` | Create a `draft` job (encrypts keys or copies encrypted credentials from the Space's external Langfuse `DataSource`) |
| `GET …/langfuse-imports/<job_uuid>` | Read job detail, stage progress and counters |
| `POST …/langfuse-imports/<job_uuid>/check` | Run blocking pre-flight checks and stratified sampling estimate (`draft` / `ready`) |
| `POST …/langfuse-imports/<job_uuid>/start` | Transition `ready -> queued` (re-checks blocking preconditions atomically) |
| `POST …/langfuse-imports/<job_uuid>/pause` | Transition `queued -> paused` or `running -> pausing` |
| `POST …/langfuse-imports/<job_uuid>/resume` | Transition `paused -> queued` |
| `POST …/langfuse-imports/<job_uuid>/cancel` | Transition active/paused job -> `cancelling` (or `cancelled` immediately when idle) and erase keys once halted |
| `POST …/langfuse-imports/<job_uuid>/retry-failed` | Transition `completed_with_errors` / `failed -> queued` for failed traces only (requires keys still present) |
| `POST …/langfuse-imports/<job_uuid>/close` | Transition terminal job (`completed`, `completed_with_errors`, `failed`, `cancelled`) -> `closed` and erase stored keys |
| `GET …/langfuse-imports/<job_uuid>/report` | Download the compact audit report JSON (summary + non-success source IDs only) |
| `GET …/langfuse-imports/<job_uuid>/imported-trace-ids` | Stream `mapped_trace_id` and `source_trace_id` (NDJSON, cursor-batched from `LangfuseImportTrace`) for audit or RFC 0004 deletion while rows are retained; returns HTTP 410 once pruned 30 days after close |

- Illegal state transitions return HTTP 409.
- Every endpoint requires Space **Admin** permission (`TELEMETRY_HISTORY_IMPORT_MANAGE` in `ADMIN_PERMISSIONS`, which covers Team Space Admins and every Personal Space owner), plus `agent.observation_subject_binding.user_id == request.user.pk` in Personal Spaces (`space.type != 2`). Developers (`role=2`) and Viewers (`role=3`) receive HTTP 403 and do not see the import entry in the UI. Create, start, cancel and close write to `SpaceOperationLog` under `CATEGORY_AGENT_ACCESS` (matching `onboarding_demo.py`).
- **Behavior when `AIVISION_LANGFUSE_IMPORT_ENABLED=false`** (evaluated *after* Admin RBAC so non-Admins still receive HTTP 403 and cannot probe deployment flags):
  - `GET …/langfuse-imports/readiness` still returns **HTTP 200** with `data.enabled: false` (so Step 1 can render the deployment guidance card).
  - Read-only history endpoints (`GET …/langfuse-imports`, `GET …/langfuse-imports/<job_uuid>`, `GET …/langfuse-imports/<job_uuid>/report`, `GET …/langfuse-imports/<job_uuid>/imported-trace-ids`) remain readable (**HTTP 200**, or HTTP 410 if trace rows were pruned) so Space Admins can audit or roll back completed imports after turning the feature back off.
  - All write, execution and outbound-probe endpoints (`test-connection`, `POST create`, `check`, `start`, `pause`, `resume`, `cancel`, `retry-failed`, `close`) return **HTTP 503** with an explicit disabled code (`langfuse_import_disabled`, matching `AIVISION_NATIVE_TRACE_DELETE_ENABLED`).
- Keys are write-only. No response returns them.

**Worker and resource isolation.** `manage.py run_langfuse_imports` follows the `recover_native_trace_deletions` pattern and coordinates with the API exclusively through OceanBase rows and leases. Because historical migration is an infrequent operation, both deployment modes avoid keeping idle Python memory occupied year-round. Mode is selected by `AIVISION_LANGFUSE_IMPORT_WORKER_MODE`:

- **`embedded` (single-replica deployments only — default for All-in-One and small/dev deployments).** `embedded` relies on a container-local wake file and therefore supports **single-replica backend deployments only**; any multi-replica Compose or Kubernetes backend deployment **must** use `external` mode. When `AIVISION_LANGFUSE_IMPORT_ENABLED=true`, `serve_with_projector` spawns `run_langfuse_imports --idle-exit 300` on demand (once on startup to resume interrupted jobs and run cleanup sweeps, and whenever the API touches the wake file on a newly queued job). The wake file lives by default at `os.path.join(AIVISION_LOG_DIR, ".langfuse-import-wake")` (overridable via `AIVISION_LANGFUSE_IMPORT_WAKE_FILE`, falling back to `tempfile.gettempdir()`); deployments enabling `readOnlyRootFilesystem: true` must mount a writable `emptyDir` at that path. Inside its existing supervisor loop, `serve_with_projector` polls the wake file's `mtime` via lightweight `os.stat()` every 1–2 seconds (requiring zero DB connections and no OS-specific filesystem watch dependencies). If the wake path is not writable, `readiness` reports `wake_path_writable: false` and `start` fails explicitly rather than leaving a job stuck in `queued`. After 5 minutes with no runnable jobs, the worker exits with code `0` to reclaim 100% of its Python RSS; like `sync_model_pricing`, a clean exit `0` is reaped without restarting `gunicorn`.
- **`external` (recommended for production Docker Compose / Kubernetes).** `serve_with_projector` never spawns the import worker in the `backend` container. Instead, operators start an optional dedicated container/Pod from the **same backend image** (zero extra image layers on disk, no new build pipeline) running `manage.py run_langfuse_imports` via a Docker Compose profile (`profiles: ["langfuse-import"]`) or a K8s `Deployment` defaulting to `replicas: 0`, and stop or scale it back to `0` once the migration finishes. Because the two containers sit in separate Linux cgroups (`backend` keeps its 2 GiB; `langfuse-importer` gets its own e.g. `1 GiB RAM / 0.5 CPU`), import spikes or OOM restarts cannot affect `gunicorn` or `maintain_trace_read_model`, and the control plane never needs Docker socket or K8s Pod-creation privileges. Running external workers refresh `LangfuseImportWorkerHeartbeat` every 15–30 seconds so Step 1 and Step 3 can verify liveness before launch.

Operational rules shared by both modes:

- The worker claims a `queued` job by setting a lease with an expiry in the job row, and renews the lease while it works. When a replica stops, another replica takes over after the lease expires.
- `AIVISION_LANGFUSE_IMPORT_MAX_RUNNING` (default 1) caps concurrent imports per deployment, and `AIVISION_LANGFUSE_IMPORT_ENABLED` (default `false`) turns the worker and all write/execution/outbound endpoints off by default (returning HTTP 503 while keeping `readiness` and read-only audit endpoints available to Admins) so idle deployments consume zero background resources.
- An exception inside a job marks that job `failed` with a category and continues. Only an unexpected fatal exception outside job handling exits non-zero; in `embedded` mode, `serve_with_projector` logs and cools down rather than tearing down `gunicorn` for an optional importer fault.
- Journal writes are committed per collector batch (rather than one DB transaction per trace) to limit write amplification on OceanBase / seekdb; because storage writes are idempotent, replaying at most one uncommitted batch after a crash converges cleanly. Pause and cancel (`pausing` / `cancelling`) take effect at the next batch boundary.
- **Phased live-traffic protection (lean Phase 2A, measured follow-up if needed).** Because historical import is infrequent and already constrained to 1 in-flight write at a low configurable rate with manual Pause/Resume, Phase 2A keeps runtime backpressure deterministic and minimal:
  - **Phase 2A baseline controls (both `embedded` and `external`):** strict single in-flight write request, configurable write rate cap (default ≤2 req/s), hard batch size cap (4 MiB uncompressed / 500 spans) to bound per-batch memory, exponential backoff with jitter on collector `429` / `503` (including `spaceauth` deletion-gate `503` responses without `Retry-After`) and on verification `3037` (`AIVISION_TRACE_QUERY_CONCURRENCY` saturation), plus explicit user **Pause** / **Resume**.
  - **Conditional follow-up (deferred until Phase 2A/2B measurements):** dynamic AIMD RTT write pacing (e.g., 500 ms latency ceiling) and cgroup memory watermarks with sustained-pressure `auto_paused_high_load` (configurable initial reference targets such as 75%/85% in `embedded` and 80%/90% in `external`) are **not** required in Phase 2A. Phase 2A/2B measures live ingest latency and container RSS on All-in-One + seekdb; adaptive AIMD / cgroup auto-pause is added only if those measurements show live-traffic degradation or memory headroom risk.
- When the target Agent starts in `status=2` (pending first trace), the worker promotes it to `status=1` after the first verified batch (matching `onboarding_demo.py`).
- On startup and periodic idle ticks, the worker sweeps terminal jobs older than 7 days to auto-close them and erase their stored keys, and prunes `LangfuseImportTrace` rows for jobs closed more than 30 days ago.

### Extraction

A range cut by observation start time can split a trace whose observations straddle the cut. Copying by range alone would import half a trace. The worker therefore uses ranges only to **discover** trace IDs, then copies each trace **whole**.

1. **Stages.** The import range is divided into discovery stages. The first stage spans one day. A stage that discovers more than 1,000 traces is split in half, down to 15 minutes, before its traces are fetched. Consecutive empty days are merged. This keeps each checkpoint small without asking users to choose a size.
2. **Discover (v2 — Langfuse v4+ / Cloud).** Page through `GET /api/public/v2/observations?fields=core&fromStartTime=…&toStartTime=…&limit=1000` until `meta.cursor` is null, including through empty pages. Collect distinct `traceId`s. Discovery reads all observations, not only roots, so traces without an ingested root are still found. Langfuse's cookbook skips those traces. Because Langfuse v4+ is observations-first, zero-observation traces have no rows here and are reported as `trace_without_observations: null` (`not_applicable`).
3. **Fetch (v2).** For each trace not yet in the journal, page through `GET /api/public/v2/observations?traceId=…&fields=core,basic,time,io,metadata,model,usage,prompt,trace_context`, bounded by the stage range widened by 24 hours on each side (`fromStartTime` / `toStartTime` provide bounded ClickHouse time-partition pruning on Langfuse v2 while still capturing ordinary stage-straddling traces). To avoid 2x request amplification on rate-limited deployments such as Cloud Hobby, the worker keeps a bounded per-job cache of recurring long (>200-char) metadata keys (e.g., LRU / top 30 keys within URL query-length limits, preventing high-cardinality random keys from triggering HTTP 414) and proactively includes them in `expandMetadata` on subsequent `traceId` fetches; a page is re-fetched only when a newly seen key appears truncated. If an observation sits at the `±24h` boundary, the worker widens the fetch window once automatically (e.g., to `±7d`) and re-fetches; only if an observation still sits at the widened edge is the trace flagged `possibly_truncated`. In Langfuse v4+, trace `input`, `output` and `metadata` live on the root observation rather than a separate trace row, so no per-trace `/api/public/traces/{id}` call is issued (preserving Cloud rate budgets and avoiding deprecated v4 endpoints).
4. **Legacy (v3).** When the connection test found no v2 observations endpoint, the job uses `GET /api/public/traces` with `fromTimestamp` / `toTimestamp` and page/limit for discovery. It records zero-observation traces as `trace_without_observations`, then uses `GET /api/public/observations?traceId=…` together with the discovered trace object for separate trace-level `input`, `output` and `metadata`. Page-based pagination is stable because the range is closed.
5. **Scores left-behind count.** After trace discovery/import finishes (using the same rate limiter), the worker scans scores over the job window via `GET /api/public/v3/scores` (cursor pagination, `fromTimestamp` / `toTimestamp`, `limit=100`) on v4+ / Cloud, or `GET /api/public/v2/scores` (fallback `/api/public/scores`) on v3. To keep worker memory bounded on million-trace jobs, the worker **never** loads all imported trace IDs into an in-memory Python `set`; instead, for each scores page (at most 100 rows), it deduplicates the page's `traceId` values and runs a single batched DB lookup against `LangfuseImportTrace` using the `(job, source_trace_id)` unique index (`O(page_size)` memory), incrementing the counter only for matched imported traces. This avoids both per-trace score queries and large in-memory sets. If the Scores endpoint is unavailable or errors out, the report records `scores_left_behind: null` with `scores_count_unavailable` rather than fabricating `0`.

Transport rules for every Langfuse request:

- One token bucket per job enforces the configured rate. Defaults are 0.4, 1.3 and 13 requests per second for Cloud Hobby, Core and Pro / Enterprise, which is about 80% of each published limit. The self-hosted default is 5 requests per second.
- 429 and 503 honor `Retry-After`. Other 5xx responses and timeouts back off exponentially with jitter. A trace that keeps failing is recorded as `source_failed`, and the stage continues.
- Pages that include I/O start at `limit=100`. The limit halves on 413, on a timeout, or when a response nears the 5 MB Cloud cap, and recovers after successful pages.

### Mapping contract

The output is the OTLP that the Langfuse SDK produces, so the existing normalization handles it once `aivision-langfuse-import` is registered in `sdk_metadata.py`. Mapping version `1`:

| Langfuse source | OTLP output |
|---|---|
| Resource | `aivision.import.source=langfuse`, `aivision.import.mapping_version=1`. No `service.name` or SDK resource attributes are invented. |
| Instrumentation scope | Name `aivision-langfuse-import`, version = AI Vision build version. Registered in `sdk_metadata.py` (`langfuse_metadata_is_json` returns `True`). |
| Trace and observation IDs | [ID mapping](#id-mapping). Original IDs are kept in `langfuse.trace.id` / `langfuse.observation.id`. |
| `parentObservationId` | `parent_span_id` mapped by the same rule. An unknown parent is kept, and the reader treats the span as an orphan. |
| Observation `name` | Span `name` |
| `startTime` / `endTime` | `start_time_unix_nano` / `end_time_unix_nano`. See [Time](#time). |
| `type` | `langfuse.observation.type` in lowercase (span, generation, event, agent, tool, chain, retriever, evaluator, embedding, guardrail) |
| `level`, `statusMessage` | `langfuse.observation.level`, `langfuse.observation.status_message`. `level=ERROR` also sets span status `ERROR` with the message. `error.type` is not invented. |
| `input` / `output` | `langfuse.observation.input` / `output`. Strings pass through, and other values are JSON-encoded with non-ASCII kept. |
| `metadata` | `langfuse.observation.metadata.<key>` with JSON-encoded values. Non-object metadata goes to `langfuse.observation.metadata`. |
| `model`, `modelParameters` | `langfuse.observation.model.name`, `langfuse.observation.model.parameters` |
| `usageDetails`, `costDetails` | `langfuse.observation.usage_details`, `langfuse.observation.cost_details`, verbatim JSON. Absent stays absent. |
| `completionStartTime` | `langfuse.observation.completion_start_time` |
| `promptName`, `promptVersion` | `langfuse.observation.prompt.name`, `langfuse.observation.prompt.version`. These are references only, because prompts are not imported. |
| Trace `name`, `tags`, `release`, `version`, `environment` | `langfuse.trace.name`, `langfuse.trace.tags`, `langfuse.release`, `langfuse.version`, `langfuse.environment` on every span of the trace |
| Trace `userId`, `sessionId` | `user.id`, `session.id` on every span. Normalization maps them to `gen_ai.user.id` / `gen_ai.conversation.id`. |
| Trace `input`, `output`, `metadata` | On legacy v3 (where the trace object carries independent fields), written as `langfuse.trace.input`, `langfuse.trace.output`, `langfuse.trace.metadata.<key>` on the selected root span. On v2 (v4+ observations-first), trace IO and metadata live on the root observation and are projected automatically by `observations.py`'s root fallback. See [Topology](#topology). |

The import does not emit `gen_ai.*`, `aivision.normalization.sources`, `aivision.otlp.*` or identity attributes. Normalization and the collector derive or stamp those. Conversion is a pure function of the source records and the mapping version. Attribute order is canonical, and no run-time values are written into spans, so the same input always yields the same bytes. The payload digest in the journal relies on this.

### ID mapping

The rule matches Langfuse's migration cookbook:

- **Trace ID.** Lowercase the source ID. If it is 32 hex digits and non-zero, use those bytes. Otherwise use the first 16 bytes of `SHA-256(sourceTraceId)`.
- **Span ID.** The same rule with 16 hex digits and 8 bytes, applied to `observation.id` and `parentObservationId`.
- All span IDs of a trace are computed before any span is emitted, so a parent that arrives after its children keeps its links.
- A hash collision inside one trace is reported as `id_collision`, never resolved silently.

Legacy UUID trace IDs are hashed, not hyphen-stripped, so the same source gets the same ID in AI Vision as in a Langfuse-to-Langfuse migration. The original value remains searchable in `langfuse.trace.id`. The rule is versioned as `id_scheme=1`. A future change creates a new version, and jobs keep the version they started with.

### Topology

- Parent links are copied as they are. A trace with several parentless observations keeps several roots, which the native read model already displays. No synthetic root is added.
- When the source identifies a logical root (v2 `isRootObservation`, or a single parentless observation), that span carries `langfuse.internal.as_root=true` (and, on legacy v3, any separate trace-level input, output and metadata). Without one, they go on the earliest parentless observation, or on the earliest observation if every observation has a parent. The report records which rule was used.
- On legacy v3 sources, a trace with **no observations** is listed in the report as `trace_without_observations` with its source ID, and is not written. On v2 (v4+ / Cloud) sources, discovery queries observations only, so zero-observation traces are outside discovery and `trace_without_observations` is reported as not applicable.

### Time

- `startTime` and `endTime` are copied at nanosecond precision. The import never uses ingestion time or neighboring spans.
- A missing `endTime` (an in-flight or crashed observation) is a labelled degradation under §1.8. The span gets `end = start` and `aivision.import.end_time_missing=true`. The report counts these spans.
- An end time earlier than its start time is verified against SigNoz / OceanBase storage behavior in Phase 1–2. If storage accepts negative durations cleanly without unsigned underflow or dashboard errors, it is kept and counted as `end_time_before_start`; otherwise it is clamped to `end = start` with an explicit provenance marker `aivision.import.end_time_clamped=true` and counted under `end_time_before_start` (per §1.8).

### Usage, cost and identity

- `usageDetails` and `costDetails` are copied verbatim. Missing usage is never zero-filled or estimated.
- A reported cost wins at read time. Without one, read-side pricing applies `AIVISION_MODEL_PRICES` at the observation's start time, or returns a null cost with a reason.
- The provider is inferred during normalization from the model name, as for live traffic.
- The collector stamps the target Space and Agent identity on imported spans. `kid=langfuse-import:<job-uuid>` records the job that wrote them. Source `userId` stays the application end user, never an AI Vision identity.

### Write path

- The worker packs whole traces into one `ExportTraceServiceRequest` per batch, capped at 4 MiB uncompressed and 500 spans. It passes the uncompressed serialized protobuf to `normalize_langfuse_otlp_payload(raw, None, agent=…)` (avoiding a pointless gzip compress-then-decompress round trip), mints a short-lived ingest token and calls `forward_otlp_traces` (uncompressed over loopback/cluster network, matching `onboarding_demo.py`, or gzipped once right before forwarding when remote compression is enabled).
- A trace larger than the cap is split by span. It counts as written only after all of its parts are accepted. A single span over the cap is sent alone if it fits the 64 MiB limit. Otherwise it is recorded as `span_too_large`, and the rest of the trace is still written. Input and output are never truncated.
- Default pacing is one request in flight and a configurable write rate capped at two requests per second by default. 429 and 503 honor `Retry-After` when present, and fall back to exponential backoff with jitter when `Retry-After` is absent (for example, `spaceauth`'s RFC 0004 trace deletion gate returns HTTP 503 without `Retry-After`). `partial_success.rejected_spans` marks the affected traces `rejected` with the collector message. Authentication or configuration failures pause the job with an explanation instead of retrying forever.
- Imports are background traffic. Phase 2 measures their effect on live ingest latency and tunes the defaults before release.

### Idempotency, resume and deletion

- Writes are idempotent at the storage key `(org, Space, trace, span)`. If the worker stops after the collector accepts a batch but before the journal records it, the next run sends the same bytes again and storage converges on the same rows. The read model also counts duplicate span IDs once.
- A job keeps its `mapping_version` and `id_scheme` for its whole life. **Retry failed** uses the same versions, so a retry never writes a second copy with different IDs.
- A trace deleted in AI Vision through [RFC 0004](0004-trace-deletion.md) leaves a replay marker, and its re-sent spans are discarded. Verification reports it as `absent_after_write`. The import never tries to force it back.
- Imported traces have one verified Agent writer, so they follow the normal [RFC 0004](0004-trace-deletion.md) deletion eligibility rules (which accept explicit native trace IDs in batches of up to 1,000). Because the job report JSON stores only compact summaries and non-success source IDs, callers needing to delete an imported batch stream `mapped_trace_id` values from `GET …/langfuse-imports/<job_uuid>/imported-trace-ids` while `LangfuseImportTrace` rows are retained (30 days after close); `aivision.ingest.key_id=langfuse-import:<job-uuid>` also remains stamped on imported spans for storage-side provenance.

### Verification and report

Collector acceptance means the gateway took the batch, not that storage committed it. After a settling delay (polling with backoff up to 90 seconds, matching `onboarding_demo.py`'s 45-second settling window), the worker reads sampled traces back through `SignozTraceProvider` inside `query_memory_scope`, using internal `(job.space, job.agent)` scope (`user=None`, matching `managed_projection.py`) and a tight `[min_start - 1m, max_end + 1m]` query window per trace so verification never triggers a 31-day full-history scan. It compares observation count, root resolution, start and end times, summed exclusive usage buckets, reported cost and session ID. By default it checks 200 random traces, and the user can choose to verify all of them. Checks run throughout the import. Five consecutive `verify_mismatch` results pause the job so a systematic mapping error stops early; `absent_after_write` (expected for traces deleted via RFC 0004) is recorded in the report and does **not** increment the circuit-breaker counter.

The compact report JSON stored on the job row contains:

- job settings without keys, start and end times, and the AI Vision version;
- traces discovered, fetched, written and verified, observations read and spans written, and requests, retries and backoff on each side, both per stage and in total;
- outcomes by category: `source_failed`, `rejected`, `span_too_large`, `id_collision`, `trace_without_observations` (legacy v3 only; `not_applicable` on v2), `possibly_truncated`, `absent_after_write`, `verify_mismatch`, the `end_time_missing` and `end_time_before_start` counts, and media categories;
- the number of scores attached to imported traces (`null` with `scores_count_unavailable` if the Scores API could not be queried), which were not imported;
- source IDs for non-success outcomes only (capped per category with a truncation flag if an extreme job fails broadly, so the job row JSON and download payload stay bounded; full succeeded trace IDs are never embedded in the report JSON and are instead streamed via `GET …/imported-trace-ids` during the 30-day `LangfuseImportTrace` retention window).

The report never contains keys or trace content.

### Media

Three options were compared:

| Option | Assessment |
|---|---|
| A. Keep tokens | Always safe, and the viewer already shows them as external references. The media itself is not available in AI Vision. |
| B. Upload with `POST /api/public/trace-attachments` and rewrite the field to an attachment block | Needs a SpaceKey the worker does not have, an attachment block shape for every message format, and ordering between attachment and span commits. |
| **C. Restore the data URI in place and let ingest extract it** | The Langfuse SDK replaced a data URI value with the token, and Langfuse's SDK helpers resolve it back. Putting the data URI back restores the value the SDK originally saw. SigNoz then stores it through the existing in-transaction media extraction, with the same type checks, quota, error descriptors and viewer support as live traffic. |

**Decision: A is the default, and C is the opt-in *Import media* setting.**

When *Import media* is on:

1. For each token, the worker inspects the token's `source` field (`base64_data_uri`, `base64`, `bytes`) and calls `GET /api/public/media/{mediaId}`. If `contentLength` is over 16 MiB, it keeps the token as `media_too_large`. Otherwise it downloads from the presigned `url` before `urlExpiry`, streaming with a 16 MiB cap, and checks the declared type and length.
2. It restores the value in the format expected by the enclosing block (`data:{contentType};base64,…` for `source=base64_data_uri`, or raw base64 for `source=base64` blocks such as Anthropic `image.source.data` / OpenAI `input_audio.data`, subject to SigNoz extractor confirmation before Phase 4 so unextracted values over 4 MiB never hit `traceMediaProjection.ts`'s inline viewer cap). Batches that contain media are capped so their base64 size stays under the batch cap.
3. The worker never downloads more than the user-chosen media budget. The default is half of the Space's 100 MiB attachment quota, so live traffic keeps room. After the budget is used, it keeps tokens as `media_budget`. Storage may still reject media for quota reasons. In that case the viewer shows its existing budget error, the original field is kept, and the report counts it.
4. A failed download never fails the trace. The token is kept and the failure is recorded.

The page states the limits before the user turns the option on. Imported binaries follow the 30-day attachment retention. For history older than that, the media may expire soon after the import, so the option is mainly useful for recent windows. The SigNoz maintainers must confirm two details before Phase 4: (a) whether 30-day retention counts from ingestion or from the trace timestamp, and (b) which raw-base64 vs data-URI block shapes SigNoz's server-side media extractor supports.

### Security

- **Source access is read-only.** The worker issues only `GET` requests to Langfuse and to media URLs.
- **Keys** are encrypted with `credential_service`, never returned by the API or written to logs or reports, and erased when the job is closed (manually or seven days after it finishes) or cancelled.
- **Outbound guard.** Both the connection test and the worker resolve the Langfuse host and media URLs and refuse loopback, link-local, private, multicast and unspecified addresses unless the deployment allows them. Every redirect target is checked the same way, and the worker connects to the address it checked. Self-hosted Langfuse inside a private network needs an operator allowlist (`AIVISION_LANGFUSE_IMPORT_ALLOWED_HOSTS`, hostnames or CIDRs). HTTPS is required unless the allowlist entry is marked as plain HTTP.
- **Scope.** The worker writes only to the job's target Agent. The collector stamps identity from the ingest token, so a job cannot write into another Space.
- **Abuse limits.** Each Space can have one active import at a time. Connection tests are rate-limited per user.

### Command line

The page is the supported interface, because the import runs on the server and keeps its state there. A later, optional `aiv` command could create a job, show its status and download its report through the same API, for scripted environments. It would not be a second import engine. That command is outside this proposal.

## Alternatives and tradeoffs

| Alternative | Benefit | Why it is not preferred |
|---|---|---|
| Keep read-only federation only | No engineering | AgentLens cannot use history, the Langfuse cluster cannot be retired, and Spaces stay split. It remains the documented choice for short retention. |
| Standalone `aiv migrate langfuse` command (the first draft of this RFC) | No server changes | Users would need a documentation page, a CLI install and a terminal. Progress would be invisible in the product, and state would live on one laptop. It would need its own encoder because the CLI keeps minimal dependencies, and it would load gunicorn threads through the public ingest endpoint. |
| Run the import inside a web request or a thread in gunicorn | Simplest code | Hour-long work in a pool of four threads with a 240 s timeout. A backend restart would lose progress. |
| A new import service or queue (Celery or similar) | Independent scaling | Adds a new codebase and broker dependency the deployment does not have. Running the same backend image in `external` worker mode gives full container-level CPU/memory isolation using the existing DB lease pattern. |
| A separate slim Python Docker image for the importer | Removes unused web/view files from the image | Imports still require Django ORM, OceanBase drivers, `opentelemetry-proto`, `requests`, `cryptography`, `langfuse_ingest` normalization and `trace_query`, so dependency savings are minimal while adding a permanent Dockerfile, CI build, signing and release-matrix tax. Reusing the `backend` image shares 100% of image layers (zero extra disk/pull cost), and running it on demand (Compose profile / K8s `replicas: 0→1→0`, or `--idle-exit` in `embedded`) eliminates steady-state RAM overhead. |
| Dynamically spawning an import container from Django when the user clicks Start | Zero manual operator step | Requires mounting `/var/run/docker.sock` or granting K8s Pod-creation RBAC to the web backend, which is a severe security boundary violation and breaks portability across deployment topologies. Static opt-in Compose profiles / K8s Deployments plus Step 1 heartbeat readiness checks keep permissions minimal and make startup instructions explicit. |
| A pure-Go importer inside `antcollector` or `aivision-cli` right now | Lowest memory/CPU footprint, zero Python overhead | Today ~750 lines of Langfuse → `gen_ai.*` normalization live only in Python (`langfuse_ingest.py`). Reimplementing them in Go would create dual-implementation drift (violating CONSTITUTION §1.6), while posting to Django's `/api/public/otel/v1/traces` would push all import traffic through Gunicorn's 4 threads. Moving normalization into an `antcollector` Go processor is a worthy separate RFC that will benefit both live traffic (#243/#244) and future Go-based import workers. |
| Run imports in AgentLens | AgentLens already schedules tasks | Its job model is diagnosis-specific, it does not own ingest credentials, and import is not a diagnosis concern. |
| Direct ClickHouse/PostgreSQL to OceanBase ETL | Highest throughput for very large self-hosted instances | Not available for Langfuse Cloud. Coupled to two private schemas. Bypasses ingest authentication, normalization, replay markers and ownership provenance. |
| Range-only copy without per-trace fetch | Fewer source requests | Splits traces at range edges, and partial traces would be diagnosed as if complete. |
| Synthetic root span for multi-root traces | One root per trace | Fabricates a span the read model does not need. |
| Prefixed hashes and UUID hyphen stripping (first draft in #265) | Namespaced hashes, readable UUIDs | Diverges from Langfuse's own tool. The original ID is kept in an attribute either way. |

## Impact and compatibility

| Component | Impact |
|---|---|
| `aivision-py-be` | New `aivision_langfuse_import_*` models and OceanBase-compatible migration, Admin-only permission `TELEMETRY_HISTORY_IMPORT_MANAGE` in `permissions/constants.py`, Space-scoped v1 API (including compact report JSON and streaming `imported-trace-ids` export), the `run_langfuse_imports` worker (single-replica `embedded` mode with `os.stat()` wake-file polling or multi-replica-safe `external` mode, fixed low-concurrency pacing, hard batch caps, batched DB scores counting, and 429/503/3037 backoff), the outbound guard, the conversion and extraction modules, registering `aivision-langfuse-import` in `sdk_metadata.py`, and new settings (`AIVISION_LANGFUSE_IMPORT_ENABLED`, `AIVISION_LANGFUSE_IMPORT_WORKER_MODE`, `AIVISION_LANGFUSE_IMPORT_WAKE_FILE`, `AIVISION_LANGFUSE_IMPORT_MAX_RUNNING`, `AIVISION_LANGFUSE_IMPORT_ALLOWED_HOSTS`). Existing OTLP normalization and forwarding functions are reused unchanged. |
| `vfe` | Admin-gated entry under **Space settings** opening `/settings/langfuse-import` wizard (including Step 1 default-off on-demand switch and deployment readiness card, optional Space external Langfuse `DataSource` reuse, pre-flight volume/load/1-day-pilot and batch-split warnings), progress (with backoff indicator), compact report download and streaming imported-ID export, Admin-only shortcut links from `/access/langfuse-onboarding` and the external-source notice, and `en-US`, `zh-CN` and `ja-JP` strings. |
| `antcollector` | No change. It receives imported batches through the existing pipeline and limits. |
| SigNoz / OceanBase / seekdb | More stored data, sized by the pre-flight estimate. Media import uses the Space attachment quota within the chosen budget. Moving `AIVISION_NATIVE_TRACE_HISTORY_START` earlier for one Space permanently widens the 31-day window scan horizon (~12 extra windows per year) for Native Langfuse API reads across **all** Spaces in the deployment and consumes global `AIVISION_NATIVE_TRACE_MAX_WINDOWS` capacity (time-bounded UI views are unaffected). |
| AgentLens | No change. Imported traces are ordinary native traces. Diagnosis rules that need fields Langfuse never recorded return their existing undetermined results. |
| Deployment | No new service codebase or image. Wire the `AIVISION_LANGFUSE_IMPORT_*` settings across `deploy/blueprints/aivision*.yaml`, rendered `deploy/docker/compose*.yaml` (including an opt-in `profiles: ["langfuse-import"]` `langfuse-importer` service reusing the `backend` image with its own memory/CPU limits), `deploy/docker/.env.example`, `deploy/config/aivision.vars.example.yaml`, `deploy/kubernetes/base/` (including an opt-in `langfuse-importer` Deployment defaulting to `replicas: 0` and `config.yaml`), and `deploy/all-in-one/main.go`. Update `deploy/all-in-one/main.go` so an earlier `AIVISION_NATIVE_TRACE_HISTORY_START` can move the persisted origin earlier safely. Operators set the history origin before an import and add allowlist entries for private Langfuse hosts. Native packaging starts the ephemeral worker on demand through the existing supervisor when `embedded`. |
| `aivision-cli` | No change in this proposal. |
| Documentation | Short page in `ai-vision-docs` linking to the import page. Update the migration sentence in `README.md`, `README.zh-CN.md` and `README.ja.md`. |

**Compatibility.** Existing APIs, the read-only Langfuse provider and live SDK ingestion are unchanged. Job rows record `mapping_version` and `id_scheme`, so later versions can read earlier jobs.

**Rollback.** Users can try an import into a dedicated test Agent first. In production, an import is additive. It never modifies or deletes source data or existing native traces. Disabling the feature setting stops the worker and rejects new write/execution requests while keeping historical reports and ID exports readable to Space Admins. Imported traces can be removed through the trace deletion API ([RFC 0004](0004-trace-deletion.md)) by streaming `mapped_trace_id` values from `GET …/langfuse-imports/<job_uuid>/imported-trace-ids` (available until `LangfuseImportTrace` rows are pruned 30 days after close) and submitting batches of up to 1,000 IDs, subject to that RFC's rules. `aivision.ingest.key_id=langfuse-import:<job-uuid>` also remains on imported spans as ingest provenance.

## Validation and implementation scope

### Delivery

| Phase | Pull request | Repository / scope | Content | Can be verified by |
|---|---|---|---|---|
| 0 | RFC | `ai-vision` (`docs/rfcs/`) | This document | Review |
| 1 | Conversion and extraction | `ai-vision` (`aivision-py-be/`, pure modules) | Pure Python modules for mapping v1, ID mapping, v2 and legacy extractors, Scores v3/v2/v1 counter, `sdk_metadata.py` scope registration, the rate limiter and backoff, and the outbound guard. No models, migrations or UI. | Unit and contract tests with recorded Langfuse v3/v4 responses |
| 2A | Import job backend | `ai-vision` (`aivision-py-be/`) | `aivision_langfuse_import_*` models and OceanBase migration, Space-scoped v1 API + state machine (including `ENABLED=false` readiness/503 contract and streaming `imported-trace-ids` export), `run_langfuse_imports` worker (single-replica `embedded` wake-file/`--idle-exit` + `external` heartbeat), batched DB `scores_left_behind` counting, low-concurrency pacing and 429/503/3037 backoff, `serve_with_projector` `os.stat()` wake polling, write path, verification, operation log | Backend tests, plus a run against a local Langfuse and AI Vision stack using the API |
| 2B | Deployment wiring and isolation | `ai-vision` (`deploy/`) | Wire `AIVISION_LANGFUSE_IMPORT_*` across `deploy/blueprints/aivision*.yaml`, rendered `deploy/docker/compose*.yaml` (including opt-in `profiles: ["langfuse-import"]`), `deploy/kubernetes/base/` (opt-in `langfuse-importer` Deployment defaulting to `replicas: 0`), `.env.example` / `vars.example.yaml`, and `deploy/all-in-one/main.go` (env passthrough + safe earlier `TraceHistoryStart` rollback) | Blueprint `renderproduct` check, deployment/packaging tests, and Compose `embedded`/`external` smoke runs |
| 3 | Import page and README links | `ai-vision` (`vfe/`, `README*.md`) + companion PR in `ai-vision-docs` | Admin-gated Space settings entry and `/settings/langfuse-import` wizard (Step 1 default-off on-demand switch, readiness card, Space `DataSource` reuse, volume/1-day-pilot/batch-split warnings), progress, compact report and streaming ID export views, Admin-only shortcut links from `/access/langfuse-onboarding` and external-source notices, `en-US` / `zh-CN` / `ja-JP` strings, and README links (`en` / `zh-CN` / `ja`); companion short guide page in the separate `ai-vision-docs` repository | Frontend tests, real browser screenshots, and docs preview |
| 4 | Media import | `ai-vision` (`aivision-py-be/`, `vfe/`) | The *Import media* option and budget, after the retention and extractor-format questions are answered | Media tests and viewer screenshots |

Each pull request is focused on one ownership boundary and is testable on its own. Phase 2A can be exercised through the API before Phase 2B wires multi-topology deployment templates and before Phase 3 adds the page.

### Planned verification

| Area | Check |
|---|---|
| Conversion | `normalize_langfuse_otlp_payload()` produces the same derived `gen_ai.*` attributes for converted records as for an equivalent real Langfuse SDK export. The same input produces the same bytes. |
| ID mapping | Covers OTel hex, zero, UUID, arbitrary and uppercase IDs and collisions. Results match the cookbook's rule on shared fixtures. Parent links survive children-first order. |
| Fidelity | Missing `usageDetails` stays absent. Exclusive buckets and reported cost are preserved. A missing `endTime` produces `end = start` with the marker. `endTime < startTime` matches verified SigNoz/OceanBase behavior (preserved or clamped with `end_time_clamped`). `level=ERROR` sets status without `error.type`. Metadata types survive both write-side `_normalize_billing_metadata()` (e.g. `aivisionBillingMode` / `aivisionBillingProvider`) and read-side decoding, and values over 200 characters survive through `expandMetadata`. |
| Extraction | The v2 cursor loop handles empty pages that still have a cursor. The legacy page loop works. A trace straddling a stage edge is imported once and completely, and an observation at the `±24h` edge triggers one automatic window widening before flagging `possibly_truncated`. Per-job bounded `expandMetadata` key caching avoids repeated 2x re-fetches on recurring long metadata keys without exceeding URL limits. Traces without a root are found. Scores v3 (and legacy v2/v1) window scanning counts scores via per-page batched DB lookups against `LangfuseImportTrace` (never loading all imported trace IDs into memory) and reports `null` when unavailable. Stage splitting, 429 with `Retry-After`, 503 with and without `Retry-After`, 5xx backoff and `limit` halving are covered with an HTTP fixture server. |
| Outbound guard and RBAC | Loopback, private, link-local and IPv6 forms, numeric IPv4 variants, DNS rebinding between check and connect, redirects to blocked addresses, and the allowlist. Space Admin-only RBAC enforcement (Developers and Viewers receive HTTP 403 on every endpoint even when `AIVISION_LANGFUSE_IMPORT_ENABLED=false`; Team Space Admins and Personal Space owners succeed), `ENABLED=false` contract (`readiness` and read-only audit/export endpoints return HTTP 200 or 410 if pruned; write/execution/outbound endpoints return HTTP 503 `langfuse_import_disabled`), Personal Space Agent ownership enforcement, and Space `DataSource` credential reuse without leaking secrets. |
| Worker and pacing | Kill the worker at every step (mid-discovery, mid-batch, after acceptance before the batch journal commit). It resumes with no duplicate spans in native reads and the same totals. Lease takeover across two workers works. Both `embedded` (single-replica `os.stat()` wake-file polling, unwritable wake-path explicit error, and `--idle-exit` clean exit without restarting `gunicorn`) and `external` (heartbeat liveness + `IMPORT_WORKER_OFFLINE` blocking when stopped) modes work cleanly. A failing job does not exit the worker, and an unexpected importer crash in `embedded` mode does not tear down `gunicorn`. Pause and cancel take effect at batch boundaries. Fixed 1 in-flight pacing, configurable rate limits, hard 4 MiB / 500-span batch caps, and exponential backoff on 429/503 (with and without `Retry-After`) and `3037` are verified. Compact report JSON omits succeeded trace IDs while `GET …/imported-trace-ids` streams `mapped_trace_id` values in constant memory and returns HTTP 410 after 30-day pruning. Pending Agent (`status=2`) is promoted to `status=1` after first verified batch. `absent_after_write` does not trip the 5-mismatch circuit breaker. 7-day auto-close erases keys. |
| End to end | Seed self-hosted Langfuse v3 (including separate trace-level IO/metadata and zero-observation traces) and v4 instances with multi-root traces, sessions spanning stages, missing usage, cache and reasoning buckets, errors, prompts, long metadata, media tokens and scores. Set the history origin (and verify `MAX_WINDOWS` check), import through the page into a local AI Vision stack, and compare traces and sessions in the UI and the native v1 API with the source. Retry failed traces, delete one imported trace and confirm that a retry does not restore it (nor pause the job), then run an AgentLens diagnosis job over the imported range. |
| Live traffic impact | Measure live ingest latency while an import runs at the default rate. |
| Cloud smoke | Against a Langfuse Cloud Hobby project, the default rate completes without repeated 429 responses, and the estimate is within a factor of two of the actual duration. |
| Media (Phase 4) | Media under and over 16 MiB, expired presigned URLs, budget exhaustion, quota rejection by storage, and viewer rendering. |

CI results, manual runs and fixture-based checks will be reported separately in each implementation pull request.

## Open questions and related records

### Decisions recorded in this draft

The following points were open in #265 and are settled by the author in this draft, subject to review:

- **Priority.** Phases are delivered in order. No deployment is waiting on an earlier date.
- **Checking the target.** A connection test and an automatic pre-flight on the page, run by the server, replace manual confirmation flags.
- **Encoding.** The backend's existing `opentelemetry-proto` classes are used. No hand-written encoder or new dependency is needed.
- **Media.** Keep references by default, with opt-in data URI restoration under a budget. See [Media](#media).
- **Scores.** Not imported. They are counted in the report and left to a separate RFC.
- **Zero-observation traces.** Listed in the report only on legacy v3 sources (`not_applicable` on v2 / v4+ observations-first sources).
- **Permissions and placement.** Restricted to Space **Admin** (`role=1`, via `TELEMETRY_HISTORY_IMPORT_MANAGE` in `ADMIN_PERMISSIONS`), matching the existing Admin-only boundary for `SPACE_KEY_MANAGE` and `LEGACY_LANGFUSE_KEY_MANAGE`. Personal Space owners (`role=1`) remain eligible; Team Space Developers and Viewers receive HTTP 403. Hosted under **Space settings** (`/settings/langfuse-import`) because the feature is strictly Space Admin-only, reuses Space-level `DataSource` credentials, and shares the Space-level 100 MiB attachment quota, with Admin-only shortcut links from `/access/langfuse-onboarding` and external Langfuse notices.
- **Ingress and resource protection.** Follow the current architecture while addressing Django container resource pressure (#243 / #244): default `AIVISION_LANGFUSE_IMPORT_ENABLED=false` with a default-off Step 1 page switch, opt-in on-demand `external` worker containers (same backend image, zero extra image layers, Compose profile / K8s `replicas: 0→1→0`, DB heartbeat liveness) for production and multi-replica deployments, idle-exiting ephemeral `embedded` workers (`--idle-exit 300`, single-replica only, `os.stat()` wake-file polling in `AIVISION_LOG_DIR`, zero idle RAM) for All-in-One / dev, lean Phase 2A live-safety controls (1 in-flight write, configurable ≤2 req/s default rate, 4 MiB / 500-span batch cap, 429/503/3037 backoff, manual Pause/Resume) with adaptive AIMD / cgroup auto-pause deferred unless Phase 2A/2B All-in-One measurements show live-traffic degradation, and Step 1 readiness + Step 3 volume/load/1-day-pilot warnings. Moving Langfuse OTLP normalization into an `antcollector` Go processor remains a separate architectural RFC.

### Remaining questions for maintainers

Reviewers needed across affected areas: `aivision-py-be`, `vfe`, `SigNoz`, and `deploy`.

1. **Media retention and extractor formats (blocks Phase 4 only).** Does SigNoz's 30-day attachment retention count from ingestion or from the trace timestamp, and which raw-base64 vs data-URI block shapes does SigNoz's server-side media extractor handle?
2. **Default write rate and conditional backpressure targets on All-in-One.** Is one request in flight at a configurable default of up to two per second sufficient for live safety on the smallest supported deployment (All-in-One with embedded seekdb)? Phase 2A/2B measures live ingest latency and RSS; if adaptive AIMD or cgroup memory guards prove necessary, thresholds (such as initial configurable targets of 75%/85% in `embedded` and 80%/90% in `external`) will be tuned from those measurements rather than fixed upfront.

### Related records

- Proposal issue: [#265](https://github.com/antgroup/ai-vision/issues/265)
- [RFC 0004: Delete native traces through the public API](0004-trace-deletion.md): replay markers and ownership rules that imports interact with
- [Native tracing contract (`NATIVE_V1.md`)](../../ai-vision/aivision-py-be/apps/core/trace_query/langfuse/NATIVE_V1.md)
- [Langfuse OTLP ingress](../../ai-vision/aivision-py-be/apps/core/views/langfuse_ingest.py) · [Onboarding demo import](../../ai-vision/aivision-py-be/apps/core/views/onboarding_demo.py) · [Backend supervisor](../../ai-vision/aivision-py-be/apps/core/management/commands/serve_with_projector.py)
- [Langfuse plugin media notes](../../ai-vision/agent-plugins/langfuse/README.md) · [Trace attachments](../../ai-vision/aivision-py-be/apps/core/views/trace_attachment.py)
- [Agent plugin CONSTITUTION](../../ai-vision/agent-plugins/CONSTITUTION.md) §1.5, §1.8
- Langfuse: [Observations API](https://langfuse.com/docs/api-and-data-platform/features/observations-api) · [API limits](https://langfuse.com/faq/all/api-limits) · [Multi-modality](https://langfuse.com/docs/observability/features/multi-modality) · [Data migration cookbook](https://langfuse.com/guides/cookbook/example_data_migration)
