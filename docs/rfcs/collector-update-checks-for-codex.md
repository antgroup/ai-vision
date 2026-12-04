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

When a deployment starts offering a newer collector, the connected Agent card shows a notice. Users can open it, see what changed and copy a command to check their own machine. The deployment remembers each collector’s release version. Each host already keeps a receipt for the collector it installed, so users can check a completed upgrade before their next Trace.

## 1. Problem and scope

Suppose a deployment moves from Codex collector 0.3.18 to 0.3.19 while a user's Mac still has 0.3.17.

| User question | Phase 1 answer | Evidence |
|---|---|---|
| What changed on this deployment? | The card shows **0.3.18 → 0.3.19**. | Two verified release versions for the same deployment and plugin key. |
| Does my Mac need this release? | The local command checks **0.3.17 against 0.3.19** and explains the result. | Installed file, local configuration and release rules from the selected deployment. |
| Which collector ran for a particular task? | Read the collector version carried by that Trace. | Resource attributes persisted when the spans were ingested. |

Each collector manifest has one top-level `version` and a list of platform downloads. CI rejects fragments for the same plugin key when their versions differ. Phase 1 therefore compares the release version per collector. For example, a unified .19 release may contain a Windows-only fix. Every connected Codex card can announce .19, while a release rule can recommend it specifically to affected Windows installations. [Manifest merge](../../ai-vision/agent-plugins/scripts/merge_plugin_dist.py) · [Catalog reader](../../ai-vision/aivision-py-be/apps/core/services/plugin_artifacts.py)

Several installations can share a Space. Each machine may therefore get a different result from the same card. Release metadata, backend state, card behavior and the CLI entry point apply to AI Vision-managed collectors by plugin key. **Codex on macOS ARM64 is the first end-to-end acceptance target.** The version in this example belongs to the `cdxhooks` collector. The Codex host and the `aiv` CLI have their own versions. [Version guide](../version-info.md)

## 2. Design overview

### From a release to a card notice

A deployment must actually serve the new artifact and have a verified earlier baseline to show a transition. The Agent page reuses its Space Agent list request. Reconcile each relevant collector once per request, even if multiple cards refer to it. [Agent list](../../ai-vision/aivision-py-be/apps/core/views/v2_space.py) · [Agent page](../../ai-vision/vfe/src/pages/AgentsPage.tsx)

```mermaid
sequenceDiagram
    participant CI as CI
    participant BE as Backend
    participant FE as Frontend
    participant DB as Database
    actor U as User
    participant CLI as CLI

    CI->>CI: Package one Codex release .19 across platform downloads
    Note over CI,BE: The deployment adopts this release after previously verifying .18
    U->>FE: Open /access (My Agent channels)
    FE->>BE: GET /api/v2/spaces/{space_id}/agents
    BE->>DB: Read Space Agents and the Codex deployment baseline
    BE->>BE: Verify the served release has a matching artifact
    BE->>DB: Record the Codex release change from .18 to .19
    BE-->>FE: Return the transition in the card's metadata.collector_update
    FE-->>U: Show the update notice beside Connected
```

### From a notice to a local decision

The command uses only the selected deployment, including in offline environments. When an older installation needs a rule lookup, the installer retrieves the optional JSON file listed in the existing catalog's `support_files` array.

```mermaid
sequenceDiagram
    participant CI as CI
    participant BE as Backend
    participant FE as Frontend
    participant DB as Database
    actor U as User
    participant CLI as CLI

    U->>FE: Open the notice and copy the check command
    FE-->>U: Show .18 to .19 and the command
    U->>CLI: aiv agent check-update codex
    CLI->>BE: GET /api/public/onboarding/scripts/connect?platform=darwin&arch=arm64
    BE-->>CLI: Return the installer for this host
    CLI->>BE: GET /api/public/onboarding/catalog.json
    BE-->>CLI: Return the collector version, platform downloads and support files
    CLI->>CLI: Select the darwin/arm64 download and verify the installed file
    opt Rules are listed and an older installation needs checking
        CLI->>BE: GET /api/public/onboarding/support/collector-update-rules.json
        BE-->>CLI: Return release rules
    end
    CLI->>CLI: Verify the receipt, file, architecture and effective mode
    CLI-->>U: Report the result and reason
```

### After an upgrade: local state and Trace ingestion

The existing installer writes the version, digest and installed path to the local receipt, then confirms installation. Phase 1 uses that same flow. The example abbreviates the repeated installer download. [Managed installer](../../ai-vision/agent-plugins/scripts/connect) · [Installation confirmation](../../ai-vision/aivision-py-be/apps/core/views/ingest_tokens.py)

