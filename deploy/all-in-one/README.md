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

The source must be a healthy instance installed from the published v0.8.1
bundle with `pylibseekdb 1.4.0.post2` on Linux amd64 or arm64, using its
original `<name>-data` volume. The target must contain `1.4.1.post3`.
Check release qualification before production use.
Instances upgraded from v0.7.1 or v0.8.0 use `<name>-data-v0-8-1` and cannot
chain this migration. Use the v0.8.1 installer to recreate those instances.

Recreation requires the original image ID, even when two builds share a tag.
For volumes without an image ID label, this installer recognizes only the
published v0.8.1 images. Keep the original bundle and installer for older Daily builds.

Keep the source running for preflight. Take an independent backup, record the
Web and OTLP ports, and save the IDs, operations and statuses of a successful
and a failed Trace. Allow downtime for a clean stop, copy, logical export and
import, validation and two starts. Verify the target installer and bundle
against their `SHA256SUMS` and use the existing instance name on the same host.

```sh
python3 install-all-in-one.py --upgrade --from-dir "$candidate_dir" --name aiv-all-in-one
```

Once v0.8.2 is published and qualified, use `--tag v0.8.2` in place of
`--from-dir "$candidate_dir"`. The installer checks image identities, architecture, ownership,
port bindings and free space before stopping the service. For a data volume
of size D with S bytes in `seekdb/`, reserve at least
`D + 2 × S + max(D / 5, 1 GiB)` free on the volume filesystem, in addition to
image and download storage. After export it frees the work copy and checks
again for the actual dump size plus S and the same margin.

Keep these Docker names free. Do not prune resources or attach other
containers to the volumes during migration.

- Containers use `<name>-upgrading`, `<name>-before-upgrade` and
  `<name>-upgrade-{copy,export,import,check}`.
- Volumes use `<name>-data-v0-8-2`, `<name>-upgrade-work` and
  `<name>-upgrade-dump`. The isolated network is `<name>-upgrade-network`.

The installer stops writers and schema changes, keeps the original volume
and copies only non-seekdb data, including settings and the SigNoz metastore,
to the target. Only the old image opens the seekdb working copy. It exports
`aivision`, `signoz` and `agentlens` in one snapshot. The new image verifies
the dump and requires an empty target directory before opening seekdb. It
compares table and view definitions, ordered columns and row counts before
starting application migrations. The temporary dump contains private data.
The installer removes it after validation or during recovery.

After an isolated health check and clean shutdown, the installer checks
both ports again. Renaming the original container to `<name>-before-upgrade`
commits cutover. The new container keeps the original ports and telemetry
settings. On success, `$HOME/aiv-<name>-migration-*.json` (mode `0600`)
records both engines, before and after inventories, volume names, the
cutover time and elapsed milliseconds per phase.

### Recovery and cleanup

Before cutover, an export, import, validation or startup failure triggers
automatic recovery. While `<name>-upgrading` exists, recovery removes owned
helpers and unused temporary and target volumes before restarting the
original. Private diagnostics in `$HOME/aiv-<name>-upgrade-*.json` (mode
`0600`) include the phase, exit state and recognized errors. They exclude
SQL, row values and raw logs. A diagnostics write failure does not prevent
recovery.

If interrupted, wait for the installer to exit, free any occupied original
ports and run the **same target installer** locally.

```sh
python3 install-all-in-one.py --recover-upgrade --name aiv-all-in-one
```

If the original fails to restart, preserve its volume, fix the startup
error and repeat recovery. After cutover, recovery only resumes the new
container. If it fails, preserve both volumes and inspect `docker logs <name>`.
**Never restart the cold backup or use an older installer after cutover.**
The backup lacks newer writes.

Sign in with the original account. Check the Space, Agent settings, model
pricing, diagnosis records and both Traces. Ingest and read a third Trace
with the original SpaceKey. For same-version recreation, use the target
installer without `--upgrade`, with the same name, ports and custom telemetry
options. Confirm all three Traces and the active `/data` mount on
`<name>-data-v0-8-2`. Only after verification and your backup retention
period may you remove the stopped `<name>-before-upgrade` and the old
`<name>-data` volume. This permanently deletes the cold backup.

