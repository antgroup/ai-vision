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

## Problem and scope

Several installations can share an AI Vision Space. Users need to know when their deployment offers a newer collector and whether the change applies to their own installation. The connected Agent card answers the first question. A read-only command on the machine running the collector answers the second. Both use the selected deployment and work without internet access. Collector and platform versions advance independently. [Version guide](../version-info.md)

Phase 1 defines a common contract for AI Vision-managed collectors. The first end-to-end acceptance target is Codex on macOS ARM64. Another collector can reuse the release format, history, card and CLI entry point. Supporting a new target requires a local adapter that can verify its installation and an end-to-end check on that target.

## Phase 1 changes by component

| Component | Proposed change | Consumer |
|---|---|---|
| Release pipeline | Validate optional update rules and package them alongside the matching download in the merged manifest. | Deployment backend |
| Deployment backend and database | Track verified observations by plugin key, OS and architecture. Reconcile live artifacts on catalog reads. | Catalog endpoint |
| Public catalog | Expose the verified transition and optional release guidance on each download. | Agent page and installer |
| Agent page and card | Match the card to the catalog by plugin key. Pass visible transitions to the card, generate its check command and remember a dismissal for the offered version. | Space user |
| aiv CLI | Resolve the profile and delegate the read-only check. Return a status and a reason in text or JSON. | User or automation on the host |
| Installer and local adapter | Verify the installation, target and effective mode, then apply the release rules. Codex on macOS ARM64 supplies the first adapter. | aiv CLI |

## Connected card

Show **“This deployment offers a newer collector” / “采集器有新版本”** beside **Connected** when the plugin has a verified transition to a version the user has yet to dismiss. Fetch the catalog independently of the Agent list. A failed fetch or missing transition leaves the list usable. Use `react-i18next` for the badge, popover and actions. [Agent page](../../ai-vision/vfe/src/pages/AgentsPage.tsx)

Click the badge, or focus it and press Enter or Space. The popover groups visible downloads by their previous and current versions. With a single pair, show only the versions. For example, if macOS ARM64 moves from 0.3.18 to 0.3.19 and Linux has only a baseline, show **0.3.18 → 0.3.19**. If macOS moves from 0.3.18 to 0.3.20 and Linux ARM64 from 0.3.19 to 0.3.20, show both pairs with their platform and architecture labels. The browser does not need to identify the user's collector host.

For Codex, the hint reads “Run this command on the machine where Codex is installed to check whether you need to upgrade.” **Copy command** copies `aiv agent check-update codex` and shows **Copied** on success. Escape or an outside click closes the popover and keeps the badge. **Dismiss notice / 关闭提示** hides the displayed target version on this browser. Store the acknowledgment in `localStorage` under the current origin, signed-in user, Space, plugin key and offered version. Reload restores it. Fall back to page-session memory when storage is unavailable. A new target version gets a new notice. Dismissal requires no server call.

## Release rules and catalog API

The existing public endpoint `GET /api/public/onboarding/catalog.json` lists the selected deployment's collector downloads and installer support files. The installer and connection details page already read it. Each agent has a key and release version, and each download identifies a platform, architecture, URL and SHA-256. Phase 1 adds two optional fields to `data.agents[].downloads[]`. The release pipeline supplies `update_guidance`. The backend derives `update_transition` from this deployment's observations. Return `Cache-Control: no-cache` so clients revalidate. Older clients can ignore the additions. [Catalog view](../../ai-vision/aivision-py-be/apps/core/views/download.py) · [Artifact lookup](../../ai-vision/aivision-py-be/apps/core/services/plugin_artifacts.py) · [Connection details](../../ai-vision/vfe/src/pages/onboarding/ApplicationConnectionDetails.tsx)

Example excerpt for one download, showing the proposed fields:

```json
{
  "platform": "darwin", "arch": "arm64",
  "update_transition": {"from": "0.3.18", "to": "0.3.19"},
  "update_guidance": {
    "channel": "managed",
    "rules": [{"from": ["0.3.18"], "modes": ["privacy"], "urgency": "recommended", "reason": "Fixes an export issue in privacy mode."}]
  }
}
```

A release author may supply the guidance object at `ai-vision/agent-plugins/update-guidance/<plugin_key>/<version>/<platform>-<arch>.json`. Each rule lists exact earlier stable SemVer versions, applicable collection modes supported by the target, urgency (`recommended` or `required`) and a nonempty reason. The release author must explicitly mark a mandatory update and explain why it applies. The builder copies guidance into the matching download in `dist/<plugin_key>/latest.json`. Merge preserves the target entries. Verification rejects malformed or conflicting rules, target mismatches and incorrect digests before the merged dist is packaged in `aivision-be`. [Release workflow](../../.github/workflows/release-plugins.yml) · [Build, merge and verification scripts](../../ai-vision/agent-plugins/scripts/)

## Deployment history

Store one history row per (plugin key, platform, architecture) in the deployment database. During catalog reads, reconcile the targets against the live manifest, including previously known targets now missing. Serialize reconciliation per plugin in a transaction using a unique plugin lock row. Reread the manifest after taking the lock, verify the served bytes against their SHA-256, and retry if the manifest changes during verification. This also covers source deployments that mount rebuilt artifacts without restarting the backend. [Source deployment](../../aivision-cli/blueprints/aivision-source.yaml)

