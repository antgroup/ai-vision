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

Releases after v0.8.1 embed seekdb 1.4.1 (`pylibseekdb` 1.4.1.post3). v0.7.1,
v0.8.0 and v0.8.1 embed 1.4.0 (1.4.0.post2). The two versions store data in
different formats. The new engine cannot open an old directory, and it modifies
the directory even when it fails. The installer therefore moves the data
logically: the old engine exports it and the new engine imports it into an empty
volume. It accepts healthy, installer-managed v0.7.1, v0.8.0 and v0.8.1 instances
on Linux amd64 and arm64, including those that an earlier upgrade brought to
v0.8.1. It cannot upgrade to v0.8.1, which needs its own installer, and does not
combine data from two installations. Check the target Release for qualified paths
before using this on a production instance.

Keep the old instance running for preflight. Record an existing Trace ID and
the Web and OTLP ports. Allow a maintenance window for the export, the import,
migrations and two service starts. Keep an independent backup for disk failure.
Verify the new installer against the target Release's `SHA256SUMS`. Run it on
the original host with the existing name (default `aiv-all-in-one`) and the
exact tag of the target.

```sh
python3 install-all-in-one.py --upgrade --tag "$target_tag" --name aiv-all-in-one
```

For a verified offline bundle, replace `--tag "$target_tag"` with
`--from-dir /path/to/bundle`. Before stopping the service, the installer checks
both image identities, the `pylibseekdb` version in each image, ownership,
architecture, port bindings and available volume storage. Allow space for twice
the data size plus the larger of 20% or 1 GiB, in addition to image and download
storage. Do not start other containers on these volumes or prune Docker resources
during the upgrade.

| Phase | What happens | Original data |
| --- | --- | --- |
| `stop` | The original container becomes `<name>-upgrading` and stops cleanly, so nothing can write data or change the schema. | Stopped |
| `export` | The old image copies the database to a temporary volume, dumps that copy into `<name>-upgrade-export`, records the engine version and, for each table, its definition, row count, contents and next ID, then deletes the copy. | Mounted read-only |
| `import` | The new image rejects a destination that is not empty, restores the dump into `<name>-data-seekdb-1-4-1` and compares every table with the record. Then it copies the SigNoz metastore, `settings.json` and logs. | Not mounted |
| `check` | The new release runs its migrations on an isolated network without published ports, passes its health check and stops cleanly. | Not mounted |
| Cutover | The installer checks both original loopback ports, removes the export and renames `<name>-upgrading` to a backup name. | Kept, stopped |
| `start` | The new container starts with the original name, ports and telemetry options. | Kept, stopped |

**The rename to the backup name is the cutover point.** The installer prints
`Cutover committed` after it. Before the rename, any failure leads back to the
original container and volume. After it, the new instance may have accepted
writes, so recovery only goes forward. The backup container is
`<name>-before-upgrade`, or `<name>-before-seekdb-upgrade` for an instance that
an earlier upgrade already moved to `<name>-data-v0-8-1`.

The new image also protects itself. It writes `/data/seekdb-format` before it
first creates a database, and refuses to start on existing data without a
matching marker, before it changes anything there. This covers an old volume or a
file copy of one that is attached by hand. The comparison of the
three application databases stays in `/data/seekdb-migration.json`.

**Never run an older installer with this instance name after upgrading.**
It can recognize the original release label on an old volume and start it when
the active container is absent. Writes would then go to the old database. Use the
new installer for recovery and recreation.

### Recovery and cleanup

Before cutover, any failure triggers recovery of the original instance. If the
new release fails to start in the `check` phase, the installer first
tries to save `$HOME/aiv-<name>-upgrade-*.json` with permissions `0600` and
prints the path. The report contains recognized startup events and error
classes, health, out-of-memory status and the exit code (`null` if still
running). It excludes raw log messages and SQL. If the file cannot be
written, recovery continues.

If another process took either port during migration, free the original ports
before retrying recovery. After an interruption or a failed restart, wait for
the previous installer to exit and run the same installer locally.

```sh
python3 install-all-in-one.py --recover-upgrade --name aiv-all-in-one
```

While `<name>-upgrading` exists, recovery removes the upgrade helpers and
checks that the unpublished volumes belong to this upgrade and are unused.
It frees that space before restarting the original database. If the restart
fails, keep the original volume, resolve the startup error
and run the recovery command again. Retry the upgrade after recovery.
Once the backup name exists, recovery only resumes the
upgraded container. If that fails, preserve both volumes, inspect
`docker logs <name>` and resolve the startup error. Never restart the backup
over the active instance.

