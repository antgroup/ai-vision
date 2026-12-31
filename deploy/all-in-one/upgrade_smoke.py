#!/usr/bin/env python3
"""Exercise one Personal Edition upgrade from trusted offline assets on an isolated native Linux host."""

import argparse
from contextlib import nullcontext
from datetime import datetime, timezone
from functools import partial
import json
import os
from pathlib import Path
from runpy import run_path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from sample_trace import DemoError, Platform, prepare_demo, resource_id, wait_for_trace
from smoke import (
    MANIFESTS, OWNER, RELEASE, QualificationError,
    cleanup, digest_file, docker, ensure_native, file_at, inspect, memory_request,
    read_diagnosis, require, start_diagnosis, stop_container, two_free_ports, verify_running,
)
from upgrade_faults import FAULTS, backup_name, fail_upgrade, target_volume, verify_preflight


INSTALLER = Path(__file__).resolve().with_name("install-all-in-one.py")
TELEMETRY = {"AIVISION_NATIVE_TRACE_MAX_WINDOWS": "133", "AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS": "321"}
# Pin the official SHA256SUMS before executing a historical installer in CI.
SOURCE_SUMS = {
    "v0.7.1": "0f142f5bc9fd55640554a8de19c6c946457b91ae6db8bb2642b73b4bdd40cb58",
    "v0.8.0": "6b4b03a4445a3653b88a54b1ad9caeb563ec63773cef78a32bf61f738f9c5120",
    "v0.8.1": "c92054c283530afe7aa39e5a02eb2b4d8f152e4f6e5621b55dee0092a21589df",
}


def fetch_source(directory, tag, architecture):
    reader = run_path(str(INSTALLER))
    manifest, image, cli = reader["ASSETS"]["linux/" + architecture]
    reader["download"](directory, tag, "SHA256SUMS")
    reader["verify_file"](directory / "SHA256SUMS", SOURCE_SUMS[tag])
    for name in ("release-manifest.json", manifest, INSTALLER.name, cli, image):
        digest = reader["sum_for"](directory, name)
        reader["download"](directory, tag, name)
        reader["verify_file"](directory / name, digest)


