---
rfc: null
title: "Single-command upgrades for managed Docker and Compose deployments"
kind: feature
status: draft
implementation_status: not_started
created: "2026-12-11"
decision_record: null
---

# Single-command upgrades for managed Docker and Compose deployments

This proposal covers **Phase 1** of the upgrade simplification track coordinated in [#292](https://github.com/antgroup/ai-vision/issues/292): introducing `aiv upgrade` for managed Docker and CLI-managed Compose deployments starting from released `v0.7.1`, together with an additive update to Web `/about`. Automatic pre-upgrade backup/restore (Phase 2) and Personal All-in-One OCI / `/data` in-place upgrades (Phase 3) will be proposed in separate RFC documents linked from [#292](https://github.com/antgroup/ai-vision/issues/292).

Maintainers assign the RFC number and record any acceptance decision separately. Nothing described here is implemented yet. Every check in [Validation and implementation scope](#validation-and-implementation-scope) is planned, not executed.

## Problem and goals

### Current state

Upgrading an existing Docker-based AI Vision deployment (default Go Docker runtime or CLI-managed Compose) preserves persistent data at the storage and container lifecycle layers, but the operator workflow remains fragmented and error-prone:

1. **Multi-step manual orchestration.** `aiv release` currently implements only `aiv release prepare` ([release.go](../../aivision-cli/internal/cli/release.go)), which downloads and verifies a release kit and writes a six-key `upgrade.vars.yaml`. Operators still perform six manual steps: take a recoverable backup, run `aiv release prepare`, open `/about` and run a copied shell/Python preflight + `gauge` + `cast` block while entering `AIV_WORKDIR` and `AIV_NAMESPACE`, run a separate `curl` + `jq` version verification block, run `install-prepared-cli.sh` with the permanent `aiv` path, and re-verify `PATH` in a fresh terminal.
2. **Upgrade safety checks live inside the React frontend.** Over 1,000 lines of Python and Bash preflight, blueprint retention, and verification scripts are maintained as template literals inside [upgradePreflight.ts](../../ai-vision/vfe/src/pages/about/upgradePreflight.ts), [upgradeInputs.ts](../../ai-vision/vfe/src/pages/about/upgradeInputs.ts), and [upgradeVerification.ts](../../ai-vision/vfe/src/pages/about/upgradeVerification.ts). This forces extra host dependencies (`python3`, `jq`, `bash`) on top of the standalone Go `aiv` binary and exposes raw diagnostic scripts directly to operators.
3. **Existing deployment metadata is not reused for discovery.** `aiv` already persists `state/meta.json`, `state/vars.json`, `.compose-state.json`, `.compose-cli.json`, and container labels (`io.aivision.product=aivision`), yet operators must manually re-enter selectors during upgrades.
4. **Extended downtime during image pulls.** In [cast.go](../../aivision-cli/internal/deploy/runtime/cast.go), `Deploy()` calls `stopProductConsumers()` before component `preStart` pull hooks run, keeping the platform offline while new images download.
5. **Asymmetric concurrency protection and fragile mid-upgrade recovery.** CLI-managed Compose acquires a state-directory `Flock` (`lockDeployment`) and marks `.compose-cli.json` as `"pending"` before stopping services ([lifecycle.go](../../aivision-cli/internal/deploy/compose/lifecycle.go)), whereas the default Docker runtime has no state-directory deployment lock, and the existing frontend preflight requires `.compose-cli.json` `status == "ready"` ([upgradePreflight.ts](../../ai-vision/vfe/src/pages/about/upgradePreflight.ts)), which blocks a direct retry after a mid-apply interruption.

### Who is affected

- **Self-hosted team operators** running the six-container Docker or CLI-managed Compose stack with a managed OceanBase CE or seekdb datastore who want safe, predictable upgrades without copying multi-page scripts.
- **Maintainers and release testers** who maintain parallel upgrade checks across TypeScript template strings, Go CLI code, shell scripts, and smoke tests.

### Goals

1. **Single-command upgrade for managed Docker and CLI-managed Compose deployments.** Converge discovery, version admission, release-kit verification, native Go preflight, image pre-pull, guarded deployment, running-image + `/api/v1/version` verification, and atomic host CLI replacement into `aiv upgrade [version]` without weakening any existing safety gate.
2. **Zero extra host dependencies for supported upgrades.** Move preflight, verification, and CLI self-replacement into Go inside `aiv`, removing `python3` and `jq` requirements for standard upgrades.
3. **Shorter downtime and explicit interruption recovery.** Pre-pull verified target service images before stopping running containers, serialize concurrent mutations with a shared deployment lock, persist upgrade state and recovery inputs across interruptions, and clearly separate safe retry from restore-from-backup paths.
4. **Clear, separated outcome reporting.** Report service-upgrade, post-upgrade verification, and permanent host CLI replacement outcomes independently so a CLI path issue never obscures a completed service upgrade.

### Non-goals (out of scope for Phase 1)

- Direct `aiv upgrade` support for source deployments older than `v0.7.1` (including `v0.6.x`); those deployments remain on the existing documented maintenance procedure ([docs/version-info.md](../version-info.md)).
- Automatic pre-upgrade backup creation (`aiv backup`) and automated database restore/rollback (separate **Phase 2** RFC linked from [#292](https://github.com/antgroup/ai-vision/issues/292)). Phase 1 still retains the recoverable-backup operational prerequisite.
- Personal All-in-One OCI image distribution and `/data` in-place upgrades (separate **Phase 3** RFC linked from [#292](https://github.com/antgroup/ai-vision/issues/292)).
- External / unmanaged databases (`DATABASE_MANAGED=false` / `OB_MANAGED=false`), custom Docker blueprints (non-`(built-in)`), standalone Compose files (`--compose-file`), and Kubernetes deployments.
- Removing the existing legacy script generators in `ai-vision/vfe/src/pages/about/` during Phase 1 (they remain behind a collapsed legacy fallback for excluded topologies and pre-`0.7.1` deployments).
- Triggering host Docker mutations from the Web backend, converting between drivers (Docker ↔ Compose) or datastores (OceanBase CE ↔ seekdb), or downgrading database schemas in place.

## Facts the design depends on

Each item below was verified against `upstream/develop` (`4d5814f6`) on 2026-12-15.

| Area | Fact | Consequence for the design |
|---|---|---|
| Release baseline | `v0.7.1` is the sole `0.7.x` release with published release assets (`v0.7.0` has a tag but no published Release); its five GHCR images resolve anonymously. | Phase 1 starts supported source versions at **`v0.7.1`** (`v0.7.1` → `0.8` candidate as the primary qualification path) and rejects `< 0.7.1` before mutation. |
| Release kit preparation | `aiv release prepare` downloads `SHA256SUMS`, `release-manifest.json`, `release-images.vars.yaml` or `release-seekdb.vars.yaml`, and the host CLI archive from `antgroup/ai-vision`, validates digests and manifest identity, writes a six-key `upgrade.vars.yaml` including `AIVISION_RELEASE_MANIFEST_BASE64`, checks `./aiv --version`, and emits `install-prepared-cli.sh`. [release.go](../../aivision-cli/internal/cli/release.go) · [release_vars.go](../../aivision-cli/internal/cli/release_vars.go) · [install-prepared-cli.sh](../../aivision-cli/internal/cli/install-prepared-cli.sh) | `aiv upgrade` can reuse this exact verification logic via a shared internal package (`internal/releasekit`), and `v0.7.1` deployments can bootstrap the new CLI once via `aiv release prepare` + `<kit>/aiv upgrade --from-dir <kit>`. |
| Config precedence & installed identity | `buildApp()` layers `blueprint config.vars < state/vars.json < --vars-file < AIV_VAR_* < --var / --ob-*`, and `Deploy()` persists `state/vars.json` (mode `0600`) including `AIVISION_RELEASE_MANIFEST_BASE64` and `state/meta.json`. [state.go](../../aivision-cli/internal/state/state.go) · [cast.go](../../aivision-cli/internal/deploy/runtime/cast.go) | Source version admission can read the persisted manifest in `state/vars.json` (cross-checked against live container digests) instead of trusting the host CLI version, while `--reset-vars` + verified saved vars prevents ambient `AIV_VAR_*` drift. |
| Ownership, locking, and Compose `pending` state | `compose.Ownership()` distinguishes `meta.json`/`datastore-backend` (Docker) from `.compose-state.json`/`.compose-cli.json` (Compose) ([project.go](../../aivision-cli/internal/deploy/compose/project.go)). Compose acquires `lockDeployment` via `syscall.Flock` and writes `.compose-cli.json` `status: "pending"` before stopping services, switching to `"ready"` only after `compose up --wait` succeeds ([lifecycle.go](../../aivision-cli/internal/deploy/compose/lifecycle.go)). Default Docker has no deployment lock yet. | Phase 1 must share a single state-directory `Flock` across both drivers to block concurrent mutations, and preflight must recognize an active `upgrade-state.json` + Compose `"pending"` state for same-target retries instead of copying `upgradePreflight.ts`'s strict `"ready"`-only gate blindly. |
| Graceful shutdown & image pull ordering | `stopProductConsumers()` stops components in reverse dependency order (`frontend` `SIGQUIT` 30 s, `diagnosis` `SIGTERM` 300 s, `backend`/`ingest-gateway`/`data-backend` `SIGTERM` 60 s), requires `ExitCode == 0 && !OOMKilled`, and records pending stops under `state/lifecycle-stops/` ([lifecycle.go](../../aivision-cli/internal/deploy/runtime/lifecycle.go)). `Deploy()` runs `stopProductConsumers()` before component `preStart` hooks ([cast.go](../../aivision-cli/internal/deploy/runtime/cast.go)). | Pre-pulling the five verified target digests before `stopProductConsumers()` avoids holding services offline during image downloads and leaves the running stack untouched if any pull fails, while preserving every shutdown gate. |
| Managed datastore pinning | `datastore.go` resolves default `OB_IMAGE` when unset, and `release-dependencies.json` pins upstream `signoz-ob`. [datastore.go](../../aivision-cli/internal/deploy/runtime/datastore.go) · [release-dependencies.json](../../deploy/config/release-dependencies.json) | Preflight inspects the running managed database container's exact image digest on the active Docker platform and pins `--var OB_IMAGE=<digest>` so upgrades never mutate the database engine image. |
| Frontend preflight & verification | [upgradePreflight.ts](../../ai-vision/vfe/src/pages/about/upgradePreflight.ts) checks container identity, networks, ports, writable `/var/lib/signoz` bind mount, named DB volumes, and DB connection strings across `backend`, `diagnosis`, and `data-backend`. [upgradeVerification.ts](../../ai-vision/vfe/src/pages/about/upgradeVerification.ts) validates `/api/v1/version` against `release-manifest.json`. | All checks port deterministically into Go inside `aivision-cli` without `python3` or `jq`, while keeping the existing frontend builders intact behind a collapsed fallback for legacy/excluded topologies. |
| Native private distribution | `distribution.NativeOnly` (`-tags native_distribution`) disables public GitHub downloads in `cmdRelease` ([release.go](../../aivision-cli/internal/cli/release.go)). | Including `--from-dir <kit>` in Phase 1 satisfies `native_distribution` (sole permitted source) and also unblocks testing pre-release `0.8` candidate kits before a public GitHub Release exists. |
| Current smoke suite | [release_upgrade_smoke.py](../../deploy/tests/release_upgrade_smoke.py) currently hardcodes `0.6.0 → 0.6.1` Docker/seekdb and runs `gauge`/`cast` or the Web-generated `cast.sh`. | Qualification requires parameterizing and extending this suite to execute `aiv upgrade` end to end against `v0.7.1 → 0.8 candidate` across all four datastore × driver combinations plus failure cases. |

## Proposal

### Phase 1 support matrix

| Dimension | Phase 1 included | Phase 1 excluded (behavior when detected) |
|---|---|---|
| **Deployment driver** | Default Docker (`--target docker`) and CLI-managed Compose (`--target compose`) | Standalone Compose (`--compose-file`) and Kubernetes — never silently adopted; reject with pointer to existing docs |
| **Database ownership & engine** | Managed OceanBase CE (`ce`) and managed seekdb (`seekdb`) — 4 managed driver × datastore combinations | External / unmanaged OceanBase (`DATABASE_MANAGED=false` / `OB_MANAGED=false`) — reject before mutation with pointer to existing maintenance procedure |
| **Blueprint** | Built-in product blueprint (`(built-in)`) | Custom blueprints — reject before mutation with pointer to existing maintenance procedure |
| **Source deployment version** | Released `v0.7.1` (and subsequent official releases `>= 0.7.1`) | `< 0.7.1` (including `0.6.x`), missing/corrupt manifest, or drifted/unknown container images — reject before mutation with pointer to [docs/version-info.md](../version-info.md) |
| **Target release source** | Published GitHub Releases (`antgroup/ai-vision`, standard builds) and verified local/offline kit via `--from-dir <kit>` (sole source under `-tags native_distribution`, also used for candidate qualification) | Unverified directories, `dev` builds, floating tags, or targets older than the installed version — reject before mutation |
| **Platform qualification** | CLI compiles for existing supported Unix targets; **Phase 1 qualification and support commitment are scoped to Linux `amd64`** | macOS and Linux `arm64` — unverified in Phase 1 unless separately qualified |
| **Web `/about` UI** | Additive update: primary single-command `aiv upgrade` + `v0.7.1` bootstrap panel, keeping legacy script generator collapsed | Deleting `upgradePreflight.ts` / `upgradeInputs.ts` / `upgradeVerification.ts` (deferred until after Phase 1 qualification and broader topology coverage) |

### 1. Command-line contract

```bash
# Auto-discover the sole local deployment and upgrade to the latest published Stable release
aiv upgrade

# Upgrade to an explicit Stable, RC, or Daily tag strictly newer than the installed deployment
aiv upgrade v0.8.0

# Upgrade from a pre-verified local, candidate, or private/offline release kit directory
aiv upgrade --from-dir /path/to/aiv-release-v0.8.0

# Disambiguate when multiple namespaces or custom workdirs exist
aiv upgrade v0.8.0 --namespace aivision --workdir ~/.aivision/forge

# Operational controls
aiv upgrade v0.8.0 --dry-run          # Discovery + admission + kit verification + Go preflight only (no mutation)
aiv upgrade v0.8.0 --yes              # Non-interactive confirmation (operator asserts recoverable backup exists)
aiv upgrade v0.8.0 --no-cli-replace   # Keep the existing permanent host aiv binary untouched
aiv upgrade v0.8.0 --base-url URL     # Override the auto-detected /api/v1/version endpoint
```

#### Legacy `v0.7.1` CLI bootstrap path

Because the `v0.7.1` host `aiv` binary predates `aiv upgrade`, operators upgrading from `v0.7.1` bootstrap once using the existing checksum-verified `aiv release prepare` command, then execute the verified target CLI with `--from-dir`:

```bash
# Step 1: Download and checksum-verify the target release kit using existing v0.7.1 aiv
aiv release prepare --version v0.8.0 --database <ce|seekdb> --output ./aiv-release-v0.8.0

# Step 2: Run the verified target CLI to perform the full upgrade and replace host aiv
./aiv-release-v0.8.0/aiv upgrade --from-dir ./aiv-release-v0.8.0
```

For pre-release `0.8` candidate testing (before a public GitHub Release exists) and `-tags native_distribution` private deliveries, operators and testers run Step 2 directly against the verified candidate/private kit directory. Subsequent upgrades from `0.8+` use `aiv upgrade [version]` directly.

### 2. Source and target version admission (before any mutation)

Admission is always evaluated against the **installed deployment identity**, never the host `aiv --version`:

1. **Installed identity resolution.** Read `AIVISION_RELEASE_MANIFEST_BASE64` from `state/vars.json` (and verify equality with `.cli-vars.json` for Compose). Cross-check the five live service container image digests (`frontend`, `backend`, `diagnosis`, `ingest-gateway`, `data-backend`) against `manifest.images` (except during an explicitly matched interrupted-upgrade retry; see [Section 4](#4-concurrency-locking-durable-state-and-interruption-recovery)).
   - If the manifest is absent, malformed, or does not match the running container digests (e.g., source/dev build or manual container edits), abort before mutation as an **unknown/drifted deployment** and point the operator to [docs/version-info.md](../version-info.md).
2. **Source version floor.** Require installed `product_version >= 0.7.1`. If `< 0.7.1` (for example `0.6.0` or `0.6.1`), reject before mutation with a clear message directing the operator to the existing manual upgrade procedure in [docs/version-info.md](../version-info.md).
3. **Target version resolution and channel boundaries** (following [RFC 0002](0002-versioning-and-releases.md)):
   - Version ordering follows SemVer with channel precedence within the same `X.Y.Z` base: `daily < rc < stable`. `dev` tags and unpinned floating tags are rejected.
   - **No-arg `aiv upgrade`** (without `--from-dir`): resolves the latest published Stable release from `https://api.github.com/repos/antgroup/ai-vision/releases/latest` (rejecting drafts, prereleases, and non-official redirects). If `latest_stable < installed` (for example, the deployment runs a newer `0.8.0-daily.*` while latest Stable is `0.7.1`), abort without mutation and instruct the operator to pass an explicit newer tag or `--from-dir`.
   - **Explicit `[version]` or `--from-dir`**: accepts Stable, RC, or Daily kits whose verified `release-manifest.json` passes `source_repository == antgroup/ai-vision` and digest checks.
   - **Downgrade rejection**: if `target < installed`, abort before mutation and explain that forward-only schema migrations cannot be downgraded in place (restore from a pre-upgrade backup instead).
   - **Exact-version no-op**: if `target == installed`, all five running container digests match `release-manifest.json`, containers are healthy, and no incomplete `upgrade-state.json` exists, report up-to-date and exit `0` without restarting containers.

### 3. End-to-end execution pipeline

```text
[Host aiv (or bootstrapped <kit>/aiv --from-dir <kit>)]
  1. Conservative auto-discovery (Docker labels + state dir) & topology scope check
  2. Resolve target release & stage/verify kit (SHA256SUMS + release-manifest.json + vars + target aiv)
  3. Re-exec verified target aiv (skipped if already running <kit>/aiv directly):
       <kit>/aiv upgrade --apply --kit <kit> --host-cli <resolved-path> ...
         │
         ▼
[Target aiv]
  4. Acquire shared state-directory deployment lock (Flock)
  5. Inspect installed identity & run source/target version admission
  6. Native Go preflight (fresh deployment OR matched interrupted-retry state)
  7. Print upgrade plan + recoverable-backup prerequisite & confirm (unless --yes / --dry-run)
  8. Pre-pull all 5 verified target service images by @sha256 digest (stack still running)
  9. Persist durable upgrade state & recovery inputs under state/upgrade/
 10. Run guarded gauge + cast with saved vars + 6 release pins + pinned OB_IMAGE
 11. Verify actual running image digests, unchanged DB digest, container health, and /api/v1/version
 12. Atomically replace permanent host aiv binary (unless --no-cli-replace or unmanaged)
 13. Mark upgrade completed, clean up temporary staging dir, and print 3-part outcome summary
```

#### Key implementation components

1. **Conservative auto-discovery (`internal/deploy/upgrade/discover.go`).**
   - Query Docker containers labeled `io.aivision.product=aivision` and scan `<workdir>/*/state/` (default `~/.aivision/forge`), correlating ownership via `compose.Ownership()`.
   - Select automatically only when **exactly one** unambiguous, verified instance exists. If zero or multiple instances exist, or if state/workdir cannot be correlated reliably, abort without guessing and instruct the operator to pass explicit `--namespace` and `--workdir`.
   - Reject excluded topologies (external DB, custom blueprint, standalone Compose) early with actionable messages.
2. **Kit verification & re-exec handoff (`internal/releasekit/`, `internal/cli/upgrade.go`).**
   - Extract the download, checksum, manifest, binary extraction, and six-key `upgrade.vars.yaml` verification logic from [release.go](../../aivision-cli/internal/cli/release.go) into `internal/releasekit`.
   - Validate `--from-dir <kit>` offline with the exact same `SHA256SUMS`, `release-manifest.json`, vars, and `./aiv --version` checks. Under `-tags native_distribution`, refuse public GitHub downloads and accept `--from-dir` only.
   - Re-exec `<kit>/aiv upgrade --apply ...` so target-release preflight, admission, and lifecycle rules always govern the apply phase.
3. **Native Go preflight (`internal/deploy/upgrade/preflight.go`).**
   - Port all checks from [upgradePreflight.ts](../../ai-vision/vfe/src/pages/about/upgradePreflight.ts) for managed Docker and CLI-managed Compose into Go:
     - Verify `state/vars.json` (and `.compose-state.json` / `.compose-cli.json` / `.cli-vars.json` for Compose) agrees with live ownership and paths.
     - Verify container names (Docker), attached networks, published host ports, writable `/var/lib/signoz` bind source, and named DB volumes (`aivforge-ob-data-<ns>`, `aivforge-ob-config-<ns>`, or `aivforge-seekdb-data-<ns>`).
     - Compare effective DB connection settings for `backend`, `diagnosis`, and `data-backend` strictly in memory without printing secrets or DSNs.
     - Inspect the managed DB container's exact image ID and `RepoDigests` on the active platform and pin `--var OB_IMAGE=<digest>`.
     - Ignore ambient `AIV_VAR_*` environment variables when constructing the upgrade override layer (warning if any are present in the shell).
4. **Pre-pull before stopping consumers.**
   - Pull all five verified `@sha256` target service images before calling `stopProductConsumers()`, skipping digests already present locally for the target platform.
   - Any pull error (network failure, registry auth, disk full) aborts cleanly with zero impact on running containers and cleans up any temporary staging directory.
5. **Guarded apply and dual post-upgrade verification.**
   - Invoke the existing `gauge` and `cast` lifecycle (preserving reverse-order graceful stops, exit-code/OOM verification, `state/lifecycle-stops/` gates, Django `migrate`, `backend-bootstrap`, `ORG_ID` discovery, and AgentLens Alembic migrations).
   - After `cast` succeeds, verify **both**:
     - **Running container identity & health**: inspect all five service containers to confirm actual running image digests match `release-manifest.json`, container health checks report healthy, and the managed DB container's image digest matches the pre-upgrade pinned digest.
     - **Version endpoint**: query `<base-url>/api/v1/version` via Go `net/http` and validate `expected` (`product_version`, `channel`, `source_sha`, `build_id`, component builds) and observed `backend` identity against `<kit>/release-manifest.json`.
6. **Atomic CLI self-replacement (`internal/deploy/upgrade/selfupdate.go`).**
   - Port the safety checks of [install-prepared-cli.sh](../../aivision-cli/internal/cli/install-prepared-cli.sh) into Go: refuse symlinks or package-manager-owned binaries, check `PATH` shadowing, stage in the target directory, verify SHA-256 + `--version`, and `os.Rename` atomically with revert on failure.

### 4. Concurrency locking, durable state, and interruption recovery

To prevent conflicting mutations and handle mid-apply interruptions safely in Phase 1:

1. **Shared deployment mutex lock.**
   - Extract Compose's `lockDeployment` (`syscall.Flock` in [lifecycle.go](../../aivision-cli/internal/deploy/compose/lifecycle.go)) into a shared deployment lock package used by **both** default Docker and CLI-managed Compose (`<workdir>/<namespace>/state/.deployment.lock`).
   - Hold the exclusive lock across preflight, pre-pull, apply, and verification so concurrent `aiv upgrade`, `aiv cast`, `aiv redeploy`, or `aiv down` invocations fail immediately without mutating state.
2. **Recoverable-backup prerequisite.**
   - Although automated backup creation is deferred to Phase 2, Phase 1 retains the mandatory operator prerequisite: before stopping services, the confirmation prompt explicitly reminds the operator that Django/AgentLens migrations are forward-only ([database-design.md](../../ai-vision/database-design.md)) and asks them to confirm a recoverable backup is in place (with `--yes` recording this prerequisite in CLI output and docs).
3. **Durable upgrade state & preserved recovery inputs (`<workdir>/<namespace>/state/upgrade/`).**
   - Before entering `stopping`, write mode-`0600` recovery artifacts:
     - `upgrade-state.json`: schema version, namespace, driver, datastore, source manifest/version, exact pre-upgrade running digests for all 5 services + managed DB, target manifest/version/digests, preserved verified kit path, prior ready Compose bundle path (for Compose), timestamps, and current execution stage (`preflight` → `prepull` → `stopping` → `applying` → `verifying` → `cli_replace` → `completed`).
     - `original-vars.json`: immutable snapshot of the verified pre-upgrade `state/vars.json`.
   - **Staging cleanup rule**: Remove temporary downloaded staging directories **only** when exiting before any mutation (`--dry-run`, admission/preflight/pre-pull failure) or after reaching `completed`. On any failure at or after `stopping`, **preserve** the verified kit directory, `upgrade-state.json`, `original-vars.json`, and prior ready Compose bundle path on disk and print their exact locations.
4. **Resolving the Compose `"pending"` retry conflict and defining safe retry vs. backup restore.**
   - Because `compose/lifecycle.go` sets `.compose-cli.json` to `"pending"` before stopping services (and Docker `Deploy()` leaves stopped/partially recreated containers on mid-apply failure), Go preflight checks for an incomplete `state/upgrade/upgrade-state.json`:
     - **Fresh upgrade (no incomplete `upgrade-state.json`)**: requires Compose `.compose-cli.json` `status == "ready"` and intact live containers matching `state/vars.json` and the installed manifest.
     - **Safe same-target retry**: when an incomplete `upgrade-state.json` exists for the **same** namespace, driver, and target manifest (even if `.compose-cli.json` is `"pending"` or Docker consumers are already stopped), preflight validates the preserved `original-vars.json`, prior ready Compose bundle, preserved target kit checksums, DB image pin, and any pending `state/lifecycle-stops/` guard, then resumes `cast` and verification for that same target.
     - **Conflicting target while incomplete**: if the operator invokes `aiv upgrade` for a *different* target version while an incomplete `upgrade-state.json` is present, abort before mutation and direct them either to retry the interrupted target or to restore from backup.
     - **Restore-from-backup condition**: if failure occurs during or after database schema migrations (`backend` Django `migrate` or `diagnosis` Alembic) in a way that retrying the target cannot resolve, or if the operator decides to revert to the previous version, `aiv upgrade` refuses any downgrade, reports that the database may already contain forward-only schema changes, and prints concrete recovery steps using the operator's pre-upgrade backup together with the preserved `original-vars.json` and prior service digests from `upgrade-state.json`.

### 5. Separated outcome reporting

Every `aiv upgrade` run reports three outcomes independently so partial outcomes are unambiguous:

1. **Service upgrade**: container apply status, verified running image digests for all 5 services, unchanged DB digest, and container health.
2. **Post-upgrade verification**: `/api/v1/version` match against `release-manifest.json`, plus a reminder to verify retained accounts, SpaceKeys, historical Traces, diagnosis records, and new OTLP readback.
3. **Permanent host CLI update**: `updated (<path>)`, `skipped (--no-cli-replace)`, or `not updated (<reason: symlink / package-managed / permission denied / PATH shadowed>)`.

When **(1) and (2) succeed** and **(3) fails**, `aiv upgrade` explicitly states that **the AI Vision services were upgraded and verified cleanly, and only the permanent host `aiv` replacement was not completed**, preserves the verified target `aiv` binary path on disk, and prints the exact follow-up command to install or update `aiv` manually.

### 6. Additive Web `/about` update (`ai-vision/vfe/src/pages/about/`)

- Update [UpgradeGuide.tsx](../../ai-vision/vfe/src/pages/about/UpgradeGuide.tsx) so the primary Docker / CLI-managed Compose panel shows:
  - the single-command upgrade (`aiv upgrade vX.Y.Z`) for `0.8+` hosts;
  - the two-step `v0.7.1` bootstrap commands (`aiv release prepare` + `<kit>/aiv upgrade --from-dir <kit>`);
  - a clear recoverable-backup reminder and schema-change notice;
  - an expandable **Legacy CLI / excluded topologies (0.6.x, external DB, custom blueprint)** section retaining the existing preflight/verification script flow intact.
- Do **not** delete `upgradePreflight.ts`, `upgradeInputs.ts`, or `upgradeVerification.ts` in Phase 1.

## Alternatives and tradeoffs

1. **Keep the current `aiv release prepare` + Web-generated script workflow.**
   - *Pros:* Zero engineering effort.
   - *Cons:* High friction across six manual steps, 1,000+ lines of Python/Bash maintained inside TypeScript, extra host dependencies (`python3`, `jq`), and downtime during image pulls.
2. **Recommend bare `docker compose pull && docker compose up -d` for the six-container stack.**
   - *Pros:* Familiar one-liner.
   - *Cons:* Violates critical safety invariants of the six-container stack — reverse-order graceful stops with exit-code/OOM verification, `ORG_ID` runtime discovery, isolated `seekdb` initialization, immutable digest verification, and `OB_IMAGE` pinning.
3. **Always run apply using the old host `aiv` without re-exec.**
   - *Pros:* Simpler process model.
   - *Cons:* Older CLIs cannot enforce new preflight invariants, blueprint variables, or lifecycle hooks introduced by the target release. Re-execing the verified target CLI eliminates version-skew edge cases.
4. **Bundle Phase 2 (`aiv backup`) and Phase 3 (All-in-One) into this RFC.**
   - *Pros:* One document covering all upgrade tracks.
   - *Cons:* Couples independent release contracts, codebases, and validation matrices; slows review and qualification for the core `aiv upgrade` workflow. Separate RFCs linked from [#292](https://github.com/antgroup/ai-vision/issues/292) keep each scope auditable.

## Impact and compatibility

- **Backward compatibility of existing CLI commands:** `aiv release prepare`, `aiv gauge`, `aiv cast`, `aiv redeploy`, `aiv status`, and `install-prepared-cli.sh` remain supported so existing automation, `0.6.x` deployments, external-DB deployments, and custom-blueprint workflows keep working.
- **Data and resource identity:** Container names, Docker networks, named volumes (`aivforge-ob-data-<ns>`, `aivforge-ob-config-<ns>`, `aivforge-seekdb-data-<ns>`), `state/vars.json`, and `state/meta.json` remain fully compatible. No ownership migration between Docker and Compose occurs.
- **New state files:** Adds `<workdir>/<namespace>/state/.deployment.lock` (shared `Flock` across Docker and Compose) and `<workdir>/<namespace>/state/upgrade/` (`upgrade-state.json`, `original-vars.json`, mode `0600`).
- **Native private distribution (`-tags native_distribution`):** Rejects public GitHub downloads and operates strictly through `--from-dir <verified-kit>`.
- **Affected components:**
  - `aivision-cli` (`internal/cli/`, `internal/releasekit/`, `internal/deploy/upgrade/`, `internal/deploy/lock/`, `internal/deploy/runtime/`, `internal/deploy/compose/`)
  - `ai-vision/vfe` (`src/pages/about/`)
  - `deploy/tests/release_upgrade_smoke.py`
  - Documentation (`aivision-cli/README.md`, `docs/version-info.md`, `deploy/docker/README.md`)

## Validation and implementation scope

All validation items below are **planned** and have not yet been executed.

### Planned unit and contract tests

1. **`aivision-cli` (`go test ./...` and `make native-test`):**
   - Conservative auto-discovery across single-instance, multi-namespace, Docker, CLI-managed Compose, CE, seekdb, and early rejection of external-DB / custom-blueprint / standalone-Compose layouts.
   - Source/target version admission: `v0.7.1 → 0.8` allowed, `0.6.x` rejected before mutation, missing/drifted manifest rejected, downgrade rejected, channel precedence (`daily < rc < stable`), exact-version no-op only when digests match and no incomplete upgrade exists.
   - Native Go preflight negative tests covering every existing rejection scenario in [release_upgrade_smoke.py](../../deploy/tests/release_upgrade_smoke.py) (changed metastore bind, read-only metastore mount, changed SigNoz/backend/diagnosis DB connection, changed container name/network/port, `OB_IMAGE` drift).
   - Pre-pull failure test confirming running containers are never stopped or replaced when an image pull fails.
   - Concurrency lock test blocking parallel `aiv upgrade` / `cast` across both Docker and Compose.
   - Interruption recovery tests: durable `upgrade-state.json` + `original-vars.json` + preserved kit on mid-apply failure, safe same-target retry through Compose `.compose-cli.json` `"pending"` and Docker stopped-consumer states, rejection of conflicting target during incomplete upgrade, and restore-from-backup guidance on post-migration failure.
   - Re-exec handoff, `--dry-run`, `--from-dir` under `-tags native_distribution`, running-image digest + `/api/v1/version` verification, and atomic CLI self-replacement + separated reporting on unwritable/symlink/package-managed CLI failure.
2. **Frontend (`ai-vision/vfe/`):**
   - Update `pnpm test:version-info` and Playwright specs (`tests/e2e/upgradeGuide.spec.ts`) for the additive `aiv upgrade` + `v0.7.1` bootstrap panel and collapsed legacy fallback.

### Planned end-to-end qualification (`v0.7.1` → `0.8` candidate)

Existing [release_upgrade_smoke.py](../../deploy/tests/release_upgrade_smoke.py) hardcodes `0.6.0 → 0.6.1` Docker/seekdb and drives `gauge`/`cast` or the Web-generated `cast.sh`; same-image recasts or `0.6.0 → 0.6.1` runs are **not** acceptance evidence for Phase 1.

Qualification extends `release_upgrade_smoke.py` to parameterize source/target versions and kits, execute `aiv upgrade` end to end on Linux `amd64` Docker/Compose hosts, and capture evidence bound to the exact tested CLI version, source SHA, and image digests:

1. **Four core happy-path runs (`v0.7.1` → `0.8` candidate, via `v0.7.1` bootstrap + `--from-dir`):**
   - Managed OceanBase CE × default Docker
   - Managed OceanBase CE × CLI-managed Compose
   - Managed seekdb × default Docker
   - Managed seekdb × CLI-managed Compose
   - Each run must assert: actual running container image digests match candidate `release-manifest.json`, container health passes, managed DB image digest is unchanged, `/api/v1/version` matches manifest, host `aiv` is updated, and retained user accounts, SpaceKeys, historical Traces, diagnosis data, and post-upgrade OTLP ingestion/readback all succeed.
2. **Five required negative / failure-recovery scenarios:**
   - **Unsupported source (`0.6.x`)** invoked via the new CLI: rejected before any mutation with a pointer to the existing maintenance procedure.
   - **Downgrade / older target**: rejected before any mutation.
   - **Concurrent upgrade attempt**: second invocation blocked by the shared deployment lock without corrupting state.
   - **Mid-apply interruption**: induced failure mid-apply preserves `upgrade-state.json`, `original-vars.json`, and the verified kit; verify safe same-target retry completes cleanly (including Compose `"pending"` recovery) and verify restore-from-backup guidance is emitted when reverting.
   - **CLI self-replacement failure** (e.g., unwritable/symlink host `aiv`): service upgrade and verification succeed and are reported separately from the CLI replacement outcome, with an actionable manual follow-up command.

### Candidate artifact delivery, responsibilities, and schedule

- **Responsibilities (coordinated in [#292](https://github.com/antgroup/ai-vision/issues/292)):**
  - `@knqiufan`: Phase 1 RFC, `aivision-cli` + `/about` implementation PRs, unit/contract tests, and candidate defect fixes.
  - `@kic635`: Linux `amd64` Docker/Compose test environment (ready), `v0.7.1` baseline staging, extending `deploy/tests/release_upgrade_smoke.py`, and running the qualification matrix and failure scenarios.
- **Candidate artifact delivery:** Before a public `v0.8.*` GitHub Release is published, the frozen candidate kit produced by `.github/workflows/release-images.yml` (`release-manifest.json`, `release-images.vars.yaml`, `release-seekdb.vars.yaml`, Linux `amd64` CLI archive, and `SHA256SUMS`, referencing candidate GHCR images with public pull visibility matching `v0.7.1`) is staged locally and exercised through `aiv upgrade --from-dir <candidate-kit>`.
- **Schedule and checkpoint policy (Asia/Shanghai, 2026):**
  - The originally proposed `0.8` schedule targeted **December 14** for a complete end-to-end testable candidate, **December 15–18** for real upgrade/failure testing and fixes, **December 21** for final qualification, and **December 22** for the release decision — protecting five working days for validation and fixes.
  - **Current status (December 15):** The December 14 candidate checkpoint was missed while converging this Phase 1 RFC; implementation is still `not_started`. Rather than consuming the validation window or weakening data-safety gates, target release placement (`0.8` with an explicitly agreed validation window vs. deferring Phase 1 delivery to `0.8.1` / `0.9` while landing the RFC and implementation on `develop`) will be confirmed with maintainers in [#292](https://github.com/antgroup/ai-vision/issues/292) before committing Phase 1 to the `0.8` release cut.

## Open questions and related records

1. **Target release placement (`0.8` vs. `0.8.1` / `0.9`):** Confirm in [#292](https://github.com/antgroup/ai-vision/issues/292) whether maintainers prefer deferring Phase 1 shipping past the December 22 `0.8` cut to preserve the full five-day validation window, or evaluating a narrowed candidate delivered on December 16–17.
2. **Candidate kit handoff mechanics:** Confirm the exact `release-images.yml` workflow run/artifact path and GHCR package visibility for the first testable candidate once the implementation PR lands.
3. **Follow-up RFCs (tracked in [#292](https://github.com/antgroup/ai-vision/issues/292)):**
   - **Phase 2 RFC (planned):** `aiv backup`, pre-upgrade backup integration, and `aiv restore` / rollback contract.
   - **Phase 3 RFC (planned):** Multi-arch Personal All-in-One OCI image publication and `/data/version.json` upward in-place upgrades.
   - **Future Phase 1 extensions:** External/unmanaged OceanBase clusters, custom blueprints, standalone Compose (`--compose-file`), macOS / Linux `arm64` qualification, and eventual removal of legacy Web script generators.
4. **Related records:**
   - Coordination discussion issue: [#292](https://github.com/antgroup/ai-vision/issues/292)
   - Current upgrade guide: [docs/version-info.md](../version-info.md)
   - Release versioning & cadence RFC: [RFC 0002](0002-versioning-and-releases.md)
   - RFC process: [RFC 0003](0003-rfc-and-adr-process.md)
   - Current CLI release kit implementation: [aivision-cli/internal/cli/release.go](../../aivision-cli/internal/cli/release.go) · [aivision-cli/internal/cli/release_vars.go](../../aivision-cli/internal/cli/release_vars.go)
   - Current Compose lifecycle & ownership: [aivision-cli/internal/deploy/compose/lifecycle.go](../../aivision-cli/internal/deploy/compose/lifecycle.go) · [aivision-cli/internal/deploy/compose/project.go](../../aivision-cli/internal/deploy/compose/project.go)
   - Current frontend upgrade script generator: [ai-vision/vfe/src/pages/about/UpgradeGuide.tsx](../../ai-vision/vfe/src/pages/about/UpgradeGuide.tsx)
   - Current upgrade smoke test: [deploy/tests/release_upgrade_smoke.py](../../deploy/tests/release_upgrade_smoke.py)
