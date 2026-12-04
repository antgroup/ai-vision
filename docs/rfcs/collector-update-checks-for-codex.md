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
| Does this machine need the update? | Run `aiv agent check-update codex` on the machine. The CLI checks the installed file, host platform, architecture, digest and applicable release rules. |
| What does the service know immediately after a local upgrade? | Until another Trace arrives, it still has the previous run's evidence. The local check can already verify the upgrade. |

If the card has no attributable Trace, its latest run has an unknown version, or the deployment target cannot be verified, the card has insufficient evidence for a first notice. Several machines may share an Agent identity. Its card describes the latest run under that identity. The collector is keyed by `plugin_key`. Codex on macOS ARM64 is the first end-to-end acceptance target. The example versions belong to `cdxhooks`. The Codex host and the `aiv` CLI have their own versions. [Version guide](../version-info.md)

## 2. Design overview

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
    CLI->>CLI: [Existing] Set SDK name, build version and collection mode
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
    BE->>DB: [Proposed] Batch-read latest run evidence by Space, Agent and collector
    DB-->>BE: [Proposed] Return observed versions or unknown
    BE->>BE: [Proposed] Verify the currently served target once per plugin key
    BE-->>FE: [Proposed] Return observed_version and target_version on each eligible card
    FE->>FE: [Proposed] Compare stable versions and read this target's display state
    FE-->>U: [Proposed] Show the first notice when the observed run is older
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
    U->>FE: [Proposed] Open the notice and copy the command
    U->>CLI: [Proposed] aiv agent check-update codex
    CLI->>BE: [Existing route] GET /api/public/onboarding/scripts/connect?platform=darwin&arch=arm64
    CLI->>BE: [Existing route] GET /api/public/onboarding/catalog.json
    opt An older installation needs guidance and the catalog lists it
        CLI->>BE: [Proposed file] GET /api/public/onboarding/support/collector-update-rules.json
    end
    CLI-->>U: [Proposed] Report the host check and its reason
    opt User upgrades separately and checks again
        U->>CLI: [Existing] Upgrade the managed collector
        CLI->>CLI: [Existing] Write version, digest and path to installation.json
        CLI->>BE: [Existing] POST /openapi/v1/agents/{agent_uuid}/installation-complete
        CLI-->>U: [Proposed] A verified local match already yields on_target
    end
    opt A later task exports a Trace
        CLI->>BE: [Existing] cdxhooks sends POST /v1/traces to antcollector
        BE->>BE: [Existing] Forward POST /v1/traces to signoz-ob
        BE->>DB: [Existing] Persist the new run evidence with its spans
    end
    FE->>BE: [Existing route] GET /api/v2/spaces/{space_id}/agents on refresh
    BE-->>FE: [Proposed] Return the latest observation and current target
    FE-->>U: [Proposed] Refresh both values and keep the shown target visible
    U->>FE: [Proposed] Dismiss notice
    FE->>FE: [Proposed] Save dismissal of this target in this browser
