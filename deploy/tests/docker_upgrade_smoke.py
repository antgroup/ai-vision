#!/usr/bin/env python3
"""Run the offline CE upgrade and CLI replacement retry on an isolated native Linux amd64 host."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import tarfile
from tempfile import TemporaryDirectory
import uuid

from seekdb_deploy_smoke import (
    CANDIDATE_PLATFORM, COMPONENTS, CONTAINER_VARS, IMAGE_VARS, PORT_VARS, Smoke, TraceCanary,
    database_config, deployment_values, handle_termination,
)


def coordinates(directory):
    sums = (directory / "SHA256SUMS").read_text().splitlines()
    for name in ("release-manifest.json", "release-images.vars.yaml", "aiv-linux-x64.tar.gz"):
        matches = [fields[0] for line in sums if len(fields := line.split()) == 2 and fields[1] == name]
        if matches != [hashlib.sha256((directory / name).read_bytes()).hexdigest()]:
            raise ValueError(f"checksum mismatch for {name}")
    manifest = json.loads((directory / "release-manifest.json").read_bytes())
    if (manifest["source_repository"] != "antgroup/ai-vision"
            or manifest["release_tag"] != "v" + manifest["product_version"]):
        raise ValueError("unexpected release repository or version")
    values = {}
    for line in (directory / "release-images.vars.yaml").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, _, value = line.partition(":")
            if key in values:
                raise ValueError("duplicate release variable")
            values[key] = json.loads(value)
    if (set(values) != {*IMAGE_VARS.values(), "OB_BACKEND", "OB_IMAGE", "AIVISION_RELEASE_MANIFEST_BASE64"}
            or json.loads(base64.b64decode(values["AIVISION_RELEASE_MANIFEST_BASE64"], validate=True)) != manifest
            or set(values[k] for k in IMAGE_VARS.values()) != set(manifest["images"].values())
            or values["OB_BACKEND"] != "oceanbase" or values["OB_IMAGE"] != manifest["databases"]["oceanbase"]):
        raise ValueError("expected a publisher CE variables file")
    with tarfile.open(directory / "aiv-linux-x64.tar.gz", mode="r:gz") as bundle:
        entry, = [f for f in bundle.getmembers() if f.name == "aiv" and f.isfile()]
        binary = hashlib.sha256(bundle.extractfile(entry).read()).hexdigest()
    return manifest, values, binary


def starts(smoke, label):
    names = [smoke.values[key] for key in CONTAINER_VARS]
    output = smoke.run(label, ["docker", "inspect", "--format", "{{.Id}} {{.State.StartedAt}}", *names])
    return dict(zip(COMPONENTS, output.stdout.splitlines(), strict=True))


def database_image(pinned, requested):
    # 仅为隔离演练切换官方仓库。发行包和已验证的镜像摘要必须原样保留。
    if (not re.fullmatch(r"oceanbase/oceanbase-ce@sha256:[a-f0-9]{64}", pinned)
            or requested not in (None, pinned, "ghcr.io/" + pinned, "quay.io/" + pinned)):
        raise ValueError("OCEANBASE_IMAGE must use the official CE repository and the baseline digest")
    return requested or pinned


def exercise(baseline, target, driver, root):
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("use a native Linux amd64 host")
    source, before, source_hash = coordinates(baseline)
    release, after, target_hash = coordinates(target)
    old, new = source["product_version"], release["product_version"]
    if old != "0.7.1" or hashlib.sha256((baseline / "aiv").read_bytes()).hexdigest() != source_hash:
        raise ValueError("expected the v0.7.1 source")
    namespace = "aiv-ce-upgrade-" + uuid.uuid4().hex[:12]
    database, volumes = database_config("oceanbase", namespace)
    values = deployment_values(namespace, "oceanbase", database)
    values.update(before)
    values["OB_IMAGE"] = database_image(before["OB_IMAGE"], os.environ.get("OCEANBASE_IMAGE"))
    logs = root / "logs"
    logs.mkdir()
    smoke = Smoke(logs, root, values)
    names = [values[key] for key in CONTAINER_VARS] + [values["OB_CONTAINER"] + "-initialize"]
    networks = [values["DOCKER_NETWORK"], values["OB_CONTAINER"] + "-initialize-net"]
    for kind, resources in (("container", names), ("volume", volumes), ("network", networks)):
        for name in resources:
            result = smoke.run("absent-" + name, ["docker", kind, "inspect", name], check=False)
            if result.returncode == 0 or not re.search(r"no such|not found", result.stdout, re.I):
                raise RuntimeError("cannot establish exclusive smoke resources")
    server = smoke.run("daemon", ["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"])
    if server.stdout.strip() != CANDIDATE_PLATFORM:
        raise ValueError("expected linux/amd64 Docker")
    permanent = root / "bin" / "aiv"
    permanent.parent.mkdir()
    shutil.copy2(baseline / "aiv", permanent)
    smoke.env["PATH"] = str(permanent.parent) + os.pathsep + smoke.env["PATH"]
    if smoke.run("old-version", [permanent, "--version"]).stdout.strip() != "aiv " + old:
        raise ValueError("unexpected source CLI version")
    summary = {"platform": CANDIDATE_PLATFORM, "kernel": platform.release(), "python": platform.python_version(),
               "docker": smoke.run("docker-version", ["docker", "version", "--format", "{{.Server.Version}}"]).stdout.strip(),
               "source": old, "target": new, "source_build": source["build_id"], "target_build": release["build_id"],
               "component_versions": {key: value["product_version"] for key, value in release["component_builds"].items()},
               "namespace": namespace, "ports": {k: values[k] for k in PORT_VARS}, "volumes": volumes}
    selectors = ["--namespace", namespace, "--workdir", str(root / "work")]
    command = [driver, "upgrade", *selectors, "--from-dir", target, "--cli-path", permanent]
    saved = root / "work" / namespace / "state" / "vars.json"
    original = {"AIV_VAR_" + k: v for k, v in values.items()}
    try:
        smoke.run("network", ["docker", "network", "create", "--label",
                              "aivision.deploy-smoke=" + namespace, values["DOCKER_NETWORK"]])
        for path in ("logs/be-runtime", "logs/agentlens", "state/signoz-metastore"):
            (saved.parent.parent / path).mkdir(parents=True)
        smoke.env.update(original)
        smoke.run("install", [permanent, "cast", *selectors], timeout=1200)
        for key in original:
            del smoke.env[key]
        trace = TraceCanary(smoke, namespace)
        trace.ingest()
        user = trace.management("/api/v1/auth/me")["user"]["user_uuid"]
        summary["before"] = {"release": trace.version(), "images": smoke.images("old-images", require_pinned=True),
                             "starts": starts(smoke, "old-starts"), "trace": trace.read(),
                             "health": smoke.healthy([permanent, "status", *selectors], "old-status")}
        identity = smoke.database_identity("old")
        settings = saved.read_bytes()
        plan = smoke.run("dry-run", [*command, "--dry-run"]).stdout
        summary["dry_run_starts"] = starts(smoke, "dry-starts")
        if (not all(item in plan for item in (namespace, old, new))
                or (saved.parent / "upgrade").exists() or permanent.read_bytes() != (baseline / "aiv").read_bytes()
                or settings != saved.read_bytes() or summary["before"]["starts"] != summary["dry_run_starts"]):
            raise AssertionError("dry-run changed the deployment")
        # 只拦截临时目录中的最终 CLI 原子替换，不影响服务命令和镜像。
        blocker = permanent.parent / "mv"
        blocker.write_text("""#!/bin/sh
