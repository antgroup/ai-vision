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

## What users need to know

Several Codex installations can share a Space. When the deployment offers a newer collector, the connected Agent card should tell everyone who uses that Space. A read-only command should tell each user whether their own installation needs the update. Phase 1 covers AI Vision-managed Codex on macOS ARM64. Both checks use only the selected deployment, including in offline environments. Collector and platform versions advance independently. [Version guide](../version-info.md)

## Phase 1 · Connected card

Show **“This deployment offers a newer collector”** / **“采集器有新版本”** beside **Connected** when at least one verified transition is visible to this user. Click the badge or focus it and press Enter or Space to open a popover. Show just the previous → current versions when the visible targets share one pair. If pairs differ, group by pair and label each with the affected platforms and architectures. Omit targets without a transition. The browser need not know which machine runs Codex.

The hint reads “Run this command on the machine where Codex is installed to check whether you need to upgrade.” / “在安装 Codex 的机器上运行以下命令，检查是否需要升级。” **Copy command** copies `aiv agent check-update codex` and shows **Copied** on success. Escape or clicking outside closes the popover. Only **Dismiss notice** / **关闭提示** acknowledges the displayed target versions and hides the badge. Save one `localStorage` acknowledgment per signed-in user, Space, collector key and offered version on this origin. Reloading restores it. If browser storage is unavailable, remember dismissal for the page session. No acknowledgment API is needed.

