---
rfc: "0005"
title: "Import historical traces from external Langfuse deployments"
kind: feature
status: draft
implementation_status: not_started
created: "2026-12-09"
decision_record: null
---

# Import historical traces from external Langfuse deployments

This draft follows [#265](https://github.com/antgroup/ai-vision/issues/265) and the [0.8 review](https://github.com/antgroup/ai-vision/pull/277#pullrequestreview-6311799924). The [MVP](#08-mvp) defines the first release scope. Maintainers assign the RFC number and record any acceptance decision separately. This PR changes documentation only. [Validation](#validation-and-implementation-scope) describes planned checks.

## Problem and goals

### Current state

A Space can attach an existing Langfuse deployment as a read-only `DataSource` with `source_system="langfuse"`. Trace lists, sessions, sharing and dashboards work against it. AgentLens diagnosis reads only `type="signoz"` datasets from AI Vision's own OceanBase / seekdb store. Traces left in external Langfuse therefore cannot be diagnosed, used in regression jobs, or compared in native Trace Compare against new traces. [Architecture overview](../../ai-vision/docs/architecture-overview.md) · [README](../../README.md#langfuse-integration)

New traffic can already move to AI Vision without code changes. The Langfuse SDK sends OTLP to `POST /api/public/otel/v1/traces` using `public_key=AgentUUID` and `secret_key=SpaceKey`. For older data the README only says "Plan any historical data migration separately". The platform has no guidance or tool for that.

### Who is affected

- **Regression and baselines.** A team that has moved production traffic wants AgentLens to diagnose the previous 30–90 days, or to compare a new Agent version with historical traces.
- **Retiring Langfuse.** A self-hosted Langfuse v3 cluster runs ClickHouse, PostgreSQL, Redis, object storage, and web and worker containers. The team cannot shut it down while it still holds the only copy of its history.
- **Split Spaces.** An early Space that wrote to external Langfuse and later switched to native storage has its history split across two sources.

### Goals

1. **One place in the product.** An *Import historical traces* page under **Space settings** (`/settings/telemetry-import`, with shortcut links from Langfuse onboarding and external Langfuse views to `/settings/telemetry-import?source=langfuse`) covers the whole task: cutover guidance, connection test, target checks, the import itself, progress and the report. Users do not need to find a separate runbook or install a separate tool.
2. Keep the `telemetry-import` names for shared tables, routes, settings, worker and UI. Start with one Langfuse adapter and reuse the existing OTLP normalizer.
3. Import a closed historical window from one self-hosted Langfuse v3 project into one Agent through public APIs. Survive restarts and reconcile repeated imports. Extend extraction to Cloud and v4+ in follow-up work.
4. Make verified history usable during live ingestion. Keep SDK usage, cost and diagnosis semantics while isolating imported identifiers and retaining the original IDs for lookup.
5. Follow [CONSTITUTION §1.5](../../ai-vision/agent-plugins/CONSTITUTION.md) (missing is acceptable, fabrication is not) and §1.8 (prefer source timestamps and label degraded ones). Every import ends with a report that a user can audit.

### Non-goals

- Live or incremental synchronization, sync-on-read, or dual writes.
- Long-running work inside web request threads.
- Reading Langfuse ClickHouse or PostgreSQL tables directly.
- **Additional source adapters beyond Langfuse v1** (such as LangSmith, Phoenix, or raw OTLP file import). AI Vision does not yet implement LangSmith live SDK ingestion, so defining LangSmith's extraction, semantic mapping, feedback counting, or attachment rules belongs in a separate follow-up RFC once its live semantic contract is settled.
- **Dynamic third-party plugin loading, a unified intermediate Trace IR, or a schema-driven UI form builder.** Extensibility uses a static in-repo adapter `Protocol` + registry with OTLP as the canonical output boundary; see [Core engine and source adapter contract](#core-engine-and-source-adapter-contract).
- **Langfuse scores** (user feedback, evaluator results). AI Vision has no storage or semantic contract for them, and defining one is a separate RFC. Importing scores is outside this proposal. The report counts the scores attached to imported traces, so users can see what was left behind.
- Prompts, datasets, experiments, evaluators, score configs, custom model definitions, users, organizations and projects.
- Filtering by environment, trace name or tag. V1 imports every trace in the window.
- Any change to the read-only `source_system="langfuse"` provider.
- A standalone command-line migrator. See [Command line](#command-line).

## Facts the design depends on

The design relies on the behavior below. Each item was checked against `develop` (`4834afff`) and `main` (`cfc67ed6`, v0.7.0) and against Langfuse's published documentation on 2026-12-09.

| Area | Fact | Consequence for the design |
|---|---|---|
| Backend processes | Production runs `serve_with_projector`. It supervises gunicorn (one worker, four threads, 240 s timeout) together with long-running management commands such as `maintain_trace_read_model` and `recover_native_trace_deletions`, as well as ephemeral one-shot children such as `sync_model_pricing`. If a core child exits, the supervisor stops all of them for a supervised restart. [serve_with_projector.py](../../ai-vision/aivision-py-be/apps/core/management/commands/serve_with_projector.py) · [recover_native_trace_deletions.py](../../ai-vision/aivision-py-be/apps/core/management/commands/recover_native_trace_deletions.py) | The import runs in a shared management command (`run_telemetry_imports`), as an idle-exiting child outside gunicorn threads. One bad import or clean idle exit must never restart `gunicorn`. |
| Backend resource envelope | The default `backend` container has `mem_limit: 2G` shared across `gunicorn`, `maintain_trace_read_model`, and `recover_native_trace_deletions`. `signoz` also defaults to `mem_limit: 2G`, and `antcollector` runs a 512 MiB `memory_limiter`. Native queries enforce per-process admission (`AIVISION_TRACE_QUERY_CONCURRENCY=2`) and a 64 MiB per-request byte budget. [compose.yaml](../../deploy/docker/compose.yaml) · [gateway.yaml](../../antcollector/conf/antcollectorsignoz/gateway.yaml) · [memory_budget.py](../../ai-vision/aivision-py-be/apps/core/trace_query/memory_budget.py) | Running imports inside the same 2 GiB `backend` cgroup risks OOM or CPU contention with live traffic, and even an isolated import container shares `antcollector`, `signoz`, OceanBase/seekdb and projection maintenance. Bound worker and query load, check headroom before starting, and measure contention on both stores. A separate worker container can isolate process memory later. |
| Server-side ingest precedent | The onboarding demo already writes Langfuse-shaped OTLP from the server. It calls `normalize_langfuse_otlp_payload(..., agent=agent)`, mints an ingest token with `key_id="onboarding-demo"`, calls `forward_otlp_traces` to the collector, checks `partial_success.rejected_spans`, and allows time for storage to settle. [onboarding_demo.py](../../ai-vision/aivision-py-be/apps/core/views/onboarding_demo.py) | The import worker reuses these functions via the adapter's batch-normalization hook. Imported spans pass the same normalization, collector authentication and `spaceauth` stamping as live SDK traffic, and they do not consume gunicorn threads. |
| Ingest identity | The collector verifies the token's HMAC offline and stamps its claims, including `kid`, as trusted attributes. [ingest_token.py](../../ai-vision/aivision-py-be/apps/core/services/ingest_token.py) · [spaceauth processor](../../antcollector/processor/spaceauthprocessor/processor.go) | A per-job `key_id` (`<source_type>-import:<job-uuid>`, i.e., `langfuse-import:<job-uuid>` for Langfuse v1) records which import wrote each span, without a SpaceKey. |
| Provider registry precedent | Native trace querying already separates shared orchestration from platform-specific providers via a lightweight static in-repo `Protocol` and `TraceProviderRegistry`. [registry.py](../../ai-vision/aivision-py-be/apps/core/trace_query/registry.py) · [README](../../README.md) · [agent-plugins README](../../ai-vision/agent-plugins/README.md) | Follow the same static `Protocol` + registry pattern (`TelemetryImportAdapterRegistry`) for historical imports so future sources (such as planned LangSmith integration) reuse the control plane, worker, deployment wiring and UI shell without dynamic plugin loading. |
| Ingress limits | `LangfuseOtelTraceView` and the collector's HTTP receiver accept up to 64 MiB. The view returns 503 when the Agent's SigNoz DataSource or `agent_product_filter` is missing. [langfuse_ingest.py](../../ai-vision/aivision-py-be/apps/core/views/langfuse_ingest.py) · [gateway.yaml](../../antcollector/conf/antcollectorsignoz/gateway.yaml) | Pre-flight checks the same DataSource condition before the import starts. Batches stay far below the limits. |
| Normalization | Explicit attributes win, and derived ones are recorded in `aivision.normalization.sources`. `session.id` becomes `gen_ai.conversation.id`. `user.id` is kept as `langfuse.user.id` before the collector strips untrusted identity. Usage is derived from `langfuse.observation.usage_details`. Client `aivision.otlp.*` provenance is removed and restamped from the OTLP scope. | The import emits the same raw `langfuse.*` attributes as the SDK and none of the derived `gen_ai.*` fields. |
| Metadata typing | Read-side metadata in `observations.py` is JSON-decoded when `langfuse_metadata_is_json()` is not `False`, whereas write-side `_normalize_billing_metadata()` in `langfuse_ingest.py` decodes only when it returns `True`. Today `langfuse_metadata_is_json()` recognizes only `scope.name == "langfuse-sdk"`. [sdk_metadata.py](../../ai-vision/aivision-py-be/apps/core/trace_query/semantics/sdk_metadata.py) · [observations.py](../../ai-vision/aivision-py-be/apps/core/trace_query/semantics/observations.py) · [langfuse_ingest.py](../../ai-vision/aivision-py-be/apps/core/views/langfuse_ingest.py) | Register `aivision-langfuse-import` in `sdk_metadata.py` to return `True`, and JSON-encode every metadata value on import so both write-side billing metadata promotion and read-side decoding recover exact types. |
| Trace assembly | The native read model accepts several parentless observations, explicit roots (`langfuse.internal.as_root` / `is_app_root`), orphans and cycles. It resolves trace-level fields from `langfuse.trace.*` attributes when present and otherwise falls back to the selected root observation. It rejects a trace with no observations. [observations.py](../../ai-vision/aivision-py-be/apps/core/trace_query/semantics/observations.py) | The import adds no synthetic root span. On legacy v3 sources, zero-observation traces are listed in the report and not written; on v4+/Cloud observations-first sources, they have no observation rows and are not discoverable. |
| Usage and cost | Langfuse flat buckets are exclusive. Missing usage stays null. A reported `langfuse.observation.cost_details` wins over pricing. Otherwise `AIVISION_MODEL_PRICES` applies at the observation's start time. Duplicate span IDs are counted once. [NATIVE_V1.md](../../ai-vision/aivision-py-be/apps/core/trace_query/langfuse/NATIVE_V1.md) | Copy `usageDetails` and `costDetails` verbatim. Never zero-fill them or run a tokenizer. |
| History origin | Native Langfuse public API reads (`NativeLangfuseService`) start at the deployment-wide `AIVISION_NATIVE_TRACE_HISTORY_START` and read forward in 31-day windows up to `AIVISION_NATIVE_TRACE_MAX_WINDOWS` (default 120). Data before the origin is stored but not returned by those reads, and exceeding the window cap fails with code `3038`. The origin must move earlier **before** older data is imported, and must never move later — so moving it back for one Space permanently widens the scan horizon (~12 extra 31-day windows per year) for **all** Spaces on that deployment. In All-in-One, `deploy/all-in-one/main.go` currently persists `TraceHistoryStart` in `/data/settings.json` and overrides the env var. Unbounded v1 reads fail explicitly beyond 10,000 unique traces. [NATIVE_V1.md](../../ai-vision/aivision-py-be/apps/core/trace_query/langfuse/NATIVE_V1.md) · [settings.py](../../ai-vision/aivision-py-be/aivision_backend/settings.py) · [all-in-one main.go](../../deploy/all-in-one/main.go) | Pre-flight checks both `history_start <= From` and `ceil((now + future_skew - history_start) / 31d) <= max_windows`, and explicitly warns operators about the permanent cross-Space scan impact before backdating. All-in-One is updated so an earlier `AIVISION_NATIVE_TRACE_HISTORY_START` env var advances the persisted origin safely (never later). |
| Storage idempotency and deletion | SigNoz keys spans by `(org, Space, trace, span)`, and a repeated write upserts the same row. Trace deletion ([RFC 0004](0004-trace-deletion.md)) leaves replay markers that discard later writes for deleted IDs, and `spaceauth`'s deletion gate returns gRPC `Unavailable` (HTTP 503 without `Retry-After`) while deletion runs. The gateway acknowledges before storage commits. [trace_deletion_gate.go](../../antcollector/processor/spaceauthprocessor/trace_deletion_gate.go) | Re-sending identical spans converges on the same rows. Resume needs no storage-side dedup table. The writer backs off on 503 even when `Retry-After` is absent. A trace deleted in AI Vision stays deleted after a retry and does not trip verification failure circuit breakers. Success is confirmed by reading data back. |
| Media storage | SigNoz extracts explicitly typed inline media in the same transaction that ingests the trace. The trace field keeps only an attachment reference. Limits: 16 MiB per file, a **100 MiB active attachment quota per Space**, and binaries **retained for 30 days**. Over-budget or unparsable media is shown as an error descriptor and the original field is kept. Unextracted inline data URIs in the frontend viewer are capped at 4 MiB. External URLs are not downloaded. The trace viewer shows `@@@langfuseMedia:…@@@` as an unresolved external reference. [Langfuse plugin README](../../ai-vision/agent-plugins/langfuse/README.md) · [traceMediaProjection.ts](../../ai-vision/vfe/src/components/traces/shared/traceMediaProjection.ts) | Media can be imported through ordinary ingest, with no separate upload call. The quota, 30-day retention and 4 MiB inline viewer cap mean media import must be opt-in, budgeted and verified against SigNoz's extractor for each block shape. See [Media](#media). |
| Stored secrets | Upstream credentials are stored as `*_ciphertext` fields encrypted with the existing `credential_service` (Fernet / MultiFernet). Spaces with a read-only external Langfuse `DataSource` already hold its host and read keys server-side. [credential_service.py](../../ai-vision/aivision-py-be/apps/core/services/credential_service.py) · [observation models](../../ai-vision/aivision-py-be/apps/core/models/observation.py) | Import jobs store source credentials as a single Fernet-encrypted JSON blob (`credentials_ciphertext`) via `credential_service` and erase it when the import is closed, accommodating different credential shapes across adapters without schema changes. For Langfuse, the UI can optionally reuse an attached Space external Langfuse `DataSource` without exposing secrets to the browser. |
| Protobuf | The backend already depends on `opentelemetry-exporter-otlp`, which provides `opentelemetry-proto`, and the ingest view parses OTLP with those classes. [pyproject.toml](../../ai-vision/aivision-py-be/pyproject.toml) | No new dependency and no hand-written encoder. |
| Permissions and Agent scope | Space RBAC separates `Admin` (`role=1`), `Developer` (`role=2`), and `Viewer` (`role=3`). High-impact Space-wide capabilities (`SPACE_SETTINGS_MANAGE`, `SPACE_KEY_MANAGE`, `LEGACY_LANGFUSE_KEY_MANAGE`, `MODEL_PRICING_MANAGE`) belong exclusively to `ADMIN_PERMISSIONS`. In Personal Spaces (`space.type == 1`), the owner is already `role=1` (Admin) and retains all non-member-management Admin permissions, while sensitive trace access also requires `agent.observation_subject_binding.user_id == request.user.pk`. `active_ingest_agents` includes `status=1` (active) and `status=2` (pending first trace). [permissions/constants.py](../../ai-vision/aivision-py-be/apps/core/permissions/constants.py) · [permissions/space.py](../../ai-vision/aivision-py-be/apps/core/permissions/space.py) · [trace_attachment.py](../../ai-vision/aivision-py-be/apps/core/views/trace_attachment.py) · [agent_installation.py](../../ai-vision/aivision-py-be/apps/core/services/agent_installation.py) | Because historical import writes large volumes into Space storage, shares Space attachment quota, initiates outbound requests, and can reuse Space external Langfuse `DataSource` credentials, restrict the entire feature to Space **Admins** (`role=1`) via a dedicated Admin-only permission (`TELEMETRY_HISTORY_IMPORT_MANAGE` in `ADMIN_PERMISSIONS`), plus Agent owner matching in Personal Spaces. Personal Space owners remain eligible automatically; Developers and Viewers get HTTP 403. Imports accept `status in (1, 2)` Agents and promote `status=2 -> 1` after the first verified Trace. Worker verification uses internal `(space, agent)` scope (`user=None`) inside `query_memory_scope` so creator role changes do not break running jobs. |
| Outbound address guard | The backend has no shared guard for server-side requests to user-supplied URLs. | The import defines one. See [Security](#security). |
| Langfuse server vs API versions | Langfuse server generations (`v3` vs `v4+` / Cloud) expose different REST API endpoint versions per resource: **Observations** (`GET /api/public/observations` on v3 vs `GET /api/public/v2/observations` on v4+/Cloud), **Traces** (`GET /api/public/traces` on v3; deprecated in v4 observations-first), and **Scores** (`GET /api/public/scores` or `/api/public/v2/scores` on v3 vs `GET /api/public/v3/scores` on v4+/Cloud). | Probe resource endpoints independently during connection test and record the detected observations generation (`v2` / `legacy`) and scores API version (`v3` / `v2` / `v1` / `none`) on the job. |
| Langfuse v2 observations and v4 model | `GET /api/public/v2/observations` (Langfuse v4+ and Cloud) follows an observations-first model: `fromStartTime` / `toStartTime` (`>=` / `<`) and `limit` (default 50, maximum 1000), cursor in `meta.cursor` (pages may be empty while a cursor exists), ordered newest-first. `fields` groups are `core,basic,time,io,metadata,model,usage,prompt,metrics,trace_context`. `trace_context` exposes `tags`, `release` and `traceName`; `basic` exposes `userId`, `sessionId`, `version`, `environment` and `isRootObservation`. Trace-level `input`/`output`/`metadata` live on the root observation rather than a separate trace row, and zero-observation traces have no rows. Metadata values are truncated to 200 characters unless named in `expandMetadata`. [Observations API](https://langfuse.com/docs/api-and-data-platform/features/observations-api) | Paginate until `meta.cursor` is null, proactively cache recurring long metadata keys per job for `expandMetadata` (avoiding 2x re-fetch amplification), discover traces from observations, and rely on root-observation IO/metadata (matching `observations.py`'s root fallback). Mark `trace_without_observations` as not applicable on v2 sources. |
| Langfuse v3 legacy API | Self-hosted v3 has no v2 observations endpoint. Langfuse's migration guide uses `GET /api/public/traces` (page/limit, `fromTimestamp` / `toTimestamp`, returning trace-level IO/metadata) and `GET /api/public/observations` (page/limit, `traceId`). [Data migration cookbook](https://langfuse.com/guides/cookbook/example_data_migration) | A legacy extractor sits behind the same interface, capturing separate trace-level IO/metadata and reporting zero-observation traces. |
| Langfuse Scores API | Langfuse v4+ / Cloud replaces legacy score endpoints with `GET /api/public/v3/scores` (`fromTimestamp` / `toTimestamp`, cursor pagination, `limit <= 100`). Self-hosted v3 serves `GET /api/public/v2/scores` (or `/api/public/scores`). | Count scores left behind via the adapter's post-import audit hook: a bounded time-window scan against Scores v3 (or v2/v1 on legacy) matched per page via batched DB lookups against `TelemetryImportTrace` (never an in-memory set of all imported trace IDs), rather than per-trace queries or `v2/observations`. If unavailable, report `null` instead of fabricating `0`. |
| Langfuse limits | Cloud caps request and response bodies at 5 MB. The General public API allows 30 / 100 / 1,000 requests per minute for Hobby / Core / Pro and Enterprise, shared across the organization. Self-hosted instances have no platform cap. [API limits](https://langfuse.com/faq/all/api-limits) | Use a self-hosted rate in 0.8. Enable tier selection with Cloud support. The worker shrinks page sizes for large I/O. |
| Langfuse media | Token format: `@@@langfuseMedia:type={MIME}\|id={mediaId}\|source={source}@@@`. `GET /api/public/media/{mediaId}` returns `contentType`, `contentLength`, `url` and `urlExpiry`. The SDK replaces a data URI value with the token, and SDK helpers resolve tokens back to data URIs. [Multi-modality](https://langfuse.com/docs/observability/features/multi-modality) · [media API definition](https://github.com/langfuse/langfuse/blob/main/fern/apis/server/definition/media.yml) | Restoring the data URI in place restores the value the SDK originally saw. |
| Langfuse's own migration | Langfuse migrates between projects by re-ingesting over OTLP, the only ingest path that keeps original timestamps. Its single-project cookbook reuses valid non-zero hex IDs and otherwise truncates SHA-256 of the source ID. [Data migration cookbook](https://langfuse.com/guides/cookbook/example_data_migration) | Adopt the OTLP transport, but always derive destination Trace and Span IDs through a stable `(source_type, canonical_source_origin, source_project_id, target_agent_uuid)` namespace hash so multiple source platforms, source projects or target Agents sharing one AI Vision Space cannot overwrite each other or create mixed RFC 0004 ownership. |

## Proposal

### 0.8 MVP

A Space Admin moves new traffic to AI Vision and imports a closed Langfuse window into the same Agent. During the multi-batch import the admin opens a verified historical Trace from progress. After the import, the admin finds a high-token Session with a root error, diagnoses the failing Trace in AgentLens, follows the result to the failing tool Span and compares the Trace with a newer run in Trace Compare. Live writes continue throughout.

- **First implementation PR.** Use a real self-hosted Langfuse v3 project, a reproducible seed with a multi-turn Session, a known tool failure and missing usage, and a test against the existing normalizer. Deliver extraction and deterministic OTLP mapping independently of the job tables or UI.
- **Supported in 0.8.** One project, one Agent and a finite `[from, to)` per job, an on-demand `embedded` worker on a single backend replica, bounded batches, explicit pause/resume/cancel, per-Trace readback, scoped navigation and an audit report. Test this topology separately on OceanBase CE and All-in-One seekdb. Start with a one-day pilot. Publish the tested job limits and reject larger jobs with guidance to split the window. Never silently truncate a job.
- **Later work.** Cloud and v4+ extraction, additional sources, the `external` worker and multi-replica support, adaptive pacing, media transfer and per-job rollback are outside 0.8. References to these capabilities below describe extensions only. V1 denotes the import contract version, independent of the Langfuse server and API generations. Keep media references intact. Only offer source and worker capabilities the deployment actually supports.

### Summary

| Capability | Today | Proposed |
|---|---|---|
| External Langfuse `DataSource` | Read-only, not usable by AgentLens | Unchanged, and still used during the cutover window |
| Cutover guidance | One README sentence | Built into the import page. The README and docs site link to the page. |
| Historical import core | None | Space settings wizard, `telemetry-import` job API, single-replica worker, readback and audit |
| Langfuse adapter | None | Self-hosted v3 discovery and extraction, OTLP mapping and a bounded Scores audit |
| Langfuse media | Not transferred | Keep references in 0.8. Budgeted transfer is a follow-up. |
| Scores | Not transferred | Not transferred, counted via bounded Scores API scan in the report, left to a separate RFC |

### User experience

The primary entry lives under **Space settings** (Admin-only, alongside Space-level Observation/Langfuse source details and API keys) and opens `/settings/telemetry-import`. For natural cutover discovery, `/access/langfuse-onboarding` links to `/settings/telemetry-import?source=langfuse` for Space Admins after the first trace is verified, and so does the notice shown for a Space with an external Langfuse source. The page is a five-step wizard whose Step 1/3/4/5 shell is shared across sources while Step 2 renders a typed source-specific connection component (V1 ships only `Langfuse`). The import list on the same page shows earlier and running imports.

**1. Before you start.** Historical migration is infrequent and disabled by default at two layers so idle deployments incur zero extra requests or background resources:

- **Deployment switch (`AIVISION_TELEMETRY_IMPORT_ENABLED`, default `false`).** Operators explicitly opt in before the backend accepts import jobs or runs the worker.
- **Page on-demand switch (default off).** Opening `/settings/telemetry-import` renders only static cutover guidance, the source selector (V1 shows **Langfuse**, laid out cleanly for future adapters), and two choices, issuing **zero** backend readiness or trace probes on mount:
  - *No import needed.* If the old data will expire in the external platform soon, keep the external Langfuse source attached as read-only until it does, then remove it. The page ends here with no backend calls.
  - *Enable migration & check environment.* When the user manually flips the switch on to start a migration, the page calls `GET …/telemetry-imports/readiness` and reveals the **Deployment readiness card** (whether `AIVISION_TELEMETRY_IMPORT_ENABLED` is enabled, `supported_sources`, worker mode and wake-path writability, current container memory headroom, and `AIVISION_NATIVE_TRACE_HISTORY_START`).
    - If `AIVISION_TELEMETRY_IMPORT_ENABLED=false`, the card states clearly that migration is turned off at the deployment level and shows what the operator must enable.
    - In 0.8, readiness blocks unsupported worker modes and multi-replica backends. A future `external` worker will require a recent heartbeat before Start.
    - In `embedded` mode, explain the shared backend resource limits and block Start if the wake-file directory is unwritable.
    - Once ready, guide the admin to send new traffic to AI Vision first. When the Agent is selected in Step 3, suggest the earliest live Trace time as the exclusive end of the historical window and explain the [Session split at cutover](#session-identity).

A separate collapsed/tabbed *View existing & running imports* control on the page lets returning users load `GET …/telemetry-imports` on click to check or resume an in-flight job without triggering new-import readiness probes. Turning the Step 1 switch back off only hides the wizard and stops readiness checks; stopping an active job always uses explicit **Pause** or **Cancel**.

**2. Connect source (self-hosted Langfuse v3).** Step 2 renders the typed connection component for the chosen `source_type` (`LangfuseConnectStep` in V1). For Langfuse, if the Space already has an enabled external `source_system="langfuse"` `DataSource`, the page offers a one-click option to reuse its stored connection server-side (the secret key is never returned to the browser). Otherwise the user enters the Langfuse host, public key and secret key manually. 0.8 supports self-hosted v3 only. Use the self-hosted request rate with an advanced override. **Test connection** checks four things without storing new keys:

- the address passes the [outbound guard](#security);
- the keys work, by calling `GET /api/public/projects` (returning the project list — one project for a Langfuse keypair — and displaying the project name);
- support for v3 Trace and Observation APIs and the available Scores API. Reject unsupported generations explicitly. A permission error or timeout does not identify a legacy source.
- the round-trip time.

Errors are shown separately: unreachable, blocked address, invalid keys, or unsupported version.

**3. Choose what to import.** The user picks the target Agent and the time range. Only `active_ingest_agents` (`status in (1, 2)`) with an enabled SigNoz DataSource are offered (and in Personal Spaces, only Agents owned by the caller). **Check** runs automatically and can be rerun:

| Check | Result |
|---|---|
| Agent is active or pending (`status in (1, 2)`), owned by the caller in Personal Spaces, and has an enabled SigNoz DataSource with `agent_product_filter` | Blocking |
| `AIVISION_NATIVE_TRACE_HISTORY_START` is set, earlier than *Now*, not later than *From*, and `ceil((now + future_skew - history_start) / 31d) <= AIVISION_NATIVE_TRACE_MAX_WINDOWS` | Blocking. The page shows the current values, explains what the deployment operator must adjust (env var + restart on Compose/K8s, or env/state update on All-in-One) before retrying, and explicitly warns that moving `AIVISION_NATIVE_TRACE_HISTORY_START` earlier is **deployment-wide and irreversible**: it permanently adds ~12 extra 31-day scan windows per year for Native Langfuse API reads across **all** Spaces (and consumes `AIVISION_NATIVE_TRACE_MAX_WINDOWS` headroom globally), while time-bounded UI views remain unaffected. Operators are advised to set the origin close to the earliest window actually needed rather than over-backdating. |
| *To* is at least one hour in the past (lets the source platform's asynchronous ingestion settle) | Blocking |
| Another active import (`queued`, `running`, `pausing`, `cancelling`, or `paused`; `draft` jobs do not block) targets the same Space | Blocking |
| Single backend replica, supported worker mode and writable `embedded` wake directory | Blocking. Explain unsupported topology or `WAKE_PATH_UNWRITABLE` and how to configure a writable path. |
| Estimated traces, duration at the chosen rate, and approximate raw data volume, from stratified multi-point sampling (3–5 evenly spaced probe slices across `[from, to)` so skewed windows do not read as empty) | Information (reminds operators to check OceanBase / seekdb free disk space for the estimated volume) |
| Requested window or discovered volume exceeds the published job limits | Block an oversized range at pre-flight. If discovery crosses a hard limit, stop with an explicit incomplete report, preserve committed work and suggest smaller sequential windows. Estimates are advisory. |
| Elevated memory or load pressure | Warn the operator to use a one-day pilot, lower the write rate or choose off-peak hours. |
| Estimated native traces in the Space after import exceed 10,000 | Warning: unbounded list reads will fail, so use time-bounded views |
| Media references found in the sample | Explain that media stays external in 0.8. |
| Overlap with a previous import into the same namespace | Warn that a replay reuses IDs and may update values. Cancelling preserves committed writes. The ID export is for audit only. |

**4. Import.** **Start** queues the job. Show stages, accepted, verified, unchanged and failed counts, source completeness, current rate, backoff and estimated time remaining. **Pause** and **Resume** operate at batch boundaries. **Cancel** stops future work and leaves committed data in place. Leaving the page has no effect. The worker resumes interrupted jobs after restart.

**5. Report.** Show [job-scoped results](#verification-and-report), including both source completeness and delivery status. Offer a compact JSON download and a separate streaming ID export for audit. **Retry failed** reconciles eligible traces. **Close** erases job credentials. Auto-close terminal jobs after seven days and retain the Trace journal for 30 days after close. Link to Space settings so the admin can detach the old read-only source when ready.

**View imported traces** appears on both progress and results. Enable it as soon as the first verified Trace is readable, while later batches are still running. Open a paginated list from this job's journal. Each row opens the native Trace in the job's Space and Agent using the mapped Trace ID and [its actual time bounds](#verification-and-report). Keep incomplete-source warnings visible even for verified writes. From Trace detail the admin can run diagnosis on that Trace and select a newer run for comparison. Distinguish pending verification, an unchanged-only replay, no verified writes and an expired journal. On an unchanged-only replay the audit identifies existing IDs without claiming new writes.

The docs site keeps a short page that explains when to import and links to this page. It does not duplicate the procedure.

### Architecture

```text
Browser ──► Django API (/api/v1/spaces/<space_id>/telemetry-imports/…):
                readiness / test-connection / create / check / start / pause / resume / cancel / retry / close / status / report / verified-traces / imported-trace-ids
                │ writes job rows (source_type + source_config + encrypted credentials JSON)
                ▼
        OceanBase: telemetry import job · stages · trace journal · worker lease
                ▲ lease, heartbeat, checkpoint
                │
  run_telemetry_imports  (on-demand embedded child in 0.8)
     ├─► TelemetryImportAdapterRegistry.get(job.source_type)  (V1: LangfuseImportAdapter)
     │      ├─► Source public API (read-only via outbound guard, rate-limited)
     │      └─► Build OTLP ResourceSpans + VerificationExpectation + adapter.normalize_batch()
     ├─► Shared write path: ingest token → collector    (bounded batch + paced write + 429/503 backoff + delivery reconciliation)
     └─► Shared verifier: SignozTraceProvider           (bounded verification + 5-mismatch circuit breaker)
```

#### Core engine and source adapter contract

A shared `telemetry-import` core coordinates jobs and verification. A static adapter handles each source's public API and OTLP conversion, following the [existing provider registry](../../ai-vision/aivision-py-be/apps/core/trace_query/registry.py).

| Layer | Responsibility |
|---|---|
| **Shared core engine** | Job state and permissions, credential handling, worker leases, outbound guard, discovery checkpoints, namespaced IDs, paced batches, per-Trace verification, audit, retention and the shared UI. |
| **Source adapter** | A `TelemetryImportAdapter` registered in `TelemetryImportAdapterRegistry` declares its source type and read-only methods. The first adapter supports only Langfuse and uses `GET`. |

The `TelemetryImportAdapter` protocol groups its operations by purpose.

1. **`resolve_credentials(space, payload)`** — validates manual source credentials or resolves server-side credentials from an attached Space `DataSource` (when supported by the source) into a plain dict that the core encrypts as `credentials_ciphertext` (and later erases on `close`/`cancel`).
2. **`test_connection(credentials, source_config, http_client)`** — runs a stateless probe through the core SSRF-guarded `http_client`, returning `SourceConnectionInfo` (`canonical_origin`, `projects: list[{id, name}]` — length 1 for single-project keys like Langfuse, and naturally multi-project for workspace-scoped keys in future adapters — detected capabilities/API generations, and `rtt_ms`).
3. **`estimate_window(ctx, from_ts, to_ts)`** — stratified multi-point sampling across `[from_ts, to_ts)` returning estimated trace count, approximate raw volume, and source-specific pre-flight notices (e.g., detected media references).
4. **`discover_stage(ctx, stage_from, stage_to, cursor) -> DiscoveryPage`** — returns one page of `source_trace_ids`, an opaque `next_cursor` (persisted in `TelemetryImportStage.cursor` as string/JSON), and any source-level skipped records. The core engine owns `> 1,000` stage splitting and batched idempotent inserts into `TelemetryImportTrace`.
5. **`fetch_and_build_trace(ctx, source_trace_id, stage_window, id_mapper) -> BuiltTrace`** and **`normalize_batch(raw_otlp_bytes, agent) -> bytes`** — return OTLP `ResourceSpans`, source completeness, anomaly counters and a `VerificationExpectation`. The adapter delegates normalization to `normalize_langfuse_otlp_payload`. The core finalizes [the expected IDs and mapped values](#verification-and-report) from the normalized spans before sending.
6. **`audit_left_behind(ctx, lookup_imported_traces) -> dict`** (optional; default `{}`) — counts non-imported source artifacts (for Langfuse: `scores_left_behind` via Scores API; for future platforms: e.g. feedback) using a core-provided batched lookup callback against `TelemetryImportTrace` so worker memory remains `O(page_size)`.

**Guardrails against over-engineering:**

- **Static in-repo registry only.** No dynamic plugin discovery (`entry_points`) or third-party plugin packaging.
- **OTLP is the canonical boundary.** Adapters emit `opentelemetry.proto` `ResourceSpans` + `VerificationExpectation` directly rather than introducing a synthetic intermediate Trace IR.
- **Typed Step 2 UI components.** Frontend Step 2 switches on `source_type` (`LangfuseConnectStep` in V1) rather than building a generic JSON-Schema form renderer.
- **V1 scope stays strictly Langfuse.** No speculative LangSmith code, endpoints, or semantic guesses are implemented in this RFC.

**Data model** (new tables in `apps.core`, following backend conventions: `aivision_` table prefix, `db_constraint=False` on all ForeignKeys, `gmt_create` / `gmt_modified` / `gmt_deleted` timestamps, and OceanBase `sqlmigrate_oceanbase` compatibility):

- `TelemetryImportJob` (`aivision_telemetry_import_job`): UUID, Space, target Agent, creator, `source_type` (V1 only `"langfuse"`), credential source (`manual` or `space_datasource` reference), `source_host`, `source_project_id` and `source_project_name`, frozen `source_namespace` (`(source_type, canonical_source_origin, source_project_id, target_agent_uuid)`), `source_config` JSONField (non-secret adapter-specific metadata/options — for Langfuse: `api_generation=legacy` and `scores_api_generation` (`v2` / `v1` / `none`) in 0.8), `credentials_ciphertext` (Fernet-encrypted JSON payload via `credential_service`, supporting different credential shapes per adapter without schema changes), `from` / `to`, `rate_limit_rps`, `mapping_version`, `id_scheme`, state, lease owner and expiry, heartbeat, counters, report summary JSON, last error, `finished_at` / `closed_at` timestamps.
- `TelemetryImportStage` (`aivision_telemetry_import_stage`): one row per discovery stage. It stores the range, state, opaque `cursor` (string/JSON covering cursor tokens and page numbers across adapters), and counts.
- `TelemetryImportTrace` (`aivision_telemetry_import_trace`) holds one row per `(job, source_trace_id)`, also unique on `(job, mapped_trace_id)`. Store stage, source observation count, indexed mapped Session ID, expected and observed time bounds, payload digest, expected Span count, source completeness, delivery state, attempts, error category and verification time. Index by job, state and row ID for cursor paging. Discovery inserts each page in bulk. Treat different source IDs mapping to the same key as `id_collision`. Store the bounded [verification expectation](#verification-and-report) with the journal and prune both 30 days after close. Keep only the compact summary on the job.
- **Follow-up for external workers.** `TelemetryImportWorkerHeartbeat` (`aivision_telemetry_import_worker`): worker ID, mode (`embedded` / `external`), host/pod name, last heartbeat timestamp, active job UUID, memory utilization. Refreshed every 15–30 seconds by running workers so readiness and pre-flight checks can confirm `external` worker liveness without container-orchestrator privileges.

**API contract and state machine** under Space-scoped v1 routes (`/api/v1/spaces/<space_id>/telemetry-imports/…`), returning the standard `{code, message, data}` JSON envelope (except `GET …/imported-trace-ids`, which streams `application/x-ndjson` on HTTP 200 and returns the standard JSON envelope on errors):

| Endpoint | Purpose |
|---|---|
| `GET …/telemetry-imports/readiness` | Return `enabled`, `supported_sources`, supported API generation, job limits, worker mode, `wake_path_writable`, memory headroom and history origin status. In 0.8 only self-hosted Langfuse v3 and `embedded` are available. |
| `POST …/telemetry-imports/test-connection` | Stateless connection test for `source_type` (V1 accepts `"langfuse"`, returning HTTP 400 for unsupported source types; supports manual credentials or `use_space_datasource=true` when the adapter allows it); returns `projects`, detected capabilities and RTT; never stores new keys |
| `GET …/telemetry-imports` | List imports in the Space (most recent first, optional `source_type` filter) |
| `POST …/telemetry-imports` | Create a `draft` job for `source_type` (encrypts resolved credentials JSON into `credentials_ciphertext` or copies from the Space's external `DataSource` into the job row, and freezes `source_project_id` — auto-resolved for single-project keys like Langfuse or selected from `test-connection` projects for future multi-project workspace keys; later job `close`/`cancel` erases only the job's copy and never modifies the Space `DataSource`) |
| `GET …/telemetry-imports/<job_uuid>` | Read job detail, frozen namespace, stage progress, counters and separate completeness and delivery breakdowns |
| `POST …/telemetry-imports/<job_uuid>/check` | Run blocking pre-flight checks and stratified sampling estimate (`draft` / `ready`) |
| `POST …/telemetry-imports/<job_uuid>/start` | Transition `ready -> queued` (re-checks blocking preconditions atomically) |
| `POST …/telemetry-imports/<job_uuid>/pause` | Transition `queued -> paused` or `running -> pausing` |
| `POST …/telemetry-imports/<job_uuid>/resume` | Transition `paused -> queued` |
| `POST …/telemetry-imports/<job_uuid>/cancel` | Transition active/paused job -> `cancelling` (or `cancelled` immediately when idle) and erase the job's stored credentials once halted |
| `POST …/telemetry-imports/<job_uuid>/retry-failed` | Transition `completed_with_errors` / `failed -> queued` for retryable failed traces only (`source_failed`, `rejected`, `partially_rejected`, `delivery_uncertain`, `verify_mismatch`; skips non-retryable outcomes such as `id_collision`, `trace_without_observations`, and `absent_after_write`; requires credentials still present) |
| `POST …/telemetry-imports/<job_uuid>/close` | Transition terminal job (`completed`, `completed_with_errors`, `failed`, `cancelled`) -> `closed` and erase the job's stored credentials |
| `GET …/telemetry-imports/<job_uuid>/report` | Download the compact audit report JSON (summary + non-success source IDs only) |
| `GET …/telemetry-imports/<job_uuid>/verified-traces` | Cursor-page this job's verified rows with mapped Trace and Session IDs, actual bounds, source completeness and verification time. Return the target Agent UUID and accept an exact mapped Session ID filter. The UI derives the filter from the original ID and the frozen namespace returned in job detail, keeping the raw value out of URLs. Return HTTP 410 after pruning. |
| `GET …/telemetry-imports/<job_uuid>/imported-trace-ids` | Stream `source_trace_id`, `mapped_trace_id` and outcome for confirmed writes and separately identified unchanged rows in bounded NDJSON pages for audit only. Return HTTP 410 after pruning. |

- Illegal state transitions return HTTP 409. Unsupported `source_type` returns HTTP 400.
- Every endpoint requires Space **Admin** permission (`TELEMETRY_HISTORY_IMPORT_MANAGE` in `ADMIN_PERMISSIONS`, which covers Team Space Admins and every Personal Space owner), plus `agent.observation_subject_binding.user_id == request.user.pk` in Personal Spaces (`space.type != 2`). Developers (`role=2`) and Viewers (`role=3`) receive HTTP 403 and do not see the import entry in the UI. Create, start, cancel and close write to `SpaceOperationLog` under `CATEGORY_AGENT_ACCESS` (matching `onboarding_demo.py`).
- **Behavior when `AIVISION_TELEMETRY_IMPORT_ENABLED=false`** (evaluated *after* Admin RBAC so non-Admins still receive HTTP 403 and cannot probe deployment flags):
  - `GET …/telemetry-imports/readiness` still returns **HTTP 200** with `data.enabled: false` (so Step 1 can render the deployment guidance card).
  - Read-only lists, job details, reports, `verified-traces` and `imported-trace-ids` stay available for audit (HTTP 200, or HTTP 410 for pruned journal data).
  - Local credential-erasure cleanup endpoints (`POST …/close` on terminal jobs, and `POST …/cancel` on idle/paused jobs that require no running worker) remain allowed (**HTTP 200**) so Space Admins can always purge stored credentials even after disabling the feature at the deployment level (when the 7-day auto-close worker sweep is not running).
  - All other write, execution and outbound-probe endpoints (`test-connection`, `POST create`, `check`, `start`, `pause`, `resume`, `cancel` on a running job, `retry-failed`) return **HTTP 503** with an explicit disabled code (`telemetry_import_disabled`, matching `AIVISION_NATIVE_TRACE_DELETE_ENABLED`).
- Credentials are write-only. No response returns them.

**Worker and resource isolation.** `manage.py run_telemetry_imports` follows the `recover_native_trace_deletions` pattern. Database rows and leases are authoritative. The wake file only signals that a check is due. In 0.8 the only supported `AIVISION_TELEMETRY_IMPORT_WORKER_MODE` is `embedded`.

- **`embedded` (single-replica deployments only — default for All-in-One and small/dev deployments).** `embedded` relies on a container-local wake file and therefore supports **single-replica backend deployments only**; keep import disabled on multi-replica deployments until `external` mode ships. When `AIVISION_TELEMETRY_IMPORT_ENABLED=true`, `serve_with_projector` spawns `run_telemetry_imports --idle-exit 300` on demand (once on startup to resume interrupted jobs and run cleanup sweeps, and whenever the API touches the wake file on a newly queued job). The wake file lives by default at `os.path.join(AIVISION_LOG_DIR, ".telemetry-import-wake")` (overridable via `AIVISION_TELEMETRY_IMPORT_WAKE_FILE`, falling back to `tempfile.gettempdir()`); deployments enabling `readOnlyRootFilesystem: true` must mount a writable `emptyDir` at that path. Inside its existing supervisor loop, `serve_with_projector` polls the wake file's `mtime` via lightweight `os.stat()` every 1–2 seconds (requiring zero DB connections and no OS-specific filesystem watch dependencies). If the wake path is not writable, `readiness` reports `wake_path_writable: false` and `start` fails explicitly rather than leaving a job stuck in `queued`. After 5 minutes with no runnable jobs, the worker exits with code `0` to reclaim 100% of its Python RSS; like `sync_model_pricing`, a clean exit `0` is reaped without restarting `gunicorn`.
- **Follow-up for multiple replicas.** An `external` worker would reuse the backend image in a dedicated container with its own memory limit and a database heartbeat. It would share the ingest transaction and storage with live traffic, so it needs the same [concurrent workload](#concurrent-workload) before rollout.

**Worker lifecycle in 0.8**

- Claim a queued job with an expiring lease. Renew and check ownership before dispatching work or updating progress. After a crash, a new lease holder reconciles pending writes before resuming. A stale lease cannot authorize another send or overwrite a newer checkpoint.
- `AIVISION_TELEMETRY_IMPORT_MAX_RUNNING` (default 1) caps concurrent imports per deployment, and `AIVISION_TELEMETRY_IMPORT_ENABLED` (default `false`) turns the worker and all execution/outbound endpoints off by default (returning HTTP 503 while keeping `readiness`, read-only audit/export endpoints, and local key-erasure `close`/`cancel`-when-idle available to Admins) so idle deployments consume zero background resources.
- An exception inside a job marks that job `failed` with a category and continues. Only an unexpected fatal exception outside job handling exits non-zero; in `embedded` mode, `serve_with_projector` logs and cools down rather than tearing down `gunicorn` for an optional importer fault.
- Persist expected IDs, value digests and part membership before dispatch. Commit outcomes per batch. On restart, treat any dispatched part without a durable outcome as uncertain. Check pause and cancellation before the next batch, part or retry.
- Keep one write request in flight, enforce 4 MiB uncompressed and 500 spans per normalized batch, and back off with jitter on collector `429` / `503` or readback `3037`. Begin the pilot at no more than two writes per second. Set the shipping rate from [measurements](#concurrent-workload). Adaptive pacing and automatic memory-pressure pauses are follow-ups.
- When the target Agent starts in `status=2` (pending first trace), the worker promotes it to `status=1` after the first verified Trace (matching `onboarding_demo.py`). If the target Agent is disabled or soft-deleted, or its SigNoz DataSource or `agent_product_filter` is disabled/removed mid-job, the worker stops at the next stage/batch boundary and transitions the job to `failed` with an explicit category (`target_agent_unavailable` / `target_datasource_unavailable`) rather than retrying indefinitely or writing into an inactive target.
- Schedule a cleanup wake for the next retention deadline even when no new import arrives. Sweep overdue jobs on startup. Auto-close terminal jobs after seven days, erase their credentials and prune journal rows 30 days after close. Reject expired journal reads even if physical cleanup is delayed.

### Extraction

The sections below (*Extraction*, *Mapping contract*, *Topology*, *Time*, *Usage, cost and identity*, and *Media*) specify the **Langfuse v1 adapter** (`source_type="langfuse"`) built on top of the shared `telemetry-import` core engine; *ID mapping*, *Write path*, *Replay and cancellation*, *Verification and report*, and *Security* describe shared core contracts unless noted as Langfuse-specific.

A range cut by observation start time can split a trace whose observations straddle the cut. Copying by range alone would import half a trace. The worker therefore uses ranges only to **discover** trace IDs, then fetches each discovered Trace by ID and reports any limits on its completeness.

1. **Stages (core engine).** The import range is divided into discovery stages. The first stage spans one day. As soon as a stage longer than 15 minutes discovers more than 1,000 distinct traces, discovery stops immediately (without scanning the rest of the day) and splits the stage in half, down to a 15-minute minimum, before its traces are fetched. Consecutive empty days are merged. Persist each discovery page in `TelemetryImportTrace` with idempotent inserts and collision checks. Advance the cursor in the same transaction so a crash cannot skip a page.
2. **0.8 extraction (self-hosted Langfuse v3).** Discover via `GET /api/public/traces` with `fromTimestamp` / `toTimestamp` and page/limit. Apply `[from, to)` to Trace timestamps and deduplicate overlapping pages by source Trace ID. Keep independent Trace I/O and metadata. Page `GET /api/public/observations?traceId=…` without clipping to the discovery window. Only after the final page classify zero observations as `trace_without_observations`, a dangling parent as `missing_parent`, and an otherwise complete fetch as `complete`. A failed page or exhausted budget must never turn a partial fetch into a complete Trace. If a retry sees different content, apply the [replay rules](#replay-and-cancellation).
3. **Follow-up discovery (Langfuse v2 for v4+ / Cloud).** Page through `GET /api/public/v2/observations?fields=core&fromStartTime=…&toStartTime=…&limit=1000` until `meta.cursor` is null, including through empty pages. Persist distinct `traceId`s per page. Discovery reads all observations, not only roots, so traces without an ingested root are still found. Langfuse's cookbook skips those traces. Because Langfuse v4+ is observations-first, zero-observation traces have no rows here and are reported as `trace_without_observations: null` (`not_applicable`).
4. **Follow-up fetch (Langfuse v2) and bounded-window completeness.** For each trace not yet fetched in the journal, `LangfuseImportAdapter.fetch_and_build_trace()` pages through `GET /api/public/v2/observations?traceId=…&fields=core,basic,time,io,metadata,model,usage,prompt,trace_context`, bounded by the stage range widened by 24 hours on each side (`fromStartTime` / `toStartTime` provide bounded ClickHouse time-partition pruning on Langfuse v2 while still capturing ordinary stage-straddling traces). To avoid 2x request amplification on rate-limited deployments such as Cloud Hobby, the adapter keeps a bounded per-job cache of recurring long (>200-char) metadata keys (e.g., LRU / top 30 keys within URL query-length limits, preventing high-cardinality random keys from triggering HTTP 414) and proactively includes them in `expandMetadata` on subsequent `traceId` fetches; a page is re-fetched only when a newly seen key appears truncated. Two conditions trigger one automatic window widening (to `±7d`) and re-fetch: (a) any fetched observation sits at the `±24h` boundary, **or** (b) any fetched observation references a `parentObservationId` absent from the fetched set (a dangling parent — even when no row sits at the cutoff). Because a bounded time-window query can never prove that no unrelated observation exists outside the window, v2 traces are **never** marked as proven `complete`:
   - If a dangling `parentObservationId` remains after widening (for example, a v4 logical app root inside the window whose physical parent started earlier outside the window), the trace is recorded as `missing_parent_outside_window` (and its logical root + observation I/O are preserved verbatim without inventing trace-level I/O; see [Topology](#topology)).
   - If an observation still sits at the widened `±7d` boundary, the trace is recorded as `possibly_truncated`.
   - Otherwise, a v2 bounded-window trace is recorded as `bounded_unverified` (distinct from legacy v3's unbounded `traceId` fetch, which is recorded as `complete` when no dangling parent exists).
   In Langfuse v4+, trace `input`, `output` and `metadata` live on the root observation rather than a separate trace row, so no per-trace `/api/public/traces/{id}` call is issued (preserving Cloud rate budgets and avoiding deprecated v4 endpoints).
5. **Scores left-behind count (`audit_left_behind` hook).** After trace discovery/import finishes (using the same rate limiter), `LangfuseImportAdapter.audit_left_behind()` scans scores over the job window via `GET /api/public/v3/scores` (cursor pagination, `fromTimestamp` / `toTimestamp`, `limit=100`) on v4+ / Cloud, or `GET /api/public/v2/scores` (fallback `/api/public/scores`) on v3. To keep worker memory bounded on million-trace jobs, the adapter **never** loads all imported trace IDs into an in-memory Python `set`; instead, for each scores page (at most 100 rows), it deduplicates the page's `traceId` values and calls the core-provided `lookup_imported_traces` callback, which runs a single batched DB lookup against `TelemetryImportTrace` using the `(job, source_trace_id)` unique index (`O(page_size)` memory), incrementing the counter only for this job's matched `verified` or `already_present` traces. This avoids both per-trace score queries and large in-memory sets. Because the scan filters by score `timestamp` inside `[job.from, job.to)`, scores created later outside that window (such as post-hoc human feedback or delayed evaluators) are not included; per CONSTITUTION §1.5, the report labels `scores_left_behind` explicitly as a window-bounded lower bound (`window_bounded: true`). If the Scores endpoint is unavailable or errors out, the report records `scores_left_behind: null` with `scores_count_unavailable` rather than fabricating `0`.

Transport rules for every Langfuse request:

- One token bucket per job enforces the configured rate. Future Cloud defaults are 0.4, 1.3 and 13 requests per second for Cloud Hobby, Core and Pro / Enterprise, which is about 80% of each published limit. The self-hosted default is 5 requests per second.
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
| `metadata` | `langfuse.observation.metadata.<key>` for each top-level key with its value JSON-encoded (nested objects/arrays stay JSON-encoded under the top-level key rather than recursively flattened; empty `{}` / `null` omitted). Non-object metadata goes to `langfuse.observation.metadata`. |
| `model`, `modelParameters` | `langfuse.observation.model.name`, `langfuse.observation.model.parameters` |
| `usageDetails`, `costDetails` | `langfuse.observation.usage_details`, `langfuse.observation.cost_details`, verbatim JSON. Absent stays absent. |
| `completionStartTime` | `langfuse.observation.completion_start_time` |
| `promptName`, `promptVersion` | `langfuse.observation.prompt.name`, `langfuse.observation.prompt.version`. These are references only, because prompts are not imported. |
| Observation `environment`, `version` | `langfuse.environment`, `langfuse.version` copied from each observation's own fields on v2 (matching `project_native_trace`, where children resolve their own environment without trace fallback). On legacy v3, fall back to the trace object's `environment`/`version` only when omitted on the observation. |
| Trace `name`, `tags`, `release` | `langfuse.trace.name`, `langfuse.trace.tags` (OTLP string `array_value`), `langfuse.release` on every span of the trace |
| Trace `userId`, `sessionId` | Copy `userId` to `user.id`. Put the [mapped Session ID](#session-identity) in `session.id` on every Span and preserve the original in `aivision.import.source_session_id`. Leave absent IDs unset. |
| Trace `input`, `output`, `metadata` | On legacy v3 (where the trace object carries independent fields), written as `langfuse.trace.input`, `langfuse.trace.output`, `langfuse.trace.metadata.<key>` on the selected root span. On v2 (v4+ observations-first), **never** fabricate separate `langfuse.trace.input`, `langfuse.trace.output` or `langfuse.trace.metadata.*`: trace IO and metadata live on the root observation itself and are projected automatically by `observations.py`'s root fallback. See [Topology](#topology). |

The adapter leaves `gen_ai.*`, `aivision.normalization.sources`, `aivision.otlp.*` and trusted resource identity to normalization and the collector. Canonical attribute and Span ordering makes conversion reproducible for a fixed input, namespace, mapping version and build. The [verification digest](#verification-and-report) excludes transport metadata.

### ID mapping

Because SigNoz keys spans by `(org, Space, trace, span)` — without a source platform, project, or Agent column in the primary key — passing raw 32-hex source IDs through unchanged would let a second source project (or another platform on the same host) importing identical trace/span IDs overwrite the first project's spans, and would let a pilot import into a test Agent collide with a later production Agent import in the same Space (creating mixed ownership that permanently disqualifies those traces from [RFC 0004](0004-trace-deletion.md) deletion).

To keep retries idempotent while isolating source platforms, source projects and target Agents without requiring pre-write storage lookups or permanent dedup tables, every destination ID is derived deterministically by the shared core ID mapper inside a **stable source namespace** frozen on the job at creation time (`id_scheme=1`):

- **Source namespace.** `source_namespace = (source_type, canonical_source_origin, source_project_id, target_agent_uuid)`:
  - `source_type`: adapter identifier (`"langfuse"` in V1), ensuring imports from different platforms can never collide even when hosted behind the same origin and default project ID.
  - `canonical_source_origin`: normalized `scheme://host[:port]` (lowercased scheme and host, default ports `:80`/`:443` stripped, no path or trailing slash). Including the origin prevents collisions between two self-hosted clusters that share a default/seeded project ID (such as `default`).
  - `source_project_id`: the upstream project identifier returned by `test_connection` (for Langfuse, the project ID from `GET /api/public/projects`).
  - `target_agent_uuid`: the AI Vision target Agent UUID, ensuring that piloting a project into a test Agent and later importing the same project into a production Agent in the same Space produces disjoint keys and preserves single-Agent RFC 0004 ownership.
- **Trace ID.** Encode each UTF-8 field with a four-byte unsigned big-endian byte length prefix. Hash the ordered tuple `("aivision-telemetry-import:v1:trace", source_type, canonical_source_origin, source_project_id, target_agent_uuid, sourceTraceId)` with SHA-256 and take the first 16 bytes (32 lowercase hex digits). If all 16 bytes are zero, deterministically re-hash with a fixed suffix (`:nonzero`) until non-zero.
- **Span ID.** Same construction over `("aivision-telemetry-import:v1:span", source_type, canonical_source_origin, source_project_id, target_agent_uuid, sourceTraceId, observationId)` truncated to the first 8 bytes (16 lowercase hex digits, with the same deterministic non-zero fallback), applied identically to `observation.id` and `parentObservationId` (so unknown/out-of-window parents map cleanly without needing the parent object).
- All span IDs of a trace are computed before any span is emitted, so a parent that arrives after its children keeps its links.
- A hash collision inside one trace is reported as `id_collision`, never resolved silently.

**Tradeoffs and stability guarantees:**

- The same namespace and source IDs reproduce the same Trace, Span and Session keys across jobs. A different source project or target Agent produces different keys. Within a namespace, an upsert can replace older values.
- Because all IDs are namespaced hashes rather than raw 32-hex pass-throughs, native `trace_id` differs from the original source `traceId`. For Langfuse v1, the original source IDs remain preserved in `langfuse.trace.id` / `langfuse.observation.id`, and `GET …/imported-trace-ids` exports both `source_trace_id` and `mapped_trace_id`.
- A job freezes its `source_namespace`, `mapping_version`, and `id_scheme` at creation, so **Retry failed** always uses identical IDs. Note that creating a *new* job against the same self-hosted cluster via a different hostname/origin (for example, switching from an internal IP to a public domain) forms a distinct namespace; operators re-running against the same cluster should reuse the same host URL or Space `DataSource`.

#### Session identity

The [canonical aggregator](../../ai-vision/aivision-py-be/apps/core/trace_query/canonical_sessions.py) groups by Session ID. For each non-empty source `sessionId`, use `imp1-` followed by the lowercase SHA-256 hex digest of the length-prefixed tuple `("aivision-telemetry-import:v1:session", source_type, canonical_source_origin, source_project_id, target_agent_uuid, sessionId)`. Preserve the exact source string, including case and whitespace. Exclude the job, window, Trace ID and stage so two turns imported separately still belong to one conversation. Do not synthesize a Session for a missing or empty ID.

The [normalizer](../../ai-vision/aivision-py-be/apps/core/views/langfuse_ingest.py) derives `gen_ai.conversation.id` from the mapped `session.id`. Never populate a [higher-priority grouping field](../../ai-vision/aivision-py-be/apps/core/trace_query/NATIVE_QUERY.md) with the raw ID. The original is provenance for lookup only. Admins can search the job by that ID without scanning other projects.

**Live cutover.** End historical discovery at the exclusive cutover time. Keep live SDK identifiers unchanged. By default a conversation spanning cutover appears as two Sessions, one imported and one live. Explain the split before Start and show the original ID for correlation. Do not infer continuity from matching names or rewrite live history. A Trace discovered before cutover still fetches its observations by ID.

### Topology

- Parent links are copied as they are (including mapped `parent_span_id` references whose physical parent was outside a bounded fetch window — never cleared or replaced with a synthetic parent). A trace with several parentless observations keeps several roots, which the native read model already displays. No synthetic root is added.
- **Logical app root vs. natural root:** Emit `langfuse.internal.as_root=true` **only** when a v2 source explicitly flags `isRootObservation=true` on that observation. Do **not** stamp `as_root=true` on an ordinary single parentless observation (which `observations.py` already resolves via `rootSelectionReason="root"`). When a v4 logical app root (`isRootObservation=true`) sits inside the fetch window while its physical parent lies outside it, preserve the logical root with `langfuse.internal.as_root=true`, its mapped `parent_span_id`, and its own `langfuse.observation.input`/`output`/`metadata`; do **not** invent separate `langfuse.trace.input`/`output`/`metadata`, and record its completeness as `missing_parent_outside_window` (unverified completeness, never `complete`).
- **Legacy v3 trace-level I/O placement:** On legacy v3 (where the trace object has separate trace-level `input`, `output` and `metadata`), attach `langfuse.trace.*` to the single parentless observation if one exists, otherwise to the earliest parentless observation, or to the earliest observation if every observation has a parent. The report records which placement rule was used.
- On legacy v3 sources, a trace with **no observations** is listed in the report as `trace_without_observations` with its source ID, and is not written. On v2 (v4+ / Cloud) sources, discovery queries observations only, so zero-observation traces are outside discovery and `trace_without_observations` is reported as not applicable.

### Time

- `startTime` and `endTime` are copied at nanosecond precision. The import never uses ingestion time or neighboring spans.
- A missing `endTime` (an in-flight or crashed observation) is a labelled degradation under §1.8. The span gets `end = start` and `aivision.import.end_time_missing=true`. The report counts these spans.
- An end time earlier than its start time is verified against SigNoz / OceanBase storage behavior during implementation. If storage accepts negative durations cleanly without unsigned underflow or dashboard errors, it is kept and counted as `end_time_before_start`; otherwise it is clamped to `end = start` with an explicit provenance marker `aivision.import.end_time_clamped=true` and counted under `end_time_before_start` (per §1.8).

### Usage, cost and identity

- `usageDetails` and `costDetails` are copied verbatim. Missing usage is never zero-filled or estimated.
- A reported cost wins at read time. Without one, read-side pricing applies `AIVISION_MODEL_PRICES` at the observation's start time, or returns a null cost with a reason.
- The provider is inferred during normalization from the model name, as for live traffic.
- The collector stamps the target Space and Agent identity on imported spans. `kid=<source_type>-import:<job-uuid>` (i.e., `langfuse-import:<job-uuid>` for Langfuse v1) records the job that wrote them. Source `userId` stays the application end user, never an AI Vision identity.

### Write path

- Normalize through `adapter.normalize_batch(raw, agent=…)` using `normalize_langfuse_otlp_payload(raw, None, agent=…)`. Pack normalized Spans into `ExportTraceServiceRequest` batches of at most 4 MiB uncompressed and 500 Spans. Keep a Trace together when it fits. Mint a short-lived ingest token with `key_id="<source_type>-import:<job-uuid>"` and call `forward_otlp_traces` as in `onboarding_demo.py`.
- Split a large Trace into bounded parts after normalization and record the exact Span IDs in each part. A single Span over the batch limit is `span_too_large`. In 0.8 skip that Trace before dispatch, flag the omission and never silently truncate I/O or verify a reduced set as the full Trace. A multipart Trace needs evidence for all parts.
- The pilot starts with one in-flight request and a configurable ceiling of two requests per second. `429` and `503` honor `Retry-After` when present, and fall back to exponential backoff with jitter when `Retry-After` is absent (for example, `spaceauth`'s RFC 0004 trace deletion gate returns HTTP 503 without `Retry-After`). Authentication or configuration failures (`401`/`403`/missing route) pause or fail the job with an explanation instead of retrying forever.
- **Explicit delivery states and scoped readback reconciliation.** Because the gateway acknowledges asynchronously and OTLP `ExportTraceServiceResponse.partial_success.rejected_spans` is a **batch-level integer count** (not a list of rejected trace IDs), the worker never conflates gateway acceptance, partial acceptance, or transport timeouts with a verified write:

| Batch outcome | Initial trace state | Reconciliation and retry behavior |
|---|---|---|
| `HTTP 200` with `rejected_spans == 0` | `accepted_unverified` once all parts are accepted | Queue readback for every Trace in the bounded job. Prioritize the first eligible Trace while subsequent batches are in progress. |
| `HTTP 200` with `partial_success.rejected_spans > 0` | `delivery_uncertain` (reason `partial_acceptance`) | Record the count and a sanitized batch error category; **never** assign the batch count to individual traces or blindly retry the entire batch. Run scoped readback reconciliation below. |
| Transport timeout / connection drop / `502` / `504` after send (unknown outcome) | `delivery_uncertain` (reason `write_timeout`) | Record batch-level uncertain-delivery event; **never** treat as accepted or blindly resend the whole batch. Run scoped readback reconciliation below. |

**Reconciliation.** Poll with backoff for up to 90 seconds, respecting query admission limits. Reconcile each affected Trace independently using the [same verification rules](#verification-and-report) for clean acknowledgements, partial acceptance, timeouts and restarts.

1. Promote a proven write to `verified`. Leave an inconclusive read or uncertain timeout unverified. A previous version with matching IDs cannot settle a changed write.
2. After settling, isolate absent, missing or stale data. Retry only the affected Trace, at most twice, sending only parts with missing or stale data after a conclusive read. Recheck the frozen expectation, job lease, active target and cancellation before each send. Do not retry a whole batch, overwrite unexpected Spans or delete anything to make the set match.
3. After each retry, read back again. Record a definitive isolated rejection as `rejected` or `partially_rejected` according to observed data. Use `delivery_uncertain` when the outcome is unknown, `verify_mismatch` for a confirmed discrepancy, and `absent_after_write` for a confirmed accepted write that remains absent after settling and bounded retries. Report all unresolved outcomes as non-successes.

### Replay and cancellation

- **Stable keys, mutable values.** Within a namespace SigNoz upserts by `(org, Space, trace, span)`. Replaying unchanged input preserves Trace count, Span count and known token totals. A later job can update an existing Span. If a complete pre-send read in the target Space and Agent finds exactly the expected IDs and values already present, skip the send and count the Trace once as `already_present`. This is separate from a verified write by this job. Never infer a skipped write retrospectively from a timeout.
- **Resume.** Reuse the frozen namespace, mapping version and ID scheme. Read pending records before any resend. If re-fetching the source no longer reproduces the journaled expectation, stop that Trace with `source_changed` and require a new job for the new version. Reconcile uncertain outcomes before **Retry failed**. Recheck the one-active-job rule on resume and retry.
- **Cancel.** Persist `cancelling`, stop claiming and dispatching work, including retries, and allow an in-flight request to settle. Record any unresolved delivery explicitly. An accepted batch may still become visible after cancellation. A restarted worker finishing cancellation may reconcile but must not send. Once halted, erase the job credentials and mark it `cancelled`. Keep the audit record and all committed writes.
- **Overlapping windows.** If A imports T and B imports T and U, both audit exports may include T. Cancelling B leaves T, any committed U and all subsequent changes intact. An ID list cannot reconstruct a previous version or establish exclusive ownership. 0.8 offers no per-job rollback.
- **Independent deletion.** Respect [RFC 0004](0004-trace-deletion.md) replay markers. Report a confirmed suppressed write as `absent_after_write` and never bypass the marker. Cancellation, job close and journal pruning never invoke Trace deletion.

### Verification and report

**Freeze the expectation before sending.** For each Trace persist the exact sorted set of expected Span IDs and a SHA-256 digest per ID of its normalized mapped values. Canonicalize the same fields on readback, including parent and root selection, timestamps at storage precision, mapped Session ID, status, model, Trace and observation I/O, metadata, usage buckets and reported cost. Preserve missing versus zero, sort object keys, preserve array order and exclude ingest timestamps, the collector key and computed prices. Use the same canonical JSON encoding on both sides. Store digests and bounds in the journal without copying prompts or outputs. Enforce a per-Trace verification budget before sending. Report `verification_limit_exceeded` if the complete expectation cannot fit.

**Prove each write.** Use full [native detail](../../ai-vision/aivision-py-be/apps/core/trace_query/signoz/provider.py) inside `query_memory_scope`, scoped to the job's Space, Agent UUID and mapped Trace ID. Read the mapped time extent including known previous bounds on replay. If the extent may have changed, require a complete ID inventory for that key before verifying. A matching subset inside the new bounds is insufficient. Split at the 31-day query limit and merge by ID. Require consistent, complete coverage. Keep the Trace unverified for previews, truncated responses, inconsistent slices or missing evidence.

- Require exact set equality. Reject missing, unexpected or duplicate IDs even when counts match. Compare every digest with its expectation and check the resolved root and known usage totals.
- For **every** expected Span, require the authenticated resource's Space, Agent and [collector-stamped](../../antcollector/processor/spaceauthprocessor/processor.go) `aivision.ingest.key_id=<source_type>-import:<job-uuid>`. Read the actual stored values, never a client-supplied success flag or digest. If the selected storage/provider combination cannot return these fields, report the gap and block verification until the implementation supplies a reliable read path.
- If A wrote output X and B times out writing Y to identical IDs, B stays unverified while any Span still has A's key or the old output X. B can pass only once all expected Spans carry B's key and the values for Y. A matching key alone cannot prove the version either.
- Verify throughout the job with bounded concurrency. Pause after five consecutive `verify_mismatch` results. A confirmed `absent_after_write` does not increment this counter.

**Navigation and reporting.** Save each verified Trace's observed earliest start and latest end (covering all Span starts, including zero-duration Spans). Round outward to the UI's precision and advance the exclusive upper bound by one tick when needed. Use these `[from, to)` bounds, the mapped ID and the authorized Space and Agent for detail, even when a Trace crosses a discovery boundary. Recheck access on open. If the Trace was deleted or changed later, show its current availability and the verification time. If a deployment cannot open its full extent, show the limitation explicitly. Never fall back to an unscoped search.

Aggregate only this job's distinct mapped Trace IDs and their expected Span IDs from the journal. Count a Trace once across pages, parts, retries and restarts. Sum known token values with native usage semantics over that exact set, preserving unknown coverage. Keep unchanged, unverified and failed outcomes separate from verified totals. Neither unrelated live traffic in the same Agent nor another job's time-window totals enter the report. Source completeness and write verification are independent. A verified write can still have a missing source parent.

The compact report JSON stored on the job row contains:

- `source_type`, job settings without credentials, start and end times, and the AI Vision version;
- discovered and fetched counts, separate `accepted_unverified`, `verified`, `already_present` and non-success totals, verified Span and known token totals with coverage, and batch-level partial acceptances, rejected counts, timeouts, retries and backoff by stage and job. Request attempts never inflate logical counts.
- source completeness by category, including `complete` and `missing_parent` for v3, and `bounded_unverified`, `missing_parent_outside_window` and `possibly_truncated` for future bounded fetches.
- categorized exceptions, including `source_failed`, `source_changed`, `rejected`, `partially_rejected`, `delivery_uncertain`, `span_too_large`, `verification_limit_exceeded`, `id_collision`, `trace_without_observations`, `absent_after_write`, `verify_mismatch`, degraded timing and unresolved media.
- source-specific left-behind audit results returned by `adapter.audit_left_behind()` (for Langfuse v1: the window-bounded count of scores created inside `[job.from, job.to)` matching imported traces, marked `window_bounded: true`, or `null` with `scores_count_unavailable` if the Scores API could not be queried);
- source IDs for non-success outcomes only (capped per category with a truncation flag if an extreme job fails broadly, so the job row JSON and download payload stay bounded; full succeeded trace IDs are never embedded in the report JSON and are instead streamed via `GET …/imported-trace-ids` during the 30-day `TelemetryImportTrace` retention window).

The report never contains keys or trace content.

### Media

Three options were compared:

| Option | Assessment |
|---|---|
| A. Keep tokens | Always safe, and the viewer already shows them as external references. The media itself is not available in AI Vision. |
| B. Upload with `POST /api/public/trace-attachments` and rewrite the field to an attachment block | Needs a SpaceKey the worker does not have, an attachment block shape for every message format, and ordering between attachment and span commits. |
| **C. Restore the data URI in place and let ingest extract it** | The Langfuse SDK replaced a data URI value with the token, and Langfuse's SDK helpers resolve it back. Putting the data URI back restores the value the SDK originally saw. SigNoz then stores it through the existing in-transaction media extraction, with the same type checks, quota, error descriptors and viewer support as live traffic. |

**0.8 keeps tokens (A).** Option C is a later opt-in proposal subject to storage validation.

The proposed follow-up would work as follows.

1. For each token, the worker inspects the token's `source` field (`base64_data_uri`, `base64`, `bytes`) and calls `GET /api/public/media/{mediaId}`. If `contentLength` is over 16 MiB, it keeps the token as `media_too_large`. Otherwise it downloads from the presigned `url` before `urlExpiry`, streaming with a 16 MiB cap, and checks the declared type and length.
2. It restores the value in the format expected by the enclosing block (`data:{contentType};base64,…` for `source=base64_data_uri`, or raw base64 for `source=base64` blocks such as Anthropic `image.source.data` / OpenAI `input_audio.data`, subject to SigNoz extractor confirmation before media transfer ships so unextracted values over 4 MiB never hit `traceMediaProjection.ts`'s inline viewer cap). Batches that contain media are capped so their base64 size stays under the batch cap.
3. The worker never downloads more than the user-chosen media budget. The default is half of the Space's 100 MiB attachment quota, so live traffic keeps room. After the budget is used, it keeps tokens as `media_budget`. Storage may still reject media for quota reasons. In that case the viewer shows its existing budget error, the original field is kept, and the report counts it.
4. A failed download never fails the trace. The token is kept and the failure is recorded.

The page states the limits before the user turns the option on. Imported binaries follow the 30-day attachment retention. For history older than that, the media may expire soon after the import, so the option is mainly useful for recent windows. The SigNoz maintainers must confirm two details before media transfer ships: (a) whether 30-day retention counts from ingestion or from the trace timestamp, and (b) which raw-base64 vs data-URI block shapes SigNoz's server-side media extractor supports.

### Security

- **Source access is strictly read-only.** Adapters must never mutate upstream source data. Each adapter declares its allowed read-only HTTP methods on the core HTTP client: the Langfuse v1 adapter enforces `GET`-only requests to Langfuse and media URLs (future adapters whose read-only query APIs require `POST` bodies, such as LangSmith's `POST /api/v1/runs/query`, can declare `{"GET", "POST"}` without changing the core).
- **Credentials** are encrypted as JSON in `credentials_ciphertext` with `credential_service`, never returned by the API or written to logs or reports, and erased when the job is closed (manually or seven days after it finishes) or cancelled.
- **Outbound guard.** Both the connection test and the worker enforce the SSRF outbound guard across all outbound HTTP methods, resolving the source host and media URLs and refusing loopback, link-local, private, multicast and unspecified addresses unless the deployment allows them. Every redirect target is checked the same way, and the worker connects to the address it checked. Self-hosted sources inside a private network need an operator allowlist (`AIVISION_TELEMETRY_IMPORT_ALLOWED_HOSTS`, hostnames or CIDRs). HTTPS is required unless the allowlist entry is marked as plain HTTP.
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
| A new import service or queue | Independent scaling | Adds a service and a broker to operate. The existing supervisor can launch the importer on demand. A future external process still shares the storage write path. |
| A separate importer image | Fewer web files | A worker still needs the ORM, drivers, credentials and OTLP code. Reusing the backend image avoids another build and release pipeline. |
| Dynamically spawning an import container from Django when the user clicks Start | Zero manual operator step | Requires mounting `/var/run/docker.sock` or granting K8s Pod-creation RBAC to the web backend, which is a severe security boundary violation and breaks portability across deployment topologies. Static opt-in Compose profiles / K8s Deployments plus Step 1 heartbeat readiness checks keep permissions minimal and make startup instructions explicit. |
| A pure-Go importer inside `antcollector` or `aivision-cli` right now | Lowest memory/CPU footprint, zero Python overhead | Today ~750 lines of Langfuse → `gen_ai.*` normalization live only in Python (`langfuse_ingest.py`). Reimplementing them in Go would create dual-implementation drift (violating CONSTITUTION §1.6), while posting to Django's `/api/public/otel/v1/traces` would push all import traffic through Gunicorn's 4 threads. Moving normalization into an `antcollector` Go processor is a worthy separate RFC that will benefit both live traffic (#243/#244) and future Go-based import workers. |
| Run imports in AgentLens | AgentLens already schedules tasks | Its job model is diagnosis-specific, it does not own ingest credentials, and import is not a diagnosis concern. |
| Direct ClickHouse/PostgreSQL to OceanBase ETL | Highest throughput for very large self-hosted instances | Not available for Langfuse Cloud. Coupled to two private schemas. Bypasses ingest authentication, normalization, replay markers and ownership provenance. |
| Range-only copy without per-trace fetch | Fewer source requests | Splits traces at range edges, and partial traces would be diagnosed as if complete. |
| Synthetic root span for multi-root traces | One root per trace | Fabricates a span the read model does not need. |
| Pass through raw 32-hex IDs without a source namespace (Langfuse's single-project cookbook) | Preserves original 32-hex IDs as native `trace_id` | SigNoz keys spans by `(org, Space, trace, span)`. Without a source+target namespace, two source projects (or a test-Agent pilot followed by a production-Agent import of the same project) with identical trace/span IDs overwrite each other in the same Space and create mixed RFC 0004 ownership. Keeping original IDs in `langfuse.trace.id` / `langfuse.observation.id` and exporting the ID mapping avoids collisions cleanly with zero pre-write storage reads. |
| Langfuse-only monolith (hardcoded `langfuse_import` tables, routes, worker, env vars and containers) | Slightly simpler naming for V1 | AI Vision plans to support additional observability platforms such as LangSmith. Hardcoding Langfuse into DB tables, credential columns, API paths, env vars, Compose profiles and K8s Deployments would force either duplicating worker containers/tables later or performing breaking operational renames. Using a source-agnostic `telemetry-import` shell with a thin static adapter boundary costs almost no extra V1 code while keeping future sources additive. |
| Heavy dynamic plugin framework (external plugin discovery, unified intermediate Trace IR, JSON-Schema UI form builder) | Maximum theoretical decoupling | Premature before a second platform's live semantic contract exists in AI Vision. Langfuse's v2/v3 quirks (`isRootObservation`, legacy trace IO, JSON-encoded metadata, media tokens) map cleanly to OTLP (`ResourceSpans`) directly without an artificial IR, and a static in-repo `Protocol` + registry (matching `TraceProviderRegistry`) with typed per-source Step 2 React components avoids framework bloat. |

## Impact and compatibility

| Component | Impact |
|---|---|
| `aivision-py-be` | Add the job and journal models, OceanBase-compatible migration, Space Admin permission, job API, `run_telemetry_imports` worker, outbound guard, Langfuse v3 adapter and per-Trace verifier. Register `aivision-langfuse-import` in `sdk_metadata.py` and reuse existing OTLP normalization and forwarding. |
| `vfe` | Add the Space settings wizard, shortcuts, progress, **View imported traces**, report and audit download in `en-US`, `zh-CN` and `ja-JP`. Pass the Agent, Trace and observed time bounds through to native detail. |
| `antcollector` | No change. It receives imported batches through the existing pipeline and limits. |
| SigNoz / OceanBase / seekdb | More stored data, sized by the pre-flight estimate. Verify that full detail returns the trusted job key and mapped values on both stores. Moving `AIVISION_NATIVE_TRACE_HISTORY_START` earlier for one Space permanently widens the 31-day window scan horizon (~12 extra windows per year) for Native Langfuse API reads across **all** Spaces in the deployment and consumes global `AIVISION_NATIVE_TRACE_MAX_WINDOWS` capacity (time-bounded UI views are unaffected). |
| AgentLens | No change. Imported traces are ordinary native traces. Diagnosis rules that need fields Langfuse never recorded return their existing undetermined results. |
| Deployment | Keep import disabled by default. Pass `AIVISION_TELEMETRY_IMPORT_*` settings through deployment blueprints, rendered configuration and All-in-One for supported single-replica targets. Let operators move the persisted history origin earlier in `deploy/all-in-one/main.go` before import and retain it across restart. Configure private source allowlists. No new service image. |
| `aivision-cli` | No change in this proposal. |
| Documentation | Short page in `ai-vision-docs` linking to the import page. Update the migration sentence in `README.md`, `README.zh-CN.md` and `README.ja.md`. |

**Compatibility.** Existing APIs, the read-only Langfuse provider and live SDK ingestion are unchanged. Job rows record `source_type`, `mapping_version` and `id_scheme`, so later versions and additional adapters can coexist cleanly and read earlier jobs.

**Cancellation and recovery.** Pilot into a dedicated Agent first. Source access is read-only. Re-importing can replace native values. [Cancel](#replay-and-cancellation) preserves committed data, and disabling the feature preserves audit and local credential cleanup. An ID export is never a deletion plan. Per-job rollback would need version history and protection for later changes, so it is deferred.

## Validation and implementation scope

### Delivery

Keep this proposal in [#277](https://github.com/antgroup/ai-vision/pull/277). Open implementation PRs against `develop`, reference #265 and #277, and link the first one from the RFC discussion. Each PR states what it proves and what remains unverified.

| Work | Deliverable | Dependency and evidence |
|---|---|---|
| 1. Extract and map | Self-hosted v3 seed, public API extraction, source guard, deterministic Trace, Span and Session mapping, OTLP and verification expectations | First PR. Run the sample against a real source and compare normalized output with the expected records. |
| 2. Run bounded jobs | Space Admin API, journal, lease, embedded worker, pacing, cancellation, deployment settings and history origin | Can start with a fixture adapter once the output contract is fixed. Integrate with 1 before real ingestion. Keep execution disabled until verification is available. |
| 3. Verify and reconcile | Scoped readback, replay, retry, audit and verified navigation data | Test the verifier against the expectations from 1 independently. Exercise real writes, restart and cancellation with 2. |
| 4. Browse and diagnose | Wizard, progress, verified links, report, localization, README links and companion user guide | Build against agreed API examples while 2 and 3 proceed. Validate live interactions with both, including AgentLens and Trace Compare. |
| 5. Measure and qualify | Repeatable live workload and fresh-install evidence on both stores | Prepare the input and baseline with 1. Full acceptance requires 1–4 on the same revision. |

Agree on the normalized sample, expected IDs and values, delivery states and one example of a verified link before parallel work starts. The first PR needs no job tables or frontend. The harness can run before the UI is ready, but an API response alone cannot establish time to opening a Trace.

### Planned verification

| Area | Check |
|---|---|
| Adapter boundary | `TelemetryImportAdapterRegistry` resolves `"langfuse"` and rejects unknown `source_type` values with HTTP 400. A minimal mock adapter exercises stage splitting, ID namespacing, batched writing, delivery reconciliation, verification, and `audit_left_behind` without any Langfuse-specific code paths in the core engine. |
| Conversion | Run the same input twice with a frozen build and compare bytes. Compare normalized output with an equivalent live SDK export, accounting for deliberately mapped IDs and provenance. |
| ID mapping | Covers OTel hex, zero, UUID, arbitrary and uppercase IDs, deterministic non-zero fallback, and in-trace collisions. Proves with explicit fixtures that: (a) replaying Project A into Agent 1 produces identical mapped Trace/Span IDs (idempotent); (b) importing Project B (or a different `source_type`) with identical source trace/span IDs into the same Space (same or different Agent) produces distinct mapped IDs and cannot overwrite Project A; (c) importing Project A into a test Agent and then a production Agent in the same Space produces disjoint IDs without overwriting or creating mixed RFC 0004 ownership; and (d) parent links survive children-first order and unknown/out-of-window parents map deterministically. |
| Fidelity | Missing `usageDetails` stays absent. Exclusive buckets and reported cost are preserved. A missing `endTime` produces `end = start` with the marker. `endTime < startTime` matches verified SigNoz/OceanBase behavior (preserved or clamped with `end_time_clamped`). `level=ERROR` sets status without `error.type`. Metadata types survive both write-side `_normalize_billing_metadata()` (e.g. `aivisionBillingMode` / `aivisionBillingProvider`) and read-side decoding, and values over 200 characters survive through `expandMetadata`. |
| Extraction | Exercise v3 pagination, empty traces, stage boundaries and splitting, per-page deduplication, separate Trace I/O, missing parents, rate and size backoff, failed pages and the bounded Scores audit. A changed source during recovery produces `source_changed`. |
| Session isolation | Import A and B into the same Agent with source `session-1`. A has a root error and 4,000 tokens. B succeeds with 7,000. Require two Sessions and zero results for `session_status=error` with `min_total_tokens=10000` on the Python and SQL paths. Verify original-ID lookup. Two windows for the same project and conversation yield one Session. A live turn with the same raw ID stays separate. Missing IDs stay unset. |
| Replay | Test A's stale output after B times out, equal counts with one wrong ID, one stale or missing job key, an extra Span outside the updated bounds, a changed value with a matching key, and a duplicate ID. None proves B. Only the exact IDs, B's keys and expected values pass. Check unchanged pre-existing data separately. |
| Cancellation | With A importing T and B importing T and U, cancel before dispatch, between parts and during an in-flight write. Restart during cancellation. Verify no further sends, no deletion or replay markers, retained committed data, preservation of later changes, and explicit unresolved outcomes. |
| Outbound guard and RBAC | Loopback, private, link-local and IPv6 forms, numeric IPv4 variants, DNS rebinding between check and connect, redirects to blocked addresses, per-adapter allowed HTTP method enforcement (`GET`-only for Langfuse v1; SSRF guard applied to all methods), and the allowlist. Space Admin-only RBAC enforcement (Developers and Viewers receive HTTP 403 on every endpoint even when `AIVISION_TELEMETRY_IMPORT_ENABLED=false`; Team Space Admins and Personal Space owners succeed), `ENABLED=false` contract (`readiness`, read-only audit/export endpoints, and local credential-erasure `close`/`cancel`-when-idle return HTTP 200 or 410 if pruned; execution/outbound endpoints return HTTP 503 `telemetry_import_disabled`), Personal Space Agent ownership enforcement, and Space `DataSource` credential reuse without leaking secrets or mutating the Space `DataSource` on job close. |
| Worker | Exercise wake and idle exit, lease expiry, pause/resume, disabled targets, credential erasure, single-replica enforcement, normalized batch caps and backoff on 429/503/3037. Kill the worker after send but before the outcome commit. Reconcile before retrying. Do not let an importer crash restart the web process. |
| Delivery | Inject partial acceptance and timeouts. Record the batch count once, reconcile each Trace, retry only affected parts and respect the attempt limit. Exercise the five-mismatch pause, independently deleted Traces, pending Agent activation, oversized Spans, missing evidence and multi-window reads. |
| Navigation and audit | Seed unrelated live Traces in the same Agent and time range. Check progress and results links, zero-duration Spans and bounds beyond a stage edge. A verified Trace with an incomplete source retains its warning. Compare job-only counts and known tokens with the sample. Check bounded ID streaming, auto-close and HTTP 410 after journal expiry. |

### Concurrent workload

Run this protocol independently on **OceanBase CE** and **All-in-One seekdb**. Separate worker processes still share the [ingest transaction](https://github.com/ob-labs/signoz/blob/303f2094e1858bc73249cd987c5decc9de2c9855/pkg/ingest/ingest.go#L334) and its [maintenance lock](https://github.com/ob-labs/signoz/blob/303f2094e1858bc73249cd987c5decc9de2c9855/pkg/ingest/projection_maintenance.go#L53). Gateway acknowledgement alone cannot measure visibility.

1. **Prepare.** Start from a fresh installation. Record revisions, image and database versions, CPU/RAM limits, history origin, job limits, batch size and pace. Set the history origin early enough for last week's sample, restart and verify persistence. Freeze the sample timestamps, input seed, expected IDs and known token totals. Include a multi-turn Session above 10,000 known tokens with a root error and a known failing tool Span, a separate missing-usage example and a newer successful run. Repeat the sample with distinct IDs to span multiple batches.
2. **Establish a baseline.** Use a constant-rate live producer with unique IDs and a fixed, already readable Session filter and Trace detail query. Use the same load, query cadence, warm-up and phase definitions on both stores. Record actual import duration independently. Record Trace and Span counts, input rates, polling interval, warm-up, sample counts and actual start/end times for every phase.
3. **Import under load.** Keep live input and probes running before, during and after the import. From **Start**, time the first successful render of a verified historical Trace from progress in seconds. It must open while later batches are pending. Capture the link target and job state at render. Require a successful open from the results page after completion as well.
4. **Restart and replay.** Restore a clean baseline. Interrupt the import mid-batch, restart the worker and let it resume. Repeat the unchanged window as a new job. After settling, reconcile the exact mapped Trace IDs, per-Trace Span ID sets and known token totals against the manifest after each run. Require no duplicates, no invented usage and no growth in those totals on replay. Verify last week's data in native reads, find the high-token error Session, run diagnosis and assert the expected failing Span ID. Compare with the newer run.
5. **Report.** Use the table below for each store. Attach measurements, input manifests and reproducible commands to the implementation PRs. Distinguish fixtures, manual runs and hosted CI. Use the pilots to set a safe default pace and explicit numeric budgets for first open, live visibility and both read latencies before release. Repeat at the selected defaults and require both stores to meet the budgets.

| Measurement | Evidence |
|---|---|
| Live visibility and reads | Before/during/after p95 in milliseconds for live send to first successful query by ID, the fixed Session filter and Trace detail. Use one measurement clock, report deltas from baseline, errors and timeouts separately, and retain missing IDs in the accounting. |
| Drain | Stop the producer after the final window. Record seconds from the final send until all live IDs are queryable, or report the timeout and outstanding IDs. Require zero missing live IDs after drain. |
| Storage | Measure settled byte growth including indexes and derived tables. Run a matched live-only control over the same duration and input from the same starting state. Report both raw deltas and the incremental historical footprint separately. |

### Follow-up validation

Cloud and v4+ work retains the bounded-window, cursor and logical-root checks in [Extraction](#extraction) and [Topology](#topology). Cover empty pages with a continuing cursor, dangling parents without an edge hit, one widening, bounded metadata expansion, rate limits and Scores v3. Validate external worker heartbeats and takeover only when that topology ships. Media transfer needs extractor, quota, retention, expired URL and rendering checks.

## Open questions and related records

### Decisions recorded in this draft

The following points were open in #265 and are settled by the author in this draft, subject to review:

- **Priority.** Begin v3 extraction and mapping in parallel with RFC review. The [delivery plan](#delivery) separates implementation dependencies from release acceptance.
- **Checking the target.** A connection test and an automatic pre-flight on the page, run by the server, replace manual confirmation flags.
- **Encoding.** The backend's existing `opentelemetry-proto` classes are used. No hand-written encoder or new dependency is needed.
- **Media.** Keep external references in 0.8. Defer budgeted restoration until the [storage questions](#remaining-questions-for-maintainers) are resolved.
- **Scores.** Not imported. They are counted in the report and left to a separate RFC.
- **Zero-observation traces.** Listed in the report only on legacy v3 sources (`not_applicable` on v2 / v4+ observations-first sources).
- **Permissions and placement.** Restricted to Space **Admin** (`role=1`, via `TELEMETRY_HISTORY_IMPORT_MANAGE` in `ADMIN_PERMISSIONS`), matching the existing Admin-only boundary for `SPACE_KEY_MANAGE` and `LEGACY_LANGFUSE_KEY_MANAGE`. Personal Space owners (`role=1`) remain eligible; Team Space Developers and Viewers receive HTTP 403. Hosted under **Space settings** (`/settings/telemetry-import`) because the feature is strictly Space Admin-only, reuses Space-level `DataSource` credentials, and shares the Space-level 100 MiB attachment quota, with Admin-only shortcut links from `/access/langfuse-onboarding` and external Langfuse notices (`/settings/telemetry-import?source=langfuse`).
- **Extensibility.** Keep `telemetry-import` names and a small static adapter boundary. Ship Langfuse v3 first. Additional platforms can follow in separate proposals.
- **Resource protection.** Default to disabled. Start with a single-replica embedded worker, explicit job limits, fixed pacing and [measured acceptance](#concurrent-workload). Moving normalization into the collector is separate work.

### Remaining questions for maintainers

Reviewers needed across affected areas: `aivision-py-be`, `vfe`, `SigNoz`, and `deploy`.

1. **Release limits.** Which job sizes, write rates and p95 budgets are supported on each tested deployment? Record the limits from the pilot before enabling the release defaults.
2. **Media follow-up only.** Does the 30-day retention period start at ingestion or at the Trace timestamp, and which raw base64 and data URI block shapes does the SigNoz extractor support?

### Related records

- Proposal issue: [#265](https://github.com/antgroup/ai-vision/issues/265)
- [RFC 0004: Delete native traces through the public API](0004-trace-deletion.md): replay markers and ownership rules that imports interact with
- [Native tracing contract (`NATIVE_V1.md`)](../../ai-vision/aivision-py-be/apps/core/trace_query/langfuse/NATIVE_V1.md) · [Trace provider registry (`registry.py`)](../../ai-vision/aivision-py-be/apps/core/trace_query/registry.py)
- [Langfuse OTLP ingress](../../ai-vision/aivision-py-be/apps/core/views/langfuse_ingest.py) · [Onboarding demo import](../../ai-vision/aivision-py-be/apps/core/views/onboarding_demo.py) · [Backend supervisor](../../ai-vision/aivision-py-be/apps/core/management/commands/serve_with_projector.py)
- [Langfuse plugin media notes](../../ai-vision/agent-plugins/langfuse/README.md) · [Trace attachments](../../ai-vision/aivision-py-be/apps/core/views/trace_attachment.py)
- [Agent plugin CONSTITUTION](../../ai-vision/agent-plugins/CONSTITUTION.md) §1.5, §1.8
- Langfuse: [Observations API](https://langfuse.com/docs/api-and-data-platform/features/observations-api) · [API limits](https://langfuse.com/faq/all/api-limits) · [Multi-modality](https://langfuse.com/docs/observability/features/multi-modality) · [Data migration cookbook](https://langfuse.com/guides/cookbook/example_data_migration)
