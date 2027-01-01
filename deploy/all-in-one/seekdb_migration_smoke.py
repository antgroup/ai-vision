#!/usr/bin/env python3
"""Exercise the Personal Edition logical migration on a disposable native Linux amd64 Docker host."""

import argparse
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory

from build import WHEELS, inspect_image, save_image
from daily import package
from sample_trace import DemoError, Platform, resource_id, wait_for_trace
from smoke import (
    OWNER,
    RELEASE,
    QualificationError,
    cleanup,
    digest_file,
    docker,
    ensure_native,
    file_at,
    inspect,
    memory_request,
    require,
    stop_container,
    two_free_ports,
    verify_running,
)
from upgrade_faults import fail_upgrade
from upgrade_smoke import (
    INSTALLER,
    SOURCE_SUMS,
    artifact,
    fetch_source,
    install,
    settings_checksum,
)


def rehearsal_bundle(source_dir, wheel, work):
    """Change only the database on the published application payload. Never publish this local fixture."""
    reader = run_path(str(INSTALLER))
    require(digest_file(source_dir / "SHA256SUMS") == SOURCE_SUMS["v0.8.1"], "Expected the published v0.8.1 kit.")
    source, _ = reader["preview_manifest"](source_dir, None, "linux/amd64")
    build = work / "build"
    build.mkdir()
    shutil.copyfile(wheel, build / wheel.name)
    require(wheel.name.startswith("pylibseekdb-") and digest_file(build / wheel.name) == WHEELS.get(wheel.name),
            "Use the pinned Linux amd64 CPython 3.11 seekdb wheel.")
    if not reader["local_image"](source):
        archive, _, _ = reader["image_archive"](source_dir, source, None, "auto", True)
        docker("load", "--input", str(source_dir / archive), name="Load the verified v0.8.1 fixture", timeout=300)
        reader["verified_image"](source)
    (build / "Dockerfile").write_text(
        f"FROM {source['image_tag']}\n"
        "COPY *.whl /tmp/\n"
        "RUN python -m pip install --no-index --no-compile --no-cache-dir --no-deps --force-reinstall "
        "/tmp/*.whl && rm /tmp/*.whl\n"
    )
    tag = "aiv-all-in-one:rehearsal-" + secrets.token_hex(8)
    docker("build", "--network", "none", "--tag", tag, str(build), name="Build seekdb rehearsal", timeout=600)
    image = inspect_image(tag)
    archive = work / "image.tar.gz"
    save_image(tag, archive, image)
    cli = source["agent_cli"]
    assets = {cli["archive"]: {"size": cli["archive_bytes"], "sha256": cli["archive_sha256"]}}
    receipt = {"platform": source["platform"], "image_tag": tag, "image_id": image["Id"],
               "archive_bytes": archive.stat().st_size, "archive_sha256": digest_file(archive)}
    package(source_dir, json.loads((source_dir / "release-manifest.json").read_text()),
            {"assets": assets}, archive, receipt, work / "kit")
    return work / "kit"


