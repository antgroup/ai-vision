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

Suppose a deployment has always offered Codex collector 0.3.19. A connected Agent last ran 0.3.17. When its user opens My Agent channels, the card can show a notice immediately. Discovering this update requires two observations.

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
    U->>CLI: [Existing] Run a Codex task
    CLI->>CLI: [Existing] Set telemetry.sdk.name and telemetry.sdk.version
    CLI->>BE: [Existing] cdxhooks sends POST /v1/traces to antcollector
    BE->>BE: [Existing] Authenticate and attribute the request
    BE->>BE: [Existing] Forward POST /v1/traces to signoz-ob
    BE->>DB: [Existing] Write spans and resource_attributes to telemetry storage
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
        BE->>DB: [Proposed] Batch-read latest run evidence by Space, Agent and collector
        DB-->>BE: [Proposed] Return observed versions or unknown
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

### 3.1 Backend

1. **Resolve the cards and targets.** Reuse the Space Agent list's access checks and connected Agent UUIDs. For each supported plugin key in the request, verify the deployment catalog's stable release against at least one available artifact and its digest once.
2. **Read recent run evidence.** Batch the lookup across the listed Agents. Project only identity, run time, SDK identity and version as needed. Use run time to order observations so a late span from an older run cannot replace a newer observation. Fetching full Trace details or input/output content per card is unnecessary.
3. **Check attribution.** Match the Space, authenticated Agent UUID (`aivision.agent.id`) and expected collector (`cdxhooks` for Codex). Identify the latest attributable run before inspecting its version. Return unknown for a missing or unparsable version or conflicting evidence at the same time. An older versioned run, hostname or another Agent's Trace cannot supply the missing value. [Agent UUID filter](../../ai-vision/aivision-py-be/apps/core/trace_query/signoz/provider.py) · [Trusted identity](../../antcollector/processor/spaceauthprocessor/processor.go)
4. **Serialize results and handle failures.** Include the target and the observation even when they match. A telemetry timeout leaves the observation unknown and the list usable. An unverifiable target omits the notice field for that card.
5. **Keep the lookup read-only.** Generate the reserved metadata key when serializing the response and preserve other Agent metadata. The comparison requires no application database writes, migration or background task.

### 3.2 Frontend

1. **First display.** When the browser has no display state for this target, show **“This deployment offers a newer collector” / “采集器有新版本”** only for reliable `observed_version < target_version`. Compare stable SemVer components numerically (0.3.10 follows 0.3.9). Record that the notice was shown.
2. **Popover.** Label the values separately: **Collector version in the latest run** and **Collector version available from this deployment**. A run on 0.3.17 and a target of 0.3.19 can later both read 0.3.19. Use the response on refresh, displaying “Unknown” for a missing observation. Prompt the user to run `aiv agent check-update codex` on the machine where Codex is installed.
3. **Shown and dismissed states.** Use origin-scoped `localStorage`, keyed by user, Space, Agent UUID, plugin key and target version. A previously shown notice stays visible for the currently verified target even after a matching Trace or a temporary lack of run evidence. Dismissal takes precedence and survives reload. If storage is unavailable, use page-session memory.
4. **Target changes.** Consult only the current verified target's key. Evaluate a different release independently. After rollback, removal or verification failure, hide any obsolete target's badge. A fresh browser evaluates the first-display condition using current evidence.
5. **Interaction.** Click, Enter and Space open the popover. Copy command copies the full command and shows **Copied** on success. Escape and outside clicks close the popover. **Dismiss notice** hides the badge for this target. Use the existing localization framework for labels and actions.

**Local UI preview with simulated run data.** The three captures come from the connected Codex card. The preview uses earlier hint text. The proposed hint asks users to run the local command to check whether a newer version is available.

![First notice on the connected Codex card](assets/collector-update/01-notice.png)

![Open popover showing latest run 0.3.17, available version 0.3.19 and the local command](assets/collector-update/02-open.png)

![After refreshing the same browser with a 0.3.19 run, both versions match and the notice still opens](assets/collector-update/03-new-trace.png)

In this preview, copying placed the full command on the clipboard. Dismissing the target and reloading hid the badge while the connected card remained visible.

### 3.3 CLI and installer

1. **Read-only entry point.** Resolve the selected deployment, Space and install directory. Delegate the check to the deployment's Python installer or verified native bundle with `--check-update --format json`. Native-only clients continue to require a native bundle. [Installer selection](../../aivision-cli/internal/cli/connect.go)
2. **Verify the installed artifact.** Select the download for the host platform and architecture or its declared portable `all/all` package. Verify local version, file digest and binary architecture against the receipt and target as described in section 5.1. On macOS ARM64 check the Mach-O CPU type.
3. **Report the version comparison.** Return both versions, a status and the reason. The check reads local state and the selected deployment without installing software or issuing credentials.