Fetch the catalog independently of the Agent list. A failed fetch or absent transition leaves the connected card usable without a badge. Localize the interaction with `react-i18next`. [PR #172](https://github.com/antgroup/ai-vision/pull/172) shows an interactive prototype using synthetic data. [Agent page](../../ai-vision/vfe/src/pages/AgentsPage.tsx)

## Release and catalog contracts

Release maintainers may supply rules at the proposed path `ai-vision/agent-plugins/update-guidance/<plugin_key>/<version>/<platform>-<arch>.json`. For example, `codex/0.3.19/darwin-arm64.json` could contain:

```json
{"channel":"managed","rules":[{"from":["0.3.18"],"modes":["privacy"],"urgency":"recommended","reason":"Fixes an export issue in privacy mode."}]}
```

`from` lists exact earlier stable versions in SemVer `MAJOR.MINOR.PATCH` form. `modes` lists supported `full` or `privacy` values. Each rule needs a nonempty reason and urgency of `recommended` or `required`. The builder copies this object into the matching `dist/<plugin_key>/latest.json` download as `update_guidance`. Merge preserves target entries. Verification rejects conflicting rules for the same version/mode, malformed rules, target mismatches and incorrect artifact hashes before packaging the merged dist in `aivision-be`. [Release workflow](../../.github/workflows/release-plugins.yml) · [Build, merge and verification scripts](../../ai-vision/agent-plugins/scripts/)

In `GET /api/public/onboarding/catalog.json`, each `data.agents[].downloads[]` entry may add `update_guidance` as above and `update_transition: {"from":"0.3.18","to":"0.3.19"}`. Existing `data.agents[].version` and download `platform`, `arch` and `sha256` identify the offer. Return `Cache-Control: no-cache`. Older clients can ignore both additions. [Catalog view](../../ai-vision/aivision-py-be/apps/core/views/download.py) · [Artifact lookup](../../ai-vision/aivision-py-be/apps/core/services/plugin_artifacts.py)

Example catalog excerpt with optional guidance omitted:

```json
{"data":{"agents":[{"key":"codex","version":"0.3.19","downloads":[{
  "platform":"darwin","arch":"arm64","update_transition":{"from":"0.3.18","to":"0.3.19"}
}]}]}}
```

Persist history in the deployment database under a unique (plugin key, platform, architecture) key. Reconcile on catalog reads so live-mounted source rebuilds take effect without restarting. Serialize reconciliation per plugin in a database transaction with a unique plugin lock row. After acquiring it, reread the manifest, verify served bytes against SHA-256, and retry if the manifest changes during verification. On the first verified observation, store the baseline version and digest. An identical observation preserves the pair. Each forward stable SemVer step replaces it with the immediately preceding and current versions. Rollback or a same-version digest change resets the baseline and clears the pair. A missing, unreadable or unverifiable target breaks continuity. Its next verified observation establishes a fresh baseline. [Source deployment mount](../../aivision-cli/blueprints/aivision-source.yaml)

## Read-only local check

`aiv agent check-update <plugin_key>` accepts `--profile NAME`, `--config-dir DIR`, `--python PATH` (source installer) and `--format text|json` (default text). Reuse the status command’s profile, Space and directory resolution and `fetchConnectScript`. Delegate to the deployment’s Python installer or verified `native-tar-v1` bundle with `--check-update --format json` and the selected agent, base URL, Space, directory and known Agent UUID. Keep inspection in the installer. If an older installer rejects the flag, the CLI returns `unknown` with upgrade guidance. A native-only client retains its native bundle requirement. The check reads local files and the catalog without installing, minting credentials or emitting telemetry. [CLI status](../../aivision-cli/internal/cli/agent.go) · [Installer selection](../../aivision-cli/internal/cli/connect.go) · [Managed installer](../../ai-vision/agent-plugins/scripts/connect)

Verify the saved deployment and Space, hash the binary at `installation.json`’s recorded path, compare the digest with the receipt, and verify that the Mach-O CPU type agrees with the host and catalog target. Report saved mode and the invoking environment’s override. Evaluate rules for a new session in this environment using `AIVISION_COLLECTION_MODE`, then `CDXHOOKS_COLLECTION_MODE`, then saved mode (default `full`). Running sessions can retain a pinned mode. [Hook launcher](../../ai-vision/agent-plugins/scripts/hook_runtime.py)

Example JSON result (unavailable values are null):

```json
{"plugin_key":"codex","platform":"darwin","arch":"arm64",
 "installed_version":"0.3.19","target_version":"0.3.19",
 "saved_mode":"privacy","effective_mode":"privacy","mode_source":"managed_config",
 "status":"on_target","reason":"Installed version and digest match the deployment artifact."}
```

After successful checks, matching version and digest yields `on_target`. For an older verified installation, a matching rule yields its urgency. A valid rule set with no match yields `unaffected`. Missing guidance for an older installation, a newer local version, an unreadable mode, conflicting evidence, an unsupported channel or a failed check yields `unknown` with a reason. Exit 0 for a completed determination (including `required`), 1 for `unknown`, 2 for invalid arguments.

## Phase 1 acceptance

- On an idle managed Mac, advance the catalog from `0.3.18` to `0.3.19`, open the badge by pointer and keyboard, and copy the command. Verify that copying, Escape and outside clicks preserve the badge.
- Upgrade that Mac. The command returns `on_target` at `0.3.19`. The card retains the badge before **and after** the next Trace. Dismiss it, reload, then advance to `0.3.20`. The badge returns with `0.3.19 → 0.3.20`. Verify dismissal is isolated by user and Space.
- Exercise concurrent reads, restart, live rebuild, rollback, partial targets and catalog failure against the transition rules. In one Space, check privacy and full installations against the sample rule. Expect `recommended` and `unaffected`, respectively. Also check required urgency, environment overrides, wrong architecture/digest and older source/native installers.

## Phase 2 · Installation evidence

Defer version reporting through `installation-complete` and automatic clearing based on installation or Trace evidence. Reconnecting can create a fresh installation record, shared SpaceKey callers lack one, and Trace times live in SigNoz. The current confirmation runs inside the installer’s rollback transaction. Phase 2 must establish identity continuity, shared-key attribution and failure handling before consuming reports. Acceptance should verify that an idle host can report its installed version independently of its last Trace, retries and legacy empty requests succeed, reporting failures preserve a working install, and evidence from one host never clears another’s notice. Desktop onboarding, host-managed updates and recovery have separate scope. [Installation grants](../../ai-vision/aivision-py-be/apps/core/views/agent_installation.py) · [Installation confirmation](../../ai-vision/aivision-py-be/apps/core/views/ingest_tokens.py) · [Issue #79](https://github.com/antgroup/ai-vision/issues/79)

## Alternatives and maintainer review

Keeping only **Connected** gives users no release signal. A last-seen Trace can identify a running version but leaves idle hosts unobserved. A heartbeat would cover idle hosts at the cost of background traffic and durable installation identity. The proposed card works while hosts are idle and leaves the machine-specific decision to an explicit check.

Before acceptance, release maintainers should confirm what evidence warrants a `required` rule. Backend maintainers should confirm the cost of verifying live artifacts on catalog reads for their deployment sizes.