```mermaid
sequenceDiagram
    participant CI as CI
    participant BE as Backend
    participant FE as Frontend
    participant DB as Database
    actor U as User
    participant CLI as CLI

    U->>CLI: Upgrade the managed Codex collector on the Mac
    CLI->>CLI: Write .19, SHA-256 and installed path to installation.json
    CLI->>BE: POST /openapi/v1/agents/{agent_uuid}/installation-complete
    Note over CLI,BE: Existing empty request body
    BE-->>CLI: Confirm the Agent is connected
    U->>CLI: Run aiv agent check-update codex again
    CLI->>BE: GET /api/public/onboarding/catalog.json
    BE-->>CLI: Return .19 and its digest
    CLI-->>U: The local file matches, report on_target
    opt A later Codex session successfully exports spans
        CLI->>BE: cdxhooks POST /v1/traces to antcollector
        BE->>BE: antcollector authorizes and forwards POST /v1/traces to signoz-ob
        BE->>DB: Telemetry store writes spans and their resource_attributes
    end
    U->>FE: Refresh /access
    FE->>BE: GET /api/v2/spaces/{space_id}/agents
    BE->>DB: Read Agent and collector baseline from the application database
    BE-->>FE: Return the same Codex .18 to .19 notice
    U->>FE: Dismiss notice
    FE->>FE: Remember dismissal of Codex .19 in this browser
```