class PersonalData:
    """Keep credentials in memory. All readbacks use fresh sessions and the original identities."""

    def __init__(self, name, web, otlp):
        self.web, self.otlp = web, otlp
        self.email, self.password = name + "@example.invalid", secrets.token_urlsafe(32) + "!9"
        client = Platform(web)
        client.api("/auth/csrf")
        signup = client.api("/auth/register", body={
            "email": self.email, "name": "Personal upgrade smoke",
            "password": self.password, "password_confirm": self.password,
        })
        self.user_id = resource_id(signup["user"]["user_uuid"])
        self.space = resource_id(signup["personal_space"]["space_id"])
        self.scope = "/spaces/" + self.space
        client.login(self.email, self.password)

        self.demo = prepare_demo(client, self.space)
        wait_for_trace(client, self.space, self.demo)
        self.task = start_diagnosis(client, self.space, self.demo)
        self.record = read_diagnosis(client, self.space, self.demo, self.task)
        self.price = client.api(self.scope + "/model-pricing/rules", body={
            "kind": "manual", "provider": "upgrade-smoke", "model": name,
            "effectiveFrom": "2026-01-01T00:00:00Z", "rates": {"input": "1.5", "output": "2"},
        })
        self.project = resource_id(client.api("/spaces", body={"name": name})["space_id"])
        scope = "/spaces/" + self.project
        self.agent = {"name": name, "agent_product": "langfuse", "metadata": {"framework": "LangChain"}}
        self.agent["agent_uuid"] = resource_id(client.api(scope + "/agents/create", body=self.agent)["agent_uuid"])
        # Change the settings after creation, so that defaults cannot pass for them.
        self.agent.update(status=1, metadata={"framework": "LlamaIndex", "owner": name})
        client.api(f"{scope}/agents/{self.agent['agent_uuid']}/mark-connected", body={"metadata": self.agent["metadata"]})
        self.key = client.api(scope + "/space-keys", body={"name": name})["key"]
        self.traces = []
        self.ingest(client, "answer_question")
        self.ingest(client, "issue_refund", failed=True)

    def ingest(self, client, operation, *, failed=False):
        # No session cookies. The original SpaceKey must still authorize this same Agent.
        agent_id = self.agent["agent_uuid"]
        status, reply = memory_request(
            client, "/openapi/v1/ingest-tokens", body={"agent_uuid": agent_id},
            origin=client.origin, headers={"Authorization": "Bearer " + self.key},
        )
        minted = reply.get("data") or {}
        require(status == 200 and reply.get("code") == 0 and minted.get("space_id") == self.project
                and minted.get("agent_uuid") == agent_id and minted.get("agent_product") == "langfuse"
                and minted.get("token"), "The original SpaceKey did not authorize the original Agent.")
        trace_id, status, now = secrets.token_hex(16), 2 if failed else 1, time.time_ns()
        require(all(row["trace_id"] != trace_id for row in self.traces), "Trace identity reused.")
        spans = [{"traceId": trace_id, "spanId": secrets.token_hex(8), "name": name, "kind": 1,
                  "startTimeUnixNano": str(now - age * 1_000_000), "endTimeUnixNano": str(now - 1_000_000),
                  "status": {"code": status, **({"message": "Synthetic failure"} if failed else {})}}
                 for name, age in ((operation, 9), (operation + ".tool", 5))]
        spans[1]["parentSpanId"] = spans[0]["spanId"]
        status_code, reply = memory_request(client, "/v1/traces", origin=f"http://127.0.0.1:{self.otlp}", body={
            "resourceSpans": [{"resource": {"attributes": [
                {"key": "service.name", "value": {"stringValue": "aiv-upgrade-smoke"}}]},
                "scopeSpans": [{"scope": {"name": "aiv-upgrade-smoke"}, "spans": spans}]}],
        }, headers={"Authorization": "Bearer " + minted["token"]})
        require(status_code == 200 and not int((reply.get("partialSuccess") or {}).get("rejectedSpans", 0)),
                "The gateway did not accept the Trace.")
        self.traces.append({**self.agent, "trace_id": trace_id, "span_count": 2, "evidence": {
            "trace_id": trace_id, "operations": {span["name"]: "ERROR" if failed else "OK" for span in spans}}})
        self.read_trace(client, self.traces[-1])

    def read_trace(self, client, trace):
        detail = wait_for_trace(client, self.project, trace)
        operations = {span.get("name"): (span.get("status") or {}).get("code") for span in detail["spans"]}
        require(operations == trace["evidence"]["operations"],
                f"A Trace changed its operation names or statuses: {operations}.")

    def identity(self):
        """Identities safe to publish. The credentials stay in memory."""
        return {"account": self.user_id, "personal_space": self.space, "project": self.project,
                "agent": self.agent["agent_uuid"], "agent_settings": self.agent["metadata"],
                "traces": [trace["evidence"] for trace in self.traces]}

    def read(self):
        client = Platform(self.web)
        require(client.login(self.email, self.password).get("user_uuid") == self.user_id,
                "The original account changed.")
        spaces = {item.get("space_id"): item.get("type") for item in client.api("/spaces")["items"]}
        require(spaces.get(self.space) == 1 and spaces.get(self.project) == 2, "Missing personal Space or project.")
        require(any(self.agent.items() <= item.items() for item in client.api(f"/spaces/{self.project}/agents")),
                "The original Agent configuration changed.")
        require(self.price in client.api(self.scope + "/model-pricing")["rules"],
                "The original pricing rule changed.")
        wait_for_trace(client, self.space, self.demo)
        require(read_diagnosis(client, self.space, self.demo, self.task) == self.record,
                "The diagnosis record changed.")
        for trace in self.traces:
            self.read_trace(client, trace)
        return client


