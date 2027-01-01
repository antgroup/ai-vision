"""Faults for disposable offline upgrade qualification. Never shipped in the installer."""

import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
from tempfile import TemporaryDirectory
import time

from smoke import OWNER, docker, inspect, require


HELPERS = {"export_interruption": "export", "import_interruption": "import", "interruption": "check"}
FAULTS = ("export_disk_full", "export_interruption", "nonempty_target", "import_failure", "import_disk_full",
          "import_interruption", "migration_failure", "health_failure", "interruption")


def backup_name(name, source_volume):
    return name + ("-before-upgrade" if source_volume == name + "-data" else "-before-seekdb-upgrade")


def target_volume(name):
    return name + "-data-seekdb-1-4-1"


# Only the failing installer subprocess sees this Docker wrapper. Exercise the
# real capacity check against a small tmpfs instead of filling the runner disk.
# For the Django migration, modify only the unpublished container's writable
# layer, after creation and before start. For the database import, damage only
# the export or the empty destination. Images and source data remain untouched.
DOCKER = """#!/bin/sh
set -eu
change() {
    "$ENGINE" run --rm --pull never --network none --entrypoint sh --mount "type=volume,$1" \
        "$("$ENGINE" inspect --format '{{.Image}}' "$ORIGINAL")" -ec "$2"
}
small() {
    # Swap one volume of the helper for a real 64 MiB filesystem.
    volume=$1 target=${1##*target=}
    shift
    for arg; do
        shift
        [ "$arg" != "type=volume,$volume" ] || arg="type=tmpfs,target=${target%%,*},tmpfs-size=67108864"
        set -- "$@" "$arg"
    done
    exec "$ENGINE" "$@"
}
if [ "$#" -eq 3 ] && [ "$1" = rename ] && [ "$2" = "$ORIGINAL" ] && [ "$3" = "$BACKUP" ]; then
    case "$FAULT" in
        before_cutover) ;;
        after_cutover) "$ENGINE" "$@" ;;
        *) exec "$ENGINE" "$@" ;;
    esac
    # Hold the installer inside check_output, with no Docker mutation in flight.
    touch "$HOME/at-cutover"
    exec sleep 60
fi
if [ "$FAULT" = low_disk ] && [ "$1" = exec ] && [ "$2" = "$ORIGINAL" ] && [ "$3" = sh ]; then
    image=$("$ENGINE" inspect --format '{{.Image}}' "$ORIGINAL")
    exec "$ENGINE" run --rm --pull never --network none --entrypoint sh --shm-size 1m \
        --mount "type=volume,source=$SOURCE_VOLUME,target=/data,readonly,volume-nocopy" \
        "$image" -ec 'df() { command df -B1 --output=avail /dev/shm; }; '"$5"
fi
if [ "$FAULT" = migration_failure ] && [ "$1" = create ] && [ "$2" = --name ] && [ "$3" = "$STAGE" ]; then
    id=$("$ENGINE" "$@")
    "$ENGINE" cp "$HOME/probe.py" "$id:/opt/aivision/backend/apps/core/migrations/9999_upgrade_probe.py"
    echo "$id" > "$HOME/stage-id"
    echo "$id"
    exit 0
fi
if [ "$FAULT" = migration_failure ] && [ "$1" = container ] && [ "$2" = rm ] && [ "$3" = --force ] \
    && [ -s "$HOME/stage-id" ] && [ "$5" = "$(cat "$HOME/stage-id")" ]; then
    if "$ENGINE" logs "$5" 2>&1 | grep -F 'RuntimeError: AIV501_TEST_MIGRATION_ABORT' >/dev/null; then
        touch "$HOME/probe-ran"
    fi
fi
case "$FAULT: $* " in
    "import_failure:"*" --name $NAME-upgrade-import "*)
        change "source=$NAME-upgrade-export,target=/change" \
            'f=/change/seekdb.sql.gz; truncate -s "$(($(stat -c %s "$f") / 2))" "$f"' ;;
    "nonempty_target:"*" --name $NAME-upgrade-import "*)
        change "source=$TARGET_VOLUME,target=/change" 'touch /change/foreign' ;;
    "export_disk_full:"*" --name $NAME-upgrade-export "*)
        small target=/work "$@" ;;
    "import_disk_full:"*" --name $NAME-upgrade-import "*)
        small "source=$TARGET_VOLUME,target=/data,volume-nocopy" "$@" ;;
esac
exec "$ENGINE" "$@"
"""

# Attach to the only leaf of whatever history the target image ships. A fixed
# parent would add a second leaf, and Django would stop before the probe runs.
MIGRATION = """from importlib import import_module
from pathlib import Path

from django.db import migrations

def leaf():
    names = {path.stem for path in Path(__file__).parent.glob("[0-9]*.py")} - {Path(__file__).stem}
    parents = {name for sibling in names
               for app, name in import_module("." + sibling, __package__).Migration.dependencies if app == "core"}
    name, = names - parents
    return "core", name

def abort_probe(apps, schema_editor):
    raise RuntimeError("AIV501_TEST_MIGRATION_ABORT")

class Migration(migrations.Migration):
    dependencies = [leaf()]
    operations = [migrations.RunPython(abort_probe)]
"""


