"""Run the browser's copied Bash block on an isolated host with recording tools."""

import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def recording_tool():
    name = Path(sys.argv[0]).name
    args = sys.argv[1:]
    root = Path(os.environ["TEST_HOST"])
    scenario = os.environ["TEST_CASE"]
    with (root / "calls").open("a") as log:
        print(json.dumps([name, args]), file=log)
    if name == "aiv":
        if args == ["--version"]:
            print("aiv 0.6.1")
        if args[0] == "cast":
            if os.environ["TEST_MODE"] != "kubernetes":
                assert not Path("blueprint.yaml").exists()
            assert "AIV_VAR_PUBLIC_HOST" not in os.environ
        return
    if name == "kubectl":
        resource = args[args.index("get") + 1]
        objects = {
            "namespace": {"metadata": {"uid": "existing-cluster"}},
            "configmap": {"data": {"SITE_URL": "https://vision.example:443"}},
            "ingress": {
                "spec": {
                    "ingressClassName": "edge",
                    "rules": [{"host": "vision.example"}],
                    "tls": [
                        {
                            "secretName": "public-tls",
                            "hosts": ["wrong.example" if scenario == "wrong-tls-hosts" else "vision.example"],
                        }
                    ],
                }
            },
            "obcluster": {"spec": {"observer": {"image": "existing/ob:custom"}}},
            "pvc": {
                "spec": {"volumeName": "old-pv", "storageClassName": "local"},
                "status": {"phase": "Bound"},
            },
        }
        print(json.dumps(objects[resource]))
        return
    mode = os.environ["TEST_MODE"]
    ns = os.environ["TEST_NS"]
    if args[0] == "ps":
        if scenario != "missing-containers":
            print(args[-1].split("=")[-1])
        return
    if scenario == "missing-containers" or (args[0] == "volume" and scenario == "missing-volume"):
        sys.exit(1)
    key = args[-1]
    if args[0] == "volume":
        print(json.dumps([{"Name": key}]))
        return
    namespace = "somewhere-else" if scenario == "foreign-container" else ns
    owner, role = (
        ("aivision.forge.namespace", "aivision.forge.component")
        if mode == "docker"
        else ("com.docker.compose.project", "com.docker.compose.service")
    )
    mounts = []
    if key in ("signoz-ob", "data-backend"):
        source = root / ("wrong" if scenario == "wrong-bind" else "meta")
        mounts.append({"Type": "bind", "Source": str(source), "Destination": "/var/lib/signoz"})
    if mode == "compose" and key == "diagnosis":
        mounts.append({"Type": "volume", "Name": "aivforge-runtime-" + ns, "Destination": "/run/aivision"})
    if key in ("oceanbase", "database"):
        mounts = [
            {"Type": "volume", "Name": prefix + ns, "Destination": dest}
            for prefix, dest in [
                ("aivforge-ob-data-", "/root/ob"),
                ("aivforge-ob-config-", "/root/.obd/cluster"),
            ]
        ]
    if scenario == "swapped-volumes" and key in ("oceanbase", "database"):
        mounts[0]["Name"], mounts[1]["Name"] = mounts[1]["Name"], mounts[0]["Name"]
    db_env = ["DB_HOST=db.example", "DB_PORT=2881", "DB_USER=root@aivision", "DB_PASSWORD=current"]
    print(
        json.dumps(
            [
                {
                    "Id": key,
                    "Config": {"Labels": {owner: namespace, role: key}, "Env": db_env},
                    "Mounts": mounts,
                }
            ]
        )
    )