def install(installer, directory, name, *options, env):
    bundle = ("--from-dir", str(directory)) if directory else ()
    result = subprocess.run([*installer, *bundle, "--name", name, "--timeout", "600", *options],
                            env=env, timeout=2400, capture_output=True, text=True)
    require(result.returncode == 0, f"Personal Edition installer exited with status {result.returncode}. "
            + "".join(result.stderr.splitlines()[-1:]))
    return result.stdout


def verify_telemetry(container, expected):
    values = dict(item.split("=", 1) for item in inspect("container", container, ".Config.Env")
                  if item.partition("=")[0] in TELEMETRY)
    require(values == expected, "Installed telemetry options changed.")


def settings_checksum(container):
    # The file contains credentials. Neither its contents nor its digest belong in a receipt.
    return docker("exec", container, "sha256sum", "/data/settings.json", name="Hash persisted settings")


def artifact(directory, architecture, installer):
    reader = run_path(str(INSTALLER))
    manifest, _ = reader["preview_manifest"](directory, None, "linux/" + architecture)
    reader["verify_file"](installer, reader["sum_for"](directory, installer.name))
    return manifest, {
        "release_tag": manifest["release_tag"], "source_sha": manifest["source_candidate"]["source_sha"],
        "build_id": manifest["source_candidate"]["build_id"], "image_id": manifest["image_id"],
        "manifest_sha256": digest_file(file_at(directory, MANIFESTS[architecture])),
        "installer_sha256": digest_file(installer),
    }


def settle(name, source, web, otlp, volume, original, settings):
    """Require the original instance, unchanged, with nothing left of the failed attempt."""
    require(verify_running(name, source, web, otlp, volume=volume) == original
            and settings_checksum(original) == settings, "Recovery did not restore the same container and settings.")
    leftovers = [("container", name + suffix) for suffix in ("-upgrading", "-upgrade-export", "-upgrade-import",
                                                             "-upgrade-check")]
    leftovers += [("container", backup_name(name, volume)), ("network", name + "-upgrade-network"),
                  ("volume", target_volume(name)), ("volume", name + "-upgrade-export")]
    require(all(inspect(kind, resource, ".", missing_ok=True) is None for kind, resource in leftovers),
            "Recovery left an unpublished upgrade resource behind.")


def verify_migration(container, record):
    """Read the comparison that the upgrade saved next to the new database."""
    migration = json.loads(docker("exec", container, "cat", "/data/seekdb-migration.json", name="Read migration record"))
    before, after = migration["source"], migration["target"]
    require((before["pylibseekdb"], after["pylibseekdb"]) == ("1.4.0.post2", "1.4.1.post3")
            and "seekdb-v1.4.0." in before["server"] and "seekdb-v1.4.1." in after["server"],
            "The migration used other engine versions.")
    for schema in ("aivision", "signoz", "agentlens"):
        old, new = ({table: (row["definition"], row["rows"], row["content"])
                     for table, row in side["databases"][schema].items()} for side in (before, after))
        require(old and old == new, f"The tables of {schema} differ after migration.")
        record("database", schema=schema, source_engine=before["server"], target_engine=after["server"],
               tables=len(new), rows=sum(row[1] for row in new.values()),
               row_counts={table: row[1] for table, row in sorted(new.items())}, definitions_and_contents="equal")


