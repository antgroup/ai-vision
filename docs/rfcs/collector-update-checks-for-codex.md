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

When a deployment starts offering a newer collector, the connected Agent card shows a notice. Users can open it, see what changed and copy a command to check their own machine. The deployment remembers the artifacts it has served. Each host already keeps a receipt for the collector it installed, so users can check a completed upgrade before their next Trace.

## 1. Problem and scope

Suppose a deployment moves from Codex collector 0.3.18 to 0.3.19 while a user's Mac still has 0.3.17.

| User question | Phase 1 answer | Evidence |
|---|---|---|
| What changed on this deployment? | The card shows **0.3.18 → 0.3.19**. | Two verified observations of artifacts for the same deployment target. |
| Does my Mac need this release? | The local command checks **0.3.17 against 0.3.19** and explains the result. | Installed file, local configuration and release rules from the selected deployment. |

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

    CI->>CI: Build the .19 artifact and package verified release rules
    Note over CI,BE: The deployment adopts this release after previously verifying .18
    U->>FE: Open /access (My Agent channels)
    FE->>BE: GET /api/v2/spaces/{space_id}/agents
    BE->>DB: Read Space Agents and the Codex deployment baseline
    BE->>BE: Verify the version and digest of the served artifact
    BE->>DB: Record .18 to .19 for darwin/arm64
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
    BE-->>CLI: Return the target version, downloads, digests and support files
    opt Rules are listed and an older installation needs checking
        CLI->>BE: GET /api/public/onboarding/support/collector-update-rules.json
        BE-->>CLI: Return release rules
    end
    CLI->>CLI: Verify the receipt, file, architecture and effective mode
    CLI-->>U: Report the result and reason
```

### Where the installed version lives after an upgrade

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
    Note over FE,U: The card keeps the notice before and after the next Trace
    U->>FE: Dismiss notice
    FE->>FE: Remember dismissal of Codex .19 in this browser
```