| Catalog observation for one target | History and visible transition |
|---|---|
| First verified observation | Save the version and digest as the baseline. No transition yet. |
| Identical version and digest, including a restart or concurrent read | Preserve the previous result. |
| Higher stable version | Keep the immediately preceding verified version and the new one. After .18 → .19 → .20 the pair is .19 → .20. |
| Rollback, or same version with a different verified digest | Replace the baseline and clear the transition. |
| Target missing, unreadable or unverifiable | Clear the transition and break continuity. Its next verified observation establishes a fresh baseline. |

## Read-only local check

`aiv agent check-update <plugin_key>` accepts `--profile NAME`, `--config-dir DIR`, `--python PATH` (source installer) and `--format text|json` (default text). Reuse the profile, Space and directory resolution of `aiv agent status`. Use the existing installer selection and delegate to the deployment's Python script or verified `native-tar-v1` bundle with `--check-update --format json`, the selected agent, base URL, Space, directory and known Agent UUID. A native-only client keeps its native bundle requirement. If an older installer rejects the flag, return `unknown` with guidance. The command reads local files and the catalog without installing software, issuing credentials or sending telemetry. [CLI status](../../aivision-cli/internal/cli/agent.go) · [Installer selection](../../aivision-cli/internal/cli/connect.go) · [Managed installer](../../ai-vision/agent-plugins/scripts/connect)

The adapter verifies the saved deployment and Space, installed artifact and effective collection mode. For Codex on macOS ARM64, hash the binary at the path in `installation.json`, compare it with the receipt digest and check the Mach-O CPU type against the host and catalog target. Report the saved mode and any environment override. For a new session, apply `AIVISION_COLLECTION_MODE`, then `CDXHOOKS_COLLECTION_MODE`, then the saved mode (default `full`). An existing session can retain its pinned mode. Other adapters must verify the artifact format and settings their collector actually uses. [Codex hook launcher](../../ai-vision/agent-plugins/scripts/hook_runtime.py)

Example result (unavailable fields are null):

```json
{"plugin_key":"codex","platform":"darwin","arch":"arm64",
 "installed_version":"0.3.19","target_version":"0.3.19",
 "saved_mode":"privacy","effective_mode":"privacy","mode_source":"managed_config",
 "status":"on_target","reason":"Installed version and digest match the deployment artifact."}
```

| Evidence | CLI result |
|---|---|
| Verified version and digest match the deployment target | `on_target` |
| Verified older installation matches a release rule | `recommended` or `required`, with the rule's reason |
| Verified older installation and valid applicable guidance, with no matching rule | `unaffected` |
| Missing guidance for an older installation, newer local version, unknown mode, conflicting evidence, unsupported adapter or channel, or failed check | `unknown`, with the cause |

Exit 0 for a completed determination (including `required`), 1 for `unknown` and 2 for invalid arguments.

## Phase 1 acceptance

1. **Managed Mac.** On an idle macOS ARM64 host, advance the deployment from 0.3.18 to 0.3.19. Open the badge by pointer and keyboard. Copying, Escape and outside clicks preserve the badge. Upgrade the host and verify that the CLI reports `on_target`. The badge remains before and after the next Trace. Dismiss it and reload. It stays hidden until 0.3.20 is offered, when it shows 0.3.19 → 0.3.20.
2. **Shared contract.** With fixtures for two plugin keys and two OS/architecture targets, verify grouping, omitted targets, the command for each card and dismissal isolation by user, Space and collector. Exercise each history-table row, concurrent reads and source-mode hot replacement. Measure catalog latency and verification cost on representative artifacts with repeated and concurrent reads. A failed catalog fetch must leave the Agent list usable.
3. **Local applicability and compatibility.** In the same Space, check privacy and full installations against the sample rule. Expect `recommended` and `unaffected`, respectively. Check mandatory rules, environment overrides, wrong architecture or digest, missing guidance, and older source and native installers. Record end-to-end coverage separately for each additional supported target.

## Phase 2 follow-up

Defer version reporting through `installation-complete` and automatic dismissal based on installation or Trace evidence. Reconnecting can create a new installation record, shared SpaceKey callers lack one, and Trace times live in SigNoz. Installation confirmation runs inside the installer's rollback transaction. Phase 2 must define identity across reinstalls, attribution with shared keys and failure handling. Its validation should cover idle hosts, retries, legacy empty requests, preserving a working install on reporting failure and keeping one host's evidence separate from another's. Desktop-only onboarding, host-managed updates and recovery have separate scope. [Installation grants](../../ai-vision/aivision-py-be/apps/core/views/agent_installation.py) · [Installation confirmation](../../ai-vision/aivision-py-be/apps/core/views/ingest_tokens.py) · [Discussion #79](https://github.com/antgroup/ai-vision/issues/79)

## Alternatives and tradeoffs

Keeping only **Connected** leaves users without an update signal. The most recent Trace provides evidence of the version that ran, but an idle host may have upgraded since then. A heartbeat could cover idle hosts at the cost of background traffic and durable installation identity. A deployment notice reaches users while their collectors are idle. A local check can give a machine-specific answer immediately after installation. Browser-local dismissal keeps Phase 1 simple, at the cost of acknowledging the same version again in a different browser.
