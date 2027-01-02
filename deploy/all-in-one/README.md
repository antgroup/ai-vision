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

The v0.8.1 installer targets healthy, installer-managed Docker instances with
embedded seekdb on Linux amd64 and arm64. It can take v0.7.1 directly to v0.8.1
or upgrade v0.8.0 to v0.8.1. Check the v0.8.1 Release for qualified paths before
using this on a production instance. The v0.8.0 installer still requires a
separate volume for a different release. An upgrade does not combine data from
two installations.

Keep the old instance running for preflight. Record an existing Trace ID and
the Web and OTLP ports. Allow a maintenance window for a full data copy,
migrations and two service starts. Keep an independent backup for disk failure.
Verify the new installer against the target Release's `SHA256SUMS`. Run it on
the original host with the existing name (default `aiv-all-in-one`).

```sh
python3 install-all-in-one.py --upgrade --tag v0.8.1 --name aiv-all-in-one
```

For a verified offline bundle, replace `--tag v0.8.1` with
`--from-dir /path/to/v0.8.1`. The installer checks both image identities,
ownership, architecture, port bindings and available volume storage before
stopping the service. Allow space for the full data size plus the larger of
20% or 1 GiB, in addition to image and download storage. Do not start other
containers on these volumes or prune Docker resources during the upgrade.

The installer stops writes and keeps the original `<name>-data` volume as a
cold backup. It copies all of `/data`, including seekdb, the SigNoz metastore
and `settings.json`, to `<name>-data-v0-8-1`. The new image runs migrations
on that copy on an isolated network without published ports. After a health
check and a clean shutdown, the installer checks that both original loopback
ports are still free before switching the original name and ports to the new
data. It carries over the installed telemetry options.

**Never run an older installer with this instance name after upgrading.**
It can recognize the original release label on `<name>-data` and start the cold
backup when the active container is absent. Writes would then go to the old
database. Use the v0.8.1 installer for recovery and recreation.

### Recovery and cleanup

Before cutover, a failed migration or health check triggers recovery of the
original instance. Before removing the migration container, the installer
tries to save `$HOME/aiv-<name>-upgrade-*.json` with permissions `0600` and
prints the path. The report contains recognized startup events and error
classes, health, out-of-memory status and the exit code (`null` if still
running). It excludes raw log messages and SQL. If the file cannot be
written, recovery continues.

If another process took either port during migration, free the original ports
before retrying recovery. After an interruption or a failed restart, wait for
the previous installer to exit and run the same v0.8.1 installer locally.

```sh
python3 install-all-in-one.py --recover-upgrade --name aiv-all-in-one
```

While `<name>-upgrading` exists, recovery removes the upgrade helpers and
checks that the unpublished volume belongs to this upgrade and is unused.
It frees that space before restarting the original database. If the restart
fails, keep the original `<name>-data` volume, resolve the startup error
and run the recovery command again. Retry the upgrade after recovery.
Once the source becomes `<name>-before-upgrade`, recovery only resumes the
upgraded container. It may already have accepted new writes. If that fails,
preserve both volumes, inspect `docker logs <name>` and resolve the startup
error. Never restart the backup over the active instance.

Sign in with the original account. Check the Space, Agent settings, model
pricing, diagnosis records and recorded Trace. Ingest and read a new Trace
with the original credentials. For later same-version recreation, use the
v0.8.1 installer without `--upgrade`, with the same name, ports and any custom
telemetry options. It selects the upgraded volume. Repeat both Trace checks.
Only after verification and your backup retention period, confirm the active
`/data` mount is `<name>-data-v0-8-1` with `docker inspect <name>`. You may
then remove the stopped `<name>-before-upgrade` container and its old
`<name>-data` volume. Removing that volume permanently deletes the cold backup.

### Reproduce the upgrade check

The v0.8.1 release workflow runs this check on each native Linux architecture
with both historical releases. For example, on Linux amd64 use a new receipt
path and a complete v0.8.1 candidate directory.