Sign in with the original account. Check the Space, Agent settings, model
pricing, diagnosis records and recorded Trace. Ingest and read a new Trace
with the original credentials. For later same-version recreation, use the
new installer without `--upgrade`, with the same name, ports and any custom
telemetry options. It selects the upgraded volume. Repeat both Trace checks.
Only after verification and your backup retention period, confirm the active
`/data` mount is `<name>-data-seekdb-1-4-1` with `docker inspect <name>`. You may
then remove the stopped backup containers and their volumes. Removing a backup
volume permanently deletes that cold backup.

### Reproduce the upgrade check

Run the drill on a native Linux host with Docker, a complete candidate directory
and new output paths. It accepts v0.7.1, v0.8.0 and v0.8.1 as the source.

```sh
python3 deploy/all-in-one/upgrade_smoke.py --source-tag v0.8.1 \
  --target-dir "$candidate_dir" --architecture amd64 \
  --receipt /tmp/upgrade-081-amd64.json --evidence /tmp/upgrade-081-amd64.jsonl
```

Use `--source-dir` instead of `--source-tag` for trusted offline source assets.
With `--through-dir`, a trusted v0.8.1 bundle first upgrades the source with its
own installer, as existing users did. `--evidence` records identities,
row counts, results and timings as JSON lines, without credentials.

The drill uses the real installers and containers. It creates an account, a
Business Space as the project, an Agent with changed settings, a successful and a
failed Trace, a pricing rule and a diagnosis. On a first instance it checks that
mismatched ownership, a shared volume and insufficient space block an upgrade
without a restart. The space test measures a small tmpfs to avoid filling the
host disk. Then it stops the upgrade in each phase:

- a full disk and a killed installer during the export
- a destination that is not empty, a truncated export, a full disk and a killed
  installer during the import
- a failing Django migration, a readiness timeout and a killed installer during
  the check

After each one it requires the original container and settings, no leftovers, and
authenticated reads and writes. Next it upgrades, compares the three
databases, reads every Trace with its operation names and statuses, and writes
another with the original SpaceKey. It kills the new container and resumes it,
then kills, removes and recreates it. It also offers the target image a file copy
of the retained volume, which must be refused unchanged.

A second instance interrupts the installer immediately before the cutover rename,
which restores the original, and immediately after it, which resumes the committed
container. A successful run removes its resources. A failed run leaves its
uniquely named resources for inspection.

The v0.8.1 release workflow ran an earlier form of this check for v0.7.1 and
v0.8.0. That step only applies to product version 0.8.1.

## Prepare an offline candidate from a qualified release build

Use the exact source checkout, `release-assets-<attempt>` directory, and `candidate-acceptance.json` from a successful product workflow. Keep the assets as downloaded. The preparation command checks the frozen acceptance, resolves each of the five image indexes to its target Linux manifest and config digest, and stages files from the exact locally loaded images. The backend and diagnosis images must share the pinned Python 3.11 Bookworm base. Preload that base and the accepted images for the selected architecture.

Build the supervisor and seekdb owner as shown below. Pass the two pinned PyPI wheels for the selected architecture. This example targets Linux ARM64. Stable, RC, and Personal Edition-enabled Daily builds stage both archive formats and the product installer. Historical distributed-only Daily inputs produce a gzip-only compatibility bundle. The existing `prepare-daily` and `package-daily` commands accept all three channels.

```sh
python3 deploy/all-in-one/build.py prepare-daily \
  --architecture arm64 --daily-assets "$release_assets" --acceptance "$acceptance" \
  --base "$python_base" --wheel "$seekdb_wheel" --pymysql-wheel "$pymysql_wheel" \
  --supervisor "$platform_supervisor" --db-owner "$platform_db_owner" --context "$context"

python3 deploy/all-in-one/build.py build \
  --context "$context" --tag "aiv-all-in-one:${product_version}-arm64-seekdb-1.4.1.post3" --archive "$image_archive"

python3 deploy/all-in-one/build.py package-daily \
  --daily-assets "$release_assets" --acceptance "$acceptance" --archive "$image_archive" \
  --output "$candidate_dir"

python3 /path/to/install-all-in-one.py --from-dir "$candidate_dir"
```

Use a fresh candidate directory and local image tag. Keep the engine version in the tag. Without it, rebuilding a published version takes over the tag of an image that needs the older storage format, and one bundle then blocks the other on the same Docker host. Retain the context and image build receipts alongside the architecture-specific archive, manifest, CLI, and checksums. The bundle retains the frozen release identity and CLI bytes. Qualify the embedded database separately from the distributed artifact smoke. Check startup, Agent onboarding, trace, native memory and diagnosis readback, shutdown, and same-volume recreation on each intended Linux architecture.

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

The `/data` volume stores seekdb, the SigNoz metastore, application logs, and generated settings. Stop the container before replacing it and attach the same volume to retain local state. Prototype validation uses a fresh volume, then recreates the container and reads back the retained Trace and diagnosis. A volume from an image with an older seekdb needs the [upgrade](#upgrade-an-existing-personal-edition-instance).
