---
rfc: null
title: "Simplify Docker deployment upgrades into a single-command workflow"
kind: feature
status: draft
implementation_status: not_started
created: "2026-12-11"
decision_record: null
---

# Simplify Docker deployment upgrades into a single-command workflow

This proposal is a draft for discussion in [#292](https://github.com/antgroup/ai-vision/issues/292). Maintainers assign the RFC number. Nothing described here is implemented. Every check in [Validation and implementation scope](#validation-and-implementation-scope) is planned, not executed.

## Problem and goals

### Current state

Upgrading an existing Docker-based AI Vision deployment (default Go Docker runtime or CLI-managed Compose) preserves persistent data reliably at the storage and container lifecycle layers, but the end-to-end operator workflow remains heavily fragmented:

1. **Multi-step manual orchestration.** `aiv release` currently implements only `aiv release prepare` ([release.go](../../aivision-cli/internal/cli/release.go)), which downloads and verifies a release kit and writes a six-key `upgrade.vars.yaml`. Operators still perform six manual steps: back up data, run `aiv release prepare`, open `/about` and run a copied shell/Python preflight + `gauge` + `cast` block while entering `AIV_WORKDIR`, `AIV_NAMESPACE`, and `AIV_BLUEPRINT`, run a separate `curl` + `jq` version verification block, invoke `install-prepared-cli.sh` with the exact permanent `aiv` path, and re-verify `PATH` in a fresh terminal.
2. **Upgrade safety logic is embedded inside the React frontend.** Over 1,000 lines of Python and Bash preflight, blueprint retention, and verification scripts are maintained as template literals inside [upgradePreflight.ts](../../ai-vision/vfe/src/pages/about/upgradePreflight.ts), [upgradeInputs.ts](../../ai-vision/vfe/src/pages/about/upgradeInputs.ts), and [upgradeVerification.ts](../../ai-vision/vfe/src/pages/about/upgradeVerification.ts). This imposes extra host dependencies (`python3`, `jq`, `bash`) on top of the standalone Go `aiv` binary and exposes raw diagnostic code directly to operators.
3. **Existing deployment metadata is not reused for discovery.** `aiv` already persists `state/meta.json`, `state/vars.json`, `.compose-state.json`, `.compose-cli.json`, and container labels (`io.aivision.product=aivision`), yet operators must manually re-supply deployment selectors during upgrades.
4. **Extended downtime during image pulls.** In [cast.go](../../aivision-cli/internal/deploy/runtime/cast.go), `Deploy()` calls `stopProductConsumers()` before iterating components and executing their `preStart` image pull hooks, keeping the platform offline while new images download.
5. **No built-in backup helper and no in-place upgrade path for Personal All-in-One.**
   - [database-design.md](../../ai-vision/database-design.md) states that schema changes cannot safely roll back through reverse migrations and require backups, yet `aiv` provides no built-in pre-upgrade backup command.
   - For single-container Personal All-in-One ([install-all-in-one.py](../../deploy/all-in-one/install-all-in-one.py)), the installer stamps `io.aivision.all-in-one.release` onto the named `/data` volume and rejects cross-version reuse, even though [main.go](../../deploy/all-in-one/main.go) already reads persisted `/data/settings.json` and runs idempotent migrations and bootstrap on startup. All-in-One images are also published only as Release tar archives rather than an OCI registry image.

### Who is affected

- **Self-hosted team operators** running the six-container Docker or CLI-managed Compose stack who want safe, predictable upgrades without copying multi-page scripts or troubleshooting manual selector mismatches.
- **Individual and lightweight server users** running Personal All-in-One who expect a standard single-command Docker upgrade that retains `/data`.
- **Maintainers** who currently maintain parallel upgrade checks across TypeScript template strings, Go CLI code, shell scripts, and documentation.

### Goals

1. **Single-command upgrade for managed Docker and Compose deployments.** Converge discovery, kit verification, preflight, image pre-pull, guarded deployment, `/api/v1/version` verification, and atomic CLI replacement into `aiv upgrade [version]` without weakening any existing safety gate.
2. **Zero extra host dependencies for standard upgrades.** Implement preflight, version verification, and CLI replacement natively in Go inside `aiv`, removing the `python3` and `jq` requirements for standard upgrades.
3. **Shorter downtime and safer failure recovery.** Pre-pull verified target service images before stopping running application containers, and provide an integrated pre-upgrade backup workflow with explicit rollback instructions.
4. **In-place single-command Docker upgrade for Personal All-in-One.** Publish multi-arch All-in-One OCI images and enable safe upward `/data` volume upgrades with automatic pre-migration snapshots.

### Non-goals

- Triggering host Docker mutations from the Web backend (the backend container intentionally does not mount `/var/run/docker.sock`).
- Automatic conversion across deployment drivers (default Docker ↔ Compose) or across database engines (OceanBase CE ↔ seekdb).
- Automatic database schema downgrade without restoring from a pre-upgrade backup.
- Changing Kubernetes upgrade workflows in Phase 1 (Kubernetes support can be layered onto the same CLI contract in a follow-up once Docker/Compose semantics are validated).

## Facts the design depends on

Each item below was verified against `develop` (`43a42703`) on 2026-12-11.

| Area | Fact | Consequence for the design |
|---|---|---|
| Release kit preparation | `aiv release prepare` downloads `SHA256SUMS`, `release-manifest.json`, `release-images.vars.yaml` or `release-seekdb.vars.yaml`, and the host CLI archive from `antgroup/ai-vision`, validates all SHA-256 digests and manifest identity, writes a six-key `upgrade.vars.yaml`, checks `./aiv --version`, and emits `install-prepared-cli.sh`. [release.go](../../aivision-cli/internal/cli/release.go) · [release_vars.go](../../aivision-cli/internal/cli/release_vars.go) · [install-prepared-cli.sh](../../aivision-cli/internal/cli/install-prepared-cli.sh) | `aiv upgrade` can reuse this exact verification package as its Phase A staging step before handing off execution to the verified target CLI. |
| Config precedence & persistence | `buildApp()` layers `blueprint config.vars < state/vars.json < --vars-file < AIV_VAR_* < --var / --ob-*`, and `Deploy()` persists `a.Overrides` to `state/vars.json` (mode `0600`) and metadata to `state/meta.json`. [state.go](../../aivision-cli/internal/state/state.go) · [cast.go](../../aivision-cli/internal/deploy/runtime/cast.go) | Passing `--reset-vars --vars-file <verified saved.json>` plus explicit `--var` flags for the six release pins and pinned `OB_IMAGE` prevents ambient `AIV_VAR_*` drift while preserving every saved port, secret, and mount. |
| Ownership & container labels | Default Docker labels product containers with `aivision.forge.namespace`, `aivision.forge.component`, `io.aivision.product=aivision`, and `io.aivision.component=<role>`. CLI-managed Compose records `.compose-state.json`, `.compose-cli.json`, and immutable bundles under `state/compose/bundles/`. [cast.go](../../aivision-cli/internal/deploy/runtime/cast.go) · [project.go](../../aivision-cli/internal/deploy/compose/project.go) | `aiv upgrade` can discover active/stopped instances directly from Docker labels and default workdir state without guessing or mixing ownership between Docker and Compose. |
| Graceful shutdown gates | For `metadata.product: aivision`, `stopProductConsumers()` stops components in reverse dependency order (`frontend` `SIGQUIT` 30 s, `diagnosis` `SIGTERM` 300 s, `backend`/`ingest-gateway`/`data-backend` `SIGTERM` 60 s), requires `ExitCode == 0 && !OOMKilled`, and records pending container IDs under `state/lifecycle-stops/`. [lifecycle.go](../../aivision-cli/internal/deploy/runtime/lifecycle.go) | `aiv upgrade` must preserve these exact shutdown gates and never bypass a pending stop record; bare `docker compose up -d` cannot replace this lifecycle for the six-container stack. |
| Image pull ordering | `Deploy()` runs `stopProductConsumers()` at line 55 before component `preStart` pull hooks run inside the startup loop. [cast.go](../../aivision-cli/internal/deploy/runtime/cast.go) | Pre-pulling the five verified target digests before `stopProductConsumers()` avoids holding the platform offline during network downloads and leaves the running stack untouched if a pull fails. |
| Managed datastore pinning | `datastore.go` resolves default `OB_IMAGE` when unset (`oceanbase/oceanbase-ce:latest` or pinned seekdb digest), and `release-dependencies.json` pins the upstream `signoz-ob` digest per product release. [datastore.go](../../aivision-cli/internal/deploy/runtime/datastore.go) · [release-dependencies.json](../../deploy/config/release-dependencies.json) | Preflight must inspect the running managed database container's immutable `RepoDigests` / image ID and pass `--var OB_IMAGE=<digest>` so an upgrade never unintentionally mutates the database engine image. |
| Frontend preflight & verification | [upgradePreflight.ts](../../ai-vision/vfe/src/pages/about/upgradePreflight.ts) checks container identity, networks, published ports, writable `/var/lib/signoz` bind mount, named DB volumes, and DB connection strings across `backend`, `diagnosis`, and `data-backend`. [upgradeVerification.ts](../../ai-vision/vfe/src/pages/about/upgradeVerification.ts) validates `/api/v1/version` against `release-manifest.json`. | All of these checks are deterministic JSON/HTTP/Docker inspections that port cleanly into Go packages inside `aivision-cli` and can be verified against the exact negative cases in [release_upgrade_smoke.py](../../deploy/tests/release_upgrade_smoke.py). |
| Native private distribution | `distribution.NativeOnly` (`-tags native_distribution`) disables public GitHub downloads in `cmdRelease` and standalone `--compose-file` workflows. [release.go](../../aivision-cli/internal/cli/release.go) | `aiv upgrade` must respect `distribution.NativeOnly` by refusing public GitHub downloads and accepting only a verified local kit (`--from-dir`). |
| All-in-One volume & startup | [main.go](../../deploy/all-in-one/main.go) loads persisted `/data/settings.json` and runs seekdb, SigNoz, Collector, Django (`docker-entrypoint.sh` including `migrate`), `backend-bootstrap`, AgentLens (Alembic migrations), and Nginx. [install-all-in-one.py](../../deploy/all-in-one/install-all-in-one.py) enforces `io.aivision.all-in-one.release == tag` on the `/data` volume. | Replacing the exact-tag lock with a versioned `/data/version.json` and pre-migration snapshot inside `main.go` unlocks safe upward in-place upgrades without breaking single-container isolation. |

## Proposal

### Summary

| Capability | Today (`develop` `43a42703`) | Proposed |
|---|---|---|
| Managed Docker / Compose upgrade | `aiv release prepare` + copied 1,000-line Web script + manual `curl/jq` + `install-prepared-cli.sh` | Single command `aiv upgrade [version]` with auto-discovery, native Go preflight, pre-pull, guarded apply, version check, and CLI self-replacement |
| Host runtime requirements for upgrade | `docker` + `python3` + `jq` + `bash` + `aiv` | `docker` + `aiv` only |
| Image pull downtime | Stopped during image downloads | Images pre-pulled by digest before stopping running containers |
| Pre-upgrade backup | Manual operator runbook | `aiv backup` and `aiv upgrade --backup` with timestamped snapshot and explicit rollback command |
| Web `/about` upgrade guide | Multi-selector form emitting Python/Bash scripts | Concise single-line `aiv upgrade vX.Y.Z` command, schema-change notice, and collapsed legacy fallback |
| Personal All-in-One upgrade | New container + new volume only (`io.aivision.all-in-one.release` lock) | Multi-arch GHCR OCI image + upward `/data` volume upgrade with automatic `/data/backups/<old-version>/` snapshot (`docker compose pull && docker compose up -d`) |

### Phase 1 (Core): `aiv upgrade [version]` and simplified `/about`

#### 1. Command-line contract

```bash
# Auto-discover the sole local deployment and upgrade to the latest published Stable release
aiv upgrade

# Upgrade to an explicit Stable, RC, or Daily tag
aiv upgrade v0.8.0

# Upgrade from a pre-verified offline / private release kit directory
aiv upgrade --from-dir /path/to/aiv-release-v0.8.0

# Disambiguate when multiple namespaces or custom workdirs exist
aiv upgrade v0.8.0 --namespace aivision --workdir ~/.aivision/forge

# Operational controls
aiv upgrade v0.8.0 --dry-run          # Discovery + kit verification + Go preflight only (no mutation)
aiv upgrade v0.8.0 --yes              # Skip interactive confirmation after printing the plan
aiv upgrade v0.8.0 --no-cli-replace   # Keep the existing permanent aiv binary untouched
aiv upgrade v0.8.0 --base-url URL     # Override the auto-detected /api/v1/version endpoint
```

When `[version]` is omitted (and `--from-dir` is not supplied), `aiv upgrade` resolves the latest published Stable release from `https://api.github.com/repos/antgroup/ai-vision/releases/latest` (rejecting drafts, prereleases, and non-official redirects) and compares it against the discovered deployment's installed `product_version`. If the deployment is already on that exact version and all five container image digests match `release-manifest.json`, `aiv upgrade` reports up-to-date and exits `0` without restarting containers.

#### 2. End-to-end execution pipeline

```text
[Host aiv]
  1. Discover deployment instance (Docker labels + workdir state)
  2. Resolve target release & stage verified kit (or validate --from-dir)
  3. Re-exec verified target aiv:  <kit>/aiv upgrade --apply --kit <kit> ...
         │
         ▼
[Target aiv]
  4. Native Go preflight (containers, mounts, volumes, networks, ports, DB DSNs, OB_IMAGE pin)
  5. Display concise upgrade summary & request single confirmation (unless --yes / --dry-run)
  6. Pre-pull all 5 verified target service images by @sha256 digest (stack still running)
  7. [Phase 2] Pre-upgrade backup (metastore, state, optional DB logical snapshot)
  8. Run guarded gauge + cast with saved vars + 6 release pins + pinned OB_IMAGE
  9. Verify /api/v1/version against release-manifest.json + check container health
 10. Atomically replace permanent host aiv binary (unless --no-cli-replace or externally managed)
```

##### Step-by-step design details

1. **Auto-discovery (`internal/deploy/upgrade/discover.go`).**
   - Query Docker containers with label `io.aivision.product=aivision` and scan `<workdir>/*/state/` (defaulting to `~/.aivision/forge`).
   - Correlate container ownership labels (`aivision.forge.namespace` vs. `com.docker.compose.project`) with state markers (`meta.json` vs. `.compose-state.json` + `.compose-cli.json`) via existing `compose.Ownership()`.
   - Infer `target` (`docker` or `compose`), `namespace`, `workdir`, `database` (`ce` or `seekdb`), `blueprint` (`(built-in)` or recorded custom blueprint path), and reachable local Web endpoint (`http://127.0.0.1:<FE_PORT>` or configured `BIND_ADDR`/`FE_PORT`).
   - **Single-instance default:** if exactly one valid instance exists, select it automatically.
   - **Multi-instance / ambiguous hosts:** if more than one instance exists and `--namespace` was not passed, refuse to guess, list discovered namespaces with their driver/datastore/version, and prompt or instruct the user to pass `--namespace`.
   - **Standalone Compose files (`--compose-file`):** never silently adopted by auto-discovery; see [Open questions](#open-questions-and-related-records).

2. **Kit verification and re-exec handoff (`internal/cli/upgrade.go`).**
   - Factor the download, checksum, manifest, binary extraction, and six-key `upgrade.vars.yaml` logic in [release.go](../../aivision-cli/internal/cli/release.go) into a reusable internal package (`internal/releasekit`).
   - Support `--from-dir <dir>` to verify and consume an already-prepared or air-gapped kit directory without making outbound GitHub requests. Under `-tags native_distribution`, `--from-dir` is the sole permitted source.
   - Once the target `aiv` binary is extracted and passes SHA-256 + `--version` checks, the host CLI hands off control via `exec` (`<kit>/aiv upgrade --apply --kit <kit> --host-cli <resolved-path> ...`).
   - **Why re-exec matters:** new releases may add blueprint variables, tighten preflight invariants, or update health/shutdown logic. Running `--apply` from the verified target binary guarantees that preflight and lifecycle enforcement always match the target release, even when upgrading from an older `aiv`.
   - Clean up temporary staging directories on exit while retaining any created backup directory and any custom blueprint snapshot recorded under `state/upgrade-blueprints/`.

3. **Native Go preflight (`internal/deploy/upgrade/preflight.go`).**
   - Port every check currently in [upgradePreflight.ts](../../ai-vision/vfe/src/pages/about/upgradePreflight.ts) and [upgradeInputs.ts](../../ai-vision/vfe/src/pages/about/upgradeInputs.ts) into Go with zero `python3` or `jq` dependencies:
     - Verify `state/vars.json` (and `.compose-cli.json` / `.cli-vars.json` for Compose) agrees with live container ownership and state paths.
     - Verify container names (Docker), attached Docker networks, and exact published host port bindings match the target render.
     - Verify `/var/lib/signoz` is mounted writable from the exact same host bind source and named database volumes (`aivforge-ob-data-<ns>`, `aivforge-ob-config-<ns>`, or `aivforge-seekdb-data-<ns>`) match live mounts.
     - Compare effective database connection settings for `backend`, `diagnosis`, and `data-backend` in memory without ever printing secrets or DSNs to stdout/stderr or logs.
     - For managed databases, resolve the running database container's exact image ID and `RepoDigests` on the active Docker platform and pin `--var OB_IMAGE=<digest>`.
     - Ignore ambient `AIV_VAR_*` environment variables when constructing the upgrade override layer (reporting a clear warning if any `AIV_VAR_*` variables were detected in the shell).
     - For custom Docker blueprints, validate structural compatibility and retain a read-only content-addressed snapshot under `state/upgrade-blueprints/` upon confirmation.
   - Surface output cleanly: print one concise line (`✓ Preflight passed`) on success; on failure, abort before modifying any container and print the specific failed check plus concrete recovery steps.

4. **Pre-pull images before stopping consumers.**
   - After user confirmation and before calling `stopProductConsumers()`, pull all five verified `@sha256` target service images (skipping images already present locally for the target platform).
   - If any pull fails (network timeout, GHCR auth error, disk full), abort cleanly with zero impact on running containers.
   - This reduces service interruption from "download + stop + start + migrate" to "stop + start + migrate".

5. **Guarded apply and automatic post-upgrade verification.**
   - Invoke the existing `gauge` and `cast` lifecycle (retaining reverse-order graceful stops, exit-code/OOM checks, `state/lifecycle-stops/` gates, backend migrations, `configure_third_party_agents`, `bootstrap_signoz_integration`, `ORG_ID` discovery, and AgentLens Alembic migrations).
   - Immediately after `cast` succeeds, query `<base-url>/api/v1/version` using Go's `net/http` client and verify `expected` (`product_version`, `channel`, `source_sha`, `build_id`, `components["aivision-fe"]`, `components["aivision-be"]`) and observed `backend` build identity against `<kit>/release-manifest.json`.
   - Print a structured summary showing verified version, container health, retained volumes/metastore, and a reminder to verify a retained Trace in the UI or via `aiv query trace list`.

6. **Atomic CLI self-replacement (`internal/deploy/upgrade/selfupdate.go`).**
   - Resolve the host binary path passed via `--host-cli` (derived from `os.Executable()` + `PATH` lookup before re-exec).
   - Port the safety checks from [install-prepared-cli.sh](../../aivision-cli/internal/cli/install-prepared-cli.sh) into Go:
     - refuse to overwrite symlinks or binaries managed by package managers (print manual upgrade notice instead);
     - check `PATH` precedence so no earlier executable shadows the replaced binary;
     - stage in the target directory, verify SHA-256 and `--version`, back up the previous binary, and perform an atomic `os.Rename` with automatic revert on verification failure.

#### 3. Simplify Web `/about` (`ai-vision/vfe/src/pages/about/`)

- Update [UpgradeGuide.tsx](../../ai-vision/vfe/src/pages/about/UpgradeGuide.tsx) so the primary upgrade panel for Docker / Compose displays:
  - one copyable command: `aiv upgrade vX.Y.Z`;
  - a brief release notice (including whether the target release adds DB migrations or requires a maintenance window);
  - an expandable **Legacy CLI / manual steps** fallback for installations running an older `aiv` (such as `v0.6.x` or `v0.7.1`) that does not yet have `aiv upgrade`.
- Once `aiv upgrade` is shipped and qualified, remove the generated 1,000+ line Python/Bash script builders in `upgradePreflight.ts`, `upgradeInputs.ts`, and `upgradeVerification.ts`, keeping only a minimal bootstrap snippet for pre-upgrade legacy CLIs.

---

### Phase 2: Pre-upgrade backup and rollback guidance (`aiv backup` / `aiv upgrade --backup`)

Schema changes in Django and AgentLens are forward-only ([database-design.md](../../ai-vision/database-design.md)). To give operators confidence in a single-command upgrade:

1. **Add `aiv backup`** (and invoke it during `aiv upgrade` right after `stopProductConsumers()` so application writers are quiescent, controllable via `--backup` / `--no-backup` / `--backup-dir`):
   - Create a private (`0700`) timestamped directory under `<workdir>/<namespace>/backups/<timestamp>-pre-<target-version>/`.
   - Copy `state/vars.json`, `state/meta.json` (or `.compose-state.json` + active bundle), any retained custom blueprint, and `signoz-metastore`.
   - Record `backup-manifest.json` containing previous product version, exact running image digests for all five services + database, namespace, and creation time.
   - For managed OceanBase CE / seekdb, run a consistent logical dump of `aivision` and `agentlens` schemas (via the existing in-container SQL client / `mysqldump`-compatible client when available, or a documented fallback error if insufficient disk space is detected before starting). Telemetry (`signoz`) can be excluded by default or opted in via `--include-telemetry` due to size.
2. **Explicit rollback output:** Before executing `cast`, print the backup path and the exact restore sequence (stop services → restore DB/metastore → re-cast previous digests from `backup-manifest.json`). A future `aiv restore <backup-dir>` command can automate this path using the same `backup-manifest.json` contract.

---

### Phase 3 (Personal Edition): Single-command Docker in-place upgrade for All-in-One

For single-host personal users who want pure Docker tooling without managing `aiv` for server operations:

1. **Publish multi-arch All-in-One OCI images** (`linux/amd64`, `linux/arm64`) to `ghcr.io/antgroup/ai-vision/all-in-one:<version>` (and rolling `:latest` on Stable releases) alongside the existing offline `.tar.gz` / `.tar.zst` Release archives.
2. **Versioned `/data` volume lifecycle in [main.go](../../deploy/all-in-one/main.go):**
   - Persist `/data/version.json` (`product_version`, `release_tag`, `schema_generation`, `updated_at`) on first ready startup.
   - On subsequent boots, compare the image's embedded `release-manifest.json` version against `/data/version.json`:
     - **Same version:** normal restart (current behavior).
     - **Newer version (upward upgrade):** before starting SigNoz/Django/AgentLens, copy `/data/settings.json` and `/data/signoz` into `/data/backups/<old-version>-<timestamp>/` (keeping the container stopped with a non-zero exit if backup fails), then run the existing startup pipeline (seekdb → SigNoz → Collector → Django `migrate` → `backend-bootstrap` → AgentLens Alembic → Nginx). Update `/data/version.json` atomically only after all readiness checks succeed.
     - **Older version (downgrade):** fail fast with an explicit error pointing to `/data/backups/` unless the operator restores a matching backup.
   - Relax [install-all-in-one.py](../../deploy/all-in-one/install-all-in-one.py) so upward upgrades on an owned `<name>-data` volume are permitted while preserving the `io.aivision.all-in-one.instance` ownership guard.
3. **Standard single-command Docker upgrade:**
   Ship a minimal `compose.all-in-one.yaml` binding `aiv-data:/data`, allowing users to upgrade with:
   ```bash
   docker compose pull && docker compose up -d
   ```

## Alternatives and tradeoffs

1. **Keep the current `aiv release prepare` + Web-generated script workflow.**
   - *Pros:* Zero engineering effort.
   - *Cons:* High operator friction across six manual steps, fragile maintenance of 1,000+ lines of Python/Bash embedded inside TypeScript, unnecessary host dependencies (`python3`, `jq`), and downtime during image downloads.
2. **Recommend bare `docker compose pull && docker compose up -d` for the six-container stack.**
   - *Pros:* Familiar one-liner for Docker users.
   - *Cons:* Violates critical safety invariants of the six-container stack — reverse-order graceful shutdown with exit-code/OOM verification, `ORG_ID` runtime discovery between `backend` and `diagnosis`, isolated `seekdb` initialization, immutable digest verification, and `OB_IMAGE` pinning. Bare Compose is therefore a good fit for the single-container All-in-One edition (Phase 3), while the six-container stack should stay guarded by `aiv upgrade` (Phase 1).
3. **Add a one-click "Upgrade Now" button inside the Web UI.**
   - *Pros:* Zero terminal interaction.
   - *Cons:* Requires exposing host Docker control (`/var/run/docker.sock` or a privileged host agent) to the web backend, expanding the security blast radius and complicating crash recovery when the backend container itself restarts mid-upgrade.
4. **In-place upgrade without re-exec (always let the old host `aiv` apply the new release).**
   - *Pros:* Simpler process model.
   - *Cons:* An older CLI cannot enforce new preflight checks, new blueprint variables, or updated lifecycle hooks introduced in the target release (the exact limitation seen when upgrading from `v0.6.x` to `v0.7.x`). Re-execing the verified target CLI eliminates version-skew edge cases.

## Impact and compatibility

- **Backward compatibility of existing CLI commands:** `aiv release prepare`, `aiv gauge`, `aiv cast`, `aiv redeploy`, `aiv status`, and `install-prepared-cli.sh` remain supported so existing automation and manual air-gapped procedures do not break.
- **Data and resource identity:** Container names, Docker networks, named volumes (`aivforge-ob-data-<ns>`, `aivforge-ob-config-<ns>`, `aivforge-seekdb-data-<ns>`), `state/vars.json`, and `state/meta.json` remain fully compatible. No ownership migration between Docker and Compose occurs.
- **Upgrading from older versions (`v0.6.x` / `v0.7.1`) before `aiv upgrade` exists:** Users on versions without `aiv upgrade` bootstrap once (downloading the new `aiv` binary or running the collapsed legacy instructions on `/about`); every subsequent upgrade uses `aiv upgrade` directly.
- **Native private distribution (`-tags native_distribution`):** Rejects public GitHub downloads and operates strictly through `--from-dir <verified-kit>`.
- **Affected components:**
  - `aivision-cli` (`internal/cli/`, `internal/releasekit/`, `internal/deploy/upgrade/`, `internal/deploy/runtime/`, `internal/deploy/compose/`)
  - `ai-vision/vfe` (`src/pages/about/`)
  - `deploy/all-in-one/` and `.github/workflows/all-in-one.yml` / `release-images.yml` (Phase 3)
  - Documentation (`aivision-cli/README.md`, `docs/version-info.md`, `deploy/docker/README.md`, and user tutorials in `ai-vision-docs`)

## Validation and implementation scope

All validation items below are **planned** and have not yet been executed.

### Planned validation

1. **`aivision-cli` unit and contract tests (`go test ./...` and `make native-test`):**
   - Auto-discovery across single-namespace, multi-namespace, default Docker, CLI-managed Compose, OceanBase CE, seekdb, and custom blueprint layouts.
   - Native Go preflight negative tests covering every existing rejection scenario in [release_upgrade_smoke.py](../../deploy/tests/release_upgrade_smoke.py): changed metastore bind, read-only metastore mount, changed SigNoz/backend/diagnosis DB connection, changed container name/network/port, and `OB_IMAGE` drift.
   - Pre-pull failure test confirming running containers are never stopped or replaced when an image pull fails.
   - Re-exec handoff, `--dry-run`, `--from-dir` under `-tags native_distribution`, `/api/v1/version` validation, and atomic CLI self-replacement + rollback on failure.
2. **Cross-version Docker & Compose upgrade smoke (`deploy/tests/release_upgrade_smoke.py`):**
   - Execute `aiv upgrade` on live Linux `amd64` Docker hosts for both OceanBase CE and seekdb (default Docker and CLI-managed Compose), verifying retained user accounts, SpaceKeys, diagnosis records, historical Traces, post-upgrade OTLP ingestion, unchanged DB image digest, and replaced host `aiv` version.
3. **Frontend tests (`ai-vision/vfe/`):**
   - Update `pnpm test:version-info` and Playwright upgrade guide specs (`tests/e2e/upgradeGuide.spec.ts`) for the simplified single-command UI and legacy fallback.
4. **Backup/restore & All-in-One smoke (Phases 2 & 3):**
   - Verify `aiv backup` output permissions (`0700`), manifest completeness, and full rollback restore against a schema-changing upgrade fixture.
   - Run cross-version All-in-One `/data` volume upgrade smoke on `linux/amd64` and `linux/arm64` verifying snapshot creation, upward migration, downgrade rejection, and retained Trace/diagnosis readback.

### Phased delivery scope

- **Phase 1 (P0):** `aiv upgrade [version]` for default Docker and CLI-managed Compose (auto-discovery, kit verification, re-exec, Go preflight, pre-pull before stop, guarded `cast`, `/api/v1/version` check, CLI self-replacement) + simplified `/about` upgrade guide.
- **Phase 2 (P1):** `aiv backup` command, `--backup` integration inside `aiv upgrade`, and documented rollback procedure.
- **Phase 3 (P2):** Multi-arch All-in-One OCI image publication, `/data/version.json` upward upgrade lifecycle in `deploy/all-in-one/main.go`, and `compose.all-in-one.yaml`.

## Open questions and related records

1. **Default backup scope in Phase 2:** Should `aiv upgrade` back up `signoz-metastore` + state + `aivision`/`agentlens` logical DB dumps by default for managed datastores, while defaulting external OceanBase clusters to metastore/state backup + opt-in `--backup-db` (to avoid unexpected dump load on large shared clusters)?
2. **Offline / private kits in Phase 1:** Should `--from-dir <kit>` land in Phase 1 alongside online downloads so air-gapped and `native_distribution` environments immediately share the same `aiv upgrade` entry point?
3. **Standalone Compose (`--compose-file`):** Should `aiv upgrade --compose-file ... --compose-env-file ...` atomically back up and rewrite the six release keys in the operator's private `.env` file, or remain a follow-up outside Phase 1?
4. **All-in-One OCI image distribution:** Are there GHCR package size limits, retention policies, or release-gate requirements to settle before publishing `ghcr.io/antgroup/ai-vision/all-in-one`?
5. **Related records:**
   - Proposal discussion issue: [#292](https://github.com/antgroup/ai-vision/issues/292)
   - Current upgrade guide: [docs/version-info.md](../version-info.md)
   - Release versioning & cadence RFC: [RFC 0002](0002-versioning-and-releases.md)
   - RFC process: [RFC 0003](0003-rfc-and-adr-process.md)
   - Current CLI release kit implementation: [aivision-cli/internal/cli/release.go](../../aivision-cli/internal/cli/release.go)
   - Current frontend upgrade script generator: [ai-vision/vfe/src/pages/about/UpgradeGuide.tsx](../../ai-vision/vfe/src/pages/about/UpgradeGuide.tsx)
   - Current upgrade smoke test: [deploy/tests/release_upgrade_smoke.py](../../deploy/tests/release_upgrade_smoke.py)
   - Current All-in-One supervisor & installer: [deploy/all-in-one/main.go](../../deploy/all-in-one/main.go) · [deploy/all-in-one/install-all-in-one.py](../../deploy/all-in-one/install-all-in-one.py)