## 4. Database changes

| Store | Phase 1 behavior |
|---|---|
| Application database | Zero DDL, migration DML and notice-related runtime DML. Read existing Agents. The comparison needs no deployment history, Agent metadata writes or column comment changes. |
| Telemetry database | Add a scoped read of existing run evidence. Span storage, resource attributes and the ingestion protocol stay as they are. No backfill. |
| Browser | Store shown or dismissed state for the card and target described in section 3.2. |
| Host | Read the installation receipt, actual file and configuration during the check. |

## 5. Interface changes

### 5.1 New interface

Phase 1 adds one CLI command and zero HTTP routes. Run `aiv agent check-update <plugin_key>` with optional `--profile`, `--config-dir`, `--python` (source installer) and `--format text|json` (default text). Use the current catalog fields to find the release and host download.

Check the installed file's SHA-256 against its own installation receipt. When versions match, the installed file must also match the deployment target digest for an `on_target` result.

| Status | Evidence | Exit |
|---|---|---:|
| `update_available` | The local installation is verified and the deployment offers a higher stable version for this host. | 0 |
| `on_target` | The verified local version and actual file digest match the deployment target. | 0 |
| `unknown` | Evidence is missing, the host lacks a matching artifact, architecture or digest checks fail, the installer cannot perform the check, or the local version is ahead. Give the specific reason. | 1 |

Invalid arguments produce a usage error and exit code 2. For example, a Mac on 0.3.17 can report an available update to 0.3.19 even if that release fixes only Windows.

```text
$ aiv agent check-update codex
Update available (update_available)
Installed: codex 0.3.17 (darwin/arm64)
Available from this deployment: 0.3.19
Reason: The installed file is verified and a newer release is available for this host.
```

The same check in JSON format (unavailable values are null):

```json
{"plugin_key":"codex","platform":"darwin","arch":"arm64",
 "installed_version":"0.3.17","target_version":"0.3.19",
 "status":"update_available","reason":"The installed file is verified and a newer release is available for this host."}
```

### 5.2 Changed interface

`GET /api/v2/spaces/{space_id}/agents` retains its request parameters. The following excerpts show the metadata on a connected card.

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
| Deployment always offers 0.3.19, latest run used 0.3.17 | A fresh browser shows a notice on first visit. The popover labels the run and target separately. The request performs no notice-related business writes. |
| A fresh browser sees a matching, newer or unknown run version | No initial badge. A missing observation is null. An absent Trace gives no conclusion about the host installation. |
| A single Mac upgrades after the notice was shown | Before another Trace, the CLI returns `on_target` and the card can still report the earlier run. After a matching Trace and refresh, both values are 0.3.19. The original browser retains the badge until dismissal. A fresh browser first opened now shows no badge. |
| Two Agents in one Space or several machines sharing an Agent | Evaluate distinct UUIDs and store their display states independently. One old Agent cannot trigger a fresh notice for an up-to-date Agent. Verify cross-Space isolation. For a shared identity describe only its latest run. |
| Late spans, missing or conflicting evidence, telemetry timeout | A late old span cannot replace a newer run. A missing version on the latest run or conflicting evidence yields unknown. Check bounded query count, list latency and timeout degradation without loading Trace bodies. |
| Dismissal, rebuild, next target and rollback | Verify keyboard access, copy feedback, Escape, outside click and storage fallback. Dismiss 0.3.19 and reload. A rebuild at that version preserves dismissal. Evaluate 0.3.20 independently. A rollback or unverifiable target hides the obsolete badge. |
| Shared release with a Windows-only fix | With verified 0.3.17 installations and matching 0.3.19 downloads, Windows and Mac both return `update_available` (0). The old file must match its local receipt. |
| Same-version verification | Matching version and digest yield `on_target` (0). A same-version digest conflict yields `unknown` (1) with a reason. |
| Other CLI outcomes | Verify a portable package, missing host artifact, architecture mismatch, older installer and a local version ahead of the deployment. Indeterminate checks exit 1 and invalid arguments exit 2. |
| Release boundary | Check numeric ordering across 0.3.9 and 0.3.10. The existing CI merge rejects Windows 0.3.19 and Mac 0.3.18 fragments for the same collector. |

The screenshots in section 3.2 illustrate the UI using synthetic data. End-to-end verification with real telemetry and released artifacts is an implementation acceptance step.

## 7. Follow-up

1. **Report completed upgrades before the next Trace.** Evaluate extending `installation-complete` to report the installation instance and collector version after a successful upgrade. First establish how to identify the correct installation after a reinstall on the same machine or when multiple machines share an Agent.
2. **Support more platforms and Agent collectors.** Start Phase 1 acceptance with Codex on macOS ARM64. For additional platforms such as Windows and Linux and collectors such as Claude Code and Kimi, verify run-version attribution, host artifact selection and the update check end to end.