```sh
python3 deploy/all-in-one/upgrade_smoke.py --source-tag v0.7.1 \
  --target-dir "$candidate_dir" --architecture amd64 --receipt /tmp/upgrade-071-amd64.json
```

Use `--source-dir` instead of `--source-tag` for trusted offline source assets.
The check creates two disposable instances in sequence. On the first, it
verifies that mismatched ownership, a shared volume and insufficient space
block an upgrade without a restart.
The space test measures a small tmpfs to avoid filling the host disk. The
test injects a failing Django migration into the isolated container, forces a
readiness timeout and interrupts the installer during a separate upgrade.
After each recovery it checks the original container, settings, private
diagnostics, saved records and authenticated reads and writes. It then upgrades
and recreates the instance. On the second instance it interrupts the installer
immediately before the cutover rename and verifies recovery of the original.
It retries, interrupts immediately after the rename and verifies that recovery
resumes the committed container. Both paths check non-default Agent settings,
telemetry and retained Traces, and use the original SpaceKey to ingest and read
a new Trace after recovery, upgrade and recreation. A successful run removes
its resources. A failed run leaves its uniquely named resources for inspection.

## Rehearse the seekdb 1.4.1 candidate on Linux amd64

[The storage change in seekdb 1.4.1](https://docs.seekdb.ai/seekdb/releasenote-v1.4.1/)
requires a logical migration. Use a dedicated host and an offline candidate
directory. The released images and default build pins remain unchanged.
For a compatible v0.8.1 source candidate, add `--seekdb-141` to
`build_candidate.py` with `--architecture amd64`. The builder verifies the
1.4.1.post3 wheel against its SHA-256. The image archive and manifest use
`aiv-all-in-one:0.8.1-amd64-seekdb141`, so the default
`aiv-all-in-one:0.8.1-amd64` can coexist on the same daemon. Rebuild any
earlier migration candidate that shares the default tag. Keep the two
bundles in separate directories because their filenames still match.

Run the bundled installer with `--upgrade --from-dir "$candidate_dir" --name "$instance"`
on a supported v0.7.1 or v0.8.0 source. Keep a separate backup and reserve
exclusive access through recovery. The installer probes the pinned source
and target images before downtime. Budget three times the current data
size plus the larger of 20% or 1 GiB. The Docker writable layer must also
accommodate a physical working copy. Allow enough time for export and
import by setting `--timeout` in seconds.

1. Stop the entire source container cleanly. The old engine opens a working
   copy inside its own writable layer. The original volume stays read-only.
2. A private exchange volume holds settings, the SigNoz metastore and a
   compressed logical stream for the `aivision`, `signoz` and `agentlens`
   databases. It contains credentials and must be protected like the source.
   The importer sees only that exchange and an empty target. The old
   compression name is mapped to the new engine's `zstd` table option.
3. Check engine identity, base table definitions and row counts before
   application migrations. Rebuilding a Django table can reverse the order
   of named foreign keys in `SHOW CREATE TABLE`. The comparison accepts
   reordered foreign keys but still checks every constraint name, column,
   referenced table and action. Column and index order must match.
   The format covers the product's base tables.
   Views are rejected. Custom routines, triggers and grants are outside
   this migration's scope.
4. Apply the same isolated startup and recovery boundaries described above.
   Before the source is renamed to `<name>-before-upgrade`, failures remove
   owned staging resources and restore the old container. After the rename
   only the target may resume. Recreate with the same candidate bundle.
   The installer checks the volume engine label even when release tags match.

### Separate checks for the engine and the application

For an engine-only check, use two Python 3.11 environments with PyMySQL 1.1.2
and pylibseekdb 1.4.0.post2 and 1.4.1.post3 respectively. Set `TMPDIR` to a
private directory. The [Linux amd64 receipt](seekdb-rehearsal-amd64.json)
records synthetic database rows, a truncated import, a successful recovery
write, rejection of a nonempty target and target-only restart after an
unclean process exit. The temporary directories survive until all checks
finish. This drill does not exercise application authentication or Docker.

```sh
python3 deploy/all-in-one/seekdb_rehearsal.py --old-python "$old_python" \
  --new-python "$new_python" --receipt "$new_receipt"
```

The separate end-to-end drill requires a native Docker host and both verified
bundles. It truncates the export before import, checks original account reads
and a pricing write on recovery, then upgrades, records both Trace IDs,
operations and statuses, ingests another Trace using the original SpaceKey,
kills the upgraded smoke container and recreates it on the committed volume.
Use a fresh receipt path for each run.

```sh
python3 deploy/all-in-one/upgrade_smoke.py --source-dir "$source_dir" \
  --target-dir "$candidate_dir" --architecture amd64 --seekdb-141 --receipt "$receipt"
```

### Docker application checks on Linux amd64

#### Cross-version check from v0.8.0 to a local v0.8.1 candidate

Docker 29.10.1 ran the verified v0.8.0 image with pylibseekdb 1.4.0.post2.
The target was a local derivative of the checksum-verified v0.8.1
Linux amd64 archive. The harness replaced the embedded database package
with the exact 1.4.1.post3 wheel pinned in `CANDIDATE_WHEELS`. It invoked
the installer's upgrade and recovery functions with their normal v0.8.1
target and ran the `PersonalData` checks from `upgrade_smoke.py`. This
exercises the application and storage migration. Qualifying a release
bundle still requires the offline drill above.

The application checks used a fresh login to verify the account, personal
Space, Agent configuration, pricing rule and diagnosis. They also checked
the stored settings without recording their contents or checksum.

```text
Elapsed   Verified event
147.16s   Read the original success and failure from the source
285.87s   Rejected a truncated exchange and restored the original container
291.67s   Read both Traces and saved a new pricing rule on the source
516.08s   Read both Traces and pricing rules on the target, retained the stopped source
520.57s   Ingested and read a third Trace using the original SpaceKey
611.92s   After SIGKILL (exit 137), read all three on the recreated target
616.95s   Ingested and read a fourth Trace using the same key
620.90s   Cleaned up the disposable deployment

Synthetic Trace ID                 Operation         Status
0171d94ea44f1602149ab165b8eecccd   prepare_context   OK
72fb06d02d466354fe4de68bab2b51fa   prepare_context   ERROR
479a79bd3c156f8d20ea5b19b8dee118   prepare_context   OK
613fa6930050461639abed45c40881af   prepare_context   OK

Verified aivision: 58 tables, 532 rows.
Verified signoz: 21 tables, 447 rows.
Verified agentlens: 15 tables, 15 rows.
```

<details>
<summary>Matching export and import counts for all 94 tables before application startup</summary>

```text
aivision
aivision_agent 3                                 aivision_agent_dashboard_panel 0
aivision_agent_installation 0                    aivision_agent_type_config 35
aivision_api_key 0                               aivision_auth_audit_log 4
aivision_auth_refresh_token 4                    aivision_auth_session 4
aivision_datasource 105                          aivision_deleted_pilot_trace 0
aivision_diagnosis_quick_run_request 1           aivision_diagnosis_run_trace 1
aivision_labs_mcp_server_config 0                aivision_labs_skill_config 0
aivision_model_exchange_rate_snapshot 0          aivision_model_exchange_rate_state 0
aivision_model_pricing_catalog_snapshot 1        aivision_model_pricing_catalog_state 1
aivision_model_pricing_rule 2                    aivision_native_trace_writer 0
aivision_observation_endpoint_config 0           aivision_observation_subject_binding 2
aivision_observation_upstream_key_cleanup 0      aivision_pilot_forward_receipt 0
aivision_pilot_http_receipt 0                    aivision_pilot_tool_evidence 0
aivision_pilot_upgrade_receipt 0                 aivision_platform_config 2
aivision_powercontext_connection 0               aivision_sandbox_installation_session 0
aivision_session 0                               aivision_space 2
aivision_space_archive_attempt 0                 aivision_space_datasource_binding 0
aivision_space_invitation 0                      aivision_space_key 1
aivision_space_member 2                          aivision_space_observation_credential 0
aivision_space_observation_project 0             aivision_space_operation_log 2
aivision_telemetry_import_job 0                  aivision_telemetry_import_stage 0
aivision_telemetry_import_trace 0                aivision_trace_assistant_run 0
aivision_trace_assistant_trace 0                 aivision_trace_delete_quota 0
aivision_trace_deletion_command 0                aivision_user 2
auth_group 0                                     auth_group_permissions 0
auth_permission 216                              auth_user 0
auth_user_groups 0                               auth_user_user_permissions 0
django_admin_log 0                               django_content_type 54
django_migrations 88                             django_session 0

signoz
signoz_call_statistics 101                       signoz_logs 0
signoz_metric_samples 0                          signoz_projection_maintenance 1
signoz_trace_delete_agents 2                     signoz_trace_delete_commands 0
signoz_trace_delete_evidence 0                   signoz_trace_delete_evidence_media 0
signoz_trace_delete_markers 0                    signoz_trace_delete_ownership 26
signoz_trace_delete_writers 0                    signoz_trace_list_jobs 0
signoz_trace_list_rows 0                         signoz_trace_media 0
signoz_trace_media_original 0                    signoz_trace_media_quota 0
signoz_trace_projection_coverage 1               signoz_trace_projections 26
signoz_trace_sources 26                          signoz_trace_statistics 26
signoz_traces 238

agentlens
agentlens_dataset 1                              agentlens_diagnoser 8
agentlens_heartbeat 1                            agentlens_job 1
agentlens_leader_lease 1                         agentlens_model_connection 0
agentlens_sandbox_binding 0                      agentlens_sandbox_connection 0
agentlens_sandbox_lease 0                        agentlens_space_admission 1
agentlens_space_admission_cancel 0               agentlens_task 1
agentlens_trace_deletion_activity 0              agentlens_trace_deletion_scope 0
alembic_version 1
```

</details>

The two local tags `aiv-all-in-one:0.8.1-amd64` and
`aiv-all-in-one:0.8.1-amd64-seekdb141` coexisted on the same daemon.
The saved candidate matched its inspected configuration, platform and
layers. Verifying it against the ordinary image identity failed as expected.

#### Fixed-version control

To isolate the storage change, a local harness held the application at
v0.8.0 and changed only pylibseekdb from 1.4.0.post2 to 1.4.1.post3 in
a derivative of the verified image. It set the in-process installer target
to v0.8.0 for this check. Docker 29.10.1 ran the installer functions and
the application checks from `upgrade_smoke.py` with disposable credentials.
This run covers the engine transition within one application version.

```text
Elapsed   Verified event
152.90s   Original account, personal Space, Agent, pricing and diagnosis read
303.01s   Truncated import rejected, original container healthy again
309.52s   Both original Traces read and a new pricing rule saved
529.77s   Target healthy, settings unchanged, source stopped with its volume
          aivision 58 tables / 532 rows, signoz 21 / 447, agentlens 15 / 15
533.32s   Third Trace written with the original SpaceKey
618.79s   After SIGKILL (137), new container read all three from the target
623.11s   Fourth Trace ingested and read using the original SpaceKey
626.88s   Owned test resources removed

Synthetic Trace ID                 Operation         Status
9040ffe925faab47657e2c7c7ea11250    prepare_context   OK
03bac115e69d2e5e0959c47eeaae9a07    prepare_context   ERROR
981b4b60fe894d01546f9f242f595adb    prepare_context   OK
5865f7ebda80fe2d980cd062de318eaf    prepare_context   OK
```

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