def verify_storage_guard(name, volume, source, target):
    """Offer a disposable physical copy to the target image, which must refuse it without a write."""
    copy = name + "-physical-copy"
    listing = "cd /copy; find . -type f -exec sha256sum {} + | sort -k2 | sha256sum"
    base = ("run", "--rm", "--pull", "never", "--entrypoint", "sh")
    docker("volume", "create", copy, name="Create disposable copy volume")
    try:
        before = docker(*base, "--mount", f"type=volume,source={volume},target=/source,readonly,volume-nocopy",
                        "--mount", f"type=volume,source={copy},target=/copy,volume-nocopy", source["image_tag"],
                        "-ec", "cp -a /source/. /copy/; " + listing, name="Copy the retained volume", timeout=600)
        result = subprocess.run(["docker", "run", "--rm", "--pull", "never",
                                 "--mount", f"type=volume,source={copy},target=/data", target["image_tag"]],
                                timeout=120, capture_output=True, text=True)
        after = docker(*base, "--mount", f"type=volume,source={copy},target=/copy,readonly,volume-nocopy",
                       source["image_tag"], "-ec", listing, name="Hash the offered copy", timeout=600)
        require(result.returncode and "earlier seekdb storage format" in result.stderr + result.stdout
                and before == after, "The target image did not refuse a physical copy of the old database untouched.")
    finally:
        docker("volume", "rm", copy, name="Remove disposable copy volume")