```

## 3. Component changes

### 3.1 CI and release

1. **Shared version (existing).** CI requires all platform and architecture fragments for the same plugin key to share one stable release version. [Manifest merge](../../ai-vision/agent-plugins/scripts/merge_plugin_dist.py)
2. **Optional release guidance.** Allow authors to bind affected earlier versions, modes, urgency and a reason to the target platform, architecture and digest. A shared release can recommend an upgrade specifically to affected Windows users.
3. **Validation and packaging.** Reject mismatched targets, incorrect digests and conflicting rules. Publish valid rules in one optional file listed in the existing catalog for source and native deployments. [Release workflow](../../.github/workflows/release-plugins.yml)

### 3.2 Backend

1. **Resolve the cards and targets.** Reuse the Space Agent list's access checks and connected Agent UUIDs. For each supported plugin key in the request, verify the deployment catalog's stable release against at least one available artifact and its digest once.
2. **Read recent run evidence.** Batch the lookup across the listed Agents. Project only identity, run time, SDK identity and version as needed. Use run time to order observations so a late span from an older run cannot replace a newer observation. Fetching full Trace details or input/output content per card is unnecessary.
3. **Check attribution.** Match the Space, authenticated Agent UUID (`aivision.agent.id`) and expected collector (`cdxhooks` for Codex). Identify the latest attributable run before inspecting its version. Return unknown for a missing or unparsable version or conflicting evidence at the same time. An older versioned run, hostname or another Agent's Trace cannot supply the missing value. [Agent UUID filter](../../ai-vision/aivision-py-be/apps/core/trace_query/signoz/provider.py) · [Trusted identity](../../antcollector/processor/spaceauthprocessor/processor.go)
4. **Serialize results and handle failures.** Include the target and the observation even when they match. A telemetry timeout leaves the observation unknown and the list usable. An unverifiable target omits the notice field for that card.
5. **Keep the lookup read-only.** Generate the reserved metadata key when serializing the response and preserve other Agent metadata. The comparison requires no application database writes, migration or background task.
6. **Reuse the ingestion and onboarding paths.** Installation confirmation still acknowledges registration and signoz-ob still writes spans. Allowlist the new optional rules file on the existing support-file route.

### 3.3 Frontend

1. **First display.** When the browser has no display state for this target, show **“This deployment offers a newer collector” / “采集器有新版本”** only for reliable `observed_version < target_version`. Compare stable SemVer components numerically (0.3.10 follows 0.3.9). Record that the notice was shown.
2. **Popover.** Label the values separately: **Collector version in the latest run** and **Collector version available from this deployment**. A run on 0.3.17 and a target of 0.3.19 can later both read 0.3.19. Use the response on refresh, displaying “Unknown” for a missing observation. Prompt the user to run `aiv agent check-update codex` on the machine where Codex is installed.
3. **Shown and dismissed states.** Use origin-scoped `localStorage`, keyed by user, Space, Agent UUID, plugin key and target version. A previously shown notice stays visible for the currently verified target even after a matching Trace or a temporary lack of run evidence. Dismissal takes precedence and survives reload. If storage is unavailable, use page-session memory.
4. **Target changes.** Consult only the current verified target's key. Evaluate a different release independently. After rollback, removal or verification failure, hide any obsolete target's badge. A fresh browser evaluates the first-display condition using current evidence.
5. **Interaction.** Click, Enter and Space open the popover. Copy command copies the full command and shows **Copied** on success. Escape and outside clicks close the popover. **Dismiss notice** hides the badge for this target. Use the existing localization framework for labels and actions.

### 3.4 CLI, installer and hook

1. **Local check.** Add the read-only command in section 5.5. Reuse the status command's deployment, Space and directory resolution.
2. **Artifact verification.** Select the local platform and architecture or the declared portable `all/all` package. Check the actual file, receipt, binary architecture and digest. A same-version digest conflict yields `unknown`.
3. **Applicability.** For an older local version, use verified target guidance and the effective collection mode to report the result and reason.
4. **Existing host evidence.** The installer writes the local receipt. A later hook execution reports its running version. The user can verify an idle machine immediately after upgrade.

## 4. Database changes

| Store | Phase 1 behavior |
|---|---|
| Application database | Zero DDL, migration DML and notice-related runtime DML. Read existing Agents. The comparison needs no deployment history, Agent metadata writes or column comment changes. |
| Telemetry database | Add a scoped read of existing run evidence. Span storage, resource attributes and the ingestion protocol stay as they are. No backfill. |
| Browser | Store shown or dismissed state for the card and target described in section 3.3. |
| Host | Read the installation receipt, actual file and configuration during the check. |

## 5. Interface changes

### 5.1 Space Agent list · extended response

`GET /api/v2/spaces/{space_id}/agents`. For each eligible connected Agent, generate `metadata.collector_update` at response time. Ignore caller-supplied values under this reserved key, including when omitting the field. Preserve the remaining metadata.

```json
{"metadata":{"collector_update":{"observed_version":"0.3.17","target_version":"0.3.19"}}}
```

If the versions match, return both actual values. For a verified target with unknown run evidence, return `observed_version: null`. Omit the entire key when the target cannot be verified. The Agent list is the card's only HTTP request for this check.

### 5.2 Public onboarding catalog · existing fields

`GET /api/public/onboarding/catalog.json`. Read `data.agents[].version` for the collector release. Use each download’s `platform`, `arch` and `sha256` to select and verify the host artifact. If guidance is packaged, list its name, URL and SHA-256 in the existing `data.support_files[]` array. [Catalog lookup](../../ai-vision/aivision-py-be/apps/core/services/plugin_artifacts.py)

### 5.3 Support-file download · new optional file

`GET /api/public/onboarding/support/collector-update-rules.json`. Allowlist and package the file for both source and native deployments. The installer verifies its catalog digest before using its target-specific rules to determine local applicability. [Support-file handler](../../ai-vision/aivision-py-be/apps/core/views/onboarding.py)

**Rules file.** Authors may supply rules under `ai-vision/agent-plugins/update-guidance/<plugin_key>/<version>/<platform>-<arch>.json`. Build and merge them into the optional support file. Match exact earlier stable SemVer versions and collection modes supported by the target. Each `recommended` or `required` rule must explain why it applies. Reject conflicting rules, target mismatches and incorrect digests before packaging. [Release workflow](../../.github/workflows/release-plugins.yml) · [Build and verification scripts](../../ai-vision/agent-plugins/scripts/)

```json
{
  "targets": [{
    "plugin_key": "codex", "channel": "managed", "version": "0.3.19",
    "platform": "darwin", "arch": "arm64", "sha256": "<target artifact digest>",
    "rules": [{
      "from": ["0.3.18"], "modes": ["privacy"], "urgency": "recommended",
      "reason": "Fixes an export issue in privacy mode."
    }]
  }]
}
```

### 5.4 Installer download · existing endpoint

`GET /api/public/onboarding/scripts/connect?platform=darwin&arch=arm64` selects the installer for this host. Delegate using `--check-update --format json` on the deployment’s Python script or verified native bundle. Native-only clients retain the native bundle requirement. If an older installer rejects the flag, report `unknown` and explain why. [Installer selection](../../aivision-cli/internal/cli/connect.go)

### 5.5 Local check · new CLI command

`aiv agent check-update <plugin_key>` accepts `--profile`, `--config-dir`, `--python` (source installer) and `--format text|json` (default text). It reads local state and the selected deployment without installation, credential issuance or telemetry.

Verify the saved deployment and Space, the actual file and receipt digest, and the binary architecture for the selected target. On macOS ARM64 check the Mach-O CPU type. For a new Codex session use `AIVISION_COLLECTION_MODE`, then `CDXHOOKS_COLLECTION_MODE`, then the saved mode (default `full`). Existing sessions can retain their pinned mode. [CLI status](../../aivision-cli/internal/cli/agent.go) · [Codex hook launcher](../../ai-vision/agent-plugins/scripts/hook_runtime.py)

| Result | Evidence | Exit |
|---|---|---:|
| `on_target` | The verified local version and digest match the deployment artifact. This determination needs no release rules. | 0 |
| `recommended` or `required` | A verified older installation matches a release rule for this target artifact. Return its reason. | 0 |
| `unaffected` | Valid guidance covers the target artifact and the verified local configuration matches none of its rules. | 0 |
| `unknown` | Guidance is missing for an older installation, the local version is newer, the mode is unknown, the architecture or digest conflicts, or the installer or channel is unsupported. Explain the cause. | 1 |
| Invalid arguments | Report the usage error. | 2 |

Example CLI output (unavailable values are null):

```json
{"plugin_key":"codex","platform":"darwin","arch":"arm64",
 "installed_version":"0.3.19","target_version":"0.3.19",
 "saved_mode":"privacy","effective_mode":"privacy","mode_source":"managed_config",
 "status":"on_target","reason":"Installed version and digest match the deployment artifact."}
