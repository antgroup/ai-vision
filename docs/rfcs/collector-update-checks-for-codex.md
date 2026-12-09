---
rfc: null
title: "Collector update checks for Codex"
kind: design
status: draft
implementation_status: not_started
created: "2026-12-02"
decision_record: null
---

# Collector update checks for Codex

| RFC | Details |
|---|---|
| Number | Pending maintainer assignment |
| Kind and status | Design · draft · implementation not started |
| Created | 2026-12-02 |
| Related records | [Discussion #79](https://github.com/antgroup/ai-vision/issues/79) · [RFC PR #172](https://github.com/antgroup/ai-vision/pull/172) |

## 1. Problem and scope

Suppose a deployment has always offered Codex collector 0.3.19. A Pending or Connected Agent's latest queryable Codex turn used 0.3.17. When its user opens My Agent channels, the card can show a notice immediately. Discovering this update requires two observations.

| User question | Evidence and answer |
|---|---|
| Is a newer collector available for the run on this card? | Compare the collector version on the latest attributable run with the release available from the deployment. A verified older run triggers the first notice. |
| Does the deployment offer a newer version for this machine? | Run `aiv agent check-update codex` on the machine. The CLI checks the installed file, host platform, architecture and digest against the local receipt and deployment catalog. |
| What does the service know immediately after a local upgrade? | Until another Trace arrives, it still has the previous run's evidence. The local check can already verify the upgrade. |

If the card has no attributable Trace, its latest run has an unknown version, or the deployment target cannot be verified, the card has insufficient evidence for a first notice. Several machines may share an Agent identity. Its card describes the latest run under that identity. The collector is keyed by `plugin_key`. Codex on macOS ARM64 is the first end-to-end acceptance target. The example versions belong to `cdxhooks`. The Codex host and the `aiv` CLI have their own versions. [Version guide](../version-info.md)

CI requires the platform artifacts for a collector to share one stable version. The card compares release versions. The local check selects the download for its host. [Manifest merge](../../ai-vision/agent-plugins/scripts/merge_plugin_dist.py)

## 2. Design overview

Pale yellow marks proposed steps. Existing steps use the default background.

### How the service learns the running version

The existing Codex exporter sends its SDK name and build version as resource attributes. The gateway attaches the authenticated Space and the Agent identity when available. The CLI lane below includes the hook and exporter running on the host. [Exporter](../../ai-vision/agent-plugins/agentic-otel-common/src/lib.rs) · [Gateway](../../antcollector/conf/antcollectorsignoz/gateway.yaml) · [Trace storage mapping](https://github.com/ob-labs/signoz/blob/046e393b4f08672448faf9a14b95ee937afbca8b/pkg/ingest/mapper.go#L319)

```mermaid
sequenceDiagram
    participant CI as CI
    participant BE as Backend
    participant FE as Frontend
    participant DB as Database
    actor U as User
    participant CLI as CLI
    rect rgb(255, 244, 194)
        CI->>CI: [Proposed] Set HOOK_VERSION from the catalog's Cargo package version
        CI->>CLI: [Proposed] Run the release binary and export a test turn on a native runner
        CLI-->>CI: [Proposed] Check binary and OTLP versions against latest.json
    end
    U->>CLI: [Existing] Run a Codex task
    CLI->>CLI: [Existing] Set telemetry.sdk.name and telemetry.sdk.version
    CLI->>BE: [Existing] cdxhooks sends POST /v1/traces to antcollector
    BE->>BE: [Existing] Authenticate and attribute the request
    BE->>BE: [Existing] Forward POST /v1/traces to signoz-ob
    BE->>DB: [Existing] signoz-ob writes spans and resource_attributes to telemetry storage
```

### How a card discovers an update

The Space Agent list supplies the authorized card identities. Telemetry supplies the latest run for each identity. The deployment catalog supplies the current release for each collector. [Agent list](../../ai-vision/aivision-py-be/apps/core/views/v2_space.py) · [Agent page](../../ai-vision/vfe/src/pages/AgentsPage.tsx) · [Catalog reader](../../ai-vision/aivision-py-be/apps/core/services/plugin_artifacts.py)

```mermaid
sequenceDiagram
    participant CI as CI
    participant BE as Backend
    participant FE as Frontend
    participant DB as Database
    actor U as User
    participant CLI as CLI
    CI->>CI: [Existing] Build platform downloads under one collector version
    U->>FE: [Existing] Open /access
    FE->>BE: [Existing] GET /api/v2/spaces/{space_id}/agents
    BE->>DB: [Existing] Authorize and read Space Agents from the application database
    rect rgb(255, 244, 194)
        BE->>BE: [Proposed] AI Vision calls signoz-ob via POST /api/v1/ai-vision/traces/collector-observations
        BE->>DB: [Proposed] signoz-ob selects the latest queryable turn per scoped Agent
        DB-->>BE: [Proposed] signoz-ob reads the turn evidence
        BE->>BE: [Proposed] signoz-ob returns one version or null per requested Agent
        BE->>BE: [Proposed] Verify the currently served target once per plugin key
        BE-->>FE: [Proposed] Return observed_version and target_version on each eligible card
        FE->>FE: [Proposed] Compare stable versions and read this target's display state
        FE-->>U: [Proposed] Show the first notice when the observed run is older
    end
```

### Checking the host and dismissing a notice

A browser that has already shown the notice for 0.3.19 can keep it openable while the host is upgraded. A subsequent Trace updates the evidence displayed inside the popover. The user can dismiss that target. [Managed installer](../../ai-vision/agent-plugins/scripts/connect) · [Reviewed single-Mac scenario](https://github.com/antgroup/ai-vision/pull/172#issuecomment-7385925927)

```mermaid
sequenceDiagram
    participant CI as CI
    participant BE as Backend
    participant FE as Frontend
    participant DB as Database
    actor U as User
    participant CLI as CLI
    rect rgb(255, 244, 194)
        U->>FE: [Proposed] Open the notice and copy the command
        U->>CLI: [Proposed] aiv agent check-update codex
    end
    CLI->>BE: [Existing route] GET /api/public/onboarding/scripts/connect?platform=darwin&arch=arm64
    CLI->>BE: [Existing route] GET /api/public/onboarding/catalog.json
    rect rgb(255, 244, 194)
        CLI->>CLI: [Proposed] Select the download for the host
        CLI->>CLI: [Proposed] Verify the installed file against its receipt
        CLI->>CLI: [Proposed] Compare versions and check the target digest for a same-version match
        CLI-->>U: [Proposed] Report the host check and its reason
    end
    opt User upgrades separately and checks again
        U->>CLI: [Existing] Upgrade the managed collector
        CLI->>CLI: [Existing] Write version, digest and path to installation.json
        CLI->>BE: [Existing] POST /openapi/v1/agents/{agent_uuid}/installation-complete
        rect rgb(255, 244, 194)
            CLI-->>U: [Proposed] A verified local match already yields on_target
        end
    end
    opt A later task exports a Trace
        CLI->>BE: [Existing] cdxhooks sends POST /v1/traces to antcollector
        BE->>BE: [Existing] Forward POST /v1/traces to signoz-ob
        BE->>DB: [Existing] Persist the new run evidence with its spans
    end
    FE->>BE: [Existing route] GET /api/v2/spaces/{space_id}/agents on refresh
    rect rgb(255, 244, 194)
        BE-->>FE: [Proposed] Return the latest observation and current target
        FE-->>U: [Proposed] Refresh both values and keep the shown target visible
        U->>FE: [Proposed] Dismiss notice
        FE->>FE: [Proposed] Save dismissal of this target in this browser
    end
```

## 3. Component changes

### Codex release build and verification

1. **Set the release version.** When building the Codex distribution, pass the Cargo package version used for `latest.json` as `HOOK_VERSION` to Cargo. Today the build script can default to `dev`. [Packager](../../ai-vision/agent-plugins/scripts/build_plugins.py) · [Build script](../../ai-vision/agent-plugins/codex/cdxhooks/build.rs)
2. **Verify the shipped file.** On a matching native runner, compare the version token from the packaged binary's `--version` output with the catalog release. Export a test turn with that same binary and check its resource attribute `telemetry.sdk.version` against the same value. Fail the release on either mismatch. The existing name-prefix check would accept `cdxhooks dev`. [Distribution verifier](../../ai-vision/agent-plugins/scripts/verify_plugin_dist.py)

### 3.1 Backend

**signoz-ob (external data plane)**

1. **Select the turn.** Within each authorized Agent scope, identify Codex turn spans by instrumentation scope `cdxhooks`, span kind attribute `gen_ai.span.kind=CHAT` and operation `gen_ai.operation.name=invoke_agent`. Child tools can inherit the SDK resource attributes. Their spans do not establish a turn. [Turn construction](../../ai-vision/agent-plugins/codex/cdxhooks/src/common/otel.rs) · [Tool context](../../ai-vision/agent-plugins/codex/cdxhooks/src/hooks/tool_context.rs)
2. **Order before inspecting the version.** Select the greatest turn `start_time_unix_nano` across currently queryable history, including distinct turns sharing a Trace ID. Apply no additional 24-hour or 7-day cutoff. A late export retains its original turn time. Validate the winning turn's resource SDK name and stable version. Missing or invalid evidence (including legacy `dev`), or conflicting versions at the latest start time, yield unknown even when an older turn has a valid version.
3. **Batch a narrow projection.** Enforce organization, Space, authenticated Agent UUID and collector constraints per entry, plus the bound observation subject and product filter where applicable. Read the identity, turn attributes, ordering key and SDK evidence required by this lookup. Section 5.1 specifies the service contract.

**AI Vision application backend**

1. **Resolve the cards and targets.** Reuse the Space Agent list's access checks and UUIDs for both Connected (1) and Pending (2) Agents. For each supported plugin key in the request, verify the deployment catalog's stable release against at least one available artifact and its digest once.
2. **Route the lookup.** Group eligible Agents by data source and authorized scope and call the read-only signoz-ob endpoint in batches.
3. **Bind each entry.** Derive the Space, authenticated Agent UUID (`aivision.agent.id`), product filter and any required Personal Space subject from the authorized Agent and its binding. A missing binding yields unknown for that entry. Never widen its scope. [Agent UUID filter](../../ai-vision/aivision-py-be/apps/core/trace_query/signoz/provider.py) · [Trusted identity](../../antcollector/processor/spaceauthprocessor/processor.go)
4. **Serialize results and handle failures.** Include the target and the observation even when they match. A telemetry timeout leaves the observation unknown and the list usable. An unverifiable target omits the notice field for that card.
5. **Keep the lookup read-only.** Generate the reserved metadata key when serializing the response and preserve other Agent metadata. The comparison requires no application database writes, migration or background task.

### 3.2 Frontend

1. **First display.** Evaluate Pending and Connected cards alike on list fetch. Showing a notice leaves the card's connection status intact. When the browser has no display state for this target, show **“This deployment offers a newer AI Vision Codex plugin” / “AI Vision Codex 插件有新版本”** only for reliable `observed_version < target_version`. Compare stable SemVer components numerically (0.3.10 follows 0.3.9). Record that the notice was shown.
2. **Popover.** Label the values separately: **Collector version in the latest run** and **Collector version available from this deployment**. A run on 0.3.17 and a target of 0.3.19 can later both read 0.3.19. Use the response on refresh, displaying “Unknown” for a missing observation. Display “Check the AI Vision Codex plugin (cdxhooks) on this machine” / “检查本机的 AI Vision Codex 插件（cdxhooks）” above the copyable command `aiv agent check-update codex`.
3. **Shown and dismissed states.** Use origin-scoped `localStorage`, keyed by user, Space, Agent UUID, plugin key and target version. A previously shown notice stays visible for the currently verified target even after a matching Trace or a temporary lack of run evidence. Dismissal takes precedence and survives reload. If storage is unavailable, use page-session memory.
4. **Target changes.** Consult only the current verified target's key. Evaluate a different release independently. After rollback, removal or verification failure, hide any obsolete target's badge. A fresh browser evaluates the first-display condition using current evidence.
5. **Interaction.** Click, Enter and Space open the popover. Copy command copies the full command and shows **Copied** on success. Escape and outside clicks close the popover. **Dismiss notice** hides the badge for this target. Use the existing localization framework for labels and actions.

The [PR description](https://github.com/antgroup/ai-vision/pull/172) shows the plugin badge, the open popover and the popover after a new turn in a local preview with synthetic run data under **Screenshots and interaction**.

### 3.3 CLI and installer

1. **Read-only entry point.** Resolve the selected deployment, Space and install directory. Delegate the check to the deployment's Python installer or verified native bundle with `--check-update --format json`. Native-only clients continue to require a native bundle. [Installer selection](../../aivision-cli/internal/cli/connect.go)
2. **Verify the installed artifact.** Select the download for the host platform and architecture or its declared portable `all/all` package. Verify local version, file digest and binary architecture against the receipt and target as described in section 5.1. On macOS ARM64 check the Mach-O CPU type.
3. **Report the version comparison.** For the `codex` target, identify the AI Vision Codex plugin (`cdxhooks`) in command help and in all three results. Use the text heading and the existing JSON `reason` field to name the plugin. Return both versions, a status and the reason. The check reads local state and the selected deployment without installing software or issuing credentials.

## 4. Database changes

| Store | Phase 1 behavior |
|---|---|
| Application database | Zero DDL, migration DML and notice-related runtime DML. Read existing Agents. The comparison needs no deployment history, Agent metadata writes or column comment changes. |
| Telemetry database | Add a scoped read of existing run evidence. Span storage, resource attributes and the ingestion protocol stay as they are. No backfill. |
| Browser | Store shown or dismissed state for the card and target described in section 3.2. |
| Host | Read the installation receipt, actual file and configuration during the check. |

## 5. Interface changes

### 5.1 New interface

Phase 1 adds one service-to-service read endpoint and one CLI command.

**AI Vision → signoz-ob** · `POST /api/v1/ai-vision/traces/collector-observations`

AI Vision supplies the Space and authorized Agent entries. The data plane enforces the authenticated organization and trace-read scope. Each Personal Space entry carries its bound observation subject (`user`) and product filter. For example:

```json
{"space_id":"11111111-1111-4111-8111-111111111111","agents":[{"agent_uuid":"22222222-2222-4222-8222-222222222222","plugin_key":"codex","user":"example-subject","agent_product_filter":"codex"}]}
```

Return one entry per requested Agent in a successful query. The start time is used only for ordering inside signoz-ob.

```json
{"observations":[{"agent_uuid":"22222222-2222-4222-8222-222222222222","observed_version":"0.3.17"}]}
```

Return `observed_version: null` when the latest turn has insufficient evidence or no attributable turn is queryable. If an older data plane returns HTTP 404, provider code 3019 or an unsupported-capability result, or the lookup times out, AI Vision treats affected observations as unknown and serves the authorized list. An authorization failure must never trigger a less restrictive lookup.

**Local CLI** · Run `aiv agent check-update <plugin_key>` with optional `--profile`, `--config-dir`, `--python` (source installer) and `--format text|json` (default text). Use the current catalog fields to find the release and host download.

Check the installed file's SHA-256 against its own installation receipt. When versions match, the installed file must also match the deployment target digest for an `on_target` result.

| Status | Evidence | Exit |
|---|---|---:|
| `update_available` | The local installation is verified and the deployment offers a higher stable version for this host. | 0 |
| `on_target` | The verified local version and actual file digest match the deployment target. | 0 |
| `unknown` | Evidence is missing, the host lacks a matching artifact, architecture or digest checks fail, the installer cannot perform the check, or the local version is ahead. Give the specific reason. | 1 |

Invalid arguments produce a usage error and exit code 2. For example, a Mac on 0.3.17 can report an available update to 0.3.19 even if that release fixes only Windows.

```text
$ aiv agent check-update --help
[…]
  codex    Check the AI Vision Codex plugin (cdxhooks) on this machine.

$ aiv agent check-update codex
AI Vision Codex plugin (cdxhooks) — update available (update_available)
Installed: 0.3.17 (darwin/arm64)
Available from this deployment: 0.3.19
Reason: The installed AI Vision Codex plugin (cdxhooks) is verified and a newer release is available for this host.
```

The same check in JSON format (unavailable values are null):

```json
{"plugin_key":"codex","platform":"darwin","arch":"arm64",
 "installed_version":"0.3.17","target_version":"0.3.19",
 "status":"update_available","reason":"The installed AI Vision Codex plugin (cdxhooks) is verified and a newer release is available for this host."}
```

### 5.2 Changed interface

`GET /api/v2/spaces/{space_id}/agents` retains its request parameters. The following excerpts show the metadata on a Pending or Connected card.

**Before**

```json
{"metadata":{}}
```

**After**

```json
{"metadata":{"collector_update":{"observed_version":"0.3.17","target_version":"0.3.19"}}}
```

| Evidence | Response |
|---|---|
| The latest run matches the target | Return both actual values, for example 0.3.19 in both fields. |
| The target is verified and the run version is unknown | Return the target and a null `observed_version`. |
| The target cannot be verified | Omit `metadata.collector_update`. |

Generate this reserved key at response time, disregard any caller-supplied value for it and preserve other Agent metadata.

## 6. Acceptance criteria

| Scenario | Expected result |
|---|---|
| Deployment always offers 0.3.19, latest queryable turn used 0.3.17 thirty days ago (exercise both Pending and Connected) | A fresh browser shows a notice on first visit. The popover labels the run and target separately. The request performs no notice-related business writes. |
| Codex card with multiple setup options | Verify that the badge names the AI Vision Codex plugin in both locales. The popover, CLI help and all three CLI results identify `cdxhooks`, including the reason in JSON output. |
| A fresh browser sees a matching, newer or unknown run version | No initial badge. A missing observation is null. An absent Trace gives no conclusion about the host installation. |
| A single Mac upgrades after the notice was shown | Before another Trace, the CLI returns `on_target` and the card can still report the earlier run. After a matching Trace and refresh, both values are 0.3.19. The original browser retains the badge until dismissal. A fresh browser first opened now shows no badge. |
| Two Agents in one Space or several machines sharing an Agent | Evaluate distinct UUIDs and store their display states independently. One old Agent cannot trigger a fresh notice for an up-to-date Agent. Verify cross-Space isolation. For a shared identity describe only its latest run. |
| Packaged Codex version | A directory release of 0.3.19 with a binary or test-turn export reporting `dev` fails release verification. A historical turn reporting `dev` yields unknown. |
| Several turns under one Trace ID and a late tool span | The latest turn start determines the result. A tool inheriting SDK attributes cannot replace it. A missing version on that turn or conflicting evidence at the latest start yields unknown. |
| Personal Space bindings and mixed data-plane versions | Enforce each bound subject and product filter. On unsupported/404/3019 or timeout, the authorized list remains usable with unknown observations for the affected Agents. |
| Long retained history under ingestion load | Include active, idle and never-seen Agents in the batch. Record the query plan, query count and list latency under representative load, exercise timeout degradation and verify that no full Trace bodies are fetched or notice-related Agent writes issued. |
| Dismissal, rebuild, next target and rollback | Verify keyboard access, copy feedback, Escape, outside click and storage fallback. Dismiss 0.3.19 and reload. A rebuild at that version preserves dismissal. Evaluate 0.3.20 independently. A rollback or unverifiable target hides the obsolete badge. |
| Shared release with a Windows-only fix | With verified 0.3.17 installations and matching 0.3.19 downloads, Windows and Mac both return `update_available` (0). The old file must match its local receipt. |
| Same-version verification | Matching version and digest yield `on_target` (0). A same-version digest conflict yields `unknown` (1) with a reason. |
| Other CLI outcomes | Verify a portable package, missing host artifact, architecture mismatch, older installer and a local version ahead of the deployment. Indeterminate checks exit 1 and invalid arguments exit 2. |
| Release boundary | Check numeric ordering across 0.3.9 and 0.3.10. The existing CI merge rejects Windows 0.3.19 and Mac 0.3.18 fragments for the same collector. |

End-to-end verification with real telemetry and released artifacts is an implementation acceptance step.

## 7. Follow-up

1. **Report completed upgrades before the next Trace.** Evaluate extending `installation-complete` to report the installation instance and collector version after a successful upgrade. First establish how to identify the correct installation after a reinstall on the same machine or when multiple machines share an Agent.
2. **Support more platforms and Agent collectors.** Start Phase 1 acceptance with Codex on macOS ARM64. For additional platforms such as Windows and Linux and collectors such as Claude Code and Kimi, verify run-version attribution, host artifact selection and the update check end to end.