def qualify_instance(source_dir, target_dir, source, target, *, interrupt_cutover, record, through_dir=None):
    name = "aiv-upgrade-" + secrets.token_hex(8)
    source_volume, volume = name + "-data", target_volume(name)
    require(all(inspect(kind, resource, ".", missing_ok=True) is None for kind, resource in (
        ("container", name), ("container", name + "-before-upgrade"), ("container", name + "-before-seekdb-upgrade"),
        ("volume", source_volume), ("volume", volume), ("network", name + "-network"))),
        "Smoke resource already exists.")
    web, otlp = two_free_ports()
    ports = ("--web-port", str(web), "--otlp-port", str(otlp))
    print(f"Installing {source['release_tag']} as {name}. Failed runs retain their resources.", flush=True)
    source_cmd, target_cmd = ([sys.executable, str(file_at(folder, INSTALLER.name))]
                              for folder in (source_dir, target_dir))
    forwarded = run_path(str(INSTALLER))["TELEMETRY_ENV"]
    env = {key: value for key, value in os.environ.items() if key not in forwarded}
    # v0.7.1 does not forward telemetry overrides. Upgrade must use the installed
    # values (including absence), even with conflicting host settings.
    expected = {} if source["release_tag"] == "v0.7.1" else TELEMETRY
    upgrade_env = {**env, "AIVISION_NATIVE_TRACE_MAX_WINDOWS": "42"}
    install(source_cmd, source_dir, name, *ports, env={**env, **TELEMETRY})
    retained = [name]
    if through_dir:
        # An instance that the v0.8.1 installer upgraded runs on that upgrade's copy.
        through_cmd = [sys.executable, str(file_at(through_dir, INSTALLER.name))]
        install(through_cmd, through_dir, name, "--upgrade", env=upgrade_env)
        source, _ = artifact(through_dir, source["platform"].partition("/")[2], file_at(through_dir, INSTALLER.name))
        source_volume, source_cmd, source_dir = name + "-data-v0-8-1", through_cmd, through_dir
        retained = [name + "-before-upgrade"]
    backup = backup_name(name, source_volume)
    original = verify_running(name, source, web, otlp, volume=source_volume)
    verify_telemetry(original, expected)
    settings = settings_checksum(original)
    print("Seeding the original account, project, pricing, diagnosis and authenticated Traces.", flush=True)
    data = PersonalData(name, web, otlp)
    data.read()
    record("seeded", instance=name, release=source["release_tag"], volume=source_volume, **data.identity())

    fail = partial(fail_upgrade, target_cmd, target_dir, env=upgrade_env, source_volume=source_volume)
    if interrupt_cutover:
        faults = ("before_cutover",)
    else:
        print("Rejecting wrong ownership, shared data and insufficient space before stopping.", flush=True)
        verify_preflight(name, original, source["platform"], source_volume, fail)
        faults = FAULTS
    for fault in faults:
        print(f"Checking original instance recovery after {fault}.", flush=True)
        started = time.monotonic()
        fail(name, original, fault)
        elapsed = round(time.monotonic() - started, 1)
        settle(name, source, web, otlp, source_volume, original, settings)
        verify_telemetry(original, expected)
        data.ingest(data.read(), "after_" + fault)
        record("recovered", fault=fault, seconds=elapsed, container="original", reads="passed", writes="passed",
               **data.traces[-1]["evidence"])

    started = time.monotonic()
    if interrupt_cutover:
        print("Interrupting immediately after cutover and resuming the committed copy.", flush=True)
        fail(name, original, "after_cutover")
        progress = []
    else:
        print("Upgrading and checking retained data before new ingestion.", flush=True)
        progress = install(target_cmd, target_dir, name, "--upgrade", env=upgrade_env).splitlines()
        require(f"Cutover committed: {name} now uses {volume}." in progress, "The upgrade did not report its cutover.")
    record("upgraded", interrupted_after_cutover=interrupt_cutover, release=target["release_tag"], volume=volume,
           seconds=round(time.monotonic() - started, 1),
           installer=[line for line in progress if line.startswith(("Upgrade phase", "Verified", "Cutover"))])
    upgraded = verify_running(name, target, web, otlp, volume=volume)
    verify_telemetry(upgraded, expected)
    require(settings_checksum(upgraded) == settings, "Upgrade changed the persistent settings.")
    verify_migration(upgraded, record)

    def verify_backup():
        require(inspect("container", backup, ".Id") == original
                and inspect("container", original, ".State.Running") is False
                and inspect("container", original, ".State.ExitCode") == 0
                and inspect("volume", source_volume, ".Labels").get(RELEASE) == source["release_tag"],
                "The source instance was not preserved as a stopped backup.")

    verify_backup()
    client = data.read()
    record("read_back", stage="after upgrade", **data.identity())
    print("Ingesting and reading a new Trace with the original SpaceKey.", flush=True)
    data.ingest(client, "after_cutover")
    record("written", stage="after cutover", key="original", **data.traces[-1]["evidence"])

    print("Killing the upgraded container and resuming it.", flush=True)
    docker("kill", upgraded, name="Kill upgraded container")
    install(target_cmd, None, name, "--recover-upgrade", env=upgrade_env)
    require(verify_running(name, target, web, otlp, volume=volume) == upgraded, "Recovery replaced the upgraded container.")
    data.read()

    print("Recreating the upgraded container and testing retained and new Traces.", flush=True)
    docker("kill", upgraded, name="Kill upgraded container")
    docker("container", "rm", upgraded, name="Remove killed upgrade container")
    if source["release_tag"] == "v0.8.1" and not through_dir:
        stale = subprocess.run([*source_cmd, "--from-dir", str(source_dir), "--name", name, *ports],
                               env=env, timeout=2400, capture_output=True, text=True)
        require(stale.returncode == 1 and "Refusing to reuse a stale backup" in stale.stderr,
                "The previous installer did not refuse the stale backup.")
    install(target_cmd, target_dir, name, *ports, env={**env, **expected})
    recreated = verify_running(name, target, web, otlp, volume=volume)
    verify_telemetry(recreated, expected)
    require(recreated != upgraded, "The upgraded container was not recreated.")
    require(settings_checksum(recreated) == settings, "Recreation changed the persistent settings.")
    client = data.read()
    verify_backup()
    record("read_back", stage="after kill and recreation", **data.identity())
    data.ingest(client, "after_recreation")

    if not interrupt_cutover:
        verify_storage_guard(name, source_volume, source, target)
        record("physical_copy_refused", files="unchanged")
    size = docker("run", "--rm", "--pull", "never", "--entrypoint", "du", "--mount",
                  f"type=volume,source={source_volume},target=/data,readonly,volume-nocopy", source["image_tag"],
                  "-s", "-B1", "/data", name="Measure retained volume").split()[0]
    record("retained", container=backup, volume=source_volume, bytes=int(size),
           mountpoint=inspect("volume", source_volume, ".Mountpoint"))

    stop_container(recreated)
    stopped = [original, recreated] + [resource for resource in retained if resource != name]
    volumes = [volume] + [source_volume] * (source_volume != name + "-data")
    require(all(inspect("container", resource, ".Config.Labels").get(OWNER) == name for resource in stopped)
            and all(inspect("volume", resource, ".Labels").get(OWNER) == name for resource in volumes),
            "Refusing to remove unowned upgrade resources.")
    docker("container", "rm", *stopped, name="Remove stopped smoke containers")
    docker("volume", "rm", *volumes, name="Remove owned upgraded smoke volumes")
    cleanup(name)