def run(command, mode, root, scenario, success):
    ns = "original"
    wd = root / "work"
    state = wd / ns / "state"
    stage = root / "release"
    bin_dir = root / "bin"
    for directory in (state, stage, bin_dir, root / "meta"):
        directory.mkdir(parents=True, exist_ok=True)

    def write(path, obj):
        path.write_text(json.dumps(obj))

    for name in ("docker", "kubectl", "aiv"):
        path = (stage if name == "aiv" else bin_dir) / name
        path.write_text("#!/usr/bin/env python3\n" + Path(__file__).read_text())
        path.chmod(0o755)
    keys = ("fe", "be", "agentlens", "antcollector-gw", "signoz-ob", "oceanbase")
    write(
        state / "meta.json",
        {
            "namespace": ns,
            "datastoreBackend": "oceanbase",
            "blueprint": "(built-in)",
            "containers": {k: k for k in keys},
        },
    )
    write(state / "vars.json", {"SIGNOZ_METASTORE_DIR": str(root / "meta"), "OB_TENANT_PASSWORD": "current"})
    write(
        state / ".compose-state.json",
        {
            "namespace": ns,
            "state_dir": str(state),
            "managed": True,
            "backend": "oceanbase",
            "metadata_mounts": {"data-backend": str(root / "meta")},
            "volumes": {
                "runtime": "aivforge-runtime-" + ns,
                "database-data-0": "aivforge-ob-data-" + ns,
                "database-data-1": "aivforge-ob-config-" + ns,
            },
        },
    )
    bundle = state / "compose/bundles/original"
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / "compose.yaml").touch()
    write(state / ".compose-cli.json", {"schema": 1, "bundle": str(bundle), "status": "ready"})
    if scenario.startswith("external"):
        meta = json.loads((state / "meta.json").read_text())
        del meta["containers"]["oceanbase"]
        write(state / "meta.json", meta)
        current = json.loads((state / "vars.json").read_text())
        current.update(
            OB_MANAGED="off", OB_HOST="wrong.example" if scenario == "external-stale" else "db.example"
        )
        write(state / "vars.json", current)
        identity = json.loads((state / ".compose-state.json").read_text())
        identity.update(
            managed=False,
            database={"OB_HOST": current["OB_HOST"], "OB_HOST_PORT": "2881", "OB_USER": "root@aivision"},
        )
        write(state / ".compose-state.json", identity)
    original_vars = json.loads((state / "vars.json").read_text())
    write(
        bundle / ".cli-vars.json",
        {"schema": 1, "namespace": ns, "state_dir": str(state), "vars": original_vars},
    )
    if scenario == "stale-state":
        write(state / "vars.json", {})
    images = {
        "FE_IMAGE": "aivision-fe",
        "BE_IMAGE": "aivision-be",
        "SIGNOZ_IMAGE": "signoz-ob",
        "GATEWAY_IMAGE": "antcollector-gw",
        "AGENTLENS_IMAGE": "agentlens",
    }
    manifest = {
        "source_repository": "antgroup/ai-vision",
        "product_version": "0.6.1",
        "release_tag": "v0.6.1",
        "images": {name: "registry.example/" + name + "@sha256:" + "a" * 64 for name in images.values()},
    }
    write(stage / "release-manifest.json", manifest)
    pins = {key: manifest["images"][name] for key, name in images.items()}
    pins["AIVISION_RELEASE_MANIFEST_BASE64"] = base64.b64encode(json.dumps(manifest).encode()).decode()
    if scenario == "stale-overlay":
        pins["OB_HOST"] = "other-host"
    if scenario == "conflicting-alias":
        pins["FRONTEND_IMAGE"] = pins["FE_IMAGE"]
    if scenario == "missing-pin":
        del pins["BE_IMAGE"]
    if scenario == "wrong-digest":
        pins["BE_IMAGE"] = pins["FE_IMAGE"]
    (stage / "upgrade.vars.yaml").write_text("".join(k + ": " + v + "\n" for k, v in pins.items()))
    (stage / "upgrade-pins.args").write_text("".join(k + "=" + v + "\n" for k, v in pins.items()))
    context = "test-context"
    key = hashlib.sha256(b"existing-cluster").hexdigest()[:32]
    config = root / ".aivision/deploy/kubernetes" / key / ns / "config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    write(
        config,
        {
            "PUBLIC_SCHEME": "https",
            "PUBLIC_HOST": "vision.example",
            "PUBLIC_PORT": "443",
            "INGRESS_CLASS": "edge",
            "INGRESS_CONTROLLER": "existing",
            "INGRESS_TLS_SECRET": "public-tls",
            "STORAGE_CLASS": "local",
            "OB_IMAGE": "existing/ob:custom",
        },
    )
    if scenario == "missing-kube-state":
        config.unlink()
    if scenario == "stale-origin":
        values = json.loads(config.read_text())
        values["PUBLIC_SCHEME"] = "http"
        write(config, values)
    if scenario == "missing-state":
        (state / "vars.json").unlink()
    (root / "blueprint.yaml").write_text("foreign local blueprint\n")
    (root / "calls").write_text("")
    inputs = [context, ns, ns] if mode == "kubernetes" else [str(wd), ns, "", ns]
    result = subprocess.run(
        ["bash", "-c", command],
        input="\n".join(inputs) + "\n",
        text=True,
        cwd=root,
        capture_output=True,
        env={
            **os.environ,
            "PATH": str(bin_dir) + ":" + os.environ["PATH"],
            "HOME": str(root),
            "TEST_HOST": str(root),
            "TEST_NS": ns,
            "TEST_MODE": mode,
            "TEST_CASE": scenario,
            "AIV_RELEASE_DIR": str(stage),
            "AIV_VAR_PUBLIC_HOST": "stale.example",
        },
    )
    assert (result.returncode == 0) == success, (mode, scenario, result.stdout, result.stderr)
    calls = [json.loads(line) for line in (root / "calls").read_text().splitlines()]
    writes = [args for name, args in calls if name == "aiv" and args[0] in ("gauge", "cast")]
    assert [a[0] for a in writes] == (["gauge", "cast"] if success else []), (scenario, writes)
    if success:
        for args in writes:
            if "upgrade-pins.args" in command:
                assert args.count("--var") == 6 and "--vars-file" not in args
            else:
                assert args[args.index("--vars-file") + 1] == str(stage / "upgrade.vars.yaml")


