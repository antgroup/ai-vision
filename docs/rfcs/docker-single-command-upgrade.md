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

This proposal covers **Phase 1** of the upgrade simplification track coordinated in [#292](https://github.com/antgroup/ai-vision/issues/292): introducing `aiv upgrade` for managed Docker and CLI-managed Compose deployments starting from released `v0.7.1`, together with an additive update to Web `/about`. Automatic pre-upgrade backup/restore (**Phase 2**) remains a separate RFC linked from [#292](https://github.com/antgroup/ai-vision/issues/292). Personal All-in-One in-place upgrades are handled separately by `deploy/all-in-one/install-all-in-one.py` (see [deploy/all-in-one/README.md](../../deploy/all-in-one/README.md)) and are outside the scope of this RFC.

Maintainers assign the RFC number and record any acceptance decision separately. Nothing described here is implemented yet. Every check in [Validation and implementation scope](#validation-and-implementation-scope) is planned, not executed.

## Problem and goals

### Current state

Upgrading an existing Docker-based AI Vision deployment (default Go Docker runtime or CLI-managed Compose) preserves persistent data at the storage and container lifecycle layers, but the operator workflow remains fragmented and error-prone:

1. **Multi-step manual orchestration.** `aiv release` currently implements only `aiv release prepare` ([release.go](../../aivision-cli/internal/cli/release.go)), which downloads and verifies a release kit, writes a six-key `upgrade.vars.yaml`, and removes `SHA256SUMS` and the CLI archive before publishing the output directory. Operators still perform six manual steps: take a recoverable backup, run `aiv release prepare`, open `/about` and run a copied shell/Python preflight + `gauge` + `cast` block while entering `AIV_WORKDIR` and `AIV_NAMESPACE`, run a separate `curl` + `jq` version verification block, run `install-prepared-cli.sh` with the permanent `aiv` path, and re-verify `PATH` in a fresh terminal.
2. **Upgrade safety checks live inside the React frontend.** Over 1,000 lines of Python and Bash preflight, blueprint retention, and verification scripts are maintained as template literals inside [upgradePreflight.ts](../../ai-vision/vfe/src/pages/about/upgradePreflight.ts), [upgradeInputs.ts](../../ai-vision/vfe/src/pages/about/upgradeInputs.ts), and [upgradeVerification.ts](../../ai-vision/vfe/src/pages/about/upgradeVerification.ts). This forces extra host dependencies (`python3`, `jq`, `bash`) on top of the standalone Go `aiv` binary and exposes raw diagnostic scripts directly to operators.
3. **Existing deployment metadata is not reused for discovery.** `aiv` already persists `state/meta.json`, `state/vars.json`, `.compose-state.json`, `.compose-cli.json`, and container labels (`io.aivision.product=aivision`), yet operators must manually re-enter selectors during upgrades.
4. **Extended downtime and post-shutdown registry dependence during image pulls.** In [cast.go](../../aivision-cli/internal/deploy/runtime/cast.go), `Deploy()` calls `stopProductConsumers()` before component `preStart` pull hooks run. When `IMAGE_PULL=always` is persisted, all six blueprint components — including the managed database (`oceanbase` / `seekdb`) — attempt `docker pull` after consumers are stopped ([aivision.yaml](../../aivision-cli/blueprints/aivision.yaml)), and generated Compose files also embed `pull_policy: ${IMAGE_PULL}` ([product.go](../../aivision-cli/internal/deploy/generate/product.go)).
5. **Silent persistence failures and fragile mid-upgrade recovery.**
   - In Docker `Deploy()`, `SaveMeta` and `SaveVars` errors are logged as warnings and ignored ([cast.go](../../aivision-cli/internal/deploy/runtime/cast.go)), which can leave stale source pins in `state/vars.json` even when containers and `/api/v1/version` report the target version.
   - In CLI-managed Compose, `saveCLIConfiguration` writes `state/vars.json` and `.compose-cli.json` in two separate file renames and marks `.compose-cli.json` as `"pending"` before stopping services ([lifecycle.go](../../aivision-cli/internal/deploy/compose/lifecycle.go)), whereas the existing frontend preflight requires `.compose-cli.json` `status == "ready"` ([upgradePreflight.ts](../../ai-vision/vfe/src/pages/about/upgradePreflight.ts)), blocking direct retry after mid-apply interruption.

### Who is affected

- **Self-hosted team operators** running the six-container Docker or CLI-managed Compose stack with a managed OceanBase CE or seekdb datastore who want safe, predictable upgrades without copying multi-page scripts.
- **Maintainers and release testers** who maintain parallel upgrade checks across TypeScript template strings, Go CLI code, shell scripts, and smoke tests.

### Goals

1. **Single-command upgrade for managed Docker and CLI-managed Compose deployments.** Converge discovery, version admission, release-kit verification, native Go preflight, local image preparation, offline-safe guarded apply, persisted-identity + running-image + `/api/v1/version` verification, and atomic host CLI replacement into `aiv upgrade [version]` without weakening any existing safety gate.
2. **Zero extra host dependencies for supported upgrades.** Move preflight, verification, and CLI self-replacement into Go inside `aiv`, removing `python3` and `jq` requirements for standard upgrades.
3. **Shorter downtime, offline-safe apply, and explicit interruption recovery.** Verify and pre-pull all required images (including the pinned database image) before stopping running containers, finish apply without registry access after shutdown, coordinate with the existing deployment and driver ownership locks, persist upgrade state and recovery inputs across interruptions, and clearly separate safe stage-aware retry from restore-from-backup paths.
4. **Clear, separated outcome reporting.** Report service-upgrade, post-upgrade verification (including persisted state readback), and permanent host CLI replacement outcomes independently so a CLI path issue never obscures a completed service upgrade.

### Non-goals (out of scope for Phase 1)

- Direct `aiv upgrade` support for source deployments older than `v0.7.1` (including `v0.6.x`); those deployments remain on the existing documented maintenance procedure ([docs/version-info.md](../version-info.md)).
- Automatic pre-upgrade backup creation (`aiv backup`) and automated database restore/rollback (separate **Phase 2** RFC linked from [#292](https://github.com/antgroup/ai-vision/issues/292)). Phase 1 still retains the recoverable-backup operational prerequisite.
- Personal All-in-One installer upgrades (handled separately by `deploy/all-in-one/install-all-in-one.py`, documented in [deploy/all-in-one/README.md](../../deploy/all-in-one/README.md)).
- External / unmanaged databases (`DATABASE_MANAGED=false` / `OB_MANAGED=false`), custom Docker blueprints (non-`(built-in)`), standalone Compose files (`--compose-file`), and Kubernetes deployments.
- Removing the existing legacy script generators in `ai-vision/vfe/src/pages/about/` during Phase 1 (they remain behind a collapsed legacy fallback for excluded topologies and pre-`0.7.1` deployments).
- Triggering host Docker mutations from the Web backend, converting between drivers (Docker ↔ Compose) or datastores (OceanBase CE ↔ seekdb), or downgrading database schemas in place.

## Facts the design depends on

Each item below was verified against `upstream/develop` (`fa71af4c`) and released `v0.7.1` (`dbf37808`) on 2026-12-27.

| Area | Fact | Consequence for the design |
|---|---|---|
| Release baseline | `v0.7.1` is the first official `0.7.x` release with published release assets (`v0.7.0` has a tag but no published Release); `v0.8.0` and `v0.8.1` have since been released without `aiv upgrade` (their CLIs exit `2` with `unknown command "upgrade"` if invoked with `upgrade --apply`), and `v0.7.1` GHCR images resolve anonymously. | Phase 1 keeps **`v0.7.1`** as the first supported source version (covering `v0.7.1` and subsequent official releases `>= 0.7.1` → Phase 1 upgrade-capable target), rejects source `< 0.7.1` before mutation, and enforces a minimum Phase 1 upgrade-capable target floor plus a pre-re-exec target CLI capability check so pre-Phase-1 targets (`v0.8.0`, `v0.8.1`) are rejected before re-exec rather than failing with `unknown command "upgrade"`. |
| Release kit preparation & `v0.7.1` output | `aiv release prepare` downloads and verifies `SHA256SUMS`, `release-manifest.json`, vars, and the host CLI archive, extracts and `--version`-checks `./aiv`, writes `upgrade.vars.yaml` and `install-prepared-cli.sh`, and then **deletes both the CLI archive and `SHA256SUMS`** before publishing the output directory ([release.go](../../aivision-cli/internal/cli/release.go), verified identically in `v0.7.1` `dbf37808`). | Because the unmodified `v0.7.1` prepare directory lacks `SHA256SUMS` and the CLI archive, it cannot pass offline `--from-dir` verification. Published-release bootstrap from `v0.7.1` (and pre-`aiv upgrade` `0.8.x`) must invoke `./aiv-release-<ver>/aiv upgrade <ver>` so the verified target CLI fetches and verifies the complete pinned release fresh, while `--from-dir <kit>` remains strictly for complete, unstripped kits (candidate and `-tags native_distribution` deliveries). |
| Config precedence & silent write warnings | `buildApp()` layers `blueprint config.vars < state/vars.json < --vars-file < AIV_VAR_* < --var / --ob-*` ([commands.go](../../aivision-cli/internal/cli/commands.go), [state.go](../../aivision-cli/internal/state/state.go)). Docker `Deploy()` persists `state/meta.json` and `state/vars.json` (mode `0600`), but logs a warning and still returns `nil` if either write fails ([cast.go](../../aivision-cli/internal/deploy/runtime/cast.go)). | `aiv upgrade` cannot rely solely on container/HTTP checks after `cast`; it must fail on state persistence errors and explicitly read back `state/vars.json` (and Compose pointers) to verify the target manifest, service pins, and unchanged DB pin before marking completion or cleaning up recovery inputs. |
| Existing locks & mixed-version behavior | On `develop`, CLI mutations (`cast`, `redeploy`, `destroy`) acquire `(*state.State).AcquireDeploymentLock()` under `<workdir>/.aivision-deployment-locks/` ([deferred.go](../../aivision-cli/internal/cli/deferred.go), [state/deferred.go](../../aivision-cli/internal/state/deferred.go)); both Docker (`Cast`, `Deploy`, `Destroy`, deferred) and Compose (`action != "check"`) acquire `state.AcquireDriverOwnershipLock(stateDir)` under `/tmp/.aivision-driver-<sha256>.lock` ([deployment_ownership_unix.go](../../aivision-cli/internal/state/deployment_ownership_unix.go)); and Compose also acquires `<stateDir>/.compose.lock` ([lifecycle.go](../../aivision-cli/internal/deploy/compose/lifecycle.go)). `lockRecordFile` uses `syscall.Flock` on newly opened descriptors ([lock_unix.go](../../aivision-cli/internal/state/lock_unix.go)), which is non-reentrant within the same process. `v0.7.1` Docker acquires no lock at all; `v0.7.1` Compose acquires only `.compose.lock`. | `aiv upgrade` must coordinate with the existing lock hierarchy (and pass an internal locked entry point into apply to avoid self-blocking) rather than inventing a separate `.deployment.lock`, protect `aiv destroy` alongside `cast`/`redeploy`/`upgrade`, and explicitly define mixed-version client boundaries and the exclusive maintenance-window prerequisite while `v0.7.1` / older CLIs remain on `PATH`. |
| Compose two-write state & `pending` transition | `compose.Ownership()` distinguishes Docker (`meta.json`/`datastore-backend`) from Compose (`.compose-state.json`/`.compose-cli.json`) ([project.go](../../aivision-cli/internal/deploy/compose/project.go)). In [lifecycle.go](../../aivision-cli/internal/deploy/compose/lifecycle.go), `saveCLIConfiguration` writes `state/vars.json` and `.compose-cli.json` in two separate atomic renames, switching status to `"pending"` before stopping services and `"ready"` only after `compose up --wait` succeeds. | A crash between those two writes leaves target variables in `state/vars.json` alongside the prior `ready` bundle in `.compose-cli.json`. Verified recovery-record checks must run before ordinary fresh admission so both `"pending"` and this specific inter-write split state are admitted for same-target retry while unrelated drift is still rejected. |
| Graceful shutdown & `IMAGE_PULL=always` hooks | `stopProductConsumers()` stops components in reverse dependency order (`frontend` `SIGQUIT` 30 s, `diagnosis` `SIGTERM` 300 s, `backend`/`ingest-gateway`/`data-backend` `SIGTERM` 60 s), requires `ExitCode == 0 && !OOMKilled`, and records pending stops under `state/lifecycle-stops/` ([lifecycle.go](../../aivision-cli/internal/deploy/runtime/lifecycle.go)). Every blueprint container component — including `oceanbase` / `seekdb` — runs `docker pull` in `preStart` when `IMAGE_PULL=always` ([aivision.yaml](../../aivision-cli/blueprints/aivision.yaml)), and generated Compose files set `pull_policy: ${IMAGE_PULL}` ([product.go](../../aivision-cli/internal/deploy/generate/product.go)). | Before stopping consumers, `aiv upgrade` must verify that **all** needed images (all five target service digests **and** the pinned managed DB image) are present and usable locally, and execute apply in a local-images-only mode for the upgrade operation without discarding the operator's persisted `IMAGE_PULL` preference. |
| Managed datastore pinning | `datastore.go` resolves default `OB_IMAGE` when unset, and `release-dependencies.json` pins upstream `signoz-ob` ([datastore.go](../../aivision-cli/internal/deploy/runtime/datastore.go), [release-dependencies.json](../../deploy/config/release-dependencies.json)). | Preflight inspects the running managed database container's exact image digest on the active Docker platform, pins `--var OB_IMAGE=<digest>`, and verifies that image is locally available before shutdown so upgrades never mutate or re-pull the database engine image after stopping services. |
| Frontend preflight & verification | [upgradePreflight.ts](../../ai-vision/vfe/src/pages/about/upgradePreflight.ts) checks container identity, networks, ports, writable `/var/lib/signoz` bind mount, named DB volumes, and DB connection strings across `backend`, `diagnosis`, and `data-backend`. [upgradeVerification.ts](../../ai-vision/vfe/src/pages/about/upgradeVerification.ts) validates `/api/v1/version` against `release-manifest.json`. | All checks port deterministically into Go inside `aivision-cli` without `python3` or `jq`, while keeping the existing frontend builders intact behind a collapsed fallback for legacy/excluded topologies. |
| Native private distribution | `distribution.NativeOnly` (`-tags native_distribution`) disables public GitHub downloads in `cmdRelease` ([release.go](../../aivision-cli/internal/cli/release.go)). | Including strict offline `--from-dir <kit>` in Phase 1 satisfies `native_distribution` (sole permitted source) and also unblocks testing pre-release candidate kits before a public GitHub Release exists. |
| Current smoke suite | [release_upgrade_smoke.py](../../deploy/tests/release_upgrade_smoke.py) currently hardcodes `0.6.0 → 0.6.1` Docker/seekdb and runs `gauge`/`cast` or the Web-generated `cast.sh`. | Qualification requires parameterizing and extending this suite to execute `aiv upgrade` end to end against `v0.7.1` → target candidate across all four datastore × driver combinations plus the required negative, recovery, and bootstrap scenarios. |

## Proposal

### Phase 1 support matrix

| Dimension | Phase 1 included | Phase 1 excluded (behavior when detected) |
|---|---|---|
| **Deployment driver** | Default Docker (`--target docker`) and CLI-managed Compose (`--target compose`) | Standalone Compose (`--compose-file`) and Kubernetes — never silently adopted; reject with pointer to existing docs |
| **Database ownership & engine** | Managed OceanBase CE (`ce`) and managed seekdb (`seekdb`) — 4 managed driver × datastore combinations | External / unmanaged OceanBase (`DATABASE_MANAGED=false` / `OB_MANAGED=false`) — reject before mutation with pointer to existing maintenance procedure |
| **Blueprint** | Built-in product blueprint (`(built-in)`) | Custom blueprints — reject before mutation with pointer to existing maintenance procedure |
| **Source deployment version** | Released `v0.7.1` and subsequent official releases `>= 0.7.1` (e.g., `v0.7.1`, `v0.8.0`, `v0.8.1`) | `< 0.7.1` (including `0.6.x`), missing/corrupt manifest, or drifted/unknown container images — reject before mutation with pointer to [docs/version-info.md](../version-info.md) |
| **Target release version & CLI capability** | Phase 1 upgrade-capable releases (`>=` first Phase 1 release cycle, targeting `0.9` Daily/RC/Stable) whose verified target `aiv` advertises compatible `upgrade --apply` support | Pre-Phase-1 targets lacking `upgrade --apply` (such as `v0.8.0` or `v0.8.1`, whether requested by published tag or `--from-dir`) — reject before Step 3 re-exec and before mutation with pointer to [docs/version-info.md](../version-info.md) or a Phase 1 upgrade-capable target |
| **Target release source** | Published GitHub Releases (`antgroup/ai-vision`, standard builds) and complete, verified local/offline kits via `--from-dir <kit>` (sole source under `-tags native_distribution`, also used for candidate qualification) | Stripped `aiv release prepare` output directories passed to `--from-dir`, unverified directories, `dev` builds, floating tags, or targets older than the installed version — reject before mutation |
| **Platform qualification** | CLI compiles for existing supported Unix targets; **Phase 1 qualification and support commitment are scoped to Linux `amd64`** | macOS and Linux `arm64` — unverified in Phase 1 unless separately qualified |
| **Web `/about` UI** | Additive update: primary single-command `aiv upgrade` + verified legacy-CLI bootstrap panel, keeping legacy script generator collapsed | Deleting `upgradePreflight.ts` / `upgradeInputs.ts` / `upgradeVerification.ts` (deferred until after Phase 1 qualification and broader topology coverage) |

### 1. Command-line contract

```bash
# Auto-discover the sole local deployment and upgrade to the latest published Stable release
aiv upgrade

# Upgrade to an explicit Stable, RC, or Daily tag strictly newer than the installed deployment
aiv upgrade v0.9.0

# Upgrade from a complete, unstripped local, candidate, or private/offline release kit directory
# (must contain SHA256SUMS, release-manifest.json, vars YAML, and the host CLI archive)
aiv upgrade --from-dir /path/to/complete-release-kit-v0.9.0

# Disambiguate when multiple namespaces or custom workdirs exist
aiv upgrade v0.9.0 --namespace aivision --workdir ~/.aivision/forge

# Operational controls
aiv upgrade v0.9.0 --dry-run          # Discovery + admission + kit verification + Go preflight only (no mutation)
aiv upgrade v0.9.0 --yes              # Non-interactive confirmation (operator asserts recoverable backup & exclusive maintenance access)
aiv upgrade v0.9.0 --no-cli-replace   # Keep the existing permanent host aiv binary untouched
aiv upgrade v0.9.0 --base-url URL     # Override the auto-detected /api/v1/version endpoint
```

#### Legacy CLI bootstrap path (from `v0.7.1` and pre-`aiv upgrade` `0.8.x` hosts)

Because `v0.7.1` (and `0.8.x` CLIs predating `aiv upgrade`) lack `aiv upgrade`, and because `aiv release prepare` removes `SHA256SUMS` and the CLI archive before publishing its output directory, operators upgrading from those hosts to a **published** GitHub Release use a two-step verified bootstrap that does **not** pass the stripped prepare directory to `--from-dir`:

```bash
# Step 1: Use existing v0.7.1 (or 0.8.x) aiv to download, checksum-verify, and extract the target CLI
aiv release prepare --version v0.9.0 --database <ce|seekdb> --output ./aiv-release-v0.9.0

# Step 2: Run the verified target CLI against the pinned public release tag
# (fetches and verifies the complete official kit fresh into staging, runs upgrade, and replaces host aiv)
./aiv-release-v0.9.0/aiv upgrade v0.9.0
```

In Step 2, the verified target CLI fetches and checks the full official release assets (`SHA256SUMS`, `release-manifest.json`, vars YAML, and CLI archive) into a staging directory, confirms the running executable matches the verified target CLI digest (skipping redundant re-exec when identical), executes the upgrade, and replaces the permanent host `aiv` binary. Passing the stripped `./aiv-release-v0.9.0` directory to `--from-dir` is rejected with an actionable error pointing to `./aiv-release-v0.9.0/aiv upgrade v0.9.0` for published releases or a complete unstripped kit for offline/candidate runs.

For **pre-release candidate testing** (before a public GitHub Release exists) and **`-tags native_distribution` private deliveries**, operators and testers stage a **complete, unstripped kit** (`SHA256SUMS`, `release-manifest.json`, `release-images.vars.yaml` / `release-seekdb.vars.yaml`, and the host CLI archive plus extracted target `aiv`) and run:

```bash
./complete-kit-v0.9.0/aiv upgrade --from-dir ./complete-kit-v0.9.0
```

Once the permanent host `aiv` binary is updated to a Phase 1 release, subsequent upgrades use `aiv upgrade [version]` directly.

### 2. Source and target version admission (before any mutation)

Admission is always evaluated against the **installed deployment identity**, never the host `aiv --version`, and runs **after** checking for a verified incomplete recovery record ([Section 4.4](#4-concurrency-locking-durable-state-and-interruption-recovery)):

1. **Recovery-record check before fresh admission.**
   - Inspect `<workdir>/<namespace>/state/upgrade/upgrade-state.json`. If an incomplete recovery record exists, verify its integrity and match against the requested namespace, driver, target manifest, preserved `original-vars.json`, preserved target kit, and (for Compose) recorded prior `ready` bundle path.
   - Only when that verification passes may admission accept the controlled interrupted states defined in [Section 4.4](#4-concurrency-locking-durable-state-and-interruption-recovery) (Docker stopped/partial containers, Compose `.compose-cli.json` `"pending"`, Compose inter-write split between `state/vars.json` and `.compose-cli.json`, or `cli_replace` retry). Any conflicting target or unrelated drift aborts before mutation.
2. **Fresh installed identity resolution (when no incomplete recovery record exists).** Read `AIVISION_RELEASE_MANIFEST_BASE64` from `state/vars.json` (and verify equality with `.cli-vars.json` and `.compose-cli.json` `status == "ready"` for Compose). Cross-check the five live service container image digests (`frontend`, `backend`, `diagnosis`, `ingest-gateway`, `data-backend`) against `manifest.images`.
   - If the manifest is absent, malformed, or does not match the running container digests or Compose sidecar (e.g., source/dev build or manual container edits), abort before mutation as an **unknown/drifted deployment** and point the operator to [docs/version-info.md](../version-info.md).
3. **Source version floor.** Require installed `product_version >= 0.7.1`. If `< 0.7.1` (for example `0.6.0` or `0.6.1`), reject before mutation with a clear message directing the operator to the existing manual upgrade procedure in [docs/version-info.md](../version-info.md).
4. **Target version resolution, upgrade-capable target floor, and channel boundaries** (following [RFC 0002](0002-versioning-and-releases.md)):
   - Version ordering follows SemVer with channel precedence within the same `X.Y.Z` base: `daily < rc < stable`. `dev` tags and unpinned floating tags are rejected.
   - **Minimum upgrade-capable target floor & pre-re-exec CLI capability check (before Step 3 re-exec)**: `aiv upgrade` targets only releases that ship Phase 1 `aiv upgrade --apply` (starting with the first Phase 1 release cycle — `0.9` Daily/RC/Stable — and later; pre-Phase-1 releases such as `v0.8.0` and `v0.8.1` shipped without `aiv upgrade`). Before Step 3 re-exec, the outer CLI MUST enforce both checks consistently for published tags and `--from-dir <kit>`:
     - *Target version floor*: reject target versions below the first Phase 1 upgrade-capable release floor (`< 0.9.0-daily`, i.e., `v0.8.x` and earlier) — failing fast on requested/resolved published tags before unnecessary asset downloads and checking the verified `release-manifest.json` `product_version` for both published tags and `--from-dir <kit>`.
     - *Non-mutating, offline-safe target CLI capability probe*: once `<kit>/aiv` is extracted and checksum-verified (unless the running executable already matches the verified target CLI digest), invoke `<kit>/aiv upgrade --capabilities` (a read-only, offline-safe probe with zero Docker, network, or state-file side effects) and require exit `0` plus structured capability output advertising `upgrade --apply` support and a compatible apply-handoff protocol version.
     - *Actionable rejection before re-exec*: if the target version is below the Phase 1 floor or the capability probe fails (for example, `v0.8.0`/`v0.8.1` exiting `2` with `unknown command "upgrade"`) or reports an incompatible handoff contract, clean up any temporary staging directory created by this invocation (never deleting a caller-supplied `--from-dir` directory or a recovery-owned kit) and abort **before** Step 3 re-exec and before any mutation, explaining that target `<version>` does not support `aiv upgrade` and pointing the operator either to the manual upgrade procedure in [docs/version-info.md](../version-info.md) or to a Phase 1 upgrade-capable target release (`>= 0.9.x`).
   - **No-arg `aiv upgrade`** (without `--from-dir`): resolves the latest published Stable release from `https://api.github.com/repos/antgroup/ai-vision/releases/latest` (rejecting drafts, prereleases, and non-official redirects). If `latest_stable < installed` (for example, the deployment runs a newer `0.9.0-daily.*` while latest Stable is `0.8.1`), abort without mutation and instruct the operator to pass an explicit newer tag or `--from-dir`. Likewise, if `latest_stable > installed` (for example, `0.8.1` on a `v0.7.1` deployment) but `latest_stable` fails the minimum upgrade-capable target floor or pre-re-exec CLI capability check, reject before re-exec with the actionable error above pointing to [docs/version-info.md](../version-info.md) or an explicit Phase 1 upgrade-capable tag / `--from-dir` kit.
   - **Explicit `[version]` or `--from-dir`**: accepts Stable, RC, or Daily kits whose verified `release-manifest.json` passes `source_repository == antgroup/ai-vision`, `SHA256SUMS` + digest checks, the minimum Phase 1 upgrade-capable target floor, and the pre-re-exec target CLI capability check.
   - **Downgrade rejection**: if `target < installed`, abort before mutation and explain that forward-only schema migrations cannot be downgraded in place (restore from a pre-upgrade backup instead).
   - **Exact-version no-op**: if `target == installed`, all five running container digests match `release-manifest.json`, persisted `state/vars.json` (and Compose pointers) match `release-manifest.json`, containers are healthy, and no incomplete `upgrade-state.json` exists, report up-to-date and exit `0` without restarting containers.

### 3. End-to-end execution pipeline

```text
[Host aiv (or bootstrapped target aiv)]
  1. Conservative auto-discovery (Docker labels + state dir) & topology scope check
  2. Resolve target release, enforce minimum Phase 1 target floor (>= 0.9.x / first Phase 1 release), stage/verify complete kit (SHA256SUMS + release-manifest.json + vars + CLI archive), and verify target CLI `upgrade --apply` capability via non-mutating offline probe (`<kit>/aiv upgrade --capabilities`)
     └─ If target predates Phase 1 or target CLI lacks compatible `upgrade --apply` support:
        clean up any temporary staging dir and abort BEFORE re-exec with pointer to docs/version-info.md or a Phase 1 target
  3. Re-exec verified target aiv (skipped when current executable already matches verified target CLI digest):
       <kit>/aiv upgrade --apply --kit <kit> --host-cli <resolved-path> ...
         │
         ▼
[Target aiv]
  4. Acquire existing deployment + driver ownership locks (plus .compose.lock for Compose)
  5. Check for verified incomplete recovery record, then run source/target version admission
  6. Native Go preflight (fresh deployment OR stage-aware matched interrupted-retry state)
     └─ If --dry-run:
        print the resolved plan (including pending host CLI replacement when retrying from verified cli_replace stage) and exit 0 read-only BEFORE any mutation or cli_replace jump — leaving host aiv binary, upgrade-state.json, and preserved/staged kit untouched
     └─ Otherwise, if retrying from verified cli_replace stage and live + persisted state still match target:
        jump directly to Step 12 (no stop/cast, zero second outage)
  7. Print upgrade plan + recoverable-backup & exclusive-maintenance prerequisites & confirm (unless --yes)
  8. Pre-pull all 5 verified target service images by @sha256 digest AND verify pinned OB_IMAGE is locally runnable (stack still running)
  9. Persist durable upgrade state & recovery inputs under state/upgrade/
 10. Run guarded gauge + cast (holding existing locks via locked internal entry point; local-images-only execution; fatal on state write errors)
 11. Verify persisted deployment identity readback (state/vars.json + Compose pointer), actual running image digests, unchanged DB digest, container health, and /api/v1/version
 12. Atomically replace permanent host aiv binary (unless --no-cli-replace or unmanaged)
 13. Mark upgrade completed, clean up temporary staging dir, and print 3-part outcome summary
```

#### Key implementation components

1. **Conservative auto-discovery (`internal/deploy/upgrade/discover.go`).**
   - Query Docker containers labeled `io.aivision.product=aivision` and scan `<workdir>/*/state/` (default `~/.aivision/forge`), correlating ownership via `compose.Ownership()`.
   - Select automatically only when **exactly one** unambiguous, verified instance exists. If zero or multiple instances exist, or if state/workdir cannot be correlated reliably, abort without guessing and instruct the operator to pass explicit `--namespace` and `--workdir`.
   - Reject excluded topologies (external DB, custom blueprint, standalone Compose) early with actionable messages.
2. **Kit verification, target CLI capability check & re-exec handoff (`internal/releasekit/`, `internal/cli/upgrade.go`).**
   - Extract the download, checksum, manifest, binary extraction, and six-key `upgrade.vars.yaml` verification logic from [release.go](../../aivision-cli/internal/cli/release.go) into `internal/releasekit`.
   - Keep `--from-dir <kit>` strictly offline with the exact same `SHA256SUMS`, `release-manifest.json`, vars YAML, CLI archive extraction, and `./aiv --version` verification. Reject incomplete or stripped directories (including raw `aiv release prepare` outputs). Under `-tags native_distribution`, refuse public GitHub downloads and accept `--from-dir` only.
   - Before Step 3 re-exec, enforce both the minimum Phase 1 target version floor (`>= 0.9.x` / first Phase 1 release cycle) and a non-mutating, offline-safe target CLI capability probe (`<kit>/aiv upgrade --capabilities`, skipped only when the running executable already matches the verified target CLI SHA-256 digest) verifying that `<kit>/aiv` supports `upgrade --apply` and the expected handoff contract. Reject incompatible targets (such as `v0.8.0` or `v0.8.1`, via published tag or `--from-dir`) before re-exec with an actionable error pointing to [docs/version-info.md](../version-info.md) or a Phase 1 upgrade-capable release.
   - Only after verification and capability checks succeed, re-exec `<kit>/aiv upgrade --apply ...` (unless the currently running binary already matches the verified target CLI SHA-256 digest), so target-release preflight, admission, and lifecycle rules always govern the apply phase.
3. **Native Go preflight (`internal/deploy/upgrade/preflight.go`).**
   - Port all checks from [upgradePreflight.ts](../../ai-vision/vfe/src/pages/about/upgradePreflight.ts) for managed Docker and CLI-managed Compose into Go:
     - Verify `state/vars.json` (and `.compose-state.json` / `.compose-cli.json` / `.cli-vars.json` for Compose) agrees with live ownership and paths (respecting verified recovery-record exceptions in [Section 4.4](#4-concurrency-locking-durable-state-and-interruption-recovery)).
     - Verify container names (Docker), attached networks, published host ports, writable `/var/lib/signoz` bind source, and named DB volumes (`aivforge-ob-data-<ns>`, `aivforge-ob-config-<ns>`, or `aivforge-seekdb-data-<ns>`).
     - Compare effective DB connection settings for `backend`, `diagnosis`, and `data-backend` strictly in memory without printing secrets or DSNs.
     - Inspect the managed DB container's exact image ID and `RepoDigests` on the active platform and pin `--var OB_IMAGE=<digest>`.
     - Ignore ambient `AIV_VAR_*` environment variables when constructing the upgrade override layer (warning if any are present in the shell).
4. **Local image readiness before stopping consumers & offline-safe apply.**
   - Before entering `stopping`, pull all five verified `@sha256` target service images (skipping digests already present locally for the active platform) **and** verify that **every image required by apply — including the pinned managed database image (`OB_IMAGE`)** — is present and runnable locally on the active Docker platform.
   - Any pull error or missing local DB image aborts cleanly before `stopping` with zero impact on running containers and cleans up any temporary staging directory.
   - **No registry access required after shutdown**: During the upgrade apply operation itself, both drivers MUST use only those verified local images even when the saved deployment configuration specifies `IMAGE_PULL=always` — e.g., by passing an execution-scoped local-only pull mode into Docker `deployLocked()` (skipping `preStart` `docker pull` once local verification passed) and passing `--pull never` (or equivalent execution-scoped local-only policy) to `docker compose up`. Preserve the operator's saved `IMAGE_PULL` variable in `state/vars.json` / `.cli-vars.json` rather than silently overwriting their setting.
5. **Guarded apply, strict persistence readback, and post-upgrade verification.**
   - Invoke the existing `gauge` and `cast` lifecycle through internal locked entry points (preserving reverse-order graceful stops, exit-code/OOM verification, `state/lifecycle-stops/` gates, Django `migrate`, `backend-bootstrap`, `ORG_ID` discovery, and AgentLens Alembic migrations).
   - **Fatal state persistence & readback verification**: During `aiv upgrade`, any failure to write `state/meta.json`, `state/vars.json`, or Compose state files MUST fail the apply step (never warn-and-succeed as in legacy Docker `Deploy()`). Before advancing to `cli_replace`, marking `completed`, or discarding recovery inputs, re-read `state/vars.json` (and `.compose-cli.json` `status == "ready"` plus the active bundle's `.cli-vars.json` for Compose) from disk and assert that they contain the exact target `AIVISION_RELEASE_MANIFEST_BASE64`, all five target service image pins, and the unchanged pinned `OB_IMAGE`.
   - **Running container identity & health**: Inspect all five service containers to confirm actual running image digests match `release-manifest.json`, container health checks report healthy, and the managed DB container's image digest matches the pre-upgrade pinned digest.
   - **Version endpoint**: Query `<base-url>/api/v1/version` via Go `net/http` and validate `expected` (`product_version`, `channel`, `source_sha`, `build_id`, component builds) and observed `backend` identity against `<kit>/release-manifest.json`.
6. **Atomic CLI self-replacement (`internal/deploy/upgrade/selfupdate.go`).**
   - Port the safety checks of [install-prepared-cli.sh](../../aivision-cli/internal/cli/install-prepared-cli.sh) into Go: refuse symlinks or package-manager-owned binaries, check `PATH` shadowing, stage in the target directory, verify SHA-256 + `--version`, and `os.Rename` atomically with revert on failure.

### 4. Concurrency locking, durable state, and interruption recovery

To prevent conflicting mutations and handle mid-apply interruptions safely in Phase 1:

1. **Coordinating with the existing lock hierarchy & defining mixed-version boundaries.**
   - Instead of introducing a separate `.deployment.lock`, `aiv upgrade` acquires the existing repository locks in a fixed order and holds them across admission, preflight, pre-pull, apply, persistence readback, and verification:
     1. `(*state.State).AcquireDeploymentLock()` (`<workdir>/.aivision-deployment-locks/<namespace-hash>.lock`, keyed via `namespaceKey(ns)` outside the purgeable namespace directory — shared with `cmdCast`, `cmdRedeploy`, and `cmdDestroy`).
     2. `state.AcquireDriverOwnershipLock(stateDir)` (`/tmp/.aivision-driver-<sha256>.lock` — shared across Docker `Cast`/`Deploy`/`Destroy`/deferred and Compose mutations).
     3. For CLI-managed Compose deployments, `<stateDir>/.compose.lock` (exclusive `Flock` — shared with Compose lifecycle mutations, including `v0.7.1` Compose).
   - Because `lockRecordFile` uses non-reentrant `syscall.Flock` on freshly opened file descriptors ([lock_unix.go](../../aivision-cli/internal/state/lock_unix.go)), `aiv upgrade` invokes apply via explicit already-locked internal entry points (rather than re-acquiring locks inside `Cast()` / `(*compose.Project).Run()` / `compose.RunLifecycle()`), ensuring locks are neither dropped mid-upgrade nor self-deadlocked.
   - **Protected commands**: Concurrent `aiv upgrade`, `aiv cast`, `aiv redeploy`, and **`aiv destroy`** invocations on the same deployment fail immediately without mutating state.
   - **Participating CLI versions & exclusive maintenance access**:
     - *Full lock exclusion*: All CLI builds that implement `AcquireDeploymentLock` and `AcquireDriverOwnershipLock` (`v0.8.0+`, `develop` builds incorporating #314, and Phase 1 `aiv`) strictly exclude each other across both Docker and Compose.
     - *Mixed-version (`v0.7.1` / older CLI on `PATH`) boundary*: `v0.7.1` Compose honors `<stateDir>/.compose.lock` (so holding `.compose.lock` blocks concurrent `v0.7.1` Compose mutations), whereas **`v0.7.1` Docker (`cast`, `redeploy`, `destroy`) acquires no lock at all**, and external Docker/Compose scripts do not participate in `aiv` locks. Consequently, whenever older CLI binaries remain on `PATH` (including the `v0.7.1` bootstrap window prior to host CLI replacement) or external automation could target the host, operators MUST ensure **exclusive maintenance access**; `aiv upgrade` records this requirement alongside the backup prerequisite before mutating state.
2. **Recoverable-backup and exclusive-maintenance prerequisites.**
   - Although automated backup creation is deferred to Phase 2, Phase 1 retains the mandatory operator prerequisites: before stopping services, the confirmation prompt explicitly reminds the operator that Django/AgentLens migrations are forward-only ([database-design.md](../../ai-vision/database-design.md)), asks them to confirm a recoverable backup is in place, and reminds them to ensure exclusive maintenance access if older CLI versions or external automation could run concurrently (with `--yes` recording both prerequisites in CLI output and docs).
3. **Durable upgrade state & preserved recovery inputs (`<workdir>/<namespace>/state/upgrade/`).**
   - Before entering `stopping`, write mode-`0600` recovery artifacts:
     - `upgrade-state.json`: schema version, namespace, driver, datastore, source manifest/version, exact pre-upgrade running digests for all 5 services + managed DB, target manifest/version/digests, preserved verified kit path, prior ready Compose bundle path (for Compose), timestamps, and current execution stage (`preflight` → `prepull` → `stopping` → `applying` → `verifying` → `cli_replace` → `completed`).
     - `original-vars.json`: immutable snapshot of the verified pre-upgrade `state/vars.json`.
   - **Staging cleanup rule**: Remove temporary downloaded staging directories created by the current invocation **only** when exiting before any mutation (`--dry-run`, pre-re-exec target rejection, admission/preflight/pre-pull failure) or after reaching `completed` (which requires persisted-identity readback and post-upgrade verification to have succeeded). Never delete a caller-provided `--from-dir` directory or a preserved/staged kit path referenced by an incomplete `upgrade-state.json` (including during a same-target `--dry-run`). On any failure at or after `stopping` — including a `state/vars.json` write failure or a `cli_replace` failure — **preserve** the verified kit directory, `upgrade-state.json`, `original-vars.json`, and prior ready Compose bundle path on disk and print their exact locations.
4. **Stage-aware same-target retry, Compose split-write recovery, and backup-restore boundary.**
   - Because `compose/lifecycle.go` marks `.compose-cli.json` as `"pending"` before stopping services, writes `state/vars.json` and `.compose-cli.json` in two separate renames, and Docker `Deploy()` can leave stopped/partial containers or unwritable `state/vars.json`, Go admission evaluates an incomplete `state/upgrade/upgrade-state.json` **before** ordinary fresh admission:
     - **Fresh upgrade (no incomplete `upgrade-state.json`)**: requires Compose `.compose-cli.json` `status == "ready"`, matching manifests in `state/vars.json` and `.cli-vars.json`, and intact live containers matching the installed source manifest.
     - **Verified same-target retry (matching namespace, driver, target manifest, `original-vars.json`, preserved kit checksums, DB image pin, and prior ready Compose bundle)**:
       - *Admitted interrupted states*: Explicitly allows (a) Compose `.compose-cli.json` `status == "pending"`, (b) **Compose inter-write split state** where `state/vars.json` already matches the recorded target manifest/pins while `.compose-cli.json` still points to the recorded prior `ready` bundle (whose `.cli-vars.json` matches the recorded source manifest), (c) Docker stopped/partially recreated containers or pending `state/lifecycle-stops/` guards, and (d) target containers running cleanly while persisted `state/vars.json` / Compose pointer failed to update. Any state that does not match the verified recovery record (unrelated manifest drift, unknown bundle path, tampered `original-vars.json`) is still rejected before mutation.
       - *Resume during `stopping` / `applying` / `verifying`*: If containers are not yet all healthy on the verified target, resume guarded local-images-only `cast`, persisted-identity write + readback, verification, and host CLI replacement. If all five live containers, unchanged DB digest, health checks, and `/api/v1/version` already match the verified target and only persisted state (`state/vars.json` / Compose pointer) was not written, repair and read back persisted state without restarting healthy target containers, then advance to `cli_replace`.
       - *Resume during `cli_replace` (after services AND persisted identity were verified)*: Re-verify live container digests, unchanged DB digest, container health, persisted deployment identity, and `/api/v1/version`. If `--dry-run` is set, exit `0` read-only **before** taking the jump to Step 12, reporting that services and persisted state already match the verified target and only the permanent host CLI replacement remains pending — leaving the host `aiv` binary, `upgrade-state.json` / `original-vars.json`, and the preserved/staged kit untouched. Otherwise, if all checks still match the verified target, **skip `stopping` and `cast` completely to avoid a second outage** and retry **only** permanent host CLI replacement and final completion. If live or persisted state has drifted since verification, abort and report the drift rather than mutating services or replacing the CLI silently.
     - **Conflicting target while incomplete**: If the operator invokes `aiv upgrade` for a *different* target version while an incomplete `upgrade-state.json` is present, abort before mutation and direct them either to retry the interrupted target or to restore from backup.
     - **Restore-from-backup condition**: If failure occurs during or after database schema migrations (`backend` Django `migrate` or `diagnosis` Alembic) in a way that retrying the target cannot resolve, or if the operator decides to revert to the previous version, `aiv upgrade` refuses any downgrade, reports that the database may already contain forward-only schema changes, and prints concrete recovery steps using the operator's pre-upgrade backup together with the preserved `original-vars.json` and prior service digests from `upgrade-state.json`.

### 5. Separated outcome reporting

Every `aiv upgrade` run reports three outcomes independently so partial outcomes are unambiguous:

1. **Service upgrade**: container apply status, verified running image digests for all 5 services, unchanged DB digest, and container health.
2. **Post-upgrade verification & persisted identity**: persisted `state/vars.json` (and Compose pointer) readback match, `/api/v1/version` match against `release-manifest.json`, plus a reminder to verify retained accounts, SpaceKeys, historical Traces, diagnosis records, and new OTLP readback.
3. **Permanent host CLI update**: `updated (<path>)`, `skipped (--no-cli-replace)`, or `not updated (<reason: symlink / package-managed / permission denied / PATH shadowed>)`.

When **(1) and (2) succeed** and **(3) fails**, `aiv upgrade` explicitly states that **the AI Vision services and persisted deployment configuration were upgraded and verified cleanly, and only the permanent host `aiv` replacement was not completed**, keeps `upgrade-state.json` at stage `cli_replace` and preserves the verified target `aiv` binary path on disk, prints the exact manual follow-up command, and notes that re-running the same `aiv upgrade` target after fixing the CLI path will retry only the CLI update without restarting services.

### 6. Additive Web `/about` update (`ai-vision/vfe/src/pages/about/`)

- Update [UpgradeGuide.tsx](../../ai-vision/vfe/src/pages/about/UpgradeGuide.tsx) so the primary Docker / CLI-managed Compose panel shows:
  - the single-command upgrade (`aiv upgrade vX.Y.Z`) for hosts already running a Phase 1 CLI;
  - the two-step verified legacy-CLI bootstrap commands for `v0.7.1` and pre-`aiv upgrade` `0.8.x` hosts (`aiv release prepare --version vX.Y.Z --database <ce|seekdb> --output ./aiv-release-vX.Y.Z` followed by `./aiv-release-vX.Y.Z/aiv upgrade vX.Y.Z`);
  - a clear recoverable-backup reminder, exclusive-maintenance notice during bootstrap, and forward-only schema-change notice;
  - an expandable **Legacy CLI / excluded topologies (0.6.x, external DB, custom blueprint)** section retaining the existing preflight/verification script flow intact.
- Do **not** delete `upgradePreflight.ts`, `upgradeInputs.ts`, or `upgradeVerification.ts` in Phase 1.

## Alternatives and tradeoffs

1. **Keep the current `aiv release prepare` + Web-generated script workflow.**
   - *Pros:* Zero engineering effort.
   - *Cons:* High friction across six manual steps, 1,000+ lines of Python/Bash maintained inside TypeScript, extra host dependencies (`python3`, `jq`), and downtime during image pulls.
2. **Relax `--from-dir` offline checks so it accepts stripped `v0.7.1` `aiv release prepare` directories.**
   - *Pros:* Avoids a second download during `v0.7.1` bootstrap.
   - *Cons:* Weakens `--from-dir` offline integrity guarantees because `v0.7.1` deletes `SHA256SUMS` and the CLI archive before publishing its output directory. Having the verified target CLI fetch and verify the pinned public release fresh preserves strict offline verification for candidate and `-tags native_distribution` kits.
3. **Recommend bare `docker compose pull && docker compose up -d` for the six-container stack.**
   - *Pros:* Familiar one-liner.
   - *Cons:* Violates critical safety invariants of the six-container stack — reverse-order graceful stops with exit-code/OOM verification, `ORG_ID` runtime discovery, isolated `seekdb` initialization, immutable digest verification, and `OB_IMAGE` pinning.
4. **Always run apply using the old host `aiv` without re-exec.**
   - *Pros:* Simpler process model.
   - *Cons:* Older CLIs cannot enforce new preflight invariants, blueprint variables, or lifecycle hooks introduced by the target release. Re-execing the verified target CLI eliminates version-skew edge cases.
5. **Bundle Phase 2 (`aiv backup`) into this RFC.**
   - *Pros:* One document covering backup and upgrade.
   - *Cons:* Couples independent release contracts, storage formats, and validation matrices; slows review and qualification for the core `aiv upgrade` workflow. Keeping Phase 2 in a separate RFC linked from [#292](https://github.com/antgroup/ai-vision/issues/292) keeps each scope auditable.

## Impact and compatibility

- **Backward compatibility of existing CLI commands:** `aiv release prepare`, `aiv gauge`, `aiv cast`, `aiv redeploy`, `aiv destroy`, `aiv status`, and `install-prepared-cli.sh` remain supported so existing automation, `0.6.x` deployments, external-DB deployments, and custom-blueprint workflows keep working.
- **Data and resource identity:** Container names, Docker networks, named volumes (`aivforge-ob-data-<ns>`, `aivforge-ob-config-<ns>`, `aivforge-seekdb-data-<ns>`), `state/vars.json`, and `state/meta.json` remain fully compatible. No ownership migration between Docker and Compose occurs.
- **Locking & new state files:** Reuses existing `(*state.State).AcquireDeploymentLock()` (`<workdir>/.aivision-deployment-locks/<namespace-hash>.lock`), `state.AcquireDriverOwnershipLock(stateDir)` (`/tmp/.aivision-driver-<sha256>.lock`), and Compose `<stateDir>/.compose.lock`. Adds `<workdir>/<namespace>/state/upgrade/` (`upgrade-state.json`, `original-vars.json`, mode `0600`).
- **Native private distribution (`-tags native_distribution`):** Rejects public GitHub downloads and operates strictly through complete, unstripped kits passed via `--from-dir <verified-kit>`.
- **Affected components:**
  - `aivision-cli` (`internal/cli/`, `internal/releasekit/`, `internal/deploy/upgrade/`, `internal/deploy/runtime/`, `internal/deploy/compose/`, `internal/state/`)
  - `ai-vision/vfe` (`src/pages/about/`)
  - `deploy/tests/release_upgrade_smoke.py`
  - Documentation (`aivision-cli/README.md`, `docs/version-info.md`, `deploy/docker/README.md`)

## Validation and implementation scope

All validation items below are **planned** and have not yet been executed.

### Planned unit and contract tests

1. **`aivision-cli` (`go test ./...` and `make native-test`):**
   - Conservative auto-discovery across single-instance, multi-namespace, Docker, CLI-managed Compose, CE, seekdb, and early rejection of external-DB / custom-blueprint / standalone-Compose layouts.
   - **Bootstrap & kit verification**:
     - Unmodified `v0.7.1` `aiv release prepare` output (without `SHA256SUMS` and CLI archive) is rejected by `--from-dir`, while invoking `./<prepared>/aiv upgrade <pinned-version>` against a pinned release fixture fetches, verifies, and completes the upgrade cleanly.
     - Complete, unstripped kit verification under `--from-dir` (including `-tags native_distribution`) validates `SHA256SUMS`, `release-manifest.json`, vars YAML, and CLI archive/binary.
   - Source/target version admission & pre-re-exec target CLI capability check:
     - `v0.7.1` (and `0.8.x`) → Phase 1 upgrade-capable target allowed, `0.6.x` rejected before mutation, missing/drifted manifest rejected, downgrade rejected, channel precedence (`daily < rc < stable`), exact-version no-op only when live containers and persisted state match and no incomplete upgrade exists.
     - **Incompatible pre-Phase-1 target rejection before re-exec**: targeting a pre-Phase-1 release without `upgrade --apply` — via a published tag (e.g., `v0.7.1` → `v0.8.1` or no-arg latest Stable resolving to `v0.8.1`) AND via `--from-dir <incompatible-kit>` (e.g., a verified `v0.8.1` kit or a kit whose CLI fails `<kit>/aiv upgrade --capabilities`) — is rejected **before** Step 3 re-exec with an actionable error pointing to [docs/version-info.md](../version-info.md) or a Phase 1 upgrade-capable target, without invoking `upgrade --apply`, mutating state, or deleting caller-provided `--from-dir` kits.
   - Native Go preflight negative tests covering every existing rejection scenario in [release_upgrade_smoke.py](../../deploy/tests/release_upgrade_smoke.py) (changed metastore bind, read-only metastore mount, changed SigNoz/backend/diagnosis DB connection, changed container name/network/port, `OB_IMAGE` drift).
   - **Pre-pull & offline-after-shutdown apply**:
     - Pre-pull failure (or missing local pinned `OB_IMAGE`) aborts before `stopping` with zero impact on running containers.
     - For **both Docker and CLI-managed Compose** with saved `IMAGE_PULL=always`, withdrawing registry access after preparation/pre-pull still allows apply to succeed using only local images (including `OB_IMAGE`), while preserving the saved `IMAGE_PULL` preference.
   - **Persisted identity write failure & recovery**: Readable-but-unwritable `state/vars.json` (and Compose state pointer) fails verification even when live containers and `/api/v1/version` already match the target, preserves recovery inputs, and succeeds on same-target retry after write permissions are restored without unnecessary service restarts.
   - **Locking & mixed-version coverage**:
     - Concurrent `aiv upgrade` vs. `aiv upgrade` / `aiv cast` / `aiv redeploy` / `aiv destroy` blocked cleanly via the shared deployment + driver ownership locks (and `.compose.lock` for Compose) with no self-deadlock on non-reentrant `Flock`.
     - Mixed-version test confirming `.compose.lock` blocks concurrent `v0.7.1` Compose mutations while verifying the exclusive-maintenance warning/guard for legacy `v0.7.1` Docker clients.
   - **Interruption recovery & stage-aware retries**:
     - Durable `upgrade-state.json` + `original-vars.json` + preserved kit on mid-apply failure.
     - Safe same-target retry across Docker stopped-consumer state, Compose `.compose-cli.json` `"pending"`, and **interruption between the two Compose state writes** (`state/vars.json` updated to target while `.compose-cli.json` still points to the prior `ready` bundle), while still rejecting unrelated manifest/bundle drift.
     - **CLI-replacement retry without second outage (and read-only `--dry-run`)**: failure or interruption during `cli_replace` after service and persisted-state verification skips `stopping` and `cast` on same-target retry when live and persisted states still match the verified target, updating only the host CLI binary; running same-target `--dry-run` in the `cli_replace` state exits `0` read-only **before** Step 12, reports the pending host CLI replacement, and leaves the host binary, `upgrade-state.json`, and preserved/staged kit untouched.
     - Rejection of conflicting target version during incomplete upgrade, and restore-from-backup guidance on post-migration failure.
   - Re-exec handoff, `--dry-run`, running-image + DB digest + `/api/v1/version` verification, and atomic CLI self-replacement + separated reporting on unwritable/symlink/package-managed CLI failure.
2. **Frontend (`ai-vision/vfe/`):**
   - Update `pnpm test:version-info` and Playwright specs (`tests/e2e/upgradeGuide.spec.ts`) for the additive `aiv upgrade` + verified legacy-CLI bootstrap panel and collapsed legacy fallback.

### Planned end-to-end qualification (`v0.7.1` → target candidate)

Existing [release_upgrade_smoke.py](../../deploy/tests/release_upgrade_smoke.py) hardcodes `0.6.0 → 0.6.1` Docker/seekdb and drives `gauge`/`cast` or the Web-generated `cast.sh`; same-image recasts or `0.6.0 → 0.6.1` runs are **not** acceptance evidence for Phase 1.

Qualification extends `release_upgrade_smoke.py` to parameterize source/target versions and kits, execute `aiv upgrade` end to end on Linux `amd64` Docker/Compose hosts, and capture evidence bound to the exact tested CLI version, source SHA, and image digests:

1. **Four core happy-path runs (`v0.7.1` → target candidate, exercising the pre-staged complete candidate kit via `--from-dir`) plus separate unmodified `v0.7.1` `aiv release prepare` bootstrap verification:**
   - Managed OceanBase CE × default Docker
   - Managed OceanBase CE × CLI-managed Compose
   - Managed seekdb × default Docker
   - Managed seekdb × CLI-managed Compose
   - **Separate `v0.7.1` prepare-handoff check**: Run the unmodified `v0.7.1` `aiv release prepare` output (lacking `SHA256SUMS` and CLI archive) through the documented two-step bootstrap (`./<prepared>/aiv upgrade <pinned-version>` against a pinned release endpoint/server) separately from the pre-staged complete candidate kit path, and verify `--from-dir` rejects the stripped prepare directory cleanly.
   - Each happy-path run must assert: actual running container image digests match candidate `release-manifest.json`, container health passes, managed DB image digest is unchanged, persisted `state/vars.json` (and Compose pointer) read back the target manifest and pins, `/api/v1/version` matches manifest, host `aiv` is updated, and retained user accounts, SpaceKeys, historical Traces, diagnosis data, and post-upgrade OTLP ingestion/readback all succeed.
2. **Required negative and failure-recovery scenarios:**
   - **Unsupported source (`0.6.x`)** invoked via the new CLI: rejected before any mutation with a pointer to the existing maintenance procedure.
   - **Incompatible pre-Phase-1 target rejected before re-exec (both published tag and `--from-dir`)**: on a `v0.7.1` deployment driven by the Phase 1 CLI, verify that both a published pre-Phase-1 tag (e.g., `aiv upgrade v0.8.1`) and an offline kit whose CLI lacks `upgrade --apply` (`aiv upgrade --from-dir <incompatible-kit>`) are rejected **before** Step 3 re-exec (never surfacing `unknown command "upgrade"` from `upgrade --apply`), with an actionable error pointing to [docs/version-info.md](../version-info.md) or a Phase 1 upgrade-capable target release and zero mutation of containers or deployment state.
   - **Downgrade / older target**: rejected before any mutation.
   - **`IMAGE_PULL=always` with registry access withdrawn after preparation** (both Docker and Compose): apply completes offline using only locally verified images (including `OB_IMAGE`) without stranding stopped consumers.
   - **Persisted state write failure (`state/vars.json` unwritable)**: upgrade fails verification even when live services match target, preserves recovery inputs, and recovers cleanly once permissions are restored.
   - **Concurrent mutation attempt** (`aiv upgrade` / `cast` / `redeploy` / `destroy`): second invocation blocked by the shared lock hierarchy without corrupting state (plus mixed-version `v0.7.1` Compose `.compose.lock` verification).
   - **Mid-apply interruption & split-write recovery**: induced failure mid-apply (including Compose `"pending"` and the crash window between `state/vars.json` and `.compose-cli.json` writes) preserves `upgrade-state.json`, `original-vars.json`, and the verified kit; verify safe same-target retry completes cleanly and verify restore-from-backup guidance is emitted when reverting.
   - **CLI self-replacement failure, read-only `--dry-run`, & no-outage retry** (e.g., unwritable/symlink host `aiv`): service upgrade and verification succeed and are reported separately from the CLI replacement outcome; before fixing or replacing the binary, verify same-target `--dry-run` exits `0` read-only reporting the pending CLI replacement while leaving the host binary, `upgrade-state.json`, and preserved/staged kit untouched; after fixing the host CLI path, verify same-target retry updates only the host CLI without restarting running target containers.

### Candidate artifact delivery, responsibilities, and schedule

- **Responsibilities (coordinated in [#292](https://github.com/antgroup/ai-vision/issues/292)):**
  - `@knqiufan`: Phase 1 RFC, `aivision-cli` + `/about` implementation PRs, unit/contract tests, and candidate defect fixes.
  - `@kic635`: Linux `amd64` Docker/Compose test environment (ready), `v0.7.1` baseline staging, extending `deploy/tests/release_upgrade_smoke.py`, and running the qualification matrix and failure scenarios.
- **Candidate artifact delivery:** Before a target GitHub Release is published, the frozen complete candidate kit produced by `.github/workflows/release-images.yml` (`release-manifest.json`, `release-images.vars.yaml`, `release-seekdb.vars.yaml`, Linux `amd64` CLI archive, and `SHA256SUMS`, referencing candidate GHCR images with public pull visibility matching `v0.7.1`) is staged locally and exercised through `aiv upgrade --from-dir <candidate-kit>`.
- **Release placement & validation window policy:**
  - Phase 1 missed the December 14–22, 2026 `0.8` candidate validation window (`v0.8.0` and `v0.8.1` shipped without `aiv upgrade`, while `v0.7.1` remains the first supported source version).
  - Phase 1 now targets the next release cycle (`0.9` or as confirmed by maintainers in [#292](https://github.com/antgroup/ai-vision/issues/292)), landing the RFC and implementation PRs on `develop` first and preserving a full **five-working-day validation and fix window** after a complete end-to-end testable candidate is available before committing Phase 1 to any release cut.

## Open questions and related records

1. **Target release placement (`0.9` milestone confirmation):** Confirm exact candidate milestone dates in [#292](https://github.com/antgroup/ai-vision/issues/292) once this Phase 1 RFC is accepted and implementation sub-issues are opened (keeping the five-working-day validation window intact and keeping `v0.7.1` as the first supported source release).
2. **Candidate kit handoff mechanics:** Confirm the exact `release-images.yml` workflow run/artifact path and GHCR package visibility for the first testable candidate once the implementation PR lands.
3. **Follow-up RFCs and extensions (tracked in [#292](https://github.com/antgroup/ai-vision/issues/292)):**
   - **Phase 2 RFC (planned):** `aiv backup`, pre-upgrade backup integration, and `aiv restore` / rollback contract.
   - **Future Phase 1 extensions:** External/unmanaged OceanBase clusters, custom blueprints, standalone Compose (`--compose-file`), macOS / Linux `arm64` qualification, and eventual removal of legacy Web script generators.
4. **Related records:**
   - Coordination discussion issue: [#292](https://github.com/antgroup/ai-vision/issues/292)
   - Current upgrade guide: [docs/version-info.md](../version-info.md)
   - Personal All-in-One upgrade docs (separate scope): [deploy/all-in-one/README.md](../../deploy/all-in-one/README.md)
   - Release versioning & cadence RFC: [RFC 0002](0002-versioning-and-releases.md)
   - RFC process: [RFC 0003](0003-rfc-and-adr-process.md)
   - Current CLI release kit & command implementation: [aivision-cli/internal/cli/release.go](../../aivision-cli/internal/cli/release.go) · [aivision-cli/internal/cli/release_vars.go](../../aivision-cli/internal/cli/release_vars.go) · [aivision-cli/internal/cli/commands.go](../../aivision-cli/internal/cli/commands.go) · [aivision-cli/internal/cli/deferred.go](../../aivision-cli/internal/cli/deferred.go)
   - Current deployment & driver locks: [aivision-cli/internal/state/deferred.go](../../aivision-cli/internal/state/deferred.go) · [aivision-cli/internal/state/deployment_ownership_unix.go](../../aivision-cli/internal/state/deployment_ownership_unix.go) · [aivision-cli/internal/state/lock_unix.go](../../aivision-cli/internal/state/lock_unix.go)
   - Current Docker & Compose lifecycle: [aivision-cli/internal/deploy/runtime/cast.go](../../aivision-cli/internal/deploy/runtime/cast.go) · [aivision-cli/internal/deploy/runtime/destroy.go](../../aivision-cli/internal/deploy/runtime/destroy.go) · [aivision-cli/internal/deploy/compose/lifecycle.go](../../aivision-cli/internal/deploy/compose/lifecycle.go) · [aivision-cli/internal/deploy/compose/project.go](../../aivision-cli/internal/deploy/compose/project.go) · [aivision-cli/internal/deploy/generate/product.go](../../aivision-cli/internal/deploy/generate/product.go)
   - Current frontend upgrade script generator: [ai-vision/vfe/src/pages/about/UpgradeGuide.tsx](../../ai-vision/vfe/src/pages/about/UpgradeGuide.tsx)
   - Current upgrade smoke test: [deploy/tests/release_upgrade_smoke.py](../../deploy/tests/release_upgrade_smoke.py)