### Reproduce the upgrade check

To rehearse while `VERSION` is still `0.8.1`, select the candidate branch in
[Release images](../../.github/workflows/release-images.yml) with
`release_preview=true` and `publish=false`. The preview shares the v0.8.1
release tag but has a distinct image ID and build-specific Docker tag.
Personal Edition Daily bundles for 0.8.1 and 0.8.2 also support offline rehearsal.
Both native jobs retain the redacted report in `personal-migration-<attempt>-<architecture>`.

To repeat on isolated native Linux amd64, set `candidate_dir` to the extracted
`release-assets-<attempt>` directory from the same checkout. Use a new receipt
path and retain the receipt and phase output. Keep private diagnostics local.

```sh
python3 deploy/all-in-one/upgrade_smoke.py --source-tag v0.8.1 \
  --target-dir "$candidate_dir" --architecture amd64 --receipt /tmp/upgrade-081-amd64.json
```

Use `--source-dir` instead of `--source-tag` for trusted offline assets.
Before any Docker step, the source installer must refuse the target bundle.
The first disposable instance tests preflight refusals, a failing Django
migration, readiness timeout, interruption, a mid-import SQL error and a
nonempty target. Each recovery checks the original container, settings,
authenticated reads and a new write. A second instance tests interruption
on both sides of the cutover rename. Both runs verify the retained backup,
the original SpaceKey, the successful and failed Traces and a post-cutover
write after `SIGKILL` and graceful recreation. Success removes the disposable
Docker resources. Failures leave them for inspection.

For a local engine check, set `AIV_SEEKDB_SOURCE_PYTHON` and
`AIV_SEEKDB_TARGET_PYTHON` to Python interpreters with the respective pinned
wheels and PyMySQL. Run `python3 -m unittest discover -s deploy/all-in-one -p test_seekdb_logical_migration_native.py -v`.
The fixture checks rows in all three databases, a generated column, a view,
Unicode collation and a 20 MiB JSON value.

## Prepare an offline candidate from a qualified release build

Use the exact source checkout, `release-assets-<attempt>` directory, and `candidate-acceptance.json` from a successful product workflow. Keep the assets as downloaded. The preparation command checks the frozen acceptance, resolves each of the five image indexes to its target Linux manifest and config digest, and stages files from the exact locally loaded images. The backend and diagnosis images must share the pinned Python 3.11 Bookworm base. Preload that base and the accepted images for the selected architecture.

Build the supervisor and seekdb owner as shown below. Pass the two pinned PyPI wheels for the selected architecture. This example targets Linux ARM64. Stable, RC, and Personal Edition-enabled Daily builds stage both archive formats and the product installer. Historical distributed-only Daily inputs produce a gzip-only compatibility bundle. The existing `prepare-daily` and `package-daily` commands accept all three channels.

```sh
python3 deploy/all-in-one/build.py prepare-daily \
  --architecture arm64 --daily-assets "$release_assets" --acceptance "$acceptance" \
  --base "$python_base" --wheel "$seekdb_wheel" --pymysql-wheel "$pymysql_wheel" \
  --supervisor "$platform_supervisor" --db-owner "$platform_db_owner" --context "$context"

python3 deploy/all-in-one/build.py build \
  --context "$context" --tag "aiv-all-in-one:${product_version}-${build_id}-arm64" --archive "$image_archive"

python3 deploy/all-in-one/build.py package-daily \
  --daily-assets "$release_assets" --acceptance "$acceptance" --archive "$image_archive" \
  --output "$candidate_dir"

python3 /path/to/install-all-in-one.py --from-dir "$candidate_dir"
```

Use a fresh candidate directory and the `product_version` and `build_id` from `release-manifest.json`. Retain the context and image build receipts alongside the architecture-specific archive, manifest, CLI, and checksums. The bundle retains the frozen release identity and CLI bytes. Qualify the embedded database separately from the distributed artifact smoke. Check startup, Agent onboarding, trace, native memory and diagnosis readback, shutdown, and same-volume recreation on each intended Linux architecture.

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