An idle host can check its receipt immediately. A Trace can only establish which version ran when the Trace was produced. Periodic heartbeats would add background traffic and require a durable installation identity. [Reviewed single-Mac scenario](https://github.com/antgroup/ai-vision/pull/172#issuecomment-7385925927)

## 3. Component changes

### 3.1 CI and release

CI builds the platform and architecture downloads for each collector, then merges and verifies them under its shared stable release version. An optional release rule binds the target download's OS, architecture and SHA-256 to affected earlier versions, collection modes, urgency and a reason. Ship these rules in the support file described in section 5. A platform-specific fix can use the normal shared release version. [Release workflow](../../.github/workflows/release-plugins.yml)

### 3.2 Backend

When assembling a Space Agent list, reconcile each relevant plugin key once. Read the deployment’s release manifest and verify at least one available download against its digest before recording the stable version. Verification establishes that the deployment serves the release. A forward change in the version generates the notice. Other platforms may be temporarily unavailable. When the release cannot be verified, omit its notice for that response and keep the list usable. Section 4 distinguishes a confirmed removal from a failed observation.

### 3.3 Frontend

Show **“This deployment offers a newer collector” / “采集器有新版本”** beside **Connected**. Every browser uses the same release pair for that collector. A click, Enter or Space opens a popover with **Collector version: 0.3.18 → 0.3.19** and the hint “Run this command on the machine where Codex is installed to check whether you need to upgrade.” Use `react-i18next` for the notice and its actions.

**Copy command** copies `aiv agent check-update codex` and shows **Copied** on success. Escape and outside clicks close the popover. Only **Dismiss notice** hides the badge. Store dismissal in origin-scoped `localStorage`, keyed by user, Space, plugin key and offered version. Reloading keeps .19 hidden and offering .20 shows a new badge. Use page-session memory if storage is unavailable.

### 3.4 CLI, installer and hook

The CLI resolves the deployment, Space and directory using the status command’s existing logic. The installer selects a download for the local platform and architecture, or the declared `all/all` package for a portable collector. It verifies the receipt against the actual installed file and checks the artifact and rules for that target. A same-version digest conflict yields `unknown`. Host platform selection matters even when all downloads carry the same collector version.

During a later session the hook records the running collector version in telemetry. A user can check a newly upgraded, idle machine before any such session runs.

## 4. Database changes

**DDL: none. Migration-time DML: none.** Use one dedicated row per collector in `aivision_platform_config`, for example `platform_code = "collector-update:codex"`. The proposed `config` value is:

```json
{"previous_version": "0.3.18", "current_version": "0.3.19"}
```

| Deployment observation | Runtime DML and card behavior |
|---|---|
| First verified release is .19 | Create a baseline with a null previous version. Omit the notice. |
| Higher stable version, including consecutive advances | Update the pair to the two most recent verified releases. Compare numeric SemVer components: 0.3.10 follows 0.3.9. |
| Same release, including restart, added platform or rebuilt file | Preserve the pair without another write. Existing dismissals of this version still apply. |
| Rollback from .19 to .18 | Replace the baseline with .18 and clear the previous version. |
| Entire collector confirmed removed from the deployment catalog | Clear its comparable baseline. Its next verified release establishes a fresh baseline. |
| Read error or some downloads unavailable | Keep the last reliable record. If another download verifies the declared release, apply the ordinary version comparison. If none verifies, omit the notice for this response. |

Use the unique plugin-specific `platform_code` for concurrent first creation. Serialize reconciliation per collector in a transaction and reread the manifest under the lock. Retry if it changes during verification. A successful catalog enumeration can confirm removal. A missing or unreadable download alone cannot. This handles live source mounts as well as restarts. [PlatformConfig](../../ai-vision/aivision-py-be/apps/core/models/platform.py) · [Source deployment](../../aivision-cli/blueprints/aivision-source.yaml)

The Agent list generates its reserved display key while serializing the response. Persistent Agent metadata and its database column comment require no change. Separately, the existing telemetry pipeline writes resource attributes with each span. That write provides evidence of a past run and has no effect on the collector baseline.

## 5. Interface changes

Phase 1 reuses the HTTP routes below. The Agent list exposes one release pair per collector. The local check uses the catalog's existing release and download fields.

### 5.1 Space Agent list · extended response

`GET /api/v2/spaces/{space_id}/agents`. For a connected Agent with a verified forward transition, generate `metadata.collector_update` at response time. Strip any caller-supplied value of that key, even if there is no transition to publish. Preserve other Agent metadata. Example:

```json
{"metadata": {"collector_update": {"from": "0.3.18", "to": "0.3.19"}}}
```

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

`POST /v1/traces` targets the configured antcollector ingest address. For the Codex exporter, resource attributes include `telemetry.sdk.name=cdxhooks`, `telemetry.sdk.version` (the collector build version) and `agentic.collection.mode`. The default resource contract does not guarantee the download's OS, architecture or digest. The gateway authenticates the request, attributes it to a Space and forwards it to signoz-ob, which writes the span and its resource attributes to the telemetry store. To check a run, look up its Trace ID. Card reconciliation uses the deployment's manifest and business database. [Collector resource attributes](../../ai-vision/agent-plugins/agentic-otel-common/src/lib.rs) · [Gateway forwarding](../../antcollector/conf/antcollectorsignoz/gateway.yaml) · [Trace storage mapping](https://github.com/ob-labs/signoz/blob/046e393b4f08672448faf9a14b95ee937afbca8b/pkg/ingest/mapper.go#L313)

## 6. Acceptance criteria

| Scenario | Expected result |
|---|---|
| Shared release and single Mac | Advance all four Codex downloads from .18 to .19. The card shows one pair. Upgrade the Mac and check it before its next Trace: the CLI returns `on_target`. After a new Trace is ingested, verify its collector version by Trace ID. The badge survives both checks. |
| Same-version additions and rebuilds | Add a platform or rebuild a download at .19. A visible .18 → .19 notice is preserved and a dismissed .19 stays hidden. A verified same-version file match yields `on_target` locally. A digest conflict yields `unknown` with a reason. |
| Different local impact | Use Windows and Mac fixtures for a shared .19 release with a Windows-only fix. With valid matching target guidance, the affected Windows fixture yields `recommended` and the unaffected Mac fixture yields `unaffected`. Record Windows fixture coverage separately from actual release delivery. Also test mode overrides, required rules and portable packages. |
| Release boundary | Feed Windows .19 and Mac .18 fragments for the same collector to the existing merge step. Expect a version mismatch rejection. |
| Baselines and reliability | Exercise first observation, semantic ordering, consecutive advances, rollback, restart, confirmed removal and return, partial availability, transient failure, concurrent reads and live source replacement. Check two plugin keys for isolation. Measure list latency, verification time and lock waits. |
| Dismissal and compatibility | Copy, Escape and outside clicks preserve the notice. Dismiss .19, reload, and confirm .20 reappears. Check keyboard access and isolation by user, Space and collector. Old clients can still consume the catalog. A verified match needs no guidance. For older installations without guidance or an unsupported installer, return `unknown`. |

The PR description includes prototype screenshots and a recording using synthetic release data. They illustrate the card interaction. The prototype uses an earlier interface. Database reuse, response-time Agent metadata and rules-file distribution require separate implementation evidence.

## 7. Follow-up and maintainer review

Additional collectors and platforms can reuse the release format, Agent card and CLI entry point. Each supported target needs a local adapter and end-to-end evidence.

Installation-specific reporting, heartbeats and automatic dismissal using installation or Trace evidence are separate follow-ups. In Phase 1 the local command answers which version this machine has installed. [Scope discussion](https://github.com/antgroup/ai-vision/pull/172#issuecomment-7347113801)

**Review question — Is the collector release version the right boundary for Phase 1 notices?**

Phase 1 compares the release `version` of each collector across verified observations of the same deployment. The current release pipeline requires all platform and architecture fragments for a collector to share one version. Under this contract, adding or rebuilding a platform artifact at the same version does not generate another card notice. The local check still selects and verifies the artifact for the host platform and architecture.

Is this behavior sufficient for Phase 1? If independently versioned platform releases are planned, such as Windows on 0.3.19 while macOS remains on 0.3.18, the release manifest, installer version resolution and notice identity will need to be reviewed together.
