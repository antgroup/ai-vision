---
rfc: null
title: "Connect existing AI coding agents to AI Vision with LoongSuite Pilot"
kind: feature
status: draft
implementation_status: in_progress
created: "2026-12-07"
decision_record: null
---

# RFC: Connect existing AI coding agents to AI Vision with LoongSuite Pilot

**Recommend Pilot for new setups only after verifying the app and runtime together.** Existing installations keep working. The #219 prototype includes a guide and ingestion changes. `in_progress` does not mean the RFC is accepted or that an app has passed verification.

| What we're connecting | Tracking issue | RFC |
| --- | --- | --- |
| **Existing AI coding agents.** If you already use Claude Code, Codex, WorkBuddy, or a similar app, use **LoongSuite Pilot** to collect traces on the machine where it runs. No changes to your application code are needed. | [#219](https://github.com/antgroup/ai-vision/issues/219) | **This RFC** |
| **Agents you build yourself.** If you build an agent with LangChain, LangGraph, Eino, or another framework, use **LoongSuite's framework instrumentation** to collect traces from the app. | [#228](https://github.com/antgroup/ai-vision/issues/228) | [Custom agent RFC (PR #244)](https://github.com/antgroup/ai-vision/pull/244) |

## 1. Why this is needed

Today, setting up trace collection in AI Vision usually means installing or configuring something different for each agent app. That also means more collection code for AI Vision to maintain. Pilot already collects traces from apps such as WorkBuddy, so we don't need to build those integrations again.

Pilot runs on the agent's machine and sends traces directly to AI Vision using the OpenTelemetry Protocol (OTLP). The prototype also sends HTTP events to supplement those traces. Neither path requires Agent Loop, Alibaba Cloud CloudMonitor, or Langfuse.

**Non-goals:** replacing native plugins, migrating historical traces, or building a separate ingestion service per app.

## 2. How users connect an app

**Keep one card per app in the Agent Market. Don't add a separate Pilot card.** Users can look for the app they already use without knowing what Pilot is.

For apps covered by Pilot, show only the Pilot guide on the card. For other apps, keep the existing guide. This changes discovery, not installed collectors. `ConfigGuideV2` describes the guide, not an agent. Use `pilot.platforms` to show the available runtimes for the selected client. WSL2 is outside the support and verification scope.

For example, to connect Claude Code:

1. Go to **Agent Access → Agent Market → Agent App Setup → Claude Code** and open the setup guide.
2. Choose where the agent runs: macOS, Linux, or native Windows (a Windows process). A browser hint may preselect a tab, but `detectPlatform()` cannot determine where the agent runs. Let the user confirm the runtime.
3. Choose the AI Vision space and project. The guide provides the endpoint, authentication settings, and setup steps. Install or configure Pilot where Claude Code runs, and enable collection only for the selected app. If Pilot is already installed, first check which apps it collects from and where it sends their traces. If it can't be reused safely, don't overwrite the configuration or rerun the installer.
4. Run a task that calls a model and a tool, then find its trace in the selected AI Vision project. The guide explains what to check if no trace shows up and how to stop collection.

**Showing a guide is not a recommendation.** Pilot remains opt-in. Recommend it only for app versions and runtimes that pass §6. If the selected runtime is unavailable, do not suggest a different runtime or change the existing installation.

## 3. How Pilot sends traces to AI Vision

The #219 prototype generates two outputs for the same AI Vision origin. Start with OTLP alone. Leave supplemental HTTP events off unless a verified feature needs them, and name that feature in the guide.

| Output | Endpoint | Contract |
| --- | --- | --- |
| `otlpTrace` | `/api/public/otel/v1/traces` | OTLP/HTTP binary protobuf, identity or gzip, not OTLP JSON. Preserve session, turn, model and tool relationships. |
| `http` | `/api/public/pilot/v1/events` | Pilot HTTP events grouped by app. Correlate model, tool and turn evidence with traces; never count the same call or tokens twice. |

### Routing and credentials

Both outputs use `X-AIVision-Pilot-<appId>: Basic <base64(AgentUUID:SpaceKey)>` over HTTPS. The SpaceKey authenticates a space, not a project. Check that the key permits ingestion for the active Agent UUID in that space and that the source app matches the catalog's `pilot.agent_id` after explicit alias mapping. This proposal adds no project-level write grant. Derive `ant.agent.product` from the project's SigNoz `agent_product_filter`, never a Codex fallback.

A shared Pilot sends **all configured route headers on each request**. Before rollout, verify case-insensitive redaction of every `X-AIVision-Pilot-*` value at the CDN, WAF, ingress, reverse proxy and Django middleware, including access logs, exception reports and tracing. Masking `Authorization` alone is insufficient. Test both success and error paths with synthetic credentials.

The [#357 prototype](https://github.com/antgroup/ai-vision/pull/357) distinguishes the following cases:

| Request | Result |
| --- | --- |
| Generic OTLP with `Authorization: Basic` only | Keep the existing space and Agent checks. HTTP events require route headers instead. |
| Both credential forms | Reject before forwarding: 400 for OTLP, 401 for events. |
| Routed OTLP with missing or ambiguous source identity, mixed Pilot/non-Pilot resources or multiple normalized apps | Reject the entire batch with 400. Never split `ResourceSpans` between projects. |
| OTLP with no matching route, unregistered app or catalog mismatch | 403. An unrelated or empty header suffix cannot select a fallback project. |
| OTLP with invalid credentials or unavailable target | 401 for invalid credentials; 404 for an absent, inactive or disallowed Agent. |

### Supplemental HTTP events

`POST /api/public/pilot/v1/events` accepts `application/json`, identity encoding and a decimal `Content-Length` up to `AIVISION_OTLP_MEDIA_REQUEST_MAX_BYTES` (default 64 MiB). Missing, invalid or excessive length returns 413; malformed JSON, encoding or envelope returns 400. Send `{"entries":[...]}` with a nonempty array of string-valued objects. Require `event.id` and `event.name` (1–255 characters each) and a positive `time_unix_nano`. A single object with `topic` and no `entries` may infer a missing app only with one route.

Group entries by `gen_ai.agent.type` or `agent.type` and validate each group separately. Missing routes for the whole request or no authenticated group returns 401. Otherwise 200 reports `accepted` and any `rejected` counts by app and reason. Do not retry permanent rejections unchanged. A downstream failure can return 503 with partial counts, `retryable` and `Retry-After: 5`. Use bounded backoff and preserve event IDs; a receipt is not proof of storage commit.

**Acceptance requirement, not a delivery guarantee:** deduplicate by verified space, Agent UUID, normalized app and `event.id`. A repeated ID must not add usage; reject conflicting reuse. Require stable IDs for replayable topic events too. Within that scope, use `trace_id` and the corresponding model span or tool call ID to join evidence. Reject contradictory session, turn or agent-instance identities. Do not infer a match from time alone. Verify both delivery orders and the replay fixture in §6.

Supplemental HTTP topic objects require a top-level `event.id` (nonblank string, at most 255 characters); older senders without this field receive HTTP 400. Ordinary and topic events share one ID namespace. Retry the original object, including its timestamps. JSON object key order does not matter. Confirmed replays count as accepted without forwarding; changed content returns `event_id_conflict` in `rejected`. The backend retains identity and content hashes independently of tool evidence, starting at deployment; it cannot reconstruct receipts for earlier deliveries.

Receipts have no automatic expiry: removing one allows a late replay to count again. Budget one row per distinct attempted event in `aivision_pilot_http_receipt`, not per retry. A first submission rejected locally for size before forwarding releases its ID. If collector delivery is uncertain, the ID stays bound to the original content. Retry the full batch to preserve request/response and turn timing; confirmed entries provide context without being sent again.

When the collector rejects only part of a chunk, OTLP reports a count, not the rejected IDs. The HTTP receipt reports `collector_partial_unknown` under `rejected` for all affected entries, not just the number refused. Replaying any of these IDs returns the same result without forwarding. Reconcile against collector records before recovering missing events. If OTLP explicitly refuses every record, the backend returns HTTP 200 with `collector_rejected_records` and retains the rejection without resending. This does not apply to HTTP 429 rate limiting.

Transport failures, HTTP 5xx, malformed receipts and expired in-flight sends also return `collector_partial_unknown`. For each distinct affected event, `unresolved` lists `app`, `event.id`, `uid` and an `attempt` UUID. Check the matching project's `log.record.uid` in collector storage, allowing for ingestion delay. From `ai-vision/aivision-py-be`, run `uv run python manage.py reconcile_pilot_http UID --attempt UUID --result delivered` for confirmed records, or `uv run python manage.py reconcile_pilot_http UID --attempt UUID --result missing` only for confirmed omissions. Leave uncertain records unresolved. Stale attempts cannot change a newer receipt. Neither command sends data.

During full-batch replay, an exact match for an unresolved entry supplies only request/response and turn timing context. It remains unresolved and is neither forwarded nor used to write tool evidence. Conflicting content never supplies timing context.

**Before rollout**, send a known event through the deployed gateway and verify that SigNoz can find the original `log.record.uid` in the correct project after batching and indexing. Gateway acceptance does not prove storage. Never mark an event `missing` solely because a query returns no results; require independent confirmation of non-delivery.

While any delivery is unresolved or `evidence_pending` is nonzero, initial requests and replays return HTTP 503 with `Retry-After` so Pilot does not advance its checkpoint. For delivered entries the retry only repairs missing local evidence; it does not forward those entries again. For ordinary events only, Pilot may regenerate `observed_time_unix_nano` on restart; this field is excluded from comparison. Source time (`time_unix_nano`), identity and business fields must remain unchanged.

#### Upgrading legacy HTTP receipts

Drain old workers, pause exports and stop legacy cleanup. From `ai-vision/aivision-py-be`, run `uv run python manage.py migrate` **before expiry**. `0060` creates the table and its recorded application time fixes the cutoff. `0061` copies and verifies active hashes and states in a separate transaction. Retry a failed copy with `migrate` without deleting rows, faking migrations or rolling back `0060`. Do not restart old writers. Schema migrations need no export file; Pilot HTTP alone returns retryable 503 while any snapshot row is pending. With no pending rows, skip the import.

For each pending row of `aivision_pilot_upgrade_receipt`, supply one line in a restricted UTF-8 JSONL file using the original export, agent UUID and canonical Pilot app (after alias resolution). Preserve original object key order at every depth. Set `kind` to `topic` for standalone objects or `event` for individual entries from a batch, even if they contain a `topic` field. Ordinary legacy hashes verify only the event ID within the agent, so use trusted original content. The explicit app must agree with the entry, not just its shared route. Example:

```json
{"agent":"<agent UUID>","app":"codex","kind":"topic","entry":{"topic":"usage","event.id":"evt-1","count":1}}
```

For an original without a usable event ID, never invent one. Keep `entry` untouched and add outer `"disposition":"retire-settled"` for settled deliveries. For in-flight records without IDs, check the original project and Collector history first. Use `verified-delivered` or `verified-missing` only with independent confirmation; leave uncertain cases pending. These decisions remain on the snapshot by original hash and do not create HTTP identities or send anything. Recover confirmed omissions separately with a new valid ID.

Run `uv run python manage.py import_pilot_receipts /secure/pilot.jsonl` before resuming exports. It verifies the old hash against the agent, derives the space from the database and imports canonical HTTP receipts without contacting the Collector. Missing, duplicate, mismatched or conflicting inputs roll back the import. Correct the file and retry; expiry does not clear the snapshot. Recover missing originals from backups. Remove the sensitive file after success.

Settled replays now ignore object order but check content. In-flight imports return `collector_partial_unknown` on replay. Verify the **legacy** record in the original project using the export and collector history, not the new UID, then use `reconcile_pilot_http` as above. Expiry alone does not establish non-delivery.

**Colliding legacy identities.** The importer reports the conflicting manifest line numbers. Preserve each original and verify every hash against project and Collector evidence; `settled` alone is not proof of delivery. For identical content with any in-flight row, or for different content sharing a UID, add outer `"disposition":"verified-delivered"` or `"disposition":"verified-missing"` to **every** line in the group. Leave uncertain groups pending. For different content only, also set `"retain":true` on exactly one original to choose the comparison baseline. The snapshot records each outcome and retained/excluded role. Excluded content conflicts on replay; recover confirmed omissions under fresh IDs. Identical all-settled originals need no overrides and share one replay guard.

**Existing 0059 HTTP receipt.** Apply `0062` before importing. If a conflict reports an HTTP digest and state, verify both sides against the project and Collector records. Do not add an extra line for the HTTP receipt. Add a verified `disposition` to every legacy line for that UID and an `existing_http` object to exactly one of them, outside `entry`. Substitute the reported digest after verification:

- If a worker stopped mid-send and replay is paused, the importer reports the UID and attempt after the lease expires. Stop the old worker and verify the exact attempt against Collector records. Run `python manage.py reconcile_pilot_http UID --attempt UUID --result delivered` for confirmed delivery or use `--result missing` for confirmed absence. Expiry alone proves neither. Leave uncertain attempts pending. Retry the import; follow the retryable procedure below for a confirmed absence.
- After `reconcile_pilot_http --result missing` or repeated HTTP 429 responses, an expired lease with no outstanding attempt or unknown outcome can appear as `retryable`. Independently verify the legacy delivery. Use `"existing_http":{"digest":"<digest>","state":"retryable","retain":"legacy"}` and mark the selected legacy line with `"disposition":"verified-delivered","retain":true`. Import records the prior state and clears the expired lease without resending. Do not override a live lease or unresolved attempt.
- If both deliveries are independently confirmed missing, keep the HTTP receipt retryable instead. Mark every legacy original `"disposition":"verified-missing"`, omit top-level `retain`, and use `"existing_http":{"digest":"<digest>","state":"retryable","retain":"http"}` on one line. Import records the dispositions and prior state without marking the receipt delivered. Once writers resume, explicitly replay the unchanged HTTP event to send it once; changed content still conflicts.
- For a rejected replay of a confirmed delivery, use `"existing_http":{"digest":"<digest>","state":"rejected","retain":"legacy"}`. Set `"retain":true` on the selected `"disposition":"verified-delivered"` legacy line.
- If different content was delivered twice under one ID, use `"existing_http":{"digest":"<digest>","state":"delivered","retain":"http"}` with no legacy `retain` flags to keep the HTTP version. To keep the legacy version instead, change the nested `retain` to `"legacy"` and mark one verified delivery as above.

Retry the complete manifest while writers remain stopped. The importer locks the HTTP row and validates its digest and state. Stale or incomplete choices roll back. Reconcile unresolved attempts first. The snapshot stores the old HTTP digest, state, UID, decision and legacy digest in `http_decision` alongside the legacy disposition. A different digest still conflicts on replay.

If the importer reports pending evidence, the Collector accepted the HTTP event but local evidence still needs repair. Keep the HTTP version (`"retain":"http"`), remove the legacy `retain` flag and retry the complete import. Once the snapshot clears, replay the original HTTP event unchanged to repair local evidence without forwarding it again.

The importer never sends. If replay reports an unresolved attempt, verify and reconcile that attempt before resending. If both deliveries were confirmed missing and import retained the retryable HTTP receipt, replay the unchanged HTTP event directly. Evidence for a different digest does not confirm the retained content.

### Deletion and deployment

Under [RFC 0004](0004-trace-deletion.md), `DELETE /api/public/traces` must cover trace-linked Pilot evidence as well as native data. After ownership validation, SigNoz removes linked spans and logs; Django must invalidate and purge the matching `PilotToolEvidence` without affecting another Agent or trace. Require a scoped lookup for hashed evidence keys; expiry alone is insufficient. Block reads, aggregation and replay of deleted evidence while cleanup is pending. Retry cleanup idempotently and do not report completion on partial failure. Preserve RFC 0004's distinction between marked traces and absent IDs. Test deletion, delayed replay and an unaffected sibling trace before enabling supplemental evidence. This coordination is a rollout requirement, not a claim about #357.

Upgrade [signoz-ob #38](https://github.com/ob-labs/signoz/pull/38) first and verify the stored `query_attributes_v1` column after backfill. Apply Django migrations including `0050_pilot_tool_evidence` and the `0053_merge_pilot_and_telemetry_import` merge in #357 before enabling events. On older or partially migrated builds, keep HTTP off, mark dependent dashboards unavailable rather than showing zeros, and retain only verified OTLP or native setup paths. To roll back, disable event export and drain pending writes before reverting readers and writers. Retain additive storage and deletion handling until no deployed version needs them.

### Content and capacity

**Content.** Keep capture unchecked and set `captureMessageContent=false` for both the app and `otlpTrace` before the first run. Passing §6 item 3 on both outputs is required before merging #357 or recommending Pilot by default. Explain that structure, timings, status, usage and metadata such as paths may remain visible, but omitted messages are unavailable for AgentLens diagnosis.

**Capacity.** Django decodes and rewrites traces and can block for up to 30 seconds on a downstream request. Limit initial traffic by rate and request size. Before wider rollout, test both outputs under sustained load, timeouts and downstream 503s while measuring worker saturation and login and trace-query latency. If control-plane targets fail, pause expansion and isolate ingestion or move adaptation and authorization to `antcollector`. Its internal Bearer token is not a client Basic credential.

### Alternatives and tradeoffs

| Proposal | Tradeoff |
| --- | --- |
| **Show the Pilot guide on covered app cards.** | Users start with their app and see one setup path. The guide must distinguish client variants and explain how to stop collection without disrupting existing installations. |
| Keep native plugins only | Retains app-specific features but requires a new integration for each unsupported app. |
| Add a standalone Pilot card | Centralizes instructions but makes users choose a collector before finding their app. |
| Send directly to `antcollector` | Avoids synchronous Django writes but requires a compatible authentication and routing path first. |

## 4. What happens to existing users

- **Check locally.** The browser cannot inspect Pilot's configuration. Run `loongsuite-pilot status` on the agent host and review enabled apps, destinations and content settings in the local configuration before editing it. Never paste credentials into a support ticket.
- **Compare features before switching.** Show verified support for skills, Git context, billing, attachments and privacy controls per method. A past `cdxhooks` turn does not establish that the plugin is still active. Label update notices as plugin-specific and suppress them after a confirmed switch to Pilot. Native Windows plugin support does not establish Pilot support.
- **Existing setups keep working.** Hiding a second installation option does not uninstall plugins or change existing credentials, projects, or traces. The Langfuse SDK and NeMo Relay paths are unchanged.
- **Reuse Pilot only when safe.** If Cursor exports to project A, do not append project B for Claude Code. Treat generic destinations as unisolated until the tested release passes §6. Preserve existing app selections and destinations. If isolation is unverified, stop setup rather than overwriting the configuration or rerunning the installer.
- **Avoid collecting the same run twice.** Use one collection method per app and runtime when sending to the same project. Otherwise, users may see duplicate traces or double-counted tokens. When switching, follow the guide to stop the old collector for that app before enabling Pilot. Don't uninstall it automatically or change settings for other apps on the same machine.
- **Give users a way back.** Users can stop Pilot collection for an app and return to its existing setup, if one is available. If a version or platform has a problem, AI Vision can stop recommending Pilot for that combination without disconnecting existing users or other apps.

## 5. Rollout in three phases

| Order | What to deliver |
| --- | --- |
| **1. On macOS and Linux, start with apps both projects already support.** | Claude Code, Codex, OpenCode, OpenClaw, Pi, Hermes Agent, and DeepSeek Harness. Get the shared guide and trace export working first, then test each app and platform combination. Leave Kimi CLI and MiniMaxCode (preview, `supports_dashboard: false`) on their existing setups. |
| **2. Expand macOS and Linux coverage.** | Select additional clients from upstream documentation and verify each client and OS independently. Reuse the shared guide and endpoints. |
| **3. Ship native Windows support.** | Start with WorkBuddy Desktop on native Windows. Windows doesn't block the first two phases, and initial coverage doesn't have to match macOS and Linux. |

**Shipping Windows last doesn't mean testing it last.** Some Windows users have already reported setup problems. We can test native Windows with the Pilot team while macOS and Linux work moves ahead.

### Agent support matrix

The platform columns reflect [Pilot #806](https://github.com/alibaba/loongsuite-pilot/pull/806) at [398e00e](https://github.com/alibaba/loongsuite-pilot/blob/398e00e98f7df7e658a2217d5255330b2c22d390/docs/agent-platform-support.json), **not AI Vision acceptance results**. Check the release selected in §6. Only **Yes** indicates upstream support. **No** means explicitly unsupported; **Unverified** means support has not been confirmed. A dash means the app uses its existing native guide instead of Pilot.

| Agent / client | macOS | Linux | Native Windows | Setup method |
| --- | --- | --- | --- | --- |
| Antigravity App, Antigravity IDE (new), Antigravity CLI (agy) | Yes | Unverified | Unverified | Pilot |
| Claude Code CLI | Yes | Yes | Yes | Pilot |
| CodeBuddy IDE (CN), CodeBuddy IDE (International) | Yes | No | No | Pilot |
| Codex CLI, Codex IDE extension | Yes | Yes | Yes | Pilot |
| Codex Desktop | Yes | Unverified | Yes | Pilot |
| Cursor IDE | Yes | Yes | Yes | Pilot |
| Cursor CLI | Yes | Yes | Unverified | Pilot |
| DeepSeek Harness | Yes | Yes | Yes | Pilot |
| Doubao App, Doubao Work | Yes | No | Yes | Pilot |
| GitHub Copilot CLI | Yes | Yes | Yes | Pilot |
| Grok Build | Yes | Yes | Yes | Pilot |
| Hermes Agent | Yes | Yes | Yes | Pilot |
| Kimi CLI | — | — | — | Native |
| Kiro CLI | Yes | Yes | Unverified | Pilot |
| MiMo Code | Yes | Yes | Yes | Pilot |
| MiniMaxCode | — | — | — | Native (preview) |
| OpenClaw | Yes | Yes | Yes | Pilot |
| OpenCode | Yes | Yes | Yes | Pilot |
| Pi Coding Agent | Yes | Yes | Yes | Pilot |
| Qoder IDE, Qoder CLI, Qoder Work | Yes | Yes | Yes | Pilot |
| Qoder Desktop, Qoder CN CLI, Qoder CN Desktop | Yes | Unverified | Unverified | Pilot |
| Qoder CN IDE, Qoder for JetBrains, Qoder Work CN | Yes | Yes | Unverified | Pilot |
| Qwen Code CLI, Qwen Work CN | Yes | Yes | Yes | Pilot |
| trae-agent CLI | Yes | Yes | Yes | Pilot |
| TRAE CN IDE | Yes | Unverified | Yes | Pilot |
| WorkBuddy (CN) | Yes | Yes | Yes | Pilot |
| WorkBuddy AI (International) | Yes | Unverified | Yes | Pilot |
| Wukong | Yes | Yes | Unverified | Pilot |

The AI Vision catalog determines which guides appear in the market. [#219](https://github.com/antgroup/ai-vision/issues/219) records end-to-end results. Neither an upstream installation test nor a visible guide proves that AI Vision received a trace.

### Native Windows: start with WorkBuddy Desktop

The first proposed test is **Windows 11 x64 + WorkBuddy Desktop 5.3.5.0 + Pilot `latest`**. Record the resolved release as described in §6.

1. Use the same Windows account that runs WorkBuddy. Follow the PowerShell installation guide for the release selected in §6. Verify the installed version before collecting. Save the generated endpoints and route headers under `%USERPROFILE%\.loongsuite-pilot`, not just in PowerShell, so the user's logon task can read them.
2. Sign out of Windows and sign back in with the same account. From WorkBuddy Desktop, run an identifiable task that calls a model and a tool. Open its trace in the selected AI Vision space and project, and check the call hierarchy and reported usage. Run a failure case and check its status. Record the Windows version and architecture, WorkBuddy version, Pilot version, and AI Vision version.
3. Disable Pilot collection for WorkBuddy only and run another task. Check that it sends no new WorkBuddy trace through Pilot and that any other apps already connected safely keep working.

## 6. How to verify a setup

### Before recommending an app and runtime

Use [Pilot `latest`](https://github.com/alibaba/loongsuite-pilot/releases/latest) for every acceptance round. Resolve it once at the start and use that release across all apps and platforms in the round. Verify the installed version on each host and record the actual release tag and build identifier, not just `latest`. Results apply only to the tested build.

Keep Pilot opt-in until [#219](https://github.com/antgroup/ai-vision/issues/219) records a fresh end-to-end run with one app and one destination. Record the app version, OS and architecture, Pilot release and artifact digest or source commit, enabled outputs, AI Vision and SigNoz builds, and redacted evidence.

1. **It reaches the right project.** Follow the guide and find the trace in the right space, project, and app. A disabled `SpaceKey` must be rejected, and a `SpaceKey` from another space must not be able to write to this project using its `Agent UUID`.
2. **The calls make sense.** Run a task with model and tool calls, then run a failure case. Check the order and hierarchy of the calls, the reported status, and token usage. Show missing data as unknown, not as a successful call or zero usage.
3. **Inspect the first outbound payloads.** Start with the content checkbox unchecked. Use distinct synthetic markers in the prompt, reply, tool arguments and result. Decode the first OTLP export and verify that call structure remains but none of the markers appear. Confirm no request reaches a disabled HTTP output. Test HTTP separately with capture still off and apply the same checks to its first batch. Document remaining metadata such as workspace paths and tool names in the guide. Repeat after explicit opt-in and confirm other apps' settings remain unchanged.
4. **Users can stop or switch back.** After disabling collection for the selected app, new runs from that app no longer send traces through Pilot. Other apps are unaffected. The old setup still works, and switching as documented doesn't duplicate traces from the same task.

**Token fixture.** Use two distinct LLM calls with 100 input / 30 output and 200 input / 50 output tokens. Their parent AGENT span reports the same turn total (300 / 80), not a third call. Send OTLP alone, then add matching HTTP events and replay both batches three times with unchanged call IDs. After each step require **two calls, 300 input, 80 output and 380 total** in the aggregate API, trace summary and dashboard where available. Do not add cache or reasoning subtotals already included in those counts. For real tasks, reconcile each call from the agent record through Pilot and SigNoz to the API and UI. Flag unavailable source data rather than treating agreement between exports as independent proof. See [Pilot's trace output](https://github.com/alibaba/loongsuite-pilot/blob/v1.23.0/docs/trace-output.md).

### Before recommending a shared instance

Repository filters and CMS project settings are not proof of generic OTLP isolation. Run two apps on one instance with distinct markers and different projects. Require each marker exactly once in its intended project and absent from the other. Reject missing or mismatched app routes. Stop one app, repeat both tasks and verify only the other app still exports. Repeat with roles reversed. Otherwise keep one app per instance and destination.

### Before expanding traffic

Run a dedicated Django load test. Publish the worker count, target requests per second, concurrency, maximum batch size in bytes and retry budget before testing. Compare with the same login and trace-query workload without Pilot ingestion. Proposed thresholds for review, not measured results:

- Sustain the target rate for 30 minutes. For login and trace queries separately, require p95 latency within 20% of baseline and an error rate below 1%.
- Return downstream 503s for 60 seconds while maintaining traffic. Preserve those control-plane limits, bound retries and surface failed exports rather than acknowledging lost data. Track worker saturation and queue depth.
- Within five minutes of restoring the downstream service, require successful new exports and backlog back to baseline. Verify retries did not inflate call or token totals. If any limit fails, hold expansion and follow §3.

## 7. Open questions and related records

- Which load limits protect the control plane, and which Pilot versions pass the two-output privacy checks? Publish results by app and runtime under [#219](https://github.com/antgroup/ai-vision/issues/219). A platform option in the guide is not verification.
- Share OTLP compatibility tests and the content-default decision with [#228](https://github.com/antgroup/ai-vision/issues/228). Keep Pilot-specific events and routing under #219. See [#172](https://github.com/antgroup/ai-vision/pull/172) for the historical Codex update proposal.

The [companion framework RFC #244](https://github.com/antgroup/ai-vision/pull/244) will address shared content defaults and OTLP/HTTP binary protobuf in the next phase. It is not a prerequisite for this RFC. Pilot route headers and supplemental events are not general framework requirements.

References: [AI Vision app setup (Chinese)](https://aivision.mintlify.site/zh-CN/integrations/agents) · [Pilot's OTLP trace output and multi-backend behavior](https://github.com/alibaba/loongsuite-pilot/blob/v1.23.0/docs/trace-output.md) · [Pilot app settings](https://github.com/alibaba/loongsuite-pilot/blob/v1.23.0/docs/agents.md)