class Project:
    """Keep the generated password and original SpaceKey only in memory."""

    def __init__(self, name, web, otlp):
        self.web, self.otlp = web, otlp
        self.email, self.password = name + "@example.invalid", secrets.token_urlsafe(32) + "!9"
        client = Platform(web)
        client.api("/auth/csrf")
        registration = client.api("/auth/register", body={
            "email": self.email, "name": "Migration rehearsal",
            "password": self.password, "password_confirm": self.password,
        })
        self.user = resource_id(registration["user"]["user_uuid"])
        self.space = resource_id(registration["personal_space"]["space_id"])
        self.scope = "/spaces/" + self.space
        client.login(self.email, self.password)
        self.agent = {"name": name, "agent_product": "langfuse", "metadata": {"framework": "LangChain"}}
        created = client.api(self.scope + "/agents/create", body=self.agent)
        self.agent["agent_uuid"] = resource_id(created["agent_uuid"])
        self.key = client.api(self.scope + "/space-keys", body={"name": name})["key"]
        self.traces = []
        self.write(client, "migration.success", "OK")
        self.write(client, "migration.failure", "ERROR")
        self.configure(client, "before-upgrade")

    def configure(self, client, owner):
        self.agent["metadata"] = {"framework": "LlamaIndex", "owner": owner}
        self.agent["status"] = 1
        client.api(self.scope + "/agents/" + self.agent["agent_uuid"] + "/mark-connected",
                   body={"metadata": self.agent["metadata"]})

    def write(self, client, operation, status):
        agent = self.agent["agent_uuid"]
        http, reply = memory_request(
            client, "/openapi/v1/ingest-tokens", body={"agent_uuid": agent},
            origin=client.origin, headers={"Authorization": "Bearer " + self.key},
        )
        minted = reply.get("data") or {}
        require(http == 200 and reply.get("code") == 0 and minted.get("space_id") == self.space
                and minted.get("agent_uuid") == agent and minted.get("agent_product") == "langfuse"
                and minted.get("token"), "Original SpaceKey did not authorize the original project.")
        start = time.time_ns() - 2_000_000_000
        trace_id, span_id = secrets.token_hex(16), secrets.token_hex(8)
        span = {
            "traceId": trace_id, "spanId": span_id, "name": operation, "kind": 2,
            "startTimeUnixNano": str(start), "endTimeUnixNano": str(start + 5_000_000),
            "status": {"code": {"OK": 1, "ERROR": 2}[status]},
        }
        payload = {"resourceSpans": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "migration-smoke"}}]},
            "scopeSpans": [{"scope": {"name": "migration-smoke"}, "spans": [span]}],
        }]}
        http, reply = memory_request(client, "/v1/traces", body=payload, origin=f"http://127.0.0.1:{self.otlp}",
                                     headers={"Authorization": "Bearer " + minted["token"]})
        require(http == 200 and not int(reply.get("partialSuccess", {}).get("rejectedSpans", 0)),
                "OTLP ingestion failed.")
        self.traces.append({"trace_id": trace_id, "span_id": span_id, "name": operation, "status": status})

    def read(self):
        client = Platform(self.web)
        require(client.login(self.email, self.password).get("user_uuid") == self.user, "Original account changed.")
        require(any(item.get("space_id") == self.space and item.get("type") == 1
                    for item in client.api("/spaces")["items"]), "Personal Space changed.")
        require(any(self.agent.items() <= row.items() for row in client.api(self.scope + "/agents")),
                "Project or Agent settings changed.")
        for trace in self.traces:
            detail = wait_for_trace(client, self.space, {**self.agent, "trace_id": trace["trace_id"], "span_count": 1})
            span, = detail["spans"]
            require(span["span_id"] == trace["span_id"] and span["name"] == trace["name"]
                    and span["status"]["code"] == trace["status"], "Trace operation or status changed.")
        return client