```

### 5.6 Installation confirmation · existing request

`POST /openapi/v1/agents/{agent_uuid}/installation-complete` keeps the existing empty body `{}`. It confirms Agent registration. The collector version is available immediately in the host’s installation receipt.

### 5.7 OTLP Trace ingestion · existing request

`POST /v1/traces` targets the configured antcollector ingest address. For the Codex exporter, resource attributes include `telemetry.sdk.name=cdxhooks`, `telemetry.sdk.version` (the collector build version) and `agentic.collection.mode`. The default resource contract does not guarantee the download's OS, architecture or digest. The gateway authenticates the request, attributes it to a Space and forwards it to signoz-ob, which writes the span and its resource attributes to the telemetry store. To check a run, look up its Trace ID. The proposed internal lookup scopes these run attributes to the authorized Space and Agent UUID. [Collector resource attributes](../../ai-vision/agent-plugins/agentic-otel-common/src/lib.rs) · [Gateway forwarding](../../antcollector/conf/antcollectorsignoz/gateway.yaml) · [Trace storage mapping](https://github.com/ob-labs/signoz/blob/046e393b4f08672448faf9a14b95ee937afbca8b/pkg/ingest/mapper.go#L313)

## 6. Acceptance criteria

| Scenario | Expected result |
|---|---|
| Deployment always offers 0.3.19, latest run used 0.3.17 | A fresh browser shows a notice on first visit. The popover labels the run and target separately. The request performs no notice-related business writes. |
| A fresh browser sees a matching, newer or unknown run version | No initial badge. A missing observation is null. An absent Trace gives no conclusion about the host installation. |
| A single Mac upgrades after the notice was shown | Before another Trace, the CLI returns `on_target` and the card can still report the earlier run. After a matching Trace and refresh, both values are 0.3.19. The original browser retains the badge until dismissal. A fresh browser first opened now shows no badge. |
| Two Agents in one Space or several machines sharing an Agent | Evaluate distinct UUIDs and store their display states independently. One old Agent cannot trigger a fresh notice for an up-to-date Agent. Verify cross-Space isolation. For a shared identity describe only its latest run. |
| Late spans, missing or conflicting evidence, telemetry timeout | A late old span cannot replace a newer run. A missing version on the latest run or conflicting evidence yields unknown. Check bounded query count, list latency and timeout degradation without loading Trace bodies. |
| Dismissal, rebuild, next target and rollback | Verify keyboard access, copy feedback, Escape, outside click and storage fallback. Dismiss 0.3.19 and reload. A rebuild at that version preserves dismissal. Evaluate 0.3.20 independently. A rollback or unverifiable target hides the obsolete badge. |
| A shared release contains a Windows-only fix | The card uses release versions. With verified guidance, affected Windows and unaffected Mac fixtures can yield `recommended` and `unaffected`. A same-version digest conflict yields `unknown`. Exercise required and missing rules, mode overrides, portable packages and older installers. Record fixture results separately from actual Windows artifact delivery. |
| Release boundary | Check numeric ordering across 0.3.9 and 0.3.10. The existing CI merge rejects Windows 0.3.19 and Mac 0.3.18 fragments for the same collector. |

The prototype screenshots and recording in the PR illustrate the earlier card interaction using synthetic release data. The proposed first-display condition, query, revised popover and lifecycle require implementation evidence.

## 7. Follow-up and maintainer review

**Should the first notice require evidence that this Agent ran an older collector?** An Agent with no attributable Trace would receive no initial notice, even when a verified collector is available. Previous review confirmed that a notice already shown may be dismissed manually and survives a local upgrade before and after the next Trace. This draft asks maintainers to review the first-display condition separately. [Lifecycle discussion](https://github.com/antgroup/ai-vision/pull/172#issuecomment-7385925927)

**Is the shared collector release version sufficient for discovery?** CI requires a collector's platform and architecture fragments to share one version. The host check resolves platform, architecture, digest and guidance for applicability. Independently versioned platform releases would require revisiting the manifest, installer resolution and notice identity together.

For each additional collector or platform, verify SDK identification, version attributes, Agent attribution, the local adapter and end-to-end behavior. Installation-specific version reporting, heartbeats and cross-device synchronization of notice state are follow-ups. [Phase 1 scope discussion](https://github.com/antgroup/ai-vision/pull/172#issuecomment-7347113801)
