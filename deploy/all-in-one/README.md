# Linux All-in-One

The All-in-One image runs the frontend, backend, ingest gateway, diagnosis engine, and data backend alongside an embedded seekdb instance. One process owns `pylibseekdb`. The backend, diagnosis engine, and data backend share its local MySQL Unix socket. The image and CLI are specific to a Linux architecture.

## Qualify the Personal Edition in CI

Stable and RC tags include Personal Edition. For a Daily candidate run, select
`personal_edition=true` and `publish=false` in the product release workflow.
The two native Linux jobs consume the same frozen distributed base
and produce an amd64 and an arm64 bundle. Each job verifies archive format and
identity and installs the bundled CLI and Docker payload. After registration, it
runs the packaged `--sample-trace` command in a terminal and checks the Trace
link against the new personal Space. It also checks native memory ingestion and
readback, a persisted rule diagnosis, clean shutdown, and same-volume recreation.
The final acceptance includes both passed
receipts and a single checksum inventory for the release. Use the hosted job
receipts for each architecture when recording qualification.

The user-facing bundle contains `install-all-in-one.py`, `sample-trace.py`, an
architecture manifest, the matching Linux CLI, and gzip and zstd archives of
the same image. Use `--from-dir` with the qualified candidate directory for
an offline install. A published version is accessed with `--tag` and its exact
versioned tag, such as `v0.6.0` or `v0.6.0-rc.1`. Automatic discovery prefers a
compatible published Stable release, then falls back to a compatible Daily or
legacy preview. Select an RC by its exact tag. Both install routes validate the manifest and SHA-256 before loading the
selected archive. A fresh installation stores its state in a named Docker volume.

Historical telemetry imports are disabled by default. The installer forwards
`AIVISION_TELEMETRY_IMPORT_ENABLED` and the import worker settings from its
environment to the container. The embedded backend runs as a single replica.
For a window older than the installed native trace history origin, set
`AIVISION_NATIVE_TRACE_HISTORY_START` to a UTC RFC3339 timestamp at or before the
start of the window when installing or recreating the container with the same
volume. The supervisor saves an earlier origin only if the scan fits within
`AIVISION_NATIVE_TRACE_MAX_WINDOWS` (default 120 windows of 31 days), including
`AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS` (default 300 seconds). The installer
forwards both settings. The earlier origin applies to all Spaces and persists
after subsequent recreations without a history origin override. Reuse any custom
window limit and skew settings when recreating the container.

## Upgrade an existing Personal Edition instance