def qualify(source_dir, target_dir, v080_dir=None):
    source, before = artifact(source_dir, "amd64", file_at(source_dir, INSTALLER.name))
    target, after = artifact(target_dir, "amd64", file_at(target_dir, INSTALLER.name))
    require(source["release_tag"] in SOURCE_SUMS
            and digest_file(source_dir / "SHA256SUMS") == SOURCE_SUMS[source["release_tag"]]
            and after["installer_sha256"] == digest_file(INSTALLER)
            and source["image_id"] != target["image_id"], "Unexpected source or target bundle.")
    installer = run_path(str(INSTALLER))
    name = "aiv-logical-" + secrets.token_hex(8)
    volume = installer["upgraded_volume"](name)
    source_volume = installer["legacy_volume"](name) if v080_dir else name + "-data"
    backup = installer["backup_name"](name, source_volume)
    web, otlp = two_free_ports()
    ports = ("--web-port", str(web), "--otlp-port", str(otlp))
    source_cmd, target_cmd = ([sys.executable, str(folder / INSTALLER.name)] for folder in (source_dir, target_dir))
    env = {key: value for key, value in os.environ.items() if key not in installer["TELEMETRY_ENV"]}
    events = []
    start = time.monotonic()

    def record(event, **data):
        row = {"event": event, "elapsed_s": round(time.monotonic() - start, 2), **data}
        print(json.dumps(row, sort_keys=True), flush=True)
        events.append(row)

    record("start", instance=name, source=source["image_id"], target=target["image_id"])
    for kind, resource in (("container", name), ("container", backup), ("volume", name + "-data"),
                           ("volume", volume), ("network", name + "-network")):
        require(inspect(kind, resource, ".", missing_ok=True) is None, "Smoke resource already exists.")
    def verify_previous_backup():
        if v080_dir:
            require(inspect("container", name + "-before-upgrade", ".Id") == prior
                    and inspect("container", prior, ".State.FinishedAt") == finished
                    and not inspect("container", prior, ".State.Running")
                    and inspect("container", prior, ".Config.Labels").get(OWNER) == name
                    and inspect("volume", name + "-data", ".Labels").get(RELEASE) == "v0.8.0",
                    "The previous v0.8.0 backup was changed or restarted.")

    if v080_dir:
        require(source["release_tag"] == "v0.8.1"
                and digest_file(v080_dir / "SHA256SUMS") == SOURCE_SUMS["v0.8.0"],
                "The chained rehearsal needs the published v0.8.0 and v0.8.1 kits.")
        previous, _ = artifact(v080_dir, "amd64", file_at(v080_dir, INSTALLER.name))
        install([sys.executable, str(v080_dir / INSTALLER.name)], v080_dir, name, *ports, env=env)
        prior = verify_running(name, previous, web, otlp)
        install(source_cmd, source_dir, name, "--upgrade", env=env)
        finished = inspect("container", prior, ".State.FinishedAt")
        verify_previous_backup()
    else:
        install(source_cmd, source_dir, name, *ports, env=env)
    original = verify_running(name, source, web, otlp, volume=source_volume)
    if v080_dir:
        record("published_upgrade", active=source_volume, retained=name + "-data", source=previous["image_id"])
    settings = settings_checksum(original)
    # Seed after the published cutover. A stale export of <name>-data would
    # contain neither this account nor either of its Traces.
    project = Project(name, web, otlp)
    project.read()
    record("seed_read", account=project.user, space=project.space, project=project.agent["agent_uuid"],
           traces=project.traces.copy())

    faults = ("nonempty", "import_failure")
    if v080_dir:
        faults += ("migration_failure", "before_cutover")
    for fault in faults:
        fail_upgrade(target_cmd, target_dir, name, original, fault, env=env, backup=backup)
        verify_previous_backup()
        require(verify_running(name, source, web, otlp, volume=source_volume) == original
                and settings_checksum(original) == settings,
                "Failed import did not restore the original instance.")
        for resource in [volume, *(name + suffix for suffix in installer["SCRATCH_VOLUMES"])]:
            require(inspect("volume", resource, ".", missing_ok=True) is None,
                    "Recovery left an unpublished volume behind.")
        # Use a settings change as the recovered write, leaving exactly two Traces before cutover.
        project.configure(project.read(), "after-" + fault)
        project.read()
        record("rollback_read_write", fault=fault, original_volume=source_volume, same_container=True)

    with TemporaryDirectory() as temp:
        report = Path(temp) / "migration.json"
        upgrade_start = time.monotonic()
        output = install(target_cmd, target_dir, name, "--upgrade", "--migration-report", str(report), env=env)
        require(stat.S_IMODE(report.stat().st_mode) == 0o600, "Unsafe migration report permissions.")
        inventory = json.loads(report.read_text())
    commit = re.search(rf"Cutover committed to {re.escape(volume)} after ([0-9.]+)s", output)
    require(commit, "Missing cutover marker.")
    require(inventory["source"]["schemas"] == inventory["target"]["schemas"], "Changed table or row counts.")
    for side, expected in (("source", "1.4.0.post2"), ("target", "1.4.1.post3")):
        installer["validate_inventory"](inventory[side], expected)
    upgraded = verify_running(name, target, web, otlp, volume=volume)
    require(settings_checksum(upgraded) == settings, "Settings changed during migration.")
    require(inspect("container", backup, ".Id") == original and inspect("container", original, ".State.ExitCode") == 0
            and not inspect("container", original, ".State.Running")
            and inspect("volume", source_volume, ".Labels").get(RELEASE) == source["release_tag"],
            "Original instance was not retained as a cold backup.")
    verify_previous_backup()
    record("cutover", active=volume, retained=source_volume, backup=backup, migration_to_cutover_s=float(commit[1]),
           upgrade_s=round(time.monotonic() - upgrade_start, 2), old_engine=inventory["source"]["engine"],
           new_engine=inventory["target"]["engine"],
           databases={db: {"tables": len(schema["tables"]), "rows": sum(t["rows"] for t in schema["tables"].values())}
                      for db, schema in inventory["source"]["schemas"].items()})
    client = project.read()
    record("post_cutover_read", traces=project.traces.copy())
    project.write(client, "migration.after", "OK")
    project.read()
    record("original_key_read_write", traces=project.traces)
    docker("kill", upgraded, name="Interrupt the target after new writes")
    recovery = subprocess.run([*target_cmd, "--name", name, "--recover-upgrade"], check=False, env=env,
                              capture_output=True, timeout=660)
    require(recovery.returncode == 0 and verify_running(name, target, web, otlp, volume=volume) == upgraded
            and not inspect("container", original, ".State.Running"), "Recovery reverted a committed migration.")
    project.read()
    record("forward_recovery", active=volume, traces=project.traces)
    docker("kill", upgraded, name="Interrupt the target before recreation")
    docker("container", "rm", upgraded, name="Remove interrupted target")
    stale = subprocess.run([*target_cmd, "--from-dir", str(source_dir), "--name", name, *ports],
                           check=False, env=env, capture_output=True, text=True, timeout=600)
    require(stale.returncode == 1 and ("different seekdb format" in stale.stderr
                                      or "different All-in-One release" in stale.stderr)
            and inspect("container", name, ".", missing_ok=True) is None,
            "Recreation did not reject the pre-migration image.")
    record("stale_image_refused")
    install(target_cmd, target_dir, name, *ports, env=env)
    recreated = verify_running(name, target, web, otlp, volume=volume)
    require(recreated != upgraded and settings_checksum(recreated) == settings
            and not inspect("container", original, ".State.Running"), "Recreation used the wrong data.")
    project.read()
    verify_previous_backup()
    record("recreated_read", active=volume, retained=source_volume, account=project.user,
           project=project.agent["agent_uuid"], settings_preserved=True, traces=project.traces)
    stop_container(recreated)
    require(inspect("container", original, ".Config.Labels").get(OWNER) == name
            and inspect("container", recreated, ".Config.Labels").get(OWNER) == name
            and inspect("volume", volume, ".Labels").get(OWNER) == name, "Refusing to remove unowned test resources.")
    docker("container", "rm", original, recreated, name="Remove stopped test containers")
    docker("volume", "rm", volume, name="Remove test target")
    if v080_dir:
        require(inspect("volume", source_volume, ".Labels").get(OWNER) == name,
                "Refusing to remove an unowned v0.8.1 volume.")
        docker("volume", "rm", source_volume, name="Remove owned v0.8.1 test volume")
        docker("container", "rm", prior, name="Remove owned v0.8.0 test backup")
    cleanup(name)
    record("cleanup")
    return {"status": "passed", "platform": "linux/amd64", "source": before, "target": after,
            "inventory": inventory, "events": events}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, help="Use offline source files. Defaults to downloading v0.8.1.")
    parser.add_argument("--v080-dir", type=Path,
                        help="First upgrade this published v0.8.0 kit with the official v0.8.1 installer.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--target-dir", type=Path, help="Test a complete candidate bundle.")
    target.add_argument("--rehearsal-wheel", type=Path,
                        help="Build a local test fixture from v0.8.1 and the pinned amd64 wheel.")
    parser.add_argument("--receipt", required=True, type=Path)
    args = parser.parse_args()
    try:
        require(args.receipt.parent.is_dir() and not args.receipt.exists() and not args.receipt.is_symlink(),
                "Choose a new receipt path in an existing directory.")
        ensure_native("amd64")
        with TemporaryDirectory(prefix="aiv-logical-") as temp:
            work = Path(temp)
            source = args.source_dir.resolve() if args.source_dir else work / "source"
            if not args.source_dir:
                source.mkdir()
                fetch_source(source, "v0.8.1", "amd64")
            directory = (args.target_dir.resolve() if args.target_dir else
                         rehearsal_bundle(source, args.rehearsal_wheel, work))
            result = qualify(source, directory, args.v080_dir.resolve() if args.v080_dir else None)
            if args.rehearsal_wheel:
                result["rehearsal_wheel_sha256"] = WHEELS[args.rehearsal_wheel.name]
                fixture = json.loads((directory / "all-in-one-manifest.json").read_text())
                if inspect_image(fixture["image_tag"])["Id"] == fixture["image_id"]:
                    docker("image", "rm", fixture["image_tag"], name="Remove local rehearsal image")
        with args.receipt.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, sort_keys=True, indent=2)
            stream.write("\n")
    except (DemoError, QualificationError) as error:
        parser.exit(1, f"Logical migration smoke: {error}\n")
    except (AttributeError, KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Logical migration smoke: {type(error).__name__}.\n")


if __name__ == "__main__":
    main()
