#!/usr/bin/env python3
"""Exercise one Personal Edition upgrade from trusted offline assets on an isolated native Linux host."""

import argparse
from contextlib import nullcontext
from functools import partial
import json
import os
from pathlib import Path
import secrets
import stat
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
from upgrade_faults import AIO, INSTALLER, fail_upgrade, verify_preflight


TELEMETRY = {"AIVISION_NATIVE_TRACE_MAX_WINDOWS": "133", "AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS": "321"}
# Pin the official SHA256SUMS before executing a historical installer in CI.
SOURCE_SUMS = {
    "v0.8.1": "c92054c283530afe7aa39e5a02eb2b4d8f152e4f6e5621b55dee0092a21589df",
}


def fetch_source(directory, tag, architecture):
    manifest, image, cli = AIO["ASSETS"]["linux/" + architecture]
    AIO["download"](directory, tag, "SHA256SUMS")
    AIO["verify_file"](directory / "SHA256SUMS", SOURCE_SUMS[tag])
    for name in ("release-manifest.json", manifest, INSTALLER.name, cli, image):
        digest = AIO["sum_for"](directory, name)
        AIO["download"](directory, tag, name)
        AIO["verify_file"](directory / name, digest)


def outcome_trace(trace_id, operation, status):
    end = time.time_ns()
    span = {
        "traceId": trace_id, "spanId": secrets.token_hex(8), "name": operation, "kind": 2,
        "startTimeUnixNano": str(end - 10_000_000), "endTimeUnixNano": str(end),
        "status": {"code": status},
    }
    return {"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "upgrade-smoke"}}]},
        "scopeSpans": [{"scope": {"name": "upgrade"}, "spans": [span]}],
    }]}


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
        self.description = "Upgrade project " + name
        client.api(self.scope, method="PATCH", body={"description": self.description})

        self.demo = prepare_demo(client, self.space)
        wait_for_trace(client, self.space, self.demo)
        self.task = start_diagnosis(client, self.space, self.demo)
        self.record = read_diagnosis(client, self.space, self.demo, self.task)
        self.price = client.api(self.scope + "/model-pricing/rules", body={
            "kind": "manual", "provider": "upgrade-smoke", "model": name,
            "effectiveFrom": "2026-01-01T00:00:00Z", "rates": {"input": "1.5", "output": "2"},
        })
        self.agent = {"name": name, "agent_product": "langfuse",
                      "metadata": {"framework": "LlamaIndex", "owner": name}}
        created = client.api(self.scope + "/agents/create", body=self.agent)
        self.agent["agent_uuid"] = resource_id(created["agent_uuid"])
        client.api(self.scope + "/agents/" + self.agent["agent_uuid"] + "/mark-connected",
                   body={"metadata": {"framework": "LangChain"}})
        self.agent["metadata"]["framework"] = "LangChain"
        self.agent["status"] = 1
        self.key = client.api(self.scope + "/space-keys", body={"name": name})["key"]
        self.traces = []
        self.ingest(client, "upgrade.success")
        self.ingest(client, "upgrade.failure", 2)

    def ingest(self, client, operation="upgrade.recovery", code=1):
        # No session cookies. The original SpaceKey must still authorize this same Agent.
        agent_id = self.agent["agent_uuid"]
        status, reply = memory_request(
            client, "/openapi/v1/ingest-tokens", body={"agent_uuid": agent_id},
            origin=client.origin, headers={"Authorization": "Bearer " + self.key},
        )
        minted = reply.get("data") or {}
        require(status == 200 and reply.get("code") == 0 and minted.get("space_id") == self.space
                and minted.get("agent_uuid") == agent_id and minted.get("agent_product") == "langfuse"
                and minted.get("token"), "The original SpaceKey did not authorize the original Agent.")
        trace_id = secrets.token_hex(16)
        require(all(row["trace_id"] != trace_id for row in self.traces), "Trace identity reused.")
        status, reply = memory_request(
            client, "/v1/traces", body=outcome_trace(trace_id, operation, code),
            origin=f"http://127.0.0.1:{self.otlp}", headers={"Authorization": "Bearer " + minted["token"]},
        )
        require(status == 200 and not int(reply.get("partialSuccess", {}).get("rejectedSpans", 0)),
                "OTLP trace ingestion failed.")
        trace = {"trace_id": trace_id, "operation": operation, "status": code}
        self.read_trace(client, trace)
        self.traces.append(trace)
        return trace

    def read_trace(self, client, trace):
        detail = wait_for_trace(client, self.space, {**self.agent, **trace, "span_count": 1})
        span, = detail["spans"]
        code = span["status"]["code"]
        require(span["name"] == trace["operation"] and {"OK": 1, "ERROR": 2}.get(code, code) == trace["status"],
                "Trace operation or status changed.")

    def read(self):
        client = Platform(self.web)
        require(client.login(self.email, self.password).get("user_uuid") == self.user_id,
                "The original account changed.")
        require(any(item.get("space_id") == self.space and item.get("type") == 1
                    and item.get("description") == self.description for item in client.api("/spaces")["items"]),
                "Missing or changed personal Space.")
        require(any(self.agent.items() <= item.items() for item in client.api(self.scope + "/agents")),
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
    result = subprocess.run([*installer, "--from-dir", str(directory), "--name", name,
                             "--timeout", "600", *options], env=env, timeout=2400, capture_output=True)
    require(result.returncode == 0, f"Personal Edition installer exited with status {result.returncode}.")


def verify_telemetry(container, expected):
    values = dict(item.split("=", 1) for item in inspect("container", container, ".Config.Env")
                  if item.partition("=")[0] in TELEMETRY)
    require(values == expected, "Installed telemetry options changed.")


def settings_checksum(container):
    # The file contains credentials. Neither its contents nor its digest belong in a receipt.
    return docker("exec", container, "sha256sum", "/data/settings.json", name="Hash persisted settings")


def artifact(directory, architecture, installer):
    manifest, _ = AIO["preview_manifest"](directory, None, "linux/" + architecture)
    AIO["verify_file"](installer, AIO["sum_for"](directory, installer.name))
    return manifest, {
        "release_tag": manifest["release_tag"], "source_sha": manifest["source_candidate"]["source_sha"],
        "build_id": manifest["source_candidate"]["build_id"], "image_id": manifest["image_id"],
        "manifest_sha256": digest_file(file_at(directory, MANIFESTS[architecture])),
        "installer_sha256": digest_file(installer),
    }


def migration_evidence(name, data, third):
    path, = Path.home().glob(f"aiv-{name}-migration-*.json")
    require(stat.S_IMODE(path.stat().st_mode) == 0o600, "Migration report must be private.")
    report = json.loads(path.read_text(encoding="utf-8"))
    engines = report["engines"]
    require(engines["source"]["pylibseekdb"] == AIO["SOURCE_ENGINE"]
            and engines["target"]["pylibseekdb"] == AIO["TARGET_ENGINE"]
            and engines["source"]["version"] and engines["target"]["version"],
            "Missing or unexpected seekdb engine versions.")
    before = report["databases"]["before"]
    require(report["schema_match"] is True and set(before) == set(AIO["MIGRATION_DATABASES"])
            and before == report["databases"]["after"] and all(db["tables"] for db in before.values()),
            "Missing or inconsistent database inventory.")
    require(report["retained_volume"] == AIO["source_volume"](name)
            and report["retained_container"] == name + "-before-upgrade"
            and report["active_volume"] == AIO["upgraded_volume"](name) and report["cutover_at"],
            "Migration report does not identify the cutover and retained instance.")
    for phase in ("quiesce", "copy", "export", "import", "validate", "check", "cutover", "total"):
        elapsed = report["timings_ms"][phase]
        require(type(elapsed) is int and elapsed >= 0, "Invalid migration timing.")
        print(f"Migration {phase} took {elapsed} ms.", flush=True)
    return {**report, "space_id": data.space, "agent_uuid": data.agent["agent_uuid"],
            "traces": [*data.traces[:2], third]}


def qualify_instance(source_dir, target_dir, source, target, *, interrupt_cutover):
    name = "aiv-upgrade-" + secrets.token_hex(8)
    volume, backup = AIO["upgraded_volume"](name), name + "-before-upgrade"
    source_volume = AIO["source_volume"](name)
    for kind, resource in (("container", name), ("container", backup), ("volume", source_volume),
                           ("volume", volume), ("network", name + "-network")):
        require(inspect(kind, resource, ".", missing_ok=True) is None, "Smoke resource already exists.")
    web, otlp = two_free_ports()
    ports = ("--web-port", str(web), "--otlp-port", str(otlp))
    print(f"Installing {source['release_tag']} as {name}. Failed runs retain their resources.", flush=True)
    source_cmd, target_cmd = ([sys.executable, str(file_at(folder, INSTALLER.name))]
                              for folder in (source_dir, target_dir))
    forwarded = AIO["TELEMETRY_ENV"]
    env = {key: value for key, value in os.environ.items() if key not in forwarded}
    upgrade_env = {**env, "AIVISION_NATIVE_TRACE_MAX_WINDOWS": "42"}
    install(source_cmd, source_dir, name, *ports, env={**env, **TELEMETRY})
    original = verify_running(name, source, web, otlp)
    verify_telemetry(original, TELEMETRY)
    settings = settings_checksum(original)
    print("Seeding the account, project, Agent settings, pricing, diagnosis and success/error traces.", flush=True)
    data = PersonalData(name, web, otlp)
    data.read()

    fail = partial(fail_upgrade, target_cmd, target_dir, env=upgrade_env)
    if interrupt_cutover:
        faults = ("before_cutover",)
    else:
        print("Rejecting wrong ownership, shared data and insufficient space before stopping.", flush=True)
        verify_preflight(name, original, source["platform"], fail)
        faults = ("migration_failure", "health_failure", "interruption", "import_failure", "nonempty_target")
    for fault in faults:
        print(f"Checking original instance recovery after {fault}.", flush=True)
        fail(name, original, fault)
        require(verify_running(name, source, web, otlp) == original and settings_checksum(original) == settings,
                "Recovery did not restore the same container and settings.")
        verify_telemetry(original, TELEMETRY)
        require(all(inspect(kind, resource, ".", missing_ok=True) is None for kind, resource in (
            ("container", name + "-upgrade-check"), ("container", name + "-upgrade-copy"),
            ("container", name + "-upgrade-export"), ("container", name + "-upgrade-import"),
            ("volume", AIO["work_volume"](name)), ("volume", AIO["dump_volume"](name)),
            ("container", backup), ("network", name + "-upgrade-network"), ("volume", volume))),
            "Recovery left an unpublished upgrade resource behind.")
        data.ingest(data.read())
        print(f"Read retained traces and verified a new write after {fault}.", flush=True)

    if interrupt_cutover:
        print("Interrupting immediately after cutover and resuming the committed copy.", flush=True)
        fail(name, original, "after_cutover")
    else:
        print("Upgrading and checking retained data before new ingestion.", flush=True)
        install(target_cmd, target_dir, name, "--upgrade", env=upgrade_env)
    upgraded = verify_running(name, target, web, otlp, volume=volume)
    verify_telemetry(upgraded, TELEMETRY)
    require(settings_checksum(upgraded) == settings, "Upgrade changed the persistent settings.")
    require(inspect("container", backup, ".Id") == original
            and inspect("container", original, ".State.Running") is False
            and inspect("container", original, ".State.ExitCode") == 0
            and inspect("volume", source_volume, ".Labels").get(RELEASE) == source["release_tag"],
            "The source instance was not preserved as a stopped backup.")
    client = data.read()
    print("Ingesting and reading a new Trace with the original SpaceKey.", flush=True)
    third = data.ingest(client, "upgrade.post-cutover")

    for crash in (True, False):
        if crash:
            print("Killing the upgraded container after the post-cutover write.", flush=True)
            docker("kill", "--signal", "KILL", upgraded, name="Interrupt the upgraded instance")
            require(inspect("container", upgraded, ".State.ExitCode") == 137, "Expected SIGKILL.")
        else:
            print("Recreating the upgraded container after a clean shutdown.", flush=True)
            stop_container(upgraded)
        docker("container", "rm", upgraded, name="Remove stopped upgrade container")
        install(target_cmd, target_dir, name, *ports, env={**env, **TELEMETRY})
        recreated = verify_running(name, target, web, otlp, volume=volume)
        verify_telemetry(recreated, TELEMETRY)
        require(recreated != upgraded, "The upgraded container was not recreated.")
        require(settings_checksum(recreated) == settings, "Recreation changed the persistent settings.")
        require(inspect("container", backup, ".Id") == original
                and inspect("container", backup, ".State.Status") == "exited", "Backup was reactivated.")
        data.ingest(data.read(), "upgrade.recreated")
        upgraded = recreated

    migration = None if interrupt_cutover else migration_evidence(name, data, third)
    stop_container(recreated)
    require(inspect("container", original, ".Config.Labels").get(OWNER) == name
            and inspect("container", recreated, ".Config.Labels").get(OWNER) == name
            and inspect("volume", volume, ".Labels").get(OWNER) == name,
            "Refusing to remove unowned upgrade resources.")
    docker("container", "rm", original, recreated, name="Remove stopped smoke containers")
    docker("volume", "rm", volume, name="Remove owned upgraded smoke volume")
    cleanup(name)
    return migration


def verify_source_refuses(source_installer, target_dir):
    result = subprocess.run([sys.executable, str(source_installer), "--resolve-cli", "--from-dir", str(target_dir)],
                            capture_output=True, text=True, timeout=60)
    require(result.returncode == 1 and "manifest does not describe" in result.stderr,
            "The source installer accepted the target bundle.")


def qualify(source_dir, target_dir, architecture):
    source_installer = file_at(source_dir, INSTALLER.name)
    source, before = artifact(source_dir, architecture, source_installer)
    target_installer = file_at(target_dir, INSTALLER.name)
    target, after = artifact(target_dir, architecture, target_installer)
    require(after["installer_sha256"] == digest_file(INSTALLER), "The bundled upgrade installer differs from source.")
    require(source["release_tag"] in AIO["UPGRADE_SOURCES"] and AIO["is_upgrade_target"](target["release_tag"])
            and source["image_id"] != target["image_id"], "Expected distinct supported release images.")
    verify_source_refuses(source_installer, target_dir)
    ensure_native(architecture)
    # After the rename we must recover forward. Use another instance so the
    # original end-to-end upgrade still has to finish without interruption.
    migration = qualify_instance(source_dir, target_dir, source, target, interrupt_cutover=False)
    qualify_instance(source_dir, target_dir, source, target, interrupt_cutover=True)
    return {
        "schema_version": 1, "status": "passed", "platform": source["platform"],
        "source": before, "target": after, "migration": migration,
        "checks": dict.fromkeys(("account", "space", "agent", "pricing", "diagnosis", "settings", "original_key",
                                 "old_trace", "new_trace", "backup", "recreation", "cleanup",
                                 "ownership", "shared_volume", "low_disk", "migration_failure",
                                 "health_failure", "interruption", "diagnostics", "telemetry",
                                 "reingest_after_recreation", "engine_versions", "schema_row_counts", "failed_trace",
                                 "import_failure", "nonempty_target", "third_trace", "crash_recreation"), True),
    }


def acceptance_receipt(result, source_dir):
    source = {key: result["source"][key] for key in ("release_tag", "source_sha", "image_id", "installer_sha256")}
    source["checksums_sha256"] = digest_file(source_dir / "SHA256SUMS")
    fixed = dict(result, source=source)
    del fixed["migration"]
    return fixed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--source-dir", type=Path)
    source.add_argument("--source-tag", choices=SOURCE_SUMS)
    parser.add_argument("--target-dir", type=Path, required=True)
    parser.add_argument("--architecture", choices=MANIFESTS, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--acceptance", type=Path, help="Write the fixed release checks separately from host evidence.")
    args = parser.parse_args(argv)
    try:
        require(args.acceptance != args.receipt, "Use separate paths for acceptance and host evidence.")
        for path in (args.receipt, args.acceptance):
            if path:
                require(not path.exists() and not path.is_symlink(), "Choose a new receipt path.")
        with (TemporaryDirectory() if args.source_tag else nullcontext(args.source_dir)) as directory:
            source_dir = Path(directory).resolve()
            if args.source_tag:
                fetch_source(source_dir, args.source_tag, args.architecture)
            result = qualify(source_dir, args.target_dir.resolve(), args.architecture)
            outputs = {args.receipt: result}
            if args.acceptance:
                outputs[args.acceptance] = acceptance_receipt(result, source_dir)
        for path, record in outputs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as stream:
                json.dump(record, stream, indent=2, sort_keys=True)
                stream.write("\n")
    except (DemoError, QualificationError) as error:
        parser.exit(1, f"Personal Edition upgrade smoke: {error}\n")
    except (AttributeError, KeyError, OSError, TypeError, ValueError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"Personal Edition upgrade smoke: {type(error).__name__}.\n")
    print("Personal Edition upgrade passed retained data, original credentials and recreation checks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