def verify_diagnostics(home, name, stderr, fault):
    reports = list(home.glob(f"aiv-{name}-upgrade-*.json"))
    require(len(reports) == 1 and stat.S_IMODE(reports[0].stat().st_mode) == 0o600
            and f"Upgrade diagnostics saved to {reports[0]}." in stderr
            and f"docker logs {name}-upgrade-check" not in stderr,
            "Missing or inaccessible private upgrade diagnostics.")
    raw = reports[0].read_text(encoding="utf-8")
    record = json.loads(raw)
    require("AIV501_TEST_MIGRATION_ABORT" not in raw + stderr and record["oom_killed"] is False,
            "Unsafe diagnostics or unexpected out-of-memory termination.")
    if fault == "migration_failure":
        require((home / "probe-ran").is_file() and record["state"] == "exited" and record["exit_code"] > 0
                and "RuntimeError" in record["events"], "Expected a failed Django migration.")
    else:
        require(record["state"] == "running" and record["exit_code"] is None
                and record["health"] in ("starting", "unhealthy"), "Expected an unready migration container.")


def interrupt(args, env, home, name, original, fault, backup):
    # A private session lets us terminate the installer and its waiting wrapper
    # together. A fresh process must discover the state from Docker alone.
    at_cutover = fault in ("before_cutover", "after_cutover")
    log = home / "progress"
    with log.open("w") as stream, subprocess.Popen(
        args, env=env, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True
    ) as process:
        try:
            deadline = time.monotonic() + 2400
            while True:
                require(process.poll() is None and time.monotonic() < deadline,
                        "Installer did not reach the interruption point.")
                if at_cutover:
                    if (home / "at-cutover").is_file():
                        break
                elif inspect("container", f"{name}-upgrade-{HELPERS[fault]}", ".State.Running", missing_ok=True):
                    break
                time.sleep(0.2)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
        require(process.wait() == -signal.SIGKILL, "Installer was not interrupted.")
    if at_cutover:
        marker = backup if fault == "after_cutover" else name + "-upgrading"
        require(inspect("container", marker, ".Id") == original
                and inspect("container", original, ".State.Running") is False
                and inspect("container", name, ".State.Status") == "created"
                and inspect("container", name, ".Config.Labels").get(OWNER) == name,
                "The interruption missed the requested cutover boundary.")
        return inspect("container", name, ".Id")
    require(inspect("container", name + "-upgrading", ".Id") == original
            and inspect("container", original, ".State.Running") is False
            and inspect("container", f"{name}-upgrade-{HELPERS[fault]}", ".State.Running") is True,
            "The interruption was outside the isolated migration phase.")


def fail_upgrade(installer, directory, name, original, fault, env, source_volume):
    with TemporaryDirectory() as temp:
        home = Path(temp).resolve()
        env = {**env, "HOME": str(home), "DOCKER_CONFIG": env.get("DOCKER_CONFIG", str(Path.home() / ".docker"))}
        backup = backup_name(name, source_volume)
        interrupted = fault in (*HELPERS, "before_cutover", "after_cutover")
        probe_env = env.copy()
        if fault not in (*HELPERS, "ownership", "shared_volume", "health_failure"):
            wrapper = home / "docker"
            wrapper.write_text(DOCKER)
            wrapper.chmod(0o700)
            (home / "probe.py").write_text(MIGRATION)
            probe_env.update(PATH=str(home) + os.pathsep + env["PATH"], ENGINE=shutil.which("docker"),
                             ORIGINAL=original, BACKUP=backup, SOURCE_VOLUME=source_volume,
                             NAME=name, TARGET_VOLUME=target_volume(name), STAGE=name + "-upgrade-check", FAULT=fault)
        base = [*installer, "--name", name, "--timeout", "1" if fault == "health_failure" else "600"]
        args = [*base, "--from-dir", str(directory), "--upgrade"]
        if interrupted:
            live = interrupt(args, probe_env, home, name, original, fault, backup)
            args = [*base, "--recover-upgrade"]
        result = subprocess.run(args, env=env if interrupted else probe_env, timeout=2400, capture_output=True, text=True)
        if interrupted:
            require(result.returncode == 0, "Recovery after interruption failed.")
            if fault == "after_cutover":
                require(inspect("container", name, ".Id") == live,
                        "Recovery did not resume the committed container.")
        else:
            reason = {
                "ownership": "Expected an installer-managed container",
                "shared_volume": "must belong exclusively",
                "low_disk": "Insufficient disk space",
                "export_disk_full": "The seekdb export failed: exit status 1.",
                "nonempty_target": "The seekdb import failed: the destination is not empty.",
                "import_failure": "The seekdb import failed: exit status 1.",
                "import_disk_full": "The seekdb import failed: exit status 1.",
                "migration_failure": "did not become ready during migration",
                "health_failure": "did not become ready during migration",
            }[fault]
            require(result.returncode == 1 and reason in result.stderr,
                    f"The installer did not reject {fault} for the expected reason. "
                    + "".join(result.stderr.splitlines()[-1:]))
        if fault in ("migration_failure", "health_failure", "interruption"):
            verify_diagnostics(home, name, result.stderr, fault)


def verify_preflight(name, original, platform, source_volume, fail):
    started = inspect("container", original, ".State.StartedAt")
    alias = name + "-foreign"
    docker("rename", original, alias, name="Simulate mismatched ownership")
    try:
        fail(alias, original, "ownership")
    finally:
        docker("rename", original, name, name="Restore source name")

    holder = docker("create", "--pull", "never", "--platform", platform, "--network", "none",
                    "--mount", f"type=volume,source={source_volume},target=/data,readonly,volume-nocopy",
                    inspect("container", original, ".Image"), name="Hold source volume read-only")
    try:
        fail(name, original, "shared_volume")
    finally:
        docker("container", "rm", holder, name="Release volume holder")
    fail(name, original, "low_disk")
    require(inspect("container", original, ".State.StartedAt") == started,
            "A failed preflight restarted the original container.")