[seekdb 1.4.1 changes the local storage format](https://docs.seekdb.ai/seekdb/releasenote-v1.4.1/).
The candidate installer migrates from `pylibseekdb 1.4.0.post2` to
`1.4.1.post3`. The published v0.8.1 kit still contains the old engine.
Use the installer and image from the same verified target bundle. Check the
target Release for qualified platforms and upgrade paths before production use.

The source must be a healthy installer-managed v0.7.1, v0.8.0 or v0.8.1
container with a local volume. The installer checks
the published source image config, target manifest and image, both wheel
versions, architecture, ownership, exclusive volume use and loopback ports.
The active mount determines which data to migrate.

| Installation history | Active source volume | Stopped source after logical cutover |
| --- | --- | --- |
| Direct installation | `<name>-data` | `<name>-before-upgrade` |
| Completed upgrade to v0.8.1 | `<name>-data-v0-8-1` | `<name>-before-seekdb-upgrade` |

For the second path the v0.8.1 container and volume must identify the same
previous source. The installer preserves the earlier `<name>-before-upgrade`
container and `<name>-data` volume if present. Both may already have been
retired. A partial backup, conflicting identity or pending upgrade blocks
migration. Finish any pending recovery with the installer that started it.

The supported data set is the application's base tables. The installer
rejects views and incomplete exports. Custom databases, database users
and grants are outside this migration.

Keep an independent backup. Record the account, project, Agent settings,
Trace IDs and Web and OTLP ports. Leave the instance running for preflight.
Allow free volume space of at least three times the size of `/data` plus the
larger of 20% of that size or 1 GiB. SQL expansion and growth of the new
database can require more. Budget image and download space separately.
Do not prune Docker resources or attach other containers during migration.

Verify the installer against the bundle's `SHA256SUMS`. On the original host,
use the existing instance name and a new path for the optional private report.

```sh
python3 "$candidate_dir/install-all-in-one.py" --from-dir "$candidate_dir" \
  --upgrade --name aiv-all-in-one --migration-report "$HOME/seekdb-migration.json"
```

For a published target with the new engine, replace `--from-dir` and its
argument with `--tag` and the exact versioned tag. The maintenance window
includes the following operations.

1. Stop the active source cleanly to quiesce application writes and schema
   changes. Mount its volume read-only in a copy helper. Copy only
   `seekdb` to `<name>-upgrade-work`. Stage the other files, including
   `settings.json` and the SigNoz metastore, in `<name>-upgrade-dump`.
2. Run `pylibseekdb.dump` from the original image on the working copy. Export
   `aivision`, `signoz` and `agentlens` in one consistent snapshot. Run
   `pylibseekdb.restore` from the target image with the transfer volume
   read-only and an empty `<name>-data-seekdb-1-4-1` volume. Neither physical
   source directory is mounted in the new engine's containers.
3. Before starting any application migrations, compare the running engine
   versions, database and table definitions, table lists and exact per-table
   row counts. The optional `0600` JSON report records these inventories and
   definition hashes. It contains no SQL or row values. It describes this
   checkpoint only. Application migrations and subsequent writes can change
   the inventories.
4. Run the candidate on the new volume on an internal network without
   published ports. Require health and a clean shutdown. Remove temporary
   helpers and scratch volumes, check exclusive mounts and recheck the ports.
   **Cutover commits when the stopped source is renamed from
   `<name>-upgrading` to the backup name in the table above.** Only then start the new
   container with the original name, ports and installed telemetry options.

### Recovery and cleanup

A failure before cutover triggers automatic recovery. After an interruption
or failed restart, wait for the previous installer to exit, free the original
ports and run the same installer locally.

```sh
python3 "$candidate_dir/install-all-in-one.py" --recover-upgrade --name aiv-all-in-one
```

- While `<name>-upgrading` exists, recovery removes its helpers and checks
  ownership and use before deleting unpublished migration volumes. It reclaims
  space before restarting the same source on its active volume. Keep that volume, resolve
  any startup error and retry recovery if necessary.
- After the logical cutover rename, recovery only resumes the committed target.
  Preserve all volumes if startup fails. The target might already
  have accepted new writes. **Never start the cold backup or run an older
  installer with this name.** If the active container has been removed,
  recreate it with the target kit, the same name, ports and custom telemetry
  options, omitting `--upgrade`. It selects `<name>-data-seekdb-1-4-1`.
- The export and restore helpers suppress SQL diagnostics. Before removing
  a failed application check container, the installer tries to save
  `$HOME/aiv-<name>-upgrade-*.json` with permissions `0600`. This contains
  recognized startup events and error classes, health, out-of-memory status
  and the exit code (`null` if still running). A report failure does not
  prevent recovery.

Sign in with the original account. Check the Space, project, Agent settings,
pricing, diagnosis records and recorded Traces. Ingest and read a new Trace
with the original SpaceKey. Repeat these checks after recreation. Only after
verification and your backup retention period, confirm the active `/data`
mount with `docker inspect <name>`. Retire backups in pairs, oldest first,
using the container and volume names above. Deleting a backup volume
permanently removes its data.

### Reproduce the upgrade check

On an isolated native Linux amd64 Docker host with Python 3.11+ and `zstd`,
run the following from the repository root. Use a temporary filesystem with
room for the downloaded bundle and both image archive formats. The fixture
uses the product's Docker archive builder with the classic image store.

```sh
work=$(mktemp -d)
python3 -m pip download --no-deps --only-binary=:all: --platform manylinux_2_28_x86_64 \
  --python-version 311 --abi cp311 --dest "$work" pylibseekdb==1.4.1.post3
python3 deploy/all-in-one/seekdb_migration_smoke.py \
  --rehearsal-wheel "$work"/pylibseekdb-*.whl --receipt "$work/seekdb.json"
```

The rehearsal verifies the pinned v0.8.1 release checksums and wheel,
replaces the wheel on that application image and packages a local test kit
with the current installer. It retains the v0.8.1 product identity and CLI.
Never publish this fixture. To test a complete candidate, replace
`--rehearsal-wheel` and its argument with `--target-dir "$candidate_dir"`.
Use `--source-dir` for offline release files. Choose a fresh receipt path.

To rehearse two consecutive upgrades, add `--v080-dir "$v080_dir"` with the
published v0.8.0 bundle. The test uses the official v0.8.1 installer for the
first upgrade, then creates the account and Traces on the v0.8.1 volume.
It additionally injects a failing Django migration and interrupts the
installer just before logical cutover. Each recovery must keep the first
backup stopped and restore the newer v0.8.1 writes.

The test creates a synthetic project, changes Agent settings and sends
successful and failed OTLP Traces. It injects a hidden file in the empty
target and, separately, invalid SQL after a complete dump. Each refusal must
restore reads and settings writes on the original container. After a successful
upgrade it checks both Traces, writes a third with the original SpaceKey,
kills the target and exercises forward recovery. It kills and removes the
container, verifies that the current installer rejects the old image, then
recreates the target. It checks the original account, project, settings and
each Trace ID, operation and status. The receipt includes synthetic IDs,
elapsed times, the retained and active volumes, image identities and both
database inventories. Keep receipts and logs outside the checkout.

The broader release upgrade check also covers both historical releases
on each qualified native architecture. For example, on Linux amd64 use a
new receipt path and a complete target directory.

```sh
python3 deploy/all-in-one/upgrade_smoke.py --source-tag v0.7.1 \
  --target-dir "$candidate_dir" --architecture amd64 --receipt /tmp/upgrade-071-amd64.json
```

Use `--source-dir` instead of `--source-tag` for trusted offline source assets.
The check creates two disposable instances in sequence. On the first, it
verifies that mismatched ownership, a shared volume and insufficient space
block an upgrade without a restart.
The space test measures a small tmpfs to avoid filling the host disk. The
test resolves the sole `core` migration leaf in the candidate image using
Django's migration loader without a database connection. It injects a failing
migration after that leaf and requires the abort marker. A missing or ambiguous
leaf fails the check. Separate upgrades exercise a readiness timeout and an
installer interruption.
After each recovery it checks the original container, settings, private
diagnostics, saved records and authenticated reads and writes. It then upgrades
and recreates the instance. On the second instance it interrupts the installer
immediately before the cutover rename and verifies recovery of the original.
It retries, interrupts immediately after the rename and verifies that recovery
resumes the committed container. Both paths check non-default Agent settings,
telemetry and retained Traces, and use the original SpaceKey to ingest and read
a new Trace after recovery, upgrade and recreation. A successful run removes
its resources. A failed run leaves its uniquely named resources for inspection.

## Prepare an offline candidate from a qualified release build

Use the exact source checkout, `release-assets-<attempt>` directory, and `candidate-acceptance.json` from a successful product workflow. Keep the assets as downloaded. The preparation command checks the frozen acceptance, resolves each of the five image indexes to its target Linux manifest and config digest, and stages files from the exact locally loaded images. The backend and diagnosis images must share the pinned Python 3.11 Bookworm base. Preload that base and the accepted images for the selected architecture.

Build the supervisor and seekdb owner as shown below. Pass the two pinned PyPI wheels for the selected architecture. This example targets Linux ARM64. Stable, RC, and Personal Edition-enabled Daily builds stage both archive formats and the product installer. Historical distributed-only Daily inputs produce a gzip-only compatibility bundle. The existing `prepare-daily` and `package-daily` commands accept all three channels.

```sh
python3 deploy/all-in-one/build.py prepare-daily \
  --architecture arm64 --daily-assets "$release_assets" --acceptance "$acceptance" \
  --base "$python_base" --wheel "$seekdb_wheel" --pymysql-wheel "$pymysql_wheel" \
  --supervisor "$platform_supervisor" --db-owner "$platform_db_owner" --context "$context"

python3 deploy/all-in-one/build.py build \
  --context "$context" --tag "aiv-all-in-one:${product_version}-arm64" --archive "$image_archive"

python3 deploy/all-in-one/build.py package-daily \
  --daily-assets "$release_assets" --acceptance "$acceptance" --archive "$image_archive" \
  --output "$candidate_dir"

python3 /path/to/install-all-in-one.py --from-dir "$candidate_dir"
```

Use a fresh candidate directory and local image tag. Retain the context and image build receipts alongside the architecture-specific archive, manifest, CLI, and checksums. The bundle retains the frozen release identity and CLI bytes. Qualify the embedded database separately from the distributed artifact smoke. Check startup, Agent onboarding, trace, native memory and diagnosis readback, shutdown, and same-volume recreation on each intended Linux architecture.

## Reproduce the audited 1108 native prototype

The historical prototype uses the audited 1108 native application payload with the lib64 deduplication fix and its pinned Python base. The commands below describe that frozen input and how to build the two local launchers.

Build the supervisor with Go 1.25 on any supported build host. Build the database owner on the target Linux architecture with the Python 3.11 headers and shared library from the pinned Bookworm runtime. For ARM64, set `GOARCH=arm64` and use the ARM64 runtime for the owner build.

```sh
mkdir -p /tmp/aiv-all-in-one-build
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 GO111MODULE=off go build \
  -trimpath -ldflags='-s -w' -o /tmp/aiv-all-in-one-build/aivision-all-in-one ./deploy/all-in-one
cc -std=gnu11 -O2 -Wall -Wextra -Werror $(python3-config --embed --cflags) \
  deploy/all-in-one/seekdb-owner/main.c $(python3-config --embed --ldflags) \
  -o /tmp/aiv-all-in-one-build/aivision-seekdb
```

Use `build.py prepare --help` for the input paths. It verifies the deduplicated 1108 Docker archive and both pinned wheels, then stages the selected files and compiled launchers. Use `build.py build --help` to assemble a local image and save a compressed Docker archive with its SHA-256 and byte count. The image build installs Debian nginx and tini. An already loaded exact Python base can be passed with `--base`. For ARM64, pass `--architecture arm64` to `prepare`, use the original audited 1108 ARM64 bundle and the matching seekdb wheel, and let `build` select the pinned ARM64 Python base or pass a verified local copy with `--base`. Preparation removes the duplicate `lib64` files only after confirming their contents and modes match the canonical `lib` files.

Run `prepare` on a host with GNU binutils for the target ELF formats. Pass
`--strip-amd64` with a GNU strip executable that supports Linux x86-64. For
ARM64 preparation, also pass `--strip-arm64` with a GNU strip executable
that supports Linux ARM64. For example, on Debian ARM64 use the native
`strip` for ARM64 and `x86_64-linux-gnu-strip` for x86-64.

Preparation removes debug data from the reviewed third-party Python libraries
in the backend and AgentLens. It verifies the original wheel `RECORD` entries,
checks the ELF runtime content and refreshes the entries for the changed
files. Both server architectures still carry both Linux Agent installer
providers. Preparation also removes debug data from the CPython libraries in
their shared x86-64 installer. The context receipt records the tool versions
and before/after file hashes and sizes. Prepare a new context when moving from
a build made before this step.

## Prepare dual-format preview assets

`repack.py` takes a trusted dual-architecture preview asset directory, including
its two manifests, gzip image archives, gzip Agent CLI archives, and
`SHA256SUMS`. When the input comes from a private GitHub Release, authenticate
the downloaded asset identities against GitHub before repacking. Use the
installer and sample Trace helper from the same reviewed Skills checkout.
The packaging host needs Python and the `zstd` CLI.

```sh
python3 deploy/all-in-one/repack.py \
  --source "$verified_assets" --output "$candidate_dir" \
  --release-tag "$preview_tag" \
  --installer "$skills_checkout/skills/aivision-deploy/scripts/install-all-in-one.py" \
  --sample-trace "$skills_checkout/skills/aivision-deploy/scripts/sample-trace.py"
```

Assign a new preview tag and use a fresh output directory whose parent exists.
Both gzip image archives and both CLI archives retain their original bytes.
The command verifies that each `.tar.zst` decodes to the same Docker tar, adds
its name, size, and digest to the corresponding manifest, and writes a new
`SHA256SUMS`. Retain the JSON printed to stdout with the qualification record
to identify the source preview and both Docker tar hashes.

Qualify the exact staged directory with `install-all-in-one.py --from-dir` on
native Linux x86-64 and ARM64 Docker hosts. Confirm the selected platform and
format, a healthy container, and a sample Trace visible in the UI. Exercise
the explicit gzip path or an older gzip-only preview with the same installer.
The resulting archive size measures download bytes. The image ID and base
release in the manifest identify the original runtime payload.

## Run locally

The commands below show the x86-64 artifact. For ARM64, use the ARM64 archive and the tag from its build receipt.

```sh
docker load -i /path/to/aiv-all-in-one-prototype-linux-amd64-health.tar.gz
docker network create aiv-aio-local
docker volume create aiv-aio-data
docker run -d --name aiv-aio-local --network aiv-aio-local \
  --cpus 2 --memory 6g --ulimit nofile=65536:65536 --ulimit core=0 \
  --stop-timeout 120 -v aiv-aio-data:/data \
  -p 127.0.0.1:5174:5174 -p 127.0.0.1:4318:4318 \
  aiv-all-in-one:prototype-20261113-amd64
```

Open `http://127.0.0.1:5174` after Docker reports the container healthy. The database uses a Unix socket. The example publishes the web and OTLP endpoints to host loopback. Keep the prototype on a dedicated bridge network because seekdb needs a network interface other than loopback to initialize. For custom host ports, set `AIVISION_PUBLIC_BASE_URL` and `AIVISION_OTLP_INGEST_ENDPOINT` to the actual published origins. Add a loopback mapping for container port 4317 if the local client sends OTLP/gRPC.

The `/data` volume stores seekdb, the SigNoz metastore, application logs, and generated settings. Stop the container before replacing it and attach the same volume to retain local state. Prototype validation uses a fresh volume, then recreates the container and reads back the retained Trace and diagnosis. Version upgrades and backup recovery need their own verification.