def check_install(command):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        stage, permanent, shadow = root / "stage", root / "bin", root / "shadow"
        for folder in (stage, permanent, shadow):
            folder.mkdir()
        for folder, version in [(stage, "0.6.1"), (permanent, "0.6.0"), (shadow, "0.5.0")]:
            cli = folder / "aiv"
            cli.write_text("#!/bin/sh\necho 'aiv " + version + "'\n")
            cli.chmod(0o755)
        destination = permanent / "aiv"
        old = destination.read_bytes()

        def install(search):
            return subprocess.run(
                ["bash", "-c", command],
                input=str(destination) + "\n",
                text=True,
                capture_output=True,
                env={
                    **os.environ,
                    "AIV_RELEASE_DIR": str(stage),
                    "PATH": str(search) + ":" + os.environ["PATH"],
                },
            )

        assert install(shadow).returncode != 0 and destination.read_bytes() == old
        assert install(permanent).returncode == 0
        assert destination.read_bytes() == (stage / "aiv").read_bytes()
        assert any(p.read_bytes() == old for p in stage.glob("aiv.previous.*"))
        destination.unlink()
        destination.symlink_to(shadow / "aiv")
        assert install(permanent).returncode != 0 and destination.is_symlink()


if Path(sys.argv[0]).name in ("docker", "kubectl", "aiv"):
    recording_tool()
elif sys.argv[1] == "install":
    check_install(sys.stdin.read())
else:
    mode = sys.argv[1]
    command = sys.stdin.read()
    failures = (
        ["missing-kube-state", "stale-origin", "wrong-tls-hosts"]
        if mode == "kubernetes"
        else [
            "missing-state",
            "missing-containers",
            "foreign-container",
            "wrong-bind",
            "missing-volume",
            "swapped-volumes",
        ]
    )
    if mode == "compose":
        failures.append("stale-state")
    if mode != "kubernetes":
        failures.extend(["external-healthy", "external-stale"])
    for name in ["healthy", "stale-overlay", "conflicting-alias", "missing-pin", "wrong-digest"] + failures:
        with tempfile.TemporaryDirectory() as tmp:
            run(command, mode, Path(tmp).resolve(), name, name in ("healthy", "external-healthy"))