An idle host can check its receipt immediately. A Trace can only establish which version ran when the Trace was produced. Periodic heartbeats would add background traffic and require a durable installation identity. [Reviewed single-Mac scenario](https://github.com/antgroup/ai-vision/pull/172#issuecomment-7385925927)

## 3. Component changes

| Component | Change | Reason |
|---|---|---|
| CI and release | Accept optional rules by collector, version, OS and architecture. Bind the rules to the target artifact's digest, merge them and ship the rules file with the deployment. | Release authors know which older versions and modes a fix affects. |
| Backend | Reuse artifact lookup, verify the served bytes and remember the latest reliable forward transition per target. Attach transitions while assembling connected Agent cards. Keep the Agent list usable if verification fails. | Deployments adopt releases independently. A source deployment can replace mounted artifacts while the backend is running. |
| Frontend | Read the existing list response. Provide a localized badge, popover, copy action and version-specific dismissal with pointer and keyboard support. | Users can act directly from the card. |
| CLI and installer | Add `aiv agent check-update <plugin_key>`. Reuse profile resolution, installation-directory selection and installer delegation from `aiv agent status`. The first adapter verifies the Codex Mac binary and effective collection mode. | Local verification detects damaged or replaced files even when the receipt is intact. |

| Card action | Behavior |
|---|---|
| Open the channel | Show **“This deployment offers a newer collector” / “采集器有新版本”** beside **Connected** for a visible verified transition. Localize with `react-i18next`. |
| Click, or focus and press Enter or Space | Open the popover. Show the version change and “Run this command on the machine where Codex is installed to check whether you need to upgrade.” |
| Inspect several targets | Show only the versions if all visible targets share one pair. If Mac moved .18 → .20 and Linux moved .19 → .20, group by pair and label each with OS and architecture. Omit targets that have only a baseline. |
| Copy command | Copy the complete command, show **Copied** on success and keep the notice. |
| Press Escape or click outside | Close the popover. The user can reopen it. |
| Dismiss notice | Record the signed-in user, Space, plugin key and offered version in this browser's origin-scoped `localStorage`. Dismissing .19 survives a reload. Offering .20 shows a new notice. Use page-session memory when storage is unavailable. |

## 4. Database changes

**DDL: none. Migration-time DML: none.** Use a dedicated row per collector in the existing `aivision_platform_config` table. Its unique `platform_code` identifies the row and its `config` JSON holds the targets. Create the row on demand with a descriptive platform name. [PlatformConfig](../../ai-vision/aivision-py-be/apps/core/models/platform.py)

Example record excerpt (digest abbreviated):

```json
{
  "platform_code": "collector-update:codex",
  "config": {
    "targets": {
      "darwin/arm64": {
        "previous_version": "0.3.18",
        "current_version": "0.3.19",
        "current_sha256": "<verified artifact digest>"
      }
    }
  }
}
```

| Observation | Runtime DML | Result |
|---|---|---|
| First verified target, already at .19 | Create or update the collector row with the current version and digest and a null previous version. | Baseline only. |
| .18 advances to .19 | Update that target with both versions and the new digest. | Show .18 → .19. |
| Same version and digest, including restarts or repeated reads | Preserve the row without a redundant write. | Preserve the existing transition or baseline. |
| .19 advances to .20 | Replace the pair with the two most recent verified versions. | Show .19 → .20. |
| Rollback, or verified rebuild at the same version with a different digest | Reset the baseline and clear the previous version. | Clear the old transition. |
| Known target disappears, is unreadable or fails verification | Remove that target from the JSON and preserve the others. | The next verified observation establishes a fresh baseline. |
| Browser dismisses the notice or its network request fails | No server-side DML attributable to that client action. | Preserve deployment history. |

Coordinate updates in a transaction per collector. Use the unique key for concurrent first creation, lock the row before reconciling and preserve updates to other targets. Reread the live manifest and retry if it changes during verification. The Agent list derives the display metadata at response time. The database holds one deployment observation per target, shared across Spaces. The host keeps its installed version locally. [Source deployment mount](../../aivision-cli/blueprints/aivision-source.yaml)

## 5. Interface changes

Phase 1 uses existing HTTP routes and catalog fields. The public contracts added here are a reserved Agent-list display key, a downloadable rules file and a read-only CLI command.

| Interface | Phase 1 contract |
|---|---|
| `GET /api/v2/spaces/{space_id}/agents` | Generate `metadata.collector_update.targets[]` for connected cards with verified forward transitions. Each target has `platform`, `arch`, `from` and `to`. Strip any caller-supplied value for this reserved key before generating the response, including when there is no transition. Preserve other Agent metadata. |
| `GET /api/public/onboarding/catalog.json` | Use the existing agent version, downloads and `support_files`. When rules are packaged, list the file using the existing name, URL and SHA-256 fields. |
| `GET /api/public/onboarding/support/collector-update-rules.json` | Add the JSON file to the existing support-file allowlist and package it for source and native deployments. The installer verifies it against the catalog digest. |
| `GET /api/public/onboarding/scripts/connect?platform=darwin&arch=arm64` | Reuse installer selection. New source and native installers accept `--check-update --format json`. An older installer that rejects the flag yields `unknown` with a reason. Native-only clients retain their native bundle requirement. |
| `aiv agent check-update <plugin_key>` | Accept `--profile`, `--config-dir`, `--python` (source installer) and `--format text\|json` (default text). Read the host and selected deployment without installing software, issuing credentials or sending telemetry. |
| `POST /openapi/v1/agents/{agent_uuid}/installation-complete` | Use the existing installation confirmation with its empty request body. |

[Catalog and support-file lookup](../../ai-vision/aivision-py-be/apps/core/services/plugin_artifacts.py) · [Support-file handler](../../ai-vision/aivision-py-be/apps/core/views/onboarding.py) · [CLI installer selection](../../aivision-cli/internal/cli/connect.go)

**Agent list response excerpt**

```json
{
  "metadata": {
    "collector_update": {
      "targets": [{"platform": "darwin", "arch": "arm64", "from": "0.3.18", "to": "0.3.19"}]
    }
  }
}
```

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

**Local check.** Verify the saved deployment and Space, the actual file and receipt digest, and the binary architecture for the selected target. On macOS ARM64 check the Mach-O CPU type. For a new Codex session use `AIVISION_COLLECTION_MODE`, then `CDXHOOKS_COLLECTION_MODE`, then the saved mode (default `full`). Existing sessions can retain their pinned mode. [CLI status](../../aivision-cli/internal/cli/agent.go) · [Codex hook launcher](../../ai-vision/agent-plugins/scripts/hook_runtime.py)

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

## 6. Acceptance criteria

| Scenario | Expected result |
|---|---|
| Single managed Mac | With a verified .18 baseline, deploying .19 shows a notice. After the Mac upgrades, the CLI immediately reports `on_target`. The notice remains before and after the next Trace. |
| Dismissal lifecycle | Copy, Escape and outside clicks keep the badge. Dismissing .19 hides it across reloads. Deploying .20 shows a new badge. Verify keyboard access and isolation by user, Space and collector. |
| First deployment and multiple targets | A first observation of .19 establishes a baseline. If only Mac advances, only its transition contributes to the card. Use fixtures for two plugin keys and two targets to check matching, grouping and the generated commands. |
| Reliable deployment state | Exercise consecutive upgrades, restart, rollback, same-version rebuild, a missing target returning, and a live-mounted source replacement without restart. Concurrent reconciliation preserves other target entries. |
| Local applicability | With the sample rule, .18 in privacy mode yields `recommended` and .18 in full mode yields `unaffected`. Check mandatory rules, environment overrides, wrong architecture and digest mismatches. |
| Compatibility, offline use and cost | Old clients can read the catalog. Without rules a matching installation yields `on_target` and an older installation yields `unknown`. An update-check failure leaves the Agent list usable. Measure list latency, digest verification time and lock waits for representative artifacts and concurrent reads. |

The PR description includes prototype screenshots and a recording using synthetic release data. They illustrate the card interaction. The prototype uses an earlier interface. Database reuse, response-time Agent metadata and rules-file distribution require separate implementation evidence.

## 7. Follow-up

Additional collectors and platforms can reuse the release format, Agent card and CLI entry point. Each supported target needs a local adapter and end-to-end evidence.

Installation-specific reporting, heartbeats and automatic dismissal using installation or Trace evidence are separate follow-ups. In Phase 1 the local command answers which version this machine has installed. [Scope discussion](https://github.com/antgroup/ai-vision/pull/172#issuecomment-7347113801)