if [ "$#" = 3 ] && [ "$1" = -f ] && [ "$3" = "$DRILL_CLI" ]; then
    touch "$DRILL_MARKER"
    exit 73
fi
exec /bin/mv "$@"
""")
        blocker.chmod(0o700)
        marker = root / "attempted"
        smoke.env.update(DRILL_CLI=str(permanent), DRILL_MARKER=str(marker))
        result = smoke.run("fail-replace", [*command, "--yes"], check=False, timeout=1800)
        blocker.unlink()
        if not marker.exists() or result.returncode == 0 or "CLI replacement failed" not in result.stdout:
            raise AssertionError("expected a failure during CLI replacement only")
        summary["cli_failure_starts"] = starts(smoke, "failed-starts")
        summary["cli_failure"] = "blocked only permanent CLI rename"
        if any(summary["before"]["starts"][name] == summary["cli_failure_starts"][name] for name in COMPONENTS[1:]):
            raise AssertionError("missing upgraded service start evidence")
        if permanent.read_bytes() != (baseline / "aiv").read_bytes():
            raise AssertionError("source CLI changed after failed replacement")
        smoke.run("retry", [*command, "--yes"])
        summary["retry_starts"] = starts(smoke, "retry-starts")
        if summary["retry_starts"] != summary["cli_failure_starts"]:
            raise AssertionError("CLI retry restarted a service")
        if smoke.run("installed-version", [permanent, "--version"]).stdout.strip() != "aiv " + new:
            raise AssertionError("replacement CLI version is wrong")
        summary["cli_sha256"] = hashlib.sha256(permanent.read_bytes()).hexdigest()
        if summary["cli_sha256"] != target_hash:
            raise AssertionError("replacement CLI differs from target archive")
        changed = {k: v for k, v in after.items() if k in IMAGE_VARS.values() or k == "AIVISION_RELEASE_MANIFEST_BASE64"}
        if json.loads(saved.read_bytes()) != {**json.loads(settings), **changed}:
            raise AssertionError("upgrade changed private settings or ports")
        values.update(changed)
        summary["after"] = {"release": trace.version(), "images": smoke.images("new-images", require_pinned=True),
                            "health": smoke.healthy([permanent, "status", *selectors], "new-status")}
        if (identity != smoke.database_identity("new") or summary["before"]["images"]["platforms"]["database"]
                != summary["after"]["images"]["platforms"]["database"]):
            raise AssertionError("database, organization or storage changed")
        trace.cookies.clear()
        trace.management("/api/v1/auth/csrf")
        trace.management("/api/v1/auth/login", {"email": namespace + "@example.invalid",
                                               "password": values["SIGNOZ_USER_ROOT_PASSWORD"]})
        if not user or trace.management("/api/v1/auth/me")["user"]["user_uuid"] != user:
            raise AssertionError("original account sign-in failed")
        summary["same_account_signed_in"] = True
        summary["retained_trace"] = trace.read()
        if summary["retained_trace"] != summary["before"]["trace"]:
            raise AssertionError("historical Trace changed")
        fresh = TraceCanary(smoke, namespace + "-after")
        # 长时间维护后使用原始凭据重新获取短期写入令牌。
        agent, key = base64.b64decode(trace.basic).decode().split(":", 1)
        minted = trace.management("/openapi/v1/ingest-tokens", {"agent_uuid": agent}, {"Authorization": "Bearer " + key})
        if minted.get("agent_uuid") != agent or minted.get("space_id") != trace.space:
            raise AssertionError("old credentials did not authorize the same Agent")
        fresh.ingest_token, fresh.basic = minted["token"], trace.basic
        smoke.private.append(fresh.ingest_token)
        fresh.write_trace()
        summary["after"]["trace"] = fresh.read()
    finally:
        smoke.env.update(original)
        errors = smoke.cleanup([permanent, "destroy", *selectors, "--purge", "-y"], names, volumes, networks)
        if errors:
            raise RuntimeError("isolated deployment cleanup failed")
    summary["status"] = "passed"
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "target", "driver", "receipt"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    if args.receipt.exists() or args.receipt.is_symlink():
        parser.error("choose a new receipt file")
    handle_termination()
    with TemporaryDirectory(prefix="aiv-upgrade-") as work:
        result = exercise(args.baseline.resolve(), args.target.resolve(), args.driver.resolve(), Path(work))
    with args.receipt.open("x") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