def qualify(source_dir, target_dir, architecture, record, through_dir=None):
    source_installer = file_at(source_dir, INSTALLER.name)
    source, before = artifact(source_dir, architecture, source_installer)
    target_installer = file_at(target_dir, INSTALLER.name)
    target, after = artifact(target_dir, architecture, target_installer)
    require(after["installer_sha256"] == digest_file(INSTALLER), "The bundled upgrade installer differs from source.")
    require(source["release_tag"] in SOURCE_SUMS and target["release_tag"] not in SOURCE_SUMS
            and source["image_id"] != target["image_id"], "Expected distinct supported release images.")
    ensure_native(architecture)
    record("artifacts", source=before, target=after, through=through_dir and "v0.8.1")
    # After the rename we must recover forward. Use another instance so the
    # original end-to-end upgrade still has to finish without interruption.
    for interrupt_cutover in (False, True):
        qualify_instance(source_dir, target_dir, source, target, interrupt_cutover=interrupt_cutover, record=record,
                         through_dir=through_dir)
    return {
        "schema_version": 1, "status": "passed", "platform": source["platform"],
        "source": before, "target": after,
        "checks": dict.fromkeys(("account", "space", "agent", "pricing", "diagnosis", "settings", "original_key",
                                 "old_trace", "new_trace", "backup", "recreation", "cleanup",
                                 "ownership", "shared_volume", "low_disk", "migration_failure",
                                 "health_failure", "interruption", "diagnostics", "telemetry",
                                 "reingest_after_recreation"), True),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--source-dir", type=Path)
    source.add_argument("--source-tag", choices=SOURCE_SUMS)
    parser.add_argument("--target-dir", type=Path, required=True)
    parser.add_argument("--architecture", choices=MANIFESTS, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--through-dir", type=Path,
                        help="Trusted v0.8.1 bundle that first upgrades the source in place, as its users did.")
    parser.add_argument("--evidence", type=Path, help="Also write each check, identity and timing as a JSON line.")
    args = parser.parse_args(argv)

    def record(event, **fields):
        if args.evidence:
            line = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": event, **fields}
            with args.evidence.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(line) + "\n")

    try:
        for path in filter(None, (args.receipt, args.evidence)):
            require(not path.exists() and not path.is_symlink(), "Choose new receipt and evidence paths.")
        with (TemporaryDirectory() if args.source_tag else nullcontext(args.source_dir)) as directory:
            source_dir = Path(directory).resolve()
            if args.source_tag:
                fetch_source(source_dir, args.source_tag, args.architecture)
            result = qualify(source_dir, args.target_dir.resolve(), args.architecture, record,
                             args.through_dir and args.through_dir.resolve())
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        with args.receipt.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, indent=2, sort_keys=True)
            stream.write("\n")
    except (DemoError, QualificationError) as error:
        parser.exit(1, f"Personal Edition upgrade smoke: {error}\n")
    except (AttributeError, KeyError, OSError, TypeError, ValueError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"Personal Edition upgrade smoke: {type(error).__name__}.\n")
    print("Personal Edition upgrade passed retained data, original credentials and recreation checks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
